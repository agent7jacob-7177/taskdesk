"""Tests for taskdesk/auth.py: password login, session cookie, CSRF, lockout, /healthz, file modes."""
import json
import stat
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import Depends, Request
from fastapi.testclient import TestClient

from taskdesk import auth, deps
from taskdesk.app import create_app
from taskdesk.auth import csrf_token, set_password

COOKIE = "taskdesk_session"
RIGHT = "correct-horse-battery"
WRONG = "not-the-password"


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Must be set before create_app(): the settings are read when the app is built.
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    return tmp_path


def _add_test_routes(app) -> None:
    @app.get("/protected")
    def protected(_user: str = Depends(deps.require_login)):
        return _user

    @app.get("/token")
    def token(request: Request, _user: str = Depends(deps.require_login)):
        return csrf_token(request)

    @app.post("/write")
    def write(_csrf: None = Depends(deps.csrf_protect)):
        return {"ok": True}


def _client(config_dir: Path, with_password: bool = True) -> TestClient:
    if with_password:
        set_password(config_dir, RIGHT)
    app = create_app()
    _add_test_routes(app)
    return TestClient(app)


def _login(client: TestClient) -> None:
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 303


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# ── Password login ───────────────────────────────────────────────────

def test_wrong_password_gives_401_and_no_cookie(config_dir: Path) -> None:
    client = _client(config_dir)
    resp = client.post("/login", data={"password": WRONG}, follow_redirects=False)
    assert resp.status_code == 401
    assert COOKIE not in resp.cookies


def test_right_password_gives_303_and_cookie(config_dir: Path) -> None:
    client = _client(config_dir)
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert COOKIE in resp.cookies


def test_login_refused_when_no_password_hash(config_dir: Path) -> None:
    client = _client(config_dir, with_password=False)
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 401
    assert "set_password.py" in resp.text
    assert COOKIE not in resp.cookies


def test_password_hash_is_scrypt_and_not_plaintext(config_dir: Path) -> None:
    set_password(config_dir, RIGHT)
    line = (config_dir / "password.hash").read_text(encoding="utf-8")
    parts = line.split("$")
    assert parts[0] == "scrypt"
    assert len(parts) == 6
    assert RIGHT not in line


# ── Protected routes (deps.require_login) ────────────────────────────

