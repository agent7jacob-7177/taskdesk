"""The Planned page (task 2797): what the open work will use, and what could be cheaper.

The fixture is test_finance_paths' (now = Thu 2026-12-17 12:00 Eastern): 8 open routable tasks of alpha and beta, whose
S tasks on Claude Code Sonnet the suggestions move to Local Qwen first; the Finance epic is in the registry setting.
"""
import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from test_finance_paths import NOW, RESETS, data, readings, task, world  # noqa: F401 (fixtures)

from taskdesk import deps, fin_db, finance, finance_planned, quota
from taskdesk.app import create_app
from taskdesk.db import Filters
from taskdesk.fin_db import FinanceStore
from taskdesk.quota import Power, QuotaHistory
from taskdesk.registry import RegistryCache

ROOT = Path(__file__).resolve().parent.parent / "taskdesk"


def ctx(world, sel=None):  # noqa: F811
    fin_db._CACHES.clear()
    return finance_planned.context(FinanceStore(world), sel, NOW, lanes=finance.lanes_of(world.reg),
                                   finance_task=world.ids["epic"])


def get(world, monkeypatch, path):  # noqa: F811
    """The page as served, on the fixture's day."""
    orig = finance_planned.context
    monkeypatch.setattr(finance_planned, "context", lambda s, sel, now=None, **kw: orig(s, sel, NOW, **kw))
    app = create_app()
    app.state.db = world
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    fin_db._CACHES.clear()
    r = TestClient(app).get(path)
    assert r.status_code == 200, r.text
    return r.text


def calm(monkeypatch):
    """Readings that never came near the cap: the plan suggestion then says to keep the plan."""
    hist = QuotaHistory([(NOW - timedelta(days=3, hours=-6 * i), 2.0 * i) for i in range(13)], RESETS, 24.0, True,
                        False)
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: hist)
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())


def text_of(markup):
    return " ".join(re.sub(r"<[^>]+>", " ", markup).split())


def stuck(world, db, project="alpha", title="stuck"):  # noqa: F811
    return task(db, project, "local Qwen on box", None, status="running", title=title,
                started=NOW - timedelta(hours=5))


# ---------------------------------------------------------------- addresses
@pytest.mark.parametrize("old", ["/finance/risk", "/finance/paths"])
def test_old_addresses_lead_to_planned_and_keep_the_projects(world, readings, old):  # noqa: F811
    app = create_app()
    app.state.db = world
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    client = TestClient(app, follow_redirects=False)
    for query in ("", "?project=alpha", "?project=alpha&project=beta", "?project=alpha%2Cbeta"):
        r = client.get(old + query)
        assert r.status_code == 303 and r.headers["location"] == "/finance/planned" + query, query


def test_page_renders(world, readings, monkeypatch):  # noqa: F811
    html = get(world, monkeypatch, "/finance/planned")
    for title in ("What the open work will use", "Taking longer than usual", "Who gets a task first",
                  "What could be cheaper", "How this is computed"):
        assert title in html, title
    assert "/static/css/finance_planned.css" in html and "<details class=\"how\">" in html
    assert re.search(r'<a href="/finance/planned" data-label="Planned" aria-current="page">', html)
    assert f'hx-get="/notes/task/{world.ids["epic"]}"' in html and "<code>apply 1</code>" in html
    assert "<code>apply 5: L</code>" in html  # a re-size needs the new size
    for gone in ("Rate manual", "Quota risk", "Practice scorecard", "Portfolio", "confidence"):
        assert gone not in html, gone


# ---------------------------------------------------------------- the sentence and the projects
def test_sentence_and_project_lines_add_up(world, readings, monkeypatch):  # noqa: F811
    c = ctx(world)
    assert c["open"]["n"] == 8 == sum(r["n"] for r in c["uses"]["rows"]) + c["uses"]["free_n"]
    assert c["open"]["expected"] == pytest.approx(sum(r["expected"] for r in c["uses"]["rows"]))
    assert c["open"]["most"] >= c["open"]["expected"]
    assert all(r["most"] >= r["expected"] and 0 < r["w"] <= r["w_most"] <= 100 for r in c["uses"]["rows"])
    text = text_of(get(world, monkeypatch, "/finance/planned"))
    assert f"8 open tasks will use about ${c['open']['expected']:.2f} of quota, very likely less than" in text
    assert "Alpha 5 tasks" in text and "at most $" in text


def test_projects_that_use_nothing_share_one_line(world, readings, db, monkeypatch):  # noqa: F811
    for project in ("gamma", "delta"):
        task(db, project, None, None, labels=["lane:local"])
    c = ctx(world)
    assert [r["name"] for r in c["uses"]["free"]] == ["Delta", "Gamma"]
    assert c["uses"]["free_n"] == 2 and c["uses"]["free_lanes"] == ["Local Qwen"]
    text = text_of(get(world, monkeypatch, "/finance/planned"))
    assert "Delta , Gamma : nothing from the quota; their 2 tasks run on Local Qwen." in text


