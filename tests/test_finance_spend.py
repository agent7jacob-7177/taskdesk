"""Finance Spend view (task 2795): KPIs, one chart (?by=model), 8 projects + rest, 3 ledger groups, drill-down links.

Fixture (now = Thu 2026-12-17 12:00 Eastern). Done rows, cost in dollars, done time Eastern:
  1 alpha  Claude Code Opus      10.00  Dec 10        4 beta   Claude Code Opus   100.00  Nov 30 23:30 (LAST month)
  2 alpha  Claude Code Opus       5.00  Dec 17        5 gamma  local Qwen         no cost  Dec 10
  3 beta   Claude Code Sonnet     4.00  Dec 10        6 delta  alpha main        2.00  Dec 11
  7-11 e1..e5, Claude Code Sonnet, 1.00 each, Dec 12   12 (no project) Opus        3.00  Dec 12
  and one open row (alpha, size S, queued) that is routable. "omega" has a project row but no spend.
December (everything but row 4 and row 5): 10 costed rows, $29.00. To date: $129.00.
Cash for December (31 days): Claude Max $100/month + one domain $12/year = $1 + electricity
$0.17/kWh x (60 + 40 W x 24 h x 31 d / 1000 = 74.4 kWh) = $12.648  ->  $113.648. Multiple = 29 / 113.648 = 0.255.
"""
import json
import re
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, fin_db, finance, finance_spend, finance_usage, finance_view, quota
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.fin_db import FinanceStore
from taskdesk.quota import Power

EAST = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=EAST)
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
    """Fixed power reading: 100 W of UPS load."""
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
    ledger(db, item="Claude Max", amount_usd=100, confidence="confirmed", source="billing receipt")
    ledger(db, item="a.com", category="domain", amount_usd=12, cadence="year", project="alpha", source="registrar")
    ledger(db, item="power", category="electricity", amount_usd=0.17, cadence="per_kwh", source="utility tariff")
    return data


def ctx(world, readings, sel=None, by=None):
    fin_db._CACHES.clear()
    return finance_spend.context(FinanceStore(world), sel, now=NOW, lanes=finance.lanes_of(world.reg), by=by)


# ---------------------------------------------------------------- KPI numbers
def test_kpi_numbers(world, readings):
    c = ctx(world, readings)
    k = c["kpis"]
    assert c["ready"] is True
    assert k["metered"]["usd"] == pytest.approx(29.0)  # December: all metered rows but the Nov 30 23:30 Eastern one
    assert k["metered"]["total"] == pytest.approx(129.0)
    assert k["metered"]["since"] == date(2026, 11, 30)
    assert k["cash"]["usd"] == pytest.approx(100 + 1 + 0.17 * 74.4)
    assert k["cash"]["lines"] == 3 and k["cash"]["estimate"] is True and k["cash"]["no_power"] is False
    assert k["multiple"] == pytest.approx(29 / (101 + 0.17 * 74.4))
    assert k["revenue"]["usd"] is None
    assert "quota" not in k
    assert c["subtitle"].startswith("December: $114 cash and $29.00 of metered quota so far, from 10 done rows with")
    assert c["subtitle"].count("10") == 1


def test_no_power_reading(world, monkeypatch):
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    c = ctx(world, None)
    assert c["kpis"]["cash"]["no_power"] is True and c["kpis"]["cash"]["usd"] == pytest.approx(101)


def test_revenue_absent_when_none_and_shown_when_recorded(db, world, readings, client):
    assert "Revenue" not in client.get("/finance").text
    ledger(db, kind="revenue", category="other", vendor="Store", item="sale", amount_usd=40, source="notes")
    c = ctx(world, readings)
    assert c["kpis"]["revenue"]["usd"] == 40
    assert c["kpis"]["cash"]["lines"] == 3  # revenue is not cash out
    html = client.get("/finance").text
    assert "Revenue" in html and "$40.00" in html