def test_page_without_cookie_redirects_to_login(config_dir: Path) -> None:
    client = _client(config_dir)
    resp = client.get("/protected", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login?next=")


def test_htmx_without_cookie_gets_401(config_dir: Path) -> None:
    client = _client(config_dir)
    resp = client.get("/protected", headers={"HX-Request": "true"}, follow_redirects=False)
    assert resp.status_code == 401


def test_with_cookie_gets_200_and_user_name(config_dir: Path) -> None:
    client = _client(config_dir)
    _login(client)
    resp = client.get("/protected", follow_redirects=False)
    assert resp.status_code == 200
    assert resp.json() == "owner"


def test_tampered_cookie_is_rejected(config_dir: Path) -> None:
    client = _client(config_dir)
    _login(client)
    cookie = client.cookies.get(COOKIE)
    assert cookie
    # A fresh client with no cookie jar, so only the Cookie header below is sent.
    other = TestClient(client.app)
    ok = other.get("/protected", headers={"Cookie": f"{COOKIE}={cookie}"}, follow_redirects=False)
    assert ok.status_code == 200

    # Change a character inside the payload and one inside the signature (not the last character: its
    # low bits are base64 padding, so replacing it can leave the decoded signature unchanged).
    def swap(text: str, index: int) -> str:
        return text[:index] + ("A" if text[index] != "A" else "B") + text[index + 1:]

    for tampered in (swap(cookie, 3), swap(cookie, len(cookie) - 5)):
        resp = other.get("/protected", headers={"Cookie": f"{COOKIE}={tampered}"}, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/login?next=")


# ── CSRF (deps.csrf_protect) ─────────────────────────────────────────

def test_post_without_token_gets_403(config_dir: Path) -> None:
    client = _client(config_dir)
    _login(client)
    resp = client.post("/write")
    assert resp.status_code == 403


def test_post_with_wrong_token_gets_403(config_dir: Path) -> None:
    client = _client(config_dir)
    _login(client)
    resp = client.post("/write", headers={"X-CSRF-Token": "wrong"})
    assert resp.status_code == 403


def test_post_without_session_gets_403_even_with_a_token(config_dir: Path) -> None:
    client = _client(config_dir)
    resp = client.post("/write", headers={"X-CSRF-Token": "anything"})
    assert resp.status_code == 403


def test_post_with_session_token_gets_200(config_dir: Path) -> None:
    client = _client(config_dir)
    _login(client)
    token = client.get("/token").json()
    assert token
    resp = client.post("/write", headers={"X-CSRF-Token": token})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_logout_needs_csrf_and_then_clears_session(config_dir: Path) -> None:
    client = _client(config_dir)
    _login(client)

    refused = client.post("/logout", follow_redirects=False)
    assert refused.status_code == 403
    assert client.get("/protected", follow_redirects=False).status_code == 200

    token = client.get("/token").json()
    resp = client.post("/logout", headers={"X-CSRF-Token": token}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    after = client.get("/protected", follow_redirects=False)
    assert after.status_code == 303


# ── Lockout ──────────────────────────────────────────────────────────

def test_sixth_attempt_after_five_wrong_gives_429_even_with_right_password(config_dir: Path) -> None:
    client = _client(config_dir)
    for _ in range(5):
        resp = client.post("/login", data={"password": WRONG}, follow_redirects=False)
        assert resp.status_code == 401
    resp = client.post("/login", data={"password": WRONG}, follow_redirects=False)
    assert resp.status_code == 429
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 429
    assert COOKIE not in resp.cookies


def test_successful_login_resets_the_failure_count(config_dir: Path) -> None:
    client = _client(config_dir)
    for _ in range(4):
        assert client.post("/login", data={"password": WRONG}, follow_redirects=False).status_code == 401
    _login(client)
    for _ in range(4):
        resp = client.post("/login", data={"password": WRONG}, follow_redirects=False)
        assert resp.status_code == 401


def test_lock_ends_after_five_minutes(config_dir: Path) -> None:
    client = _client(config_dir)
    (config_dir / "lockout.json").write_text(
        json.dumps({"failures": 5, "locked_until": time.time() - 1}), encoding="utf-8")
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 303


def test_lock_stays_while_within_five_minutes(config_dir: Path) -> None:
    client = _client(config_dir)
    (config_dir / "lockout.json").write_text(
        json.dumps({"failures": 5, "locked_until": time.time() + 240}), encoding="utf-8")
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 429


# ── /healthz ─────────────────────────────────────────────────────────

def test_healthz_503_when_db_is_none(config_dir: Path) -> None:
    client = _client(config_dir)
    assert client.app.state.db is None
    resp = client.get("/healthz")
    assert resp.status_code == 503
    assert resp.json() == {"ok": False}


def test_healthz_200_without_login_when_ping_is_true(config_dir: Path) -> None:
    client = _client(config_dir)
    db = MagicMock()
    db.ping.return_value = True
    client.app.state.db = db
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_healthz_503_when_ping_is_false(config_dir: Path) -> None:
    client = _client(config_dir)
    db = MagicMock()
    db.ping.return_value = False
    client.app.state.db = db
    resp = client.get("/healthz")
    assert resp.status_code == 503
    assert resp.json() == {"ok": False}


def test_healthz_503_when_ping_raises(config_dir: Path) -> None:
    client = _client(config_dir)
    db = MagicMock()
    db.ping.side_effect = RuntimeError("database is down")
    client.app.state.db = db
    resp = client.get("/healthz")
    assert resp.status_code == 503
    assert resp.json() == {"ok": False}


# ── File modes ───────────────────────────────────────────────────────

def test_config_dir_is_700_and_files_are_600(config_dir: Path) -> None:
    client = _client(config_dir)
    assert client.post("/login", data={"password": WRONG}, follow_redirects=False).status_code == 401
    _login(client)
    assert _mode(config_dir) == 0o700
    for name in ("password.hash", "session.key", "lockout.json"):
        assert _mode(config_dir / name) == 0o600, name


def test_plain_form_post_passes_csrf_with_the_form_field(config_dir: Path) -> None:
    client = _client(config_dir)
    _login(client)
    cookie = client.cookies.get(COOKIE)
    token = auth._session_serializer(config_dir).loads(cookie)["csrf"]
    assert client.post("/write", data={"csrf_token": token}).status_code == 200
    assert client.post("/write", data={"csrf_token": "wrong"}).status_code == 403
    assert client.post("/write", data={"other": "x"}).status_code == 403
