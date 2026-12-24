"""Unit tests for token estimation, schema hygiene auditing, and comparison."""

from __future__ import annotations

import pytest

from mcp_ctx.analyzer import (
    PayloadFormatError,
    analyze_tools_payload,
    compare_analyses,
    estimate_tokens,
    extract_tools_and_instructions,
)
from tests.mock_servers import BLOATED_TOOLS, LEAN_INSTRUCTIONS, LEAN_TOOLS


def test_estimate_tokens_empty_and_basic_prose() -> None:
    toks, name = estimate_tokens("", tokenizer="heuristic")
    assert toks == 0
    assert name == "heuristic-bpe"

    text = "Measure any MCP server context token tax in 3 seconds with zero runtime dependencies."
    toks2, name2 = estimate_tokens(text, tokenizer="heuristic")
    assert name2 == "heuristic-bpe"
    assert 12 <= toks2 <= 26


def test_estimate_tokens_unicode_and_json() -> None:
    ascii_toks, _ = estimate_tokens("hello world", tokenizer="heuristic")
    cyrillic_toks, _ = estimate_tokens("привет мир тест", tokenizer="heuristic")
    assert ascii_toks >= 2
    assert cyrillic_toks >= 4

    schema_str = '{"type":"object","properties":{"x":{"type":"integer","description":"X coord"}}}'
    json_toks, _ = estimate_tokens(schema_str, tokenizer="heuristic")
    assert 15 <= json_toks <= 30


def test_estimate_tokens_invalid_mode() -> None:
    with pytest.raises(ValueError):
        estimate_tokens("hello", tokenizer="unknown")


def test_extract_payload_shapes() -> None:
    tools1, _, _, _, _ = extract_tools_and_instructions(LEAN_TOOLS)
    assert len(tools1) == 2

    tools2, inst2, name2, ver2, _ = extract_tools_and_instructions(
        {
            "serverInfo": {"name": "srv", "version": "2.0"},
            "instructions": "Be brief.",
            "tools": LEAN_TOOLS,
        }
    )
    assert len(tools2) == 2
    assert inst2 == "Be brief."
    assert name2 == "srv"
    assert ver2 == "2.0"

    tools3, _, _, _, _ = extract_tools_and_instructions(
        {"jsonrpc": "2.0", "id": 2, "result": {"tools": LEAN_TOOLS}}
    )
    assert len(tools3) == 2


def test_extract_payload_rejects_invalid_shapes() -> None:
    for bad in ("string", 123, {"no_tools": []}, {"tools": "not-a-list"}, ["not-a-dict"]):
        with pytest.raises(PayloadFormatError):
            extract_tools_and_instructions(bad)


def test_analyze_lean_tools_earns_grade_a() -> None:
    res = analyze_tools_payload(
        LEAN_TOOLS,
        instructions=LEAN_INSTRUCTIONS,
        server_name="lean-srv",
        tokenizer="heuristic",
    )
    assert res.tool_count == 2
    assert res.total_tokens == res.tools_tokens + res.instructions_tokens
    assert res.hygiene.score == 100
    assert res.hygiene.grade == "A"
    assert res.hygiene.missing_description_count == 0
    assert res.hygiene.bloated_tool_description_count == 0
    assert res.hygiene.deep_schema_count == 0
    assert res.hygiene.empty_schema_count == 0
    assert res.context_budget.pct_8k < 5.0
    assert res.context_budget.remaining_8k == 8192 - res.total_tokens
    assert res.tools[0].total_tokens >= res.tools[1].total_tokens
    assert any(t.has_output_schema and t.output_schema_tokens > 0 for t in res.tools)
    assert len(res.recommendations) >= 1


def test_analyze_bloated_tools_flags_all_hygiene_defects() -> None:
    res = analyze_tools_payload(
        BLOATED_TOOLS,
        instructions="Do everything carefully. " * 40,
        server_name="bloated-srv",
        tokenizer="heuristic",
    )
    h = res.hygiene
    assert h.score < 60
    assert h.grade == "D"
    assert h.missing_tool_description_count == 1
    assert h.bloated_tool_description_count == 1
    assert h.deep_schema_count == 1
    assert h.empty_schema_count == 1
    assert h.duplicate_tool_names == ["dup_tool"]
    assert h.overlapping_param_count == 1
    assert h.missing_description_count >= 5
    assert h.untyped_param_count >= 1
    assert len(res.recommendations) == 3


def test_analyze_empty_tools_list() -> None:
    res = analyze_tools_payload([], server_name="empty", tokenizer="heuristic")
    assert res.tool_count == 0
    assert res.hygiene.score == 0
    assert res.hygiene.grade == "D"
    assert any(i.code == "no_tools" for i in res.hygiene.issues)


def test_analyze_adversarial_deep_recursion_does_not_crash() -> None:
    node: dict[str, object] = {"type": "string", "description": "leaf"}
    for i in range(120):
        node = {"type": "object", "description": f"d{i}", "properties": {"p": node}}
    res = analyze_tools_payload(
        [{"name": "deep", "description": "deep tool", "inputSchema": node}],
        tokenizer="heuristic",
    )
    assert res.tool_count == 1
    assert res.hygiene.deep_schema_count == 1
    assert res.tools[0].max_schema_depth <= 65


def test_analyze_large_context_budget_deduction() -> None:
    big_tools = [
        {
            "name": f"tool_{i}",
            "description": "Compact description for tool.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    f"param_{j}": {
                        "type": "string",
                        "description": f"Parameter {j} controlling behavior for operation {i}.",
                    }
                    for j in range(15)
                },
            },
        }
        for i in range(40)
    ]
    res = analyze_tools_payload(big_tools, tokenizer="heuristic")
    assert res.total_tokens > 8192
    assert res.context_budget.pct_8k > 100.0
    assert res.context_budget.remaining_8k == 0
    assert "high_context_tax" in res.hygiene.deductions or "extreme_context_tax" in res.hygiene.deductions


def test_compare_analyses_deltas() -> None:
    a = analyze_tools_payload(LEAN_TOOLS, instructions=LEAN_INSTRUCTIONS, tokenizer="heuristic")
    b = analyze_tools_payload(BLOATED_TOOLS, instructions="Extra " * 50, tokenizer="heuristic")
    comp = compare_analyses("lean", a, "bloated", b)
    assert comp["label_a"] == "lean"
    assert comp["label_b"] == "bloated"
    assert comp["metrics"]["total_tokens"]["delta"] == b.total_tokens - a.total_tokens
    assert comp["metrics"]["total_tokens"]["pct"] > 0
    assert comp["metrics"]["hygiene_score"]["delta"] < 0
