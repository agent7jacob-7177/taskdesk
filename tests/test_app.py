from fastapi.testclient import TestClient

from taskdesk.app import create_app


def test_home_is_the_board_behind_login(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    with TestClient(create_app()) as client:
        response = client.get("/", follow_redirects=False)
    # Signed out, the board's "/" route sends the browser to the login page (see test_view_board for "/" -> /projects).
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?next=")


def test_static_files_are_served():
    with TestClient(create_app()) as client:
        assert client.get("/static/css/placeholder.css").status_code == 200


def test_static_files_are_revalidated():
    client = TestClient(create_app())
    first = client.get("/static/css/board.css")
    assert first.headers["cache-control"] == "no-cache"
    again = client.get("/static/css/board.css", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"


def test_no_api_docs_exposed():
    with TestClient(create_app()) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
