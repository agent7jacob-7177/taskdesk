"""The List screen, against the real data layer in the throwaway schema."""
import html
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

BASE = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def make(data, db, title="t", assignee="worker", status=None, minutes=0, **fields):
    """A task, then its status and a fixed updated_at (later ``minutes`` = newer)."""
    task_id = data.create({"title": title, "assignee": assignee, **fields})
    if status:
        db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, task_id))
    db.execute("UPDATE agent_tasks SET updated_at = %s WHERE id = %s", (BASE + timedelta(minutes=minutes), task_id))
    return task_id


def project(db, key, name):
    db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s)", (key, name))


@pytest.fixture
def mix(data, db):
    """One row per state; later in the dict means newer."""
    specs = {
        "needs": {"assignee": "owner"},
        "todo": {},
        "prog": {"status": "running"},
        "hold": {"hold": True},
        "prob": {"status": "failed"},
        "done": {"status": "done"},
        "done2": {"status": "done"},
        "cancelled": {"status": "cancelled"},
    }
    return {name: make(data, db, title=name, minutes=i, **spec) for i, (name, spec) in enumerate(specs.items())}


def get(client, url="/list", **kwargs):
    response = client.get(url, **kwargs)
    assert response.status_code == 200, response.text
    return response.text


def ids(page):
    return [int(i) for i in re.findall(r'<tr id="row-(\d+)"', page)]


def row_html(page, task_id):
    return re.search(rf'<tr id="row-{task_id}".*?</tr>', page, re.S).group(0)


def tab_counts(page):
    found = re.findall(r'id="tab-(\w+)".*?<span class="n">(\d+)</span>', page)
    return {key: int(n) for key, n in found}


def links(page, pattern):
    """Query dicts of the hrefs of the <a> tags matching the pattern."""
    tags = [t for t in re.findall(r"<a\b[^>]*>", page) if re.search(pattern, t)]
    hrefs = [html.unescape(re.search(r'href="([^"]*)"', t).group(1)) for t in tags]
    return [{k: v[0] for k, v in parse_qs(urlsplit(h).query).items()} for h in hrefs]


def test_default_shows_every_row_newest_first(client, mix):
    page = get(client)
    assert ids(page) == list(reversed(mix.values()))
    assert re.search(r'id="tab-all"[^>]*aria-current="page"', page)


@pytest.mark.parametrize("state, names", [
    ("all", ["cancelled", "done2", "done", "prob", "hold", "prog", "todo", "needs"]),
    ("open", ["prob", "hold", "prog", "todo", "needs"]),
    ("needs", ["needs"]),
    ("done", ["done2", "done"]),
    ("cancelled", ["cancelled"]),
    ("hold", ["hold"]),
    ("todo", ["todo"]),
    ("prog", ["prog"]),
    ("prob", ["prob"]),
])
def test_tabs_show_their_rows_and_counts(client, mix, state, names):
    page = get(client, f"/list?state={state}")
    assert ids(page) == [mix[name] for name in names]
    assert tab_counts(page) == {"all": 8, "open": 5, "needs": 1, "done": 2, "cancelled": 1}


def test_open_pages_across_sixty_rows(client, data, db):
    made = [make(data, db, minutes=i, hold=i % 2 == 0) for i in range(60)]
    make(data, db, status="done", minutes=100)
    make(data, db, status="cancelled", minutes=101)
    first = get(client, "/list?state=open")
    second = get(client, "/list?state=open&page=2")
    newest = list(reversed(made))
    assert ids(first) == newest[:50]
    assert ids(second) == newest[50:]
    assert "51–60 of 60" in second


def test_paging_all_and_past_the_end(client, data, db):
    made = [make(data, db, minutes=i) for i in range(53)]
    assert ids(get(client)) == list(reversed(made))[:50]
    second = get(client, "/list?page=2")
    assert ids(second) == [made[2], made[1], made[0]]
    assert links(second, 'rel="prev"') == [{}]
    assert links(get(client), 'rel="next"') == [{"page": "2"}]
    for url in ("/list?page=9", "/list?state=open&page=9", "/list?page=99999999999999999999"):
        past = get(client, url)
        assert ids(past) == []
        assert 'class="empty"' in past and "past the last one" in past
    assert ids(get(client, "/list?page=abc")) == ids(get(client))


