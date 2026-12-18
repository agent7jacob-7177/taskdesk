"""Finance Spend view (task 1593): the numbers on fixture rows, the totals, every drill-down link, and the page.

Fixture (now = Thu 2026-12-17 12:00 Eastern). Done rows, cost in dollars, done time Eastern:
  1 alpha  Claude Code Opus      10.00  Dec 10        4 beta   Claude Code Opus   100.00  Nov 30 23:30 (LAST month)
  2 alpha  Claude Code Opus       5.00  Dec 17        5 gamma  local Qwen         no cost  Dec 10
  3 beta   Claude Code Sonnet     4.00  Dec 10        6 delta  alpha main        2.00  Dec 11
  7-11 e1..e5, Claude Code Sonnet, 1.00 each, Dec 12   12 (no project) Opus        3.00  Dec 12
  and one open row (alpha, size S, queued) that is routable. "omega" has a project row but no spend.
Rows with a cost: 1 2 3 4 6 7-11 12 = 11 rows. December (everything but row 4): 10 rows, $29.00. To date: $129.00.
Cash for December (31 days): Claude Max $100/month + one domain $12/year = $1 (charged to alpha) + electricity
$0.17/kWh x (60 + 40 W x 24 h x 31 d / 1000 = 74.4 kWh) = $12.648  ->  $113.648. Multiple = 29 / 113.648 = 0.26.
"""
import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, fin_db, finance, finance_spend, finance_view, quota
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.fin_db import FinanceStore
from taskdesk.quota import Power, QuotaHistory

EAST = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=EAST)
RESETS = datetime(2026, 12, 22, 20, 0, tzinfo=EAST)
CSS = Path(__file__).resolve().parent.parent / "taskdesk" / "static" / "css"


def east(*a):
    return datetime(*a, tzinfo=EAST)


@pytest.fixture
def data(db, schema, test_dsn):
    db.execute("TRUNCATE fin_ledger_events, fin_ledger CASCADE")
    fin_db._CACHES.clear()
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()
    fin_db._CACHES.clear()


@pytest.fixture
def readings(monkeypatch):
    """Fixed Prometheus readings: 100 W of UPS load; quota rises to 100 by Dec 7, resets Dec 8, 36% now."""
    series, t = [], datetime(2026, 12, 2, 12, tzinfo=UTC)
    while t <= NOW:
        day = (t - datetime(2026, 12, 2, tzinfo=UTC)).days
        series.append((t, min(100.0, 15 * day) if t < datetime(2026, 12, 8, 12, tzinfo=UTC)
                       else 5.0 + 2.5 * (day - 6)))
        t += timedelta(hours=6)
    history = QuotaHistory(series, RESETS, 36.0, True, False)
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: history)
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power(None, {"A": 60.0, "B": 40.0}, {}, False))


def task(db, project, worker, cost, done=None, status="done", size="M", title="x"):
    if project:
        db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                   (project, project.title()))
    tid = db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, cost_usd, worker, size)"
        " VALUES ('t', 'alpha', %s, 'b', %s, %s, %s, %s, %s) RETURNING id",
        (title, status, project, cost, worker, size)).fetchone()["id"]
    if done:
        db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 't', 'done', %s)", (tid, done))
    return tid


def ledger(db, **over):
    fields = {"kind": "cost", "category": "subscription", "vendor": "v", "item": "i", "amount_usd": 1,
              "cadence": "month", "starts_on": "2026-01-01", "source": "test", **over}
    db.execute("SELECT fin_entry_add('alpha', %s::jsonb)", (json.dumps(fields),))


