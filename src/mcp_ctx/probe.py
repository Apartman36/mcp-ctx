"""MCP JSON-RPC 2.0 stdio probe, framing parser, and cross-platform process RSS measurement."""

from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

PROTOCOL_VERSION = "2024-11-05"
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_LINE_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_PAGINATION_PAGES = 50
STDERR_CAPTURE_LIMIT = 16384
MAX_SKIPPED_LINES = 50

_VM_RSS_RE = re.compile(r"(?im)^VmRSS:\s*(\d+)\s*kB\s*$")


class ProbeError(RuntimeError):
    """Base error raised when probing an MCP stdio server fails."""


class ProbeTimeoutError(ProbeError):
    """Raised when the MCP server exceeds the configured probe timeout."""


class ProbeProtocolError(ProbeError):
    """Raised when the MCP server returns a JSON-RPC error or invalid MCP result."""


class PayloadTooLargeError(ProbeError):
    """Raised when a single JSON-RPC line or response exceeds the byte cap."""


class MalformedJsonRpcError(ProbeError):
    """Raised when stdout data is not valid UTF-8 JSON-RPC 2.0 framing."""


@dataclass
class ProbeResult:
    """Measured telemetry and raw payload captured from a live MCP stdio server."""

    command: list[str]
    server_name: str
    server_version: str
    protocol_version: str
    instructions: str
    tools: list[dict[str, Any]]
    initialize_ms: float
    tools_list_ms: float
    cold_start_ms: float
    rss_mb: float | None
    tools_json_bytes: int
    tools_json_chars: int
    instructions_chars: int
    raw_tools_response_bytes: int
    stderr_tail: str = ""
    skipped_stdout_lines: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize probe telemetry to a JSON-friendly dictionary."""
        data = asdict(self)
        data.pop("tools", None)
        data.pop("instructions", None)
        return data


def split_command(cmd_str: str, *, posix: bool | None = None) -> list[str]:
    """Split a command string into argv tokens without invoking a shell.

    Preserves Windows drive/path backslashes while stripping matched outer quotes.
    """
    if not isinstance(cmd_str, str) or not cmd_str.strip():
        raise ValueError("Command string must be non-empty.")

    use_posix = (os.name != "nt") if posix is None else bool(posix)
    tokens = shlex.split(cmd_str, posix=use_posix)
    if not use_posix:
        cleaned: list[str] = []
        for token in tokens:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
                cleaned.append(token[1:-1])
            else:
                cleaned.append(token)
        tokens = cleaned

    if not tokens:
        raise ValueError("Command string produced no executable tokens.")
    return tokens


def parse_jsonrpc_line(
    raw: bytes | str,
    *,
    max_bytes: int = DEFAULT_MAX_LINE_BYTES,
) -> dict[str, Any] | None:
    """Parse one NDJSON line into a validated JSON-RPC 2.0 dictionary.

    Returns None for blank lines. Raises PayloadTooLargeError or MalformedJsonRpcError.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive.")

    if isinstance(raw, bytes):
        if len(raw) > max_bytes:
            raise PayloadTooLargeError(
                f"JSON-RPC line exceeded limit ({len(raw)} > {max_bytes} bytes)."
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MalformedJsonRpcError(f"Invalid UTF-8 on stdout: {exc}") from exc
    elif isinstance(raw, str):
        raw_bytes = raw.encode("utf-8", errors="surrogatepass")
        if len(raw_bytes) > max_bytes:
            raise PayloadTooLargeError(
                f"JSON-RPC line exceeded limit ({len(raw_bytes)} > {max_bytes} bytes)."
            )
        text = raw
    else:
        raise MalformedJsonRpcError(f"Unsupported line type: {type(raw).__name__}")

    stripped = text.strip()
    if not stripped:
        return None

    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        preview = stripped[:120].replace("\n", "\\n")
        raise MalformedJsonRpcError(f"Invalid JSON on stdout ({preview!r}): {exc}") from exc

    if not isinstance(parsed, dict):
        raise MalformedJsonRpcError(
            f"JSON-RPC message must be a JSON object, got {type(parsed).__name__}."
        )

    rpc_ver = parsed.get("jsonrpc")
    if rpc_ver is not None and rpc_ver != "2.0":
        raise MalformedJsonRpcError(f"Unsupported jsonrpc version: {rpc_ver!r}")

    return parsed


def extract_jsonrpc_messages(
    buffer: bytes,
    *,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
    strict: bool = False,
) -> tuple[list[dict[str, Any]], bytes, list[str]]:
    """Extract complete NDJSON JSON-RPC messages from a raw byte buffer.

    Returns (messages, remainder, skipped_lines). Enforces max_line_bytes on every
    complete line and on the trailing incomplete buffer.
    """
    if max_line_bytes <= 0:
        raise ValueError("max_line_bytes must be positive.")

    messages: list[dict[str, Any]] = []
    skipped: list[str] = []
    start = 0
    buf_len = len(buffer)

    while start < buf_len:
        nl = buffer.find(b"\n", start)
        if nl == -1:
            remainder = buffer[start:]
            if len(remainder) > max_line_bytes:
                raise PayloadTooLargeError(
                    f"Incomplete JSON-RPC line exceeded limit ({len(remainder)} > {max_line_bytes} bytes)."
                )
            return messages, remainder, skipped

        line = buffer[start : nl + 1]
        start = nl + 1

        if len(line) > max_line_bytes:
            raise PayloadTooLargeError(
                f"JSON-RPC line exceeded limit ({len(line)} > {max_line_bytes} bytes)."
            )

        try:
            msg = parse_jsonrpc_line(line, max_bytes=max_line_bytes)
        except MalformedJsonRpcError:
            if strict:
                raise
            if len(skipped) < MAX_SKIPPED_LINES:
                snippet = line.decode("utf-8", errors="replace").strip()[:200]
                if snippet:
                    skipped.append(snippet)
            continue

        if msg is not None:
            messages.append(msg)

    return messages, b"", skipped


def parse_proc_status_rss_mb(status_text: str) -> float | None:
    """Extract VmRSS in MiB from Linux /proc/<pid>/status content."""
    if not isinstance(status_text, str):
        return None
    match = _VM_RSS_RE.search(status_text)
    if not match:
        return None
    try:
        kb = int(match.group(1))
    except ValueError:
        return None
    if kb < 0:
        return None
    return round(kb / 1024.0, 2)


def parse_ps_rss_mb(ps_output: str) -> float | None:
    """Extract RSS in MiB from `ps -o rss= -p <pid>` output (KiB)."""
    if not isinstance(ps_output, str):
        return None
    for line in ps_output.splitlines():
        token = line.strip()
        if not token:
            continue
        if token.isdigit():
            return round(int(token) / 1024.0, 2)
        return None
    return None


def _get_windows_rss_mb(pid: int) -> float | None:
    """Measure Windows process WorkingSetSize in MiB via stdlib ctypes."""
    if sys.platform != "win32" or pid <= 0:
        return None

    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_READ = 0x0010

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, int(pid)
        )
    if not handle:
        return None

    try:
        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)

        get_mem = getattr(kernel32, "K32GetProcessMemoryInfo", None)
        if get_mem is None:
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            get_mem = psapi.GetProcessMemoryInfo

        get_mem.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        get_mem.restype = wintypes.BOOL

        ok = get_mem(handle, ctypes.byref(counters), counters.cb)
        if not ok:
            return None
        return round(counters.WorkingSetSize / (1024.0 * 1024.0), 2)
    except OSError:
        return None
    finally:
        kernel32.CloseHandle(handle)