@pytest.mark.parametrize("query, expected", [
    ("project=alpha", ["a"]),
    ("phase=two", ["b"]),
    ("assignee=ann", ["a"]),
    ("kind=admin", ["b"]),
    ("project=alpha&assignee=bob", []),
])
@pytest.mark.parametrize("state", ["all", "open"])
def test_filters(client, data, db, query, expected, state):
    project(db, "alpha", "Alpha")
    project(db, "beta", "Beta")
    rows = {
        "a": make(data, db, assignee="ann", project="alpha", phase="one"),
        "b": make(data, db, assignee="bob", project="beta", phase="two", kind="admin"),
    }
    page = get(client, f"/list?{query}&state={state}")
    assert ids(page) == [rows[name] for name in expected]
    assert tab_counts(page)["all"] == len(expected)


def chip_href(page, label):
    m = re.search(rf'<a\b[^>]*href="([^"]*)"[^>]*>(?:(?!</a>).)*?{label}', page, re.S)
    return html.unescape(m.group(1))


def test_project_none_lists_rows_without_a_project_and_its_chip_drops_only_none(client, data, db):
    # task 1621; alpha review: the worker's "No project" chip cleared every selected project.
    project(db, "alpha", "Alpha")
    loose = make(data, db, title="loose")
    in_alpha = make(data, db, title="in alpha", project="alpha", minutes=1)
    page = get(client, "/list?project=none")
    assert ids(page) == [loose] and tab_counts(page)["all"] == 1
    assert "project" not in parse_qs(urlsplit(chip_href(page, "No project")).query)
    page = get(client, "/list?project=none,alpha")
    assert sorted(ids(page)) == sorted([loose, in_alpha]) and tab_counts(page)["all"] == 2
    assert parse_qs(urlsplit(chip_href(page, "No project")).query)["project"] == ["alpha"]


def test_search_by_text_and_id(client, data, db):
    first = make(data, db, title="Backup the database")
    second = make(data, db, title="Other work")
    assert ids(get(client, "/list?q=backup")) == [first]
    assert ids(get(client, f"/list?q=%23{second}")) == [second]
    assert re.search(r'<input type="search" name="q" value="backup"', get(client, "/list?q=backup"))


@pytest.mark.parametrize("state", ["all", "open"])
@pytest.mark.parametrize("column", ["id", "title", "project", "phase", "assignee", "state", "priority",
                                    "updated_at", "created_at"])
def test_sort_both_ways(client, data, db, column, state):
    for key in ("aa", "bb", "cc"):
        project(db, key, key.upper())
    # three rows whose order differs from column to column
    low = make(data, db, title="alpha", assignee="amy", project="aa", phase="1", priority=1, minutes=1, hold=True)
    mid = make(data, db, title="bravo", assignee="ben", project="bb", phase="2", priority=2, minutes=3,
               status="running")
    high = make(data, db, title="charlie", assignee="cat", project="cc", phase="3", priority=3, minutes=2)
    ascending = {
        "id": [low, mid, high], "created_at": [low, mid, high], "updated_at": [low, high, mid],
        "state": [mid, high, low],  # in progress, todo, waiting
    }.get(column, [low, mid, high])
    assert ids(get(client, f"/list?sort={column}&state={state}")) == ascending
    assert ids(get(client, f"/list?sort=-{column}&state={state}")) == ascending[::-1]


@pytest.mark.parametrize("state", ["all", "open"])
def test_missing_values_sort_last_both_ways(client, data, db, state):
    none = make(data, db)
    one = make(data, db, phase="1")
    two = make(data, db, phase="2")
    assert ids(get(client, f"/list?sort=phase&state={state}")) == [one, two, none]
    assert ids(get(client, f"/list?sort=-phase&state={state}")) == [two, one, none]