@pytest.fixture
def world(db, data):
    task(db, "alpha", "Claude Code Opus", 10, east(2026, 12, 10, 12))
    task(db, "alpha", "Claude Code Opus", 5, east(2026, 12, 17, 9))
    task(db, "beta", "Claude Code Sonnet", 4, east(2026, 12, 10, 12))
    task(db, "beta", "Claude Code Opus", 100, east(2026, 11, 30, 23, 30))  # last month in Eastern time
    task(db, "gamma", "local Qwen on box", None, east(2026, 12, 10, 12))
    task(db, "delta", "alpha main (Opus)", 2, east(2026, 12, 11, 12))
    for i in range(1, 6):
        task(db, f"e{i}", "Claude Code Sonnet", 1, east(2026, 12, 12, 12))
    task(db, None, "Claude Code Opus", 3, east(2026, 12, 12, 12))
    task(db, "alpha", "Claude Code Sonnet", None, status="queued", size="S")  # the routable open row
    task(db, "omega", "Claude Code Sonnet", None, status="queued", size=None)  # a project with no spend
    ledger(db, item="Claude Max", amount_usd=100, confidence="confirmed")
    ledger(db, item="a.com", category="domain", amount_usd=12, cadence="year", project="alpha")
    ledger(db, item="power", category="electricity", amount_usd=0.17, cadence="per_kwh")
    return data


def ctx(world, readings, sel=None):
    fin_db._CACHES.clear()
    return finance_spend.context(FinanceStore(world), sel, now=NOW, lanes=finance.lanes_of(world.reg))


# ---------------------------------------------------------------- KPI numbers
def test_kpi_numbers(world, readings):
    c = ctx(world, readings)
    k = c["kpis"]
    assert c["ready"] is True
    assert k["metered"]["usd"] == pytest.approx(29.0)  # December: all metered rows but the Nov 30 23:30 Eastern one
    assert k["metered"]["total"] == pytest.approx(129.0)  # to date adds its $100
    assert k["metered"]["since"] == date(2026, 11, 30)
    assert k["cash"]["usd"] == pytest.approx(100 + 1 + 0.17 * 74.4)
    assert k["cash"]["lines"] == 3 and k["cash"]["estimate"] is True
    assert k["multiple"] == pytest.approx(29 / (101 + 0.17 * 74.4))
    assert k["quota"]["pct"] == 36.0 and k["quota"]["warn"] is False
    assert k["quota"]["since"] == RESETS - timedelta(days=7)
    assert k["revenue"]["usd"] is None
    assert c["subtitle"].startswith("December: $114 cash and $29.00 of metered quota so far, from 10 done rows with")
    assert c["subtitle"].count("10") == 1


def test_quota_stale_shows_no_reading(world, monkeypatch):
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory())
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    c = ctx(world, None)
    assert c["kpis"]["quota"]["pct"] is None
    assert c["kpis"]["cash"]["no_power"] is True and c["kpis"]["cash"]["usd"] == pytest.approx(101)


def test_quota_warns_above_80(world, monkeypatch, readings):
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: QuotaHistory([], RESETS, 85.0, True, False))
    assert ctx(world, None)["kpis"]["quota"]["warn"] is True


def test_revenue_recorded(db, world, readings):
    ledger(db, kind="revenue", category="other", item="sale", amount_usd=40, source="notes")
    assert ctx(world, readings)["kpis"]["revenue"]["usd"] == 40
    assert ctx(world, readings)["kpis"]["cash"]["lines"] == 3  # revenue is not cash out


# ---------------------------------------------------------------- tables
def col(rows, key):
    return sum((r[key]["usd"] or 0) for r in rows)


def test_projects_totals_add_up(world, readings):
    c = ctx(world, readings)
    rows = c["proj_rows"] + [c["none_row"]]
    t = c["proj_total"]
    assert col(rows, "month") == pytest.approx(t["month"]["usd"]) == pytest.approx(29)
    assert col(rows, "todate") == pytest.approx(t["todate"]["usd"]) == pytest.approx(129)
    cash = sum(r["cash"] or 0 for r in rows) + c["shared_cash"]
    assert cash == pytest.approx(t["cash"]) == pytest.approx(c["kpis"]["cash"]["usd"])
    assert sum(r["committed"]["usd"] for r in rows if r["committed"]) == pytest.approx(t["committed"]["usd"])
    assert c["none_row"]["todate"]["usd"] == 3
    assert c["none_row"]["todate"]["href"] == "/list?project=none&costed=1&state=done"
    assert [r["key"] for r in c["proj_rows"]][:3] == ["beta", "alpha", "delta"]  # by to-date spend
    assert "omega" not in [r["key"] for r in c["proj_rows"]]