def get_process_rss_mb(pid: int) -> float | None:
    """Measure process resident memory (RSS / Working Set) in MiB using stdlib only."""
    if not isinstance(pid, int) or pid <= 0:
        return None

    if sys.platform == "win32":
        return _get_windows_rss_mb(pid)

    if sys.platform.startswith("linux"):
        proc_status = Path(f"/proc/{pid}/status")
        try:
            text = proc_status.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return parse_proc_status_rss_mb(text)

    # macOS and other POSIX platforms fallback
    try:
        completed = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return parse_ps_rss_mb(completed.stdout)


def _stdout_reader(
    stream: Any,
    out_queue: queue.Queue[tuple[str, Any]],
    max_line_bytes: int,
) -> None:
    """Read lines from child stdout with strict per-line byte bound."""
    try:
        while True:
            chunk = stream.readline(max_line_bytes + 1)
            if not chunk:
                out_queue.put(("eof", None))
                return
            if len(chunk) > max_line_bytes:
                out_queue.put(("too_large", len(chunk)))
                return
            out_queue.put(("line", chunk))
    except Exception as exc:  # pragma: no cover - defensive pipe teardown
        out_queue.put(("error", exc))


def _stderr_drainer(stream: Any, chunks: list[bytes], limit: int) -> None:
    """Drain child stderr continuously so the pipe never fills and deadlocks."""
    captured = 0
    try:
        while True:
            data = stream.read(4096)
            if not data:
                return
            if captured < limit:
                take = data[: limit - captured]
                chunks.append(take)
                captured += len(take)
    except Exception:  # pragma: no cover - defensive pipe teardown
        return


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    """Gracefully stop child process via EOF -> terminate -> kill."""
    try:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
    except OSError:
        pass

    if proc.poll() is None:
        try:
            proc.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            pass

    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            pass

    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            pass

    for pipe in (proc.stdout, proc.stderr):
        try:
            if pipe is not None and not pipe.closed:
                pipe.close()
        except OSError:
            pass


