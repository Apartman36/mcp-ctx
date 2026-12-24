#!/bin/bash -eu

# Build pure-Python Atheris fuzz targets into $OUT with zero network downloads.
for fuzzer in "$SRC"/mcp-ctx/fuzz/fuzz_*.py; do
  compile_python_fuzzer "$fuzzer" \
    --paths="$SRC/mcp-ctx/src" \
    --hidden-import=mcp_ctx \
    --hidden-import=mcp_ctx.analyzer \
    --hidden-import=mcp_ctx.formatters \
    --hidden-import=mcp_ctx.probe
done
