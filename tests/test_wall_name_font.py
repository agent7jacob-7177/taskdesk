"""The clock wall corner name shrinks for long names so it stays on one line (task 2853).

    uv run pytest tests/test_wall_name_font.py -v

Checks the HTML structure and CSP headers for the long-name shrink behavior.
"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views import walls


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = None
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def stored(client, db, schema, test_dsn):
    """Set up a real database connection for wall page rendering."""
    database = Database(Settings(dsn=test_dsn, schema=schema, actor=None))
    client.app.state.db = database
    client.app.dependency_overrides[deps.csrf_protect] = lambda: None
    yield db
    database.close()


def test_clock_wall_contains_shrink_script(client, stored, monkeypatch):
    """The clock wall page loads the external shrink script (task 2853)."""
    monkeypatch.setattr(walls.time, "time", lambda: 0)
    html = client.get("/graph/clock/wall?turns=1").text
    assert 'src="/static/js/wall-name-shrink.js"' in html
    assert "shrink" in html
    assert "data-wall-name" in html


def test_clock_wall_csp_allows_inline_style(client, stored):
    """The CSP includes unsafe-inline so the inline style is not blocked."""
    csp = client.get("/graph/clock/wall").headers.get("content-security-policy", "")
    assert "'unsafe-inline'" in csp


def test_clock_wall_has_data_wall_name_attribute(client, stored, monkeypatch):
    """The .wname element has the data-wall-name attribute for the JS hook."""
    monkeypatch.setattr(walls.time, "time", lambda: 0)
    html = client.get("/graph/clock/wall?turns=1").text
    assert "data-wall-name" in html
    assert 'class="wname"' in html


def test_seed_sql_no_name_shortening():
    """seed.sql does not shorten the main agent's label (task 2853)."""
    seed = (Path(__file__).resolve().parent.parent / "tests" / "e2e" / "seed.sql").read_text()
    assert "UPDATE entity_agents SET label" not in seed
