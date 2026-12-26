"""The quota forecast behind the suggestions (finance_risk._quota, finance.quota_risk) and the /list filters of the
Finance drill-downs (tasks 1592, 1594).

Fixture (now = Thu 2026-12-17 12:00 Eastern; quota 36% now, resets Tue Dec 22 20:00): done rows of three projects,
some timed, some with a cost, and open rows of which two have been running for 5 h.
"""
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from taskdesk import fin_db, finance, finance_risk, quota
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.quota import QuotaHistory

EAST = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=EAST)
RESETS = datetime(2026, 12, 22, 20, 0, tzinfo=EAST)


def east(*a):
    return datetime(*a, tzinfo=EAST)


@pytest.fixture
def data(db, schema, test_dsn):
    fin_db._CACHES.clear()
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()
    fin_db._CACHES.clear()


@pytest.fixture
def readings(monkeypatch):
    series, t = [], datetime(2026, 12, 1, 12, tzinfo=UTC)
    while t <= NOW:
        day = (t - datetime(2026, 12, 1, tzinfo=UTC)).days
        series.append((t, min(100.0, 12 * day) if t < datetime(2026, 12, 8, 12, tzinfo=UTC) else 4.0 * (day - 7)))
        t += timedelta(hours=6)
    history = QuotaHistory(series, RESETS, 36.0, True, False)
    calls = []
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: calls.append((s, e)) or history)
    return calls


def task(db, project, worker, cost, done=None, status="done", size="S", hours=None, trouble=False, started=None,
         title="x"):
    db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
               (project, project.title()))
    begun = started or (done - timedelta(hours=hours) if done and hours else None)
    tid = db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, cost_usd, worker, size,"
        " started_at)"
        " VALUES ('t', 'alpha', %s, 'b', %s, %s, %s, %s, %s, %s) RETURNING id",
        (title, status, project, cost, worker, size, begun)).fetchone()["id"]
    if done:
        db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 't', 'done', %s)", (tid, done))
    if trouble:
        db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 't', 'failed', %s)",
                   (tid, east(2026, 12, 9)))
    return tid


@pytest.fixture
def world(db, data):
    for i, c in enumerate((1, 2, 3, 4, 5, 20)):
        task(db, "alpha", "Claude Code Opus", c, east(2026, 12, 9, 12), hours=1, trouble=i == 0)
    for _ in range(2):
        task(db, "alpha", "Claude Code Sonnet", 3, east(2026, 12, 9, 12), size="M", hours=2)
    for c in (10, 10, 10, None):
        task(db, "books", "Claude Code Opus", c, east(2026, 12, 10, 12), hours=1)
    for c in (1, 1, None):
        task(db, "books", "Claude Code Sonnet", c, east(2026, 12, 15, 12), hours=1, trouble=c is None)
    for _ in range(30):  # enough rows that the two running ones (censored) leave a P90
        task(db, "beta", "local Qwen on box", None, east(2026, 12, 9, 12), hours=0.5)
    for _ in range(5):
        task(db, "beta", "Gemini 3", None, east(2026, 12, 9, 12), hours=0.55)
    for p in ("alpha", "books"):  # a done epic is not a done row: it must not be counted by any link
        eid = task(db, p, "Claude Code Opus", 7, east(2026, 12, 15, 12), hours=1)
        db.execute("UPDATE agent_tasks SET kind = 'epic' WHERE id = %s", (eid,))
    task(db, "alpha", "Claude Code Sonnet", None, status="queued", size="S", title="open one")
    task(db, "beta", "Claude Code Sonnet", None, status="queued", size="M")
    task(db, "books", "Claude Code Sonnet", None, status="queued", size="S")
    for p in ("alpha", "beta"):
        task(db, p, "local Qwen on box", None, status="running", size="S", started=NOW - timedelta(hours=5),
             title=f"stuck in {p}")
    return data


# ---------------------------------------------------------------- finance.py: the fan
def test_quota_risk_fan_has_the_day_boundaries_and_the_reset():
    now, reset = NOW, NOW + timedelta(days=2, hours=6)
    r = finance.quota_risk(50.0, now, reset, [10.0, 10.0], sims=100)
    assert [t for t, *_ in r.fan] == [now, now + timedelta(days=1), now + timedelta(days=2), reset]
    t, lo, mid, hi = r.fan[0]
    assert (lo, mid, hi) == (50.0, 50.0, 50.0)
    # every increment is 10 a day, the last day prorated to 6 h = 0.25 day: 50, 60, 70, 72.5
    assert [round(m, 1) for _t, _lo, m, _hi in r.fan] == [50.0, 60.0, 70.0, 72.5]
    assert r.fan[-1][2] == r.p50 and r.fan[-1][1] == r.p10 and r.fan[-1][3] == r.p90
    assert finance.quota_risk(1, now, now, [], sims=10).fan[0][1:] == (1, 1, 1)


def test_fan_spread_is_ordered():
    r = finance.quota_risk(20.0, NOW, NOW + timedelta(days=4), [2.0, 10.0, 30.0], sims=500)
    assert all(lo <= mid <= hi for _t, lo, mid, hi in r.fan)


# ---------------------------------------------------------------- finance_risk._quota
def forecast():
    hist = quota.quota_history(NOW - timedelta(days=21), NOW)
    return finance_risk._quota(NOW, EAST, hist)


def test_quota_with_readings(readings):
    q = forecast()
    assert q["ok"] is True and q["pct"] == 36.0 and q["risk"].fan and 0 <= q["risk"].p_cap <= 100


def test_quota_stale_or_missing_gives_no_forecast(monkeypatch):
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory([], None, None, None, True))
    assert forecast() == {"ok": False}


def test_quota_without_increments_gives_no_forecast(monkeypatch):
    hist = QuotaHistory([(NOW - timedelta(hours=1), 99.0)], RESETS, 99.0, True, False)
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: hist)
    assert forecast() == {"ok": False, "no_burn": True, "pct": 99.0}


# ---------------------------------------------------------------- the new Filters fields
def count(db, **f):
    return db.counts(Filters(**f))["all"]


def test_filter_timed(world):
    assert count(world, kind="task", timed=True) == 6 + 2 + 4 + 3 + 30 + 5
    assert count(world, kind="task", timed=True, lane="Local Qwen") == 30
    assert count(world, kind="task", timed=True, project="beta", state="done") == 35


def test_filter_has_cost(world):
    assert count(world, kind="task", has_cost=True) == 6 + 2 + 3 + 2  # a recorded cost of any size
    assert count(world, kind="task", has_cost=True, costed=True) == count(world, kind="task", costed=True)


def test_filter_done_after_and_before_are_eastern_midnight(world, db):
    assert count(world, project="books", kind="task", done_before=date(2026, 12, 14)) == 4
    assert count(world, project="books", kind="task", done_after=date(2026, 12, 14)) == 3
    edge = task(db, "books", "Claude Code Opus", 1, east(2026, 12, 14, 0, 0), hours=1)  # exactly midnight: after
    task(db, "books", "Claude Code Opus", 1, east(2026, 12, 13, 23, 59), hours=1)  # a minute earlier: before
    assert count(world, project="books", kind="task", done_after=date(2026, 12, 14)) == 4
    assert count(world, project="books", kind="task", done_before=date(2026, 12, 14)) == 5
    assert edge in {r["id"] for r in world.tasks(Filters(done_after=date(2026, 12, 14)), limit=100)}
    assert count(world, kind="task", done_after=date(2026, 12, 13), done_before=date(2026, 12, 14)) == 1
