"""GET /tasks redirects to /board until the Needs you page is built (task 2713)."""
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app


def test_tasks_requires_login_and_redirects_to_board(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    with TestClient(app, follow_redirects=False) as client:
        unauth = client.get("/tasks")
        assert unauth.status_code == 303 and unauth.headers["location"].startswith("/login")
        app.dependency_overrides[deps.require_login] = lambda: "owner"
        resp = client.get("/tasks")
        assert resp.status_code == 303 and resp.headers["location"] == "/board"
