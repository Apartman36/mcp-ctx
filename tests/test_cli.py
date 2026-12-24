"""CLI integration tests for audit, inspect, compare, output formats, and CI gates."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_ctx.cli import main
from tests.mock_servers import BLOATED_TOOLS, LEAN_INSTRUCTIONS, LEAN_TOOLS

MOCK_SERVER = str(Path(__file__).resolve().parent / "mock_servers.py")


def test_cli_audit_text_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["audit", "--tokenizer", "heuristic", "--", sys.executable, MOCK_SERVER, "lean"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "mock-lean" in out
    assert "Grade A" in out
    assert "8K=" in out

    rc_json = main(
        ["audit", "--json", "--tokenizer", "heuristic", "--", sys.executable, MOCK_SERVER, "lean"]
    )
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["probe"]["server_name"] == "mock-lean"
    assert payload["analysis"]["tool_count"] == 2
    assert payload["gates"]["passed"] is True


def test_cli_audit_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(
        [
            "audit",
            "--markdown",
            "--tokenizer",
            "heuristic",
            "--",
            sys.executable,
            MOCK_SERVER,
            "lean",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "### MCP Context Audit:" in out
    assert "| Tool | Total tok |" in out
    assert "Cold Start" in out


def test_cli_audit_ci_gates_fail(capsys: pytest.CaptureFixture[str]) -> None:
    rc_tok = main(
        [
            "audit",
            "--fail-over-tokens",
            "5",
            "--json",
            "--tokenizer",
            "heuristic",
            "--",
            sys.executable,
            MOCK_SERVER,
            "lean",
        ]
    )
    assert rc_tok == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["gates"]["passed"] is False
    assert any("--fail-over-tokens" in f for f in doc["gates"]["failures"])

    rc_desc = main(
        [
            "audit",
            "--fail-missing-descriptions",
            "--fail-below-score",
            "80",
            "--tokenizer",
            "heuristic",
            "--",
            sys.executable,
            MOCK_SERVER,
            "bloated",
        ]
    )
    assert rc_desc == 1
    out = capsys.readouterr().out
    assert "CI Gates FAILED" in out


def test_cli_inspect_file_and_gates(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good_file = tmp_path / "tools.json"
    good_file.write_text(
        json.dumps({"instructions": LEAN_INSTRUCTIONS, "tools": LEAN_TOOLS}),
        encoding="utf-8",
    )

    rc = main(["inspect", str(good_file), "--tokenizer", "heuristic"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "tools" in out
    assert "Grade A" in out

    bad_file = tmp_path / "bloated.json"
    bad_file.write_text(json.dumps({"result": {"tools": BLOATED_TOOLS}}), encoding="utf-8")
    rc2 = main(
        [
            "inspect",
            str(bad_file),
            "--markdown",
            "--fail-over-tokens",
            "50",
            "--fail-missing-descriptions",
            "--tokenizer",
            "heuristic",
        ]
    )
    assert rc2 == 1
    out2 = capsys.readouterr().out
    assert "CI Gates Failed" in out2


def test_cli_inspect_missing_and_invalid_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc_missing = main(["inspect", str(tmp_path / "nope.json")])
    assert rc_missing == 2
    assert "file not found" in capsys.readouterr().err

    broken = tmp_path / "broken.json"
    broken.write_text("{not-json", encoding="utf-8")
    rc_broken = main(["inspect", str(broken)])
    assert rc_broken == 2
    assert "invalid JSON" in capsys.readouterr().err


def test_cli_compare_text_markdown_json(capsys: pytest.CaptureFixture[str]) -> None:
    cmd_a = f'"{sys.executable}" "{MOCK_SERVER}" lean'
    cmd_b = f'"{sys.executable}" "{MOCK_SERVER}" bloated'

    rc = main(
        [
            "compare",
            "--label-a",
            "lean",
            "--cmd-a",
            cmd_a,
            "--label-b",
            "bloated",
            "--cmd-b",
            cmd_b,
            "--tokenizer",
            "heuristic",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "mcp-ctx compare: lean vs bloated" in out
    assert "Cold start" in out

    rc_md = main(
        [
            "compare",
            "--label-a",
            "lean",
            "--cmd-a",
            cmd_a,
            "--label-b",
            "bloated",
            "--cmd-b",
            cmd_b,
            "--markdown",
            "--tokenizer",
            "heuristic",
        ]
    )
    assert rc_md == 0
    md_out = capsys.readouterr().out
    assert "### MCP Context Comparison: `lean` vs `bloated`" in md_out

    rc_json = main(
        [
            "compare",
            "--label-a",
            "lean",
            "--cmd-a",
            cmd_a,
            "--label-b",
            "bloated",
            "--cmd-b",
            cmd_b,
            "--json",
            "--tokenizer",
            "heuristic",
        ]
    )
    assert rc_json == 0
    comp = json.loads(capsys.readouterr().out)
    assert comp["metrics"]["tool_count"]["a"] == 2
    assert comp["metrics"]["tool_count"]["b"] == 4


def test_cli_audit_missing_command_and_module_entrypoint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(["audit"])
    assert rc == 2
    assert "requires a server command" in capsys.readouterr().err

    proc = subprocess.run(
        [sys.executable, "-m", "mcp_ctx", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "mcp-ctx 0.1.0" in proc.stdout
