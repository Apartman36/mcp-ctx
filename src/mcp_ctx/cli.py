"""Command-line interface for mcp-ctx."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from mcp_ctx import __version__
from mcp_ctx.analyzer import (
    AnalysisResult,
    PayloadFormatError,
    analyze_tools_payload,
    compare_analyses,
)
from mcp_ctx.formatters import (
    format_analysis_markdown,
    format_analysis_text,
    format_comparison_markdown,
    format_comparison_text,
)
from mcp_ctx.probe import (
    DEFAULT_MAX_LINE_BYTES,
    DEFAULT_TIMEOUT,
    ProbeError,
    ProbeResult,
    probe_stdio_server,
    split_command,
)


def evaluate_gates(
    analysis: AnalysisResult,
    *,
    fail_over_tokens: int | None = None,
    fail_missing_descriptions: bool = False,
    fail_below_score: int | None = None,
) -> dict[str, Any]:
    """Evaluate optional CI gate thresholds against an AnalysisResult."""
    failures: list[str] = []

    if fail_over_tokens is not None and analysis.total_tokens > fail_over_tokens:
        failures.append(
            f"Total context tokens {analysis.total_tokens} exceeded --fail-over-tokens limit {fail_over_tokens}."
        )

    if fail_missing_descriptions and (
        analysis.hygiene.missing_description_count > 0
        or analysis.hygiene.missing_tool_description_count > 0
    ):
        failures.append(
            "Missing descriptions detected "
            f"(params: {analysis.hygiene.missing_description_count}, "
            f"tools: {analysis.hygiene.missing_tool_description_count})."
        )

    if fail_below_score is not None and analysis.hygiene.score < fail_below_score:
        failures.append(
            f"Hygiene score {analysis.hygiene.score} is below --fail-below-score limit {fail_below_score}."
        )

    return {
        "passed": len(failures) == 0,
        "failures": failures,
    }


def _add_output_and_gate_flags(parser: argparse.ArgumentParser, *, include_gates: bool) -> None:
    fmt = parser.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="Output structured JSON report")
    fmt.add_argument("--markdown", action="store_true", help="Output GitHub-flavored Markdown report")
    parser.add_argument(
        "--tokenizer",
        choices=("auto", "heuristic", "tiktoken"),
        default="auto",
        help="Token counting backend (default: auto, uses tiktoken if installed else zero-dep heuristic)",
    )
    if include_gates:
        parser.add_argument(
            "--fail-over-tokens",
            type=int,
            default=None,
            metavar="N",
            help="Exit with code 1 if total context tokens exceed N",
        )
        parser.add_argument(
            "--fail-missing-descriptions",
            action="store_true",
            help="Exit with code 1 if any tool or parameter is missing a description",
        )
        parser.add_argument(
            "--fail-below-score",
            type=int,
            default=None,
            metavar="N",
            help="Exit with code 1 if schema hygiene score (0-100) is below N",
        )


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level mcp-ctx argparse parser."""
    parser = argparse.ArgumentParser(
        prog="mcp-ctx",
        description="Measure any MCP server's real context token tax, cold start, RAM, and schema hygiene.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"mcp-ctx {__version__}",
    )

    sub = parser.add_subparsers(dest="subcommand", required=True)

    # audit
    p_audit = sub.add_parser(
        "audit",
        help="Probe a live MCP stdio server and audit token cost, latency, RAM, and schema hygiene",
    )
    p_audit.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Probe timeout in seconds (default: {DEFAULT_TIMEOUT:g})",
    )
    p_audit.add_argument(
        "--max-payload-mb",
        type=float,
        default=DEFAULT_MAX_LINE_BYTES / (1024 * 1024),
        help="Maximum single JSON-RPC line / response size in MiB (default: 16)",
    )
    _add_output_and_gate_flags(p_audit, include_gates=True)
    p_audit.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Target MCP server command after '--', e.g. -- python my_mcp.py",
    )

    # inspect
    p_inspect = sub.add_parser(
        "inspect",
        help="Offline audit of a saved MCP tools/list JSON file (or '-' for stdin)",
    )
    p_inspect.add_argument(
        "path",
        help="Path to tools/list JSON payload, or '-' to read from stdin",
    )
    _add_output_and_gate_flags(p_inspect, include_gates=True)

    # compare
    p_compare = sub.add_parser(
        "compare",
        help="Run two MCP stdio servers and compare token cost, cold start, RAM, and hygiene side by side",
    )
    p_compare.add_argument("--label-a", default="Server A", help="Display label for server A")
    p_compare.add_argument("--cmd-a", required=True, help="Command string for server A")
    p_compare.add_argument("--label-b", default="Server B", help="Display label for server B")
    p_compare.add_argument("--cmd-b", required=True, help="Command string for server B")
    p_compare.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Per-server probe timeout in seconds (default: {DEFAULT_TIMEOUT:g})",
    )
    p_compare.add_argument(
        "--max-payload-mb",
        type=float,
        default=DEFAULT_MAX_LINE_BYTES / (1024 * 1024),
        help="Maximum single JSON-RPC line / response size in MiB (default: 16)",
    )
    _add_output_and_gate_flags(p_compare, include_gates=False)

    return parser