# ---------------------------------------------------------------- taking longer than usual
def test_tasks_past_their_usual_time(world, readings, db, monkeypatch):  # noqa: F811
    tid = stuck(world, db)
    late = ctx(world)["late"]
    row = next(r for r in late if r["id"] == tid)
    assert row == {"id": tid, "title": "stuck", "time": "5.0 h", "limit": "1.0 h"}
    assert ctx(world, ["beta"])["late"] == []
    html = get(world, monkeypatch, "/finance/planned")
    assert f'href="/task/{tid}"' in html and "usually under 1.0 h" in html
    assert f"{len(late)} started task" in text_of(html)


def test_no_late_task_takes_one_line(world, readings, monkeypatch):  # noqa: F811
    html = get(world, monkeypatch, "/finance/planned?project=beta")
    assert "Nothing takes longer than usual." in html and "much longer than usual" not in text_of(html)


def test_time_words():
    assert [finance_planned.fmt_time(h) for h in (0.5, 2.54, 47.0)] == ["30 min", "2.5 h", "2.0 days"]


# ---------------------------------------------------------------- who gets a task first
def test_one_line_per_size_by_the_rule(world, readings):  # noqa: F811
    lanes = finance.lanes_of(world.reg)
    c = ctx(world)
    rows = {r["size"]: r for r in c["sizes"]}
    assert list(rows) == ["XS", "S", "M", "L"]  # no open XL task, no XL line
    s = rows["S"]
    assert s["goes"] == "Local Qwen" and s["then"] == "Sonnet" and s["thin"] is False and s["open"] == 7
    done = [r for r in FinanceStore(world).facts() if r["kind"] == "task" and r["status"] == "done"]
    rates = finance.rate_table(done, lanes)
    assert s["cost"] == pytest.approx(finance.ladder("S", rates, lanes).expected)
    assert s["alone"] == pytest.approx(rates["Claude Code Sonnet", "S"].cost)
    # nothing qualifies for M and L here: the registry's default lane for the size, marked as thin
    assert rows["M"]["goes"] == "Claude Code Sonnet" and rows["M"]["thin"] and rows["M"]["then"] is None
    assert rows["L"]["goes"] == "Claude Code Opus" and rows["L"]["thin"] and rows["L"]["cost"] is None
    assert c["alone"] == "Sonnet" and c["done_n"] == len(done)
    assert ctx(world, ["beta"])["sizes"][1]["cost"] == s["cost"]  # the rule is the same for every selection


def test_an_open_xl_task_gets_a_line(world, readings, db, monkeypatch):  # noqa: F811
    task(db, "beta", None, None, size="XL")
    xl = ctx(world)["sizes"][-1]
    assert (xl["size"], xl["open"], xl["split"]) == ("XL", 1, True)
    assert [r["size"] for r in ctx(world, ["alpha"])["sizes"]] == ["XS", "S", "M", "L"]
    assert "Split into smaller tasks first" in get(world, monkeypatch, "/finance/planned")


# ---------------------------------------------------------------- suggestions
def test_only_what_changes_something_and_never_renumbered(world, monkeypatch):  # noqa: F811
    calm(monkeypatch)
    cards = ctx(world)["cards"]
    assert [(c["number"], c["kind"]) for c in cards] == [(1, "route"), (3, "order"), (4, "review"), (5, "resize")]
    assert cards[0]["what"] == "Move 7 open S tasks from Claude Code Sonnet to Local Qwen first"
    assert cards[0]["saving"] > 0 and len(cards[0]["ids"]) == 7 and cards[0]["more"] == []
    html = get(world, monkeypatch, "/finance/planned")
    assert re.findall(r'<b class="pl-num">(\d+)</b>', html) == ["1", "3", "4", "5"]
    assert "Keep the plan" not in html and "Max 20x" not in html


def test_which_suggestions_change_nothing():
    def s(kind, title="x", rows=()):
        return finance.Suggestion(1, kind, kind, title, "", 0.0, "low", rows, {})

    assert not finance_planned.changes_something(s("tier", "Keep the plan: stay on Max 5x for now"))
    assert finance_planned.changes_something(s("tier", "Consider Max 20x: the cap is hit often"))
    for kind in ("order", "review"):
        assert not finance_planned.changes_something(s(kind))
        assert finance_planned.changes_something(s(kind, rows=(1,)))


def test_long_task_lists_fold(world, readings, db, monkeypatch):  # noqa: F811
    for _ in range(finance_planned.IDS_SHOWN):
        task(db, "beta", None, None, labels=["lane:sonnet"])
    route = ctx(world)["cards"][0]
    assert len(route["ids"]) == finance_planned.IDS_SHOWN and len(route["more"]) == 7
    assert "<summary>and 7 more</summary>" in get(world, monkeypatch, "/finance/planned")


def test_a_full_quota_brings_the_plan_suggestion(world, readings):  # noqa: F811
    tier = next(c for c in ctx(world)["cards"] if c["kind"] == "tier")
    assert tier["number"] == 2 and tier["what"].startswith("Consider Max 20x") and "Alex decides" in tier["note"]


