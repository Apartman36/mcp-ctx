# mcp-ctx

[![CI](https://github.com/Apartman36/mcp-ctx/actions/workflows/ci.yml/badge.svg)](https://github.com/Apartman36/mcp-ctx/actions/workflows/ci.yml)
[![CodeQL](https://github.com/Apartman36/mcp-ctx/actions/workflows/codeql.yml/badge.svg)](https://github.com/Apartman36/mcp-ctx/actions/workflows/codeql.yml)
[![ClusterFuzzLite](https://github.com/Apartman36/mcp-ctx/actions/workflows/cifuzz.yml/badge.svg)](https://github.com/Apartman36/mcp-ctx/actions/workflows/cifuzz.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/Apartman36/mcp-ctx/badge)](https://scorecard.dev/viewer/?uri=github.com/Apartman36/mcp-ctx)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**Measure any MCP server's real context token tax, cold start, RAM, and schema hygiene in 3 seconds. Zero runtime dependencies.**

Every Model Context Protocol (MCP) server injects its `tools/list` JSON schema and `InitializeResult.instructions` into the prompt before turn 1. On local 8K/16K/32K models, a single bloated server can consume 40-80% of the context window before the user asks anything.

`mcp-ctx` spawns any stdio MCP server (or reads a saved `tools/list` JSON payload), speaks real JSON-RPC 2.0 (`initialize`, `notifications/initialized`, `tools/list`), and reports exact payload cost, per-tool token breakdown, cold start latency, live process RSS RAM, Glama-ready schema hygiene score (`0-100`, grade `A-D`), and top-3 shrink recommendations.

## Live Output: `mcp-ctx compare`

Real measurement on Windows 11 (Python 3.11.9) comparing [`SkyDesk`](https://github.com/Apartman36/skydesk) (formerly `win-ssh-gui`, measured on `v3.2.0`) in `--profile core` (7 tools) vs full (14 tools):

```bash
mcp-ctx compare \
  --label-a "win-ssh-gui --profile core" --cmd-a "win-ssh-gui-mcp --local --profile core" \
  --label-b "win-ssh-gui (full)"         --cmd-b "win-ssh-gui-mcp --local" \
  --markdown
```

### MCP Context Comparison: `win-ssh-gui --profile core` vs `win-ssh-gui (full)`

| Metric | `win-ssh-gui --profile core` | `win-ssh-gui (full)` | Delta (`win-ssh-gui (full)` vs `win-ssh-gui --profile core`) |
| :--- | ---: | ---: | ---: |
| Tools | 7 | 14 | +7 (+100.0%) |
| Total context tokens | **1,986 tok** | **3,894 tok** | +1,908 tok (+96.1%) |
| Tools schema tokens | 1,850 tok | 3,758 tok | +1,908 tok (+103.1%) |
| Instructions tokens | 136 tok | 136 tok | 0 tok (0.0%) |
| Tools JSON payload | 7,173 B | 14,461 B | +7,288 B (+101.6%) |
| 8K context tax | 24.2% | 47.5% | +23.29 pp (+96.1%) |
| 16K context tax | 12.1% | 23.8% | +11.65 pp (+96.1%) |
| 32K context tax | 6.1% | 11.9% | +5.82 pp (+96.0%) |
| Schema hygiene | 100/100 (A) | 100/100 (A) | 0 (0.0%) |
| Missing param descriptions | 0 | 0 | 0 |
| Cold start (`initialize` + `tools/list`) | 66.65 ms | 66.65 ms | 0.00 ms (0.0%) |
| Initialize | 66.29 ms | 66.18 ms | -0.11 ms (-0.2%) |
| `tools/list` | 0.34 ms | 0.45 ms | +0.11 ms (+32.4%) |
| Process RSS RAM | 18.24 MB | 18.47 MB | +0.23 MB (+1.3%) |

*Tokenizer: `heuristic-bpe` (auto-upgrades to exact `tiktoken` `cl100k_base` if installed)*

Sample `mcp-ctx audit` output (`win-ssh-gui --profile core`):

```text
mcp-ctx audit: win-ssh-gui v3.2.0 | protocol 2024-11-05 | tokenizer: heuristic-bpe
------------------------------------------------------------------------------
Runtime : cold start 69.22 ms (init 68.91 ms, tools/list 0.28 ms) | RSS 18.42 MB
Context : 1,986 tok total (1,850 tools + 136 instructions) | 7 tools | 7,173 B JSON
Budget  : 8K=24.2% (6,206 left) | 16K=12.1% (14,398 left) | 32K=6.1% (30,782 left)
Hygiene : 100/100 (Grade A) | params=60 | missing_desc=0 | bloated_desc=0 | deep_schema=0 | empty_schema=0

Tool             Total   Desc   InSch  OutSch   Share  Par  Miss  Dep
---------------------------------------------------------------------
win_gui_batch      347     22     278       0   17.5%   10     0    3
win_gui_shot       344     20     277       0   17.3%   14     0    3
win_gui_click      290     22     222       0   14.6%   12     0    1
win_gui_focus      255     20     188       0   12.8%    9     0    3
win_gui_type       246     14     184       0   12.4%   10     0    1
win_gui_status     194     16       9     119    9.8%    0     0    1
win_gui_key        174     22     106       0    8.8%    5     0    1

Top Recommendations:
  1. Optimize heaviest tool 'win_gui_batch' (347 tokens, 17.5% of total); 'inputSchema' drives most of its cost.
```

## Installation

Requires Python 3.11+. Zero mandatory runtime dependencies.

```bash
pip install mcp-ctx
# or from source
pip install git+https://github.com/Apartman36/mcp-ctx.git
# optional exact cl100k_base counting (auto-detected when installed)
pip install "mcp-ctx[tiktoken]"
```

## CLI Usage

### 1. Audit a live stdio MCP server (`audit`)

```bash
mcp-ctx audit -- python my_mcp_server.py
mcp-ctx audit --timeout 10 --markdown -- npx -y @modelcontextprotocol/server-filesystem /tmp
mcp-ctx audit --json -- uvx --from skydesk skydesk-mcp --local --profile core
```

CI regression gates (exit code `1` on breach, `2` on probe/protocol error):

```bash
mcp-ctx audit \
  --fail-over-tokens 3000 \
  --fail-missing-descriptions \
  --fail-below-score 90 \
  -- python my_mcp_server.py
```

### 2. Inspect a saved `tools/list` JSON file or stdin (`inspect`)

Accepts a raw `tools/list` JSON-RPC response (`{"result": {"tools": [...]}}`), an MCP `ListToolsResult` (`{"tools": [...]}`), or a bare JSON array of tool objects.

```bash
mcp-ctx inspect tools.json
mcp-ctx inspect tools.json --markdown --fail-over-tokens 4000
cat tools.json | mcp-ctx inspect - --json
```

### 3. Head-to-head comparison (`compare`)

```bash
mcp-ctx compare \
  --label-a "core" --cmd-a "python server.py --profile core" \
  --label-b "full" --cmd-b "python server.py --profile full" \
  --markdown
```

You can also invoke via `python -m mcp_ctx ...`.

## What It Measures

- **Real MCP stdio probe (`probe.py`):** Spawns via `subprocess.Popen(..., shell=False)`, completes `initialize` (`protocolVersion: "2024-11-05"`), `notifications/initialized`, and `tools/list` (including `nextCursor` pagination), enforces strict timeouts and per-line byte caps (`16 MiB` default), drains stderr to avoid pipe deadlocks, and terminates cleanly (`EOF -> terminate -> kill`).
- **Timing & RAM:** Measures `initialize_ms`, `tools_list_ms`, `cold_start_ms`, exact JSON bytes/chars, and live process RSS RAM using pure stdlib (`ctypes` `GetProcessMemoryInfo` on Windows, `/proc/<pid>/status` `VmRSS` on Linux, `ps` fallback on macOS).
- **Token estimation (`analyzer.py`):** Built-in BPE-calibrated heuristic for compact JSON schemas and English prose (within ~1-5% of `cl100k_base` with zero dependencies), or exact `tiktoken` when installed (`--tokenizer auto|heuristic|tiktoken`).
- **Context budget:** Computes exact `%` and remaining tokens across `8K`, `16K`, and `32K` local-LLM context windows.
- **Schema hygiene audit (`0-100`, Grade `A-D`):**
  - Missing tool and parameter `description` fields (recursive across nested objects, array `items`, and `anyOf`/`oneOf`/`allOf`)
  - Bloated tool descriptions (`> 300` chars) and parameter descriptions (`> 240` chars)
  - Deeply nested schemas (`depth > 4`)
  - Empty/missing `inputSchema`, duplicate tool names, overlapping parameter names (`file_path` vs `filePath`), and untyped parameters
  - Up to 3 ranked, quantified shrink recommendations

## Python Library API

```python
from mcp_ctx import analyze_tools_payload, format_analysis_text, probe_stdio_server

probe = probe_stdio_server(["python", "my_mcp_server.py"], timeout=15.0)
analysis = analyze_tools_payload(
    probe.tools,
    instructions=probe.instructions,
    server_name=probe.server_name,
    server_version=probe.server_version,
)
print(format_analysis_text(analysis, probe=probe))
```

## Security & Quality

- Pure Python 3.11+ standard library (0 runtime dependencies), no `shell=True`.
- Continuous testing on Ubuntu and Windows (Python 3.11 & 3.12), CodeQL (Python), ClusterFuzzLite (Atheris fuzzing `analyze_tools_payload` and JSON-RPC framing), OpenSSF Scorecard, and OIDC PyPI Trusted Publishing with keyless Sigstore Cosign + SLSA build provenance.
- See [`.github/SECURITY.md`](.github/SECURITY.md) for vulnerability reporting.

## License

MIT License. See [LICENSE](LICENSE).