# ---------------------------------------------------------------- chart & switch
def test_one_chart_by_project_and_by_model(world, readings):
    proj_ctx = ctx(world, readings)
    assert proj_ctx["by"] == "project"
    assert proj_ctx["switch"] == {
        "by": "project",
        "project_href": "/finance",
        "model_href": "/finance?by=model",
    }
    assert proj_ctx["chart"]["desktop"]["has_quota"] is False
    assert proj_ctx["chart"]["desktop"]["line"] == ""
    assert proj_ctx["chart"]["desktop"]["bands"] == []
    assert proj_ctx["chart"]["phone"]["has_quota"] is False
    legend = proj_ctx["chart"]["legend"]
    # 4-week window (Nov 30..Dec 17): beta ($104), alpha ($15), delta ($2), e1..e5 ($1), None ($3)
    assert [s["label"] for s in legend] == [
        "Beta", "Alpha", "Delta", "E1", "E2", "Other projects (3)", "No project"
    ]
    assert "Other projects (3)" in [s["label"] for s in legend]
    assert "No project" in [s["label"] for s in legend]
    named = [s["colour"] for s in legend if s["key"] not in ("other", "none")]
    assert len(set(named)) == len(named)  # no two series share a colour

    model_ctx = ctx(world, readings, by="model")
    assert model_ctx["by"] == "model"
    assert [s["key"] for s in model_ctx["chart"]["legend"]] == [
        "Claude Code Opus", "Claude Code Sonnet", "alpha main (Opus)"
    ]
    assert model_ctx["chart"]["desktop"]["bars"]

    # anything other than "model" is treated as "project"
    assert ctx(world, readings, by="other")["by"] == "project"


def test_subset_selection_filters_chart_and_projects_and_keeps_by(world, readings):
    c = ctx(world, readings, ["alpha", "beta"], by="model")
    assert c["switch"]["project_href"] == "/finance?project=alpha%2Cbeta"
    assert c["switch"]["model_href"] == "/finance?project=alpha%2Cbeta&by=model"
    assert [r["key"] for r in c["proj_top"]] == ["alpha", "beta"]
    assert c["proj_rest"] == []
    assert sum(r["usd"] for r in c["proj_top"]) == pytest.approx(19.0)
    for f in c["figures"]:
        keys = set(parse_qs(urlparse(f["href"]).query).get("project", [""])[0].split(","))
        assert keys and keys <= {"alpha", "beta"}, f["href"]

    c_proj = ctx(world, readings, ["alpha", "beta"])
    assert [s["key"] for s in c_proj["chart"]["legend"]] == ["beta", "alpha"]


# ---------------------------------------------------------------- Projects: 8 lines + 1 closed line
def test_projects_eight_lines_plus_closed_rest(world, readings):
    c = ctx(world, readings)
    all_proj = c["proj_top"] + c["proj_rest"]
    # 9 projects have December spend: alpha ($15), beta ($4), None ($3), delta ($2), e1..e5 ($1 each)
    assert len(c["proj_top"]) == 8
    assert len(c["proj_rest"]) == 1
    assert c["proj_top"][0]["key"] == "alpha"
    assert c["proj_top"][0]["usd"] == pytest.approx(15.0)
    assert c["proj_top"][0]["per_task"] == pytest.approx(7.5)  # Dec only: $15 over 2 tasks
    assert c["proj_top"][0]["bar_pct"] == pytest.approx(100.0)
    beta = next(r for r in c["proj_top"] if r["key"] == "beta")
    # Same period rule: beta's December spend is $4 over 1 task (not $104 to date)
    assert beta["usd"] == pytest.approx(4.0) and beta["per_task"] == pytest.approx(4.0)
    assert sum(r["usd"] for r in all_proj) == pytest.approx(c["kpis"]["metered"]["usd"]) == pytest.approx(29.0)
    assert sum(r["usd"] for r in c["proj_top"]) + c["proj_rest_usd"] == pytest.approx(29.0)
    assert "omega" not in [r["key"] for r in all_proj]
    assert "gamma" not in [r["key"] for r in all_proj]


