"""Finance Risk view (task 1594): rates, committed, quota fan, time to done, sizing, practice change, links, page.

Fixture (now = Thu 2026-12-17 12:00 Eastern; quota 36% now, resets Tue Dec 22 20:00):
  alpha   6 Claude Code Opus S done, cost 1 2 3 4 5 20, each timed 1 h (one has a failed event); 2 Claude Code Sonnet M
          done, cost 3, timed 2 h (a thin cell: n = 2)
  books   4 Opus S done Dec 10 (cost 10, one has none), 3 Sonnet S done Dec 15 (cost 1, 1, none)   (practice change)
  beta    30 Local Qwen S done, timed 0.5 h; 5 Gemini S done, timed 0.55 h (P90 ticks 0.05 h apart)
  open    alpha S queued, beta M queued, books S queued; a Local Qwen row running for 5 h in alpha and in beta
          (all five are routable)
"""
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from registry_example import FIN

from taskdesk import deps, fin_db, finance, finance_risk, quota
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.fin_db import FinanceStore
from taskdesk.quota import QuotaHistory

EAST = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=EAST)
RESETS = datetime(2026, 12, 22, 20, 0, tzinfo=EAST)
CSS = Path(__file__).resolve().parent.parent / "taskdesk" / "static" / "css"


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


def ctx(world, readings, sel=None):
    fin_db._CACHES.clear()
    return finance_risk.context(FinanceStore(world), sel, now=NOW, lanes=finance.lanes_of(world.reg))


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


# ---------------------------------------------------------------- the numbers
def test_context_numbers(world, readings):
    c = ctx(world, readings)
    assert c["ready"] is True
    assert len(readings) == 1  # one quota_history call
    cells = {(v["lane"], v["size"]): v for v in c["manual"]["table"]}
    opus = cells["Claude Code Opus", "S"]
    assert opus["n"] == 10 and opus["thin"] is False
    assert cells["Claude Code Sonnet", "M"]["thin"] is True and cells["Claude Code Sonnet", "M"]["n"] == 2
    assert cells["Local Qwen", "M"]["empty"] and cells["Local Qwen", "M"]["n"] == 0
    assert len(c["manual"]["table"]) == 30 and len(c["manual"]["grid"]) == 6
    q = c["quota"]
    assert q["ok"] and q["pct"] == 36.0 and q["risk"].fan
    assert q["chart"]["points"] and q["chart"]["marks"] is not None
    assert c["committed"]["total"]["rows"] == 5  # 3 queued and 2 running rows are routable
    assert c["subtitle"].count("done row") == 1 and "open routable row" in c["subtitle"]
    assert "36%" in c["subtitle"]


def test_quota_stale_shows_no_reading(world, monkeypatch):
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory([], None, None, None, True))
    c = finance_risk.context(FinanceStore(world), None, now=NOW, lanes=finance.lanes_of(world.reg))
    assert c["quota"] == {"ok": False} and "no 7-day quota reading" in c["subtitle"]


def test_quota_without_increments_shows_not_enough_readings(world, monkeypatch):
    from taskdesk.views.flow import templates
    hist = QuotaHistory([(NOW - timedelta(hours=1), 99.0)], RESETS, 99.0, True, False)
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: hist)
    c = finance_risk.context(FinanceStore(world), None, now=NOW, lanes=finance.lanes_of(world.reg))
    assert c["quota"]["ok"] is False and c["quota"]["no_burn"] is True
    html = templates.get_template("finance/_risk_quota.html").render({**c, "reg": world.reg})
    assert "Not enough readings to tell" in html
    assert "0%" not in html


# ---------------------------------------------------------------- the thin rule
def test_thin_is_the_same_in_the_grid_and_the_table(world, readings):
    c = ctx(world, readings)
    grid = {(x["lane"], x["size"]): x["thin"] for row in c["manual"]["grid"] for x in row["cells"]}
    table = {(x["lane"], x["size"]): x["thin"] for x in c["manual"]["table"]}
    assert grid == {k: v for k, v in table.items() if k[0] != finance.lanes_of(world.reg).other}
    cells = {(x["lane"], x["size"]): x for x in c["manual"]["table"]}
    assert all(v == (cells[k]["n"] < finance.K) for k, v in table.items())
    assert any(table.values()) and not all(table.values())


def test_thin_cells_are_italic_in_both_places(client_html):
    html = client_html("/finance/risk")
    assert html.count("thin data") >= 2 * 2  # a chip in the grid and one in the table for each thin cell
    assert '<em class="bl"' in html


# ---------------------------------------------------------------- P90 ticks
def curve(lane, p90, n=10):
    return finance.Curve(lane, ((0.0, 1.0),), p90 / 2, p90, n, 0)


