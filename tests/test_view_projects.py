"""The Projects screen, against the real data layer in the throwaway schema."""
import html
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

CSS = Path(__file__).parent.parent / "taskdesk" / "static" / "css" / "projects.css"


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


def project(db, key, name):
    db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s)", (key, name))


def make(data, db, status=None, assignee="worker", days_ago=0, **fields):
    task_id = data.create({"title": "t", "assignee": assignee, **fields})
    if status:
        db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, task_id))
    if days_ago:
        db.execute("UPDATE agent_tasks SET updated_at = now() - make_interval(days => %s) WHERE id = %s",
                   (days_ago, task_id))
    return task_id


def get(client):
    response = client.get("/projects")
    assert response.status_code == 200, response.text
    return response.text


def card(page, key):
    return re.search(rf'<section class="pcard" id="project-{re.escape(key)}".*?</section>', page, re.S).group(0)


def phase_rows(block):
    """(name, done width, in-progress width, done/total) in page order."""
    return re.findall(
        r'class="phn" title="[^"]*">([^<]*)</span>.*?<i style="width:([\d.]+)%"></i>'
        r'<u style="width:([\d.]+)%"></u></span>\s*<b>(\d+/\d+)</b>', block, re.S)


def figures(block):
    return {label: int(n) for n, label in re.findall(r"<b>(\d+)</b> (done|in progress|open)</span>", block)}


def test_tiles_match_the_rows(client, data, db):
    make(data, db, assignee="owner")
    for _ in range(2):
        make(data, db, status="running")
    for _ in range(3):
        make(data, db)
    for _ in range(4):
        make(data, db, hold=True)
    for _ in range(5):
        make(data, db, status="done")
    make(data, db, status="done", days_ago=30)  # too old for the 7-day tile
    make(data, db, status="failed")
    make(data, db, status="cancelled")
    tiles = re.findall(r'<li class="ptile s-\w+" id="tile-(\w+)"><b>(\d+)</b><span>([^<]*)</span>', get(client))
    assert tiles == [("needs", "1", "waiting on you"), ("prog", "2", "in progress"), ("todo", "3", "ready to start"),
                     ("hold", "4", "on hold"), ("done", "5", "done in 7 days")]


def test_project_and_phase_figures(client, data, db):
    project(db, "alpha", "Alpha (the first one)")
    project(db, "beta", "Beta")
    for status in ("done", "running", None, "failed"):
        make(data, db, project="alpha", phase="1 Build", status=status)
    make(data, db, project="alpha", phase="2 Ship", status="done")
    make(data, db, project="alpha", phase="2 Ship", status="cancelled")  # not counted
    make(data, db, project="alpha", phase="2 Ship", kind="epic")  # not counted
    make(data, db, project="beta", phase="1 Build", status="done")
    page = get(client)
    alpha = card(page, "alpha")
    assert re.search(r"<h2>.*?>Alpha</a></h2>\s*<small>Alpha \(the first one\)</small>", alpha, re.S)
    assert figures(alpha) == {"done": 2, "in progress": 1, "open": 2}
    assert "<span>40%</span>" in alpha and "--p:40" in alpha
    assert phase_rows(alpha) == [("1 Build", "25.0", "25.0", "1/4"), ("2 Ship", "100.0", "0.0", "1/1")]
    assert figures(card(page, "beta")) == {"done": 1, "in progress": 0, "open": 0}
    assert "<span>100%</span>" in card(page, "beta")
    assert re.findall(r'id="project-(\w+)"', page) == ["alpha", "beta"]
    colours = re.findall(r'id="project-\w+" data-pc="(\d)"', page)
    assert len(set(colours)) == 2


def test_percent_is_not_100_while_something_is_left(client, data, db):
    project(db, "big", "Big")
    for _ in range(200):
        make(data, db, project="big", status="done")
    make(data, db, project="big")
    assert "<span>99%</span>" in card(get(client), "big")


def test_phases_sort_by_leading_number_with_no_phase_last(client, data, db):
    project(db, "alpha", "Alpha")
    for phase in (None, "10 Ten", "3b Quiz", "Earlier work", "2 Two", "", "3 Content"):
        make(data, db, project="alpha", phase=phase)
    names = [row[0] for row in phase_rows(card(get(client), "alpha"))]
    assert names == ["2 Two", "3 Content", "3b Quiz", "10 Ten", "Earlier work", "No phase"]
    assert phase_rows(card(get(client), "alpha"))[-1][3] == "0/2"


def test_links_carry_the_encoded_project_and_phase(client, data, db):
    project(db, "a&b c", "Odd")
    make(data, db, project="a&b c", phase="1 R&D #2?")
    make(data, db, project="a&b c")
    block = card(get(client), "a&amp;b c")

    def query(href):
        parts = urlsplit(html.unescape(href))
        return parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}

    title = re.search(r'<h2>.*?<a href="([^"]*)"', block, re.S).group(1)
    assert query(title) == ("/project/a%26b%20c", {})
    rows = re.findall(r'<a class="phr" href="([^"]*)"', block)
    assert [query(h) for h in rows] == [("/board", {"project": "a&b c", "phase": "1 R&D #2?"})]
    assert '<div class="phr">' in block  # the "No phase" row has nothing to filter on
    assert "/new" not in block  # no New task button since task 973


def test_empty_project_and_no_projects(client, db):
    assert "No projects yet" in get(client)
    project(db, "idle", "Idle")
    block = card(get(client), "idle")
    assert 'class="empty"' in block and "No tasks yet" in block
    assert "<span>0%</span>" in block and 'class="pstats"' not in block
    assert "/new" not in get(client)


def test_names_are_escaped(client, data, db):
    project(db, "x", "<script>alert(1)</script>")
    make(data, db, project="x", phase='"><img src=x>')
    page = get(client)
    assert "<script>alert" not in page and "<img src=x>" not in page
    assert "&lt;script&gt;alert(1)" in card(page, "x") and "&lt;img src=x&gt;" in card(page, "x")


def test_page_has_the_phone_layout(client, db):
    project(db, "alpha", "Alpha")
    page = get(client)
    assert '<link rel="stylesheet" href="/static/css/projects.css">' in page
    assert 'class="pgrid"' in page and 'class="ptiles"' in page
    phone = CSS.read_text().split("@media (max-width: 719.98px)")[1]
    assert ".pgrid { grid-template-columns: minmax(0, 1fr)" in phone and ".ptiles" in phone
    assert re.search(r'aria-current="page"[^>]*>.*?<span>Tasks</span>', page, re.S)


def test_no_external_urls(client, data, db):
    project(db, "alpha", "Alpha")
    make(data, db, project="alpha", phase="1")
    page = get(client).replace(client.app.state.settings.grafana_url, "")
    assert re.findall(r"https?://[^\"' <]+", page) == []


def test_login_is_required(client):
    del client.app.dependency_overrides[deps.require_login]
    assert client.get("/projects", follow_redirects=False).status_code == 303


def test_projects_has_tasks_switcher(client):
    page = get(client)
    assert '<nav class="tviews" aria-label="Tasks view">' in page
    assert re.search(r'<a href="/projects" aria-current="page">', page)