def test_unknown_sort_and_state_fall_back(client, mix):
    page = get(client, "/list?sort=brief&state=nonsense")
    assert ids(page) == list(reversed(mix.values()))
    assert re.search(r'<th scope="col" aria-sort="descending"><a [^>]*>Updated', page)


def test_header_links_toggle_and_show_direction(client, mix):
    page = get(client, "/list?sort=title")
    title = re.search(r'<th scope="col" aria-sort="ascending">.*?</th>', page, re.S).group(0)
    assert 'href="/list?sort=-title"' in title and "Title" in title and "▲" in title
    assert 'href="/list?sort=-updated_at"' not in page  # the default sort is left out of links
    assert links(page, 'hx-get="/list"') != []  # Updated starts newest first
    page = get(client, "/list?sort=-title")
    title = re.search(r'<th scope="col" aria-sort="descending">.*?</th>', page, re.S).group(0)
    assert 'href="/list?sort=title"' in title and "▼" in title


def test_htmx_returns_only_the_partial(client, mix):
    partial = get(client, "/list?state=done", headers={"HX-Request": "true", "HX-Target": "list-body"})
    assert "<html" not in partial and 'id="list-body"' not in partial and "<h1>" not in partial
    assert ids(partial) == [mix["done2"], mix["done"]]
    for headers in ({"HX-Request": "true"}, {"HX-Target": "list-body"}):
        assert "<html" in get(client, headers=headers)


def test_refresh_keeps_filters_sort_and_page(client, mix):
    page = get(client, "/list?state=open&sort=title&assignee=worker&page=2")
    tag = re.search(r'<div hidden id="list-refresh"[^>]*>', page).group(0)
    assert 'hx-trigger="task-changed from:body"' in tag and 'hx-target="#list-body"' in tag
    url = html.unescape(re.search(r'hx-get="([^"]*)"', tag).group(1))
    assert parse_qs(urlsplit(url).query) == {
        "state": ["open"], "sort": ["title"], "assignee": ["worker"], "page": ["2"]}


def test_links_keep_filters_and_sort(client, data, db):
    project(db, "alpha", "Alpha")
    for i in range(55):
        make(data, db, title=f"x {i}", project="alpha", phase="p", kind="admin", minutes=i)
    kept = {"project": "alpha", "phase": "p", "assignee": "worker", "kind": "admin", "q": "x",
            "state": "open", "sort": "title"}
    page = get(client, "/list?" + "&".join(f"{k}={v}" for k, v in kept.items()))
    tabs = links(page, 'id="tab-')
    assert len(tabs) == 5
    for query in tabs:
        assert {k: v for k, v in query.items() if k != "state"} == {k: v for k, v in kept.items() if k != "state"}
    assert links(page, 'rel="next"') == [{**kept, "page": "2"}]
    assert {**kept, "sort": "id"} in links(page, "hx-get")
    for name, value in kept.items():
        if name != "q":
            assert f'<input type="hidden" form="list-search" name="{name}" value="{value}">' in page
    for tag in re.findall(r'<a\b[^>]*hx-target="#list-body"[^>]*>', page):
        assert 'hx-push-url="true"' in tag
    # choosing another project drops the phase, which belongs to the old one
    assert {k: v for k, v in kept.items() if k not in ("project", "phase")} in links(page, 'class="chip')


def test_title_is_escaped(client, data, db):
    task_id = make(data, db, title='<script>alert("x")</script>')
    page = get(client)
    assert "<script>alert" not in page
    assert "&lt;script&gt;alert(" in row_html(page, task_id)


def test_status_column(client, data, db):
    first = make(data, db)
    second = make(data, db)
    waiting = make(data, db, depends_on=[first, second], hold=True)
    db.execute("UPDATE agent_tasks SET hold_reason = 'deps' WHERE id = %s", (waiting,))
    manual = make(data, db, hold=True)
    running = make(data, db, status="running")
    page = get(client)
    assert f"Waits on #{first}, #{second}</span>" in row_html(page, waiting)
    assert "Held by hand</span>" in row_html(page, manual)
    assert "Running</span>" in row_html(page, running)
    assert "To do</span>" in row_html(page, first)


