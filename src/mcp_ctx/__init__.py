"""mcp-ctx: zero-dependency CLI and library to audit MCP server context cost and schema hygiene."""

from __future__ import annotations

from mcp_ctx.analyzer import (
    AnalysisResult,
    ContextBudget,
    HygieneAudit,
    HygieneIssue,
    PayloadFormatError,
    ToolMetrics,
    analyze_tools_payload,
    compare_analyses,
    estimate_tokens,
    extract_tools_and_instructions,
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
    PROTOCOL_VERSION,
    MalformedJsonRpcError,
    PayloadTooLargeError,
    ProbeError,
    ProbeProtocolError,
    ProbeResult,
    ProbeTimeoutError,
    extract_jsonrpc_messages,
    get_process_rss_mb,
    parse_jsonrpc_line,
    parse_proc_status_rss_mb,
    parse_ps_rss_mb,
    probe_stdio_server,
    split_command,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_MAX_LINE_BYTES",
    "DEFAULT_TIMEOUT",
    "PROTOCOL_VERSION",
    "AnalysisResult",
    "ContextBudget",
    "HygieneAudit",
    "HygieneIssue",
    "MalformedJsonRpcError",
    "PayloadFormatError",
    "PayloadTooLargeError",
    "ProbeError",
    "ProbeProtocolError",
    "ProbeResult",
    "ProbeTimeoutError",
    "ToolMetrics",
    "analyze_tools_payload",
    "compare_analyses",
    "estimate_tokens",
    "extract_jsonrpc_messages",
    "extract_tools_and_instructions",
    "format_analysis_markdown",
    "format_analysis_text",
    "format_comparison_markdown",
    "format_comparison_text",
    "get_process_rss_mb",
    "parse_jsonrpc_line",
    "parse_proc_status_rss_mb",
    "parse_ps_rss_mb",
    "probe_stdio_server",
    "split_command",
]
