"""FinanceStore reads (task 1591): facts, ledger cash by cadence, metered days, dollars per quota point."""
import json
from datetime import UTC, date, datetime, timedelta

import pytest
from registry_example import FIN

from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.fin_db import FinanceStore, dollars_per_point
from taskdesk.quota import QuotaHistory

GOOD = {"kind": "cost", "category": "subscription", "vendor": "Anthropic", "item": "Claude Max",
        "amount_usd": 120, "cadence": "month", "starts_on": "2026-01-01", "source": "notes"}


@pytest.fixture
def store(db, schema, test_dsn):
    db.execute("TRUNCATE fin_ledger_events, fin_ledger CASCADE")
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield FinanceStore(database)
    database.close()


def add(db, **over):
    f = json.dumps({**GOOD, **over})
    return db.execute("SELECT fin_entry_add('alpha', %s::jsonb) AS id", (f,)).fetchone()["id"]


def task(db, project="books", cost=None, done=None, status="done", worker="Claude Code Sonnet"):
    db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (project, project))
    tid = db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, cost_usd, worker, size) "
        "VALUES ('t', 'alpha', 'x', 'b', %s, %s, %s, %s, 'S') RETURNING id",
        (status, project, cost, worker)).fetchone()["id"]
    if done:
        db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 't', 'done', %s)", (tid, done))
    return tid


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def by_item(rows):
    return {r["item"]: r["monthly_usd"] for r in rows}


# ---------------------------------------------------------------- facts / ledger
def test_facts_with_and_without_projects(db, store):
    a, b = task(db, "books"), task(db, "wiki")
    assert {r["id"] for r in store.facts()} == {a, b}
    assert [r["id"] for r in store.facts(["wiki"])] == [b]
    assert {"lane", "likely_lane", "routable", "done_at"} <= set(store.facts()[0])


def test_ledger_newest_first_and_removed(db, store):
    a, b = add(db, item="a"), add(db, item="b")
    db.execute("SELECT fin_entry_remove(%s, 'alpha')", (a,))
    store._cache.clear()
    assert [r["item"] for r in store.ledger()] == ["b"]
    assert [r["item"] for r in store.ledger(include_removed=True)] == ["b", "a"]
    assert b > a


def test_ledger_cached_60s(db, store):
    add(db, item="a")
    assert len(store.ledger()) == 1
    add(db, item="b")
    assert len(store.ledger()) == 1


def test_cache_shared_by_stores_over_one_database(db, store):
    # the views build a FinanceStore per request; the cache must survive that
    store._cache.clear()
    add(db, item="a")
    assert len(store.ledger()) == 1
    add(db, item="b")
    assert len(FinanceStore(store._db).ledger()) == 1


# ---------------------------------------------------------------- cash_month
DEC = date(2026, 12, 15)


def test_cash_cadences(db, store):
    add(db, item="month", amount_usd=100)
    add(db, item="year", amount_usd=120, cadence="year")
    add(db, item="kwh", amount_usd=0.5, cadence="per_kwh", category="electricity")
    rows = store.cash_month(DEC, None)
    assert by_item(rows) == {"month": 100, "year": 10, "kwh": None}
    assert by_item(store.cash_month(DEC, 200.0))["kwh"] == 100
    r = next(r for r in rows if r["item"] == "month")
    assert {"kind", "category", "vendor", "project", "confidence", "source"} <= set(r)


def test_once_in_its_month_only(db, store):
    add(db, item="dom", amount_usd=15, cadence="once", starts_on="2026-12-03")
    assert by_item(store.cash_month(DEC, None)) == {"dom": 15}
    assert store.cash_month(date(2026, 11, 1), None) == []
    assert store.cash_month(date(2027, 1, 1), None) == []


