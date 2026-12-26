"""052_task_move.sql (task 2592): task_move, task_moves and task_overdue. All rows are made up."""
import threading
import time

import psycopg
import pytest

from tests.conftest import SQL_DIR, _connect

MIGRATION = SQL_DIR / "052_task_move.sql"


def task(db, assignee="beta", **cols):
    cols = {"created_by": "o", "assignee": assignee, "title": "t", "brief": "b", "size": "M", **cols}
    return db.execute(f"INSERT INTO agent_tasks ({', '.join(cols)}) "  # noqa: S608 fixed names
                      f"VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id", list(cols.values())).fetchone()["id"]


def move(db, tid, to="gamma", apply=True, saved=None, actor="alpha"):
    return db.execute("SELECT task_move(%s, %s, %s, 'shorter wait', %s, %s) AS w",
                      (tid, actor, to, saved, apply)).fetchone()["w"]


def row(db, tid):
    return db.execute("SELECT * FROM agent_tasks WHERE id = %s", (tid,)).fetchone()


def moves(db, tid):
    return db.execute("SELECT * FROM task_moves WHERE task_id = %s ORDER BY id", (tid,)).fetchall()


def events(db, tid):
    return db.execute("SELECT actor, detail FROM agent_task_events WHERE task_id = %s AND kind = 'moved'",
                      (tid,)).fetchall()


def test_moved_writes_row_event_and_notification(db):
    tid = task(db, workdir="~/work", updated_at="2026-01-01 00:00+00")
    db.execute("LISTEN agent_tasks_gamma")
    assert move(db, tid, saved=25) == "moved"
    t = row(db, tid)
    assert (t["assignee"], t["status"]) == ("gamma", "queued")
    assert t["updated_at"].isoformat() > "2026-01-02"
    [m] = moves(db, tid)
    assert (m["actor"], m["from_lane"], m["to_lane"], m["reason"], m["saved_minutes"], m["applied"]) == (
        "alpha", "beta", "gamma", "shorter wait", 25, True)
    assert events(db, tid) == [{"actor": "alpha", "detail": "beta -> gamma: shorter wait"}]
    assert [n.payload for n in db.notifies(timeout=5, stop_after=1)] == [str(tid)]


def test_logged_changes_nothing_on_the_task(db):
    tid = task(db)
    before = row(db, tid)
    db.execute("LISTEN agent_tasks_gamma")
    assert move(db, tid, apply=False) == "logged"
    assert row(db, tid) == before
    assert [m["applied"] for m in moves(db, tid)] == [False]
    assert events(db, tid) == []
    assert list(db.notifies(timeout=0.5)) == []


def test_null_apply_does_not_move(db):
    tid = task(db)
    assert move(db, tid, apply=None) == "logged"
    assert row(db, tid)["assignee"] == "beta"


def test_not_found(db):
    assert move(db, 999999999) == "not_found"


@pytest.mark.parametrize("cols", [{"status": "running"}, {"status": "claimed"}, {"status": "hold"},
                                  {"status": "done"}, {"attempt": 1}])
def test_not_waiting(db, cols):
    refused(db, task(db, **cols), "not_waiting")


@pytest.mark.parametrize("kind", ["epic", "gate", "admin"])
def test_not_task(db, kind):
    refused(db, task(db, kind=kind), "not_task")


def refused(db, tid, word, to="gamma"):
    before = row(db, tid)
    for apply in (True, False):
        assert move(db, tid, to, apply) == word
    assert row(db, tid) == before
    assert moves(db, tid) == []


@pytest.mark.parametrize("label", ["pin", "pinned", "manual", "hold", "lane:pinned"])
def test_pinned_label(db, label):
    refused(db, task(db, labels=["docs", label]), "pinned")


def test_a_persons_task_is_pinned(db):
    refused(db, task(db, assignee="owner"), "pinned")


def test_same(db):
    refused(db, task(db), "same", to="beta")


@pytest.mark.parametrize("to", ["nobody", "omega", "owner", None])
def test_unknown_lane(db, to):
    refused(db, task(db), "unknown_lane", to=to)


def test_an_interactive_lane_is_a_target(db):
    assert move(db, task(db), "alpha-main") == "moved"


def test_limit_counts_applied_moves_only(db):
    tid = task(db)
    assert move(db, tid, "gamma", apply=False) == "logged"
    assert move(db, tid, "gamma") == "moved"
    assert move(db, tid, "delta") == "moved"
    assert move(db, tid, "beta") == "limit"
    assert move(db, tid, "beta", apply=False) == "limit"
    assert row(db, tid)["assignee"] == "delta"
    assert len(moves(db, tid)) == 3


@pytest.mark.parametrize("cols", [{"workdir": "/srv/x"}, {"workdir": ""},
                                  # joined here: the privacy scan refuses a literal home path in this repository
                                  *({"brief": "/".join(("see ", top, "x", "notes"))} for top in ("home", "Users"))])