def test_row_cells_links_and_selection(client, data, db):
    project(db, "alpha", "Alpha Project")
    full = make(data, db, assignee="ann", project="alpha", phase="1 Build", size="M", minutes=1)
    bare = make(data, db)
    page = get(client, f"/list?selected={full}")
    row = row_html(page, full)
    local = (BASE + timedelta(minutes=1)).astimezone()
    for text in ("Alpha Project", "1 Build", ">ann</span>", 'title="Size M"',
                 f">{local:%b} {local.day}, {local:%H:%M}</time>"):
        assert text in row
    assert row.count(f'href="/task/{full}"') == 2
    assert re.match(rf'<tr id="row-{full}" class="selected"[^>]*hx-get="/task/{full}" hx-target="#panel"', row)
    assert 'hx-push-url="true"' in row.split(">")[0]
    assert row_html(page, bare).count(">–<") == 4  # project, phase, size, due
    assert 'class="selected"' not in row_html(page, bare)


def test_hold_filter_and_chip_and_tasks_switcher(client, data, db):
    dep = make(data, db, title="dep")
    manual = make(data, db, title="manual", hold=True)
    by_deps = make(data, db, title="deps", depends_on=[dep], hold=True)
    db.execute("UPDATE agent_tasks SET hold_reason = 'deps' WHERE id = %s", (by_deps,))
    sched = make(data, db, title="sched")
    db.execute("SELECT task_schedule(%s, 'tester', '{\"start_after\": \"2035-01-01T00:00:00Z\"}'::jsonb)", (sched,))

    for reason, expected_id, label in (
        ("manual", manual, "Held by hand"),
        ("deps", by_deps, "Waiting for another task"),
        ("scheduled", sched, "Waiting for a date"),
    ):
        page = get(client, f"/list?state=hold&hold={reason}")
        assert ids(page) == [expected_id]
        assert f"{label} ×" in page
        assert f'<input type="hidden" form="list-search" name="hold" value="{reason}">' in page
        assert "hold" not in parse_qs(urlsplit(chip_href(page, label)).query)

    full = get(client)
    assert '<nav class="tviews" aria-label="Tasks view">' in full
    assert re.search(r'<a href="/list" aria-current="page">', full)


def test_filter_menus_offer_phases_of_the_chosen_project(client, data, db):
    project(db, "alpha", "Alpha")
    project(db, "beta", "Beta")
    make(data, db, project="alpha", phase="a-phase")
    make(data, db, project="beta", phase="b-phase")
    page = get(client, "/list?project=alpha")
    menu = re.search(r'id="menu-phase".*?</details>', page, re.S).group(0)
    assert "a-phase" in menu and "b-phase" not in menu


def test_no_external_urls(client, mix):
    page = get(client)
    grafana = client.app.state.settings.grafana_url
    assert re.findall(r"https?://[^\"' <]+", page.replace(grafana, "")) == []


def test_login_is_required(client):
    del client.app.dependency_overrides[deps.require_login]
    assert client.get("/list", follow_redirects=False).status_code == 303


def test_list_week_and_multi_project_filters(client, data, db):
    from taskdesk.db import Filters
    for key, name in (("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")):
        project(db, key, name)
    ids_map = {key: make(data, db, project=key) for key in ("a", "b", "c")}
    quiet = make(data, db, project="a")
    db.execute("UPDATE agent_tasks SET created_at = now() - interval '30 days' WHERE id = %s", (quiet,))
    db.execute("UPDATE agent_task_events SET at = now() - interval '30 days' WHERE task_id = %s", (quiet,))
    got = {r["id"] for r in data.tasks(Filters(project="a,b", week=7))}
    assert got == {ids_map["a"], ids_map["b"]}
    assert quiet not in got and quiet in {r["id"] for r in data.tasks(Filters(project="a"))}
    assert {r["id"] for r in data.tasks(Filters(week=7, origin="carried"))} == set()
    assert data.counts(Filters(project="a,b,c", week=7))["all"] == 3
    assert data.counts(Filters(project="a"))["all"] == 2
    carried = client.get("/list?week=7&origin=new").text
    assert "New this week ×" in carried and "Worked on in the last 7 days ×" in carried
