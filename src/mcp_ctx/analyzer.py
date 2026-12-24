"""Zero-dependency MCP context token estimator and schema hygiene analyzer."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from mcp_ctx.probe import ProbeResult

BLOATED_TOOL_DESC_CHARS = 300
BLOATED_PARAM_DESC_CHARS = 240
MAX_RECOMMENDED_SCHEMA_DEPTH = 4
MAX_TRAVERSAL_DEPTH = 64
MAX_SCHEMA_NODES = 10000
MAX_TOOLS_COUNT = 5000

# Linear-time, ReDoS-safe pattern approximating BPE chunks for JSON schemas and English prose.
_BPE_CHUNK_RE = re.compile(
    r"[A-Z]?[a-z]+"
    r"|[A-Z]+(?=[A-Z][a-z]|\b)"
    r"|[0-9]{1,3}"
    r"|[ \t]+"
    r"|\r?\n"
    r"|[^\x00-\x7f]+"
    r"|[!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~]+"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+"
)
_NORM_PARAM_RE = re.compile(r"[^a-z0-9]+")

_TIKTOKEN_CACHE: dict[str, Any] = {}


class PayloadFormatError(ValueError):
    """Raised when an input tools/list payload does not match supported MCP shapes."""


@dataclass
class HygieneIssue:
    """Single schema hygiene finding."""

    code: str
    severity: str  # "error" | "warning" | "info"
    tool: str
    message: str
    path: str = ""


@dataclass
class ToolMetrics:
    """Per-tool token cost and schema hygiene metrics."""

    name: str
    description_chars: int
    description_tokens: int
    input_schema_chars: int
    input_schema_tokens: int
    output_schema_chars: int
    output_schema_tokens: int
    has_output_schema: bool
    overhead_tokens: int
    total_tokens: int
    pct_of_total: float
    param_count: int
    missing_desc_params: list[str] = field(default_factory=list)
    max_schema_depth: int = 0
    issues: list[HygieneIssue] = field(default_factory=list)


@dataclass
class ContextBudget:
    """Share of common local-LLM context windows consumed before turn 1."""

    pct_8k: float
    pct_16k: float
    pct_32k: float
    remaining_8k: int
    remaining_16k: int
    remaining_32k: int


@dataclass
class HygieneAudit:
    """Aggregate Glama-ready schema hygiene score, grade, and findings."""

    score: int
    grade: str
    total_params: int
    missing_description_count: int
    missing_tool_description_count: int
    bloated_tool_description_count: int
    deep_schema_count: int
    empty_schema_count: int
    duplicate_tool_names: list[str]
    overlapping_param_count: int
    untyped_param_count: int
    issues: list[HygieneIssue] = field(default_factory=list)
    deductions: dict[str, int] = field(default_factory=dict)


@dataclass
class AnalysisResult:
    """Complete token tax, context budget, hygiene audit, and recommendations."""

    server_name: str
    server_version: str
    protocol_version: str
    tokenizer: str
    tool_count: int
    tools_tokens: int
    instructions_tokens: int
    total_tokens: int
    tools_json_bytes: int
    tools_json_chars: int
    instructions_chars: int
    total_chars: int
    context_budget: ContextBudget
    hygiene: HygieneAudit
    tools: list[ToolMetrics]
    recommendations: list[str]

    def to_dict(self) -> dict[str, Any]:
        """Convert analysis result into a plain JSON-serializable dict."""
        return asdict(self)


def _get_tiktoken_encoder(encoding: str) -> Any | None:
    if encoding in _TIKTOKEN_CACHE:
        return _TIKTOKEN_CACHE[encoding]
    try:
        import tiktoken  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        enc = tiktoken.get_encoding(encoding)
    except Exception:
        return None
    _TIKTOKEN_CACHE[encoding] = enc
    return enc


def _heuristic_bpe_tokens(text: str) -> int:
    """Zero-dependency BPE-calibrated token estimator for JSON schemas and English prose."""
    if not text:
        return 0

    tokens = 0.0
    prev_was_space = False

    for match in _BPE_CHUNK_RE.finditer(text):
        chunk = match.group(0)
        first = chunk[0]

        if first in (" ", "\t"):
            # Single leading space usually merges into the following BPE word token
            if len(chunk) == 1:
                prev_was_space = True
            else:
                tokens += math.ceil(len(chunk) / 4.0)
                prev_was_space = False
            continue

        if first in ("\n", "\r"):
            tokens += 1.0
            prev_was_space = False
            continue

        if first.isascii() and first.isalpha():
            length = len(chunk)
            if length <= 8:
                tokens += 1.0
            else:
                tokens += 1.0 + math.ceil((length - 8) / 4.5)
            prev_was_space = False
            continue

        if first.isascii() and first.isdigit():
            # 1-3 digit runs map cleanly to 1 BPE token
            tokens += 1.0
            prev_was_space = False
            continue

        if not first.isascii():
            # Multi-byte UTF-8 text (Cyrillic, CJK, symbols) expands faster in BPE
            utf8_len = len(chunk.encode("utf-8", errors="ignore"))
            tokens += max(len(chunk), math.ceil(utf8_len / 1.8))
            prev_was_space = False
            continue

        # ASCII punctuation / JSON structural runs (`{"`, `":"`, `","`, `"}`, etc.)
        if chunk == "_":
            # In snake_case identifiers, `_word` frequently merges with the following word
            tokens += 0.35
        elif prev_was_space and len(chunk) == 1:
            tokens += 1.0
        else:
            tokens += max(1.0, math.ceil(len(chunk) / 2.5))
        prev_was_space = False

    if prev_was_space:
        tokens += 1.0

    # Calibration factor tuned against cl100k_base on compact JSON schemas and prose.
    calibrated = int(round(tokens * 0.85))
    return max(1, calibrated)


def estimate_tokens(
    text: str,
    *,
    tokenizer: str = "auto",
    encoding: str = "cl100k_base",
) -> tuple[int, str]:
    """Estimate token count for text.

    Modes:
      - "auto": use optional `tiktoken` if installed, otherwise built-in heuristic
      - "heuristic": always use zero-dependency BPE-calibrated heuristic
      - "tiktoken": require installed `tiktoken`
    """
    if tokenizer not in ("auto", "heuristic", "tiktoken"):
        raise ValueError(f"Unsupported tokenizer mode: {tokenizer!r}")

    if not text:
        if tokenizer == "tiktoken":
            enc = _get_tiktoken_encoder(encoding)
            if enc is None:
                raise RuntimeError(
                    "Tokenizer mode 'tiktoken' requested, but 'tiktoken' is not installed."
                )
            return 0, f"tiktoken:{encoding}"
        if tokenizer == "auto":
            enc = _get_tiktoken_encoder(encoding)
            if enc is not None:
                return 0, f"tiktoken:{encoding}"
        return 0, "heuristic-bpe"

    if tokenizer in ("auto", "tiktoken"):
        enc = _get_tiktoken_encoder(encoding)
        if enc is not None:
            count = len(enc.encode(text, disallowed_special=()))
            return count, f"tiktoken:{encoding}"
        if tokenizer == "tiktoken":
            raise RuntimeError(
                "Tokenizer mode 'tiktoken' requested, but 'tiktoken' is not installed."
            )

    return _heuristic_bpe_tokens(text), "heuristic-bpe"


def extract_tools_and_instructions(
    payload: Any,
) -> tuple[list[dict[str, Any]], str, str, str, str]:
    """Normalize supported MCP tools/list JSON payload shapes.

    Returns (tools, instructions, server_name, server_version, protocol_version).
    """
    instructions = ""
    server_name = ""
    server_version = ""
    protocol_version = ""

    if isinstance(payload, list):
        raw_tools = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("instructions"), str):
            instructions = payload["instructions"]
        server_info = payload.get("serverInfo")
        if isinstance(server_info, dict):
            if isinstance(server_info.get("name"), str):
                server_name = server_info["name"]
            if isinstance(server_info.get("version"), str):
                server_version = server_info["version"]
        if isinstance(payload.get("protocolVersion"), str):
            protocol_version = payload["protocolVersion"]

        if isinstance(payload.get("tools"), list):
            raw_tools = payload["tools"]
        elif isinstance(payload.get("result"), dict) and isinstance(
            payload["result"].get("tools"), list
        ):
            res = payload["result"]
            raw_tools = res["tools"]
            if not instructions and isinstance(res.get("instructions"), str):
                instructions = res["instructions"]
            if isinstance(res.get("serverInfo"), dict):
                si = res["serverInfo"]
                if not server_name and isinstance(si.get("name"), str):
                    server_name = si["name"]
                if not server_version and isinstance(si.get("version"), str):
                    server_version = si["version"]
        else:
            raise PayloadFormatError(
                "JSON object must contain a list at 'tools' or 'result.tools'."
            )
    else:
        raise PayloadFormatError(
            f"Unsupported payload root type {type(payload).__name__}; expected JSON object or list."
        )

    if len(raw_tools) > MAX_TOOLS_COUNT:
        raise PayloadFormatError(
            f"Too many tools in payload ({len(raw_tools)} > {MAX_TOOLS_COUNT})."
        )

    tools: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_tools):
        if not isinstance(entry, dict):
            raise PayloadFormatError(
                f"Tool at index {idx} must be a JSON object, got {type(entry).__name__}."
            )
        tools.append(entry)

    return tools, instructions, server_name, server_version, protocol_version


def _compact_json(obj: Any) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    except (ValueError, TypeError, RecursionError):
        return "{}"


def _normalize_param_name(name: str) -> str:
    return _NORM_PARAM_RE.sub("", name.lower())


def _is_typed_schema(node: dict[str, Any]) -> bool:
    for key in ("type", "enum", "const", "anyOf", "oneOf", "allOf", "$ref", "properties", "items"):
        if key in node:
            return True
    return False


def _inspect_input_schema(
    tool_name: str,
    schema: Any,
) -> tuple[int, list[str], list[tuple[str, int]], list[str], int, list[tuple[str, str]], bool]:
    """Walk a tool inputSchema safely with strict depth and node caps.

    Returns:
      (param_count, missing_desc_params, bloated_param_descs, untyped_params,
       max_depth, overlapping_pairs, is_empty_schema)
    """
    if not isinstance(schema, dict) or not schema:
        return 0, [], [], [], 0, [], True

    has_schema_keys = any(
        k in schema for k in ("type", "properties", "anyOf", "oneOf", "allOf", "$ref", "items")
    )
    if not has_schema_keys:
        return 0, [], [], [], 0, [], True

    param_count = 0
    missing_desc: list[str] = []
    bloated_desc: list[tuple[str, int]] = []
    untyped_params: list[str] = []
    overlapping_pairs: list[tuple[str, str]] = []
    max_depth = 1 if (schema.get("type") or schema.get("properties")) else 0
    visited_nodes = 0

    def walk(node: Any, prefix: str, depth: int) -> None:
        nonlocal param_count, max_depth, visited_nodes
        if not isinstance(node, dict):
            return
        if depth > MAX_TRAVERSAL_DEPTH or visited_nodes >= MAX_SCHEMA_NODES:
            return
        visited_nodes += 1
        if depth > max_depth:
            max_depth = depth

        props = node.get("properties")
        if isinstance(props, dict):
            norm_seen: dict[str, str] = {}
            for raw_key, prop_schema in props.items():
                if visited_nodes >= MAX_SCHEMA_NODES:
                    return
                key = str(raw_key)
                path = f"{prefix}.{key}" if prefix else key
                param_count += 1

                norm_key = _normalize_param_name(key)
                if norm_key:
                    prev = norm_seen.get(norm_key)
                    if prev is not None and prev != key:
                        overlapping_pairs.append((prev, key))
                    else:
                        norm_seen[norm_key] = key

                if isinstance(prop_schema, dict):
                    desc = prop_schema.get("description")
                    if not isinstance(desc, str) or not desc.strip():
                        missing_desc.append(path)
                    elif len(desc) > BLOATED_PARAM_DESC_CHARS:
                        bloated_desc.append((path, len(desc)))

                    if not _is_typed_schema(prop_schema):
                        untyped_params.append(path)

                    # Recurse into nested object/array/combinator schemas
                    has_nested = any(
                        isinstance(prop_schema.get(k), (dict, list))
                        for k in ("properties", "items", "anyOf", "oneOf", "allOf", "additionalProperties")
                    )
                    if has_nested:
                        walk(prop_schema, path, depth + 1)
                else:
                    missing_desc.append(path)
                    untyped_params.append(path)

        items = node.get("items")
        if isinstance(items, dict):
            item_prefix = f"{prefix}[]" if prefix else "[]"
            if any(k in items for k in ("properties", "items", "anyOf", "oneOf", "allOf")):
                walk(items, item_prefix, depth + 1)
            else:
                if depth + 1 > max_depth and prefix:
                    max_depth = depth + 1
        elif isinstance(items, list):
            for idx, item in enumerate(items[:20]):
                if isinstance(item, dict):
                    walk(item, f"{prefix}[{idx}]", depth + 1)

        for comb in ("anyOf", "oneOf", "allOf"):
            branches = node.get(comb)
            if isinstance(branches, list):
                for idx, branch in enumerate(branches[:20]):
                    if isinstance(branch, dict):
                        if any(k in branch for k in ("properties", "items", "anyOf", "oneOf", "allOf")):
                            branch_prefix = f"{prefix}<{comb}:{idx}>" if prefix else f"<{comb}:{idx}>"
                            walk(branch, branch_prefix, depth + 1)

        add_props = node.get("additionalProperties")
        if isinstance(add_props, dict) and any(
            k in add_props for k in ("properties", "items", "anyOf", "oneOf", "allOf")
        ):
            walk(add_props, f"{prefix}.*" if prefix else "*", depth + 1)

    walk(schema, "", 1)
    return (
        param_count,
        missing_desc,
        bloated_desc,
        untyped_params,
        max_depth,
        overlapping_pairs,
        False,
    )


def _grade_from_score(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 75:
        return "B"
    if score >= 60:
        return "C"
    return "D"


def _build_recommendations(
    tools: list[ToolMetrics],
    hygiene: HygieneAudit,
    total_tokens: int,
    instructions_tokens: int,
    instructions_chars: int,
) -> list[str]:
    """Produce up to 3 concrete, quantified shrink and hygiene recommendations."""
    recs: list[tuple[int, str]] = []

    if not tools:
        return ["Server exposes 0 tools; verify MCP initialize and tools/list handlers."]

    # 1. Bloated tool descriptions (> 300 chars)
    bloated_tools = [t for t in tools if t.description_chars > BLOATED_TOOL_DESC_CHARS]
    if bloated_tools:
        save_est = sum(
            max(1, int(t.description_tokens * (1.0 - 180.0 / max(t.description_chars, 1))))
            for t in bloated_tools
        )
        names = ", ".join(t.name for t in bloated_tools[:3])
        extra = f" (+{len(bloated_tools) - 3} more)" if len(bloated_tools) > 3 else ""
        recs.append(
            (
                save_est + 200,
                f"Trim {len(bloated_tools)} bloated tool description(s) >{BLOATED_TOOL_DESC_CHARS} chars "
                f"({names}{extra}) to <=180 chars to save ~{save_est} tokens.",
            )
        )

    # 2. Missing parameter descriptions (Glama/tool-calling reliability)
    if hygiene.missing_description_count > 0:
        affected = [t for t in tools if t.missing_desc_params]
        sample = ", ".join(
            f"{t.name} ({len(t.missing_desc_params)})" for t in affected[:3]
        )
        recs.append(
            (
                hygiene.missing_description_count * 40 + 150,
                f"Add concise descriptions to {hygiene.missing_description_count} undocumented "
                f"parameter(s) across {len(affected)} tool(s): {sample}.",
            )
        )

    # 3. Deeply nested schemas (> 4 levels)
    deep_tools = [t for t in tools if t.max_schema_depth > MAX_RECOMMENDED_SCHEMA_DEPTH]
    if deep_tools:
        sample = ", ".join(f"{t.name} (depth {t.max_schema_depth})" for t in deep_tools[:3])
        recs.append(
            (
                len(deep_tools) * 120 + 140,
                f"Flatten {len(deep_tools)} deeply nested schema(s) (>4 levels): {sample}; "
                "flat parameters reduce JSON schema tokens and improve small-LLM tool calls.",
            )
        )

    # 4. Large instructions payload
    if instructions_tokens > 300:
        save_inst = instructions_tokens - 200
        recs.append(
            (
                save_inst + 110,
                f"Tighten InitializeResult.instructions ({instructions_chars} chars, "
                f"~{instructions_tokens} tokens) by ~{save_inst} tokens to reduce pre-turn-1 overhead.",
            )
        )

    # 5. Profile splitting for large tool surfaces
    if len(tools) >= 10 or total_tokens >= 3000:
        half = max(1, len(tools) // 2)
        trimmed_tokens = sum(t.total_tokens for t in tools[:half])
        recs.append(
            (
                trimmed_tokens + 90,
                f"Add a core tool profile (e.g. --profile core with {len(tools) - half} essential tools) "
                f"to cut up to ~{trimmed_tokens} tokens ({round(trimmed_tokens / max(total_tokens, 1) * 100, 1)}%) for 8K/16K local models.",
            )
        )

    # 6. Top single heaviest tool optimization
    heaviest = tools[0]
    if heaviest.total_tokens >= 250 and heaviest.pct_of_total >= 15.0:
        dominant = (
            "inputSchema"
            if heaviest.input_schema_tokens >= heaviest.description_tokens
            else "description"
        )
        recs.append(
            (
                heaviest.total_tokens,
                f"Optimize heaviest tool '{heaviest.name}' ({heaviest.total_tokens} tokens, "
                f"{heaviest.pct_of_total:.1f}% of total); '{dominant}' drives most of its cost.",
            )
        )

    # 7. Duplicate/empty schemas
    if hygiene.duplicate_tool_names:
        recs.append(
            (
                500,
                f"Remove duplicate tool name(s): {', '.join(hygiene.duplicate_tool_names[:3])}.",
            )
        )
    if hygiene.empty_schema_count > 0:
        recs.append(
            (
                130,
                f"Define explicit inputSchema objects (type='object', properties={{}}) for "
                f"{hygiene.empty_schema_count} tool(s) with empty/missing schemas.",
            )
        )

    if not recs:
        return [
            f"Schema is already compact ({total_tokens} tokens across {len(tools)} tool(s), "
            f"grade {hygiene.grade}); guard regressions in CI with --fail-over-tokens {int(math.ceil(total_tokens * 1.15))}."
        ]

    recs.sort(key=lambda item: item[0], reverse=True)
    return [text for _, text in recs[:3]]


def analyze_tools_payload(
    payload: Any,
    *,
    instructions: str = "",
    server_name: str = "",
    server_version: str = "",
    protocol_version: str = "",
    tokenizer: str = "auto",
    encoding: str = "cl100k_base",
) -> AnalysisResult:
    """Analyze MCP tools/list payload for token tax, context budget, and schema hygiene."""
    (
        raw_tools,
        extracted_instructions,
        extracted_name,
        extracted_version,
        extracted_proto,
    ) = extract_tools_and_instructions(payload)

    final_instructions = instructions if instructions else extracted_instructions
    final_name = server_name if server_name else (extracted_name or "unknown-mcp-server")
    final_version = server_version if server_version else extracted_version
    final_proto = protocol_version if protocol_version else extracted_proto

    instructions_tokens, tokenizer_used = estimate_tokens(
        final_instructions, tokenizer=tokenizer, encoding=encoding
    )

    all_issues: list[HygieneIssue] = []
    tool_metrics: list[ToolMetrics] = []
    seen_tool_names: dict[str, int] = {}
    duplicate_tool_names: list[str] = []

    total_params = 0
    missing_desc_total = 0
    missing_tool_desc_count = 0
    bloated_tool_desc_count = 0
    deep_schema_count = 0
    empty_schema_count = 0
    overlapping_param_count = 0
    untyped_param_count = 0

    for idx, tool in enumerate(raw_tools):
        raw_name = tool.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else f"<unnamed_{idx}>"
        seen_tool_names[name] = seen_tool_names.get(name, 0) + 1
        if seen_tool_names[name] == 2:
            duplicate_tool_names.append(name)

        raw_desc = tool.get("description")
        desc = raw_desc if isinstance(raw_desc, str) else ""
        input_schema = tool.get("inputSchema")
        output_schema = tool.get("outputSchema")
        has_output_schema = isinstance(output_schema, dict) and bool(output_schema)

        desc_tokens, tokenizer_used = estimate_tokens(
            desc, tokenizer=tokenizer, encoding=encoding
        )
        in_json = _compact_json(input_schema) if input_schema is not None else ""
        in_tokens, _ = estimate_tokens(in_json, tokenizer=tokenizer, encoding=encoding)
        out_json = _compact_json(output_schema) if has_output_schema else ""
        out_tokens, _ = estimate_tokens(out_json, tokenizer=tokenizer, encoding=encoding)

        full_tool_json = _compact_json(tool)
        full_tool_tokens, _ = estimate_tokens(
            full_tool_json, tokenizer=tokenizer, encoding=encoding
        )
        part_sum = desc_tokens + in_tokens + out_tokens
        overhead_tokens = max(0, full_tool_tokens - part_sum)
        # Keep total_tokens consistent with component breakdown while matching full serialized cost
        total_tool_tokens = max(full_tool_tokens, part_sum)

        (
            param_count,
            missing_desc_params,
            bloated_param_descs,
            untyped_params,
            max_depth,
            overlapping_pairs,
            is_empty_schema,
        ) = _inspect_input_schema(name, input_schema)

        tool_issues: list[HygieneIssue] = []

        if not desc.strip():
            missing_tool_desc_count += 1
            tool_issues.append(
                HygieneIssue(
                    code="missing_tool_description",
                    severity="error",
                    tool=name,
                    message=f"Tool '{name}' is missing a description.",
                )
            )
        elif len(desc) > BLOATED_TOOL_DESC_CHARS:
            bloated_tool_desc_count += 1
            sev = "error" if len(desc) > BLOATED_TOOL_DESC_CHARS * 2 else "warning"
            tool_issues.append(
                HygieneIssue(
                    code="bloated_tool_description",
                    severity=sev,
                    tool=name,
                    message=f"Tool '{name}' description is {len(desc)} chars (>{BLOATED_TOOL_DESC_CHARS}).",
                )
            )

        if is_empty_schema:
            empty_schema_count += 1
            tool_issues.append(
                HygieneIssue(
                    code="empty_input_schema",
                    severity="warning",
                    tool=name,
                    message=f"Tool '{name}' has an empty or missing inputSchema.",
                )
            )

        if max_depth > MAX_RECOMMENDED_SCHEMA_DEPTH:
            deep_schema_count += 1
            tool_issues.append(
                HygieneIssue(
                    code="deep_schema_nesting",
                    severity="warning",
                    tool=name,
                    message=f"Tool '{name}' schema depth is {max_depth} (>{MAX_RECOMMENDED_SCHEMA_DEPTH}).",
                )
            )

        for param_path in missing_desc_params:
            tool_issues.append(
                HygieneIssue(
                    code="missing_param_description",
                    severity="warning",
                    tool=name,
                    path=param_path,
                    message=f"Parameter '{param_path}' on tool '{name}' has no description.",
                )
            )

        for param_path, char_len in bloated_param_descs:
            tool_issues.append(
                HygieneIssue(
                    code="bloated_param_description",
                    severity="info",
                    tool=name,
                    path=param_path,
                    message=f"Parameter '{param_path}' description is {char_len} chars (>{BLOATED_PARAM_DESC_CHARS}).",
                )
            )

        for left, right in overlapping_pairs:
            overlapping_param_count += 1
            tool_issues.append(
                HygieneIssue(
                    code="overlapping_param_names",
                    severity="warning",
                    tool=name,
                    path=f"{left},{right}",
                    message=f"Tool '{name}' defines overlapping parameter names '{left}' and '{right}'.",
                )
            )

        for param_path in untyped_params:
            untyped_param_count += 1
            tool_issues.append(
                HygieneIssue(
                    code="untyped_param",
                    severity="info",
                    tool=name,
                    path=param_path,
                    message=f"Parameter '{param_path}' on tool '{name}' lacks an explicit JSON Schema type.",
                )
            )

        total_params += param_count
        missing_desc_total += len(missing_desc_params)
        all_issues.extend(tool_issues)

        tool_metrics.append(
            ToolMetrics(
                name=name,
                description_chars=len(desc),
                description_tokens=desc_tokens,
                input_schema_chars=len(in_json),
                input_schema_tokens=in_tokens,
                output_schema_chars=len(out_json),
                output_schema_tokens=out_tokens,
                has_output_schema=has_output_schema,
                overhead_tokens=overhead_tokens,
                total_tokens=total_tool_tokens,
                pct_of_total=0.0,
                param_count=param_count,
                missing_desc_params=missing_desc_params,
                max_schema_depth=max_depth,
                issues=tool_issues,
            )
        )

    for dup_name in duplicate_tool_names:
        all_issues.append(
            HygieneIssue(
                code="duplicate_tool_name",
                severity="error",
                tool=dup_name,
                message=f"Duplicate tool name '{dup_name}' declared multiple times.",
            )
        )

    tools_tokens = sum(t.total_tokens for t in tool_metrics)
    total_tokens = tools_tokens + instructions_tokens

    for tm in tool_metrics:
        tm.pct_of_total = (
            round((tm.total_tokens / total_tokens) * 100.0, 2) if total_tokens > 0 else 0.0
        )

    tool_metrics.sort(key=lambda t: (-t.total_tokens, t.name))

    compact_tools_json = _compact_json(raw_tools)
    tools_json_bytes = len(compact_tools_json.encode("utf-8"))
    tools_json_chars = len(compact_tools_json)
    instructions_chars = len(final_instructions)

    budget = ContextBudget(
        pct_8k=round((total_tokens / 8192.0) * 100.0, 2),
        pct_16k=round((total_tokens / 16384.0) * 100.0, 2),
        pct_32k=round((total_tokens / 32768.0) * 100.0, 2),
        remaining_8k=max(0, 8192 - total_tokens),
        remaining_16k=max(0, 16384 - total_tokens),
        remaining_32k=max(0, 32768 - total_tokens),
    )

    # Hygiene scoring (0-100)
    deductions: dict[str, int] = {}
    if not tool_metrics:
        score = 0
        deductions["no_tools"] = 100
        all_issues.append(
            HygieneIssue(
                code="no_tools",
                severity="error",
                tool="*",
                message="Server returned zero tools.",
            )
        )
    else:
        score = 100
        if missing_tool_desc_count:
            pen = min(24, missing_tool_desc_count * 8)
            deductions["missing_tool_descriptions"] = pen
            score -= pen

        if missing_desc_total and total_params > 0:
            ratio = missing_desc_total / total_params
            pen = min(35, int(round(30.0 * ratio)) + min(5, missing_desc_total))
            deductions["missing_param_descriptions"] = pen
            score -= pen

        if bloated_tool_desc_count:
            pen = min(20, bloated_tool_desc_count * 5)
            deductions["bloated_tool_descriptions"] = pen
            score -= pen

        if deep_schema_count:
            pen = min(18, deep_schema_count * 6)
            deductions["deep_schemas"] = pen
            score -= pen

        if empty_schema_count:
            pen = min(18, empty_schema_count * 6)
            deductions["empty_schemas"] = pen
            score -= pen

        if duplicate_tool_names:
            pen = min(30, len(duplicate_tool_names) * 15)
            deductions["duplicate_tool_names"] = pen
            score -= pen

        if overlapping_param_count:
            pen = min(15, overlapping_param_count * 5)
            deductions["overlapping_param_names"] = pen
            score -= pen

        if untyped_param_count:
            pen = min(10, untyped_param_count * 2)
            deductions["untyped_params"] = pen
            score -= pen

        if total_tokens > 16384:
            deductions["extreme_context_tax"] = 20
            score -= 20
        elif total_tokens > 8192:
            deductions["high_context_tax"] = 10
            score -= 10

        score = max(0, min(100, score))

    hygiene = HygieneAudit(
        score=score,
        grade=_grade_from_score(score),
        total_params=total_params,
        missing_description_count=missing_desc_total,
        missing_tool_description_count=missing_tool_desc_count,
        bloated_tool_description_count=bloated_tool_desc_count,
        deep_schema_count=deep_schema_count,
        empty_schema_count=empty_schema_count,
        duplicate_tool_names=duplicate_tool_names,
        overlapping_param_count=overlapping_param_count,
        untyped_param_count=untyped_param_count,
        issues=all_issues,
        deductions=deductions,
    )

    recommendations = _build_recommendations(
        tool_metrics,
        hygiene,
        total_tokens,
        instructions_tokens,
        instructions_chars,
    )

    return AnalysisResult(
        server_name=final_name,
        server_version=final_version,
        protocol_version=final_proto,
        tokenizer=tokenizer_used,
        tool_count=len(tool_metrics),
        tools_tokens=tools_tokens,
        instructions_tokens=instructions_tokens,
        total_tokens=total_tokens,
        tools_json_bytes=tools_json_bytes,
        tools_json_chars=tools_json_chars,
        instructions_chars=instructions_chars,
        total_chars=tools_json_chars + instructions_chars,
        context_budget=budget,
        hygiene=hygiene,
        tools=tool_metrics,
        recommendations=recommendations,
    )


def _delta_info(val_a: float | int | None, val_b: float | int | None) -> dict[str, Any]:
    if val_a is None or val_b is None:
        return {"a": val_a, "b": val_b, "delta": None, "pct": None}
    delta = round(val_b - val_a, 2) if isinstance(val_a, float) or isinstance(val_b, float) else (val_b - val_a)
    pct = round(((val_b - val_a) / val_a) * 100.0, 1) if val_a != 0 else None
    return {"a": val_a, "b": val_b, "delta": delta, "pct": pct}


def compare_analyses(
    label_a: str,
    analysis_a: AnalysisResult,
    label_b: str,
    analysis_b: AnalysisResult,
    *,
    probe_a: ProbeResult | None = None,
    probe_b: ProbeResult | None = None,
) -> dict[str, Any]:
    """Build a structured head-to-head comparison between two MCP server audits."""
    metrics: dict[str, dict[str, Any]] = {
        "tool_count": _delta_info(analysis_a.tool_count, analysis_b.tool_count),
        "total_tokens": _delta_info(analysis_a.total_tokens, analysis_b.total_tokens),
        "tools_tokens": _delta_info(analysis_a.tools_tokens, analysis_b.tools_tokens),
        "instructions_tokens": _delta_info(
            analysis_a.instructions_tokens, analysis_b.instructions_tokens
        ),
        "tools_json_bytes": _delta_info(analysis_a.tools_json_bytes, analysis_b.tools_json_bytes),
        "pct_8k": _delta_info(analysis_a.context_budget.pct_8k, analysis_b.context_budget.pct_8k),
        "pct_16k": _delta_info(
            analysis_a.context_budget.pct_16k, analysis_b.context_budget.pct_16k
        ),
        "pct_32k": _delta_info(
            analysis_a.context_budget.pct_32k, analysis_b.context_budget.pct_32k
        ),
        "hygiene_score": _delta_info(analysis_a.hygiene.score, analysis_b.hygiene.score),
        "missing_descriptions": _delta_info(
            analysis_a.hygiene.missing_description_count,
            analysis_b.hygiene.missing_description_count,
        ),
    }

    if probe_a is not None or probe_b is not None:
        metrics["cold_start_ms"] = _delta_info(
            probe_a.cold_start_ms if probe_a else None,
            probe_b.cold_start_ms if probe_b else None,
        )
        metrics["initialize_ms"] = _delta_info(
            probe_a.initialize_ms if probe_a else None,
            probe_b.initialize_ms if probe_b else None,
        )
        metrics["tools_list_ms"] = _delta_info(
            probe_a.tools_list_ms if probe_a else None,
            probe_b.tools_list_ms if probe_b else None,
        )
        metrics["rss_mb"] = _delta_info(
            probe_a.rss_mb if probe_a else None,
            probe_b.rss_mb if probe_b else None,
        )

    return {
        "label_a": label_a,
        "label_b": label_b,
        "tokenizer": analysis_a.tokenizer,
        "metrics": metrics,
        "a": {
            "label": label_a,
            "probe": probe_a.to_dict() if probe_a else None,
            "analysis": analysis_a.to_dict(),
        },
        "b": {
            "label": label_b,
            "probe": probe_b.to_dict() if probe_b else None,
            "analysis": analysis_b.to_dict(),
        },
    }