def test_once_spread_edges(db, store):
    add(db, item="gpu", amount_usd=3600, cadence="once", starts_on="2026-03-20", spread_months=36, category="hardware")
    assert store.cash_month(date(2026, 2, 1), None) == []
    assert by_item(store.cash_month(date(2026, 3, 1), None)) == {"gpu": 100}
    assert by_item(store.cash_month(date(2029, 2, 1), None)) == {"gpu": 100}   # month 36 of 36
    assert store.cash_month(date(2029, 3, 1), None) == []


def test_ended_and_removed_excluded(db, store):
    a = add(db, item="ended")
    db.execute("SELECT fin_entry_end(%s, 'alpha', '2026-11-30')", (a,))
    c = add(db, item="ends-in-month")
    db.execute("SELECT fin_entry_end(%s, 'alpha', '2026-12-01')", (c,))
    r = add(db, item="removed")
    db.execute("SELECT fin_entry_remove(%s, 'alpha')", (r,))
    add(db, item="future", starts_on="2027-01-01")
    assert set(by_item(store.cash_month(DEC, None))) == {"ends-in-month"}


# ---------------------------------------------------------------- metered_daily
def test_metered_daily_eastern_boundary(db, store):
    task(db, cost=1.5, done=utc(2026, 12, 10, 4, 30))    # 23:30 EST on the 9th
    task(db, cost=2.0, done=utc(2026, 12, 10, 5, 30))    # 00:30 EST on the 10th
    task(db, cost=0.25, done=utc(2026, 12, 10, 6, 0))
    task(db, cost=None, done=utc(2026, 12, 10, 6, 0))    # no cost: left out
    task(db, cost=9, done=utc(2026, 12, 1, 6, 0))        # before since
    rows = store.metered_daily(utc(2026, 12, 5))
    got = {r["day"].isoformat(): (r["usd"], r["rows"]) for r in rows}
    assert got == {"2026-12-09": (1.5, 1), "2026-12-10": (2.25, 2)}
    assert store.metered_daily(utc(2026, 12, 5), ["wiki"]) == []
    assert rows[0]["project"] == "books" and rows[0]["lane"] == "Claude Code Sonnet"


# ---------------------------------------------------------------- dollars_per_point
def facts(*rows, lane="Claude Code Sonnet"):
    return [{"kind": "task", "status": "done", "done_at": at, "cost_usd": c, "lane": lane} for at, c in rows]


def hist(resets, series):
    return QuotaHistory(series, resets, 10.0, True, False)


def test_dollars_per_point():
    reset = utc(2026, 12, 22, 1)           # current window starts 12-15 01:00; last complete 12-08 01:00 .. 12-15 01:00
    t0 = utc(2026, 12, 8, 1)
    series = [(t0 + timedelta(hours=h), v) for h, v in ((1, 10.0), (50, 80.0), (100, 40.0), (200, 5.0))]
    f = facts((utc(2026, 12, 9), 20), (utc(2026, 12, 12), 20), (utc(2026, 12, 13), None), (utc(2026, 12, 16), 99))
    f += facts((utc(2026, 12, 10), None), (utc(2026, 12, 11), None), lane="Local Qwen")  # no quota: not in the share
    got = dollars_per_point(hist(reset, series), f, lanes=FIN)
    assert got["usd_per_point"] == pytest.approx(0.5)
    assert got["measured_share"] == pytest.approx(2 / 3)
    assert got["window_start"] == t0 and got["window_end"] == utc(2026, 12, 15, 1)


def test_dollars_per_point_window_from_drop_and_none():
    t0 = utc(2026, 12, 1)
    series = [(t0 + timedelta(hours=h), v) for h, v in enumerate([10, 50, 90, 3, 5])]
    got = dollars_per_point(hist(None, series), facts((t0 - timedelta(days=1), 90)), lanes=FIN)
    assert got["usd_per_point"] == pytest.approx(1.0)   # window ends at the drop (03:00); peak 90
    assert got["window_end"] == t0 + timedelta(hours=3)
    assert dollars_per_point(hist(None, []), [], lanes=FIN) is None
    assert dollars_per_point(QuotaHistory(), [], lanes=FIN) is None
