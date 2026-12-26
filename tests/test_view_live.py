"""Live flow page (task 2456): the route, the view switcher and the static files' rules."""
import datetime as dt
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

STATIC = Path(__file__).resolve().parent.parent / "taskdesk" / "static"


@pytest.fixture
def app(db, schema, test_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    application = create_app()
    application.state.db = database
    yield application
    database.close()


def test_page_is_behind_the_login(app):
    response = TestClient(app, client=("8.8.8.8", 50000)).get("/live", follow_redirects=False)
    assert response.status_code in (302, 303, 307, 401)


def test_page_loads_its_files_and_has_no_inline_script(app):
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    response = TestClient(app).get("/live")
    assert response.status_code == 200
    html = response.text
    for part in ('href="/static/css/live.css"', 'href="/static/css/live_motion.css"', 'src="/static/js/live.js" defer',
                 'src="/static/js/live_motion.js" defer', 'id="lv-strip"', 'id="lv-board"', 'id="lv-fresh"'):
        assert part in html, part
    assert html.index("live_motion.js") < html.index("/static/js/live.js")  # deferred: it runs first
    assert all("src=" in tag for tag in re.findall(r"<script\b[^>]*>", html))
    assert " style=" not in html


def test_the_key_says_when_a_card_is_quiet_with_the_number_of_the_rule(app, monkeypatch):
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    assert "quiet = silent for 3 h" in TestClient(app).get("/live").text
    monkeypatch.setattr("taskdesk.views.live.QUIET_AFTER", dt.timedelta(hours=5))
    assert "quiet = silent for 5 h" in TestClient(app).get("/live").text


def test_live_flow_is_the_first_view_of_the_graph_switcher(app):
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    client = TestClient(app)
    for url, current in (("/live", True), ("/graph/now", False)):
        switcher = client.get(url).text.split('class="gviews"')[1].split("</nav>")[0]
        links = re.findall(r'<a href="([^"]+)"[^>]*?( aria-current="page")?>', switcher)
        assert [href for href, _ in links] == ["/live", "/graph/now", "/graph/clock"]
        assert links[0] == ("/live", ' aria-current="page"' if current else "")


@pytest.mark.parametrize("name", ["live.css", "live_motion.css"])
def test_live_css_uses_tokens_and_its_own_class_names(name):
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "css" / name).read_text(), flags=re.S)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", css)
    classes = set(re.findall(r"\.([a-z][\w-]*)", css))
    assert classes and all(name.startswith(("lv-", "s-")) for name in classes), sorted(classes)  # s-*: tokens.css
