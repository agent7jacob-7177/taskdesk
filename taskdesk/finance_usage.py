"""Finance, Usage view (task 1796; contract docs/USAGE.md).

``context(store, sel, now=None, *, lanes)``: fleet-wide, so *sel* and *lanes* are accepted and ignored. Quotas come
from ``usage.usage`` (the one Prometheus reader), subscriptions from the Finance ledger. Read-only, Eastern time.
"""
import calendar
from datetime import UTC, date, datetime, timedelta

from taskdesk import fin_db
from taskdesk import usage as usage_mod
from taskdesk.views.flow import local_tz

SUBTITLE = "Fleet-wide: the project selection does not change this view."
NO_READING = "No reading: Prometheus did not answer"
STALE_NOTE = "signed out"
AI_PRO = "Google AI Pro (Antigravity)"
CATEGORIES = ("subscription", "account")


def tone(pct: float | None, stale: bool = False) -> str:
    """Colour class by the Grafana bands: < 70 done, < 90 needs, otherwise prob; stale or unknown is muted."""
    if pct is None or stale:
        return "stale"
    return "done" if pct < 70 else "needs" if pct < 90 else "prob"


def fmt_reset(t: datetime | None, now: datetime, tz) -> str | None:
    """"in 2 h 29 min" under 24 h, "Thu 14:00" within 6 days, else "Fri 1 Jan" (Eastern): a bare weekday further
    out reads as this week."""
    if t is None:
        return None
    delta = t - now
    if timedelta(0) <= delta < timedelta(hours=24):
        return f"in {_dur(int(delta.total_seconds() // 60))}"
    local = t.astimezone(tz)
    if delta < timedelta(days=6):
        return f"{local:%a %H:%M}"
    return f"{local:%a} {local.day} {local:%b}"


