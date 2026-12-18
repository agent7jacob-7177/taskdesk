"""Graph tab, "This week" (task 976): the Sankey geometry and the page against the throwaway schema."""
import re

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views.graph import MIN_NODE, H, sankey

# ── pure geometry ─────────────────────────────────────────────────────

def rows(spec):
    """spec: list of (state, new, count)."""
    out = []
    for state, new, n in spec:
        out += [{"state": state, "new": new, "project": "p", "project_name": "P"}] * n
    return out


def test_sankey_counts_and_order():
    chart = sankey(rows([("done", False, 5), ("done", True, 20), ("waiting", True, 7), ("needs owner", True, 1),
                         ("cancelled", True, 2), ("todo", False, 3)]))
    assert chart["total"] == 38
    assert [(s["key"], s["n"]) for s in chart["sources"]] == [("carried", 8), ("new", 30)]
    assert [(o["key"], o["n"]) for o in chart["outcomes"]] == [
        ("done", 25), ("todo", 3), ("needs", 1), ("hold", 7), ("cancelled", 2)]
    assert sum(link["n"] for link in chart["links"]) == 38


def test_sankey_fits_and_keeps_tiny_outcomes_visible():
    chart = sankey(rows([("done", True, 500), ("problem", True, 1)]))
    for node in chart["sources"] + chart["outcomes"]:
        assert node["y"] >= 0 and node["y"] + node["h"] <= H + 0.5
        assert node["h"] >= MIN_NODE - 0.01
    prob = next(o for o in chart["outcomes"] if o["key"] == "prob")
    assert prob["h"] >= MIN_NODE


def test_sankey_empty():
    assert sankey([])["total"] == 0


# ── page ──────────────────────────────────────────────────────────────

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


def make(data, db, project_key, status=None, days_ago=0):
    task_id = data.create({"title": "t", "assignee": "worker", "project": project_key})
    if status:
        db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, task_id))
    if days_ago:
        db.execute("UPDATE agent_tasks SET created_at = now() - make_interval(days => %s) WHERE id = %s",
                   (days_ago, task_id))
        db.execute("UPDATE agent_task_events SET at = now() - make_interval(days => %s) WHERE task_id = %s",
                   (days_ago, task_id))
    return task_id


def test_week_flow_picks_tasks_worked_on(data, db):
    project(db, "a", "Alpha")
    new = make(data, db, "a", status="done")
    old_touched = make(data, db, "a", days_ago=20)
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind) VALUES (%s, 'w', 'started')", (old_touched,))
    old_quiet = make(data, db, "a", days_ago=20)
    old_heartbeat = make(data, db, "a", days_ago=20)
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind) VALUES (%s, 'w', 'heartbeat_state')",
               (old_heartbeat,))
    got = {r["id"]: r["new"] for r in data.week_flow(7)}
    assert got == {new: True, old_touched: False}
    assert old_quiet not in got and old_heartbeat not in got


def test_graph_page_all_projects_by_default(client, data, db):
    project(db, "a", "Alpha")
    project(db, "b", "Beta")
    make(data, db, "a", status="done")
    make(data, db, "a", status="done")
    make(data, db, "b", status="hold")
    page = client.get("/graph")
    assert page.status_code == 200, page.text
    html = page.text
    assert 'aria-current="page"' in html and 'href="/graph"' in html
    assert "3 tasks worked on" in html
    assert re.search(r'class="lab s-done"[^>]*>Done <tspan class="num">2</tspan>', html)
    assert re.search(r'class="lab s-hold"[^>]*>On hold <tspan class="num">1</tspan>', html)
    # dropdown: every project with work this week, all ticked, labelled "All projects"
    assert "All projects</summary>" in html
    boxes = re.findall(r'<input type="checkbox" name="project" value="([^"]+)"( checked)?>', html)
    assert boxes == [("a", " checked"), ("b", " checked")]
    assert "gside" not in html and "/graph?project=" not in html  # the side list is gone


def test_graph_links_land_on_the_same_tasks_in_the_list(client, data, db):
    project(db, "a", "Alpha")
    project(db, "b", "Beta")
    done_a = make(data, db, "a", status="done")
    make(data, db, "b", status="done")
    old = make(data, db, "a", days_ago=20)
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind) VALUES (%s, 'w', 'held')", (old,))
    db.execute("UPDATE agent_tasks SET status = 'hold', hold_reason = 'manual' WHERE id = %s", (old,))
    html = client.get("/graph").text
    hrefs = set(re.findall(r'href="(/list\?[^"]+)"', html))
    assert "/list?week=7" in hrefs  # the total
    assert "/list?week=7&amp;origin=new&amp;state=done" in hrefs  # a ribbon
    assert "/list?week=7&amp;state=done" in hrefs  # an outcome node
    assert "/list?week=7&amp;origin=carried" in hrefs  # a source node

    rows = client.get("/list?week=7&origin=new&state=done").text
    assert f"#{done_a}" in rows or f">{done_a}<" in rows
    assert f">{old}<" not in rows
    carried = client.get("/list?week=7&origin=carried").text
    assert "Carried over ×" in carried and "Worked on in the last 7 days ×" in carried

    only_a = client.get("/graph?project=a").text
    assert "1 of 2 projects" in only_a
    assert "2 tasks worked on" in only_a and "in Alpha" in only_a
    assert re.findall(r'value="([^"]+)"( checked)?>', only_a) == [("a", " checked"), ("b", "")]
    assert "/list?week=7&amp;project=a&amp;state=done" in only_a


def test_graph_all_projects_ticked_is_the_default(client, data, db):
    project(db, "a", "Alpha")
    project(db, "b", "Beta")
    make(data, db, "a")
    make(data, db, "b")
    html = client.get("/graph?project=a&project=b").text
    assert "All projects</summary>" in html and "project=" not in html.split("<svg", 1)[1]
    assert "All projects</summary>" in client.get("/graph?project=nope").text


def test_list_week_and_multi_project_filters(data, db):
    from taskdesk.db import Filters
    project(db, "a", "Alpha")
    project(db, "b", "Beta")
    project(db, "c", "Gamma")
    ids = {key: make(data, db, key) for key in ("a", "b", "c")}
    quiet = make(data, db, "a", days_ago=30)
    got = {r["id"] for r in data.tasks(Filters(project="a,b", week=7))}
    assert got == {ids["a"], ids["b"]}
    assert quiet not in got and quiet in {r["id"] for r in data.tasks(Filters(project="a"))}
    assert {r["id"] for r in data.tasks(Filters(week=7, origin="carried"))} == set()
    assert data.counts(Filters(project="a,b,c", week=7))["all"] == 3
    assert data.counts(Filters(project="a"))["all"] == 2


def test_graph_page_empty(client):
    html = client.get("/graph").text
    assert "Nothing moved this week" in html
