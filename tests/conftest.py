"""Fixtures. Database tests run inside a throwaway schema taskdesk_test_<pid>_<epoch>; search_path holds
only that schema, so nothing can reach real objects.
Leftovers from killed runs (older than a day) are dropped at the start of the next run.

PG_TEST_DSN       connection string; when unset, a throwaway PostgreSQL instance is started lazily for the session
TASKDESK_SQL_DIR  override for the migrations directory (default db/migrations; files named by db/ORDER)

After the migrations, the files of db/seed/example/ (the demo entity registry, task 1673) run into the schema.
"""
import atexit
import os
import signal
import time
from pathlib import Path

import psycopg
import pytest
from pg_temp import PgTemp, PgTempError
from psycopg import sql
from psycopg.rows import dict_row

from taskdesk.pg import inline_service

DB_DIR = Path(__file__).resolve().parent.parent / "db"
SQL_DIR = Path(os.environ.get("TASKDESK_SQL_DIR", DB_DIR / "migrations")).expanduser()
# The schema comes from db/ORDER (task 1453). Grant files (*_role_*) are left out: roles are cluster-wide.
SQL_FILES = tuple(name for name in (DB_DIR / "ORDER").read_text().split() if "_role" not in name)
SEED_FILES = tuple(sorted((DB_DIR / "seed" / "example").glob("*.sql")))
# The creation time is in the name so a later run can tell a leftover from a run in progress
# (a killed run never reaches the DROP in the fixture's finally block).
SCHEMA = f"taskdesk_test_{os.getpid()}_{int(time.time())}"
STALE_AFTER_S = 24 * 3600

# Nothing may reach a real database before the throwaway instance runs: default settings and subprocesses resolve
# "service=agent_db" through the service file, and an exported TASKDESK_DSN would win over the test database.
# PgTemp.start() points PGSERVICEFILE at the instance; stop() puts this empty file back.
os.environ.pop("TASKDESK_DSN", None)
if not os.environ.get("PG_TEST_DSN"):
    os.environ["PGSERVICEFILE"] = os.devnull

_temp_pg: PgTemp | None = None
_cached_dsn: str | None = None
_prev_sigterm = None


def _stop_temp_pg() -> None:
    global _temp_pg
    if _temp_pg is not None:
        _temp_pg.stop()
        _temp_pg = None


def _handle_sigterm(signum, frame) -> None:
    _stop_temp_pg()
    if callable(_prev_sigterm):
        _prev_sigterm(signum, frame)
    else:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)


def _bootstrap_temp_db(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for script in ("bootstrap_extensions.sql", "bootstrap_roles.sql"):
            path = DB_DIR / script
            if path.is_file():
                conn.execute(path.read_text())


def get_dsn() -> str:
    """Return PG_TEST_DSN if set, otherwise lazily start a throwaway PostgreSQL instance for this session."""
    global _cached_dsn, _temp_pg, _prev_sigterm
    if _cached_dsn is not None:
        return _cached_dsn
    env_dsn = os.environ.get("PG_TEST_DSN")
    if env_dsn:
        _cached_dsn = env_dsn
        return _cached_dsn

    pg = PgTemp(dbname="agent_db")
    try:
        dsn = pg.start()
    except PgTempError as exc:
        pytest.fail(str(exc), pytrace=False)

    _temp_pg = pg
    atexit.register(_stop_temp_pg)
    _prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
    _bootstrap_temp_db(dsn)
    _cached_dsn = dsn
    return _cached_dsn


def pytest_sessionfinish(session, exitstatus):
    _stop_temp_pg()


def _drop_stale_schemas(conn):
    """Drop taskdesk_test_<pid>_<epoch> schemas older than STALE_AFTER_S left by killed runs.

    Only this role's own: other hosts' runs leave schemas their roles own, and DROP SCHEMA on one of those fails with
    "must be owner", which would fail every database test of this run."""
    rows = conn.execute(
        r"SELECT nspname FROM pg_namespace WHERE nspname ~ '^taskdesk_test_\d+_\d+$'"
        " AND pg_has_role(current_user, nspowner, 'USAGE')"
    ).fetchall()
    cutoff = time.time() - STALE_AFTER_S
    for row in rows:
        name = row["nspname"]
        if int(name.rsplit("_", 1)[1]) < cutoff:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))


def _connect():
    conn = psycopg.connect(inline_service(get_dsn()), autocommit=True, row_factory=dict_row, connect_timeout=10)
    conn.execute("SET lock_timeout = '5s'")
    conn.execute("SET statement_timeout = '30s'")
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(SCHEMA)))
    return conn


@pytest.fixture(scope="session")
def schema():
    # No skip (task 1071): a missing file must fail the run, not skip every DB test and still look green.
    if not SQL_DIR.is_dir():
        pytest.fail(f"migrations directory {SQL_DIR} not found (default: db/migrations in this repo)", pytrace=False)
    missing = [name for name in SQL_FILES if not (SQL_DIR / name).exists()]
    if missing:
        pytest.fail(f"{', '.join(missing)} named in db/ORDER but missing in {SQL_DIR}", pytrace=False)
    ident = sql.Identifier(SCHEMA)
    with _connect() as conn:
        _drop_stale_schemas(conn)
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
        try:
            for name in SQL_FILES:
                conn.execute((SQL_DIR / name).read_text())
            for path in SEED_FILES:
                conn.execute(path.read_text())
            yield SCHEMA
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


@pytest.fixture
def db(schema):
    """A connection into the throwaway schema with empty task tables.

    The size trigger of 037 (task 2161) is off here: most tests build bare rows and are about something else.
    tests/test_task_sizes.py turns it on with the size_guard fixture."""
    conn = _connect()
    conn.execute("ALTER TABLE agent_tasks DISABLE TRIGGER agent_tasks_size_guard")
    conn.execute(
        "TRUNCATE agent_notes, agent_project_events, agent_task_deps, "
        "agent_task_events, agent_tasks, agent_projects CASCADE"
    )
    yield conn
    conn.close()


@pytest.fixture
def size_guard(db):
    """Turn the size trigger on for one test (the db fixture switches it off again for the next)."""
    db.execute("ALTER TABLE agent_tasks ENABLE TRIGGER agent_tasks_size_guard")
    return db


@pytest.fixture
def test_dsn():
    return inline_service(get_dsn())


@pytest.fixture(autouse=True)
def _no_grafana_probe(monkeypatch):
    """Pages would probe the real Grafana for the link fallback (task 565); tests that need it opt back in."""
    monkeypatch.setenv("TASKDESK_GRAFANA_FALLBACK_URL", "")


@pytest.fixture(autouse=True)
def _app_uses_the_test_database(monkeypatch):
    """create_app() without its own DSN would open service=agent_db, which CI's user cannot reach: each request then
    waits out the pool's 30 s timeout twice, 8 minutes per run in all (task 1708). Resolve lazily so non-DB tests
    never start PostgreSQL."""
    if _cached_dsn is not None:
        monkeypatch.setenv("TASKDESK_DSN", _cached_dsn)
        return
    from taskdesk import app as app_mod

    orig_get_settings = app_mod.get_settings

    def _get_settings():
        if "TASKDESK_DSN" not in os.environ:
            monkeypatch.setenv("TASKDESK_DSN", get_dsn())
        return orig_get_settings()

    monkeypatch.setattr(app_mod, "get_settings", _get_settings)
