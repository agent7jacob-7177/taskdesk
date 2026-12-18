"""Planned start and due date on tasks (tasks 1510/1511, SQL 024; contract docs/SCHEDULED.md).

A planned start that is still ahead keeps the row on hold with reason 'scheduled'; task_release_due() releases it.
Dependencies win over the clock, the clock wins over a plain release, force starts now.
"""
import json
from datetime import UTC, datetime, timedelta

import psycopg
import pytest


def plan(db, title="t", assignee="alpha", deps=(), hold=False):
    return db.execute(
        "SELECT task_plan(p_created_by => 'tester', p_assignee => %s, p_title => %s, "
        "p_depends_on => %s::bigint[], p_hold => %s) AS id",
        (assignee, title, list(deps), hold),
    ).fetchone()["id"]


def row(db, task_id):
    return db.execute(
        "SELECT status, hold_reason, start_after, due_at FROM agent_tasks WHERE id = %s", (task_id,)
    ).fetchone()


def state(db, task_id):
    r = row(db, task_id)
    return r["status"] + (":" + r["hold_reason"] if r["hold_reason"] else "")


def schedule(db, task_id, **changes):
    return db.execute(
        "SELECT task_schedule(%s, 'tester', %s::jsonb) AS r", (task_id, json.dumps(changes))
    ).fetchone()["r"]


def iso(delta):
    return (datetime.now(UTC) + delta).isoformat()


AHEAD = timedelta(hours=2)
PAST = timedelta(minutes=-5)


def make_due(db, task_id):
    """Simulate the clock passing the planned start."""
    db.execute("UPDATE agent_tasks SET start_after = now() - interval '1 minute' WHERE id = %s", (task_id,))


def release_due(db):
    return db.execute("SELECT task_release_due('scheduler') AS n").fetchone()["n"]


def finish(db, task_id):
    db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = %s", (task_id,))


def events(db, task_id):
    return db.execute(
        "SELECT actor, kind, detail FROM agent_task_events WHERE task_id = %s ORDER BY id", (task_id,)
    ).fetchall()


def claim(db, lane="alpha"):
    return db.execute("SELECT (task_claim(%s, 'w1')).id AS id", (lane,)).fetchone()["id"]


def test_columns_and_hold_reason_check(db):
    t = plan(db)
    assert row(db, t)["start_after"] is None and row(db, t)["due_at"] is None
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE agent_tasks SET status = 'hold', hold_reason = 'someday' WHERE id = %s", (t,))


def test_planned_start_ahead_holds_a_queued_row_and_the_claim_skips_it(db):
    t = plan(db)
    assert schedule(db, t, start_after=iso(AHEAD)) == "ok"
    assert state(db, t) == "hold:scheduled"
    assert claim(db) is None
    assert events(db, t)[-1]["kind"] == "scheduled"
    assert events(db, t)[-1]["detail"].startswith("planned start ") and events(db, t)[-1]["detail"].endswith(" ET")


def test_release_due_waits_for_the_time_then_queues(db):
    t = plan(db)
    schedule(db, t, start_after=iso(AHEAD))
    assert release_due(db) == 0
    assert state(db, t) == "hold:scheduled"
    make_due(db, t)
    assert release_due(db) == 1
    assert state(db, t) == "queued"
    last = events(db, t)[-1]
    assert (last["actor"], last["kind"]) == ("scheduler", "released")
    assert claim(db) == t
    assert release_due(db) == 0  # nothing left to release


def test_planned_start_in_the_past_leaves_a_queued_row_queued(db):
    t = plan(db)
    assert schedule(db, t, start_after=iso(PAST)) == "ok"
    assert state(db, t) == "queued"


def test_dependencies_win_over_the_clock(db):
    a = plan(db, "a")
    b = plan(db, "b", deps=[a])
    assert state(db, b) == "hold:deps"
    schedule(db, b, start_after=iso(AHEAD))
    assert state(db, b) == "hold:deps"  # a deps hold keeps its reason
    finish(db, a)
    assert state(db, b) == "hold:scheduled"  # dependency done, start still ahead
    assert "waits for planned start" in events(db, b)[-1]["detail"]
    make_due(db, b)
    assert release_due(db) == 1
    assert state(db, b) == "queued"


