"""Reads for the Calendar (task 1564, docs/CALENDAR.md): the SQL 026 functions and the job mirror. Read only.
Reuses the Database pool; same pattern as scheduled_db.py."""
import datetime as dt

from taskdesk.db import Database

JOB_COLUMNS = ("id, host, source, name, schedule, one_shot, enabled, next_run_at, last_run_at, last_status, "
               "failure_streak, task_ids, detail")


class CalendarStore:
    def __init__(self, db: Database):
        self._db = db

    def done_daily(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        """day (date, Eastern), lane, project, n, cost_usd for tasks finished in [start, end)."""
        return self._db._all("SELECT * FROM calendar_done_daily(%s, %s)", (start, end))

    def runs(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        """Task runs overlapping [start, end): id, title, lane, project, size, status, started_at, ended_at."""
        return self._db._all("SELECT * FROM calendar_runs(%s, %s)", (start, end))

    def dated(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        """Rows with a planned start or due date in [start, end), plus open rows that are overdue."""
        return self._db._all("SELECT * FROM calendar_dated(%s, %s)", (start, end))

    def lane_copies(self, ids: list[int]) -> dict[int, int]:
        return self._db.lane_copies(ids)

    def jobs(self) -> list[dict]:
        """Enabled jobs that are not removed, with the collector's detail (freq, occurrences, runs_per_day)."""
        return self._db._all(f"SELECT {JOB_COLUMNS} FROM agent_schedules"  # noqa: S608 constants only
                             " WHERE removed_at IS NULL AND enabled IS NOT FALSE ORDER BY host, name, id")

    def live(self, lane: str | None = None) -> dict:
        """Tasks running now and queued (todo), for today's cell. *lane* limits both to one assignee."""
        rows = self._db._all(
            "SELECT state, count(*) AS n FROM agent_task_dash WHERE state IN ('in progress', 'todo')"
            " AND (%s::text IS NULL OR assignee = %s) GROUP BY state", (lane, lane))
        found = {r["state"]: r["n"] for r in rows}
        return {"running": found.get("in progress", 0), "queued": found.get("todo", 0)}