def test_per_row_uses_the_to_date_period(world, readings):
    c = ctx(world, readings)
    beta = next(r for r in c["proj_rows"] if r["key"] == "beta")
    # to date: 104 over 2 rows with a cost, out of 2 done rows (not the December 4 over 1 row)
    assert beta["per_row"]["usd"] == pytest.approx(52) and (beta["per_row"]["nc"], beta["per_row"]["n"]) == (2, 2)
    assert beta["month"]["usd"] == pytest.approx(4)


def test_lanes_and_not_measured(world, readings):
    c = ctx(world, readings)
    lanes = {r["lane"]: r for r in c["lane_rows"]}
    assert [r["lane"] for r in c["lane_rows"]][:3] == ["Claude Code Opus", "Claude Code Sonnet", "Local Qwen"]
    opus = lanes["Claude Code Opus"]
    assert opus["todate"]["usd"] == pytest.approx(118) and opus["month"]["usd"] == 18
    for name in ("alpha main (Opus)", "alpha subagent (Opus)"):
        assert lanes[name]["per_row"]["usd"] is None and lanes[name]["per_row"]["unmeasured"]
    assert lanes["alpha main (Opus)"]["per_row"]["have"] == 100  # its one done row has a cost
    for r in c["lane_rows"]:
        assert r["unmeasured"] == (r["lane"] in ("alpha main (Opus)", "alpha subagent (Opus)"))
    # cash: the subscription over the Claude lanes by December metered share (Opus 18, Sonnet 9, main 2 of 29)
    assert lanes["Claude Code Opus"]["cash"] == pytest.approx(100 * 18 / 29 + 0)
    assert lanes["Local Qwen"]["cash"] == pytest.approx(0.17 * 74.4)
    assert sum(r["cash"] or 0 for r in c["lane_rows"]) + c["no_lane_cash"] == pytest.approx(c["lane_total"]["cash"])
    assert c["no_lane_cash"] == pytest.approx(1)  # the domain
    assert col(c["lane_rows"], "month") == pytest.approx(29) and col(c["lane_rows"], "todate") == pytest.approx(129)


def test_other_projects_counts_only_projects_with_spend(world, readings):
    c = ctx(world, readings)
    legend = c["charts"]["project_legend"]
    # spending projects: beta, alpha, delta, e1..e5 and the null project -> 5 named + Other (e3, e4, e5) + No project
    assert [s["label"] for s in legend] == ["Beta", "Alpha", "Delta", "E1", "E2", "Other projects (3)", "No project"]
    named = [s["colour"] for s in legend if s["key"] not in ("other", "none")]
    assert len(set(named)) == len(named)  # no two series share a colour


def test_subset_selection_filters_everything(world, readings):
    c = ctx(world, readings, ["alpha", "beta"])
    assert c["none_row"] is None
    assert [r["key"] for r in c["proj_rows"]] == ["beta", "alpha"]
    assert c["proj_total"]["name"] == "Selected projects"
    assert c["proj_total"]["month"]["usd"] == pytest.approx(19)
    assert c["proj_total"]["todate"]["usd"] == pytest.approx(119)
    assert c["shared_cash"] == pytest.approx(100 + 0.17 * 74.4)  # shared stays, not split by project
    assert c["proj_total"]["cash"] == pytest.approx(1)
    for f in c["figures"]:  # every link carries the selection (or one project of it)
        keys = set(parse_qs(urlparse(f["href"]).query).get("project", [""])[0].split(","))
        assert keys and keys <= {"alpha", "beta"}, f["href"]
    assert "e1" not in [s["key"] for s in c["charts"]["project_legend"]]


def test_ledger_lines_and_hardware_pending(db, world, readings):
    c = ctx(world, readings)
    assert c["hardware_pending"] is True and c["ledger_lines"] == 3
    basis = {r["item"]: r["basis"] for r in c["ledger"]}
    assert basis["Claude Max"] == "$100.00 / month" and basis["power"].startswith("$0.17 per kWh, 74 kWh")
    ledger(db, item="nas", category="hardware", amount_usd=360, cadence="once", spread_months=36)
    c = ctx(world, readings)
    assert c["hardware_pending"] is False
    assert next(r for r in c["ledger"] if r["item"] == "nas")["usd"] == pytest.approx(10)


