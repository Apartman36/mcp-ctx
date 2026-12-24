"""Integration tests for live MCP stdio probing."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from mcp_ctx.probe import (
    MalformedJsonRpcError,
    PayloadTooLargeError,
    ProbeError,
    ProbeProtocolError,
    ProbeTimeoutError,
    probe_stdio_server,
)

MOCK_SERVER = str(Path(__file__).resolve().parent / "mock_servers.py")


def _cmd(mode: str) -> list[str]:
    return [sys.executable, MOCK_SERVER, mode]


def test_probe_lean_server_telemetry() -> None:
    res = probe_stdio_server(_cmd("lean"), timeout=10.0)
    assert res.server_name == "mock-lean"
    assert res.server_version == "1.2.3"
    assert res.protocol_version == "2024-11-05"
    assert len(res.tools) == 2
    assert res.instructions_chars > 0
    assert res.tools_json_bytes > 0
    assert res.tools_json_chars > 0
    assert res.raw_tools_response_bytes >= res.tools_json_bytes
    assert res.initialize_ms >= 0.0
    assert res.tools_list_ms >= 0.0
    assert res.cold_start_ms >= res.initialize_ms
    assert res.rss_mb is not None and res.rss_mb > 0.0


def test_probe_bloated_server() -> None:
    res = probe_stdio_server(_cmd("bloated"), timeout=10.0)
    assert res.server_name == "mock-bloated"
    assert len(res.tools) == 4
    assert res.instructions_chars > 500


def test_probe_paginated_tools_list() -> None:
    res = probe_stdio_server(_cmd("paginated"), timeout=10.0)
    assert [t["name"] for t in res.tools] == ["ping", "echo"]


def test_probe_skips_server_notifications() -> None:
    res = probe_stdio_server(_cmd("with_notifications"), timeout=10.0)
    assert res.server_name == "mock-with_notifications"
    assert len(res.tools) == 2


def test_probe_drains_noisy_stderr_without_deadlock() -> None:
    res = probe_stdio_server(_cmd("stderr_noisy"), timeout=10.0)
    assert len(res.tools) == 2
    assert "noisy log line" in res.stderr_tail


def test_probe_timeout_kills_process() -> None:
    with pytest.raises(ProbeTimeoutError):
        probe_stdio_server(_cmd("timeout"), timeout=0.5)


def test_probe_crash_raises_protocol_error_with_stderr() -> None:
    with pytest.raises(ProbeProtocolError) as excinfo:
        probe_stdio_server(_cmd("crash"), timeout=5.0)
    assert "fatal startup failure" in str(excinfo.value)


def test_probe_malformed_jsonrpc_fails_fast() -> None:
    with pytest.raises(MalformedJsonRpcError):
        probe_stdio_server(_cmd("malformed"), timeout=5.0)


def test_probe_jsonrpc_error_response() -> None:
    with pytest.raises(ProbeProtocolError) as excinfo:
        probe_stdio_server(_cmd("jsonrpc_error"), timeout=5.0)
    assert "-32601" in str(excinfo.value)


def test_probe_oversized_payload_rejected() -> None:
    with pytest.raises(PayloadTooLargeError):
        probe_stdio_server(_cmd("oversized"), timeout=5.0, max_payload_bytes=64 * 1024)


def test_probe_invalid_executable() -> None:
    with pytest.raises(ProbeError):
        probe_stdio_server(["definitely_nonexistent_mcp_binary_xyz_999"], timeout=3.0)


def test_probe_argument_validation() -> None:
    with pytest.raises(ValueError):
        probe_stdio_server([])
    with pytest.raises(ValueError):
        probe_stdio_server(["python"], timeout=0)
    with pytest.raises(ValueError):
        probe_stdio_server(["python"], max_payload_bytes=0)