def _dur(minutes: int) -> str:
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def _ago(t: datetime, now: datetime) -> str:
    minutes = max(0, int((now - t).total_seconds() // 60))
    return f"{_dur(minutes)} ago" if minutes < 24 * 60 else f"{minutes // 1440} d ago"


def _pct(x: float | None) -> str:
    return "–" if x is None else f"{x:.0f}%"


def _card(a, now: datetime, tz, month_end: datetime) -> dict:
    bars = []
    for w in a.windows:
        reset = w.resets_at or (month_end if a.key.startswith("actions") and w.label != "Storage" else None)
        text = fmt_reset(reset, now, tz)
        bars.append({"label": w.label, "pct": w.used_pct, "text": _pct(w.used_pct),
                     "width": 0 if w.used_pct is None else max(0, min(100, w.used_pct)),
                     "tone": tone(w.used_pct, a.stale), "detail": w.detail,
                     "reset": f"resets {text}" if text else ""})
    if a.note == STALE_NOTE:
        foot = STALE_NOTE
    elif a.stale:
        foot = f"stale: no reading since {a.read_at.astimezone(tz):%a %H:%M}" if a.read_at else "stale: no reading"
    else:
        foot = f"read {_ago(a.read_at, now)}" if a.read_at else "no reading time"
    return {"key": a.key, "name": a.name, "bars": bars, "stale": a.stale, "foot": foot,
            "note": "" if a.note == STALE_NOTE else a.note}


def _renewal(row: dict, today: date) -> str:
    if row["cadence"] == "once":
        return "one-time"
    start = row["starts_on"]
    months = 1 if row["cadence"] == "month" else 12
    n = (today.year * 12 + today.month) - (start.year * 12 + start.month)
    k = max(0, n // months * months)
    for step in (k, k + months):
        total = start.year * 12 + start.month - 1 + step
        y, m = divmod(total, 12)
        due = date(y, m + 1, min(start.day, calendar.monthrange(y, m + 1)[1]))
        if due >= today:
            return f"{due.day} {due:%b} {due.year}"
    return "–"


def subscriptions(store, today: date) -> dict:
    """Running subscription and account rows from the ledger, each with this month's share, plus the total and how many
    have no known price (one place for the view and GET /api/usage)."""
    first = today.replace(day=1)
    rows = []
    for r in store.ledger():
        if r["category"] not in CATEGORIES or r["removed_at"] is not None:
            continue
        if r["ends_on"] is not None and r["ends_on"] < today:
            continue
        usd = fin_db.monthly_usd(r, first, None)
        rows.append({"vendor": r["vendor"], "item": r["item"], "unknown": usd is None, "month": usd,
                     "price": float(r["amount_usd"]), "cadence": r["cadence"],
                     "since": r["starts_on"], "renews": _renewal(r, today),
                     "spread": r["spread_months"] if r["cadence"] == "once" else None})
    if not any(r["vendor"].casefold() == "google" and "ai pro" in r["item"].casefold() for r in rows):
        rows.append({"vendor": "Google", "item": AI_PRO, "unknown": True, "month": None, "price": None,
                     "cadence": "", "since": None, "renews": ""})
    return {"rows": rows, "total": sum(r["month"] or 0 for r in rows),
            "unknown": sum(1 for r in rows if r["unknown"])}


def context(store, sel, now: datetime | None = None, *, lanes) -> dict:
    tz = local_tz()
    now = (now or datetime.now(UTC)).astimezone(tz)
    u = usage_mod.usage(now)
    today = now.date()
    subs = subscriptions(store, today)
    nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    month_end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
    cards = [_card(a, now, tz, month_end) for a in u.allowances] if u.ok else []
    allow = {a.key: a for a in u.allowances} if u.ok else {}

    def window(key, label):
        a = allow.get(key)
        w = next((w for w in a.windows if w.label == label), None) if a else None
        return a, w

    def tile(label, key, win, sub=None):
        a, w = window(key, win)
        pct = w.used_pct if w else None
        stale = bool(a and a.stale)
        reset = fmt_reset(w.resets_at, now, tz) if w else None
        return {"label": label, "text": _pct(pct), "tone": tone(pct, stale),
                "sub": sub if sub is not None else (f"resets {reset}" if reset else "no reading")}

    def fullest(label):
        """(card, window) of the GitHub account closest to its limit, and " · account" when there are several."""
        found = [(a, w) for a in allow.values() if a.key.startswith("actions") for w in a.windows if w.label == label]
        if not found:
            return "actions", "no reading", ""
        a, w = max(found, key=lambda aw: aw[1].used_pct)
        return a.key, w.detail, f" · {a.account}" if len(found) > 1 else ""

    left = (month_end.date() - today).days
    min_key, _detail, min_who = fullest("Minutes")
    gb_key, gb_detail, gb_who = fullest("Storage")
    tiles = [tile("Claude weekly", "claude", "Weekly"), tile("Claude 5 h", "claude", "5 h"),
             tile("Gemini weekly", "gemini", "Weekly"),
             tile("Actions minutes", min_key, "Minutes", f"{left} days left in the month{min_who}"),
             tile("Actions storage", gb_key, "Storage", f"{gb_detail}{gb_who}")]
    unknown = f", {subs['unknown']} price unknown" if subs["unknown"] else ""
    sub_tile = {"label": "Subscriptions", "text": f"${subs['total']:,.2f}", "tone": "", "sub": f"a month{unknown}"}

    activity = None
    if u.ok:
        activity = {"runs": u.today.get("runs", 0), "fallbacks": u.today.get("fallbacks", 0),
                    "tokens": u.today.get("tokens", 0), "claude_usd": None}
        _a, weekly = window("claude", "Weekly")
        if weekly and weekly.resets_at:
            rows = store.metered_daily(since=weekly.resets_at - timedelta(days=7))
            activity["claude_usd"] = sum(r["usd"] for r in rows)
    hist = history_chart(usage_mod.history(now), now, tz) if u.ok else None
    return {
        "ready": True, "subtitle": SUBTITLE, "ok": u.ok, "no_reading": NO_READING,
        "tiles": tiles, "sub_tile": sub_tile, "allowances": cards, "subscriptions": subs, "activity": activity,
        "history": hist,
    }


CHART_W, CHART_H = 1000, 260
CHART_ML, CHART_MR, CHART_MT, CHART_MB = 44, 200, 12, 28
LABEL_GAP = 14  # end labels at least this far apart (px) so they never overlap


def history_chart(series: dict, now: datetime, tz) -> dict | None:
    """SVG geometry for the 7-day chart (task 1797): x by time over [now - 7 d, now], y 0-100 %; one polyline per
    series, day ticks at Eastern midnights, end labels pushed apart. None when there is no series."""
    if not series:
        return None
    start = now - timedelta(days=7)
    span = (now - start).total_seconds()
    pw, ph = CHART_W - CHART_ML - CHART_MR, CHART_H - CHART_MT - CHART_MB

    def x(t):
        return CHART_ML + pw * min(1.0, max(0.0, (t - start).total_seconds() / span))

    def y(v):
        return CHART_MT + ph * (1 - min(100.0, max(0.0, v)) / 100)

    lines = []
    for i, (name, pts) in enumerate(series.items()):
        last = pts[-1][1]
        lines.append({"name": name, "colour": f"var(--pcs-{i})", "now": last, "max": max(v for _, v in pts),
                      "points": " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in pts), "label_y": y(last) + 4})
    prev = None
    for ln in sorted(lines, key=lambda ln: ln["label_y"]):  # push end labels apart, top to bottom
        if prev is not None and ln["label_y"] < prev + LABEL_GAP:
            ln["label_y"] = prev + LABEL_GAP
        prev = ln["label_y"]
    low = CHART_H - 4
    for ln in sorted(lines, key=lambda ln: -ln["label_y"]):  # and back up when that ran past the bottom edge
        ln["label_y"] = min(ln["label_y"], low)
        low = ln["label_y"] - LABEL_GAP
    day = start.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    ticks = []
    while day < now:
        ticks.append({"x": x(day), "label": f"{day:%a}"})
        day += timedelta(days=1)
    grid = [{"y": y(g), "label": f"{g}%"} for g in (0, 25, 50, 75, 100)]
    return {"w": CHART_W, "h": CHART_H, "left": CHART_ML, "right": CHART_ML + pw, "bottom": CHART_MT + ph,
            "grid": grid, "ticks": ticks, "lines": lines}
