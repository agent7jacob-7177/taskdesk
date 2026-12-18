"""Finance ledger functions and the fin_task_facts view (task 1587, SQL 027; contract docs/FINANCE.md)."""
from datetime import UTC, datetime

import psycopg
import pytest

GOOD = {"kind": "cost", "category": "subscription", "vendor": "Anthropic", "item": "Claude Max",
        "amount_usd": 100, "cadence": "month", "starts_on": "2026-01-01", "source": "Alex's notes"}


@pytest.fixture
def fin(db):
    db.execute("TRUNCATE fin_ledger_events, fin_ledger CASCADE")
    return db


def add(db, **over):
    import json
    f = {**GOOD, **over}
    return db.execute("SELECT fin_entry_add('alpha', %s::jsonb) AS id", (json.dumps(f),)).fetchone()["id"]


def edit(db, i, ch, actor="alpha"):
    import json
    return db.execute("SELECT fin_entry_edit(%s, %s, %s::jsonb) AS r", (i, actor, json.dumps(ch))).fetchone()["r"]


def events(db, i):
    return db.execute("SELECT * FROM fin_ledger_events WHERE entry_id = %s ORDER BY id", (i,)).fetchall()


# ---------------------------------------------------------------- functions
def test_add_writes_row_and_one_event(fin):
    i = add(fin)
    row = fin.execute("SELECT * FROM fin_ledger WHERE id = %s", (i,)).fetchone()
    assert row["created_by"] == "alpha" and row["confidence"] == "assumed" and row["removed_at"] is None
    ev = events(fin, i)
    assert [(e["kind"], e["actor"]) for e in ev] == [("added", "alpha")]


@pytest.mark.parametrize("over,key", [
    ({"kind": "gift"}, "kind"), ({"category": "x"}, "category"), ({"vendor": " "}, "vendor"),
    ({"item": ""}, "item"), ({"amount_usd": -1}, "amount_usd"), ({"amount_usd": "abc"}, "amount_usd"),
    ({"cadence": "week"}, "cadence"), ({"starts_on": "nope"}, "starts_on"),
    ({"ends_on": "2025-01-01"}, "ends_on"), ({"spread_months": 0, "cadence": "once"}, "spread_months"),
    ({"spread_months": 3}, "spread_months"), ({"project": "ghost"}, "project"),
    ({"confidence": "maybe"}, "confidence"), ({"source": ""}, "source"), ({"bogus": 1}, "bogus"),
])
def test_add_invalid_raises_key(fin, over, key):
    with pytest.raises(psycopg.errors.CheckViolation) as ex:
        add(fin, **over)
    assert str(ex.value).startswith(f"invalid:{key}")
    assert fin.execute("SELECT count(*) AS n FROM fin_ledger_events").fetchone()["n"] == 0


def test_add_missing_required_field(fin):
    with pytest.raises(psycopg.errors.CheckViolation) as ex:
        fin.execute("SELECT fin_entry_add('a', '{}'::jsonb)")
    assert str(ex.value).startswith("invalid:kind")


def test_add_bad_actor(fin):
    with pytest.raises(psycopg.errors.CheckViolation):
        fin.execute("SELECT fin_entry_add('', %s::jsonb)", ('{"kind":"cost"}',))


def test_add_with_project_and_spread(fin):
    fin.execute("INSERT INTO agent_projects (key, name) VALUES ('books', 'Books')")
    i = add(fin, cadence="once", spread_months=36, project="books", category="hardware", amount_usd="1234.5678")
    row = fin.execute("SELECT * FROM fin_ledger WHERE id = %s", (i,)).fetchone()
    assert row["project"] == "books" and row["spread_months"] == 36 and str(row["amount_usd"]) == "1234.5678"


def test_edit_ok_one_event_with_actor(fin):
    i = add(fin)
    assert edit(fin, i, {"amount_usd": 200, "confidence": "confirmed"}, actor="ingest") == "ok"
    row = fin.execute("SELECT * FROM fin_ledger WHERE id = %s", (i,)).fetchone()
    assert row["amount_usd"] == 200 and row["confidence"] == "confirmed" and row["vendor"] == "Anthropic"
    ev = events(fin, i)
    assert [(e["kind"], e["actor"]) for e in ev] == [("added", "alpha"), ("edited", "ingest")]
    assert ev[1]["detail"] == {"amount_usd": 200, "confidence": "confirmed"}


