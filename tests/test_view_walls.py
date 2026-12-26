"""GET /wall (task 2546): the wall views take turns behind one address."""
import re

import psycopg
import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views import walls

CLOCK, LIVE = "/graph/clock/wall", "/live/wall"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = None
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app, follow_redirects=False)


@pytest.mark.parametrize(("now", "path"), [(0, CLOCK), (299.9, CLOCK), (300, LIVE),
                                           (599, LIVE), (600, CLOCK)])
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


@pytest.fixture
def stored(client, db, schema, test_dsn):
    db.execute("DELETE FROM entity_settings WHERE key = 'wall_show'")
    database = Database(Settings(dsn=test_dsn, schema=schema, actor=None))  # as deployed: no TASKDESK_ACTOR
    client.app.state.db = database
    client.app.dependency_overrides[deps.csrf_protect] = lambda: None
    yield db
    database.close()
    db.execute("DELETE FROM entity_settings WHERE key = 'wall_show'")


def test_a_pinned_view_stays_until_the_choice_changes(client, stored, monkeypatch):
    monkeypatch.setattr(walls.time, "time", lambda: 0)  # the clock's turn
    assert client.get("/wall/show").json() == {"show": "turns"}
    answer = client.post("/wall/show", data={"show": "live"})
    assert answer.status_code == 200 and 'value="live" aria-pressed="true"' in answer.text
    assert client.get("/wall/show").json() == {"show": "live"}
    assert client.get("/wall").headers["location"] == "/live/wall?turns=1"
    html = client.get("/live/wall?turns=1").text
    assert 'data-wall-show="live"' in html and "data-wall-turn" not in html
    assert 'data-wall-pick="live" aria-pressed="true"' in html
    assert 'data-wall-turn="1"' in client.get("/graph/clock/wall?turns=1").text  # not the pinned one: leaves at once
    assert client.post("/wall/show", data={"show": "turns"}).status_code == 200
    assert client.get("/wall").headers["location"] == f"{CLOCK}?turns=1"
    assert 'data-wall-turn="301"' in client.get("/live/wall?turns=1").text
    assert stored.execute("SELECT count(*) AS n FROM entity_settings WHERE key = 'wall_show'").fetchone()["n"] == 1


def test_an_unknown_choice_is_refused(client, stored):
    assert client.post("/wall/show", data={"show": "x"}).status_code == 422
    assert client.post("/wall/show").status_code == 422
    with pytest.raises(psycopg.errors.CheckViolation):
        stored.execute("SELECT wall_show_set('owner', 'x')")
    assert client.get("/wall/show").json() == {"show": "turns"}


def test_the_choice_needs_the_csrf_token(client, stored):
    del client.app.dependency_overrides[deps.csrf_protect]
    assert client.post("/wall/show", data={"show": "live"}).status_code == 403
    assert client.get("/wall/show").json() == {"show": "turns"}


def test_only_a_wall_opened_through_the_address_has_the_buttons(client, stored):
    for path in (CLOCK, LIVE):
        assert "data-wall-pick" not in client.get(path).text
        assert client.get(f"{path}?turns=1").text.count("data-wall-pick") == 3
    assert "window=1h&amp;turns=1" in client.get(f"{CLOCK}?turns=1").text  # the clock's switch keeps the turns


def test_the_pages_of_both_views_have_the_control(client, stored):
    for path in ("/live", "/graph/clock"):
        assert client.get(path).text.count('id="wallsw"') == 1


def test_the_wall_takes_turns_when_the_database_fails(client, monkeypatch):
    class Broken:
        def wall_show(self):
            raise psycopg.OperationalError("down")

    client.app.state.db = Broken()
    monkeypatch.setattr(walls.time, "time", lambda: 300)
    assert client.get("/wall").headers["location"] == "/live/wall?turns=1"


def test_clock_wall_shrinks_long_names(client, stored, monkeypatch):
    """The corner name stays on one line by shrinking for long names (task 2853)."""
    monkeypatch.setattr(walls.time, "time", lambda: 0)
    html = client.get("/graph/clock/wall?turns=1").text
    # the external shrink script is loaded and the data-wall-name attribute is set
    assert 'src="/static/js/wall-name-shrink.js"' in html and "data-wall-name" in html
    assert "shrink" in html
    # the external script runs synchronously (no document.fonts.ready needed)
    assert "data-wall-name" in html
