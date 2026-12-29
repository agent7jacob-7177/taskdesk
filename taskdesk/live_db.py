"""Reads for the Live flow page. Reuses the Database pool; SELECT only (docs/LIVE.md).

``store(db)`` gives one LiveStore per Database, so several open tabs cost one read: /live/version is read at most
once a second, the data again only when the version moved or the copy is DATA_TTL_S old (quiet cards and the
last hour depend on the clock), and rule_violations, a slow view, once in RULES_TTL_S.
"""
import datetime as dt
import logging
import threading
import time
import weakref

import psycopg

from taskdesk import live
from taskdesk.db import PREDICTION_QUERY, Database

log = logging.getLogger(__name__)

VERSION_TTL_S = 1.0
DATA_TTL_S = 30.0
RULES_TTL_S = 600.0  # the view takes over a second

VERSION_QUERY = (
    "SELECT (SELECT coalesce(max(id), 0) FROM agent_task_events) AS events,"
    " (SELECT coalesce(max(id), 0) FROM agent_task_runs) AS runs,"
    " (SELECT coalesce(max(id), 0) FROM resource_events) AS resources,"
    " (SELECT coalesce(extract(epoch FROM max(updated_at)), 0) FROM agent_tasks) AS tasks")

ENTITY_QUERIES = {
    "agents": "SELECT key, label, kind, host_key, runs_on, is_main, dispatches FROM entity_agents ORDER BY sort, key",
    "hosts": "SELECT key, label, role, power FROM entity_hosts ORDER BY sort, key",
    "people": "SELECT key, display, role FROM entity_people ORDER BY key",
    "workers": "SELECT label, agent_key FROM entity_workers ORDER BY label",
    "fin_lanes": "SELECT key, label FROM entity_fin_lanes ORDER BY sort, key",
    "models": "SELECT key, label FROM agent_models ORDER BY sort, key",
}

# Open rows and rows with an event in the window, then their parents, then every child of all of those.
_TASKS = (
    "WITH base AS (SELECT id, parent_id FROM agent_tasks WHERE status NOT IN ('done', 'cancelled')"
    "   OR id IN (SELECT task_id FROM agent_task_events WHERE at >= %(since)s)),"
    " near AS (SELECT id FROM base UNION SELECT parent_id FROM base WHERE parent_id IS NOT NULL)"
    " SELECT id, parent_id, kind, assignee, title, project, size, status, hold_reason, start_after, started_at,"
    " heartbeat_at, updated_at, worker, result_url FROM agent_tasks"
    " WHERE id IN (SELECT id FROM near) OR parent_id IN (SELECT id FROM near) ORDER BY id")
_DEPS = ("SELECT d.task_id, d.depends_on, t.status FROM agent_task_deps d JOIN agent_tasks t ON t.id = d.depends_on"
         " WHERE d.task_id = ANY(%s)")
_EVENTS = "SELECT id, task_id, at, kind FROM agent_task_events WHERE at >= %s ORDER BY at, id"
_STATE_EVENTS = (
    "SELECT id, task_id, at, kind FROM agent_task_events"
    " WHERE task_id = ANY(%s)"
    "   AND kind IN ('created', 'released', 'requeued', 'claimed', 'started', 'running', 'blocked', 'failed', 'done')"
    " ORDER BY at, id"
)
_LAST_EVENT = "SELECT task_id, max(at) AS at FROM agent_task_events WHERE task_id = ANY(%s) GROUP BY task_id"
_LAST_NOTE = "SELECT task_id, max(updated_at) AS at FROM agent_notes WHERE task_id = ANY(%s) GROUP BY task_id"
_RUNS = ("SELECT id, task_id, worker, machine, used_model, started_at, ended_at FROM agent_task_runs"
         " WHERE ended_at IS NULL OR started_at >= %s OR ended_at >= %s ORDER BY id")
# resource_board, not resource_requests: the app's role can read the view only.
_LEASES = ("SELECT key, kind, host, holder_agent AS agent, holder_task_id AS task_id, granted_at,"
           " holder_why AS why FROM resource_board"
           " WHERE holder_request_id IS NOT NULL ORDER BY key")