def test_edit_codes(fin):
    i = add(fin)
    assert edit(fin, 999999, {"item": "x"}) == "not_found"
    assert edit(fin, i, {"cadence": "week"}) == "invalid:cadence"
    assert edit(fin, i, {"nope": 1}) == "invalid:nope"
    assert edit(fin, i, {"ends_on": "2020-01-01"}) == "invalid:ends_on"
    assert edit(fin, i, {}) == "invalid:changes"
    assert edit(fin, i, {"item": "x"}, actor="") == "invalid:actor"
    assert len(events(fin, i)) == 1   # nothing above wrote an event
    fin.execute("SELECT fin_entry_remove(%s, 'alpha')", (i,))
    assert edit(fin, i, {"item": "x"}) == "removed"


def test_end(fin):
    i = add(fin)
    assert fin.execute("SELECT fin_entry_end(%s, 'alpha', '2026-06-30') AS r", (i,)).fetchone()["r"] == "ok"
    assert str(fin.execute("SELECT ends_on FROM fin_ledger WHERE id = %s", (i,)).fetchone()["ends_on"]) == "2026-06-30"
    ev = events(fin, i)
    assert [(e["kind"], e["actor"]) for e in ev] == [("added", "alpha"), ("ended", "alpha")]
    assert ev[1]["detail"] == {"ends_on": "2026-06-30"}
    q = "SELECT fin_entry_end(%s, 'alpha', %s) AS r"
    assert fin.execute(q, (999999, "2026-06-30")).fetchone()["r"] == "not_found"
    assert fin.execute(q, (i, "2025-12-31")).fetchone()["r"] == "invalid:ends_on"
    assert fin.execute(q, (i, None)).fetchone()["r"] == "invalid:ends_on"
    assert len(events(fin, i)) == 2
    fin.execute("SELECT fin_entry_remove(%s, 'alpha')", (i,))
    assert fin.execute(q, (i, "2026-07-31")).fetchone()["r"] == "removed"


def test_remove(fin):
    i = add(fin)
    q = "SELECT fin_entry_remove(%s, %s) AS r"
    assert fin.execute(q, (999999, "alpha")).fetchone()["r"] == "not_found"
    assert fin.execute(q, (i, "")).fetchone()["r"] == "invalid:actor"
    assert fin.execute(q, (i, "owner")).fetchone()["r"] == "ok"
    assert fin.execute("SELECT removed_at FROM fin_ledger WHERE id = %s", (i,)).fetchone()["removed_at"] is not None
    assert [(e["kind"], e["actor"]) for e in events(fin, i)] == [("added", "alpha"), ("removed", "owner")]
    assert fin.execute(q, (i, "owner")).fetchone()["r"] == "removed"
    assert len(events(fin, i)) == 2


# ---------------------------------------------------------------- view
def utc(*a):
    return datetime(*a, tzinfo=UTC)


def task(db, title="t", worker=None, size=None, labels=(), brief="b", status="queued", assignee="alpha",
         kind="task", started_at=None):
    return db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, size, labels, worker, kind, started_at) "
        "VALUES ('tester', %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (assignee, title, brief, status, size, list(labels), worker, kind, started_at)).fetchone()["id"]


def ev(db, tid, kind, at):
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 'tester', %s, %s)",
               (tid, kind, at))


def facts(db, tid):
    return db.execute("SELECT * FROM fin_task_facts WHERE id = %s", (tid,)).fetchone()


@pytest.mark.parametrize("worker,lane", [
    ("local Qwen on beta", "Local Qwen"), ("Gemini 3 Pro", "Gemini (Antigravity)"),
    ("Claude Code Opus", "Claude Code Opus"), ("Claude Code Sonnet", "Claude Code Sonnet"),
    ("alpha main (Opus)", "alpha main (Opus)"), ("alpha subagent (Opus)", "alpha subagent (Opus)"),
    ("Claude Code Haiku", "Other / unattributed"), ("script", "Other / unattributed"),
    (None, "Other / unattributed"),
])
def test_lane(db, worker, lane):
    assert facts(db, task(db, worker=worker))["lane"] == lane