# ---------------------------------------------------------------- drill-down counts
def list_count(db, href):
    """How many rows /list shows for the link: the same Filters and the same counting function as the list page."""
    q = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    f = Filters(project=q.get("project"), lane=q.get("lane"), likely=q.get("likely"),
                costed=q.get("costed") == "1", routable=q.get("routable") == "1", done_month=q.get("done_month"),
                done_on=date.fromisoformat(q["done_on"]) if q.get("done_on") else None)
    counts = db.counts(replace(f, state=None))
    return counts[q.get("state", "all")]


@pytest.mark.parametrize("sel", [None, ["alpha", "beta"], ["e1"]])
def test_every_link_lists_the_rows_it_sums(world, readings, sel):
    c = ctx(world, readings, sel)
    assert c["figures"], "no links"
    for fig in c["figures"]:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]
    # every bar segment and phone bar is among them
    hrefs = {f["href"] for f in c["figures"]}
    for chart in ("project", "lane"):
        bars = [b for b in c["charts"][chart]["bars"] if b["href"]]
        assert bars and all(b["href"] in hrefs for b in bars)
    assert all(b["href"] in hrefs for b in c["phone"]["lanes"] + c["phone"]["projects"] if b["href"])
    if sel is None:  # the "No project" segment now has a link via project=none
        assert all(b["href"] is not None for b in c["charts"]["project"]["bars"])
    for r in c["proj_rows"] + c["lane_rows"] + [c["proj_total"], c["lane_total"]]:
        for key in ("month", "todate"):
            assert (r[key]["href"] is None) == (r[key]["usd"] is None)


def test_link_forms(world, readings):
    c = ctx(world, readings)
    alpha = next(r for r in c["proj_rows"] if r["key"] == "alpha")
    assert alpha["month"]["href"] == "/list?project=alpha&costed=1&done_month=2026-12"
    assert alpha["todate"]["href"] == "/list?project=alpha&costed=1&state=done"
    assert alpha["committed"]["href"] == "/list?project=alpha&routable=1"
    opus = next(r for r in c["lane_rows"] if r["lane"] == "Claude Code Opus")
    assert opus["todate"]["href"] == "/list?lane=Claude+Code+Opus&costed=1&state=done"
    qwen = next(r for r in c["lane_rows"] if r["lane"] == "Local Qwen")
    assert qwen["committed"]["href"] == "/list?likely=Local+Qwen&routable=1" and qwen["committed"]["rows"] == 1


# ---------------------------------------------------------------- chart helpers
def test_helpers():
    assert finance_view.nice_step(87) == 25 and finance_view.nice_step(0.9) == 0.25
    assert finance_view.fmt_money(1234.5) == "$1,234" and finance_view.fmt_money(12.345) == "$12.35"
    assert finance_view.fmt_money(None) == "–" and finance_view.fmt_money(138.4, True) == "$138"
    assert finance_view.eastern_month(east(2026, 12, 31, 23)).days == 31
    series = finance_view.project_series({"a": 5, "b": 4, "c": 3, "d": 0, None: 0}, {}, top_n=2, colour_of=lambda k: 1)
    assert [s["label"] for s in series] == ["a", "b", "Other projects (1)"]  # d has no spend, so it is not counted
    assert len({s["colour"] for s in series}) == 3  # both wanted slot 1; the second moved


# ---------------------------------------------------------------- the page
@pytest.fixture
def client(world, readings, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = world
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def test_page_renders(client):
    page = client.get("/finance")
    assert page.status_code == 200, page.text
    html = page.text
    for label in ("Cash out, December", "Metered, December", "Metered ÷ cash", "Claude Max, 7-day window", "Revenue",
                  "Metered dollars by day and project", "The same dollars by lane", "How this is computed",
                  "Hardware, 3-year spread", "All projects, simulated together"):
        assert label in html, label
    assert "being built" not in html
    assert "/static/css/finance_spend.css" in html
    assert "Other projects (3)" in html and 'colgroup' in html
    assert len(re.findall(r"<colgroup>", html)) >= 3
    sub = client.get("/finance?project=alpha&project=beta")
    assert sub.status_code == 200 and "Selected projects" in sub.text and "No project</span>" not in sub.text


def test_css_has_no_hex_colours():
    for name in ("finance.css", "finance_spend.css"):
        text = (CSS / name).read_text()
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text), name
        assert not re.search(r"\brgba?\(", text), name