_LEASE_EVENTS = ("SELECT e.at, e.resource AS key, r.kind, r.host, e.agent, e.event FROM resource_events e"
                 " JOIN resources r ON r.key = e.resource"
                 " WHERE e.at >= %s AND e.event IN ('grant', 'take') ORDER BY e.id")
_RULES = ("SELECT rule, subject_type, subject_id, title, detail FROM rule_violations"
          " ORDER BY length(rule), rule, subject_id")
_QUESTIONS = ("SELECT n.task_id, n.project, coalesce(n.question, n.body) AS question, n.created_at FROM agent_notes n"
              " WHERE n.kind = 'ask' AND n.state = 'question' ORDER BY n.created_at, n.id")


def _all(conn, query: str, params=None) -> list[dict]:
    return [dict(r) for r in conn.execute(query, params).fetchall()]


def _predictions(conn, ids: list[int]) -> dict[int, dict]:
    """Expected times of the running rows in one read. They only add to the page, so a failed read leaves them out."""
    if not ids:
        return {}
    try:
        with conn.transaction():  # a savepoint: the reads after a failed one still work
            rows = _all(conn, PREDICTION_QUERY + " WHERE t.id = ANY(%s)", (ids,))
    except psycopg.Error:
        log.warning("live: the time predictions could not be read", exc_info=True)
        return {}
    return {r["task_id"]: r for r in rows}


class LiveStore:
    def __init__(self, db: Database, clock=time.monotonic):
        self._db = weakref.ref(db)  # the cache below is keyed by the Database and must not keep it alive
        self._clock = clock
        self._version_lock = threading.Lock()
        self._data_lock = threading.Lock()
        self._version: tuple[float, str] | None = None
        self._data: tuple[float, dict] | None = None
        self._rules: tuple[float, list] | None = None

    def version(self) -> str:
        """Highest event, run and resource event ids and the newest task update, as one string."""
        with self._version_lock:
            now = self._clock()
            if self._version is None or now - self._version[0] >= VERSION_TTL_S:
                with self._db().pool.connection() as conn:
                    row = conn.execute(VERSION_QUERY).fetchone()
                self._version = (now, "{events}.{runs}.{resources}.{tasks}".format(**row))
            return self._version[1]

    def data(self) -> dict:
        # The version is read before the data: a change during the read makes the next poll fetch again.
        version = self.version()
        with self._data_lock:
            now = self._clock()
            cached = self._data
            if cached is None or cached[1]["version"] != version or now - cached[0] >= DATA_TTL_S:
                self._data = (now, {"version": version, **live.build(self.snapshot(dt.datetime.now(dt.UTC)))})
            return self._data[1]

    def snapshot(self, at: dt.datetime) -> live.Snapshot:
        """Every row the page needs, from one consistent read-only transaction."""
        since = at - live.WINDOW
        with self._db().pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            tasks = _all(conn, _TASKS, {"since": since})
            ids = [t["id"] for t in tasks]
            clock = self._clock()
            if self._rules is None or clock - self._rules[0] >= RULES_TTL_S:
                self._rules = (clock, _all(conn, _RULES))
            return live.Snapshot(
                now=at,
                tasks=tasks,
                deps=_all(conn, _DEPS, (ids,)),
                events=_all(conn, _EVENTS, (since,)),
                state_events=_all(conn, _STATE_EVENTS, (ids,)),
                last_event={r["task_id"]: r["at"] for r in _all(conn, _LAST_EVENT, (ids,))},
                last_note={r["task_id"]: r["at"] for r in _all(conn, _LAST_NOTE, (ids,))},
                runs=_all(conn, _RUNS, (since, since)),
                leases=_all(conn, _LEASES),
                lease_events=_all(conn, _LEASE_EVENTS, (since,)),
                rules=self._rules[1],
                questions=_all(conn, _QUESTIONS),
                predictions=_predictions(conn, [t["id"] for t in tasks if live.phase_of(t) == "running"]),
                entities=live.Entities(**{name: _all(conn, q) for name, q in ENTITY_QUERIES.items()}),
            )


_STORES: "weakref.WeakKeyDictionary[Database, LiveStore]" = weakref.WeakKeyDictionary()
_STORES_LOCK = threading.Lock()


def store(db: Database) -> LiveStore:
    with _STORES_LOCK:
        found = _STORES.get(db)
        if found is None:
            found = _STORES[db] = LiveStore(db)
        return found
