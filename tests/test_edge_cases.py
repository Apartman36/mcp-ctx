"""Additional edge-case tests for analyzer, formatters, CLI, and fuzz target safety."""

from __future__ import annotations

import io
import json
import sys
from unittest import mock

import pytest

from mcp_ctx import __version__
from mcp_ctx.analyzer import (
    analyze_tools_payload,
    compare_analyses,
    estimate_tokens,
)
from mcp_ctx.cli import evaluate_gates, main
from mcp_ctx.formatters import (
    format_analysis_markdown,
    format_analysis_text,
    format_comparison_markdown,
    format_comparison_text,
)
from mcp_ctx.probe import ProbeResult
from tests.mock_servers import LEAN_INSTRUCTIONS, LEAN_TOOLS


def test_version_string_is_semver() -> None:
    parts = __version__.split(".")
    assert len(parts) == 3 and all(p.isdigit() for p in parts)


def test_estimate_tokens_tiktoken_missing_raises_or_falls_back() -> None:
    with mock.patch("mcp_ctx.analyzer._get_tiktoken_encoder", return_value=None):
        toks, name = estimate_tokens("hello world", tokenizer="auto")
        assert toks >= 2 and name == "heuristic-bpe"

        with pytest.raises(RuntimeError):
            estimate_tokens("hello world", tokenizer="tiktoken")

        with pytest.raises(RuntimeError):
            estimate_tokens("", tokenizer="tiktoken")


def test_estimate_tokens_with_mocked_tiktoken() -> None:
    class _FakeEncoder:
        def encode(self, text: str, disallowed_special: tuple[str, ...] = ()) -> list[int]:
            return [1] * len(text.split())

    with mock.patch("mcp_ctx.analyzer._get_tiktoken_encoder", return_value=_FakeEncoder()):
        toks, name = estimate_tokens("one two three", tokenizer="auto")
        assert toks == 3
        assert name == "tiktoken:cl100k_base"

        zero, name0 = estimate_tokens("", tokenizer="tiktoken")
        assert zero == 0
        assert name0 == "tiktoken:cl100k_base"


def test_analyze_combinators_and_array_item_properties() -> None:
    tools = [
        {
            "name": "batch_action",
            "description": "Run a sequence of actions.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "description": "Ordered list of step objects.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "op": {"type": "string", "description": "Operation name."},
                                "target": {"type": "string"},
                            },
                        },
                    },
                    "filter": {
                        "description": "Either id or pattern.",
                        "anyOf": [
                            {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "integer", "description": "Numeric ID."},
                                },
                            },
                            {
                                "type": "object",
                                "properties": {
                                    "pattern": {"type": "string"},
                                },
                            },
                        ],
                    },
                },
            },
        }
    ]
    res = analyze_tools_payload(tools, tokenizer="heuristic")
    assert res.tool_count == 1
    assert res.hygiene.total_params == 6
    assert res.hygiene.missing_description_count == 2
    assert any("target" in p for p in res.tools[0].missing_desc_params)
    assert any("pattern" in p for p in res.tools[0].missing_desc_params)


def test_analyze_bloated_param_description_issue() -> None:
    tools = [
        {
            "name": "verbose_param",
            "description": "Short tool description.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Very long explanation. " * 20,
                    }
                },
            },
        }
    ]
    res = analyze_tools_payload(tools, tokenizer="heuristic")
    assert any(i.code == "bloated_param_description" for i in res.hygiene.issues)


def test_analyze_unnamed_tool_and_non_dict_property() -> None:
    tools = [
        {
            "name": "",
            "description": "No name tool.",
            "inputSchema": {
                "type": "object",
                "properties": {"weird": "not-a-dict"},
            },
        }
    ]
    res = analyze_tools_payload(tools, tokenizer="heuristic")
    assert res.tools[0].name == "<unnamed_0>"
    assert res.hygiene.missing_description_count == 1
    assert res.hygiene.untyped_param_count == 1


def test_analyze_preserves_server_info_from_payload() -> None:
    payload = {
        "serverInfo": {"name": "custom-srv", "version": "9.0.1"},
        "protocolVersion": "2025-11-25",
        "instructions": "Keep calls minimal.",
        "tools": LEAN_TOOLS,
    }
    res = analyze_tools_payload(payload, tokenizer="heuristic")
    assert res.server_name == "custom-srv"
    assert res.server_version == "9.0.1"
    assert res.protocol_version == "2025-11-25"
    as_dict = res.to_dict()
    assert as_dict["server_name"] == "custom-srv"
    assert as_dict["hygiene"]["grade"] == "A"


def test_evaluate_gates_pass_and_fail_combinations() -> None:
    res = analyze_tools_payload(LEAN_TOOLS, instructions=LEAN_INSTRUCTIONS, tokenizer="heuristic")
    g_pass = evaluate_gates(
        res,
        fail_over_tokens=res.total_tokens + 10,
        fail_missing_descriptions=True,
        fail_below_score=90,
    )
    assert g_pass["passed"] is True
    assert g_pass["failures"] == []

    g_fail = evaluate_gates(res, fail_below_score=101)
    assert g_fail["passed"] is False
    assert len(g_fail["failures"]) == 1


def test_formatters_without_probe_have_no_em_dash_or_runtime_crash() -> None:
    a = analyze_tools_payload(LEAN_TOOLS, instructions=LEAN_INSTRUCTIONS, tokenizer="heuristic")
    b = analyze_tools_payload(LEAN_TOOLS[:1], instructions="", tokenizer="heuristic")

    txt = format_analysis_text(a)
    md = format_analysis_markdown(a)
    comp = compare_analyses("full", a, "minimal", b)
    ctxt = format_comparison_text(comp)
    cmd = format_comparison_markdown(comp)

    for rendered in (txt, md, ctxt, cmd):
        assert "\u2014" not in rendered
        assert len(rendered) > 50
    assert "Cold start" not in ctxt


def test_cli_inspect_from_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    payload_str = json.dumps({"serverInfo": {"name": "piped-srv"}, "tools": LEAN_TOOLS})
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload_str))
    rc = main(["inspect", "-", "--json", "--tokenizer", "heuristic"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["analysis"]["server_name"] == "piped-srv"
    assert doc["analysis"]["tool_count"] == 2


def test_cli_invalid_max_payload_mb(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["audit", "--max-payload-mb", "0", "--", sys.executable, "-c", "pass"])
    assert rc == 2
    assert "must be positive" in capsys.readouterr().err


def test_probe_result_to_dict_omits_raw_tools_and_instructions() -> None:
    pr = ProbeResult(
        command=["python", "srv.py"],
        server_name="srv",
        server_version="1.0",
        protocol_version="2024-11-05",
        instructions="hello",
        tools=LEAN_TOOLS,
        initialize_ms=10.5,
        tools_list_ms=2.3,
        cold_start_ms=12.8,
        rss_mb=18.25,
        tools_json_bytes=512,
        tools_json_chars=512,
        instructions_chars=5,
        raw_tools_response_bytes=560,
    )
    d = pr.to_dict()
    assert "tools" not in d
    assert "instructions" not in d
    assert d["rss_mb"] == 18.25
    assert d["cold_start_ms"] == 12.8


def test_py_typed_marker_exists() -> None:
    from pathlib import Path

    import mcp_ctx

    assert (Path(mcp_ctx.__file__).resolve().parent / "py.typed").is_file()
