"""Usage view (task 2717; contract docs/PAGES.md "Usage", docs/USAGE.md).

Pure functions compute per-window elapsed fraction, even and 48-hour recent projections, verdicts, row ordering,
the headline sentence, 7-day sparkline geometry, and "Where the week went" project splits.
``subscriptions(store, today)`` stays here because both ``/api/usage`` and Spend call it.
"""
import calendar
import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from taskdesk import fin_db
from taskdesk import usage as usage_mod
from taskdesk.views.flow import local_tz

NO_READING = "No reading: Prometheus did not answer"
STALE_NOTE = "signed out"
AI_PRO = "Google AI Pro (Antigravity)"
CATEGORIES = ("subscription", "account")
SUMMARY_MIN_PCT = 5.0  # below this a fresh window is only in the "All quotas" table
RECENT_WINDOW = timedelta(hours=48)
RECENT_MIN_SPAN = timedelta(hours=1)
RESET_DROP = 2.0  # points: % used only falls this far when the window starts again
SPARK_W, SPARK_H = 150, 38
SPARK_PX, SPARK_PY = 2.0, 3.0
WEEK_SLOTS = (0, 1, 3, 4, 5, 6)  # --g-0..6 (skipping 2 or 7 for others) matching design kit
OTHER_SLOT = 7

_COLOUR_CLASS = {
    "red": "s-prob",
    "amber": "s-needs",
    "green": "s-done",
    "grey": "s-hold",
    "stale": "s-hold",
}
_COLOUR_RANK = {"red": 0, "amber": 1, "green": 2, "grey": 2, "stale": 3}
_BAR_FILL = {"red": "var(--prob)", "amber": "var(--g-4)", "green": "var(--g-3)", "grey": "var(--g-7)",
             "stale": "var(--g-7)"}
_WINDOW_NAMES = {"5 h": "5 hours", "Weekly": "week", "Minutes": "minutes", "Storage": "storage",
                 "Monthly": "month"}
_PROVIDER_SHORT = {"claude": "Claude Max", "gemini": "Gemini", "claude_gpt": "Claude/GPT", "flow": "Google Flow"}