def _emit_single_report(
    args: argparse.Namespace,
    analysis: AnalysisResult,
    probe: ProbeResult | None,
) -> int:
    gates = evaluate_gates(
        analysis,
        fail_over_tokens=args.fail_over_tokens,
        fail_missing_descriptions=args.fail_missing_descriptions,
        fail_below_score=args.fail_below_score,
    )

    if args.json:
        doc: dict[str, Any] = {
            "version": __version__,
            "probe": probe.to_dict() if probe is not None else None,
            "analysis": analysis.to_dict(),
            "gates": gates,
        }
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    elif args.markdown:
        print(format_analysis_markdown(analysis, probe=probe, gates=gates))
    else:
        print(format_analysis_text(analysis, probe=probe, gates=gates))

    return 0 if gates["passed"] else 1


def _run_audit(args: argparse.Namespace) -> int:
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("Error: audit requires a server command after '--'.", file=sys.stderr)
        return 2
    if args.max_payload_mb <= 0:
        print("Error: --max-payload-mb must be positive.", file=sys.stderr)
        return 2

    max_bytes = int(args.max_payload_mb * 1024 * 1024)
    probe = probe_stdio_server(cmd, timeout=args.timeout, max_payload_bytes=max_bytes)
    analysis = analyze_tools_payload(
        probe.tools,
        instructions=probe.instructions,
        server_name=probe.server_name,
        server_version=probe.server_version,
        protocol_version=probe.protocol_version,
        tokenizer=args.tokenizer,
    )
    return _emit_single_report(args, analysis, probe)


def _run_inspect(args: argparse.Namespace) -> int:
    if args.path == "-":
        raw_text = sys.stdin.read()
        source_name = "stdin"
    else:
        file_path = Path(args.path)
        if not file_path.is_file():
            print(f"Error: file not found: {args.path}", file=sys.stderr)
            return 2
        raw_text = file_path.read_text(encoding="utf-8")
        source_name = file_path.stem

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {args.path}: {exc}", file=sys.stderr)
        return 2

    analysis = analyze_tools_payload(
        payload,
        tokenizer=args.tokenizer,
    )
    if analysis.server_name == "unknown-mcp-server":
        analysis.server_name = source_name
    return _emit_single_report(args, analysis, None)


def _run_compare(args: argparse.Namespace) -> int:
    if args.max_payload_mb <= 0:
        print("Error: --max-payload-mb must be positive.", file=sys.stderr)
        return 2
    max_bytes = int(args.max_payload_mb * 1024 * 1024)

    cmd_a = split_command(args.cmd_a)
    cmd_b = split_command(args.cmd_b)

    probe_a = probe_stdio_server(cmd_a, timeout=args.timeout, max_payload_bytes=max_bytes)
    analysis_a = analyze_tools_payload(
        probe_a.tools,
        instructions=probe_a.instructions,
        server_name=probe_a.server_name,
        server_version=probe_a.server_version,
        protocol_version=probe_a.protocol_version,
        tokenizer=args.tokenizer,
    )

    probe_b = probe_stdio_server(cmd_b, timeout=args.timeout, max_payload_bytes=max_bytes)
    analysis_b = analyze_tools_payload(
        probe_b.tools,
        instructions=probe_b.instructions,
        server_name=probe_b.server_name,
        server_version=probe_b.server_version,
        protocol_version=probe_b.protocol_version,
        tokenizer=args.tokenizer,
    )

    comp = compare_analyses(
        args.label_a,
        analysis_a,
        args.label_b,
        analysis_b,
        probe_a=probe_a,
        probe_b=probe_b,
    )

    if args.json:
        print(json.dumps({"version": __version__, **comp}, indent=2, ensure_ascii=False))
    elif args.markdown:
        print(format_comparison_markdown(comp))
    else:
        print(format_comparison_text(comp))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code (0 ok, 1 gate fail, 2 error)."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.subcommand == "audit":
            return _run_audit(args)
        if args.subcommand == "inspect":
            return _run_inspect(args)
        if args.subcommand == "compare":
            return _run_compare(args)
        print(f"Error: unknown subcommand {args.subcommand!r}", file=sys.stderr)
        return 2
    except (ProbeError, PayloadFormatError, ValueError, RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
