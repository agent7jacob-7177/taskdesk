"""The 7-day quota forecast behind the Finance suggestions (task 1594; docs/FINANCE.md "Suggestions").

``finance_paths.compute`` calls ``_quota``. No page draws the forecast any more (task 2797): how full a window is
stands on the Usage page.
"""
from datetime import datetime, timedelta

from taskdesk import finance

WEEK = timedelta(days=7)
INCREMENT_DAYS = 14


def _quota(now: datetime, tz, hist) -> dict:
    """``{"ok": True, "pct", "risk"}``, or ``ok`` False with no usable reading (``no_burn`` and ``pct`` when there is
    a reading but not enough of them to tell how fast it burns: then nothing is forecast)."""
    if hist.now_pct is None or hist.stale or hist.resets_at is None:
        return {"ok": False}
    reset, start = hist.resets_at, hist.resets_at - WEEK
    series = hist.series
    windows = finance.quota_windows(series, start) if series else []
    east = [(t.astimezone(tz), v) for t, v in series]
    incs = finance.daily_increments(east, windows, now - timedelta(days=INCREMENT_DAYS)) if windows else []
    if not incs:
        return {"ok": False, "no_burn": True, "pct": hist.now_pct}
    burn_win = finance.burn_since(series, start) if series else None
    risk = finance.quota_risk(hist.now_pct, now, reset, incs, sims=4000, burn_window=burn_win)
    return {"ok": True, "pct": hist.now_pct, "risk": risk}
