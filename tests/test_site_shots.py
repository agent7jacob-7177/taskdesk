"""scripts/site_shots.py (task 1719): the database guard, the app's environment (no real reading may reach a
picture), the made-up Prometheus, the shot list and the demo wiki. No browser is needed."""
import importlib.util
import os
import re
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
import pytest
from conftest import get_dsn
from psycopg import sql
from psycopg.conninfo import make_conninfo

from taskdesk import quota, ui
from taskdesk.config import Settings
from taskdesk.pg import inline_service

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("site_shots", ROOT / "scripts" / "site_shots.py")
shots = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shots)

TODAY = "2026-01-31"


# -- the guard --------------------------------------------------------------------------------------------

def test_guard_accepts_an_empty_database():
    assert shots.check_guard(set(), None) == "empty"


def test_guard_refuses_a_database_with_objects():
    with pytest.raises(shots.Refused, match="not empty"):
        shots.check_guard({"relation public.agent_tasks"}, None)


def test_guard_accepts_what_an_earlier_run_left():
    made = ["relation public.agent_tasks"]
    assert shots.check_guard(set(made), ("ready", made)) == "reset"
    assert shots.check_guard({"relation public.half_loaded"}, ("loading", [])) == "reset"


def test_guard_refuses_objects_no_run_made():
    with pytest.raises(shots.Refused, match="no earlier screenshot run"):
        shots.check_guard({"relation public.a", "relation public.real"}, ("ready", ["relation public.a"]))


def test_guard_refuses_the_test_database(schema):
    """The database the tests run in holds Task Desk objects: refused, and nothing is written."""
    with psycopg.connect(inline_service(get_dsn()), autocommit=True) as conn:
        with pytest.raises(shots.Refused):
            shots.guard(conn)
        assert shots.read_marker(conn) is None


