"""Task 954: the logo files are served and every page links the favicon and home-screen icon."""
from pathlib import Path

from fastapi.testclient import TestClient

from taskdesk.app import create_app

TEMPLATES = Path(__file__).parents[1] / "taskdesk" / "templates"
FILES = {
    "/static/img/logo.svg": "image/svg+xml",
    "/static/img/logo-mark.svg": "image/svg+xml",
    "/static/img/favicon-32.png": "image/png",
    "/static/img/apple-touch-icon.png": "image/png",
}


def test_logo_files_are_served(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    client = TestClient(create_app())
    for path, ctype in FILES.items():
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers["content-type"].startswith(ctype), path


def test_pages_link_the_icons():
    for name in ("base.html", "login.html"):
        html = (TEMPLATES / name).read_text(encoding="utf-8")
        assert 'rel="icon" href="/static/img/logo.svg"' in html, name
        assert 'rel="apple-touch-icon" href="/static/img/apple-touch-icon.png"' in html, name


def test_css_uses_the_mark():
    css = (TEMPLATES.parent / "static" / "css" / "base.css").read_text(encoding="utf-8")
    assert 'url("/static/img/logo-mark.svg")' in css
