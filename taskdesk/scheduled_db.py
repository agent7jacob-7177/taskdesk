"""Reads for the Scheduled page (task 1517, docs/SCHEDULED.md): planned starts and due dates on tasks, and the mirror
of scheduled jobs (agent_schedules, agent_schedule_hosts). Read only; the collector writes them via schedule_sync().
Reuses the Database pool."""
import datetime as dt

from taskdesk.db import Database

JOB_COLUMNS = ("id, host, source, scope, job_key, name, schedule, kind, one_shot, enabled, state, next_run_at, "
               "last_run_at, last_status, last_error, failure_streak, skills, deliver, timezone, task_ids, "
               "first_seen_at, seen_at, changed_at, removed_at")


class ScheduledStore:
    def __init__(self, db: Database):
        self._db = db

    def planned_starts(self, before: dt.datetime) -> list[dict]:
        """Tasks waiting for their planned start (hold / scheduled) that starts before *before*."""
        return self._db._all(
            "SELECT id, title, assignee, start_after FROM agent_tasks"
            " WHERE status = 'hold' AND hold_reason = 'scheduled' AND start_after < %s ORDER BY start_after, id",
            (before,))

    def due(self, before: dt.datetime) -> list[dict]:
        """Open tasks (not done, not cancelled) due before *before*, overdue ones included."""
        return self._db._all(
            "SELECT id, title, assignee, due_at FROM agent_tasks"
            " WHERE due_at < %s AND status NOT IN ('done', 'cancelled') ORDER BY due_at, id", (before,))

    def lane_copies(self, ids: list[int]) -> dict[int, int]:
        return self._db.lane_copies(ids)

    def jobs(self, removed: bool = False) -> list[dict]:
        where = "" if removed else " WHERE removed_at IS NULL"
        return self._db._all(f"SELECT {JOB_COLUMNS} FROM agent_schedules{where}"  # noqa: S608 constants only
                             " ORDER BY host, source, scope, name, id")

    def hosts(self) -> list[dict]:
        return self._db._all("SELECT host, source, checked_at, ok_at, ok, error, jobs FROM agent_schedule_hosts"
                             " ORDER BY host, source")

    def job(self, job_id: int) -> dict | None:
        rows = self._db._all(f"SELECT {JOB_COLUMNS}, prompt, script, detail FROM agent_schedules WHERE id = %s",  # noqa: S608
                             (job_id,))
        return rows[0] if rows else None

    def tasks(self, ids: list[int]) -> list[dict]:
        """Number, title and display state of the given tasks (unknown numbers are left out)."""
        if not ids:
            return []
        return self._db._all("SELECT id, title, state FROM agent_task_dash WHERE id = ANY(%s) ORDER BY id", (ids,))

    def jobs_for_task(self, task_id: int) -> list[dict]:
        """Jobs (not removed) whose task_ids contain the task, soonest next run first."""
        return self._db._all(
            "SELECT id, name, host, source, next_run_at, enabled FROM agent_schedules"
            " WHERE %s = ANY(task_ids) AND removed_at IS NULL ORDER BY next_run_at NULLS LAST, id", (task_id,))
