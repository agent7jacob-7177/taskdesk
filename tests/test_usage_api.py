"""Tests for GET /api/usage (task 1798)."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('demo', 'Demo'), ('other', 'Other')")
    yield database
    database.close()


@pytest.fixture
def app(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps.require_login] = lambda: "owner"
    return application


@pytest.fixture
def client(app):
    app.dependency_overrides[deps.csrf_protect] = lambda: None
    return TestClient(app)


def test_usage_returns_200(client):
    resp = client.get("/api/usage")
    assert resp.status_code == 200
    body = resp.json()
    assert "ok" in body
    assert "read" in body
    assert "allowances" in body
    assert "today" in body
    assert "subscriptions_month_usd" in body
    assert "subscriptions_unknown" in body
    assert "url" in body
    assert body["url"] == "/finance/usage"


def test_usage_structure_ok_true(data, tmp_path, monkeypatch):
    """When Prometheus is up (ok=True), allowances carry the full shape."""
    import taskdesk.usage as usage_mod
    fake_now = datetime(2026, 12, 21, 15, 31, 5, tzinfo=datetime.now().astimezone().tzinfo)
    fake_usage = usage_mod.Usage(
        ok=True,
        allowances=[
            usage_mod.Allowance(
                key="claude",
                name="Claude Max",
                windows=[
                    usage_mod.Window(label="5 h", used_pct=3.6,
                                     resets_at=datetime(2026, 12, 21, 18, 0, 0, tzinfo=fake_now.tzinfo)),
                    usage_mod.Window(label="Weekly", used_pct=73.1,
                                     resets_at=datetime(2026, 12, 24, 14, 0, 0, tzinfo=fake_now.tzinfo)),
                ],
                read_at=datetime(2026, 12, 21, 15, 26, 0, tzinfo=fake_now.tzinfo),
                stale=False,
                note="",
            ),
        ],
        today={"runs": 0, "fallbacks": 0, "tokens": 0},
        read=fake_now,
    )
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(usage_mod, "usage", lambda now=None, fetch=None: fake_usage)

    import taskdesk.views.usage_api as api_mod
    api_mod._usage = lambda now=None, fetch=None: fake_usage
    from taskdesk import deps as deps_mod
    from taskdesk.app import create_app
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps_mod.require_login] = lambda: "owner"
    application.dependency_overrides[deps_mod.csrf_protect] = lambda: None
    app_200 = TestClient(application)

    resp = app_200.get("/api/usage")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert len(body["allowances"]) == 1
    a = body["allowances"][0]
    assert a["key"] == "claude"
    assert a["name"] == "Claude Max"
    assert a["stale"] is False
    assert a["read_at"] is not None
    assert a["note"] == ""
    assert len(a["windows"]) == 2
    assert a["windows"][0]["label"] == "5 h"
    assert a["windows"][0]["used_pct"] == 3.6
    assert a["windows"][0]["resets_at"] is not None
    assert a["windows"][0]["detail"] == ""
    assert body["today"] == {"runs": 0, "fallbacks": 0, "tokens": 0}
    # read carries an offset (Eastern)
    assert "+" in body["read"] or "-05" in body["read"] or "-04" in body["read"]


def test_usage_ok_false_returns_200_empty_allowances(data, tmp_path, monkeypatch):
    """Prometheus down -> 200 with ok=False and empty allowances."""
    import taskdesk.usage as usage_mod
    fake_now = datetime(2026, 12, 21, 15, 31, 5, tzinfo=datetime.now().astimezone().tzinfo)
    fake_usage = usage_mod.Usage(
        ok=False,
        allowances=[],
        today={"runs": 0, "fallbacks": 0, "tokens": 0},
        read=fake_now,
    )
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(usage_mod, "usage", lambda now=None, fetch=None: fake_usage)

    import taskdesk.views.usage_api as api_mod
    api_mod._usage = lambda now=None, fetch=None: fake_usage
    from taskdesk import deps as deps_mod
    from taskdesk.app import create_app
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps_mod.require_login] = lambda: "owner"
    application.dependency_overrides[deps_mod.csrf_protect] = lambda: None
    app_200 = TestClient(application)

    resp = app_200.get("/api/usage")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert body["allowances"] == []
    assert body["today"] == {"runs": 0, "fallbacks": 0, "tokens": 0}


def test_usage_lan_gets_in_public_needs_login(data, tmp_path, monkeypatch):
    """Same login rule as every page: open-LAN peers get a session, a public address is sent to /login."""
    import taskdesk.usage as usage_mod
    fake_now = datetime(2026, 12, 21, 15, 31, 5, tzinfo=datetime.now().astimezone().tzinfo)
    fake_usage = usage_mod.Usage(
        ok=True,
        allowances=[],
        today={"runs": 0, "fallbacks": 0, "tokens": 0},
        read=fake_now,
    )
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_OPEN_LAN", "1")
    monkeypatch.setattr(usage_mod, "usage", lambda now=None, fetch=None: fake_usage)
    application = create_app()
    application.state.db = data
    lan = TestClient(application, client=("10.0.0.34", 1234))  # privacy: allow (an example LAN address)
    assert lan.get("/api/usage").status_code == 200
    public = TestClient(application, client=("8.8.8.8", 1234))
    resp = public.get("/api/usage", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_usage_get_only(client):
    assert client.post("/api/usage").status_code == 405
