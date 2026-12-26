"""Finance Paths view and finance_apply (task 1595): suggestions, numbering, links, apply, the page.

Fixture (now = Thu 2026-12-17 12:00 Eastern; quota 36% now, resets Tue Dec 22 20:00):
  alpha  60 Local Qwen S done (no cost: $0), 54 Claude Code Sonnet S done cost $1 and one at $20 (all Dec 10, timed),
         1 done "Review x" row with no VERDICT line (Sonnet, XS)
  open   alpha: 3 queued S rows labelled lane:sonnet, one running, one queued with a first start (both started);
         beta: 2 queued S rows labelled lane:sonnet, 1 queued M row (standing rule: Claude Code Sonnet)
  So the S rows move from Claude Code Sonnet to Local Qwen first: high confidence (60 and 55 done rows).
  "epic" is the Finance epic row (the registry setting finance_epic is pointed at it) that receives the apply note.
"""
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, fin_db, finance, finance_apply, finance_paths, quota
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.fin_db import FinanceStore
from taskdesk.quota import Power, QuotaHistory
from taskdesk.registry import Registry, RegistryCache

EAST = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=EAST)
RESETS = datetime(2026, 12, 22, 20, 0, tzinfo=EAST)
ROOT = Path(__file__).resolve().parent.parent
CSS = ROOT / "taskdesk" / "static" / "css"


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


def paths(world, readings, sel=None):
    fin_db._CACHES.clear()
    return finance_paths.context(FinanceStore(world), sel, now=NOW, lanes=finance.lanes_of(world.reg),
                                 finance_task=finance_paths.finance_epic(world.reg))


def labels_of(db, tid):
    return db.execute("SELECT labels FROM agent_tasks WHERE id = %s", (tid,)).fetchone()["labels"]


# ---------------------------------------------------------------- the numbers
def test_context(world, readings):
    c = paths(world, readings)
    assert c["ready"] is True
    keys = [x["key"] for x in c["cards"]]
    assert keys == ["route-S-local", "tier-5x", "order-projects", "review-verdict", "resize"]
    assert [x["number"] for x in c["cards"]] == [1, 2, 3, 4, 5]
    route = c["cards"][0]
    assert route["confidence"] == "high" and route["saving"] > 0
    assert route["n_rows"] == 7  # every S row on Sonnet; apply skips the 2 started ones
    assert c["summary"]["routed"] == 8 and c["summary"]["suggested"] == 7 and c["summary"]["high"] == 7
    assert c["subtitle"].count("done row") == 1 and "5 ways" in c["subtitle"]
    assert [r["lane"] for r in c["ladder"][1]["rungs"]] == list(finance.lanes_of(world.reg).ladder)
    assert c["ladder"][1]["head"]["kind"] == "ladder"  # S: local first is the route
    assert c["ladder"][2]["head"]["kind"] != "ladder"  # M: Local Qwen has no done rows


def test_ladder_matches_finance(world, readings):
    c = paths(world, readings)
    done = [r for r in FinanceStore(world).facts() if r["kind"] == "task" and r["status"] == "done"]
    rates = finance.rate_table(done, finance.lanes_of(world.reg))
    lad = finance.ladder("S", rates, finance.lanes_of(world.reg))
    got = c["ladder"][1]
    assert got["expected"] == pytest.approx(lad.expected)
    for mine, rg in zip(got["rungs"], lad.rungs, strict=True):
        assert (mine["n"], mine["reached"]) == (rg.n, pytest.approx(100 * rg.reached_by))
    assert got["rungs"][2]["thin"] is False and got["rungs"][0]["flag"] == ""
    assert c["ladder"][3]["rungs"][0]["flag"] == "no done rows: size average used"


def test_thin_rungs_are_marked_like_risk(world, readings):
    rungs = paths(world, readings)["ladder"][0]["rungs"]  # XS: only the one review row, in Sonnet
    assert rungs[1]["n"] == 1 and rungs[1]["thin"] is True and rungs[0]["thin"] is False  # n = 0 shows no chip


def test_no_quota_reading_drops_the_order_card(world, monkeypatch):
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory())
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    fin_db._CACHES.clear()
    c = finance_paths.context(FinanceStore(world), None, now=NOW, lanes=finance.lanes_of(world.reg),
                              finance_task=finance_paths.finance_epic(world.reg))
    assert "order-projects" not in [x["key"] for x in c["cards"]]
    assert c["sub"]["ok"] is False and c["portfolio"]["headroom"] is None
    assert all(r["fits"] is None for r in c["portfolio"]["rows"])


def test_quota_without_increments_shows_not_enough_readings_and_no_plan_suggestion(world, monkeypatch):
    from taskdesk.views.flow import templates
    hist = QuotaHistory([(NOW - timedelta(hours=1), 99.0)], RESETS, 99.0, True, False)
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: hist)
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    fin_db._CACHES.clear()
    c = finance_paths.context(FinanceStore(world), None, now=NOW, lanes=finance.lanes_of(world.reg),
                              finance_task=finance_paths.finance_epic(world.reg))
    assert "tier-5x" not in [x["key"] for x in c["cards"]]
    assert c["sub"]["ok"] is False and c["sub"]["no_burn"] is True
    html = templates.get_template("finance/_paths_subscription.html").render({**c, "reg": world.reg})
    assert "Not enough readings to tell" in html
    assert "0%" not in html