def test_dependency_done_after_the_planned_start_queues_at_once(db):
    a = plan(db, "a")
    b = plan(db, "b", deps=[a])
    schedule(db, b, start_after=iso(PAST))
    finish(db, a)
    assert state(db, b) == "queued"


def test_planned_start_reached_with_an_open_dependency_moves_to_deps(db):
    a = plan(db, "a")
    b = plan(db, "b")
    schedule(db, b, start_after=iso(AHEAD))
    # a dependency added behind task_dep_add's back (old clients): release_due still refuses to queue it
    db.execute("INSERT INTO agent_task_deps (task_id, depends_on) VALUES (%s, %s)", (b, a))
    make_due(db, b)
    assert release_due(db) == 0
    assert state(db, b) == "hold:deps"
    finish(db, a)
    assert state(db, b) == "queued"


def test_dep_add_on_a_scheduled_row_moves_it_to_deps(db):
    a = plan(db, "a")
    b = plan(db, "b")
    schedule(db, b, start_after=iso(AHEAD))
    assert db.execute("SELECT task_dep_add(%s, 'tester', %s) AS r", (b, a)).fetchone()["r"] == "ok"
    assert state(db, b) == "hold:deps"
    finish(db, a)
    assert state(db, b) == "hold:scheduled"


def test_dep_remove_of_the_last_open_dependency_respects_the_planned_start(db):
    a = plan(db, "a")
    b = plan(db, "b", deps=[a])
    schedule(db, b, start_after=iso(AHEAD))
    assert db.execute("SELECT task_dep_remove(%s, 'tester', %s) AS r", (b, a)).fetchone()["r"] is True
    assert state(db, b) == "hold:scheduled"
    assert "waits for planned start" in events(db, b)[-1]["detail"]
    c = plan(db, "c")
    d = plan(db, "d", deps=[c])
    db.execute("SELECT task_dep_remove(%s, 'tester', %s)", (d, c))
    assert state(db, d) == "queued"  # no planned start: unchanged behaviour


def test_release_without_force_never_starts_early(db):
    t = plan(db)
    schedule(db, t, start_after=iso(AHEAD))
    assert db.execute("SELECT task_release(%s, 'tester') AS r", (t,)).fetchone()["r"] is False
    assert state(db, t) == "hold:scheduled"


def test_release_of_a_manual_hold_goes_to_its_planned_start(db):
    t = plan(db, hold=True)
    schedule(db, t, start_after=iso(AHEAD))
    assert state(db, t) == "hold:manual"  # manual hold keeps its reason
    assert db.execute("SELECT task_release(%s, 'tester') AS r", (t,)).fetchone()["r"] is False
    assert state(db, t) == "hold:scheduled"
    assert events(db, t)[-1]["detail"].startswith("released to its planned start")


def test_release_force_starts_now(db):
    t = plan(db)
    schedule(db, t, start_after=iso(AHEAD))
    assert db.execute("SELECT task_release(%s, 'tester', true) AS r", (t,)).fetchone()["r"] is True
    assert state(db, t) == "queued"
    assert events(db, t)[-1]["detail"].startswith("forced before planned start")


def test_release_without_a_planned_start_is_unchanged(db):
    t = plan(db, hold=True)
    assert db.execute("SELECT task_release(%s, 'tester') AS r", (t,)).fetchone()["r"] is True
    assert state(db, t) == "queued"
    assert events(db, t)[-1]["detail"] == "manual"


def test_hold_by_hand_stops_the_timer(db):
    t = plan(db)
    schedule(db, t, start_after=iso(AHEAD))
    db.execute("SELECT task_hold(%s, 'tester')", (t,))
    assert state(db, t) == "hold:manual"
    make_due(db, t)
    assert release_due(db) == 0
    assert state(db, t) == "hold:manual"


def test_work_start_takes_a_scheduled_row(db):
    t = plan(db, assignee="alpha-main")
    schedule(db, t, start_after=iso(AHEAD))
    assert db.execute("SELECT task_work_start(%s, 'alpha') AS r", (t,)).fetchone()["r"] is True
    assert state(db, t) == "running"


