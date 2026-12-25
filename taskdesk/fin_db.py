"""Finance reads (task 1591; contract docs/FINANCE.md "Data", "Python modules"). Read only, over the shared pool.
All days are Eastern. Prometheus readings come from taskdesk.quota."""
import calendar
import time
import weakref
from datetime import UTC, date, datetime, timedelta

from taskdesk.db import Database
from taskdesk.finance import Lanes
from taskdesk.quota import QuotaHistory
from taskdesk.views.flow import local_tz

# One cache per Database, shared by every FinanceStore over it: the views build a store per request.
_CACHES: "weakref.WeakKeyDictionary[Database, dict]" = weakref.WeakKeyDictionary()

TTL_S = 60
WEEK = timedelta(days=7)
DROP = 20  # points: a drop bigger than this between two readings ends a quota window
CASH_COLUMNS = "kind, category, vendor, item, project, confidence, source"


def monthly_usd(row: dict, month: date, kwh: float | None) -> float | None:
    """The row's cash in *month* (first of the month) by its cadence, or None when it is not known (per_kwh, no kWh).
    0 outside a ``once`` row's months."""
    amount, start = float(row["amount_usd"]), row["starts_on"]
    n = (month.year * 12 + month.month) - (start.year * 12 + start.month)
    match row["cadence"]:
        case "month":
            return amount
        case "year":
            return amount / 12
        case "once":
            spread = row["spread_months"] or 1
            return amount / spread if 0 <= n < spread else 0.0
        case "per_kwh":
            return None if kwh is None else amount * kwh
    return None


class FinanceStore:
    def __init__(self, db: Database):
        self._db = db

    @property
    def _cache(self) -> dict[tuple, tuple[float, list[dict]]]:
        return _CACHES.setdefault(self._db, {})

    def _cached(self, key: tuple, query: str, params: tuple) -> list[dict]:
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < TTL_S:
            return [dict(r) for r in hit[1]]
        rows = self._db._all(query, params)
        self._cache[key] = (time.monotonic(), rows)
        return [dict(r) for r in rows]

    def facts(self, projects: list[str] | None = None) -> list[dict]:
        """Rows of fin_task_facts (the view's columns, as they are), optionally for some projects."""
        if projects is None:
            return self._cached(("facts", None), "SELECT * FROM fin_task_facts ORDER BY id", ())
        return self._cached(("facts", tuple(sorted(projects))),
                            "SELECT * FROM fin_task_facts WHERE project = ANY(%s) ORDER BY id", (list(projects),))

    def efficiency(self) -> list[dict]:
        """Rows of worker_efficiency (task 2507), with the model's label and sort order."""
        return self._cached(("efficiency",), "SELECT w.*, coalesce(m.label, w.model) AS label, m.sort"
                            " FROM worker_efficiency w LEFT JOIN agent_models m ON m.key = w.model"
                            " ORDER BY w.size, w.review, m.sort, w.model", ())

    def time_results(self) -> list[dict]:
        """Finished tasks that had a prediction (time_results, task 2507)."""
        return self._cached(("time_results",), "SELECT task_id, review, first_run_minutes, typical_minutes,"
                            " limit_minutes, adjustment_id, adjusted_typical_minutes, adjusted_limit_minutes"
                            " FROM time_results WHERE limit_minutes IS NOT NULL ORDER BY task_id", ())

    def ledger(self, include_removed: bool = False) -> list[dict]:
        """fin_ledger rows, newest first."""
        where = "" if include_removed else " WHERE removed_at IS NULL"
        return self._cached(("ledger", include_removed), f"SELECT * FROM fin_ledger{where} ORDER BY id DESC", ())  # noqa: S608

    def cash_month(self, month: date, kwh: float | None) -> list[dict]:
        """Ledger rows active in *month*, each with ``monthly_usd`` (None for per_kwh without kWh) and the basis
        columns amount_usd, cadence, spread_months, starts_on (task 1593: the Spend ledger shows them)."""
        first = month.replace(day=1)
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        rows = self._db._all(
            f"SELECT amount_usd, cadence, starts_on, spread_months, {CASH_COLUMNS} FROM fin_ledger"  # noqa: S608
            " WHERE removed_at IS NULL AND starts_on <= %s AND (ends_on IS NULL OR ends_on >= %s) ORDER BY id",
            (last, first))
        out = []
        for r in rows:
            usd = monthly_usd(r, first, kwh)
            if usd == 0.0 and r["cadence"] == "once":
                continue  # a one-off that falls in another month
            basis = {k: r[k] for k in ("amount_usd", "cadence", "spread_months", "starts_on")}
            out.append({**{k: r[k] for k in CASH_COLUMNS.split(", ")}, "monthly_usd": usd, **basis})
        return out

    def metered_daily(self, since: datetime, projects: list[str] | None = None) -> list[dict]:
        """``{day, project, lane, usd, rows}`` of costed done task rows since *since*, by Eastern day."""
        tz = local_tz().key
        where, params = "", [tz, since]
        if projects is not None:
            where, params = " AND project = ANY(%s)", [tz, since, list(projects)]
        return self._db._all(
            "SELECT (done_at AT TIME ZONE %s)::date AS day, project, lane, sum(cost_usd)::float8 AS usd,"  # noqa: S608
            " count(*)::int AS rows FROM fin_task_facts"
            " WHERE kind = 'task' AND status = 'done' AND cost_usd > 0 AND done_at >= %s" + where +
            " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3", tuple(params))


def last_complete_window(history: QuotaHistory) -> tuple[datetime, datetime] | None:
    """[start, end) of the last 7-day window that has ended: the current window starts 7 days before resets_at,
    else where the value last dropped by more than 20 points."""
    if history.resets_at is not None:
        cur = history.resets_at - WEEK
    else:
        drops = [t for (_, a), (t, b) in zip(history.series, history.series[1:], strict=False) if a - b > DROP]
        if not drops:
            return None
        cur = drops[-1]
    return cur - WEEK, cur


def dollars_per_point(history: QuotaHistory, facts: list[dict], lanes: Lanes) -> dict | None:
    """Metered dollars in the last complete window ÷ that window's peak points (an estimate: main-agent use is
    not metered). ``measured_share`` = share of the window's done rows in the quota lanes (``Lanes.quota``) that
    have a cost."""
    win = last_complete_window(history)
    if win is None:
        return None
    start, end = win
    peak = max((v for t, v in history.series if start <= t < end), default=0)
    if peak <= 0:
        return None
    done = [f for f in facts if f["kind"] == "task" and f["status"] == "done" and f["done_at"] is not None
            and start <= f["done_at"].astimezone(UTC) < end]
    costed = [float(f["cost_usd"]) for f in done if f["cost_usd"] is not None]
    quota_rows = [f for f in done if f.get("lane") in lanes.quota]
    share = sum(f["cost_usd"] is not None for f in quota_rows) / len(quota_rows) if quota_rows else 0.0
    return {"usd_per_point": sum(costed) / peak, "window_start": start, "window_end": end, "measured_share": share}
