"""Data layer: connection pool, read queries and write wrappers (docs/ARCHITECTURE.md, "Data layer").

Reads come from agent_task_dash (joined to agent_tasks for the columns the view lacks). Writes go
through the task_* SQL functions with actor ``Database.actor`` (``settings.actor``, else the owner's key from the
entity registry). Names are unqualified: every pooled connection has search_path set to ``settings.schema``.

The owner's state (docs/ENTITIES.md c): agent_task_dash.state is 'needs owner' after 031_entity_switch.sql and
'needs <owner key>' before it. Every row read here carries ``OWNER_STATE`` for both, and the board key "needs"
filters on both, so the pages look the same either side of the switch.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from taskdesk import registry
from taskdesk.config import Settings
from taskdesk.pg import inline_service
from taskdesk.registry import OWNER_STATE, Registry, RegistryCache

# Board key -> value of agent_task_dash.state.
BOARD_STATES = {
    "needs": OWNER_STATE,
    "todo": "todo",
    "prog": "in progress",
    "hold": "waiting",
    "prob": "problem",
    "done": "done",
}

# Events that count as "worked on" for the Graph tab (state changes; not heartbeats or comments).
# Tasks the main agent handed to a lane (agent_flow_events, code7 sql/018) in the last N days. The list's
# handoff filter (/list?handoff=<lane>&week=7).
HANDOFF_TASKS = ("SELECT task_id FROM agent_flow_events WHERE dir = 'out' AND lane = %s AND task_id IS NOT NULL"
                 " AND at >= now() - make_interval(days => %s)")

FLOW_EVENT_KINDS = ("created", "held", "released", "started", "claimed", "running", "done", "cancelled",
                    "failed", "requeued", "retried", "blocked")

SORT_KEYS = ("id", "title", "project", "phase", "assignee", "state", "priority", "updated_at", "created_at")
DEFAULT_SORT = "-updated_at"

# task_plan arguments a caller of create() may set, with the SQL type of each.
CREATE_ARGS = {
    "assignee": "text",
    "title": "text",
    "brief": "text",
    "project": "text",
    "phase": "text",
    "kind": "text",
    "labels": "text[]",
    "size": "text",
    "parent_id": "bigint",
    "depends_on": "bigint[]",
    "hold": "boolean",
    "workdir": "text",
    "github_ref": "text",
    "priority": "int",
    "max_attempts": "int",
    "model": "text",  # suggested model and thinking level (task 2177)
    "thinking": "text",
}

_ROW_SELECT = sql.SQL(
    "SELECT d.id, d.title, d.project, d.project_name, d.phase, d.kind, d.assignee, d.state, d.status,"
    " d.hold_reason, t.labels, t.size, d.priority, d.worker, d.cost_usd, d.waiting_on, d.updated_at,"
    " d.started_at, d.status IN ('claimed', 'running') AS locked, t.start_after, t.due_at,"
    " d.attachments, d.attachments_review"
    " FROM agent_task_dash d JOIN agent_tasks t ON t.id = d.id"
)

# Finance, Efficiency drill-downs (task 2507). One task per row of the group it counts in: the rules of the views
# worker_efficiency (050, 062) and time_results (050), which only give the numbers. tests/test_finance_efficiency.py
# checks every group's list against the view.
EFFICIENCY_GROUP = re.compile(r"([a-z][a-z0-9_-]*)\.(XS|S|M|L|XL)\.(work|review)")
_EFFICIENCY_TASKS = (
    "SELECT x.id FROM (SELECT r.task_id, r.size, r.review,"
    " (array_agg(r.model ORDER BY r.started_at, r.run_id))[1] AS model"
    " FROM task_run_times r WHERE r.counts GROUP BY r.task_id, r.size, r.review) k"
    " JOIN agent_tasks x ON x.id = k.task_id AND x.status IN ('done', 'failed', 'blocked')"
    " WHERE k.model = %s AND k.size = %s AND k.review = %s"
    " AND NOT EXISTS (SELECT 1 FROM agent_tasks o WHERE (o.id = x.id"
    " OR (NOT k.review AND o.id = x.parent_id AND o.kind <> 'epic')) AND o.outcome = 'replaced')"
)
_ACCEPTED = (
    " AND x.status = 'done' AND NOT EXISTS (SELECT 1"
    " FROM unnest(ARRAY[x.id, CASE WHEN NOT k.review THEN x.parent_id END]) AS s(id)"
    " WHERE EXISTS (SELECT 1 FROM agent_task_events e WHERE e.task_id = s.id"
    " AND e.kind IN ('failed', 'blocked', 'retried', 'reopened'))"
    " OR EXISTS (SELECT 1 FROM agent_task_runs a WHERE a.task_id = s.id AND (a.rework OR a.result = 'crashed'))"
    " OR EXISTS (SELECT 1 FROM agent_tasks c WHERE c.parent_id = s.id"
    r" AND c.result ~* '\mVERDICT\s*:?\s*CHANGES\M')"
    " OR EXISTS (SELECT 1 FROM agent_tasks o WHERE o.id = s.id AND o.outcome = 'rejected'"
    " AND (o.id = x.id OR o.kind <> 'epic')))"
)
_CLOSE = "r.first_run_minutes BETWEEN r.{0}typical_minutes / 2 AND r.{0}typical_minutes * 2"
# pred_part -> condition on time_results. "changed*" are the tasks whose prediction was changed, by the changed values.
PREDICTED_PARTS = {
    "all": "true",
    "within": "r.first_run_minutes <= r.limit_minutes",
    "close": _CLOSE.format(""),
    "changed": "r.adjustment_id IS NOT NULL",
    "changed_within": "r.adjustment_id IS NOT NULL AND r.first_run_minutes <= r.adjusted_limit_minutes",
    "changed_close": "r.adjustment_id IS NOT NULL AND " + _CLOSE.format("adjusted_"),
}

BOARD_DONE_DAYS = 7  # the board's Done strip and the Projects tile
_ID_QUERY = re.compile(r"#?([0-9]{1,18})")


@dataclass
class Filters:
    project: str | None = None
    phase: str | None = None
    assignee: str | None = None
    kind: str | None = None
    state: str | None = None  # a board key, or a value of agent_task_dash.state (e.g. "cancelled")
    q: str | None = None
    week: int | None = None  # worked on in the last N days: created, or a state change (Graph tab click-through)
    origin: str | None = None  # with week: "new" (created in the window) or "carried" (created before it)
    quiet: bool = False  # board only: just the quiet tasks (task 1016)
    due: str | None = None  # "overdue" (open, due_at passed) or "7d" (open, due within 7 days); task 1518
    hold: str | None = None  # "manual", "deps", or "scheduled": status 'hold' with this hold_reason (task 2725)
    done_days: int | None = None  # done, last changed within N days: the board's "Done, 7 days" (task 2725)
    scheduled: bool = False  # waiting for its planned start: status 'hold', hold_reason 'scheduled'
    queued: bool = False  # raw status 'queued' (the board's lanes strip, task 1470)
    done_on: date | None = None  # finished on this Eastern day (Calendar, task 1564)
    handoff: str | None = None  # Graph "<main agent> week": tasks the main agent handed to this lane in `week` days
    # Finance drill-downs (task 1592): each one is a clause on fin_task_facts.
    lane: str | None = None  # the lane the row ran in (f.lane)
    likely: str | None = None  # the lane it would likely run in (f.likely_lane)
    size: str | None = None  # XS, S, M, L or XL
    costed: bool = False  # a recorded cost above $0
    routable: bool = False  # open, sized, not main work
    done_month: str | None = None  # YYYY-MM: finished in this Eastern month, by done time
    # Finance Risk drill-downs (task 1594): all clauses on fin_task_facts.
    timed: bool = False  # has hours to done: a done time later than its first start time
    has_cost: bool = False  # cost_usd recorded (0 counts; unlike costed, which is above $0)
    done_after: date | None = None  # done at or after midnight Eastern of this date
    done_before: date | None = None  # done before midnight Eastern of this date
    done_since: datetime | None = None  # done at or after this timestamp (Usage "Where the week went", task 2717)
    # Finance Efficiency drill-downs (task 2507).
    efficiency: str | None = None  # "<model>.<size>.<work|review>": the tasks of one worker_efficiency group
    accepted: bool = False  # with efficiency: only those accepted the first time
    predicted: str | None = None  # "work" or "review": finished tasks that had a prediction (time_results)
    pred_part: str | None = None  # with predicted: a key of PREDICTED_PARTS


def project_keys(value: str | None) -> list[str]:
    """A project filter value: one key, or several joined with commas."""
    return [key for key in (part.strip() for part in (value or "").split(",")) if key]


def _eastern():
    from taskdesk.views.flow import local_tz  # views import this module, so not at the top

    return local_tz()


def eastern_month_bounds(month: str) -> tuple[datetime, datetime]:
    """[start, end) of the Eastern calendar month 'YYYY-MM' as aware datetimes. Raises ValueError on a bad value."""
    from taskdesk.views.flow import local_tz  # views import this module, so not at the top

    year, mon = (int(part) for part in month.split("-"))
    tz = local_tz()
    end = (year + 1, 1) if mon == 12 else (year, mon + 1)
    return datetime(year, mon, 1, tzinfo=tz), datetime(*end, 1, tzinfo=tz)


def _done_within(days: int) -> sql.Composable:
    """The one rule for "done in the last N days": the board, Projects and the list they open count the same."""
    return sql.SQL("(d.state = 'done' AND d.updated_at >= now() - make_interval(days => {}))").format(sql.Literal(days))


def _where(filters: Filters, extra: tuple[sql.Composable, ...] = (),
           owner_states: tuple[str, ...] = (OWNER_STATE,)) -> tuple[sql.Composable, list]:
    """WHERE clause over the _ROW_SELECT aliases, and its parameters. Empty strings mean no filter.
    owner_states: the state values that mean "needs the owner" (Registry.owner_states)."""
    clauses: list[sql.Composable] = list(extra)
    params: list = []
    keys = project_keys(filters.project)
    none = "none" in keys
    if len(keys) == 1 and none:
        clauses.append(sql.SQL("d.project = '(none)'"))
    elif keys:
        # project=none selects rows without a project; combined with other keys it ORs the conditions.
        parts: list[sql.Composable] = []
        if none:
            parts.append(sql.SQL("d.project = '(none)'"))
        if len(keys) == 1:
            parts.append(sql.SQL("d.project = %s"))
            params.append(keys[0])
        else:
            parts.append(sql.SQL("d.project = ANY(%s)"))
            params.append([k for k in keys if k != "none"])
        clauses.append(sql.SQL("({})").format(sql.SQL(" OR ").join(parts)))
    for column in ("phase", "assignee", "kind"):
        value = getattr(filters, column)
        if value:
            clauses.append(sql.SQL("{} = %s").format(sql.Identifier("d", column)))
            params.append(value)
    if filters.handoff:
        # Graph "<main agent> week" click-through: the hand-off window replaces the generic week rule.
        clauses.append(sql.SQL("d.id IN (" + HANDOFF_TASKS + ")"))
        params += [filters.handoff, filters.week or 7]
    elif filters.week:
        # Worked on in the last N days: created in the window, or a state change in it.
        clauses.append(sql.SQL(
            "(t.created_at >= now() - make_interval(days => %s) OR EXISTS (SELECT 1 FROM agent_task_events e"
            " WHERE e.task_id = d.id AND e.at >= now() - make_interval(days => %s) AND e.kind = ANY(%s)))"))
        params += [filters.week, filters.week, list(FLOW_EVENT_KINDS)]
        if filters.origin in ("new", "carried"):
            op = ">=" if filters.origin == "new" else "<"
            clauses.append(sql.SQL(f"t.created_at {op} now() - make_interval(days => %s)"))
            params.append(filters.week)
    if filters.due == "overdue":
        clauses.append(sql.SQL("(t.status NOT IN ('done', 'cancelled') AND t.due_at < now())"))
    elif filters.due == "7d":
        clauses.append(sql.SQL("(t.status NOT IN ('done', 'cancelled') AND t.due_at >= now()"
                               " AND t.due_at <= now() + interval '7 days')"))
    if filters.scheduled:
        clauses.append(sql.SQL("(t.status = 'hold' AND t.hold_reason = 'scheduled')"))
    if filters.hold in ("manual", "deps", "scheduled"):
        clauses.append(sql.SQL("(t.status = 'hold' AND t.hold_reason = %s)"))
        params.append(filters.hold)
    if filters.done_days:
        clauses.append(_done_within(filters.done_days))
    if filters.queued:
        clauses.append(sql.SQL("t.status = 'queued'"))
    if filters.done_on:
        # Same rule as calendar_done_daily (SQL 026): latest 'done' event on that Eastern day, row still done.
        clauses.append(sql.SQL(
            "(t.status = 'done' AND (SELECT (max(e.at) AT TIME ZONE 'America/New_York')::date"
            " FROM agent_task_events e WHERE e.task_id = d.id AND e.kind = 'done') = %s)"))
        params.append(filters.done_on)
    group = EFFICIENCY_GROUP.fullmatch(filters.efficiency or "")
    if group:
        query = _EFFICIENCY_TASKS + (_ACCEPTED if filters.accepted else "")
        clauses.append(sql.SQL("d.id IN (" + query + ")"))
        params += [group[1], group[2], group[3] == "review"]
    if filters.predicted in ("work", "review"):
        part = PREDICTED_PARTS.get(filters.pred_part or "all", PREDICTED_PARTS["all"])
        clauses.append(sql.SQL("d.id IN (SELECT r.task_id FROM time_results r WHERE r.limit_minutes IS NOT NULL"
                               " AND r.review = %s AND {})").format(sql.SQL(part)))
        params.append(filters.predicted == "review")
    facts: list[sql.Composable] = []
    for column, value in (("lane", filters.lane), ("likely_lane", filters.likely), ("size", filters.size)):
        if value:
            facts.append(sql.SQL("{} = %s").format(sql.Identifier("f", column)))
            params.append(value)
    if filters.costed:
        facts.append(sql.SQL("f.cost_usd > 0"))
    if filters.routable:
        facts.append(sql.SQL("f.routable"))
    if filters.done_month:
        start, end = eastern_month_bounds(filters.done_month)
        facts.append(sql.SQL("f.done_at >= %s AND f.done_at < %s"))
        params += [start, end]
    if filters.timed:
        facts.append(sql.SQL("f.done_at > f.first_start_at"))
    if filters.has_cost:
        facts.append(sql.SQL("f.cost_usd IS NOT NULL"))
    for value, op in ((filters.done_after, ">="), (filters.done_before, "<")):
        if value:
            facts.append(sql.SQL(f"f.done_at {op} %s"))
            params.append(datetime.combine(value, time(), tzinfo=_eastern()))
    if filters.done_since:
        facts.append(sql.SQL("f.done_at >= %s"))
        params.append(filters.done_since)
    if facts:
        clauses.append(sql.SQL("d.id IN (SELECT f.id FROM fin_task_facts f WHERE {})")
                       .format(sql.SQL(" AND ").join(facts)))
    if filters.state:
        state = BOARD_STATES.get(filters.state, filters.state)
        if state == OWNER_STATE:
            clauses.append(sql.SQL("d.state = ANY(%s)"))
            params.append(list(owner_states))
        else:
            clauses.append(sql.SQL("d.state = %s"))
            params.append(state)
    # Postgres text cannot hold NUL, so drop it instead of failing the query.
    q = (filters.q or "").replace("\x00", "").strip()
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        match = [sql.SQL("d.title ILIKE %s")]
        params.append(f"%{escaped}%")
        by_id = _ID_QUERY.fullmatch(q)
        if by_id:
            match.append(sql.SQL("d.id = %s"))
            params.append(int(by_id.group(1)))
        clauses.append(sql.SQL("({})").format(sql.SQL(" OR ").join(match)))
    if not clauses:
        return sql.SQL(""), params
    return sql.SQL(" WHERE {}").format(sql.SQL(" AND ").join(clauses)), params


def _order_by(sort: str) -> sql.Composable:
    if sort.removeprefix("-") not in SORT_KEYS:
        sort = DEFAULT_SORT
    column = sort.removeprefix("-")
    direction = sql.SQL("DESC" if sort.startswith("-") else "ASC")
    return sql.SQL(" ORDER BY {} {} NULLS LAST, d.id {}").format(sql.Identifier("d", column), direction, direction)


class BoardData(dict):
    """Board card columns (needs, todo, prog, prob) plus counts for On hold and Done (7 days)."""

    def __init__(self, columns: dict[str, list[dict]], hold_counts: dict[str, int], done_count: int):
        super().__init__(columns)
        self.hold_counts = hold_counts
        self.done_count = done_count


# The prediction of an unfinished task t (its suggested model, else the newest) with the change that applies now, by
# the rules of the view time_results. Add "WHERE t.id ..."; the Live flow page reads many tasks at once.
PREDICTION_QUERY = (
    "SELECT t.id AS task_id, p.typical_minutes, p.limit_minutes, p.similar_tasks,"
    " v.typical AS adjusted_typical_minutes,"
    " CASE WHEN j.limit_minutes IS NOT NULL THEN greatest(j.limit_minutes, v.typical)"
    "      WHEN p.limit_minutes IS NOT NULL"
    "      THEN greatest(p.limit_minutes * coalesce(j.factor, 1), v.typical) END AS adjusted_limit_minutes,"
    " NULL::numeric AS real_minutes, j.id AS adjustment_id, m.label AS model,"
    " j.made_by AS adjusted_by, j.reason AS adjustment_reason"
    " FROM agent_tasks t"
    " CROSS JOIN LATERAL (SELECT (t.title ~* '^\\s*review\\y'"
    "   OR coalesce('review' = ANY (t.labels), false)) AS review) w"
    " LEFT JOIN LATERAL (SELECT * FROM task_time_predictions q WHERE q.task_id = t.id"
    "   ORDER BY (q.model = t.suggested_model) DESC NULLS LAST, q.predicted_at DESC, q.model LIMIT 1) p"
    " ON true"
    " LEFT JOIN agent_models m ON m.key = p.model"
    " LEFT JOIN LATERAL (SELECT a.* FROM time_adjustments a"
    "   WHERE (a.task_id = t.id OR (a.task_id = t.parent_id AND NOT w.review)"
    "          OR (a.task_id IS NULL AND a.model = p.model AND a.size = t.size AND a.review = w.review))"
    "     AND a.from_at <= now() AND (a.until_at IS NULL OR a.until_at > now())"
    "   ORDER BY CASE WHEN a.task_id = t.id THEN 0 WHEN a.task_id IS NOT NULL THEN 1 ELSE 2 END,"
    "            a.made_at DESC, a.id DESC LIMIT 1) j ON true"
    " CROSS JOIN LATERAL (SELECT coalesce(j.typical_minutes, p.typical_minutes * coalesce(j.factor, 1))"
    "   AS typical) v"
)


class Database:
    def __init__(self, settings: Settings):
        self.settings = settings
        # The entity registry, read through this pool and kept for 60 s (registry.RegistryCache).
        self.registry_cache = RegistryCache(lambda: self._read(registry.load))
        self.pool = ConnectionPool(
            inline_service(settings.dsn),
            min_size=1,
            max_size=4,
            kwargs={"autocommit": True, "row_factory": dict_row},
            configure=self._configure,
            check=ConnectionPool.check_connection,
            open=True,
        )

    def _configure(self, conn: psycopg.Connection) -> None:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.settings.schema)))
        conn.execute("SET statement_timeout = '10s'")
        # Short queries over views with high planner estimates otherwise trigger ~700 ms of JIT compilation.
        conn.execute("SET jit = off")

    def close(self) -> None:
        self.pool.close()

    def _read(self, work: Callable[[psycopg.Connection], Any]) -> Any:
        """Run a read-only callable, once more if the connection failed (restart, failover).

        Writes never come through here: a lost reply does not say whether the write happened.
        """
        try:
            with self.pool.connection() as conn:
                return work(conn)
        except psycopg.OperationalError:
            with self.pool.connection() as conn:
                return work(conn)

    def _all(self, query, params=()) -> list[dict]:
        return self._owner_state(self._read(lambda conn: conn.execute(query, params).fetchall()))

    def lane_status(self) -> list[dict]:
        """One row per agent of the registry, in its order, for the board's lanes strip (task 1470).

        agent, label; inbox_at (last inbox heartbeat) and power (of its host), each None when not recorded;
        task_id and task_title (the newest claimed or running task) and run_heartbeat_at (newest heartbeat of
        those); queued (rows of kind task); claimed_at (newest claim on its rows); pause_reason and pause_actor
        (active pause; None without one)."""
        return self._all(
            "SELECT a.key AS agent, a.label, b.at AS inbox_at, h.power, r.id AS task_id, r.title AS task_title,"
            " r.run_heartbeat_at,"
            " (SELECT count(*) FROM agent_tasks q WHERE q.assignee = a.key AND q.status = 'queued'"
            " AND q.kind = 'task') AS queued,"
            # Walks the (kind, at) index from the newest claim and stops at the lane's first one.
            " (SELECT e.at FROM agent_task_events e JOIN agent_tasks t ON t.id = e.task_id"
            " WHERE e.kind = 'claimed' AND t.assignee = a.key ORDER BY e.at DESC LIMIT 1) AS claimed_at,"
            " p.paused_until, p.reason AS pause_reason, p.actor AS pause_actor"
            " FROM entity_agents a"
            " LEFT JOIN agent_heartbeats b ON b.agent = a.key AND b.component = 'inbox'"
            " LEFT JOIN entity_hosts h ON h.key = coalesce(a.host_key, a.key)"
            " LEFT JOIN LATERAL (SELECT t.id, t.title, max(t.heartbeat_at) OVER () AS run_heartbeat_at"
            " FROM agent_tasks t WHERE t.assignee = a.key AND t.status IN ('claimed', 'running')"
            " ORDER BY t.started_at DESC NULLS LAST, t.id DESC LIMIT 1) r ON true"
            " LEFT JOIN agent_lane_pause p ON p.agent = a.key"
            " AND (p.paused_until IS NULL OR p.paused_until > now())"
            " WHERE a.kind = 'agent' ORDER BY a.sort, a.key")

    # -- entity registry -----------------------------------------------------------------------

    @property
    def reg(self) -> Registry:
        """The entity registry (reloaded after its TTL; empty when it cannot be read)."""
        return self.registry_cache.get()

    @property
    def actor(self) -> str:
        """Actor for writes from the UI: TASKDESK_ACTOR, else the owner's key, else 'owner'."""
        return self.settings.actor or self.reg.owner_key or "owner"

    @property
    def dispatchers(self) -> tuple[str, ...]:
        """Assignees with a dispatcher: TASKDESK_DISPATCHERS, else the registry's agents with dispatches."""
        if self.settings.dispatchers is not None:
            return self.settings.dispatchers
        return self.reg.dispatchers

    def _where(self, filters: Filters, extra: tuple[sql.Composable, ...] = ()) -> tuple[sql.Composable, list]:
        return _where(filters, extra, self.reg.owner_states)

    def _owner_state(self, rows: list[dict]) -> list[dict]:
        """Rows with the owner's state as OWNER_STATE, whichever value the view holds."""
        states = self.reg.owner_states
        for row in rows:
            if row.get("state") in states:
                row["state"] = OWNER_STATE
        return rows

    def ping(self) -> bool:
        return self._all("SELECT 1 AS ok")[0]["ok"] == 1

    # -- reads ---------------------------------------------------------------------------------

    def board(self, filters: Filters) -> "BoardData":
        cards_where, cards_params = self._where(filters, (
            sql.SQL("d.state NOT IN ('done', 'cancelled', 'waiting')"),
        ))
        # Task 1016: idle_hours is set (whole hours) only for a quiet task, an interactive one in progress
        # (no lease) with no activity for longer than the threshold; None for every other row.
        cards_query = sql.SQL(
            "SELECT r.*, i.idle_hours FROM ({}{}) r LEFT JOIN LATERAL ("
            "SELECT CASE WHEN a.last < now() - make_interval(secs => %s)"
            " THEN floor(extract(epoch FROM now() - a.last) / 3600)::int END AS idle_hours"
            " FROM (SELECT greatest(q.started_at, (SELECT max(e.at) FROM agent_task_events e WHERE e.task_id = q.id))"
            " AS last FROM agent_tasks q WHERE q.id = r.id AND ((q.status = 'running' AND q.lease_until IS NULL)"
            " OR (q.status = 'queued' AND q.started_at IS NOT NULL))) a) i ON true{}"
            " ORDER BY r.priority DESC, r.updated_at DESC, r.id DESC"
        ).format(_ROW_SELECT, cards_where, sql.SQL(" WHERE i.idle_hours IS NOT NULL" if filters.quiet else ""))
        cards_params = [*cards_params, self.settings.quiet_hours * 3600]

        counts_where, counts_params = self._where(filters, (
            sql.SQL("(d.state = 'waiting' OR {})").format(_done_within(BOARD_DONE_DAYS)),
        ))
        counts_query = sql.SQL(
            "SELECT"
            " count(*) FILTER (WHERE d.state = 'done') AS done,"
            " count(*) FILTER (WHERE d.state = 'waiting') AS hold,"
            " count(*) FILTER (WHERE t.status = 'hold' AND t.hold_reason = 'manual') AS hold_manual,"
            " count(*) FILTER (WHERE t.status = 'hold' AND t.hold_reason = 'deps') AS hold_deps,"
            " count(*) FILTER (WHERE t.status = 'hold' AND t.hold_reason = 'scheduled') AS hold_scheduled"
            " FROM agent_task_dash d JOIN agent_tasks t ON t.id = d.id{}"
        ).format(counts_where)

        def work(conn):
            rows = self._owner_state(conn.execute(cards_query, cards_params).fetchall())
            if filters.quiet:
                counts_row = {"done": 0, "hold": 0, "hold_manual": 0, "hold_deps": 0, "hold_scheduled": 0}
            else:
                counts_row = conn.execute(counts_query, counts_params).fetchone()
            return rows, counts_row

        rows, counts_row = self._read(work)
        card_keys = ("needs", "todo", "prog", "prob")
        columns: dict[str, list[dict]] = {key: [] for key in card_keys}
        state_to_key = {BOARD_STATES[k]: k for k in card_keys}
        for row in rows:
            key = state_to_key.get(row["state"])
            if key is not None:
                columns[key].append(row)
        hold_counts = {
            "total": int(counts_row["hold"]),
            "manual": int(counts_row["hold_manual"]),
            "deps": int(counts_row["hold_deps"]),
            "scheduled": int(counts_row["hold_scheduled"]),
        }
        return BoardData(columns, hold_counts, int(counts_row["done"]))

    def questions(self, project: str | None = None) -> list[dict]:
        """Open agent questions (SQL 014: agent_notes kind 'ask', state 'question'), oldest first, for the
        Needs you column. Each: id, project, project_name, task_id, task_title, question, created_by, created_at.
        A task question belongs to the task's project, so ``project`` filters both kinds."""
        return self._all(
            "SELECT n.id, n.project, p.name AS project_name, n.task_id, t.title AS task_title,"
            " coalesce(n.question, n.body) AS question, n.created_by, n.created_at"
            " FROM agent_notes n LEFT JOIN agent_projects p ON p.key = n.project"
            " LEFT JOIN agent_tasks t ON t.id = n.task_id"
            " WHERE n.kind = 'ask' AND n.state = 'question' AND (%s::text IS NULL OR n.project = %s)"
            " ORDER BY n.created_at, n.id", (project or None, project or None))

    def lane_copies(self, ids: list[int]) -> dict[int, int]:
        """Copy -> its main task, for those of *ids* that are a lane's copy of an open task (the rule of
        ``live._folds``): a page that shows both shows one piece of work twice."""
        if not ids:
            return {}
        return {r["id"]: r["parent_id"] for r in self._all(
            "SELECT t.id, t.parent_id FROM agent_tasks t JOIN agent_tasks p ON p.id = t.parent_id"
            " JOIN entity_agents a ON a.key = t.assignee AND (a.kind = 'agent' OR a.dispatches)"
            " WHERE t.id = ANY(%s) AND t.kind = 'task' AND p.kind = 'task' AND p.size IS DISTINCT FROM 'XL'"
            " AND t.assignee <> p.assignee AND p.status NOT IN ('done', 'cancelled')", (ids,))}

    def needs_count(self) -> int:
        """Everything in Needs you, unfiltered: tasks waiting on the owner plus open agent questions (nav badge)."""
        return self._all(
            "SELECT (SELECT count(*) FROM agent_task_dash WHERE state = ANY(%s))"
            " + (SELECT count(*) FROM agent_notes WHERE kind = 'ask' AND state = 'question') AS n",
            (list(self.reg.owner_states),))[0]["n"]

    def done_count(self, days: int = BOARD_DONE_DAYS) -> int:
        """Done tasks in the last *days*, using the same _where rule as board()."""
        where, params = self._where(Filters(done_days=days))
        query = sql.SQL("SELECT count(*) AS n FROM agent_task_dash d{}").format(where)
        return self._all(query, params)[0]["n"]

    def counts(self, filters: Filters) -> dict[str, int]:
        """Totals for the list tabs: ``filters.state`` is ignored and done is not limited by age."""
        where, params = self._where(replace(filters, state=None))
        query = sql.SQL("SELECT state, count(*) AS n FROM ({}{}) AS r GROUP BY state").format(_ROW_SELECT, where)
        found: dict[str, int] = {}
        for row in self._all(query, params):
            found[row["state"]] = found.get(row["state"], 0) + row["n"]
        counts = {key: found.get(state, 0) for key, state in BOARD_STATES.items()}
        counts["cancelled"] = found.get("cancelled", 0)
        counts["all"] = sum(found.values())
        return counts

    def date_counts(self, filters: Filters) -> dict[str, int]:
        """Counts for the list's date chips (task 1518): the current filters, any state tab, with each chip applied."""
        base = replace(filters, state=None, due=None, scheduled=False)
        out = {}
        for key, chip in (("overdue", replace(base, due="overdue")), ("7d", replace(base, due="7d")),
                          ("scheduled", replace(base, scheduled=True))):
            where, params = self._where(chip)
            query = sql.SQL("SELECT count(*) AS n FROM ({}{}) AS r").format(_ROW_SELECT, where)
            out[key] = self._all(query, params)[0]["n"]
        return out

    def tasks(self, filters: Filters, sort: str = DEFAULT_SORT, limit: int = 200, offset: int = 0) -> list[dict]:
        where, params = self._where(filters)
        query = _ROW_SELECT + where + _order_by(sort) + sql.SQL(" LIMIT %s OFFSET %s")
        return self._all(query, [*params, limit, offset])

    def task(self, task_id: int) -> dict | None:
        def work(conn):
            row = conn.execute(
                "SELECT t.*, d.project_name, d.state, d.worker AS shown_worker, d.started_at AS shown_started_at,"
                " d.waiting_on, t.status IN ('claimed', 'running') AS locked,"
                " (SELECT count(*) FROM agent_task_attachments a WHERE a.task_id = t.id) AS attachment_rows,"
                " d.attachments, d.attachments_review"
                " FROM agent_tasks t JOIN agent_task_dash d ON d.id = t.id WHERE t.id = %s",
                (task_id,)).fetchone()
            if row is None:
                return None
            self._owner_state([row])
            # project stays the stored value (None, not "(none)") so an edit form round-trips.
            row["worker"] = row.pop("shown_worker")
            row["started_at"] = row.pop("shown_started_at")
            row["updated_at"] = row["updated_at"].isoformat()
            row["waits_on"] = conn.execute(
                "SELECT d.id, d.title, d.state FROM agent_task_deps x JOIN agent_task_dash d ON d.id = x.depends_on"
                " WHERE x.task_id = %s ORDER BY d.id", (task_id,)).fetchall()
            row["blocks"] = conn.execute(
                "SELECT d.id, d.title, d.state FROM agent_task_deps x JOIN agent_task_dash d ON d.id = x.task_id"
                " WHERE x.depends_on = %s ORDER BY d.id", (task_id,)).fetchall()
            row["parent"] = conn.execute(
                "SELECT id, title, kind FROM agent_tasks WHERE id = %s", (row["parent_id"],)).fetchone()
            row["children"] = conn.execute(
                "SELECT d.id, d.title, d.state FROM agent_tasks t JOIN agent_task_dash d ON d.id = t.id"
                " WHERE t.parent_id = %s ORDER BY d.id", (task_id,)).fetchall()
            for key in ("waits_on", "blocks", "children"):
                self._owner_state(row[key])
            row["events"] = conn.execute(
                "SELECT at, actor, kind, detail FROM agent_task_events WHERE task_id = %s"
                " ORDER BY at DESC, id DESC LIMIT 100", (task_id,)).fetchall()
            return row

        return self._read(work)

    def wall_show(self) -> str | None:
        """What /wall shows (migration 051), or None when nothing was chosen."""
        row = self._read(lambda conn: conn.execute(
            "SELECT value FROM entity_settings WHERE key = 'wall_show'").fetchone())
        return row["value"] if row else None

    def wall_show_set(self, show: str) -> None:
        with self.pool.connection() as conn:
            conn.execute("SELECT wall_show_set(%s, %s)", (self.actor, show))

    def task_time_prediction(self, task_id: int) -> dict | None:
        """Expected time of a task. Finished with a counted run: the view time_results, for the model that ran it.
        Otherwise the prediction for its suggested model with the change that applies now, by the same rules as the
        view; a change set on the task itself also counts without a prediction."""
        def work(conn):
            return conn.execute(
                "SELECT r.typical_minutes, r.limit_minutes, r.similar_tasks, r.adjusted_typical_minutes,"
                " r.adjusted_limit_minutes, r.real_minutes, r.adjustment_id, m.label AS model,"
                " j.made_by AS adjusted_by, j.reason AS adjustment_reason"
                " FROM time_results r LEFT JOIN time_adjustments j ON j.id = r.adjustment_id"
                " LEFT JOIN agent_models m ON m.key = r.model WHERE r.task_id = %s",
                (task_id,),
            ).fetchone() or conn.execute(PREDICTION_QUERY + " WHERE t.id = %s", (task_id,)).fetchone()
        return self._read(work)

    def task_exists(self, task_id: int) -> bool:
        return bool(self._all("SELECT 1 AS ok FROM agent_tasks WHERE id = %s", (task_id,)))

    def attachment_usage(self, task_id: int) -> dict:
        """Bytes of live file attachments on the task, and in the whole store (one count per distinct file)."""
        row = self._all(
            "SELECT (SELECT coalesce(sum(size_bytes), 0) FROM agent_task_attachments"
            "         WHERE task_id = %s AND kind = 'file' AND removed_at IS NULL)::bigint AS task_bytes,"
            "       (SELECT coalesce(sum(size_bytes), 0) FROM (SELECT DISTINCT ON (sha256) size_bytes"
            "          FROM agent_task_attachments WHERE kind = 'file' AND removed_at IS NULL) x)::bigint"
            "       AS store_bytes", (task_id,))[0]
        return {"task_bytes": int(row["task_bytes"]), "store_bytes": int(row["store_bytes"])}

    def task_attachments(self, task_id: int) -> list[dict]:
        """Every attachment row of the task for the panel: live ones newest first, then removed ones."""
        return self._all(
            "SELECT id, kind, title, name, media_type, size_bytes, sha256, ref, review, added_by, added_at,"
            " removed_at FROM agent_task_attachments WHERE task_id = %s"
            " ORDER BY (removed_at IS NOT NULL), added_at DESC, id DESC", (task_id,))

    def attachment(self, attachment_id: int) -> dict | None:
        rows = self._all("SELECT * FROM agent_task_attachments WHERE id = %s", (attachment_id,))
        return rows[0] if rows else None

    def projects(self) -> list[dict]:
        def work(conn):
            projects = conn.execute("SELECT key, name, repo FROM agent_projects ORDER BY name, key").fetchall()
            phases = conn.execute(
                "SELECT project, phase, total, done, in_progress, ready, on_hold, problem"
                " FROM agent_project_progress ORDER BY phase NULLS LAST").fetchall()
            by_key = {p["key"]: p | {"phases": []} for p in projects}
            for phase in phases:
                by_key[phase.pop("project")]["phases"].append(phase)
            return list(by_key.values())

        return self._read(work)

    def options(self) -> dict:
        """``{projects: [{key, name}], phases: {key: [phase]}, assignees: [str], labels: [str]}``."""
        def work(conn):
            projects = conn.execute("SELECT key, name FROM agent_projects ORDER BY name, key").fetchall()
            phases: dict[str, list[str]] = {p["key"]: [] for p in projects}
            for row in conn.execute(
                    "SELECT DISTINCT project, phase FROM agent_tasks"
                    " WHERE project IS NOT NULL AND phase IS NOT NULL ORDER BY project, phase"):
                phases[row["project"]].append(row["phase"])
            used = {row["assignee"] for row in conn.execute("SELECT DISTINCT assignee FROM agent_tasks")}
            labels = conn.execute("SELECT DISTINCT unnest(labels) AS label FROM agent_tasks ORDER BY 1").fetchall()
            return {
                "projects": projects,
                "phases": phases,
                # The actor and the dispatchers can be picked before they own any row.
                "assignees": sorted(used | {self.actor, *self.dispatchers}),
                "labels": [row["label"] for row in labels],
            }

        return self._read(work)

    def search_tasks(self, text: str, limit: int = 10) -> list[dict]:
        """Rows for the search box: exact #id first, then open tasks, then newest updated.

        Empty text returns the most recently updated tasks regardless of state.
        """
        q = (text or "").replace("\x00", "").strip()
        state_sql = sql.SQL(
            "CASE"
            " WHEN t.status = 'done' THEN 'done'"
            " WHEN t.status = 'cancelled' THEN 'cancelled'"
            " WHEN t.status IN ('failed', 'blocked') THEN 'problem'"
            " WHEN t.status IN ('claimed', 'running')"
            "   OR (t.status = 'queued' AND t.started_at IS NOT NULL) THEN 'in progress'"
            " WHEN t.status = 'queued' AND t.assignee = pe.key THEN 'needs owner'"
            " WHEN t.status = 'queued' AND t.kind = 'gate' THEN 'waiting'"
            " WHEN t.status = 'queued' THEN 'todo'"
            " ELSE 'waiting'"
            " END"
        )
        base = sql.SQL(
            "SELECT t.id, t.title, {} AS state, COALESCE(t.project, '(none)') AS project"
            " FROM agent_tasks t LEFT JOIN entity_people pe ON pe.role = 'owner'"
        ).format(state_sql)
        if not q:
            query = sql.SQL("{} ORDER BY t.updated_at DESC, t.id DESC LIMIT %s").format(base)
            return self._all(query, [limit])

        by_id = _ID_QUERY.fullmatch(q)
        if by_id:
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where = sql.SQL(" WHERE (t.title ILIKE %s OR t.id = %s)")
            params: list[Any] = [f"%{escaped}%", int(by_id.group(1))]
            exact_id: int | None = int(by_id.group(1))
        else:
            words = q.split()
            parts = []
            params = []
            for word in words:
                escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                parts.append(sql.SQL("t.title ILIKE %s"))
                params.append(f"%{escaped}%")
            where = sql.SQL(" WHERE {}").format(sql.SQL(" AND ").join(parts))
            exact_id = None

        query = sql.SQL(
            "{}{} ORDER BY (t.id = %s::bigint) DESC NULLS LAST,"
            " (t.status NOT IN ('done', 'cancelled')) DESC, t.updated_at DESC, t.id DESC LIMIT %s"
        ).format(base, where)
        return self._all(query, [*params, exact_id, limit])

    def release_preview(self, task_id: int) -> list[dict]:
        rows = self._all(
            "SELECT t.id, t.title, t.assignee, t.kind,"
            " ARRAY(SELECT y.depends_on FROM agent_task_deps y JOIN agent_tasks o ON o.id = y.depends_on"
            "        WHERE y.task_id = t.id AND y.depends_on <> x.depends_on AND o.status <> 'done'"
            "        ORDER BY y.depends_on) AS still_waiting_on"
            " FROM agent_task_deps x JOIN agent_tasks t ON t.id = x.task_id"
            " WHERE x.depends_on = %s AND t.status = 'hold' AND t.hold_reason = 'deps' ORDER BY t.id",
            (task_id,))
        for row in rows:
            row["will_release"] = not row["still_waiting_on"]
            row["dispatcher_starts"] = (
                row["will_release"] and row["kind"] == "task" and row["assignee"] in self.dispatchers)
        return rows

    # -- writes --------------------------------------------------------------------------------

    def _call(self, query, params) -> Any:
        """Run one SQL function that returns a single value aliased ``result``. Never retried."""
        with self.pool.connection() as conn:
            return conn.execute(query, params).fetchone()["result"]

    def attach_file(self, actor: str, task_id: int, title: str, name: str, media_type: str, size: int,
                    sha256: str, review: bool) -> int:
        """task_attach for a stored file (task 991). *actor* is the agent host the token belongs to."""
        return self._call(
            "SELECT task_attach(%s, %s, 'file', %s, %s, %s, %s, %s, NULL, %s) AS result",
            (actor, task_id, title, name, media_type, size, sha256, review))

    def create(self, fields: dict) -> int:
        unknown = set(fields) - set(CREATE_ARGS)
        if unknown:
            raise ValueError(f"unknown task fields: {', '.join(sorted(unknown))}")
        # None is left out so the function's own default applies.
        given = {name: value for name, value in fields.items() if value is not None}
        args = [sql.SQL("p_created_by => %s")]
        args += [sql.SQL("{} => %s::{}").format(sql.Identifier(f"p_{name}"), sql.SQL(CREATE_ARGS[name]))
                 for name in given]
        query = sql.SQL("SELECT task_plan({}) AS result").format(sql.SQL(", ").join(args))
        return self._call(query, [self.actor, *given.values()])

    def edit(self, task_id: int, changes: dict, expected_updated_at: str | None) -> str:
        return self._call("SELECT task_edit(%s, %s, %s, %s::timestamptz) AS result",
                          (task_id, self.actor, Jsonb(changes), expected_updated_at))

    def start(self, task_id: int) -> bool:
        return self._call("SELECT task_work_start(%s, %s) AS result", (task_id, self.actor))

    def stop(self, task_id: int) -> bool:
        return self._call("SELECT task_work_stop(%s, %s) AS result", (task_id, self.actor))

    def hold(self, task_id: int) -> bool:
        return self._call("SELECT task_hold(%s, %s) AS result", (task_id, self.actor))

    def release(self, task_id: int, force: bool = False) -> bool:
        return self._call("SELECT task_release(%s, %s, %s) AS result", (task_id, self.actor, force))

    def done(self, task_id: int, result: str, url: str | None, cost: float | None) -> bool:
        """Close a task. When the close is refused, the cost is rolled back too."""
        closed = False
        with self.pool.connection() as conn, conn.transaction():
            if cost is not None:
                conn.execute("SELECT task_cost(%s, %s, %s::numeric)", (task_id, self.actor, cost))
            closed = conn.execute("SELECT task_close(%s, %s, %s, %s) AS result",
                                  (task_id, self.actor, result, url)).fetchone()["result"]
            if not closed:
                raise psycopg.Rollback()
        return closed

    def cancel(self, task_id: int) -> bool:
        return self._call("SELECT task_cancel(%s, %s) AS result", (task_id, self.actor))

    def retry(self, task_id: int, note: str) -> bool:
        return self._call("SELECT task_retry(%s, %s, %s) AS result", (task_id, self.actor, note))

    def reopen(self, task_id: int, hold: bool = False) -> bool:
        return self._call("SELECT task_reopen(%s, %s, %s) AS result", (task_id, self.actor, hold))

    def dep_add(self, task_id: int, depends_on: int) -> str:
        return self._call("SELECT task_dep_add(%s, %s, %s) AS result", (task_id, self.actor, depends_on))

    def dep_remove(self, task_id: int, depends_on: int) -> bool:
        return self._call("SELECT task_dep_remove(%s, %s, %s) AS result", (task_id, self.actor, depends_on))