def test_headroom_is_dollars_per_point_times_points_left(world, readings):
    c = paths(world, readings)
    pf = c["portfolio"]
    assert pf["left_pct"] == pytest.approx(64) and pf["usd_per_point"] > 0
    assert pf["headroom"] == pytest.approx(64 * pf["usd_per_point"])
    assert [r["key"] for r in pf["rows"]] == sorted((r["key"] for r in pf["rows"]),
                                                    key=lambda k: next(x["avg"] for x in pf["rows"] if x["key"] == k))
    assert pf["rows"][-1]["running"] == pytest.approx(pf["total"]["avg"])


# ---------------------------------------------------------------- numbering shared with finance_apply
def test_numbers_and_keys_equal_finance_applys(world, readings):
    c = paths(world, readings)
    fin_db._CACHES.clear()
    for card in c["cards"]:
        for target in (str(card["number"]), card["key"]):
            out = []
            finance_apply.run(world, target, "M" if card["kind"] == "resize" else None, out=out.append, now=NOW)
            assert f"apply {card['number']} ({card['key']})" in out[0], out[0]
    assert _compute(world).numbers == {x["key"]: x["number"] for x in c["cards"]}


def test_subset_cards_keep_the_numbers_for_all_projects(world, readings):
    all_, sub = paths(world, readings), paths(world, readings, ["beta"])
    nums = {x["key"]: x["number"] for x in all_["cards"]}
    assert all(nums[x["key"]] == x["number"] for x in sub["cards"])
    route = sub["cards"][0]
    assert route["key"] == "route-S-local" and route["n_rows"] == 2 and route["subset_note"] is True


# ---------------------------------------------------------------- subset
def test_fleet_wide_parts_ignore_the_selection(world, readings):
    all_, sub = paths(world, readings), paths(world, readings, ["beta"])
    assert sub["subset"] is True
    assert sub["ladder"][1]["rungs"] == all_["ladder"][1]["rungs"]
    assert sub["sub"] == all_["sub"]
    assert sub["score"] == all_["score"]


def test_groups_and_portfolio_filter(world, readings):
    all_, sub = paths(world, readings), paths(world, readings, ["beta"])
    assert {g["key"] for g in all_["groups"]} == {"alpha", "beta"} and {g["key"] for g in sub["groups"]} == {"beta"}
    assert sum(g["rows"] for g in all_["groups"]) == all_["n_routable"] == 8
    assert sub["n_routable"] == 3 and [r["key"] for r in sub["portfolio"]["rows"]] == ["beta"]
    assert sub["portfolio"]["total"]["rows"] == 3 and sub["summary"]["routed"] == 3
    assert all(i["href"].startswith("/task/") for g in all_["groups"] for i in g["shown"])


def test_group_rows_carry_the_suggestion(world, readings):
    g = next(g for g in paths(world, readings)["groups"] if g["key"] == "alpha")
    assert g["n_sugg"] == 5 and g["saving"] > 0 and len(g["shown"]) == finance_paths.GROUP_ROWS
    assert g["left"] == g["rows"] - finance_paths.GROUP_ROWS
    top = g["shown"][0]
    assert top["route"] == "Local Qwen first" and top["then_up"] and top["src"] == "label"


def test_subscription(world, readings):
    s = paths(world, readings)["sub"]
    assert s["ok"] and s["plus"] == 100 and s["ended"] >= 1 and s["capped"] >= 1
    assert s["verdict"] in ("Stay on 5x", "Consider 20x") and s["cash_after"] == pytest.approx(s["cash"] + 100)


# ---------------------------------------------------------------- drill-down counts
def list_count(db, href):
    """How many rows /list shows for the link: the same Filters and the same counting function as the list page."""
    q = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    day = lambda k: date.fromisoformat(q[k]) if q.get(k) else None  # noqa: E731
    f = Filters(project=q.get("project"), kind=q.get("kind"), lane=q.get("lane"), likely=q.get("likely"),
                size=q.get("size"), phase=q.get("phase"),
                costed=q.get("costed") == "1", routable=q.get("routable") == "1", done_month=q.get("done_month"),
                timed=q.get("timed") == "1", has_cost=q.get("has_cost") == "1", done_after=day("done_after"),
                done_before=day("done_before"), done_on=day("done_on"))
    return db.counts(replace(f, state=None))[q.get("state", "all")]


@pytest.mark.parametrize("sel", [None, ["alpha"], ["beta"], ["alpha", "beta"]])
def test_every_link_lists_the_rows_it_counts(world, readings, sel):
    c = paths(world, readings, sel)
    assert len(c["figures"]) > 10
    for fig in c["figures"]:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]


