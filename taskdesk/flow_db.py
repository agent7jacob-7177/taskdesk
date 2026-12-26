"""Reads for the Graph tab views of the main agent's work (tasks 1026, 1029). Reuses the Database pool.

Tables: agent_flow_events / agent_flow_items (db/migrations/018), written by the collector on the main agent; the
collector's heartbeat in agent_heartbeats (agent = the main agent's key in the entity registry). The role
taskdesk_app may only SELECT them.
"""
import datetime as dt

from taskdesk.db import Database
from taskdesk.registry import OWNER_STATE

# A collector heartbeat older than this means the views are not live any more.
STALE_AFTER = dt.timedelta(minutes=5)


class FlowStore:
    def __init__(self, db: Database):
        self._db = db

    def _all(self, query: str, params=()) -> list[dict]:
        with self._db.pool.connection() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def events(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        """in rows (arrivals and scheduled runs) in [start, end)."""
        return self._all("SELECT at, lane, label, detail, task_id FROM agent_flow_events "
                         "WHERE dir = 'in' AND at >= %s AND at < %s ORDER BY at", (start, end))

    def items(self, start: dt.datetime, end: dt.datetime, open_since: dt.datetime | None = None) -> list[dict]:
        """Hand-offs that went out in [start, end), plus (with *open_since*) those still out since then. Task
        hand-offs carry the task's current title (``task_title``) for the rail's pick card (task 1251)."""
        query = ("SELECT i.item, i.lane, i.out_at, i.back_at, i.dur_s, i.label, i.task_id, i.outcome,"
                 " t.title AS task_title FROM agent_flow_items i LEFT JOIN agent_tasks t ON t.id = i.task_id"
                 " WHERE (i.out_at >= %s AND i.out_at < %s)")
        params: list = [start, end]
        if open_since is not None:
            query += " OR (i.back_at IS NULL AND i.out_at >= %s AND i.out_at < %s)"
            params += [open_since, start]
        return self._all(query + " ORDER BY i.out_at", params)

    def overlapping(self, start: dt.datetime, end: dt.datetime, since: dt.datetime) -> list[dict]:
        """Hand-offs that overlap [start, end): went out before *end* (and after *since*) and came back after
        *start* or not at all. The clock (task 1034) draws those that began before the window too."""
        return self._all("SELECT item, lane, out_at, back_at, dur_s, label, task_id, outcome FROM agent_flow_items "
                         "WHERE out_at >= %s AND out_at < %s AND (back_at IS NULL OR back_at >= %s) ORDER BY out_at",
                         (since, end, start))

    def script_runs(self, start: dt.datetime, end: dt.datetime) -> int:
        """No-model script checks in [start, end) (drawn as ticks only, counted in the clock's footnote)."""
        return self._all("SELECT count(*) AS n FROM agent_flow_events WHERE lane = 'script' AND at >= %s AND at < %s",
                         (start, end))[0]["n"]

    def collector(self, now: dt.datetime) -> dict:
        """The collector's last run: at, age_s, stale, info (rows, new, ms ...). stale when missing."""
        main = self._db.reg.main
        rows = self._all("SELECT at, info FROM agent_heartbeats WHERE agent = %s AND component = 'flow-collector'",
                         (main.key,)) if main else []
        if not rows:
            return {"at": None, "age_s": None, "stale": True, "info": {}}
        at = rows[0]["at"]
        age = now - at
        return {"at": at, "age_s": max(0, round(age.total_seconds())), "stale": age > STALE_AFTER,
                "info": rows[0]["info"] or {}}

    def strip(self) -> dict[str, int]:
        """Task states for the "out right now" strip, from the same view as the board."""
        owner_states = list(self._db.reg.owner_states)
        rows = self._all("SELECT CASE WHEN state = ANY(%s) THEN %s ELSE state END AS state, count(*) AS n"
                         " FROM agent_task_dash WHERE state IN ('in progress', 'problem') OR state = ANY(%s)"
                         " GROUP BY 1", (owner_states, OWNER_STATE, owner_states))
        found = {r["state"]: r["n"] for r in rows}
        return {"prog": found.get("in progress", 0), "prob": found.get("problem", 0),
                "needs": found.get(OWNER_STATE, 0)}
