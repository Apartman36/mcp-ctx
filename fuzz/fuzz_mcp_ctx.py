#!/usr/bin/env python3
"""Atheris fuzz target for mcp-ctx analyzer and JSON-RPC line framing parsers.

Bounded, deterministic, zero side effects, zero filesystem/network/subprocess calls.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import atheris

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_REPO_ROOT / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

with atheris.instrument_imports():
    from mcp_ctx import analyzer, formatters, probe

_MAX_INPUT_BYTES = 8192


def _fuzz_jsonrpc_framing(fdp: atheris.FuzzedDataProvider) -> None:
    raw = fdp.ConsumeBytes(min(fdp.remaining_bytes(), 4096))
    max_cap = fdp.ConsumeIntInRange(16, 4096)

    try:
        parsed = probe.parse_jsonrpc_line(raw, max_bytes=max_cap)
    except (probe.PayloadTooLargeError, probe.MalformedJsonRpcError):
        parsed = None
    if parsed is not None:
        assert isinstance(parsed, dict)
        rpc_ver = parsed.get("jsonrpc")
        assert rpc_ver is None or rpc_ver == "2.0"

    try:
        msgs, rem, skipped = probe.extract_jsonrpc_messages(
            raw, max_line_bytes=max_cap, strict=fdp.ConsumeBool()
        )
    except (probe.PayloadTooLargeError, probe.MalformedJsonRpcError):
        pass
    else:
        assert len(rem) <= max_cap
        assert len(skipped) <= probe.MAX_SKIPPED_LINES
        for m in msgs:
            assert isinstance(m, dict)

    text = fdp.ConsumeUnicodeNoSurrogates(512)
    rss1 = probe.parse_proc_status_rss_mb(text)
    assert rss1 is None or rss1 >= 0.0
    rss2 = probe.parse_ps_rss_mb(text)
    assert rss2 is None or rss2 >= 0.0


def _fuzz_analyze_tools_payload(fdp: atheris.FuzzedDataProvider) -> None:
    raw_json = fdp.ConsumeBytes(min(fdp.remaining_bytes(), 4096))
    instructions = fdp.ConsumeUnicodeNoSurrogates(512)
    server_name = fdp.ConsumeUnicodeNoSurrogates(64)

    toks, tok_name = analyzer.estimate_tokens(instructions, tokenizer="heuristic")
    assert toks >= 0 and tok_name == "heuristic-bpe"

    if not raw_json:
        return
    try:
        payload = json.loads(raw_json.decode("utf-8", errors="ignore"))
    except Exception:
        return

    try:
        result = analyzer.analyze_tools_payload(
            payload,
            instructions=instructions,
            server_name=server_name,
            tokenizer="heuristic",
        )
    except analyzer.PayloadFormatError:
        return

    assert 0 <= result.hygiene.score <= 100
    assert result.hygiene.grade in ("A", "B", "C", "D")
    assert result.total_tokens == result.tools_tokens + result.instructions_tokens
    assert result.total_tokens >= 0
    assert result.tool_count == len(result.tools)
    assert len(result.recommendations) <= 3

    # Exercise text and markdown formatters on arbitrary analyzed results
    txt = formatters.format_analysis_text(result)
    md = formatters.format_analysis_markdown(result)
    assert isinstance(txt, str) and len(txt) > 0
    assert isinstance(md, str) and len(md) > 0


def test_one_input(data: bytes) -> None:
    if len(data) > _MAX_INPUT_BYTES:
        data = data[:_MAX_INPUT_BYTES]
    fdp = atheris.FuzzedDataProvider(data)
    mode = fdp.ConsumeIntInRange(0, 1)
    if mode == 0:
        _fuzz_jsonrpc_framing(fdp)
    else:
        _fuzz_analyze_tools_payload(fdp)


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