def test_link_forms(world, readings):
    c = paths(world, readings)
    assert c["summary"]["routed_href"] == "/list?routable=1"
    rung = c["ladder"][1]["rungs"][0]
    assert rung["n_href"] == "/list?lane=Local+Qwen&size=S&state=done&kind=task"
    card = c["cards"][0]
    assert card["parts"][0]["href"] == "/list?size=S&likely=Claude+Code+Sonnet&routable=1"
    assert card["parts"][0]["n"] == card["n_rows"] == 7
    assert c["groups"][0]["href"] == f"/list?project={c['groups'][0]['key']}&routable=1"
    sub = paths(world, readings, ["alpha", "beta"])
    assert sub["portfolio"]["total"]["href"] == "/list?project=alpha%2Cbeta&routable=1"


def test_every_nonempty_count_has_a_link(world, readings):
    c = paths(world, readings)
    assert all(r["n_href"] for t in c["ladder"] for r in t["rungs"] if r["n"])
    assert all(r["n_href"] is None for t in c["ladder"] for r in t["rungs"] if not r["n"])
    assert all(g["href"] for g in c["groups"])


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


def test_no_project_rows_link_through_project_none(world, readings, db):
    # task 1621 (alpha review): the route group and portfolio row of rows without a project had no link.
    db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, size, labels)"
               " VALUES ('t', 'alpha', 'loose', 'b', 'queued', NULL, 'S', ARRAY['lane:sonnet'])")
    c = paths(world, readings)
    group = next(g for g in c["groups"] if g["key"] is None)
    row = next(r for r in c["portfolio"]["rows"] if r["key"] is None)
    for fig in (group, row):
        assert fig["href"] and "project=none" in fig["href"], fig
        assert list_count(world, fig["href"]) == fig["rows"] == 1
    for fig in c["figures"]:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]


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


# ---------------------------------------------------------------- the page
@pytest.fixture
def client(world, readings, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = world
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def test_page_renders(client, world):
    r = client.get("/finance/paths")
    assert r.status_code == 200, r.text
    html = r.text
    for title in ("The ladder, per size", "Suggestions", "Practice scorecard", "Subscription", "Route the open rows",
                  "All routed rows by project", "Portfolio", "Portfolio table", "How this is computed",
                  "Comment <code>apply N</code> here", "1 · route-S-local", "apply sets label lane:local on",
                  "estimate (main-agent use not metered)"):
        assert title in html, title
    assert "being built" not in html and "/static/css/finance_paths.css" in html
    assert f'hx-get="/notes/task/{world.ids["epic"]}"' in html
    assert "To take it: comment <code>apply 1</code> below." in html
    assert re.search(r'<a href="/task/\d+">#\d+</a>', html)


def test_page_subset_says_so(client):
    html = client.get("/finance/paths?project=beta").text
    assert "fleet-wide" in html.lower() and "Selected projects only" in html


def test_no_finance_view_says_being_built(client):
    for path in ("/finance", "/finance/risk", "/finance/paths"):
        assert "being built" not in client.get(path).text, path


def test_epic_id_is_the_registry_setting():
    reg = Registry(settings={"finance_epic": "1584"})
    assert finance_paths.finance_epic(reg) == 1584
    assert finance_paths.finance_epic(Registry()) == 0
    assert finance_paths.finance_epic(Registry(settings={"finance_epic": "x"})) == 0


def test_no_epic_hides_the_apply_section(world, readings):
    seeded = world.reg  # read before the swap: the loader must not read the cache it replaces
    world.registry_cache = RegistryCache(lambda: replace(seeded, settings={}))
    c = paths(world, readings)
    assert c["finance_task"] == 0
    from taskdesk.ui import templates  # the template hides the comment box at 0
    html = templates.get_template("finance/_paths_suggestions.html").render({**c, "reg": world.reg})
    assert "/notes/task/" not in html and "comment-box" not in html


def test_css_has_no_hex_colours_and_templates_no_literals():
    text = (CSS / "finance_paths.css").read_text()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text) and not re.search(r"\brgba?\(", text)
    for path in (ROOT / "taskdesk" / "templates" / "finance").glob("_paths_*.html"):
        assert not re.search(r"#[0-9a-fA-F]{6}\b|\brgba?\(", path.read_text()), path.name


def test_scorecard_points_at_the_suggestion_numbers(world, readings):
    c = paths(world, readings)
    local = next(r for r in c["score"] if r["id"] == "local")
    assert local["apply"] == [{"n": 1, "key": "route-S-local"}]
    assert next(r for r in c["score"] if r["id"] == "review")["apply"] == [{"n": 4, "key": "review-verdict"}]
    assert next(r for r in c["score"] if r["id"] == "sizing")["apply"] == [{"n": 5, "key": "resize"}]
    rev = next(r for r in c["score"] if r["id"] == "review")
    assert (rev["n"], rev["without"]) == (1, 1)
    # one count for "above their size's P90": the scorecard's equals the resize card's rows (alpha review)
    resize = next(s for s in _compute(world).fleet if s.key == "resize")
    assert next(r for r in c["score"] if r["id"] == "sizing")["far"] == len(resize.apply["rows"])
