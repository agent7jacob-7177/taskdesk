"""Calendar read functions (task 1561, SQL 026; contract docs/CALENDAR.md)."""
from datetime import UTC, datetime, timedelta

WIN = (datetime(2026, 12, 1, 5, tzinfo=UTC), datetime(2026, 12, 20, 5, tzinfo=UTC))


def task(db, title="t", assignee="alpha", status="done", project=None, start_after=None, due_at=None, cost=None):
    if project:
        db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (project, project))
    return db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, start_after, due_at, cost_usd) "
        "VALUES ('tester', %s, %s, 'b', %s, %s, %s, %s, %s) RETURNING id",
        (assignee, title, status, project, start_after, due_at, cost)).fetchone()["id"]


def ev(db, tid, kind, at):
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 'tester', %s, %s)",
               (tid, kind, at))


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def done_rows(db):
    return db.execute("SELECT * FROM calendar_done_daily(%s, %s)", WIN).fetchall()


def test_done_eastern_day_boundary(db):
    a = task(db)
    ev(db, a, "done", utc(2026, 12, 10, 4, 30))   # 23:30 EST on the 9th
    b = task(db)
    ev(db, b, "done", utc(2026, 12, 10, 5, 30))   # 00:30 EST on the 10th
    days = sorted(r["day"].isoformat() for r in done_rows(db))
    assert days == ["2026-12-09", "2026-12-10"]


def test_done_uses_latest_event_and_lanes(db):
    a = task(db, assignee="alpha", project="books", cost=1.5)
    ev(db, a, "done", utc(2026, 12, 3, 15))
    ev(db, a, "done", utc(2026, 12, 5, 15))
    b = task(db, assignee="alpha-main", project="books", cost=2)
    ev(db, b, "done", utc(2026, 12, 5, 16))
    c = task(db, assignee="alpha-main", project="books")
    ev(db, c, "done", utc(2026, 12, 5, 17))
    rows = {(r["day"].isoformat(), r["lane"]): r for r in done_rows(db)}
    assert set(rows) == {("2026-12-05", "alpha"), ("2026-12-05", "alpha-main")}
    assert rows[("2026-12-05", "alpha")]["n"] == 1 and rows[("2026-12-05", "alpha")]["cost_usd"] == 1.5
    assert rows[("2026-12-05", "alpha-main")]["n"] == 2 and rows[("2026-12-05", "alpha-main")]["project"] == "books"
    assert rows[("2026-12-05", "alpha-main")]["cost_usd"] == 2


def runs(db, w=WIN):
    return {r["id"]: r for r in db.execute("SELECT * FROM calendar_runs(%s, %s)", w).fetchall()}


def test_running_run_has_null_end(db):
    a = task(db, status="running")
    ev(db, a, "claimed", utc(2026, 12, 18, 10))
    ev(db, a, "running", utc(2026, 12, 18, 10, 1))
    r = runs(db)[a]
    assert r["started_at"] == utc(2026, 12, 18, 10) and r["ended_at"] is None and r["lane"] == "alpha"


def test_run_started_before_window_is_included(db):
    a = task(db)
    ev(db, a, "claimed", utc(2026, 11, 30, 23))
    ev(db, a, "done", utc(2026, 12, 1, 6))
    gone = task(db)
    ev(db, gone, "claimed", utc(2026, 11, 30, 20))
    ev(db, gone, "done", utc(2026, 11, 30, 21))
    after = task(db)
    ev(db, after, "claimed", WIN[1])
    got = runs(db)
    assert a in got and got[a]["ended_at"] == utc(2026, 12, 1, 6)
    assert gone not in got and after not in got


def test_run_without_start_event_skipped(db):
    a = task(db)
    ev(db, a, "created", utc(2026, 12, 5, 10))
    ev(db, a, "done", utc(2026, 12, 5, 11))
    assert a not in runs(db)


def test_dated_cancelled_excluded_overdue_included(db):
    now = datetime.now(UTC)
    inwin = (now - timedelta(days=1), now + timedelta(days=10))
    planned = task(db, status="queued", start_after=now + timedelta(days=2))
    due = task(db, status="queued", due_at=now + timedelta(days=3))
    cancelled = task(db, status="cancelled", due_at=now + timedelta(days=3))
    overdue = task(db, status="queued", due_at=now - timedelta(days=30))
    done_late = task(db, status="done", due_at=now - timedelta(days=30))
    outside = task(db, status="queued", due_at=now + timedelta(days=60))
    got = {r["id"]: r for r in db.execute("SELECT * FROM calendar_dated(%s, %s)", inwin).fetchall()}
    assert set(got) == {planned, due, overdue}
    assert cancelled not in got and done_late not in got and outside not in got
    assert got[planned]["lane"] == "alpha" and got[due]["due_at"] is not None


def test_functions_run_on_empty(db):
    assert done_rows(db) == [] and runs(db) == {}
    assert db.execute("SELECT * FROM calendar_dated(%s, %s)", WIN).fetchall() == []


def test_stopped_runs_end_and_reopened_done_not_counted(db):
    cancelled = task(db, status="cancelled")
    ev(db, cancelled, "claimed", utc(2026, 12, 5, 10))
    ev(db, cancelled, "cancelled", utc(2026, 12, 5, 12))
    failed = task(db, status="failed")
    ev(db, failed, "running", utc(2026, 12, 6, 10))
    ev(db, failed, "failed", utc(2026, 12, 6, 11))
    got = runs(db)
    assert got[cancelled]["ended_at"] == utc(2026, 12, 5, 12)
    assert got[failed]["ended_at"] == utc(2026, 12, 6, 11)
    late = (utc(2026, 12, 10), utc(2026, 12, 12))   # a stopped run never reaches later windows
    assert cancelled not in runs(db, late) and failed not in runs(db, late)
    reopened = task(db, status="queued")
    ev(db, reopened, "done", utc(2026, 12, 7, 15))
    assert all(r["day"].isoformat() != "2026-12-07" for r in done_rows(db))


def test_reopened_row_running_again_is_open(db):
    a = task(db, status="running")
    ev(db, a, "claimed", utc(2026, 12, 3, 10))
    ev(db, a, "done", utc(2026, 12, 3, 11))
    ev(db, a, "running", utc(2026, 12, 8, 10))
    assert runs(db)[a]["ended_at"] is None
    b = task(db, status="failed")
    ev(db, b, "claimed", utc(2026, 12, 3, 10))
    ev(db, b, "done", utc(2026, 12, 3, 11))
    ev(db, b, "failed", utc(2026, 12, 9, 10))
    assert runs(db)[b]["ended_at"] == utc(2026, 12, 9, 10)
