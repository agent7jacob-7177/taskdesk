"""GET /api/usage (task 1798): usage stats as JSON for desktop clients.

Read-only and behind the login like every page.  Prometheus down or slow
renders the page with ok=False and empty allowances; the ledger part still
shows.  Datetimes are ISO 8601 with offset in Eastern time.
"""
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from taskdesk import deps, finance_usage, usage
from taskdesk.db import Database
from taskdesk.fin_db import FinanceStore
from taskdesk.views.flow import local_tz

router = APIRouter(dependencies=[Depends(deps.require_login)])

Db = Annotated[Database, Depends(deps.get_db)]

def _local_iso(dt: datetime | None) -> str | None:
    """*dt* as ISO 8601 in Eastern (with offset), or None."""
    if dt is None:
        return None
    return dt.astimezone(local_tz()).isoformat()


@router.get("/api/usage")
def usage_api(db: Db) -> JSONResponse:
    now = datetime.now(local_tz())

    u = usage.usage(now=now)  # never raises: Prometheus down gives ok=False

    subs = finance_usage.subscriptions(FinanceStore(db), now.date())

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
        "subscriptions_month_usd": round(subs["total"], 2),
        "subscriptions_unknown": subs["unknown"],
        "url": "/finance/usage",
    })
