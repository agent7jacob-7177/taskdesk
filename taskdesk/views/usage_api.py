"""GET /api/usage (task 1798): usage stats as JSON for desktop clients.

Read-only and behind the login like every page.  Prometheus down or slow
renders the page with ok=False and empty allowances; the ledger part still
shows.  Datetimes are ISO 8601 with offset in Eastern time.
"""
import os
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from taskdesk import deps
from taskdesk.db import Database
from taskdesk.fin_db import FinanceStore, monthly_usd
from taskdesk.usage import usage as _usage

router = APIRouter(dependencies=[Depends(deps.require_login)])

Db = Annotated[Database, Depends(deps.get_db)]

_TZ_CACHE: ZoneInfo | None = None


def _tz() -> ZoneInfo:
    global _TZ_CACHE
    if _TZ_CACHE is None:
        _TZ_CACHE = ZoneInfo(os.environ.get("TASKDESK_TZ", "America/New_York"))
    return _TZ_CACHE


def _local_iso(dt: datetime | None) -> str | None:
    """*dt* as ISO 8601 in Eastern (with offset), or None."""
    if dt is None:
        return None
    return dt.astimezone(_tz()).isoformat()


@router.get("/api/usage")
def usage_api(db: Db) -> JSONResponse:
    now = datetime.now(_tz())
    store = FinanceStore(db)
    ledger = store.ledger()

    # --- Prometheus usage (never raises) ---
    try:
        u = _usage(now=now)
    except Exception:  # noqa: BLE001
        u = _usage(now=now)

    # --- Subscriptions from ledger ---
    first_of_month = date(now.year, now.month, 1)
    subs_month_usd = 0.0
    has_google_ai_pro = False

    for row in ledger:
        if row["category"] not in ("subscription", "account"):
            continue
        if row["removed_at"] is not None:
            continue
        ends_on = row.get("ends_on")
        if ends_on is not None and ends_on < now.date():
            continue
        if row["vendor"] == "Google" and "AI Pro" in (row.get("item") or ""):
            has_google_ai_pro = True
        usd = monthly_usd(row, first_of_month, None)
        if usd is not None:
            subs_month_usd += usd

    subscriptions_unknown = 1 if not has_google_ai_pro else 0

    # --- Build JSON ---
    if u.ok:
        allowances = []
        for a in u.allowances:
            win = []
            for w in a.windows:
                win.append({
                    "label": w.label,
                    "used_pct": w.used_pct,
                    "resets_at": _local_iso(w.resets_at),
                    "detail": w.detail,
                })
            allowances.append({
                "key": a.key,
                "name": a.name,
                "stale": a.stale,
                "read_at": _local_iso(a.read_at),
                "note": a.note,
                "windows": win,
            })
        read_iso = _local_iso(u.read)
        today = u.today
    else:
        allowances = []
        read_iso = _local_iso(now)
        today = {"runs": 0, "fallbacks": 0, "tokens": 0}

    return JSONResponse({
        "ok": u.ok,
        "read": read_iso,
        "allowances": allowances,
        "today": today,
        "subscriptions_month_usd": round(subs_month_usd, 2),
        "subscriptions_unknown": subscriptions_unknown,
        "url": "/finance/usage",
    })
