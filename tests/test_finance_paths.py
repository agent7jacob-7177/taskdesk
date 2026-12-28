"""The Finance suggestions and finance_apply (task 1595): numbering, apply. Their page: tests/test_finance_planned.py.

Fixture (now = Thu 2026-12-17 12:00 Eastern; quota 36% now, resets Tue Dec 22 20:00):
  alpha  60 Local Qwen S done (no cost: $0), 54 Claude Code Sonnet S done cost $1 and one at $20 (all Dec 10, timed),
         1 done "Review x" row with no VERDICT line (Sonnet, XS)
  open   alpha: 3 queued S rows labelled lane:sonnet, one running, one queued with a first start (both started);
         beta: 2 queued S rows labelled lane:sonnet, 1 queued M row (standing rule: Claude Code Sonnet)
  So the S rows move from Claude Code Sonnet to Local Qwen first: high confidence (60 and 55 done rows).
  "epic" is the Finance epic row (the registry setting finance_epic is pointed at it) that receives the apply note.
"""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from taskdesk import fin_db, finance, finance_apply, finance_paths, quota
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.fin_db import FinanceStore
from taskdesk.quota import Power, QuotaHistory
from taskdesk.registry import Registry, RegistryCache

EAST = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=EAST)
RESETS = datetime(2026, 12, 22, 20, 0, tzinfo=EAST)


def east(*a):
    return datetime(*a, tzinfo=EAST)


@pytest.fixture
def data(db, schema, test_dsn):
    fin_db._CACHES.clear()
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="alpha"))
    yield database
    database.close()
    fin_db._CACHES.clear()


@pytest.fixture
def readings(monkeypatch):
    series, t = [], datetime(2026, 12, 1, 12, tzinfo=UTC)
    while t <= NOW:
        day = (t - datetime(2026, 12, 1, tzinfo=UTC)).days
        series.append((t, min(100.0, 15 * day) if t < datetime(2026, 12, 8, 12, tzinfo=UTC) else 4.0 * (day - 7)))
        t += timedelta(hours=6)
    history = QuotaHistory(series, RESETS, 36.0, True, False)
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: history)
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power(None, {"A": 60.0, "B": 40.0}, {}, False))


def task(db, project, worker, cost, done=None, status="queued", size="S", title="x", labels=(), started=None,
         kind="task"):
    db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
               (project, project.title()))
    tid = db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, cost_usd, worker, size,"
        " labels, started_at, kind) VALUES ('t', 'alpha', %s, 'b', %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (title, status, project, cost, worker, size, list(labels), started or (done - timedelta(hours=1) if done
                                                                              else None), kind)).fetchone()["id"]
    if done:
        db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 't', 'done', %s)", (tid, done))
    return tid


@pytest.fixture
def world(db, data, monkeypatch):
    done = east(2026, 12, 10, 12)
    for _ in range(60):
        task(db, "alpha", "local Qwen on box", None, done, "done")
    for _ in range(54):
        task(db, "alpha", "Claude Code Sonnet", 1, done, "done")
    task(db, "alpha", "Claude Code Sonnet", 20, done, "done")
    task(db, "alpha", "Claude Code Sonnet", None, done, "done", size="XS", title="Review x")
    ids = {"queued": [], "beta": []}
    for _ in range(3):
        ids["queued"].append(task(db, "alpha", None, None, labels=["lane:sonnet"]))
    ids["running"] = task(db, "alpha", None, None, status="running", labels=["lane:sonnet"], started=NOW)
    ids["begun"] = task(db, "alpha", None, None, labels=["lane:sonnet"], started=NOW - timedelta(hours=3))
    for _ in range(2):
        ids["beta"].append(task(db, "beta", None, None, labels=["lane:sonnet"]))
    ids["m"] = task(db, "beta", None, None, size="M")
    ids["epic"] = task(db, "alpha", None, None, kind="epic", title="Finance")
    seeded = data.reg  # the example registry, with the Finance epic pointed at this row
    data.registry_cache = RegistryCache(
        lambda: replace(seeded, settings={**seeded.settings, "finance_epic": str(ids["epic"])}))
    data.ids = ids
    return data


def _compute(world):
    return finance_paths.compute(FinanceStore(world), NOW, lanes=finance.lanes_of(world.reg))


def cards(world, sel=None):
    """What ``compute`` suggests for the selection, by key."""
    fin_db._CACHES.clear()
    return {s.key: s for s in finance_paths.compute(FinanceStore(world), NOW, sel, lanes=finance.lanes_of(world.reg))
            .suggestions}


def labels_of(db, tid):
    return db.execute("SELECT labels FROM agent_tasks WHERE id = %s", (tid,)).fetchone()["labels"]


# ---------------------------------------------------------------- the numbers
def test_suggestions_and_their_numbers(world, readings):
    got = cards(world)
    assert list(got) == ["route-S-local", "tier-5x", "order-projects", "review-verdict", "resize"]
    assert [s.number for s in got.values()] == [1, 2, 3, 4, 5]
    route = got["route-S-local"]
    assert route.confidence == "high" and route.saving > 0
    assert len(route.rows) == 7  # every S row on Sonnet; apply skips the 2 started ones


