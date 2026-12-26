"""Tests for scripts/schema_doc.py (task 1710)."""

import re
import sys
from pathlib import Path

import conftest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.schema_doc import cell, main  # noqa: E402


def _run(tmp_path, name="schema.md"):
    out = tmp_path / name
    assert main(["--dsn", conftest.get_dsn(), "--schema", conftest.SCHEMA, "--out", str(out)]) == 0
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


def _section(text, title):
    start = text.index(f"\n## {title}\n")
    nxt = text.find("\n## ", start + 1)
    return text[start:nxt if nxt != -1 else len(text)]


def test_schema_doc_views_section(tmp_path, db):
    views = _section(_run(tmp_path), "Views")
    assert "\n### agent_task_board\n" in views
    assert re.search(r"^Columns: .*\bid \(bigint\)", views, re.M), "view columns listed with types"
    # Tables do not leak into the views section
    assert "\n### agent_tasks\n" not in views


def test_schema_doc_roles_and_grants(tmp_path, db):
    text = _run(tmp_path)
    grants = _section(text, "Roles and grants")
    assert "\n### agent_workers\n" in grants
    block = grants.split("\n### agent_workers\n", 1)[1].split("\n### ", 1)[0]
    select = next(line for line in block.splitlines() if line.startswith("- SELECT: "))
    assert "agent_tasks" in select.removeprefix("- SELECT: ").split(", ")
    assert any(line.startswith("- EXECUTE: ") and "task_claim" in line for line in block.splitlines())
    # Overloaded functions are named with their arguments in every EXECUTE list
    funcs = _section(text, "Functions")
    names = [m.group(1) for m in re.finditer(r"^\| (\w+)\(", funcs, re.M)]
    overloaded = {n for n in names if names.count(n) > 1}
    for line in grants.splitlines():
        if line.startswith("- EXECUTE: ") and line != "- EXECUTE: none":
            for entry in re.split(r", (?![^()]*\))", line.removeprefix("- EXECUTE: ")):
                assert entry.split("(")[0] not in overloaded or "(" in entry, entry


def test_schema_doc_deterministic(tmp_path, db):
    assert _run(tmp_path, "a.md") == _run(tmp_path, "b.md")


def test_schema_doc_unknown_schema(tmp_path, db):
    assert main(["--dsn", conftest.get_dsn(), "--schema", "no_such_schema_x", "--out", str(tmp_path / "x.md")]) == 1


def test_cell_escapes_pipes_and_newlines():
    assert cell("a|b\nc") == "a\\|b c"
    assert cell(None) == ""
