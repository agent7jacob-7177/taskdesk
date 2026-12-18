"""Task 947: open LAN mode. Home-network requests need no password; other addresses still do; CSRF stays."""
from pathlib import Path

import pytest
from fastapi import Depends, Request
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.auth import csrf_token, set_password

COOKIE = "taskdesk_session"
LAN = ("10.0.0.34", 50000)  # privacy: allow (an example LAN address)
PUBLIC = ("8.8.8.8", 50000)  # 203.0.113.x is a documentation range, which Python counts as private


def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_lan: str):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_OPEN_LAN", open_lan)
    set_password(tmp_path, "correct-horse-battery")
    app = create_app()

    @app.get("/protected")
    def protected(_user: str = Depends(deps.require_login)):
        return _user

    @app.get("/token")
    def token(request: Request, _user: str = Depends(deps.require_login)):
        return csrf_token(request)

    @app.post("/write")
    def write(_csrf: None = Depends(deps.csrf_protect)):
        return {"ok": True}

    return app


def test_lan_gets_in_without_password(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch, "1"), client=LAN)
    resp = client.get("/protected", follow_redirects=False)
    assert resp.status_code == 200
    assert resp.json() == "owner"
    assert COOKIE in resp.cookies


@pytest.mark.parametrize("host", [
    "192.168.1.20",  # privacy: allow (example LAN address)
    "127.0.0.1", "::1", "fd00::5",
    "::ffff:10.0.0.9",  # privacy: allow (example LAN address)
])
def test_private_and_loopback_addresses_count_as_lan(tmp_path, monkeypatch, host):
    client = TestClient(_app(tmp_path, monkeypatch, "1"), client=(host, 1234))
    assert client.get("/protected", follow_redirects=False).status_code == 200


def test_public_address_still_needs_password(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch, "1"), client=PUBLIC)
    resp = client.get("/protected", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")
    assert client.get("/login").status_code == 200


def test_off_by_default_lan_still_needs_password(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch, "0"), client=LAN)
    assert client.get("/protected", follow_redirects=False).status_code == 303


def test_login_page_redirects_home_on_lan(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch, "1"), client=LAN)
    resp = client.get("/login?next=/board", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/board"
    resp = client.get("/login?next=//evil.example", follow_redirects=False)
    assert resp.headers["location"] == "/"


def test_csrf_still_required_on_lan(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch, "1"), client=LAN)
    # A cross-site post (no cookie, no token) is refused.
    assert client.post("/write").status_code == 403
    # The page's token works with the cookie set alongside it.
    fresh = TestClient(_app(tmp_path, monkeypatch, "1"), client=LAN)
    token = fresh.get("/token").json()
    assert token
    assert fresh.post("/write", headers={"X-CSRF-Token": token}).status_code == 200
    assert fresh.post("/write", headers={"X-CSRF-Token": "wrong"}).status_code == 403


def test_existing_session_is_kept(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch, "1"), client=LAN)
    first = client.get("/token").json()
    resp = client.get("/token")
    assert resp.json() == first
    assert COOKIE not in resp.cookies  # no new cookie once one is valid
