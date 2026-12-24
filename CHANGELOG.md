# Changelog

All notable changes to `mcp-ctx` are documented in this file.

## [0.1.0] - 2026-12-24

### Added
- Zero-dependency Python 3.11+ CLI (`mcp-ctx` / `python -m mcp_ctx`) and library (`mcp_ctx`).
- Live MCP JSON-RPC 2.0 stdio probe (`probe_stdio_server`) measuring `initialize`, `tools/list`, cold start latency, exact JSON payload bytes/chars, and cross-platform process RSS RAM (Windows `ctypes` `GetProcessMemoryInfo`, Linux `/proc/<pid>/status`, macOS `ps` fallback).
- Zero-dependency BPE-calibrated token estimator with optional exact `tiktoken` auto-detection.
- Per-tool token breakdown, 8K/16K/32K local-LLM context budget impact, 0-100 Glama-ready schema hygiene score (`A`/`B`/`C`/`D`), and top-3 shrink recommendations.
- Subcommands: `audit` (with `--fail-over-tokens`, `--fail-missing-descriptions`, `--fail-below-score` CI gates), `inspect` (offline JSON/stdin), and `compare` (head-to-head table in text, Markdown, and JSON).
- GitHub Actions CI (Ubuntu + Windows, Python 3.11 & 3.12), CodeQL, ClusterFuzzLite (Atheris), OpenSSF Scorecard, and OIDC PyPI Trusted Publishing with Sigstore Cosign + SLSA provenance.