def test_p90_ticks_within_0_2_h_are_offset():
    curves = {"Claude Code Opus": curve("Claude Code Opus", 1.0), "Local Qwen": curve("Local Qwen", 1.15),
              "Gemini (Antigravity)": curve("Gemini (Antigravity)", 1.19), "alpha main (Opus)":
              curve("alpha main (Opus)", 4.0), "Claude Code Sonnet": curve("Claude Code Sonnet", 2.0, n=2)}
    ticks = finance_risk.p90_ticks(curves, lanes=FIN)["ticks"]
    by = {t["lane"]: t for t in ticks}
    assert "Claude Code Sonnet" not in by  # fewer than K timed rows: no P90
    assert len({by[k]["row"] for k in ("Claude Code Opus", "Local Qwen", "Gemini (Antigravity)")}) == 3
    assert len({t["row"] for t in ticks}) == len(ticks) == 4  # one row each, shortest P90 first
    close = sorted(ticks, key=lambda t: t["hours"])
    for a, b in zip(close, close[1:], strict=False):
        assert b["hours"] - a["hours"] >= finance_risk.TICK_GAP_H or a["row"] != b["row"]


def test_p90_ticks_of_the_fixture_do_not_collide(world, readings):
    ticks = ctx(world, readings)["ttd"]["ticks"]["ticks"]
    qwen = next(t for t in ticks if t["lane"] == "Local Qwen")
    gemini = next(t for t in ticks if t["lane"] == "Gemini (Antigravity)")
    assert abs(qwen["hours"] - gemini["hours"]) < 0.2 and qwen["row"] != gemini["row"]


# ---------------------------------------------------------------- subset
def test_fleet_wide_parts_ignore_the_selection(world, readings):
    all_, sub = ctx(world, readings), ctx(world, readings, ["beta"])
    assert sub["subset"] is True
    assert sub["manual"] == all_["manual"]
    assert sub["quota"]["risk"] == all_["quota"]["risk"]
    assert sub["ttd"]["lanes"] == all_["ttd"]["lanes"]
    assert [s["n"] for s in sub["sizing"]] == [s["n"] for s in all_["sizing"]]


def test_committed_and_at_risk_filter(world, readings):
    all_, sub = ctx(world, readings), ctx(world, readings, ["beta"])
    assert all_["committed"]["total"]["rows"] == 5 and sub["committed"]["total"]["rows"] == 2
    assert [b["key"] for b in sub["committed"]["bars"]] == ["beta"]
    assert {r["project"] for r in all_["ttd"]["late"]} == {"alpha", "beta"}
    assert {r["project"] for r in sub["ttd"]["late"]} == {"beta"}
    assert sub["ttd"]["late_all"] == 2  # the lane table still counts the fleet
    assert all(r["href"].startswith("/task/") for r in all_["ttd"]["late"])
    far = {f["id"] for s in all_["sizing"] for f in s["far"]}
    assert far  # the $20 Opus row is above the S cost P90
    assert not {f["id"] for s in sub["sizing"] for f in s["far"]} & far


def test_far_off_matches_sizing_check_without_a_selection(world, readings):
    fin_db._CACHES.clear()
    done = [r for r in FinanceStore(world).facts() if r["kind"] == "task" and r["status"] == "done"]
    want = finance.sizing_check(done, FIN)
    got = ctx(world, readings)["sizing"]
    for s in got:
        assert tuple(f["id"] for f in s["far"]) == want[s["size"]].far_off


# ---------------------------------------------------------------- practice change
def test_practice_change(world, readings):
    p = ctx(world, readings)["practice"]
    assert p["present"] and p["project"] == "books" and p["on"] == date(2026, 12, 14)
    ch = p["change"]
    assert (ch.before.rows, ch.before.n_cost, ch.after.rows, ch.after.n_cost) == (4, 3, 3, 2)
    assert ch.before.per_row == pytest.approx(10) and ch.after.per_row == pytest.approx(1)
    assert ch.drop_pct == pytest.approx(90)
    assert [s["name"] for s in p["sides"]] == ["Before", "After"]
    assert p["sides"][0]["w"] == pytest.approx(100) and p["sides"][1]["w"] == pytest.approx(10)
    assert p["early"] is True


def test_practice_change_needs_books_in_the_selection(world, readings):
    p = ctx(world, readings, ["alpha"])["practice"]
    assert p["present"] is False and p["missing"] == "Books is not in the selected projects"
    assert ctx(world, readings, ["alpha", "books"])["practice"]["present"] is True


