"""063_task_wait.sql (task 3144): the wait columns, task_set_wait and the line on the task page."""
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from test_task_suggestions import task
from test_view_task import app, client, data, panel, set_row  # noqa: F401 fixtures

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "063_task_wait.sql").read_text()
SIGNATURE = "task_set_wait(bigint, text, text, timestamptz)"


def ahead(days):
    return datetime.now(UTC) + timedelta(days=days)


def wait(db, tid, text, at, actor="owner"):
    return db.execute("SELECT task_set_wait(%s, %s, %s, %s) AS r", (tid, actor, text, at)).fetchone()["r"]


def row(db, tid):
    return db.execute("SELECT waiting_for, recheck_at, updated_at FROM agent_tasks WHERE id = %s", (tid,)).fetchone()


def events(db, tid):
    return [e["detail"] for e in db.execute(
        "SELECT detail FROM agent_task_events WHERE task_id = %s AND kind = 'wait' ORDER BY id", (tid,)).fetchall()]


def test_applies_twice(db):
    db.execute(MIGRATION)
    db.execute(MIGRATION)


@pytest.mark.parametrize("status", ["queued", "running", "done", "failed", "blocked", "hold"])
def test_set_and_clear_leave_updated_at_alone(db, status):
    tid = task(db, status=status)
    db.execute("UPDATE agent_tasks SET updated_at = '2026-01-01+00' WHERE id = %s", (tid,))
    before = row(db, tid)["updated_at"]
    at = ahead(59)
    assert wait(db, tid, " store review ", at) == "ok"
    assert row(db, tid) == {"waiting_for": "store review", "recheck_at": at, "updated_at": before}
    assert wait(db, tid, None, None) == "ok"
    assert row(db, tid) == {"waiting_for": None, "recheck_at": None, "updated_at": before}
    assert events(db, tid) == [f"until {at:%Y-%m-%d %H:%M} UTC: store review", "cleared"]


@pytest.mark.parametrize("text,days,actor,answer", [
    ("x", 1, " ", "invalid:actor"),
    (" ", 1, "owner", "invalid:waiting_for"),
    (" ", None, "owner", "invalid:waiting_for"),
    (None, 1, "owner", "invalid:waiting_for"),
    ("x", None, "owner", "invalid:recheck_at"),
    ("x", -1, "owner", "invalid:recheck_at"),
    ("x", 0, "owner", "invalid:recheck_at"),
    ("x", 61, "owner", "invalid:recheck_at"),
])
def test_refusals_change_nothing(db, text, days, actor, answer):
    tid = task(db)
    assert wait(db, tid, text, None if days is None else ahead(days), actor) == answer
    assert row(db, tid)["waiting_for"] is None and events(db, tid) == []


def test_missing_and_cancelled_rows(db):
    assert wait(db, -1, "x", ahead(1)) == "not_found"
    tid = task(db)
    assert wait(db, tid, "x", ahead(1)) == "ok"
    db.execute("UPDATE agent_tasks SET status = 'cancelled' WHERE id = %s", (tid,))
    assert wait(db, tid, "y", ahead(1)) == "invalid:status"
    assert wait(db, tid, None, None) == "ok"
    assert row(db, tid)["waiting_for"] is None


@pytest.mark.parametrize("column,value", [("waiting_for", "x"), ("recheck_at", "2027-01-01+00")])
def test_columns_go_together(db, column, value):
    with pytest.raises(psycopg.errors.CheckViolation):
        set_row(db, task(db), **{column: value})


def test_definer_and_grants_match_task_close(db):
    def facts(signature):
        return db.execute(
            "SELECT p.prosecdef, p.proconfig, ARRAY(SELECT a.grantee::regrole::text FROM aclexplode(coalesce("
            "p.proacl, acldefault('f', p.proowner))) a ORDER BY 1) AS grantees FROM pg_proc p "
            "WHERE p.oid = %s::regprocedure", (signature,)).fetchone()

    assert facts(SIGNATURE) == facts("task_close(bigint, text, text, text)")


def test_task_page_shows_the_wait(client, db, monkeypatch):  # noqa: F811 fixture
    monkeypatch.setenv("TASKDESK_TZ", "UTC")
    tid = task(db, status="done")
    assert "Waits for" not in panel(client, tid)
    at = ahead(10)
    wait(db, tid, "the <store> review", at)
    line = f"Waits for the &lt;store&gt; review, checked again {at:%b} {at.day}"
    assert line in panel(client, tid)
    assert line in client.get(f"/task/{tid}").text
    db.execute("UPDATE agent_tasks SET status = 'cancelled' WHERE id = %s", (tid,))
    assert "Waits for" not in panel(client, tid)
