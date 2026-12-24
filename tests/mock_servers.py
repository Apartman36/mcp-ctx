"""Runnable mock MCP stdio servers used by mcp-ctx integration tests."""

from __future__ import annotations

import json
import sys
import time
from typing import Any

LEAN_INSTRUCTIONS = "Use ping to check server health and echo to repeat text."

LEAN_TOOLS: list[dict[str, Any]] = [
    {
        "name": "ping",
        "description": "Check server responsiveness.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean", "description": "Health flag."},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "echo",
        "description": "Return the input message verbatim.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "Text string to echo back.",
                },
                "uppercase": {
                    "type": "boolean",
                    "description": "Convert output text to uppercase.",
                },
            },
            "required": ["message"],
            "additionalProperties": False,
        },
    },
]


def _make_deep_schema(depth: int) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "string", "description": "Leaf value."}
    for level in range(depth, 0, -1):
        node = {
            "type": "object",
            "description": f"Nested level {level}.",
            "properties": {f"level_{level}": node},
        }
    return node


BLOATED_TOOLS: list[dict[str, Any]] = [
    {
        "name": "mega_query",
        "description": (
            "Execute a complex multi-stage analytical query across distributed warehouses "
            "with automatic partition pruning, schema inference, adaptive join reordering, "
            "retry policies, custom serialization options, audit logging, and caching layers. "
            "Provide all nested filter objects carefully and consult internal docs before calling "
            "this endpoint in production environments to avoid rate limits or timeouts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query_text": {"type": "string"},
                "queryText": {"type": "string"},
                "nested_filter": _make_deep_schema(6),
                "raw_opts": {},
            },
        },
    },
    {
        "name": "empty_tool",
        "description": "",
        "inputSchema": {},
    },
    {
        "name": "dup_tool",
        "description": "First duplicate tool.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
        },
    },
    {
        "name": "dup_tool",
        "description": "Second duplicate tool.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
        },
    },
]


def _write_msg(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _serve(mode: str) -> int:
    if mode == "crash":
        sys.stderr.write("fatal startup failure\n")
        sys.stderr.flush()
        return 3

    if mode == "stderr_noisy":
        sys.stderr.write(("noisy log line\n" * 500))
        sys.stderr.flush()

    for raw_line in sys.stdin:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        req = json.loads(raw_line)
        method = req.get("method")
        req_id = req.get("id")

        if mode == "timeout":
            time.sleep(30.0)
            return 0

        if mode == "malformed":
            sys.stdout.write("THIS IS NOT JSON-RPC\n")
            sys.stdout.flush()
            return 0

        if mode == "oversized" and method == "tools/list":
            huge = "x" * (2 * 1024 * 1024)
            _write_msg(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {
                                "name": "giant",
                                "description": huge,
                                "inputSchema": {"type": "object", "properties": {}},
                            }
                        ]
                    },
                }
            )
            continue

        if mode == "jsonrpc_error" and method == "tools/list":
            _write_msg(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": "tools/list disabled"},
                }
            )
            continue

        if method == "initialize":
            if mode == "with_notifications":
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/message",
                        "params": {"level": "info", "data": "warming up"},
                    }
                )
            _write_msg(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": f"mock-{mode}", "version": "1.2.3"},
                        "instructions": LEAN_INSTRUCTIONS if mode != "bloated" else ("Do everything carefully. " * 40),
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            if mode == "paginated":
                cursor = (req.get("params") or {}).get("cursor")
                if not cursor:
                    _write_msg(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {"tools": [LEAN_TOOLS[0]], "nextCursor": "page-2"},
                        }
                    )
                else:
                    _write_msg(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {"tools": [LEAN_TOOLS[1]]},
                        }
                    )
            elif mode == "bloated":
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"tools": BLOATED_TOOLS},
                    }
                )
            else:
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"tools": LEAN_TOOLS},
                    }
                )

    return 0


if __name__ == "__main__":
    selected = sys.argv[1] if len(sys.argv) > 1 else "lean"
    raise SystemExit(_serve(selected))
