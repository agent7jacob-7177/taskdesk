"""Finance skeleton (task 1592): routes, header, nav, the new list Filters and their chips."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, fin_db
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.views.finance import list_href

VIEWS = (("/finance", "Spend", 1593), ("/finance/planned", "Planned", 2797),
         ("/finance/efficiency", "Efficiency", 2507))


@pytest.fixture
def data(db, schema, test_dsn):
    fin_db._CACHES.clear()
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()
    fin_db._CACHES.clear()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def add(db, project="a", status="done", worker="Claude Code Opus", size="M", cost=None, done=None, title="x",
        assignee="alpha"):
    db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
               (project, project.title()))
    tid = db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, cost_usd, worker, size)"
        " VALUES ('t', %s, %s, 'b', %s, %s, %s, %s, %s) RETURNING id",
        (assignee, title, status, project, cost, worker, size)).fetchone()["id"]
    if done:
        db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 't', 'done', %s)", (tid, done))
    return tid


# ── routes and header ─────────────────────────────────────────────────

@pytest.mark.parametrize(("path", "name", "task"), VIEWS)
def test_routes_render_with_active_switcher_link(client, db, path, name, task):
    add(db, "a")
    page = client.get(path)
    assert page.status_code == 200, page.text
    html = page.text
    assert "<h1>Finance</h1>" in html
    assert "This view is being built" not in html  # all three views are built (tasks 1593-1595)
    current = re.findall(r'<a href="([^"]+)" data-label="(\w+)" aria-current="page"', html)
    assert current == [(path, name)]
    assert len(re.findall(r'data-label="', html)) == 3
    assert f"finance_{name.lower()}.css" in html


def test_usage_route_has_own_title_and_no_switcher(client, db):
    add(db, "a")
    page = client.get("/finance/usage")
    assert page.status_code == 200, page.text
    html = page.text
    assert "<h1>Usage</h1>" in html and "<title>Usage · Task Desk</title>" in html
    assert 'class="gviews fviews"' not in html
    assert "finance_usage.css" in html
    # Usage is in the More menu, not a switcher link
    assert 'data-label="usage"' not in html


def test_dropdown_comes_before_switcher(client, db):
    add(db, "a")
    html = client.get("/finance").text
    assert html.index('id="finance-projects"') < html.index('class="gviews fviews"')


def test_dropdown_lists_projects_in_facts_and_all_on_by_default(client, db):
    add(db, "a")
    add(db, "a")
    add(db, "b")
    html = client.get("/finance").text
    assert "All projects</summary>" in html
    assert re.findall(r'name="project" value="([^"]+)"( checked)?>', html) == [("a", " checked"), ("b", " checked")]
    # The form action uses the current view path (path is set by the view)
    assert 'action="/finance"' in html or 'action="/finance/planned"' in html or 'action="/finance/efficiency"' in html


def test_project_selection_round_trips(client, db):
    for p in "abc":
        add(db, p)
    html = client.get("/finance/planned?project=a,b").text
    assert "2 of 3 projects</summary>" in html
    assert re.findall(r'name="project" value="(\w)"( checked)?>', html) == [
        ("a", " checked"), ("b", " checked"), ("c", "")]
    # the switcher keeps the selection
    assert 'href="/finance?project=a%2Cb"' in html and 'href="/finance/planned?project=a%2Cb"' in html
    assert list_href(project=["b", "a"], state="done") == "/list?project=a%2Cb&state=done"


def test_unknown_project_is_ignored_and_all_selected_is_default(client, db):
    add(db, "a")
    add(db, "b")
    assert "All projects</summary>" in client.get("/finance?project=nope").text
    assert "All projects</summary>" in client.get("/finance?project=a&project=b").text
    html = client.get("/finance?project=a,nope").text
    assert "1 of 2 projects</summary>" in html


def test_list_href():
    assert list_href() == "/list"
    assert list_href(project=None, lane="Local Qwen", costed=True, routable=False, size="") == \
        "/list?lane=Local+Qwen&costed=1"
    assert list_href(project="a,b", done_month="2026-12") == "/list?project=a%2Cb&done_month=2026-12"
    with pytest.raises(TypeError):
        list_href(bogus="x")


def test_nav_has_finance_in_more_menu(client):
    html = client.get("/finance").text
    nav = re.findall(r'class="navlink" href="(/[\w/]+)"', html)
    assert nav == ["/live", "/finance/planned", "/calendar", "/tasks", "/wiki"] * 2
    assert re.search(r'<summary class="navlink" aria-current="page">.*?<span>More</span>', html, re.S)
    assert '<a href="/finance" aria-current="page">Spend</a>' in html


# ── Filters against fin_task_facts ────────────────────────────────────

def facts_count(db, where, params=()):
    return db.execute(f"SELECT count(*) AS n FROM fin_task_facts f WHERE {where}", params).fetchone()["n"]  # noqa: S608


@pytest.fixture
def rows(db, data):
    tz = ZoneInfo("America/New_York")
    last_night = datetime(2026, 11, 30, 23, 30, tzinfo=tz)  # the last evening of November, Eastern
    first_min = datetime(2026, 12, 1, 0, 0, tzinfo=tz)
    dec_end = datetime(2026, 12, 31, 23, 59, tzinfo=tz)
    jan = datetime(2027, 1, 1, 0, 0, tzinfo=tz)
    add(db, "a", worker="Claude Code Opus", size="L", cost=2.5, done=last_night)
    add(db, "a", worker="Claude Code Sonnet", size="M", cost=1.0, done=first_min)
    add(db, "b", worker="local Qwen on box", size="S", cost=0, done=dec_end)
    add(db, "b", worker="Gemini 3", size="XS", cost=None, done=jan)
    add(db, "b", worker="script", size="M", cost=0.4, done=datetime(2026, 12, 15, 12, tzinfo=tz))
    add(db, "a", status="queued", worker=None, size="S")
    add(db, "a", status="queued", worker=None, size="L", title="Plan the thing")  # main work: not routable
    add(db, "a", status="queued", worker=None, size="M", assignee="owner")  # not open
    add(db, "a", status="queued", worker=None, size=None)  # not sized


CASES = [
    (dict(lane="Claude Code Opus"), "f.lane = %s", ("Claude Code Opus",)),
    (dict(lane="Local Qwen"), "f.lane = %s", ("Local Qwen",)),
    (dict(lane="Other / unattributed"), "f.lane = %s", ("Other / unattributed",)),
    (dict(likely="Local Qwen"), "f.likely_lane = %s", ("Local Qwen",)),
    (dict(likely="Claude Code Opus"), "f.likely_lane = %s", ("Claude Code Opus",)),
    (dict(size="M"), "f.size = %s", ("M",)),
    (dict(size="XS"), "f.size = %s", ("XS",)),
    (dict(costed=True), "f.cost_usd > 0", ()),
    (dict(routable=True), "f.routable", ()),
    (dict(done_month="2026-12"), "f.done_at >= '2026-12-01 00:00-05' AND f.done_at < '2027-01-01 00:00-05'", ()),
    (dict(done_month="2026-11"), "f.done_at >= '2026-11-01 00:00-05' AND f.done_at < '2026-12-01 00:00-05'", ()),
    (dict(lane="Claude Code Sonnet", size="M", costed=True),
     "f.lane = 'Claude Code Sonnet' AND f.size = 'M' AND f.cost_usd > 0", ()),
]


@pytest.mark.parametrize(("fields", "where", "params"), CASES)
def test_filter_count_matches_facts(rows, data, db, client, fields, where, params):
    expected = facts_count(db, where, params)
    assert data.counts(Filters(**fields))["all"] == expected
    assert len(data.tasks(Filters(**fields), limit=1000)) == expected
    assert expected > 0
    listed = client.get(list_href(**fields)).text
    assert f"{expected} " in re.sub(r"<[^>]+>", " ", listed)  # the "All" tab count


def test_known_counts(rows, data):
    assert data.counts(Filters(routable=True))["all"] == 1
    assert data.counts(Filters(costed=True))["all"] == 3  # $0 and unknown are not costed
    assert data.counts(Filters(lane="Local Qwen"))["all"] == 1


def test_done_month_boundaries_are_eastern(rows, data):
    november = {r["id"] for r in data.tasks(Filters(done_month="2026-11"), limit=100)}
    december = {r["id"] for r in data.tasks(Filters(done_month="2026-12"), limit=100)}
    assert len(november) == 1  # 23:30 Eastern on Nov 30 is November although it is already December in UTC
    assert len(december) == 3  # Dec 1 00:00, Dec 15, Dec 31 23:59
    assert not november & december
    assert data.counts(Filters(done_month="2027-01"))["all"] == 1


def test_filters_combine_with_project(rows, data):
    assert data.counts(Filters(project="b", size="M"))["all"] == 1
    assert data.counts(Filters(project="a", costed=True))["all"] == 2


# ── list chips ────────────────────────────────────────────────────────

def chips(html):
    return re.findall(r'<a [^>]*class="chip on[^"]*"[^>]*href="([^"]+)"[^>]*>([^<]*)</a>', html) or \
        re.findall(r'<a [^>]*href="([^"]+)"[^>]*class="chip on[^"]*"[^>]*>([^<]*)</a>', html)


CHIPS = [
    ("lane=Claude+Code+Opus", "Lane: Claude Code Opus", "lane"),
    ("likely=Local+Qwen", "Likely: Local Qwen", "likely"),
    ("size=M", "Size: M", "size"),
    ("costed=1", "With a cost", "costed"),
    ("routable=1", "Routable", "routable"),
    ("done_month=2026-12", "Done in Dec 2026", "done_month"),
    ("timed=1", "With a start time", "timed"),
    ("has_cost=1", "Cost recorded", "has_cost"),
    ("done_after=2026-12-14", "Done on or after 2026-12-14", "done_after"),
    ("done_before=2026-12-14", "Done before 2026-12-14", "done_before"),
]


@pytest.mark.parametrize(("query", "label", "name"), CHIPS)
def test_chip_shows_and_removes_only_its_filter(client, rows, query, label, name):
    other = "size=S" if name != "size" else "lane=Local+Qwen"
    html = client.get(f"/list?{query}&{other}").text
    found = [(href, text) for href, text in chips(html) if label in text]
    assert len(found) == 1, chips(html)
    href = found[0][0].replace("&amp;", "&")
    assert re.search(rf"[?&]{name}=(&|$)", href) or f"{name}=" not in href  # removed (empty values are left out)
    assert other in href.replace("%20", "+")  # the other filter stays


@pytest.mark.parametrize("query", ["lane=foo", "likely=bar", "size=XXL", "done_month=2026-13", "done_month=2026-1",
                                   "done_month=abcd-ef", "costed=yes", "routable=0", "timed=yes", "has_cost=0",
                                   "done_after=soon", "done_before=2026-13-45"])
def test_bad_values_are_dropped(client, rows, query):
    html = client.get(f"/list?{query}").text
    assert not any(label in html for _, label, _ in CHIPS)
    assert client.get("/list").text.count("/task/") == html.count("/task/")  # nothing was filtered


def test_spend_chart_switch_keeps_projects_and_projects_keep_by_model(client, rows):
    html = client.get("/finance").text
    assert "Where the quota went" in html
    assert "by project" in html and "by model" in html
    assert "qline" not in html and "qax" not in html and "Per quota window" not in html
    assert 'name="by" value="model"' not in html

    by_model = client.get("/finance?project=a&by=model").text
    assert 'href="/finance?project=a"' in by_model
    assert 'href="/finance?project=a&amp;by=model"' in by_model
    assert '<input type="hidden" name="by" value="model">' in by_model
    # anything other than model falls back to by project
    fallback = client.get("/finance?by=bogus").text
    assert 'name="by" value="model"' not in fallback
