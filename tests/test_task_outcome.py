"""062_task_outcome.sql (task 3141): the outcome columns, task_set_outcome and what the two views make of them."""
import psycopg
import pytest
from test_finance_efficiency import data  # noqa: F401 fixture
from test_task_suggestions import result, run, suggest, task
from test_task_time_predictions import efficiency
from test_task_time_predictions import run as timed_run
from test_task_time_predictions import task as timed_task

from taskdesk.db import Filters
from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "062_task_outcome.sql").read_text()
SIGNATURE = "task_set_outcome(bigint, text, text, text, bigint)"


def judge(db, tid, outcome, reason=None, by=None, actor="owner"):
    return db.execute("SELECT task_set_outcome(%s, %s, %s, %s, %s) AS r",
                      (tid, actor, outcome, reason, by)).fetchone()["r"]


def row(db, tid):
    return db.execute("SELECT outcome, outcome_reason, replaced_by, updated_at FROM agent_tasks WHERE id = %s",
                      (tid,)).fetchone()


def events(db, tid):
    return [e["detail"] for e in db.execute(
        "SELECT detail FROM agent_task_events WHERE task_id = %s AND kind = 'outcome' ORDER BY id", (tid,)).fetchall()]


def test_applies_twice(db):
    with db.transaction(force_rollback=True):  # do not leave the old views in the shared schema
        db.execute(MIGRATION)
        db.execute(MIGRATION)


def test_set_and_clear_leave_updated_at_alone(db):
    tid, redo = task(db), task(db)
    db.execute("UPDATE agent_tasks SET updated_at = '2026-01-01+00' WHERE id = %s", (tid,))
    before = row(db, tid)["updated_at"]
    assert judge(db, tid, "rejected", " not usable ", redo) == "ok"
    r = row(db, tid)
    assert (r["outcome"], r["outcome_reason"], r["replaced_by"]) == ("rejected", "not usable", redo)
    assert judge(db, tid, None, "ignored", redo) == "ok"
    r = row(db, tid)
    assert (r["outcome"], r["outcome_reason"], r["replaced_by"], r["updated_at"]) == (None, None, None, before)
    assert events(db, tid) == [f"rejected (by task {redo}): not usable", "cleared"]


def test_accepted_needs_nothing_and_replaced_needs_only_one(db):
    assert judge(db, task(db), "accepted") == "ok"
    assert judge(db, task(db), "replaced", "newer plan") == "ok"
    assert judge(db, task(db), "replaced", by=task(db)) == "ok"


@pytest.mark.parametrize("outcome,reason,by,actor,answer", [
    ("good", "r", None, "owner", "invalid:outcome"),
    ("accepted", None, None, " ", "invalid:actor"),
    ("rejected", " ", None, "owner", "invalid:reason"),
    ("replaced", None, None, "owner", "invalid:reason"),
    ("accepted", None, "other", "owner", "invalid:replaced_by"),
    ("rejected", "r", "self", "owner", "invalid:replaced_by"),
    ("rejected", "r", -1, "owner", "invalid:replaced_by"),
])
def test_refusals_change_nothing(db, outcome, reason, by, actor, answer):
    tid = task(db)
    by = {"other": task(db), "self": tid}.get(by, by)
    assert judge(db, tid, outcome, reason, by, actor) == answer
    assert row(db, tid)["outcome"] is None and events(db, tid) == []


def test_only_done_rows(db):
    assert judge(db, -1, "accepted") == "not_found"
    for status in ("queued", "running", "failed", "cancelled"):
        assert judge(db, task(db, status=status), "accepted") == "not_done"


def test_column_refuses_other_values(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE agent_tasks SET outcome = 'fine' WHERE id = %s", (task(db),))


def test_definer_and_grants_match_task_close(db):
    def facts(signature):
        return db.execute(
            "SELECT p.prosecdef, p.proconfig, ARRAY(SELECT a.grantee::regrole::text FROM aclexplode(coalesce("
            "p.proacl, acldefault('f', p.proowner))) a ORDER BY 1) AS grantees FROM pg_proc p "
            "WHERE p.oid = %s::regprocedure", (signature,)).fetchone()

    with db.transaction(force_rollback=True):  # reapply grants without replacing the current views
        db.execute(MIGRATION)
        assert facts(SIGNATURE) == facts("task_close(bigint, text, text, text)")


@pytest.mark.parametrize("outcome,trouble", [(None, False), ("accepted", False), ("rejected", True)])
def test_suggestion_results(db, outcome, trouble):
    tid = task(db)
    suggest(db, tid)
    run(db, tid, "Claude Code Sonnet")
    if outcome:
        assert judge(db, tid, outcome, "r") == "ok"
    assert result(db, tid)["had_trouble"] is trouble


def test_suggestion_results_leaves_replaced_out(db):
    tid = task(db)
    suggest(db, tid)
    judge(db, tid, "replaced", "r")
    assert result(db, tid) is None


def counts(db):
    r = efficiency(db)
    return r and (r["tasks"], r["accepted_first_time"])


def finished(db, **cols):
    tid = timed_task(db, **cols)
    timed_run(db, tid)
    return tid


def listed(store, accepted=False):
    """The Finance drill-down of the group: db.py repeats the rules of the view."""
    return len(store.tasks(Filters(efficiency="sonnet.M.work", accepted=accepted), limit=100))


@pytest.mark.parametrize("outcome,expected", [(None, (2, 2)), ("accepted", (2, 2)), ("rejected", (2, 1)),
                                              ("replaced", (1, 1))])
def test_worker_efficiency_and_drill_down(data, db, outcome, expected):  # noqa: F811 fixture
    finished(db)
    tid = finished(db)
    if outcome:
        assert judge(db, tid, outcome, "r") == "ok"
    assert counts(db) == expected
    assert (listed(data), listed(data, accepted=True)) == expected


@pytest.mark.parametrize("outcome,expected", [("rejected", (1, 0)), ("replaced", None)])
def test_lane_copy_follows_the_tracked_task(data, db, outcome, expected):  # noqa: F811 fixture
    tracked = timed_task(db)  # no run of its own: the copy stands for it
    finished(db, parent_id=tracked)
    judge(db, tracked, outcome, "r")
    assert counts(db) == expected
    assert (listed(data), listed(data, accepted=True)) == (expected or (0, 0))


@pytest.mark.parametrize("outcome", ["rejected", "replaced"])
def test_an_epic_outcome_says_nothing_about_its_children(data, db, outcome):  # noqa: F811 fixture
    epic = timed_task(db, kind="epic")
    finished(db, parent_id=epic)
    judge(db, epic, outcome, "r")
    assert counts(db) == (1, 1)
    assert (listed(data), listed(data, accepted=True)) == (1, 1)