def test_picked_projects_list_their_tasks_under_the_same_numbers(world, readings, monkeypatch):  # noqa: F811
    all_, sub = ctx(world), ctx(world, ["beta"])
    numbers = {c["kind"]: c["number"] for c in all_["cards"]}
    assert all(numbers[c["kind"]] == c["number"] for c in sub["cards"])
    assert len(sub["cards"][0]["ids"]) == 2
    order = lambda c: next(x["what"] for x in c["cards"] if x["kind"] == "order")  # noqa: E731
    assert order(sub) == order(all_)  # apply orders every project, whatever is picked
    assert "taking a suggestion acts on all projects" in get(world, monkeypatch, "/finance/planned?project=beta")


def test_no_epic_hides_the_note_box(world, readings, monkeypatch):  # noqa: F811
    seeded = world.reg  # read before the swap: the loader must not read the cache it replaces
    world.registry_cache = RegistryCache(lambda: replace(seeded, settings={}))
    html = get(world, monkeypatch, "/finance/planned")
    assert "/notes/task/" not in html and "apply 1" not in html


def test_the_note_box_names_a_number_the_page_shows(world, readings):  # noqa: F811
    from taskdesk.ui import templates
    c = {**ctx(world), "reg": world.reg}
    render = templates.get_template("finance/_planned_suggestions.html").render
    later = render({**c, "cards": [x for x in c["cards"] if x["number"] >= 3]})
    assert "<code>apply 3</code>" in later and "<code>apply 1</code>" not in later
    none = render({**c, "cards": []})
    assert "To take a suggestion" not in none and "/notes/task/" in none


# ---------------------------------------------------------------- missing readings (task 2786)
@pytest.mark.parametrize("hist", [QuotaHistory(),
                                  QuotaHistory([(NOW - timedelta(hours=1), 99.0)], RESETS, 99.0, True, False)])
def test_no_forecast_from_missing_readings(world, hist, monkeypatch):  # noqa: F811
    monkeypatch.setattr(quota, "quota_history", lambda s, e, **_: hist)
    monkeypatch.setattr(quota, "power_kwh", lambda s, e, **_: Power())
    text = text_of(get(world, monkeypatch, "/finance/planned"))
    assert "not enough readings to tell" in text
    assert not re.search(r"(?<![\d.])0% of|reaches 100%", text)


def test_with_readings_nothing_is_said_about_them(world, readings, monkeypatch):  # noqa: F811
    assert "not enough readings" not in get(world, monkeypatch, "/finance/planned")


# ---------------------------------------------------------------- nothing to show
def test_an_empty_queue_says_so_in_one_line_each(data, monkeypatch):  # noqa: F811
    calm(monkeypatch)
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    r = TestClient(app).get("/finance/planned")
    assert r.status_code == 200, r.text
    text = text_of(r.text)
    for line in ("No open task is waiting for a machine.", "No open task to plan for.",
                 "Nothing takes longer than usual.", "No finished task yet to judge by.",
                 "No suggestion changes anything now."):
        assert line in text, line


# ---------------------------------------------------------------- drill-down counts
def list_count(db, href):  # noqa: F811
    """How many rows /list shows for the link: the same Filters and the same counting function as the list page."""
    q = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    f = Filters(project=q.get("project"), kind=q.get("kind"), size=q.get("size"), routable=q.get("routable") == "1")
    counts = db.counts(f)
    if q.get("state") == "open":
        return sum(counts[k] for k in ("needs", "todo", "prog", "hold", "prob"))
    return counts[q.get("state", "all")]


@pytest.mark.parametrize("sel", [None, ["alpha"], ["beta"], ["alpha", "beta"]])
def test_every_link_lists_the_rows_it_counts(world, readings, db, sel):  # noqa: F811
    db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, size, labels)"
               " VALUES ('t', 'alpha', 'loose', 'b', 'queued', NULL, 'S', ARRAY['lane:sonnet'])")
    task(db, "alpha", None, None, size="XL")
    figures = ctx(world, sel)["figures"]
    assert len(figures) >= 5
    for fig in figures:
        assert list_count(world, fig["href"]) == fig["rows"], fig["href"]


def test_rows_without_a_project_are_listed(world, readings, db):  # noqa: F811
    db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, size, labels)"
               " VALUES ('t', 'alpha', 'loose', 'b', 'queued', NULL, 'S', ARRAY['lane:sonnet'])")
    row = next(r for r in ctx(world)["uses"]["rows"] + ctx(world)["uses"]["free"] if r["name"] == "No project")
    assert row["href"] == "/list?project=none&routable=1" and list_count(world, row["href"]) == 1


# ---------------------------------------------------------------- the look
def test_no_colour_literals():
    css = (ROOT / "static" / "css" / "finance_planned.css").read_text()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css) and not re.search(r"\brgba?\(", css)
    for path in (ROOT / "templates" / "finance").glob("*planned*.html"):
        assert not re.search(r"#[0-9a-fA-F]{6}\b|\brgba?\(", path.read_text()), path.name
