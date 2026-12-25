"""GET /wall (task 2546): the wall views take turns behind one address."""
import re

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.views import walls


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = None
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app, follow_redirects=False)


@pytest.mark.parametrize(("now", "path"), [(0, walls.WALLS[0]), (299.9, walls.WALLS[0]), (300, walls.WALLS[1]),
                                           (599, walls.WALLS[1]), (600, walls.WALLS[0])])
def test_each_view_has_its_five_minutes(client, monkeypatch, now, path):
    monkeypatch.setattr(walls.time, "time", lambda: now)
    response = client.get("/wall")
    assert response.status_code == 303 and response.headers["location"] == f"{path}?turns=1"
    assert response.headers["cache-control"] == "no-store"


def test_the_theme_is_kept_and_checked(client, monkeypatch):
    monkeypatch.setattr(walls.time, "time", lambda: 300)
    assert client.get("/wall?theme=light").headers["location"] == "/live/wall?turns=1&theme=light"
    assert client.get("/wall", params={"theme": "x&y=//evil"}).headers["location"] == "/live/wall?turns=1"


def test_a_view_leaves_after_its_turn_only_when_it_came_from_the_wall(client, monkeypatch):
    monkeypatch.setattr(walls.time, "time", lambda: 420.5)
    assert "data-wall-turn" not in client.get("/live/wall").text
    html = client.get("/live/wall?turns=1&theme=light").text
    assert re.search(r'data-wall-turn="180" data-wall-next="/wall\?theme=light"', html)
    assert 'data-wall-next="/wall"' in client.get("/live/wall?turns=1").text


def test_the_wall_is_behind_the_login(client):
    client.app.dependency_overrides.clear()
    response = TestClient(client.app, client=("8.8.8.8", 50000), follow_redirects=False).get("/wall")
    assert response.status_code in (302, 303, 307, 401) and "turns" not in response.headers.get("location", "")