def test_clearing_or_moving_the_start_releases_by_the_normal_rules(db):
    t = plan(db)
    schedule(db, t, start_after=iso(AHEAD))
    assert schedule(db, t, start_after=None) == "ok"
    assert state(db, t) == "queued"
    assert row(db, t)["start_after"] is None
    assert [e["detail"] for e in events(db, t)][-2:] == ["planned start cleared", "planned start cleared"]
    u = plan(db, "u")
    schedule(db, u, start_after=iso(AHEAD))
    schedule(db, u, start_after=iso(PAST))
    assert state(db, u) == "queued"
    a = plan(db, "a")
    v = plan(db, "v")
    schedule(db, v, start_after=iso(AHEAD))
    db.execute("INSERT INTO agent_task_deps (task_id, depends_on) VALUES (%s, %s)", (v, a))
    schedule(db, v, start_after=None)
    assert state(db, v) == "hold:deps"


def test_moving_the_start_later_keeps_it_scheduled(db):
    t = plan(db)
    schedule(db, t, start_after=iso(AHEAD))
    schedule(db, t, start_after=iso(AHEAD * 2))
    assert state(db, t) == "hold:scheduled"


def test_due_date_is_display_only(db):
    t = plan(db)
    assert schedule(db, t, due_at=iso(AHEAD)) == "ok"
    assert state(db, t) == "queued"
    assert row(db, t)["due_at"] is not None
    assert events(db, t)[-1]["detail"].startswith("due ")
    assert schedule(db, t, due_at=None) == "ok"
    assert row(db, t)["due_at"] is None and events(db, t)[-1]["detail"] == "due date cleared"


def test_same_value_writes_no_event(db):
    t = plan(db)
    when = iso(AHEAD)
    schedule(db, t, start_after=when, due_at=when)
    n = len(events(db, t))
    assert schedule(db, t, start_after=when, due_at=when) == "ok"
    assert len(events(db, t)) == n


def test_planned_start_on_a_started_or_finished_row_is_locked(db):
    t = plan(db, assignee="alpha-main")
    db.execute("SELECT task_work_start(%s, 'alpha')", (t,))
    assert schedule(db, t, start_after=iso(AHEAD)) == "locked"
    assert row(db, t)["start_after"] is None
    assert schedule(db, t, start_after=iso(AHEAD), due_at=iso(AHEAD)) == "locked"
    assert row(db, t)["due_at"] is None  # nothing changes when the answer is locked
    assert schedule(db, t, due_at=iso(AHEAD)) == "ok"  # a due date is fine on a running row
    finish(db, t)
    assert schedule(db, t, start_after=iso(AHEAD)) == "locked"


def test_invalid_input(db):
    t = plan(db)
    assert db.execute("SELECT task_schedule(%s, 'tester', NULL) AS r", (t,)).fetchone()["r"] == "invalid:changes"
    assert schedule(db, t) == "invalid:changes"
    assert schedule(db, t, priority=3) == "invalid:changes"
    assert schedule(db, t, start_after="next tuesday-ish") == "invalid:start_after"
    assert schedule(db, t, due_at="2026-13-45 99:99") == "invalid:due_at"
    assert schedule(db, 999999, due_at=iso(AHEAD)) == "not_found"
    with pytest.raises(psycopg.errors.RaiseException):
        db.execute("SELECT task_schedule(%s, '', '{\"due_at\": null}'::jsonb)", (t,))


def test_reopen_waits_for_a_planned_start_ahead(db):
    t = plan(db)
    finish(db, t)
    db.execute("UPDATE agent_tasks SET start_after = now() + interval '1 hour' WHERE id = %s", (t,))
    assert db.execute("SELECT task_reopen(%s, 'tester') AS r", (t,)).fetchone()["r"] is True
    assert state(db, t) == "hold:scheduled"
    u = plan(db, "u")
    finish(db, u)
    db.execute("SELECT task_reopen(%s, 'tester')", (u,))
    assert state(db, u) == "queued"


def test_release_due_handles_many_rows_in_start_order(db):
    ids = [plan(db, f"t{i}") for i in range(3)]
    for t in ids:
        schedule(db, t, start_after=iso(AHEAD))
    for i, t in enumerate(reversed(ids)):
        db.execute("UPDATE agent_tasks SET start_after = now() - make_interval(mins => %s) WHERE id = %s",
                   (10 - i, t))
    assert release_due(db) == 3
    assert {state(db, t) for t in ids} == {"queued"}