# ---------------------------------------------------------------- drill-down counts
def list_count(db, href):
    """How many rows /list shows for the link: the same Filters and the same counting function as the list page."""
    q = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    day = lambda k: date.fromisoformat(q[k]) if q.get(k) else None  # noqa: E731
    f = Filters(project=q.get("project"), kind=q.get("kind"), lane=q.get("lane"), likely=q.get("likely"),
                size=q.get("size"),
                costed=q.get("costed") == "1", routable=q.get("routable") == "1", done_month=q.get("done_month"),
                timed=q.get("timed") == "1", has_cost=q.get("has_cost") == "1", done_after=day("done_after"),
                done_before=day("done_before"), done_on=day("done_on"))
    return db.counts(replace(f, state=None))[q.get("state", "all")]


@pytest.mark.parametrize("sel", [None, ["alpha", "beta"], ["books"], ["beta"]])
def test_every_link_lists_the_rows_it_counts(world, readings, sel):
    c = ctx(world, readings, sel)
    assert len(c["figures"]) > 20
    for fig in c["figures"]:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]


def test_link_forms(world, readings):
    c = ctx(world, readings)
    opus = next(v for v in c["manual"]["table"] if (v["lane"], v["size"]) == ("Claude Code Opus", "S"))
    assert opus["href"] == "/list?lane=Claude+Code+Opus&size=S&state=done&kind=task"
    alpha = next(b for b in c["committed"]["bars"] if b["key"] == "alpha")
    assert alpha["href"] == "/list?project=alpha&routable=1"
    sides = c["practice"]["sides"]
    assert sides[0]["rows_href"] == "/list?project=books&state=done&done_before=2026-12-14&kind=task"
    assert sides[1]["cost_href"] == "/list?project=books&has_cost=1&state=done&done_after=2026-12-14&kind=task"
    q = ctx(world, readings, ["alpha", "beta"])
    assert next(b for b in q["committed"]["bars"] if b["key"] == "alpha")["href"] == "/list?project=alpha&routable=1"
    assert q["committed"]["total"]["href"] == "/list?project=alpha%2Cbeta&routable=1"
    lane = next(r for r in c["ttd"]["lanes"] if r["lane"] == "Local Qwen")
    assert lane["timed_href"] == "/list?lane=Local+Qwen&state=done&timed=1&kind=task"


def test_every_nonempty_count_has_a_link(world, readings):
    c = ctx(world, readings)
    assert all(v["href"] for v in c["manual"]["table"] if v["n"])
    assert all(v["href"] is None for v in c["manual"]["table"] if not v["n"])
    assert all(s["n_href"] for s in c["sizing"] if s["n"])


def test_no_project_committed_bar_links_through_project_none(world, readings, db):
    # task 1621 (alpha review): the committed bar of rows without a project had no link; project=none lists them.
    db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, worker, size)"
               " VALUES ('t', 'alpha', 'loose', 'b', 'queued', NULL, 'Claude Code Sonnet', 'S')")
    c = ctx(world, readings)
    bar = next(b for b in c["committed"]["bars"] if b["key"] is None)
    assert bar["href"] and "project=none" in bar["href"]
    assert list_count(world, bar["href"]) == bar["rows"] == 1
    for fig in c["figures"]:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]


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


# ---------------------------------------------------------------- the page
@pytest.fixture
def client(world, readings, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    orig = finance_risk.context
    monkeypatch.setattr(finance_risk, "context", lambda s, sel, now=NOW, **kw: orig(s, sel, now=now, **kw))
    app = create_app()
    app.state.db = world
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


@pytest.fixture
def client_html(client):
    def get(path):
        r = client.get(path)
        assert r.status_code == 200, r.text
        return r.text
    return get


def test_page_renders(client):
    html = client.get("/finance/risk").text
    for title in ("Rate manual", "Committed cost", "Quota risk", "Time to done", "Sizing check", "Practice change",
                  "Full rate table", "Lane table", "Started rows past their lane’s P90", "How this is computed",
                  "All projects, simulated together"):
        assert title in html, title
    assert "being built" not in html
    assert "/static/css/finance_risk.css" in html
    assert 'class="gauge"' in html and "fan" in html
    # the fan chart has tooltips, not links: nothing inside it points anywhere
    fan = html[html.index('class="chart desk-only fan"'):]
    fan = fan[:fan.index("</svg>")]
    assert "<a " not in fan and "<title>" in fan


def test_page_subset(client):
    html = client.get("/finance/risk?project=alpha&project=beta").text
    assert "Books is not in the selected projects" in html
    assert "Fleet-wide" in html
    assert client.get("/finance/risk?project=books&project=beta").status_code == 200


def test_css_has_no_hex_colours_and_no_literals():
    for name in ("finance.css", "finance_risk.css"):
        text = (CSS / name).read_text()
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text), name
        assert not re.search(r"\brgba?\(", text), name


def test_templates_have_no_colour_literals():
    for path in (CSS.parent.parent / "templates" / "finance").glob("_risk_*.html"):
        assert not re.search(r"#[0-9a-fA-F]{6}\b|\brgba?\(", path.read_text()), path.name