def test_no_quota_reading_drops_the_order_card(world, monkeypatch):
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory())
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    assert "order-projects" not in cards(world)
    assert _compute(world).quota_view["ok"] is False and _compute(world).headroom is None


def test_quota_without_increments_gives_no_forecast_and_no_plan_suggestion(world, monkeypatch):
    hist = QuotaHistory([(NOW - timedelta(hours=1), 99.0)], RESETS, 99.0, True, False)
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: hist)
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    assert "tier-5x" not in cards(world)
    assert _compute(world).quota_view == {"ok": False, "no_burn": True, "pct": 99.0}


def test_headroom_is_dollars_per_point_times_points_left(world, readings):
    p = _compute(world)
    assert p.quota_view["pct"] == 36 and p.usd_per_point > 0
    assert p.headroom == pytest.approx(64 * p.usd_per_point)


# ---------------------------------------------------------------- numbering shared with finance_apply
def test_numbers_and_keys_equal_finance_applys(world, readings):
    got = cards(world)
    fin_db._CACHES.clear()
    for s in got.values():
        for target in (str(s.number), s.key):
            out = []
            finance_apply.run(world, target, "M" if s.kind == "resize" else None, out=out.append, now=NOW)
            assert f"apply {s.number} ({s.key})" in out[0], out[0]
    assert _compute(world).numbers == {s.key: s.number for s in got.values()}


def test_subset_suggestions_keep_the_numbers_for_all_projects(world, readings):
    all_, sub = cards(world), cards(world, ["beta"])
    assert all(all_[k].number == s.number for k, s in sub.items())
    assert next(iter(sub)) == "route-S-local" and len(sub["route-S-local"].rows) == 2


# ---------------------------------------------------------------- finance_apply
def test_started_rows_are_skipped_and_named(world, readings, db):
    ids = world.ids
    out = []
    assert finance_apply.run(world, "1", out=out.append, now=NOW) == 0
    assert "Dry run" in out[0] and f"#{ids['running']} already started (running)" in out[0]
    assert f"#{ids['begun']} already started (queued)" in out[0]
    assert labels_of(db, ids["queued"][0]) == ["lane:sonnet"]  # a dry run changes nothing


def test_apply_route_sets_the_label_on_unstarted_rows_only(world, readings, db):
    ids = world.ids
    out = []
    assert finance_apply.run(world, "route-S-local", apply=True, out=out.append, now=NOW) == 0
    for tid in (*ids["queued"], *ids["beta"]):
        assert labels_of(db, tid) == ["lane:local"]
    assert labels_of(db, ids["running"]) == ["lane:sonnet"] and labels_of(db, ids["begun"]) == ["lane:sonnet"]
    assert "done, set label lane:local on 5 rows" in out[0]


def test_apply_writes_the_summary_note_on_the_epic(world, readings, db):
    finance_apply.run(world, "1", apply=True, out=lambda t: None, now=NOW)
    notes = db.execute("SELECT body, created_by FROM agent_notes WHERE task_id = %s", (world.ids["epic"],)).fetchall()
    assert len(notes) == 1 and notes[0]["created_by"] == "alpha"
    assert notes[0]["body"].startswith("apply 1 (route-S-local): done")
    ev = db.execute("SELECT actor FROM agent_task_events WHERE task_id = %s AND kind = 'edited'",
                    (world.ids["queued"][0],)).fetchall()
    assert ev and {e["actor"] for e in ev} == {"alpha"}


def test_applied_route_moves_the_likely_lane(world, readings, db):
    finance_apply.run(world, "1", apply=True, out=lambda t: None, now=NOW)
    fin_db._CACHES.clear()
    keys = [x.key for x in _compute(world).fleet]
    assert keys.count("route-S-local") == 1  # the two started rows are still on Sonnet: still suggested
    out = []  # the 5 relabelled rows are now likely Local Qwen, so only the 2 started rows are left, and they stay
    assert finance_apply.run(world, "route-S-local", out=out.append, now=NOW) == 3
    assert "skipped 2" in out[0] and "already started" in out[0]


def test_order_sets_priorities_highest_first(world, readings, db):
    out = []
    assert finance_apply.run(world, "order-projects", apply=True, out=out.append, now=NOW) == 0
    prio = {r["id"]: r["priority"] for r in db.execute(
        "SELECT id, priority FROM agent_tasks WHERE project IN ('alpha', 'beta') AND kind = 'task'").fetchall()}
    fin_db._CACHES.clear()
    order = next(s for s in _compute(world).fleet if s.kind == "order").apply["value"]
    assert order[0] != order[-1]
    first = next(r for r in FinanceStore(world).facts() if r["project"] == order[0] and r["status"] == "queued"
                 and r["id"] in prio)
    last = next(r for r in FinanceStore(world).facts() if r["project"] == order[-1] and r["status"] == "queued")
    assert prio[first["id"]] > prio[last["id"]]
    assert world.ids["running"] not in prio or prio[world.ids["running"]] == 0  # started rows keep their priority


