"""Tests for scripts/schema_doc.py (task 1710)."""

import re
import sys
from pathlib import Path

import conftest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.schema_doc import cell, main  # noqa: E402


def _run(tmp_path, name="schema.md"):
    out = tmp_path / name
    assert main(["--dsn", conftest.DSN, "--schema", conftest.SCHEMA, "--out", str(out)]) == 0
    return out.read_text()


def test_schema_doc_sections(tmp_path, db):
    text = _run(tmp_path)
    assert text.startswith("# Database reference\n")
    assert "\n### agent_tasks\n" in text
    assert re.search(r"^\| status \| text \| no \| 'queued'", text, re.M), "status column row"
    assert "\n## Views\n" in text
    assert "\n## Functions\n" in text
    assert "| task_schedule(" in text
    assert "\n## Roles and grants\n" in text
    assert "Primary key: (id)" in text
    assert "-> agent_tasks(id)" in text
    # One table row per line, no schema name and no Python None leaking into the output
    assert conftest.SCHEMA not in text
    assert "None" not in text
    for line in text.splitlines():
        if line.startswith("| ") and not line.startswith("|---"):
            assert line.endswith(" |"), line


def test_schema_doc_deterministic(tmp_path, db):
    assert _run(tmp_path, "a.md") == _run(tmp_path, "b.md")


def test_schema_doc_unknown_schema(tmp_path, db):
    assert main(["--dsn", conftest.DSN, "--schema", "no_such_schema_x", "--out", str(tmp_path / "x.md")]) == 1


def test_cell_escapes_pipes_and_newlines():
    assert cell("a|b\nc") == "a\\|b c"
    assert cell(None) == ""