# ---------------------------------------------------------------- What I pay a month (3 closed groups)
def test_ledger_three_groups_by_kind_add_up_to_cash_total(db, world, readings):
    # Add an item whose name looks like another group to verify grouping is by category/cadence, not item name.
    ledger(db, item="UPS battery subscription", category="subscription", amount_usd=5, source="hosting invoice")
    ledger(db, item="Claude hardware box", category="hardware", amount_usd=360, cadence="once", spread_months=36,
           source="parts receipt")
    ledger(db, item="Google Play registration", category="account", amount_usd=36, cadence="once", spread_months=36,
           source="store receipt")
    c = ctx(world, readings)
    groups = {g["key"]: g for g in c["ledger_groups"]}
    assert list(groups) == ["subscriptions", "hardware", "power"]
    assert [i["item"] for i in groups["subscriptions"]["items"]] == [
        "Claude Max", "UPS battery subscription", "a.com", "Google Play registration"
    ]
    assert [i["item"] for i in groups["hardware"]["items"]] == ["Claude hardware box"]
    assert [i["item"] for i in groups["power"]["items"]] == ["power"]
    assert groups["subscriptions"]["usd"] == pytest.approx(100 + 5 + 1 + 1)
    assert groups["hardware"]["usd"] == pytest.approx(10)
    assert groups["power"]["usd"] == pytest.approx(0.17 * 74.4)
    assert sum(g["usd"] for g in c["ledger_groups"]) == pytest.approx(c["kpis"]["cash"]["usd"])
    # Every item keeps its source
    for g in c["ledger_groups"]:
        for item in g["items"]:
            assert item["source"]


def test_ledger_hardware_pending_when_empty(world, readings):
    c = ctx(world, readings)
    assert c["hardware_pending"] is True
    hw = next(g for g in c["ledger_groups"] if g["key"] == "hardware")
    assert hw["usd"] == 0 and hw["sub"] == "import pending"
    assert sum(g["usd"] for g in c["ledger_groups"]) == pytest.approx(c["kpis"]["cash"]["usd"])


# ---------------------------------------------------------------- drill-down counts
def list_count(db, href):
    """How many rows /list shows for the link: the same Filters and the same counting function as the list page."""
    q = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    f = Filters(project=q.get("project"), kind=q.get("kind"), lane=q.get("lane"), likely=q.get("likely"),
                costed=q.get("costed") == "1", routable=q.get("routable") == "1", done_month=q.get("done_month"),
                done_on=date.fromisoformat(q["done_on"]) if q.get("done_on") else None)
    counts = db.counts(replace(f, state=None))
    return counts[q.get("state", "all")]


@pytest.mark.parametrize(("sel", "by"), [(None, None), (None, "model"), (["alpha", "beta"], None),
                                        (["alpha", "beta"], "model"), (["e1"], None)])
def test_every_link_lists_the_rows_it_sums(world, readings, sel, by):
    c = ctx(world, readings, sel, by=by)
    assert c["figures"], "no links"
    for fig in c["figures"]:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]
    hrefs = {f["href"] for f in c["figures"]}
    for key in ("desktop", "phone"):
        bars = [b for b in c["chart"][key]["bars"] if b["href"]]
        assert bars and all(b["href"] in hrefs for b in bars)


@pytest.mark.parametrize("by", [None, "model"])
def test_an_epic_with_a_cost_is_in_no_sum_and_no_list(world, readings, db, by):
    tid = task(db, "alpha", "Claude Code Opus", 7, east(2026, 12, 10, 12))
    db.execute("UPDATE agent_tasks SET kind = 'epic' WHERE id = %s", (tid,))
    figures = ctx(world, readings, by=by)["figures"]
    assert any("done_on=2026-12-10" in f["href"] for f in figures)
    for fig in figures:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]