def _dur(minutes: int) -> str:
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def _ago(t: datetime, now: datetime) -> str:
    minutes = max(0, int((now - t).total_seconds() // 60))
    return f"{_dur(minutes)} ago" if minutes < 24 * 60 else f"{minutes // 1440} d ago"


def fmt_reset(t: datetime | None, now: datetime, tz) -> str | None:
    """"in 2 h 29 min" under 24 h, "Thu 14:00" within 6 days, else "Fri 1 Jan" (Eastern)."""
    if t is None:
        return None
    delta = t - now
    if timedelta(0) <= delta < timedelta(hours=24):
        return f"in {_dur(int(delta.total_seconds() // 60))}"
    local = t.astimezone(tz)
    if delta < timedelta(days=6):
        return f"{local:%a %H:%M}"
    return f"{local:%a} {local.day} {local:%b}"


def fmt_since(t: datetime, now: datetime, tz) -> str:
    """'14:05' on the same Eastern day, else 'Thu 14:05'."""
    local = t.astimezone(tz)
    return f"{local:%H:%M}" if local.date() == now.astimezone(tz).date() else f"{local:%a %H:%M}"


def fmt_usd(usd: float) -> str:
    """Whole dollars for amounts >= $10 or near-integers, else cents (e.g. $479, $12, $2.50)."""
    if usd >= 10 or abs(usd - round(usd)) < 0.005:
        return f"${round(usd):,}"
    return f"${usd:.2f}"


# ------------------------------------------------------------------ pure usage math & verdicts

def month_bounds(now: datetime, tz) -> tuple[datetime, datetime]:
    """(start, end) of the Eastern calendar month holding *now*."""
    local = now.astimezone(tz)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    nxt = (start.date() + timedelta(days=32)).replace(day=1)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
    return start, end


def month_before(t: datetime, tz) -> datetime:
    """The same Eastern day and time one month earlier; the month's last day where that day does not exist."""
    local = t.astimezone(tz)
    year, month = (local.year, local.month - 1) if local.month > 1 else (local.year - 1, 12)
    day = min(local.day, calendar.monthrange(year, month)[1])
    return local.replace(year=year, month=month, day=day).astimezone(UTC)


def window_span(key: str, label: str, resets_at: datetime | None, now: datetime,
                tz) -> tuple[datetime | None, timedelta | None]:
    """(effective resets_at, period length) for a window: 5 h, 7 days, the month up to the reset,
    calendar month, or (None, None) for levels."""
    if label == "5 h":
        return resets_at, timedelta(hours=5)
    if label == "Weekly":
        return resets_at, timedelta(days=7)
    if key.startswith("actions") and label == "Minutes":
        start, end = month_bounds(now, tz)
        return end, end - start
    if label == "Monthly":
        # An unknown reset still leaves a timed window (its length is not used then), not a level.
        return resets_at, resets_at - month_before(resets_at, tz) if resets_at else timedelta(days=30)
    return None, None


def window_elapsed(resets_at: datetime | None, period: timedelta | None, now: datetime) -> float | None:
    """Fraction of *period* that is gone by *now*, clamped to [0, 1], or None when there is no reset."""
    if resets_at is None or period is None:
        return None
    total = period.total_seconds()
    if total <= 0:
        return None
    gone = 1.0 - (resets_at - now).total_seconds() / total
    return max(0.0, min(1.0, gone))


def even_projection(used_pct: float | None, elapsed: float | None) -> float | None:
    """Projected % at reset at the period's average rate (used / elapsed), or None."""
    if used_pct is None or elapsed is None or elapsed <= 0:
        return None
    return used_pct / elapsed


def recent_projection(
    used_pct: float | None,
    resets_at: datetime | None,
    period: timedelta | None,
    history_pts: Sequence[tuple[datetime, float]] | None,
    now: datetime,
) -> float | None:
    """Used now plus the last 48 hours' rate for the time left. None for windows under 48 h or missing history."""
    if used_pct is None or resets_at is None or period is None or period < RECENT_WINDOW:
        return None
    if not history_pts:
        return None
    remaining = (resets_at - now).total_seconds()
    if remaining <= 0:
        return used_pct
    window_start = resets_at - period
    lookback = max(window_start, now - RECENT_WINDOW)
    in_win = sorted(((t, v) for t, v in history_pts if window_start <= t <= now), key=lambda p: p[0])
    # The reading lags a reset by some minutes: a sample taken just after it can still show the old window's value.
    for i in range(len(in_win) - 1, 0, -1):
        if in_win[i - 1][1] - in_win[i][1] > RESET_DROP:
            in_win = in_win[i:]
            break
    if not in_win:
        return None
    after = [p for p in in_win if p[0] >= lookback]
    t0, v0 = after[0] if after else in_win[0]
    dt = (now - t0).total_seconds()
    if dt < RECENT_MIN_SPAN.total_seconds():
        return None
    rate = max(0.0, (used_pct - v0) / dt)
    return used_pct + rate * remaining


USED_UP_PCT = 99.5  # shown as 100%
USED_UP = ("Used up", "Full")  # nothing left: a window until its reset, a level until someone clears it


def window_verdict(
    used_pct: float | None,
    elapsed: float | None,
    even: float | None,
    recent: float | None,
    *,
    stale: bool = False,
) -> tuple[str | None, str, float | None]:
    """(verdict, colour, projection) per docs/PAGES.md verdict table. An old or missing reading gives no verdict."""
    if stale or used_pct is None:
        return None, "stale", None
    if used_pct >= USED_UP_PCT:
        return USED_UP[elapsed is None], "red", None
    if elapsed is None:  # a level (no reset)
        if used_pct >= 80:
            return "Nearly full", ("red" if used_pct >= 95 else "amber"), None
        return "Fine", "green", None
    if elapsed < 0.10 and used_pct < 50:
        return "Just reset", "grey", None
    even_val = even if even is not None else (float("inf") if used_pct > 0 else 0.0)
    if even_val <= 100:
        return "On pace", "green", even_val
    if recent is None or recent > 100:
        proj = recent if recent is not None else even
        return "Runs out early", ("red" if used_pct >= 90 else "amber"), proj
    return "Slowing down", "green", recent


def row_order_key(row: dict) -> tuple:
    """Sort key: used up, red, amber, then the rest by the higher of even (when projected) and used, descending."""
    rank = -1 if row.get("verdict") in USED_UP else _COLOUR_RANK.get(row["colour"], 3)
    used = row["used"] if row["used"] is not None else -1.0
    eff_even = row["even"] if row.get("verdict") != "Just reset" else None
    score = max(eff_even if eff_even is not None else 0.0, max(used, 0.0))
    return (rank, -score, -used, row["name"].casefold(), (row.get("acc") or "").casefold())


def _join_and(items: Sequence[str]) -> str:
    if len(items) <= 1:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + f" and {items[-1]}"


def verdict_sentence(
    rows: Sequence[dict],
    *,
    ok: bool,
    main_row: dict | None,
    main_name: str,
    now: datetime,
    tz,
    read_at: datetime | None = None,
) -> str:
    """Headline answer: '<main> is fine. C is used up, back Tue 08:09. Watch A and B.' or 'All fine.' or 'No reading
    since 14:05'."""
    if not ok:
        return "No reading"
    fresh = [r for r in rows if not r["stale"] and r["used"] is not None]
    if not fresh:
        latest = read_at or max((r["read_at"] for r in rows if r.get("read_at")), default=None)
        return f"No reading since {fmt_since(latest, now, tz)}" if latest else "No reading"

    watch = [r for r in rows if r["colour"] in ("red", "amber")]
    counts: dict[str, int] = defaultdict(int)
    for r in watch:
        counts[r["name"]] += 1

    def named(r: dict) -> str:
        return f"{r['name']} ({r['acc']})" if counts[r["name"]] > 1 and r.get("acc") else r["name"]

    says = []  # after the main allowance: what is gone, then what to watch
    for r in watch:
        if r.get("verdict") in USED_UP:
            back = f", back {r['back']}" if r.get("back") else ""
            says.append(f"{named(r)} is {r['verdict'].lower()}{back}.")
    if watch_names := [named(r) for r in watch if r.get("verdict") not in USED_UP]:
        says.append(f"Watch {_join_and(watch_names)}.")

    if main_row is not None and (main_row["stale"] or main_row["used"] is None):
        m_read = main_row.get("read_at")
        since = fmt_since(m_read, now, tz) if m_read else None
        head = f"No reading for {main_name} since {since}" if since else f"No reading for {main_name}"
        return " ".join([f"{head}.", *says]) if says else head

    if not says:
        return "All fine."
    if main_row is not None and main_row["colour"] not in ("red", "amber"):
        says.insert(0, f"{main_name} is fine.")
    return " ".join(says)


def sparkline(pts: Sequence[tuple[datetime, float]] | None, now: datetime, gid: str) -> dict | None:
    """7-day sparkline geometry: x by time over [now - 7 d, now], y 0-100 %. Shorter series start where they start."""
    if not pts:
        return None
    start = now - timedelta(days=7)
    span = timedelta(days=7).total_seconds()
    pw, ph = SPARK_W - 2 * SPARK_PX, SPARK_H - 2 * SPARK_PY
    bottom = SPARK_PY + ph
    recent_pts = [(t, v) for t, v in sorted(pts, key=lambda p: p[0]) if t >= start - timedelta(minutes=15)]
    if not recent_pts:
        return None

    mapped = [
        (
            SPARK_PX + pw * min(1.0, max(0.0, (t - start).total_seconds() / span)),
            SPARK_PY + ph * (1.0 - min(100.0, max(0.0, v)) / 100.0),
        )
        for t, v in recent_pts
    ]
    kept = [mapped[0]]
    for x, y in mapped[1:-1]:
        lx, ly = kept[-1]
        if abs(y - ly) > 1.5 or (x - lx) >= 4.0:
            kept.append((x, y))
    if len(mapped) > 1:
        kept.append(mapped[-1])

    d = "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in kept)
    area = f"{d}L{kept[-1][0]:.1f} {bottom:.1f}L{kept[0][0]:.1f} {bottom:.1f}Z" if len(kept) >= 2 else ""
    return {
        "w": SPARK_W, "h": SPARK_H, "gid": gid, "line": d, "area": area,
        "cx": f"{kept[-1][0]:.1f}", "cy": f"{kept[-1][1]:.1f}", "has_line": len(kept) >= 2,
    }


def _history_key(key: str, label: str, account: str) -> str:
    if key == "claude":
        return "Claude 5 h" if label == "5 h" else "Claude weekly"
    if key == "chatgpt":
        return "ChatGPT 5 h" if label == "5 h" else "ChatGPT weekly"
    if key == "gemini" and label == "Weekly":
        return "Gemini weekly"
    if key == "claude_gpt" and label == "Weekly":
        return "Claude/GPT weekly"
    if key.startswith("actions") and label == "Minutes":
        return f"Actions, {account}" if account else "Actions minutes"
    if key.startswith("actions") and label == "Storage":
        return f"Actions storage, {account}" if account else "Actions storage"
    return ""


def _window_display(key: str, label: str, name: str) -> str:
    win = _WINDOW_NAMES.get(label, label.lower())
    if key.startswith("actions"):
        return f"GitHub {win}"
    provider = _PROVIDER_SHORT.get(key, name)
    return f"{provider} ({win})"


def _pct_text(used: float | None) -> str:
    if used is None:
        return "–"
    return "<1%" if 0 < used < 1 else f"{used:.0f}%"


def _left_text(used: float | None, amount: str) -> str:
    """What is still free: the amount where the allowance has one, else the rest of 100 %."""
    if used is None:
        return "no reading"
    if amount:
        return amount
    return ">99 %" if 0 < used < 1 else f"{max(0, 100 - round(used))} %"


def _read_text(read_at: datetime | None, stale: bool, note: str, now: datetime, tz) -> str:
    """How far to trust the number: its age, or since when it is old."""
    if stale:
        text = f"stale since {fmt_since(read_at, now, tz)}" if read_at else "stale, read time not known"
        return f"{text} · {STALE_NOTE}" if note == STALE_NOTE else text
    if read_at is None:
        return "time not known"
    return "just now" if (now - read_at).total_seconds() < 60 else _ago(read_at, now)


def _meaning_text(verdict: str | None, proj: float | None, detail: str, *, has_reading: bool, stale: bool, note: str,
                  read_at: datetime | None, now: datetime, tz) -> str:
    if stale:
        if note == STALE_NOTE:
            return STALE_NOTE
        return f"stale since {fmt_since(read_at, now, tz)}" if read_at else "no reading"
    if verdict is None:
        return detail if has_reading else "no reading"
    if verdict in ("Just reset", "Nearly full", "Fine", "Full"):
        return detail
    if verdict == "Used up":
        return f"nothing left until the reset · {detail}" if detail else "nothing left until the reset"
    if verdict == "Runs out early":
        proj_txt = f"{proj:.0f}% by reset at this rate" if proj is not None else ""
    else:
        proj_txt = f"about {proj:.0f}% by reset" if proj is not None else ""
    if proj_txt and detail:
        return f"{proj_txt} · {detail}"
    return proj_txt or detail


def _week_breakdown(store, since: datetime, names: dict[str, str], tz) -> dict:
    from taskdesk.views.finance import list_href
    raw = store.metered_daily(since=since)
    by_proj: dict[str | None, list] = {}
    for r in raw:
        k = r["project"]
        if k not in by_proj:
            by_proj[k] = [0.0, 0]
        by_proj[k][0] += float(r["usd"])
        by_proj[k][1] += int(r["rows"])

    ranked = sorted(
        ((k, "No project" if k is None else (names.get(k) or k), v[0], v[1]) for k, v in by_proj.items() if v[0] > 0),
        key=lambda item: (-item[2], item[1].casefold()),
    )
    total_usd = sum(item[2] for item in ranked)
    parts = []
    for i, (k, label, usd, n_rows) in enumerate(ranked[:6]):
        usd_text = fmt_usd(usd)
        href = list_href(project="none" if k is None else k, kind="task", state="done", costed=True, done_since=since)
        parts.append({
            "label": label, "usd": usd, "usd_text": usd_text, "rows": n_rows,
            "colour": f"var(--g-{WEEK_SLOTS[i]})", "href": href,
            "title": f"{label}: {usd_text} · {n_rows} {'row' if n_rows == 1 else 'rows'}",
        })
    rest = ranked[6:]
    if rest:
        other_usd = sum(item[2] for item in rest)
        other_rows = sum(item[3] for item in rest)
        other_label = f"{len(rest)} {'other' if len(rest) == 1 else 'others'}"
        usd_text = fmt_usd(other_usd)
        other_keys = ["none" if item[0] is None else item[0] for item in rest]
        href = list_href(project=other_keys, kind="task", state="done", costed=True, done_since=since)
        parts.append({
            "label": other_label, "usd": other_usd, "usd_text": usd_text, "rows": other_rows,
            "colour": f"var(--g-{OTHER_SLOT})", "href": href,
            "title": f"{other_label}: {usd_text} · {other_rows} {'row' if other_rows == 1 else 'rows'}",
        })

    local_since = since.astimezone(tz)
    return {
        "total": total_usd,
        "total_text": fmt_usd(total_usd),
        "since": local_since,
        "since_text": f"{local_since:%A %H:%M}",
        "parts": parts,
    }


# ------------------------------------------------------------------ subscriptions (shared with /api/usage and Spend)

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
    have no known price (one place for Spend and GET /api/usage)."""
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


# ------------------------------------------------------------------ view context

def context(store, sel, now: datetime | None = None, *, lanes) -> dict:
    """Fleet-wide Usage view context (sel and lanes are accepted for the shared Finance interface)."""
    tz = local_tz()
    now = (now or datetime.now(UTC)).astimezone(tz)
    u = usage_mod.usage(now)

    if not u.ok:
        return {
            "ready": True, "subtitle": "no reading", "ok": False, "no_reading": NO_READING,
            "sentence": "No reading", "has_red": False, "rows": [], "quotas": [], "week": None,
        }

    hist = usage_mod.history(now)
    reads = [a.read_at for a in u.allowances if a.read_at]
    latest_read = max(reads) if reads else None
    if latest_read is None:
        subtitle = "no reading time"
    elif (now - latest_read).total_seconds() < 60:
        subtitle = "read just now"
    else:
        subtitle = f"read {_ago(latest_read, now)}"

    all_rows = []
    main_row = None
    main_name = "Claude Max"
    main_reset = None

    for a in u.allowances:
        for w in a.windows:
            resets_at, period = window_span(a.key, w.label, w.resets_at, now, tz)
            elapsed = window_elapsed(resets_at, period, now)
            even = even_projection(w.used_pct, elapsed)
            h_pts = hist.get(_history_key(a.key, w.label, a.account))
            recent = recent_projection(w.used_pct, resets_at, period, h_pts, now)
            if period is not None and resets_at is None:  # a timed window without its reset time is not a level
                verdict, colour, proj = None, "stale", None
            else:
                verdict, colour, proj = window_verdict(w.used_pct, elapsed, even, recent, stale=a.stale)
            name = _window_display(a.key, w.label, a.name)
            back = fmt_reset(resets_at, now, tz)
            when = (f"resets {back}" if resets_at
                    else "does not reset" if period is None else "reset time not known")
            sub = f"{a.account} · {when}" if a.account else when
            gid = "sp-" + re.sub(r"[^a-z0-9]+", "-", f"{a.key}-{w.label}".lower()).strip("-")
            row = {
                "key": a.key,
                "label": w.label,
                "name": name,
                "acc": a.account,
                "sub": sub,
                "used": w.used_pct,
                "width": 0.0 if w.used_pct is None else max(0.0, min(100.0, w.used_pct)),
                "pct_text": _pct_text(w.used_pct),
                "left": _left_text(w.used_pct, w.left),
                "resets": back or ("does not reset" if period is None else "not known"),
                "read": _read_text(a.read_at, a.stale, a.note, now, tz),
                "elapsed": elapsed,
                "even": even,
                "recent": recent,
                "verdict": verdict,
                "colour": colour,
                "state_cls": _COLOUR_CLASS[colour],
                "bar_fill": _BAR_FILL[colour],
                "meaning": _meaning_text(verdict, proj, w.detail, has_reading=w.used_pct is not None,
                                         stale=a.stale, note=a.note, read_at=a.read_at, now=now, tz=tz),
                "spark": sparkline(h_pts, now, gid),
                "stale": a.stale,
                "read_at": a.read_at,
                "back": back,
            }
            if a.key == "claude" and w.label == "Weekly":
                main_row = row
                main_name = a.name
                main_reset = w.resets_at
            all_rows.append(row)

    # The summary: old and missing readings, and the windows from 5 % up, riskiest first. The table has them all.
    rows = sorted((r for r in all_rows if r["stale"] or r["used"] is None or r["used"] >= SUMMARY_MIN_PCT),
                  key=row_order_key)
    # Over all windows: a fresh one below 5 % is a reading too.
    sentence = verdict_sentence(sorted(all_rows, key=row_order_key), ok=u.ok, main_row=main_row, main_name=main_name,
                                now=now, tz=tz, read_at=latest_read)

    week = None
    if main_reset is not None:
        names = {p["key"]: p["name"] for p in store._db.options()["projects"]} if hasattr(store, "_db") else {}
        week = _week_breakdown(store, main_reset - timedelta(days=7), names, tz)

    return {
        "ready": True,
        "subtitle": subtitle,
        "ok": True,
        "no_reading": NO_READING,
        "sentence": sentence,
        "has_red": any(r["colour"] == "red" for r in rows),
        "rows": rows,
        "quotas": all_rows,  # in the order of usage(), never by risk: a quota is always at the same place
        "none_reach_min": not any(r["used"] is not None and r["used"] >= SUMMARY_MIN_PCT for r in all_rows),
        "week": week,
    }