def test_order_never_lowers_a_row_and_stays_inside_the_normal_scale(world, readings, db):
    # The dispatcher claims by priority DESC and open rows use 0-4 (4 = urgent): 'order' raises rows to 3/2/1 by
    # thirds of the order, and a row already at or above its band keeps its priority (alpha review, task 1595).
    urgent = world.ids["queued"][0]
    db.execute("UPDATE agent_tasks SET priority = 4 WHERE id = %s", (urgent,))
    out = []
    assert finance_apply.run(world, "order-projects", apply=True, out=out.append, now=NOW) == 0
    prio = {r["id"]: r["priority"] for r in db.execute(
        "SELECT id, priority FROM agent_tasks WHERE project IN ('alpha', 'beta') AND kind = 'task'").fetchall()}
    assert prio[urgent] == 4
    assert max(p for i, p in prio.items() if i != urgent) <= 3
    assert f"#{urgent} priority 4 already at or above" in out[0]


def test_resize_needs_the_size(world, readings):
    out = []
    assert finance_apply.run(world, "5", out=out.append, now=NOW) == 2 and "needs the size" in out[0]
    assert finance_apply.run(world, "resize", "Q", out=out.append, now=NOW) == 2 and "bad size" in out[-1]
    assert finance_apply.run(world, "resize", "M", out=out.append, now=NOW) == 0 and "set size M" in out[-1]


def test_resize_applies_the_size(world, readings, db):
    assert finance_apply.run(world, "resize", "m", apply=True, out=lambda t: None, now=NOW) == 0
    far = db.execute("SELECT size FROM agent_tasks WHERE cost_usd = 20").fetchone()
    assert far["size"] == "M"


def test_unknown_suggestion_and_a_value_where_none_is_wanted(world, readings):
    out = []
    assert finance_apply.run(world, "99", out=out.append, now=NOW) == 2 and "Current suggestions" in out[0]
    assert finance_apply.run(world, "nope", out=out.append, now=NOW) == 2
    assert finance_apply.run(world, "1", "M", out=out.append, now=NOW) == 2 and "takes no value" in out[-1]


def test_tier_and_review_have_no_automatic_action(world, readings, db):
    out = []
    assert finance_apply.run(world, "tier-5x", apply=True, out=out.append, now=NOW) == 3
    assert "Alex acts on it" in out[0]
    assert finance_apply.run(world, "4", apply=True, out=out.append, now=NOW) == 3
    assert "alpha · main acts on it" in out[-1]
    assert db.execute("SELECT count(*) AS n FROM agent_notes").fetchone()["n"] == 0


def test_nothing_to_apply_when_every_row_has_started(world, readings, db):
    db.execute("UPDATE agent_tasks SET started_at = now() WHERE labels = ARRAY['lane:sonnet']")
    out = []
    assert finance_apply.run(world, "1", apply=True, out=out.append, now=NOW) == 3


def test_never_runs_as_the_web_role(capsys):
    assert finance_apply.main(["1", "--dsn", "service=x user=taskdesk_app"]) == 2
    assert "never runs as taskdesk_app" in capsys.readouterr().out


def test_no_quota_reading_refuses_numeric_target(world, readings, monkeypatch):
    """When quota readings are missing, a numeric target is refused with exit 2."""
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory())
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    out = []
    rc = finance_apply.run(world, "3", out=out.append, now=NOW)
    assert rc == 2
    assert len(out) == 1 and "No quota readings" in out[0] and "apply resize" in out[0]


def test_no_quota_reading_accepts_key_target(world, readings, db, monkeypatch):
    """When quota readings are missing, key-based targets still work."""
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory())
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    out = []
    rc = finance_apply.run(world, "resize", "M", apply=True, out=out.append, now=NOW)
    assert rc == 0
    assert "set size" in out[0]


def test_reading_without_burn_still_accepts_a_number(world, readings, monkeypatch):
    """Right after a weekly reset there is a reading but no forecast: the page numbers from the same one."""
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory([], RESETS, 1.0, True, False))
    assert _compute(world).quota_view["ok"] is False
    out = []
    finance_apply.run(world, "2", out=out.append, now=NOW)
    assert out[0].startswith(("apply 2 (", "Dry run, nothing changed. apply 2 ("))


def test_with_quota_reading_numeric_target_works(world, readings, db):
    """When quota readings are present, numeric targets work unchanged."""
    out = []
    rc = finance_apply.run(world, "3", out=out.append, now=NOW)
    assert rc == 0
    assert "Dry run" in out[0]


# ---------------------------------------------------------------- the epic setting
def test_epic_id_is_the_registry_setting():
    reg = Registry(settings={"finance_epic": "1584"})
    assert finance_paths.finance_epic(reg) == 1584
    assert finance_paths.finance_epic(Registry()) == 0
    assert finance_paths.finance_epic(Registry(settings={"finance_epic": "x"})) == 0