def test_link_forms(world, readings):
    c = ctx(world, readings)
    alpha = next(r for r in c["proj_top"] if r["key"] == "alpha")
    assert alpha["amount"]["href"] == "/list?project=alpha&kind=task&costed=1&done_month=2026-12"
    none_p = next(r for r in c["proj_top"] if r["key"] is None)
    assert none_p["amount"]["href"] == "/list?project=none&kind=task&costed=1&done_month=2026-12"


# ---------------------------------------------------------------- chart helpers
def test_helpers():
    assert finance_view.nice_step(87) == 25 and finance_view.nice_step(0.9) == 0.25
    assert finance_view.fmt_money(1234.5) == "$1,234" and finance_view.fmt_money(12.345) == "$12.35"
    assert finance_view.fmt_money(None) == "–" and finance_view.fmt_money(138.4, True) == "$138"
    assert finance_view.eastern_month(east(2026, 12, 31, 23)).days == 31
    series = finance_view.project_series({"a": 5, "b": 4, "c": 3, "d": 0, None: 0}, {}, top_n=2, colour_of=lambda k: 1)
    assert [s["label"] for s in series] == ["a", "b", "Other projects (1)"]
    assert len({s["colour"] for s in series}) == 3


# ---------------------------------------------------------------- the page & /api/usage
@pytest.fixture
def client(world, readings, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = world
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def test_page_renders_and_old_sections_are_gone(client, monkeypatch):
    real = finance_spend.context
    monkeypatch.setattr(finance_spend, "context", lambda store, sel, **kw: real(store, sel, NOW, **kw))
    page = client.get("/finance")
    assert page.status_code == 200, page.text
    html = page.text
    for label in ("Cash out, December", "Metered, December", "worth of quota used at API prices, not paid",
                  "times the cash", "Where the quota went", "by project", "by model",
                  "Projects", "1 more project", "What I pay a month",
                  "Subscriptions and accounts", "Hardware", "Power",
                  "billing receipt", "registrar", "utility tariff", "How this is computed"):
        assert label in html, label
    for gone in ("Metered ÷ cash", "Claude Max, 7-day window", "The same dollars by lane", "Ways of working",
                 "Per quota window", "Cash ledger", "qline", "qax", "being built"):
        assert gone not in html, gone
    assert "/static/css/finance_spend.css" in html
    assert "<details class=\"sp-grp\"" in html
    assert "<details class=\"sp-grp\" open" not in html
    assert "<details class=\"sp-rest\"" in html
    assert "<details class=\"sp-rest\" open" not in html

    by_model = client.get("/finance?by=model")
    assert by_model.status_code == 200
    assert '<a href="/finance?by=model" data-text="by model" aria-current="page">' in by_model.text
    assert '<input type="hidden" name="by" value="model">' in by_model.text

    sub = client.get("/finance?project=alpha&project=beta&by=model")
    assert sub.status_code == 200
    assert "Alpha" in sub.text and "Beta" in sub.text
    assert "more project" not in sub.text
    assert 'href="/finance?project=alpha%2Cbeta"' in sub.text


def test_subscriptions_helper_stays_for_api_usage(world, client, monkeypatch):
    monkeypatch.setattr(quota, "quota_history", lambda *a, **kw: quota.QuotaHistory())
    subs = finance_usage.subscriptions(FinanceStore(world), NOW.date())
    assert subs["total"] == pytest.approx(100.0)
    resp = client.get("/api/usage")
    assert resp.status_code == 200
    assert resp.json()["subscriptions_month_usd"] == pytest.approx(100.0)


def test_css_has_no_hex_colours():
    for name in ("finance.css", "finance_spend.css"):
        text = (CSS / name).read_text()
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text), name
        assert not re.search(r"\brgba?\(", text), name
