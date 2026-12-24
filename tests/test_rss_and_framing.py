"""Unit tests for JSON-RPC framing parsers, RSS helpers, and command splitting."""

from __future__ import annotations

import os

import pytest

from mcp_ctx.probe import (
    MalformedJsonRpcError,
    PayloadTooLargeError,
    extract_jsonrpc_messages,
    get_process_rss_mb,
    parse_jsonrpc_line,
    parse_proc_status_rss_mb,
    parse_ps_rss_mb,
    split_command,
)


def test_parse_jsonrpc_line_valid_and_blank() -> None:
    assert parse_jsonrpc_line(b"   \r\n") is None
    assert parse_jsonrpc_line("") is None
    msg = parse_jsonrpc_line(b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n')
    assert msg is not None and msg["id"] == 1


def test_parse_jsonrpc_line_rejects_bad_inputs() -> None:
    with pytest.raises(PayloadTooLargeError):
        parse_jsonrpc_line(b'{"jsonrpc":"2.0"}', max_bytes=5)

    with pytest.raises(MalformedJsonRpcError):
        parse_jsonrpc_line(b"\xff\xfe\xfd")

    with pytest.raises(MalformedJsonRpcError):
        parse_jsonrpc_line(b"{not-json")

    with pytest.raises(MalformedJsonRpcError):
        parse_jsonrpc_line(b"[1, 2, 3]")

    with pytest.raises(MalformedJsonRpcError):
        parse_jsonrpc_line(b'{"jsonrpc":"1.0","id":1}')


def test_extract_jsonrpc_messages_streaming_and_noise() -> None:
    buf = (
        b"startup banner noise\n"
        b'{"jsonrpc":"2.0","id":1,"result":{}}\n'
        b"\n"
        b'{"jsonrpc":"2.0","id":2,"result":{"tools":[]}}\n'
        b'{"jsonrpc":"2.0","id":3'
    )
    msgs, rem, skipped = extract_jsonrpc_messages(buf, strict=False)
    assert len(msgs) == 2
    assert [m["id"] for m in msgs] == [1, 2]
    assert rem == b'{"jsonrpc":"2.0","id":3'
    assert skipped == ["startup banner noise"]

    with pytest.raises(MalformedJsonRpcError):
        extract_jsonrpc_messages(buf, strict=True)


def test_extract_jsonrpc_messages_enforces_line_and_remainder_cap() -> None:
    with pytest.raises(PayloadTooLargeError):
        extract_jsonrpc_messages(b"x" * 200 + b"\n", max_line_bytes=100)

    with pytest.raises(PayloadTooLargeError):
        extract_jsonrpc_messages(b"x" * 200, max_line_bytes=100)


def test_parse_proc_status_rss_mb() -> None:
    sample = "Name:\tpython3\nVmPeak:\t102400 kB\nVmRSS:\t24576 kB\nThreads:\t2\n"
    assert parse_proc_status_rss_mb(sample) == 24.0
    assert parse_proc_status_rss_mb("Name:\tpython3\n") is None
    assert parse_proc_status_rss_mb("VmRSS:\tnotanumber kB\n") is None


def test_parse_ps_rss_mb() -> None:
    assert parse_ps_rss_mb("  32768 \n") == 32.0
    assert parse_ps_rss_mb("\n  1024\n") == 1.0
    assert parse_ps_rss_mb("") is None
    assert parse_ps_rss_mb("RSS\n") is None


def test_get_process_rss_mb_current_process() -> None:
    rss = get_process_rss_mb(os.getpid())
    assert rss is not None and rss > 0.0
    assert get_process_rss_mb(-1) is None
    assert get_process_rss_mb(0) is None


def test_split_command_posix_and_windows_paths() -> None:
    posix_tokens = split_command("/usr/bin/python3 -m mcp_srv --label 'hello world'", posix=True)
    assert posix_tokens == ["/usr/bin/python3", "-m", "mcp_srv", "--label", "hello world"]

    win_tokens = split_command(
        r'"C:\Program Files\Python311\python.exe" C:\tmp\srv.py --profile core',
        posix=False,
    )
    assert win_tokens == [
        r"C:\Program Files\Python311\python.exe",
        r"C:\tmp\srv.py",
        "--profile",
        "core",
    ]

    with pytest.raises(ValueError):
        split_command("   ")
