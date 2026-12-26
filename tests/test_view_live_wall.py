"""Live flow wall view (task 2496): the route and the static files' rules."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app

STATIC = Path(__file__).resolve().parent.parent / "taskdesk" / "static"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    application = create_app()
    application.state.db = None  # the page itself reads nothing
    return application


def get(app, url):
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app).get(url)


def test_page_is_behind_the_login(app):
    response = TestClient(app, client=("8.8.8.8", 50000)).get("/live/wall", follow_redirects=False)
    assert response.status_code in (302, 303, 307, 401)


def test_page_has_its_own_files_no_app_chrome_and_no_inline_script(app):
    response = get(app, "/live/wall")
    assert response.status_code == 200
    html = response.text
    for part in ('href="/static/css/wall_tokens.css"', 'href="/static/css/live_wall.css"',
                 'src="/static/js/live_wall.js" defer', 'data-utc-offset="',
                 'src="/static/js/live_wall_motion.js" defer', 'src="/static/js/wall.js" defer',
                 'data-wall-full', 'href="/live"'):
        assert part in html, part
    for part in ("sidebar", "theme.js", "app.js", "live.js", " style=", "base.css"):
        assert part not in html, part
    assert all("src=" in tag for tag in re.findall(r"<script\b[^>]*>", html))


@pytest.mark.parametrize(("query", "attribute"), [
    ("", 'data-theme="dark"'), ("?theme=light", 'data-theme="light"'), ("?theme=auto", None),
    ("?theme=pink", 'data-theme="dark"')])
def test_theme_is_dark_unless_asked(app, query, attribute):
    root = re.search(r"<html\b[^>]*>", get(app, f"/live/wall{query}").text).group(0)
    assert attribute in root if attribute else "data-theme" not in root


def code(name):
    return re.sub(r"/\*.*?\*/|(?<![:\"'])//[^\n]*", "", (STATIC / name).read_text(), flags=re.S)


def test_live_flow_links_to_the_wall(app):
    assert 'href="/live/wall"' in get(app, "/live").text


@pytest.mark.parametrize("name", ["js/live_wall.js", "js/live_wall_motion.js", "js/wall.js"])
def test_script_runs_in_old_tv_browsers_and_never_parses_html(name):
    script = code(name)
    for part in ("?.", "??", "AbortSignal", "AbortController", "async ", "await ", "replaceChildren", "catch {",
                 "...", "innerHTML", "insertAdjacentHTML", "eval("):
        assert part not in script, part


def test_css_uses_tokens_its_own_class_names_and_nothing_new():
    css = code("css/live_wall.css")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", css)
    assert not re.search(r"color-mix|\bgap:|\binset:|\b(min|max|clamp)\(|(?<!max-)aspect-ratio", css)
    classes = set(re.findall(r"\.([a-z][\w-]*)", css))
    classes -= {"idle", "on"}  # set by wall.js
    assert classes and all(name.startswith(("lw-", "s-")) for name in classes), sorted(classes)  # s-*: wall_tokens.css
    sizes = [float(n) for n in re.findall(r"font(?:-size)?:[^;}]*?calc\(([\d.]+) \* var\(--u\)\)", css)]
    assert sizes and min(sizes) >= 2
