# Contributing to mcp-ctx

Thank you for contributing to `mcp-ctx`.

## Design Principles

- **Zero runtime dependencies:** `src/mcp_ctx/` must use only the Python 3.11+ standard library (optional integrations like `tiktoken` must remain lazy and non-mandatory).
- **No `shell=True`:** Always spawn target servers via explicit argv lists with strict timeouts and byte caps.
- **Deterministic & bounded:** All parsers (`probe.py`, `analyzer.py`) must bound line lengths, pagination, and schema recursion depth so untrusted payloads cannot hang or OOM.

## Local Development

```bash
python -m pip install -r .github/requirements-ci.txt
ruff check src tests fuzz
PYTHONPATH=src pytest -v
python -m build
```

## Pull Requests

1. Keep changes focused and covered by unit/integration tests in `tests/`.
2. Update `CHANGELOG.md` for user-visible changes.
3. Ensure CI (Ubuntu + Windows, Python 3.11 & 3.12), CodeQL, and ClusterFuzzLite pass before merge.
