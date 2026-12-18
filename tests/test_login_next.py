"""Tests for post-login redirect (task 299): next parameter safety and round-trip."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.auth import set_password

COOKIE = "taskdesk_session"
RIGHT = "correct-horse-battery"
WRONG = "not-the-password"


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    return tmp_path


def _client(config_dir: Path) -> TestClient:
    set_password(config_dir, RIGHT)
    app = create_app()

    @app.get("/board")
    def board(_user: str = deps.require_login):
        return {"ok": True}

    return TestClient(app)


def _login(client: TestClient, follow: bool = False, **form_data) -> TestClient:
    """Login and optionally follow redirects; return the (possibly final) response."""
    resp = client.post("/login", data=form_data, follow_redirects=not follow)
    return resp


# ── Safe redirect round-trip ──────────────────────────────────────────


def test_safe_next_redirects_to_requested_page(config_dir: Path) -> None:
    """Expired session on /board?project=ops -> login -> lands on /board?project=ops."""
    client = _client(config_dir)
    # Unauthenticated request to a protected page should redirect to /login with next=
    resp = client.get("/board?project=ops", follow_redirects=False)
    assert resp.status_code == 303
    loc = resp.headers["location"]
    assert loc == "/login?next=%2Fboard%3Fproject%3Dops"

    # Now login with that next in the form
    resp = client.post("/login", data={"password": RIGHT, "next": "/board?project=ops"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/board?project=ops"


def test_no_next_redirects_to_default(config_dir: Path) -> None:
    """Login without next -> redirects to /."""
    client = _client(config_dir)
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"


def test_safe_next_via_unauth_redirect(config_dir: Path) -> None:
    """Unauth redirect carries next; login uses it."""
    client = _client(config_dir)
    resp = client.get("/board?project=ops", follow_redirects=False)
    # Extract next from the redirect URL
    loc = resp.headers["location"]
    assert "next=" in loc

    # Login with the same next
    resp = client.post("/login", data={"password": RIGHT, "next": "/board?project=ops"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/board?project=ops"


# ── Unsafe next values -> default page ────────────────────────────────


@pytest.mark.parametrize(
    "bad_next,expected_redirect",
    [
        ("https://evil.example", "/"),
        ("//evil.example", "/"),
        ("/\\evil.example", "/"),
        ("/\t/evil.example", "/"),
        ("/\n/evil.example", "/"),
        ("javascript:alert(1)", "/"),
    ],
)
def test_unsafe_next_redirects_to_default(config_dir: Path, bad_next: str, expected_redirect: str) -> None:
    """Malicious next values are rejected; redirect goes to default or encoded safe path."""
    client = _client(config_dir)
    resp = client.post("/login", data={"password": RIGHT, "next": bad_next}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == expected_redirect


def test_empty_next_redirects_to_default(config_dir: Path) -> None:
    """Empty next string is rejected."""
    client = _client(config_dir)
    resp = client.post("/login", data={"password": RIGHT, "next": ""}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"


def test_no_next_field_redirects_to_default(config_dir: Path) -> None:
    """When next field is absent, defaults to /."""
    client = _client(config_dir)
    resp = client.post("/login", data={"password": RIGHT}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"


# ── Failed login preserves next ──────────────────────────────────────


def test_failed_login_preserves_next_in_form(config_dir: Path) -> None:
    """Wrong password: login page still carries next as hidden field."""
    client = _client(config_dir)
    resp = client.post(
        "/login",
        data={"password": WRONG, "next": "/board?project=ops"},
        follow_redirects=False,
    )
    assert resp.status_code == 401
    assert "next" in resp.text
    assert "/board?project=ops" in resp.text


def test_failed_login_then_succeed_with_next(config_dir: Path) -> None:
    """After a wrong attempt, a correct login with next redirects properly."""
    client = _client(config_dir)
    # First attempt: wrong password
    resp = client.post(
        "/login",
        data={"password": WRONG, "next": "/board?project=ops"},
        follow_redirects=False,
    )
    assert resp.status_code == 401
    # Second attempt: correct password
    resp = client.post(
        "/login",
        data={"password": RIGHT, "next": "/board?project=ops"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/board?project=ops"


def test_next_keeps_every_query_parameter(config_dir: Path) -> None:
    """A page with several query parameters comes back whole (the `next` value is URL-encoded)."""
    client = _client(config_dir)
    resp = client.get("/board?project=ops&status=failed", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login?next=%2Fboard%3Fproject%3Dops%26status%3Dfailed"
    page = client.get(resp.headers["location"])
    assert 'value="/board?project=ops&amp;status=failed"' in page.text
    done = client.post("/login", data={"password": RIGHT, "next": "/board?project=ops&status=failed"},
                       follow_redirects=False)
    assert done.headers["location"] == "/board?project=ops&status=failed"
