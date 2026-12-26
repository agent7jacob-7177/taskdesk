"""Tests for GET /api/summary (task 1746)."""
import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('demo', 'Demo'), ('other', 'Other')")
    yield database
    database.close()


@pytest.fixture
def app(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps.require_login] = lambda: "owner"
    return application


@pytest.fixture
def client(app):
    app.dependency_overrides[deps.csrf_protect] = lambda: None
    return TestClient(app)


def task(data, title="A task", project="demo", assignee="worker"):
    return data.create({"title": title, "assignee": assignee, "project": project})


def ask(db, question, *, project=None, task_id=None, actor="alpha"):
    return db.execute("SELECT note_ask_new(%s, %s, %s, %s::bigint) AS id",
                      (actor, question, project, task_id)).fetchone()["id"]


def test_summary_returns_200(client, data, db):
    resp = client.get("/api/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert "needs_you" in body
    assert "questions" in body
    assert "waiting" in body
    assert "build" in body
    assert "server_time" in body


def test_summary_needs_you_matches_board_badge(client, data, db):
    """The JSON needs_you count must equal the board's Needs you column / sidebar badge count."""
    task(data, assignee="owner")
    task(data, assignee="owner")
    ask(db, "Q1?", project="demo")
    ask(db, "Q2?", project="other")
    # 2 tasks + 2 questions = 4
    assert data.needs_count() == 4

    # Board badge
    html = client.get("/projects").text
    m = re.search(r'<b class="nbadge"[^>]*>(\d+)</b>', html)
    assert m is not None
    badge_count = int(m.group(1))
    assert badge_count == 4

    # API summary
    body = client.get("/api/summary").json()
    assert body["needs_you"] == 4


def test_summary_questions_structure(client, data, db):
    t = task(data, "Task title", project="demo")
    ask(db, "Project question?", project="demo")
    ask(db, "Task question?", task_id=t)
    resp = client.get("/api/summary")
    body = resp.json()
    assert len(body["questions"]) == 2
    for q in body["questions"]:
        assert "id" in q
        assert "task_id" in q
        assert "project" in q
        assert "first_line" in q
        assert "url" in q


def test_summary_questions_newest_first(client, data, db):
    t = task(data, "Task title")
    q1 = ask(db, "Older question", task_id=t)
    import time
    time.sleep(0.1)
    q2 = ask(db, "Newer question", task_id=t)
    body = client.get("/api/summary").json()
    assert len(body["questions"]) >= 2
    assert body["questions"][0]["id"] == q2
    assert body["questions"][1]["id"] == q1


def test_summary_url_for_task_question(client, data, db):
    t = task(data, "Task title", project="demo")
    ask(db, "Task question?", task_id=t)
    body = client.get("/api/summary").json()
    task_q = [q for q in body["questions"] if q["task_id"] == t][0]
    assert task_q["url"] == f"/task/{t}"


def test_summary_url_for_project_question(client, data, db):
    ask(db, "Project question?", project="demo")
    body = client.get("/api/summary").json()
    proj_q = [q for q in body["questions"] if q["project"] == "demo"][0]
    assert proj_q["url"] == "/project/demo#notes"


def test_summary_first_line(client, data, db):
    ask(db, "Line 1\nLine 2\nLine 3", project="demo")
    body = client.get("/api/summary").json()
    assert body["questions"][0]["first_line"] == "Line 1"


def test_summary_build_is_sha_or_unknown(client):
    body = client.get("/api/summary").json()
    assert body["build"] != ""
    # Either a 40-char hex SHA or "unknown"
    assert re.match(r'^[0-9a-f]{40}$|^unknown$', body["build"])


def test_summary_server_time_is_iso8601(client):
    body = client.get("/api/summary").json()
    # Should parse as a valid datetime
    dt = datetime.fromisoformat(body["server_time"])
    assert dt.tzinfo is not None or body["server_time"].endswith("+00:00") or "Z" in body["server_time"]


def test_summary_limits_to_20_questions(client, data, db):
    """Max 20 questions; more should be dropped."""
    for i in range(25):
        ask(db, f"Question {i}", project="demo")
    body = client.get("/api/summary").json()
    assert len(body["questions"]) == 20


def test_summary_lan_gets_in_public_needs_login(data, tmp_path, monkeypatch):
    """Same login rule as every page: open-LAN peers get a session, a public address is sent to /login."""
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_OPEN_LAN", "1")
    application = create_app()
    application.state.db = data
    lan = TestClient(application, client=("10.0.0.34", 1234))  # privacy: allow (an example LAN address)
    assert lan.get("/api/summary").status_code == 200
    public = TestClient(application, client=("8.8.8.8", 1234))
    resp = public.get("/api/summary", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_summary_get_only(client):
    assert client.post("/api/summary").status_code == 405


def test_summary_needs_you_empty(client, data, db):
    assert data.needs_count() == 0
    body = client.get("/api/summary").json()
    assert body["needs_you"] == 0
    assert body["questions"] == []
    assert body["waiting"] == []


def test_summary_waiting_matches_tasks_page_and_order(client, data, db):
    """waiting returns the exact Needs you items and order from /tasks, with all required fields."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    later_task = task(data, "Later task", project="demo", assignee="owner")
    blocking_task = task(data, "Blocking task", project="other", assignee="owner")
    waiting_task = task(data, "Dependent task", project="other", assignee="worker")
    worker_task = task(data, "Worker task", project="demo", assignee="worker")

    db.execute("INSERT INTO agent_task_deps (task_id, depends_on) VALUES (%s, %s)",
               (waiting_task, blocking_task))
    q_proj = ask(db, "Project question?", project="demo")
    q_task = ask(db, "Task question?", task_id=worker_task)

    # Set distinct timestamps so order is deterministic: oldest first within each group
    db.execute("UPDATE agent_tasks SET updated_at = %s WHERE id = %s", (now - timedelta(hours=5), later_task))
    db.execute("UPDATE agent_tasks SET updated_at = %s WHERE id = %s", (now - timedelta(hours=4), blocking_task))
    db.execute("UPDATE agent_notes SET created_at = %s, updated_at = %s WHERE id = %s",
               (now - timedelta(hours=3), now - timedelta(hours=3), q_proj))
    db.execute("UPDATE agent_notes SET created_at = %s, updated_at = %s WHERE id = %s",
               (now - timedelta(hours=2), now - timedelta(hours=2), q_task))

    html = client.get("/tasks").text
    page_hrefs = re.findall(r'<a class="ny-li" href="([^"]+)"', html)

    body = client.get("/api/summary").json()
    assert body["needs_you"] == 4
    assert len(body["waiting"]) == 4
    assert [item["url"] for item in body["waiting"]] == page_hrefs

    by_url = {item["url"]: item for item in body["waiting"]}
    assert by_url[f"/tasks/{blocking_task}"] == {
        "id": blocking_task,
        "kind": "task",
        "task_id": blocking_task,
        "project": "other",
        "project_name": "Other",
        "title": "Blocking task",
        "group": "work waits",
        "holds_up": waiting_task,
        "url": f"/tasks/{blocking_task}",
    }
    assert by_url[f"/tasks/q/{q_proj}"] == {
        "id": q_proj,
        "kind": "question",
        "task_id": None,
        "project": "demo",
        "project_name": "Demo",
        "title": "Project question?",
        "group": "work waits",
        "holds_up": None,
        "url": f"/tasks/q/{q_proj}",
    }
    assert by_url[f"/tasks/{worker_task}"] == {
        "id": q_task,
        "kind": "question",
        "task_id": worker_task,
        "project": "demo",
        "project_name": "Demo",
        "title": "Worker task",
        "group": "work waits",
        "holds_up": None,
        "url": f"/tasks/{worker_task}",
    }
    assert by_url[f"/tasks/{later_task}"] == {
        "id": later_task,
        "kind": "task",
        "task_id": later_task,
        "project": "demo",
        "project_name": "Demo",
        "title": "Later task",
        "group": "when you have time",
        "holds_up": None,
        "url": f"/tasks/{later_task}",
    }


def test_summary_waiting_limits_to_20(client, data, db):
    """waiting is capped at 20 items while needs_you still reports the full count."""
    for i in range(25):
        task(data, f"Owner task {i}", project="demo", assignee="owner")
    body = client.get("/api/summary").json()
    assert body["needs_you"] == 25
    assert len(body["waiting"]) == 20