def _send_jsonrpc(proc: subprocess.Popen[bytes], payload: dict[str, Any]) -> None:
    """Write one compact JSON-RPC 2.0 NDJSON line to child stdin."""
    if proc.stdin is None:
        raise ProbeError("Server stdin pipe is not available.")
    encoded = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode(
        "utf-8"
    )
    try:
        proc.stdin.write(encoded)
        proc.stdin.flush()
    except OSError as exc:
        raise ProbeError(f"Failed writing JSON-RPC request to server stdin: {exc}") from exc


def _wait_for_response(
    out_queue: queue.Queue[tuple[str, Any]],
    expected_id: int,
    deadline: float,
    max_line_bytes: int,
    stderr_chunks: list[bytes],
    proc: subprocess.Popen[bytes],
    step_label: str,
) -> tuple[dict[str, Any], int]:
    """Read messages until the JSON-RPC response matching expected_id arrives."""
    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise ProbeTimeoutError(
                f"Timed out waiting for MCP '{step_label}' response."
            )
        try:
            kind, payload = out_queue.get(timeout=remaining)
        except queue.Empty as exc:
            raise ProbeTimeoutError(
                f"Timed out waiting for MCP '{step_label}' response."
            ) from exc

        if kind == "too_large":
            raise PayloadTooLargeError(
                f"MCP '{step_label}' response exceeded max payload limit ({max_line_bytes} bytes)."
            )
        if kind == "error":
            raise ProbeError(f"Failed reading server stdout during '{step_label}': {payload}")
        if kind == "eof":
            rc = proc.poll()
            stderr_tail = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
            detail = f" (exit code {rc})" if rc is not None else ""
            if stderr_tail:
                detail += f"; stderr: {stderr_tail[:300]}"
            raise ProbeProtocolError(
                f"MCP server closed stdout before replying to '{step_label}'{detail}."
            )

        raw_line: bytes = payload
        msg = parse_jsonrpc_line(raw_line, max_bytes=max_line_bytes)
        if msg is None:
            continue

        # Ignore server-to-client notifications (no 'id' field)
        if "id" not in msg:
            continue

        if msg.get("id") != expected_id:
            continue

        if "error" in msg and msg["error"] is not None:
            err = msg["error"]
            if isinstance(err, dict):
                code = err.get("code", "unknown")
                message = err.get("message", str(err))
                raise ProbeProtocolError(
                    f"MCP '{step_label}' returned JSON-RPC error {code}: {message}"
                )
            raise ProbeProtocolError(f"MCP '{step_label}' returned error: {err!r}")

        result = msg.get("result")
        if not isinstance(result, dict):
            raise ProbeProtocolError(
                f"MCP '{step_label}' response missing object 'result'."
            )
        return result, len(raw_line)