def test_one_row_per_task_and_columns(db):
    t = task(db, status="done")
    for k in ("claimed", "failed", "done"):
        ev(db, t, k, utc(2026, 12, 1, 10))
    assert db.execute("SELECT count(*) AS n FROM fin_task_facts").fetchone()["n"] == 1
    cols = set(facts(db, t))
    assert {"id", "project", "phase", "kind", "size", "assignee", "worker", "status", "attempt", "labels",
            "cost_usd", "cost_source", "lane", "first_start_at", "done_at", "trouble_events", "escalated_from",
            "lane_hint", "likely_lane", "main_work", "is_open", "routable", "parent_id", "title", "created_at",
            "due_at"} <= cols


def test_cost_source_and_escalated_from(db):
    t = task(db)
    db.execute("UPDATE agent_tasks SET progress = %s::jsonb WHERE id = %s",
               ('{"cost_source": "ccusage", "escalated_from": 7}', t))
    r = facts(db, t)
    assert r["cost_source"] == "ccusage" and r["escalated_from"] == 7
    assert facts(db, task(db))["escalated_from"] is None


def test_likely_lane_precedence(db):
    # label beats brief beats size
    a = task(db, size="L", labels=["local-agent"], brief="Lane: Claude Code Opus")
    assert facts(db, a)["likely_lane"] == "Local Qwen"
    b = task(db, size="XS", labels=["lane:sonnet"], brief="Lane: local Qwen")
    assert facts(db, b)["likely_lane"] == "Claude Code Sonnet"
    c = task(db, size="XS", brief="Lane: Claude Code Opus.")
    r = facts(db, c)
    assert r["likely_lane"] == "Claude Code Opus" and r["lane_hint"] == "Claude Code Opus"
    # unmapped lane label falls through to the brief, then the size
    d = task(db, size="S", labels=["lane:haiku"], brief="Lane: sonnet")
    assert facts(db, d)["likely_lane"] == "Claude Code Sonnet"
    e = task(db, size="S", labels=["lane:haiku"])
    assert facts(db, e)["likely_lane"] == "Local Qwen"
    # an explicit lane:<x> label wins over local-agent, whatever the label order
    f = task(db, size="S", labels=["lane:opus", "local-agent"])
    assert facts(db, f)["likely_lane"] == "Claude Code Opus"
    g = task(db, size="S", labels=["local-agent", "lane:sonnet"])
    assert facts(db, g)["likely_lane"] == "Claude Code Sonnet"
    assert facts(db, task(db, size="L", labels=["x-local-agent"]))["likely_lane"] == "Local Qwen"


@pytest.mark.parametrize("size,lane", [("XS", "Local Qwen"), ("S", "Local Qwen"), ("M", "Claude Code Sonnet"),
                                        ("L", "Claude Code Opus"), (None, None), ("XL", None)])
def test_likely_lane_size_rule(db, size, lane):
    assert facts(db, task(db, size=size))["likely_lane"] == lane


def test_lane_hint_earliest_word(db):
    t = task(db, size="L", brief="Intro.\nLane: Claude Code Sonnet (Opus only if its review fails)\nMore")
    r = facts(db, t)
    assert r["lane_hint"] == "Claude Code Sonnet" and r["likely_lane"] == "Claude Code Sonnet"
    t = task(db, size="S", brief="lane: opus then sonnet; qwen")
    assert facts(db, t)["lane_hint"] == "Claude Code Opus"
    t = task(db, size="S", brief="LANE:  alpha main")
    assert facts(db, t)["lane_hint"] == "alpha main (Opus)"
    t = task(db, size="S", brief="no hint here")
    assert facts(db, t)["lane_hint"] is None


@pytest.mark.parametrize("title", ["Plan x", "Review x", "Deploy x", "Seed x", "Backfill x", "Apply x", "Verify x",
                                   "Install x", "Planning ahead"])
def test_main_work_prefixes(db, title):
    r = facts(db, task(db, title=title, size="S"))
    assert r["main_work"] is True and r["routable"] is False


