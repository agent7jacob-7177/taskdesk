"""Task 973: Task Desk is read-only except notes and comments.

The write routes for task state, task edit, dependencies, new task and project edit are gone (404/405),
and no page links to them or carries a form for them.
"""
import re

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

HX = {"HX-Request": "true"}

# (method, path); {id}, {dep} and {key} are filled with rows that exist, so a 404 is the missing route.
REMOVED = [
    ("POST", "/task/{id}/action/start"),
    ("POST", "/task/{id}/action/stop"),
    ("POST", "/task/{id}/action/hold"),
    ("POST", "/task/{id}/action/release"),
    ("POST", "/task/{id}/action/done"),
    ("POST", "/task/{id}/action/cancel"),
    ("POST", "/task/{id}/action/retry"),
    ("POST", "/task/{id}/action/reopen"),
    ("GET", "/task/{id}/done-preview"),
    ("GET", "/task/{id}/edit"),
    ("POST", "/task/{id}/edit"),
    ("POST", "/task/{id}/preview"),
    ("POST", "/task/{id}/deps"),
    ("POST", "/task/{id}/deps/{dep}/remove"),
    ("GET", "/tasks/search?q=t"),
    ("GET", "/new"),
    ("POST", "/new"),
    ("GET", "/project/{key}/edit"),
    ("POST", "/project/{key}/edit"),
]

# A link or form to any of these (outside the notes routes) would be a dead end.
WRITE_PATHS = re.compile(r'(?:href|action|hx-get|hx-post|data-preview-url)="(?!/notes?/)[^"]*'
                         r'(?:/action/|/edit\b|/new\b|/deps\b|/done-preview|/tasks/search|/preview\b)')


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('demo', 'Demo')")
    yield database
    database.close()


@pytest.fixture
def rows(data):
    dep = data.create({"title": "upstream", "assignee": "worker", "project": "demo"})
    task = data.create({"title": "t", "assignee": "worker", "project": "demo", "depends_on": [dep]})
    return {"id": task, "dep": dep, "key": "demo"}


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    app.dependency_overrides[deps.csrf_protect] = lambda: None
    return TestClient(app)


@pytest.mark.parametrize(("method", "path"), REMOVED, ids=[f"{m} {p}" for m, p in REMOVED])
def test_removed_write_routes_are_gone(client, data, rows, method, path):
    before = data.task(rows["id"])
    response = client.request(method, path.format(**rows), data={"updated_at": before["updated_at"],
                                                                  "title": "x", "result": "x", "name": "x"})
    assert response.status_code in (404, 405), response.text
    assert data.task(rows["id"])["updated_at"] == before["updated_at"]


def test_removed_modules_are_not_loaded(client):
    routers = client.app.state.routers
    assert "taskdesk.actions" not in routers and "taskdesk.views.new" not in routers


@pytest.mark.parametrize("path", ["/board", "/board/columns", "/list", "/projects", "/project/{key}",
                                  "/task/{id}", "/task/{id}#partial", "/calendar/agenda", "/scheduled",
                                  "/scheduled?removed=1"])
def test_pages_have_no_write_links_or_forms(client, rows, path):
    url, _, partial = path.format(**rows).partition("#")
    response = client.get(url, headers=HX if partial else {})
    assert response.status_code == 200
    page = response.text
    assert WRITE_PATHS.findall(page) == []
    assert "New task" not in page and "Sortable" not in page
    # The only forms left in a page are the shell's sign-out and the search/filter forms.
    for form in re.findall(r"<form\b[^>]*>", page):
        assert 'action="/logout"' in form or 'method="get"' in form or 'role="search"' in form, form