def probe_stdio_server(
    command: Sequence[str],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_payload_bytes: int = DEFAULT_MAX_LINE_BYTES,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
) -> ProbeResult:
    """Spawn an MCP stdio server, run initialize + tools/list, and collect metrics."""
    cmd_list = [str(part) for part in command]
    if not cmd_list or any(not part for part in cmd_list):
        raise ValueError("command must be a non-empty sequence of non-empty strings.")
    if timeout <= 0:
        raise ValueError("timeout must be positive.")
    if max_payload_bytes <= 0:
        raise ValueError("max_payload_bytes must be positive.")

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "shell": False,
        "cwd": cwd,
    }
    if env is not None:
        popen_kwargs["env"] = dict(env)
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    t0 = time.perf_counter()
    deadline = t0 + float(timeout)

    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(cmd_list, **popen_kwargs)
    except OSError as exc:
        raise ProbeError(f"Failed to launch MCP server {cmd_list[0]!r}: {exc}") from exc

    out_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
    stderr_chunks: list[bytes] = []

    stdout_thread = threading.Thread(
        target=_stdout_reader,
        args=(proc.stdout, out_queue, max_payload_bytes),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_stderr_drainer,
        args=(proc.stderr, stderr_chunks, STDERR_CAPTURE_LIMIT),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    try:
        # 1. initialize
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mcp-ctx", "version": "0.1.0"},
            },
        }
        _send_jsonrpc(proc, init_req)
        init_res, _ = _wait_for_response(
            out_queue,
            expected_id=1,
            deadline=deadline,
            max_line_bytes=max_payload_bytes,
            stderr_chunks=stderr_chunks,
            proc=proc,
            step_label="initialize",
        )
        t_init = time.perf_counter()

        server_info = init_res.get("serverInfo")
        if not isinstance(server_info, dict):
            server_info = {}
        server_name = str(server_info.get("name") or Path(cmd_list[0]).name)
        server_version = str(server_info.get("version") or "")
        protocol_version = str(init_res.get("protocolVersion") or PROTOCOL_VERSION)
        raw_instructions = init_res.get("instructions")
        instructions = raw_instructions if isinstance(raw_instructions, str) else ""

        # 2. notifications/initialized
        _send_jsonrpc(
            proc,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        # 3. tools/list (supports cursor pagination up to MAX_PAGINATION_PAGES)
        t_tools_start = time.perf_counter()
        all_tools: list[dict[str, Any]] = []
        raw_tools_response_bytes = 0
        req_id = 2
        cursor: str | None = None
        seen_cursors: set[str] = set()

        for _ in range(MAX_PAGINATION_PAGES):
            params: dict[str, Any] = {}
            if cursor is not None:
                params["cursor"] = cursor
            _send_jsonrpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/list",
                    "params": params,
                },
            )
            tools_res, raw_len = _wait_for_response(
                out_queue,
                expected_id=req_id,
                deadline=deadline,
                max_line_bytes=max_payload_bytes,
                stderr_chunks=stderr_chunks,
                proc=proc,
                step_label="tools/list",
            )
            raw_tools_response_bytes += raw_len
            if raw_tools_response_bytes > max_payload_bytes:
                raise PayloadTooLargeError(
                    f"Cumulative tools/list payload exceeded limit ({raw_tools_response_bytes} > {max_payload_bytes} bytes)."
                )

            page_tools = tools_res.get("tools")
            if not isinstance(page_tools, list):
                raise ProbeProtocolError("MCP 'tools/list' result missing list field 'tools'.")
            for item in page_tools:
                if not isinstance(item, dict):
                    raise ProbeProtocolError(
                        f"MCP tool entry must be an object, got {type(item).__name__}."
                    )
                all_tools.append(item)

            next_cursor = tools_res.get("nextCursor")
            if isinstance(next_cursor, str) and next_cursor and next_cursor not in seen_cursors:
                seen_cursors.add(next_cursor)
                cursor = next_cursor
                req_id += 1
            else:
                break

        t_tools_end = time.perf_counter()

        # 4. Measure live process RSS before shutdown
        rss_mb = get_process_rss_mb(proc.pid)
    finally:
        _terminate_process(proc)
        stdout_thread.join(timeout=0.5)
        stderr_thread.join(timeout=0.5)

    compact_tools_json = json.dumps(all_tools, ensure_ascii=False, separators=(",", ":"))
    stderr_tail = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()

    return ProbeResult(
        command=cmd_list,
        server_name=server_name,
        server_version=server_version,
        protocol_version=protocol_version,
        instructions=instructions,
        tools=all_tools,
        initialize_ms=round((t_init - t0) * 1000.0, 2),
        tools_list_ms=round((t_tools_end - t_tools_start) * 1000.0, 2),
        cold_start_ms=round((t_tools_end - t0) * 1000.0, 2),
        rss_mb=rss_mb,
        tools_json_bytes=len(compact_tools_json.encode("utf-8")),
        tools_json_chars=len(compact_tools_json),
        instructions_chars=len(instructions),
        raw_tools_response_bytes=raw_tools_response_bytes,
        stderr_tail=stderr_tail,
    )