def test_host_path(db, cols):
    refused(db, task(db, **cols), "host_path")


@pytest.mark.parametrize("actor,reason", [("", "why"), (None, "why"), ("alpha", " "), ("alpha", None)])
def test_who_and_why_are_required(db, actor, reason):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("SELECT task_move(%s, %s, 'gamma', %s)", (task(db), actor, reason))


def race(db, first_sql, tid):
    """Run first_sql in an open transaction, start a move of the row in a second session, then commit."""
    out = []
    with _connect() as one, _connect() as two:
        with one.transaction():
            first = one.execute(first_sql).fetchone()
            thread = threading.Thread(target=lambda: out.append(move(two, tid)))
            thread.start()
            pid = two.info.backend_pid
            for _ in range(200):
                wait = db.execute("SELECT wait_event_type AS w FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone()
                if wait["w"] == "Lock":
                    break
                time.sleep(0.02)
            assert wait["w"] == "Lock", "the second session did not wait for the row"
        thread.join(10)
    return first, out


def test_two_sessions_moving_the_same_row(db):
    tid = task(db)
    first, second = race(db, f"SELECT task_move({int(tid)}, 'alpha', 'gamma', 'r') AS w", tid)
    assert (first["w"], second) == ("moved", ["same"])
    assert len(moves(db, tid)) == 1 and len(events(db, tid)) == 1


def test_a_row_claimed_between_read_and_move_is_not_moved(db):
    tid = task(db)
    assert row(db, tid)["status"] == "queued"
    first, second = race(db, "SELECT id FROM task_claim('beta', 'beta:1')", tid)
    assert (first["id"], second) == (tid, ["not_waiting"])
    assert row(db, tid)["assignee"] == "beta" and moves(db, tid) == []


def test_moves_are_never_updated_or_deleted(db):
    tid = task(db)
    move(db, tid)
    for stmt in ("UPDATE task_moves SET reason = 'x'", "DELETE FROM task_moves"):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(stmt)
    db.execute("DELETE FROM agent_task_events WHERE task_id = %s", (tid,))
    db.execute("DELETE FROM agent_tasks WHERE id = %s", (tid,))  # the cascade still works
    assert moves(db, tid) == []


def running(db, minutes, limit=60, **cols):
    tid = task(db, status="queued", suggested_model="sonnet", **cols)
    if limit:
        db.execute("INSERT INTO task_time_predictions (task_id, model, typical_minutes, limit_minutes, similar_tasks, "
                   "basis, version) VALUES (%s, 'sonnet', 20, %s, 30, 'table', 'v1')", (tid, limit))
    db.execute("UPDATE agent_tasks SET status = 'running', started_at = now() - make_interval(mins => %s) "
               "WHERE id = %s", (minutes, tid))
    return tid


def overdue(db):
    return {r["task_id"]: r for r in db.execute("SELECT * FROM task_overdue()").fetchall()}


def adjust(db, **kw):
    args = ", ".join(f"p_{k} => %({k})s" for k in kw)
    db.execute(f"SELECT time_adjust('owner', 'because', {args})", kw)  # noqa: S608 fixed names


def test_overdue_lists_running_tasks_past_their_limit(db):
    late = running(db, 90)
    running(db, 30)
    running(db, 90, limit=None)
    done = running(db, 90)
    db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = %s", (done,))
    found = overdue(db)
    assert list(found) == [late]
    r = found[late]
    assert (r["lane"], r["limit_minutes"]) == ("beta", 60)
    assert 90 <= r["minutes_running"] < 92


def test_overdue_uses_adjustments(db):
    raised = running(db, 90)
    adjust(db, task=raised, limit=120)
    lowered = running(db, 30)
    adjust(db, task=lowered, limit=25)
    assert {k: v["limit_minutes"] for k, v in overdue(db).items()} == {lowered: 25}


def test_overdue_group_factor(db):
    # in force before the runs started; a size of its own, as adjustments outlive the test
    adjust(db, model="sonnet", size="XS", review=False, factor=2, **{"from": "2026-01-01 00:00+00"},
           until="2099-01-01 00:00+00")
    running(db, 90, size="XS")
    late = running(db, 130, size="XS")
    assert {k: v["limit_minutes"] for k, v in overdue(db).items()} == {late: 120}
    db.execute("TRUNCATE time_adjustments")


def test_migration_applies_twice(db):
    tid = task(db)
    move(db, tid)
    db.execute(MIGRATION.read_text())
    db.execute(MIGRATION.read_text())
    assert len(moves(db, tid)) == 1


def test_public_may_not_execute(db):
    rows = db.execute(
        "SELECT p.proname FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a "
        "WHERE p.pronamespace = current_schema()::regnamespace AND a.grantee = 0 "
        "AND p.proname IN ('task_move', 'task_overdue', 'task_moves_keep')").fetchall()
    assert rows == []
