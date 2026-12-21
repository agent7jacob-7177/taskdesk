"""Tests for scripts/schema_doc.py (task 1710)."""

import filecmp
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import conftest

from scripts.schema_doc import main


def test_schema_doc_runs(tmp_path, db):
    out = tmp_path / "schema.md"
    rc = main(["--dsn", conftest.DSN, "--schema", conftest.SCHEMA, "--out", str(out)])
    assert rc == 0
    text = out.read_text()

    # Must contain expected sections and content
    assert "### agent_tasks" in text
    assert "| status |" in text
    assert "## Functions" in text
    assert "task_schedule(" in text
    assert "## Roles and grants" in text


def test_schema_doc_deterministic(tmp_path, db):
    out1 = tmp_path / "schema1.md"
    out2 = tmp_path / "schema2.md"
    main(["--dsn", conftest.DSN, "--schema", conftest.SCHEMA, "--out", str(out1)])
    main(["--dsn", conftest.DSN, "--schema", conftest.SCHEMA, "--out", str(out2)])
    assert filecmp.cmp(str(out1), str(out2), shallow=False)