def test_main_work_other_ways_and_not(db):
    assert facts(db, task(db, title="Add x", size="S", labels=["plan"]))["main_work"] is True
    assert facts(db, task(db, title="Add x", size="S", brief="Lane: alpha main"))["main_work"] is True
    assert facts(db, task(db, title="Add x", size="S", labels=["lane:alpha main"]))["main_work"] is True
    assert facts(db, task(db, title="Add x", size="S"))["main_work"] is False
    assert facts(db, task(db, title="Replan x", size="S"))["main_work"] is False   # prefix, case-sensitive
    assert facts(db, task(db, title="plan x", size="S"))["main_work"] is False


def test_open_and_routable(db):
    for st in ("queued", "hold", "running", "claimed", "blocked", "failed"):
        r = facts(db, task(db, title="Add", size="M", status=st))
        assert r["is_open"] and r["routable"], st
    for st in ("done", "cancelled"):
        r = facts(db, task(db, size="M", status=st))
        assert not r["is_open"] and not r["routable"], st
    assert not facts(db, task(db, size="M", assignee="owner"))["is_open"]
    assert not facts(db, task(db, size="M", kind="epic"))["is_open"]
    r = facts(db, task(db, size="M", kind="admin"))
    assert not r["is_open"] and r["routable"] is False
    r = facts(db, task(db))   # open but unsized
    assert r["is_open"] and r["routable"] is False
    r = facts(db, task(db, size="XL"))
    assert r["is_open"] and r["routable"] is False
    for sz in ("XS", "S", "M", "L"):
        assert facts(db, task(db, size=sz))["routable"] is True


def test_done_at_and_first_start(db):
    t = task(db, status="done")
    ev(db, t, "claimed", utc(2026, 12, 1, 9))
    ev(db, t, "running", utc(2026, 12, 1, 8))
    ev(db, t, "done", utc(2026, 12, 2, 12))
    ev(db, t, "done", utc(2026, 12, 3, 12))
    ev(db, t, "heartbeat_state", utc(2026, 12, 1, 7))
    r = facts(db, t)
    assert r["done_at"] == utc(2026, 12, 3, 12) and r["first_start_at"] == utc(2026, 12, 1, 8)
    # started_at wins over events
    t2 = task(db, status="done", started_at=utc(2026, 12, 1, 6))
    ev(db, t2, "claimed", utc(2026, 12, 1, 9))
    assert facts(db, t2)["first_start_at"] == utc(2026, 12, 1, 6)
    # reopened: a done event but status is not done
    t3 = task(db, status="queued")
    ev(db, t3, "done", utc(2026, 12, 3, 12))
    r = facts(db, t3)
    assert r["done_at"] is None and r["first_start_at"] is None


def test_trouble_events(db):
    t = task(db, status="done")
    for k in ("failed", "requeued", "blocked", "failed", "claimed", "done", "cancelled", "retried"):
        ev(db, t, k, utc(2026, 12, 1, 10))
    assert facts(db, t)["trouble_events"] == 4
    assert facts(db, task(db))["trouble_events"] == 0


def test_lane_words_match_at_word_start_only(db):
    # "global" must not read as "local"; "local-agent" and "local Qwen" still do
    assert facts(db, task(db, size="M", brief="Lane: global pool"))["lane_hint"] is None
    assert facts(db, task(db, size="M", brief="Lane: local Qwen"))["lane_hint"] == "Local Qwen"


def test_escalated_from_ignores_non_numbers(db):
    t = task(db)
    db.execute("UPDATE agent_tasks SET progress = %s::jsonb WHERE id = %s", ('{"escalated_from": "#12"}', t))
    assert facts(db, t)["escalated_from"] is None


def test_has_verdict(db):
    a, b, c = task(db, title="Review x"), task(db, title="Review y"), task(db, title="Review z")
    db.execute("UPDATE agent_tasks SET result = %s WHERE id = %s", ("Checked it.\nVERDICT: APPROVE", a))
    db.execute("UPDATE agent_tasks SET result = %s WHERE id = %s", ("no verdict line", b))
    assert facts(db, a)["has_verdict"] is True
    assert facts(db, b)["has_verdict"] is False and facts(db, c)["has_verdict"] is False