@pytest.fixture
def scratch_database():
    """A database of its own; skipped where the role may not create one, and never for a service= DSN (the default
    is a live database's service)."""
    dsn = get_dsn()
    if "service=" in dsn:
        pytest.skip("creates a database: only with an explicit PG_TEST_DSN")
    name = f"taskdesk_shots_test_{os.getpid()}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        if not admin.execute("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
            pytest.skip("the test role may not create a database")
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield make_conninfo(dsn, dbname=name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_guard_on_a_real_database(scratch_database):
    with psycopg.connect(scratch_database, autocommit=True) as conn:
        assert shots.guard(conn) == "empty"
        conn.execute("CREATE TABLE public.made_by_the_load (x int)")
        shots.finish_marker(conn)
        assert shots.guard(conn) == "reset"
        assert conn.execute("SELECT to_regclass('public.made_by_the_load')").fetchone()[0] is None
        shots.finish_marker(conn)
        conn.execute("CREATE TABLE public.added_by_somebody (x int)")
        with pytest.raises(shots.Refused):
            shots.guard(conn)
        conn.execute("DROP SCHEMA site_shots CASCADE")
        with pytest.raises(shots.Refused, match="not empty"):
            shots.guard(conn)


# -- the app's environment ----------------------------------------------------------------------------------

class _Real(BaseHTTPRequestHandler):
    hits: list[str] = []

    def do_GET(self):  # noqa: N802
        self.hits.append(self.path)
        self.send_response(500)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_no_reading_or_link_of_the_caller_reaches_the_app(monkeypatch, tmp_path):
    real = ThreadingHTTPServer(("127.0.0.1", 0), _Real)
    threading.Thread(target=real.serve_forever, daemon=True).start()
    real_url = f"http://127.0.0.1:{real.server_address[1]}"
    try:
        caller = {"PATH": os.environ.get("PATH", ""), "TASKDESK_PROMETHEUS_URL": real_url,
                  "TASKDESK_PROMETHEUS_FALLBACK_URL": real_url,
                  "TASKDESK_GRAFANA_URL": real_url, "TASKDESK_GRAFANA_FALLBACK_URL": real_url,
                  "TASKDESK_QMD_URL": real_url, "TASKDESK_ACTOR": "somebody", "PGSERVICE": "live",
                  "HTTP_PROXY": real_url}
        with shots.prometheus_stub() as stub:
            env = shots.app_env(caller, dsn="dbname=x", work=tmp_path, prometheus=stub)
            assert real_url not in env.values()
            assert "TASKDESK_ACTOR" not in env and "PGSERVICE" not in env and "HTTP_PROXY" not in env
            assert env["TZ"] == env["PGTZ"] == "America/New_York"
            for key in [k for k in os.environ if k.startswith("TASKDESK_")]:
                monkeypatch.delenv(key)
            for key, value in env.items():
                if key.startswith("TASKDESK_"):
                    monkeypatch.setenv(key, value)
            settings = Settings()
            assert settings.prometheus_url == stub
            assert ui.grafana_link(settings) is None
            now = datetime.now(UTC)
            quota._cache.clear()
            events = quota.quota_events(now - timedelta(days=30), now + timedelta(days=30), now)
            assert not events["stale"] and events["events"]
            assert quota.quota_history(now - timedelta(days=14), now).now_pct == 40
            power = quota.power_kwh(now - timedelta(days=7), now)
            assert not power.stale and set(power.gpu_watts) == {"demo-gpu-01"}
    finally:
        real.shutdown()
        real.server_close()
        quota._cache.clear()
    assert _Real.hits == []


def test_app_port_is_never_the_live_one(monkeypatch):
    ports = iter([shots.LIVE_PORT, 40000])

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def bind(self, address):
            assert address == ("127.0.0.1", 0)

        def getsockname(self):
            return ("127.0.0.1", next(ports))

    monkeypatch.setattr(shots.socket, "socket", Socket)
    assert shots.free_port() == 40000


# -- shot list, text check, wiki ----------------------------------------------------------------------------

def test_shot_list_matches_the_contract():
    contract = (ROOT / "docs" / "SITE.md").read_text()
    table = contract.split("### Shot list")[1].split("Viewports:")[0]
    wanted = re.findall(r"^\| `([a-z-]+)` \|", table, re.M)
    listed = shots.load_shots(shots.anchors(), TODAY)
    assert [s["id"] for s in listed] == wanted
    for s in listed:
        assert s["viewport"] == ("phone" if s["id"].endswith("-phone") else "desktop"), s["id"]
        assert s["theme"] == ("dark" if s["id"].endswith("-dark") else "light"), s["id"]
        assert "{" not in s["path"] and not any("{" in w for w in s["wait"]), s["id"]


def test_every_screenshot_a_page_shows_is_taken():
    ids = {s["id"] for s in shots.load_shots(shots.anchors(), TODAY)}
    for page in (ROOT / "docs").rglob("*.md"):
        for name in re.findall(r"\]\([^)\s]*shots/([a-z-]+)\.png\)", page.read_text()):
            assert name in ids, f"{page.name}: {name}"


def test_unknown_placeholder_fails():
    with pytest.raises(shots.ShotError):
        shots.resolve("/task/{anchor nothing}", {}, TODAY)


def test_text_check():
    shots.check_text("x", "<p>alpha on omega, ops@host.example</p>")
    with pytest.raises(shots.ShotError, match="outside the demo data"):
        shots.check_text("x", "<p>192.168.1.20</p>")  # privacy: allow


def test_demo_wiki_holds_the_site_pages_only(tmp_path):
    shots.fill_wiki(tmp_path)
    found = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert {"index.md", "guide/setup.md", "guide/screens/tasks.md", "ARCHITECTURE.md"} <= found
    assert not found & {"SITE.md", "USAGE.md", "ATTACHMENTS_PLAN.md", "guide/shots.toml"}
    assert all("shots/" not in m for p in tmp_path.rglob("*.md")
               for m in re.findall(r"!\[[^\]]*\]\([^)]*\)", p.read_text()))
