"""Human-readable terminal and GitHub-flavored Markdown formatters for mcp-ctx."""

from __future__ import annotations

from typing import Any

from mcp_ctx.analyzer import AnalysisResult
from mcp_ctx.probe import ProbeResult


def _fmt_int(val: int) -> str:
    return f"{val:,}"


def _fmt_delta(entry: dict[str, Any], unit: str = "", is_float: bool = False) -> str:
    delta = entry.get("delta")
    pct = entry.get("pct")
    if delta is None:
        return "n/a"
    sign = "+" if delta > 0 else ""
    num = f"{sign}{delta:.2f}" if is_float else f"{sign}{int(delta):,}"
    suffix = f" {unit}" if unit else ""
    if pct is not None:
        psign = "+" if pct > 0 else ""
        return f"{num}{suffix} ({psign}{pct:.1f}%)"
    return f"{num}{suffix}"


def _fmt_val(val: Any, unit: str = "", is_float: bool = False) -> str:
    if val is None:
        return "n/a"
    if is_float:
        return f"{val:.2f}{(' ' + unit) if unit else ''}"
    return f"{int(val):,}{(' ' + unit) if unit else ''}"


def format_analysis_text(
    analysis: AnalysisResult,
    probe: ProbeResult | None = None,
    gates: dict[str, Any] | None = None,
) -> str:
    """Format a crisp plain-text terminal report."""
    lines: list[str] = []
    ver_part = f" v{analysis.server_version}" if analysis.server_version else ""
    proto_part = f" | protocol {analysis.protocol_version}" if analysis.protocol_version else ""
    lines.append(
        f"mcp-ctx audit: {analysis.server_name}{ver_part}{proto_part} | tokenizer: {analysis.tokenizer}"
    )
    lines.append("-" * 78)

    if probe is not None:
        rss_str = f"{probe.rss_mb:.2f} MB" if probe.rss_mb is not None else "n/a"
        lines.append(
            f"Runtime : cold start {probe.cold_start_ms:.2f} ms "
            f"(init {probe.initialize_ms:.2f} ms, tools/list {probe.tools_list_ms:.2f} ms) | RSS {rss_str}"
        )

    lines.append(
        f"Context : {_fmt_int(analysis.total_tokens)} tok total "
        f"({_fmt_int(analysis.tools_tokens)} tools + {_fmt_int(analysis.instructions_tokens)} instructions) "
        f"| {analysis.tool_count} tools | {_fmt_int(analysis.tools_json_bytes)} B JSON"
    )
    b = analysis.context_budget
    lines.append(
        f"Budget  : 8K={b.pct_8k:.1f}% ({_fmt_int(b.remaining_8k)} left) | "
        f"16K={b.pct_16k:.1f}% ({_fmt_int(b.remaining_16k)} left) | "
        f"32K={b.pct_32k:.1f}% ({_fmt_int(b.remaining_32k)} left)"
    )

    h = analysis.hygiene
    lines.append(
        f"Hygiene : {h.score}/100 (Grade {h.grade}) | params={h.total_params} | "
        f"missing_desc={h.missing_description_count} | bloated_desc={h.bloated_tool_description_count} | "
        f"deep_schema={h.deep_schema_count} | empty_schema={h.empty_schema_count}"
    )

    if analysis.tools:
        lines.append("")
        name_w = max(12, min(32, max(len(t.name) for t in analysis.tools)))
        header = (
            f"{'Tool':<{name_w}}  {'Total':>6}  {'Desc':>5}  {'InSch':>6}  "
            f"{'OutSch':>6}  {'Share':>6}  {'Par':>3}  {'Miss':>4}  {'Dep':>3}"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for t in analysis.tools:
            disp_name = t.name if len(t.name) <= name_w else t.name[: name_w - 3] + "..."
            lines.append(
                f"{disp_name:<{name_w}}  {t.total_tokens:>6}  {t.description_tokens:>5}  "
                f"{t.input_schema_tokens:>6}  {t.output_schema_tokens:>6}  "
                f"{t.pct_of_total:>5.1f}%  {t.param_count:>3}  "
                f"{len(t.missing_desc_params):>4}  {t.max_schema_depth:>3}"
            )

    if analysis.recommendations:
        lines.append("")
        lines.append("Top Recommendations:")
        for idx, rec in enumerate(analysis.recommendations, 1):
            lines.append(f"  {idx}. {rec}")

    if gates is not None and not gates.get("passed", True):
        lines.append("")
        lines.append("CI Gates FAILED:")
        for reason in gates.get("failures", []):
            lines.append(f"  - {reason}")

    return "\n".join(lines)


def format_analysis_markdown(
    analysis: AnalysisResult,
    probe: ProbeResult | None = None,
    gates: dict[str, Any] | None = None,
) -> str:
    """Format a GitHub-flavored Markdown audit report."""
    ver_part = f" `v{analysis.server_version}`" if analysis.server_version else ""
    lines: list[str] = [
        f"### MCP Context Audit: `{analysis.server_name}`{ver_part}",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Tools | {analysis.tool_count} |",
        f"| Total Context Tax | **{_fmt_int(analysis.total_tokens)} tokens** ({_fmt_int(analysis.tools_tokens)} tools + {_fmt_int(analysis.instructions_tokens)} instructions) |",
        f"| Tools JSON Payload | {_fmt_int(analysis.tools_json_bytes)} bytes ({_fmt_int(analysis.tools_json_chars)} chars) |",
        f"| Local-LLM Budget (8K / 16K / 32K) | {analysis.context_budget.pct_8k:.1f}% / {analysis.context_budget.pct_16k:.1f}% / {analysis.context_budget.pct_32k:.1f}% |",
        f"| Schema Hygiene | **{analysis.hygiene.score}/100 (Grade {analysis.hygiene.grade})** |",
        f"| Missing Param Descriptions | {analysis.hygiene.missing_description_count} / {analysis.hygiene.total_params} |",
        f"| Tokenizer | `{analysis.tokenizer}` |",
    ]

    if probe is not None:
        rss_str = f"{probe.rss_mb:.2f} MB" if probe.rss_mb is not None else "n/a"
        lines.extend(
            [
                f"| Cold Start (`initialize` + `tools/list`) | {probe.cold_start_ms:.2f} ms ({probe.initialize_ms:.2f} ms + {probe.tools_list_ms:.2f} ms) |",
                f"| Process RSS RAM | {rss_str} |",
            ]
        )

    if analysis.tools:
        lines.extend(
            [
                "",
                "#### Per-Tool Breakdown",
                "",
                "| Tool | Total tok | Desc tok | Input Schema tok | Output Schema tok | Share | Params | Missing Desc | Depth |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for t in analysis.tools:
            lines.append(
                f"| `{t.name}` | {t.total_tokens} | {t.description_tokens} | "
                f"{t.input_schema_tokens} | {t.output_schema_tokens} | {t.pct_of_total:.1f}% | "
                f"{t.param_count} | {len(t.missing_desc_params)} | {t.max_schema_depth} |"
            )

    if analysis.recommendations:
        lines.extend(["", "#### Top Recommendations", ""])
        for idx, rec in enumerate(analysis.recommendations, 1):
            lines.append(f"{idx}. {rec}")

    if gates is not None and not gates.get("passed", True):
        lines.extend(["", "#### CI Gates Failed", ""])
        for reason in gates.get("failures", []):
            lines.append(f"- {reason}")

    return "\n".join(lines)


def format_comparison_text(comparison: dict[str, Any]) -> str:
    """Format a side-by-side plain-text comparison table."""
    la = comparison["label_a"]
    lb = comparison["label_b"]
    m = comparison["metrics"]
    ha_grade = comparison["a"]["analysis"]["hygiene"]["grade"]
    hb_grade = comparison["b"]["analysis"]["hygiene"]["grade"]

    rows: list[tuple[str, str, str, str]] = [
        ("Tools", _fmt_val(m["tool_count"]["a"]), _fmt_val(m["tool_count"]["b"]), _fmt_delta(m["tool_count"])),
        ("Total tokens", _fmt_val(m["total_tokens"]["a"], "tok"), _fmt_val(m["total_tokens"]["b"], "tok"), _fmt_delta(m["total_tokens"], "tok")),
        ("Tools tokens", _fmt_val(m["tools_tokens"]["a"], "tok"), _fmt_val(m["tools_tokens"]["b"], "tok"), _fmt_delta(m["tools_tokens"], "tok")),
        ("Instructions tokens", _fmt_val(m["instructions_tokens"]["a"], "tok"), _fmt_val(m["instructions_tokens"]["b"], "tok"), _fmt_delta(m["instructions_tokens"], "tok")),
        ("Tools JSON bytes", _fmt_val(m["tools_json_bytes"]["a"], "B"), _fmt_val(m["tools_json_bytes"]["b"], "B"), _fmt_delta(m["tools_json_bytes"], "B")),
        ("8K context tax", f"{m['pct_8k']['a']:.1f}%", f"{m['pct_8k']['b']:.1f}%", _fmt_delta(m["pct_8k"], "pp", is_float=True)),
        ("16K context tax", f"{m['pct_16k']['a']:.1f}%", f"{m['pct_16k']['b']:.1f}%", _fmt_delta(m["pct_16k"], "pp", is_float=True)),
        ("32K context tax", f"{m['pct_32k']['a']:.1f}%", f"{m['pct_32k']['b']:.1f}%", _fmt_delta(m["pct_32k"], "pp", is_float=True)),
        (
            "Hygiene score",
            f"{m['hygiene_score']['a']}/100 ({ha_grade})",
            f"{m['hygiene_score']['b']}/100 ({hb_grade})",
            _fmt_delta(m["hygiene_score"]),
        ),
        ("Missing param desc", _fmt_val(m["missing_descriptions"]["a"]), _fmt_val(m["missing_descriptions"]["b"]), _fmt_delta(m["missing_descriptions"])),
    ]

    if "cold_start_ms" in m:
        rows.extend(
            [
                ("Cold start", _fmt_val(m["cold_start_ms"]["a"], "ms", is_float=True), _fmt_val(m["cold_start_ms"]["b"], "ms", is_float=True), _fmt_delta(m["cold_start_ms"], "ms", is_float=True)),
                ("Initialize", _fmt_val(m["initialize_ms"]["a"], "ms", is_float=True), _fmt_val(m["initialize_ms"]["b"], "ms", is_float=True), _fmt_delta(m["initialize_ms"], "ms", is_float=True)),
                ("tools/list", _fmt_val(m["tools_list_ms"]["a"], "ms", is_float=True), _fmt_val(m["tools_list_ms"]["b"], "ms", is_float=True), _fmt_delta(m["tools_list_ms"], "ms", is_float=True)),
                ("Process RSS", _fmt_val(m["rss_mb"]["a"], "MB", is_float=True), _fmt_val(m["rss_mb"]["b"], "MB", is_float=True), _fmt_delta(m["rss_mb"], "MB", is_float=True)),
            ]
        )

    c0 = max(len("Metric"), *(len(r[0]) for r in rows))
    c1 = max(len(la), *(len(r[1]) for r in rows))
    c2 = max(len(lb), *(len(r[2]) for r in rows))
    c3 = max(len("Delta (B vs A)"), *(len(r[3]) for r in rows))

    lines = [
        f"mcp-ctx compare: {la} vs {lb} | tokenizer: {comparison['tokenizer']}",
        "-" * (c0 + c1 + c2 + c3 + 9),
        f"{'Metric':<{c0}} | {la:>{c1}} | {lb:>{c2}} | {'Delta (B vs A)':>{c3}}",
        f"{'-' * c0}-+-{'-' * c1}-+-{'-' * c2}-+-{'-' * c3}",
    ]
    for r in rows:
        lines.append(f"{r[0]:<{c0}} | {r[1]:>{c1}} | {r[2]:>{c2}} | {r[3]:>{c3}}")
    return "\n".join(lines)


def format_comparison_markdown(comparison: dict[str, Any]) -> str:
    """Format a GitHub-flavored Markdown comparison table."""
    la = comparison["label_a"]
    lb = comparison["label_b"]
    m = comparison["metrics"]
    ha_grade = comparison["a"]["analysis"]["hygiene"]["grade"]
    hb_grade = comparison["b"]["analysis"]["hygiene"]["grade"]

    lines = [
        f"### MCP Context Comparison: `{la}` vs `{lb}`",
        "",
        f"| Metric | `{la}` | `{lb}` | Delta (`{lb}` vs `{la}`) |",
        "| :--- | ---: | ---: | ---: |",
        f"| Tools | {_fmt_val(m['tool_count']['a'])} | {_fmt_val(m['tool_count']['b'])} | {_fmt_delta(m['tool_count'])} |",
        f"| Total context tokens | **{_fmt_val(m['total_tokens']['a'], 'tok')}** | **{_fmt_val(m['total_tokens']['b'], 'tok')}** | {_fmt_delta(m['total_tokens'], 'tok')} |",
        f"| Tools schema tokens | {_fmt_val(m['tools_tokens']['a'], 'tok')} | {_fmt_val(m['tools_tokens']['b'], 'tok')} | {_fmt_delta(m['tools_tokens'], 'tok')} |",
        f"| Instructions tokens | {_fmt_val(m['instructions_tokens']['a'], 'tok')} | {_fmt_val(m['instructions_tokens']['b'], 'tok')} | {_fmt_delta(m['instructions_tokens'], 'tok')} |",
        f"| Tools JSON payload | {_fmt_val(m['tools_json_bytes']['a'], 'B')} | {_fmt_val(m['tools_json_bytes']['b'], 'B')} | {_fmt_delta(m['tools_json_bytes'], 'B')} |",
        f"| 8K context tax | {m['pct_8k']['a']:.1f}% | {m['pct_8k']['b']:.1f}% | {_fmt_delta(m['pct_8k'], 'pp', is_float=True)} |",
        f"| 16K context tax | {m['pct_16k']['a']:.1f}% | {m['pct_16k']['b']:.1f}% | {_fmt_delta(m['pct_16k'], 'pp', is_float=True)} |",
        f"| 32K context tax | {m['pct_32k']['a']:.1f}% | {m['pct_32k']['b']:.1f}% | {_fmt_delta(m['pct_32k'], 'pp', is_float=True)} |",
        f"| Schema hygiene | {m['hygiene_score']['a']}/100 ({ha_grade}) | {m['hygiene_score']['b']}/100 ({hb_grade}) | {_fmt_delta(m['hygiene_score'])} |",
        f"| Missing param descriptions | {_fmt_val(m['missing_descriptions']['a'])} | {_fmt_val(m['missing_descriptions']['b'])} | {_fmt_delta(m['missing_descriptions'])} |",
    ]

    if "cold_start_ms" in m:
        lines.extend(
            [
                f"| Cold start (`initialize` + `tools/list`) | {_fmt_val(m['cold_start_ms']['a'], 'ms', is_float=True)} | {_fmt_val(m['cold_start_ms']['b'], 'ms', is_float=True)} | {_fmt_delta(m['cold_start_ms'], 'ms', is_float=True)} |",
                f"| Initialize | {_fmt_val(m['initialize_ms']['a'], 'ms', is_float=True)} | {_fmt_val(m['initialize_ms']['b'], 'ms', is_float=True)} | {_fmt_delta(m['initialize_ms'], 'ms', is_float=True)} |",
                f"| `tools/list` | {_fmt_val(m['tools_list_ms']['a'], 'ms', is_float=True)} | {_fmt_val(m['tools_list_ms']['b'], 'ms', is_float=True)} | {_fmt_delta(m['tools_list_ms'], 'ms', is_float=True)} |",
                f"| Process RSS RAM | {_fmt_val(m['rss_mb']['a'], 'MB', is_float=True)} | {_fmt_val(m['rss_mb']['b'], 'MB', is_float=True)} | {_fmt_delta(m['rss_mb'], 'MB', is_float=True)} |",
            ]
        )

    lines.extend(["", f"*Tokenizer: `{comparison['tokenizer']}`*"])
    return "\n".join(lines)
