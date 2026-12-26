"""Calendar (task 1564, epic 1559; contract docs/CALENDAR.md): finished work, what is running and what is planned.

GET /calendar                  the current month (the default view)
GET /calendar/month/{YYYY-MM}  one month
GET /calendar/week/{YYYY-MM-DD} the week (Sunday to Saturday) as a lane timeline (tasks 1565, 1622)
GET /calendar/day/{YYYY-MM-DD}  the day as a lane timeline plus the Coming up agenda (task 1566)
GET /api/calendar              the same data as JSON (``build`` below is the one code path for page and API)
Read only: links, no forms. All times in Eastern time.
"""
import calendar as pycal
import datetime as dt
import re
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from taskdesk import deps, live_db, quota
from taskdesk.calendar_db import CalendarStore
from taskdesk.db import Database
from taskdesk.registry import Agent, Registry
from taskdesk.ui import page_context, templates
from taskdesk.views.flow import local_tz

router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]
Reg = Annotated[Registry, Depends(deps.get_registry)]

OTHER_COLOUR = 7


@dataclass(frozen=True)
class Lanes:
    """Lane = assignee: the registry's agents with on_calendar, in sort order (Registry.calendar_lanes). Colours
    (docs/CALENDAR.md) are their colour_slot: an index into the solid project hues --pcs-0 .. --pcs-7. An assignee
    without a lane gets OTHER_COLOUR and is named by *name* (Registry.label)."""

    order: tuple[tuple[str, str, int], ...] = ()  # (key, label, colour)
    name: Callable[[str], str] = str

    def colour(self, lane: str | None) -> int:
        return next((c for k, _, c in self.order if k == lane), OTHER_COLOUR)

    def label(self, lane: str | None) -> str:
        return next((lbl for k, lbl, _ in self.order if k == lane), self.name(lane) if lane else "")

    def __contains__(self, lane: object) -> bool:
        return any(k == lane for k, _, _ in self.order)


def lanes_of(agents: Sequence[Agent], name: Callable[[str], str] = str) -> Lanes:
    """Lanes from ``Registry.calendar_lanes`` (or any agents: those with on_calendar, by sort then key)."""
    ordered = sorted((a for a in agents if a.on_calendar), key=lambda a: (a.sort, a.key))
    return Lanes(tuple((a.key, a.label, a.colour_slot) for a in ordered), name)

# (key, label, on by default)
FLAGS = (("done", "Done", True), ("running", "Running", True), ("plan", "Planned start", True), ("due", "Due", True),
         ("notable", "Jobs: notable", True), ("every", "Jobs: every run", False), ("quota", "Quota resets", True),
         ("5h", "5-hour quota resets", False))
DEFAULT_SHOW = frozenset(key for key, _, on in FLAGS if on)
MAX_CHIPS = 3
MAX_DAYS = {"day": 100, "hour": 8}
ONE_DAY = dt.timedelta(days=1)


def week_start(day: dt.date) -> dt.date:
    """The Sunday that starts *day*'s week: weeks run Sunday to Saturday (the owner, task 1622)."""
    return day - dt.timedelta(days=(day.weekday() + 1) % 7)


def _midnight(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.min, tzinfo=local_tz())


def _when(text: str | dt.datetime) -> dt.datetime:
    """An ISO time as Eastern time (a time without an offset is Eastern wall-clock time)."""
    t = dt.datetime.fromisoformat(text) if isinstance(text, str) else text
    return t.replace(tzinfo=local_tz()) if t.tzinfo is None else t.astimezone(local_tz())


def _iso(t: dt.datetime) -> str:
    return t.astimezone(local_tz()).isoformat()


def _occurrences(job: dict, start: dt.datetime, end: dt.datetime) -> list[dt.datetime]:
    out = []
    for text in (job["detail"] or {}).get("occurrences") or []:
        try:
            t = _when(text)
        except (TypeError, ValueError):
            continue
        if start <= t < end:
            out.append(t)
    return out


def _job_ok(job: dict) -> bool:
    return not job["failure_streak"] and (job["last_status"] or "ok") not in ("error", "failed", "failure")


def build(store: CalendarStore, start: dt.datetime, end: dt.datetime, granularity: str = "day",
          lane: str | None = None, now: dt.datetime | None = None) -> dict:
    """The calendar data for [start, end) in the shape of docs/CALENDAR.md "Endpoint" (plus ``live``: running and
    queued counts). *lane* limits tasks to one assignee; jobs and quota resets are not lane-bound."""
    now = (now or dt.datetime.now(local_tz())).astimezone(local_tz())
    lane = lane or None

    by_day: dict[dt.date, dict] = {}
    projects: dict[dt.date, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in store.done_daily(start, end):
        if lane and r["lane"] != lane:
            continue
        d = by_day.setdefault(r["day"], {"day": r["day"].isoformat(), "done": 0, "by_lane": {}, "top_projects": [],
                                         "cost_usd": 0.0})
        d["done"] += r["n"]
        d["cost_usd"] = round(d["cost_usd"] + float(r["cost_usd"] or 0), 4)
        d["by_lane"][r["lane"]] = d["by_lane"].get(r["lane"], 0) + r["n"]
        if r["project"]:
            projects[r["day"]][r["project"]] += r["n"]
    for day, d in by_day.items():
        ranked = sorted(projects[day].items(), key=lambda kv: (-kv[1], kv[0]))
        d["top_projects"] = [name for name, _ in ranked[:2]]
        d["by_lane"] = dict(sorted(d["by_lane"].items(), key=lambda kv: (-kv[1], kv[0])))

    events: list[dict] = []
    dated = [r for r in store.dated(start, end) if r["status"] != "done" and (not lane or r["lane"] == lane)]
    twice = {(r["id"], key, _when(r[key]).date()) for r in dated for key in ("start_after", "due_at") if r[key]}
    copies = store.lane_copies([r["id"] for r in dated])
    for r in dated:
        for kind, key in (("plan", "start_after"), ("due", "due_at")):
            t = r[key]
            if t is not None and start <= t < end:
                if (copies.get(r["id"]), key, _when(t).date()) in twice:
                    continue  # a lane's copy: its main task has the same date
                events.append({"at": _iso(t), "kind": kind, "label": f"#{r['id']} {r['title']}", "task_id": r["id"],
                               "job_id": None, "lane": r["lane"]})

    jobs: list[dict] = []
    for j in store.jobs():
        detail = j["detail"] or {}
        freq = detail.get("freq") or ("once" if j["one_shot"] else None)
        if freq in ("high", "hourly", "daily"):
            per_day = detail.get("runs_per_day") or {"hourly": 24, "daily": 1}.get(freq, 0)
            jobs.append({"host": j["host"], "freq": freq, "runs_per_day": per_day, "ok": _job_ok(j)})
        kind = {"once": "once", "weekly": "weekly", "monthly": "weekly", "daily": "daily", "hourly": "hourly"}.get(freq)
        if kind is None:
            continue  # "high" has no occurrences; a job the collector did not classify is not guessed at
        times = _occurrences(j, start, end)
        if kind == "once" and not times and j["next_run_at"] and start <= j["next_run_at"] < end:
            times = [_when(j["next_run_at"])]
        for t in times:
            events.append({"at": _iso(t), "kind": kind, "label": j["name"], "task_id": None, "job_id": j["id"],
                           "lane": None})

    q = quota.quota_events(start, end, now)
    for e in q["events"]:
        used = f" · {e['used_pct']:.0f} % used" if e.get("used_pct") is not None else ""
        events.append({"at": _iso(e["at"]), "kind": "quota", "label": f"{e['provider']} {e['window']} reset{used}",
                       "task_id": None, "job_id": None, "lane": None})
    events.sort(key=lambda e: e["at"])

    runs = []
    if granularity == "hour":
        for r in store.runs(start, end):
            if lane and r["lane"] != lane:
                continue
            runs.append({"id": r["id"], "title": r["title"], "lane": r["lane"], "start": _iso(r["started_at"]),
                         "end": _iso(r["ended_at"]) if r["ended_at"] else None, "running": r["ended_at"] is None})

    return {"now": _iso(now), "tz": local_tz().key, "days": [by_day[d] for d in sorted(by_day)], "runs": runs,
            "events": events, "jobs": jobs, "quota": {"stale": q["stale"]}, "live": store.live(lane)}


@router.get("/api/calendar")
def api_calendar(db: Db, from_: Annotated[str | None, Query(alias="from")] = None, to: str | None = None,
                 granularity: str = "day", lane: str | None = None):
    if granularity not in MAX_DAYS:
        raise HTTPException(400, "granularity must be day or hour")
    try:
        if from_ is None:
            today = dt.datetime.now(local_tz()).date()
            start = _midnight(today.replace(day=1))
        else:
            start = _when(from_)
        end = _when(to) if to else start + dt.timedelta(days=31)
    except ValueError:
        raise HTTPException(400, "from and to must be ISO dates or times") from None
    if end <= start or end - start > dt.timedelta(days=MAX_DAYS[granularity]):
        raise HTTPException(400, f"the range must be 1 to {MAX_DAYS[granularity]} days")
    return JSONResponse(build(CalendarStore(db), start, end, granularity, lane or None))


# -- month page ----------------------------------------------------------------------------------------------------


def parse_show(text: str | None) -> frozenset[str]:
    """The toggles that are on: no ``show`` parameter means the defaults, ``show=none`` means all off."""
    if text is None:
        return DEFAULT_SHOW
    return frozenset(part for part in text.split(",") if part in {key for key, _, _ in FLAGS})


def show_param(show: frozenset[str]) -> str | None:
    if show == DEFAULT_SHOW:
        return None
    return ",".join(key for key, _, _ in FLAGS if key in show) or "none"


def _query(show: frozenset[str], lane: str | None) -> str:
    params = {}
    if (s := show_param(show)) is not None:
        params["show"] = s
    if lane:
        params["lane"] = lane
    return f"?{urlencode(params)}" if params else ""


def month_url(year: int, month: int, show: frozenset[str], lane: str | None) -> str:
    return f"/calendar/month/{year:04d}-{month:02d}{_query(show, lane)}"


def week_url(day: dt.date, show: frozenset[str], lane: str | None) -> str:
    return f"/calendar/week/{week_start(day).isoformat()}{_query(show, lane)}"


def day_url(day: dt.date, show: frozenset[str], lane: str | None) -> str:
    return f"/calendar/day/{day.isoformat()}{_query(show, lane)}"


def agenda_url(show: frozenset[str], lane: str | None) -> str:
    return f"/calendar/agenda{_query(show, lane)}"


def chrome(current: str, anchor: dt.date, show: frozenset[str], lane: str | None, url, lanes: Lanes) -> dict:
    """What the four views share above their content: the Month | Week | Day | Agenda switcher and the Show menu.
    *url(show, lane)* is this view's own address; *anchor* is the date the other views open on."""
    views = [{"key": "month", "label": "Month", "href": month_url(anchor.year, anchor.month, show, lane)},
             {"key": "week", "label": "Week", "href": week_url(anchor, show, lane)},
             {"key": "day", "label": "Day", "href": day_url(anchor, show, lane)},
             {"key": "agenda", "label": "Agenda", "href": agenda_url(show, lane)}]
    for v in views:
        v["current"] = v["key"] == current
    both_pd = "plan" in show and "due" in show
    show_items = [
        {"key": "plan_due", "label": "Planned starts and due dates", "on": both_pd,
         "href": url(show - {"plan", "due"} if both_pd else show | {"plan", "due"}, lane)},
        {"key": "quota", "label": "Weekly quota resets", "on": "quota" in show, "href": url(show ^ {"quota"}, lane)},
        {"key": "every", "label": "Routine jobs, every run", "on": "every" in show,
         "href": url(show ^ {"every"}, lane)},
        {"key": "5h", "label": "5-hour quota resets", "on": "5h" in show, "href": url(show ^ {"5h"}, lane)},
    ]
    show_diffs = (
        int(not both_pd)
        + int("quota" not in show)
        + int("every" in show)
        + int("5h" in show)
        + int(lane is not None)
        + int(bool((show ^ DEFAULT_SHOW) & {"done", "running", "notable"}))
    )
    menu = [{"key": k, "label": label, "colour": c, "on": k == lane, "href": url(show, k)}
            for k, label, c in lanes.order]
    if lane and lane not in lanes:
        menu.append({"key": lane, "label": lanes.label(lane), "colour": OTHER_COLOUR, "on": True,
                     "href": url(show, lane)})
    return {"views": views, "show_items": show_items, "show_diffs": show_diffs, "lanes": menu, "lane": lane,
            "lane_label": lanes.label(lane), "all_lanes_href": url(show, None)}


def _shift(year: int, month: int, by: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + by
    return index // 12, index % 12 + 1


def _hm(iso: str) -> str:
    return _when(iso).strftime("%H:%M")


def _named(lanes: Lanes, key: str | None) -> str:
    """A tooltip's name for a lane: the label, followed by the key when they differ."""
    label = lanes.label(key)
    return f"{label} ({key})" if key and label != key else label


def _count(n: int) -> str:
    return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(n)


def _is_5h_quota(event: dict) -> bool:
    return event["kind"] == "quota" and "5h reset" in event["label"]


def _wanted_event(event: dict, show: frozenset[str], now: dt.datetime | None = None) -> bool:
    """Whether *event* belongs in month/strip/phone-card entries for *show* (and at or after *now* when set)."""
    kind = event["kind"]
    if kind == "quota":
        ok = ("5h" in show) if _is_5h_quota(event) else ("quota" in show)
        return ok and (now is None or _when(event["at"]) >= now)
    wanted = {"due": "due" in show, "plan": "plan" in show, "once": "notable" in show}
    if not wanted.get(kind):
        return False
    return now is None or _when(event["at"]) >= now


def _merge_day_entries(day_events: list[dict], show: frozenset[str], now: dt.datetime | None = None) -> list[dict]:
    """Build display entries for one day, merging a task's start and due on the same day into one entry."""
    grouped: OrderedDict[tuple, list[dict]] = OrderedDict()
    for idx, e in enumerate(day_events):
        if not _wanted_event(e, show, now):
            continue
        key = ("task", e["task_id"]) if e["task_id"] else ("ev", idx)
        grouped.setdefault(key, []).append(e)
    out = []
    for group in grouped.values():
        first = group[0]
        kinds = {e["kind"] for e in group}
        tid, jid = first["task_id"], first["job_id"]
        label = re.sub(r"^#\d+\s+", "", first["label"]) if tid else first["label"]
        href = f"/task/{tid}" if tid else f"/scheduled/{jid}" if jid else None
        if kinds == {"plan", "due"}:
            plan_ev = next(e for e in group if e["kind"] == "plan")
            due_ev = next(e for e in group if e["kind"] == "due")
            time = _hm(plan_ev["at"])
            due_hm = _hm(due_ev["at"])
            cell_time, sub, css = f"{time} (due {due_hm})", f"due {due_hm}", "plan"
        elif kinds == {"due"}:
            time = f"due {_hm(first['at'])}"
            cell_time, sub, css = time, "", "due"
        else:
            time = _hm(first["at"])
            cell_time, sub = time, ""
            css = "plan" if first["kind"] == "plan" else "once" if first["kind"] == "once" else "quota"
        out.append({"css": css, "time": time, "cell_time": cell_time, "sub": sub, "text": label, "href": href})
    return out


def _routine_jobs_count(day_events: list[dict], now: dt.datetime | None = None) -> int:
    """Count daily and weekly routine job occurrences on a day (at or after *now* when set)."""
    return sum(1 for e in day_events if e["kind"] in ("daily", "weekly")
               and (now is None or _when(e["at"]) >= now))


def _running_now(store: CalendarStore, lane: str | None) -> list[dict]:
    """Running tasks as Live counts them (excluding quiet ones)."""
    db = getattr(store, "_db", None)
    if db is None:
        return []
    cards = live_db.store(db).data().get("cards", [])
    return [{"id": c["id"], "title": c["title"], "href": f"/task/{c['id']}"}
            for c in cards if c["state"] == "running" and not c["quiet"] and (not lane or c["lane"] == lane)]


def _owner_due(store: CalendarStore, owner_key: str | None, now: dt.datetime) -> list[dict]:
    """The owner's next three due dates from open tasks."""
    db = getattr(store, "_db", None)
    if db is None or not owner_key:
        return []
    rows = db._all(
        "SELECT id, title, due_at FROM agent_tasks"
        " WHERE assignee = %s AND due_at IS NOT NULL AND due_at >= %s AND status NOT IN ('done', 'cancelled')"
        " ORDER BY due_at, id LIMIT 3", (owner_key, now))
    out = []
    for r in rows:
        due_local = r["due_at"].astimezone(local_tz())
        out.append({"id": r["id"], "title": r["title"], "date": f"{due_local:%b} {due_local.day}",
                    "href": f"/task/{r['id']}"})
    return out


def today_strip_context(store: CalendarStore, now: dt.datetime, events: dict[dt.date, list[dict]],
                        show: frozenset[str], lane: str | None, owner_key: str | None,
                        done_today: int | None = None) -> dict:
    """The four-part Today strip shown on Month, Week and Day when the view holds today."""
    today = now.date()
    if done_today is None:
        rows = store.done_daily(_midnight(today), _midnight(today + ONE_DAY))
        done_today = sum(r["n"] for r in rows if not lane or r["lane"] == lane)
    params = {"done_on": today.isoformat()}
    if lane:
        params["assignee"] = lane
    day_evs = events.get(today, [])
    return {
        "date_label": f"{today:%a, %b} {today.day}",
        "done": done_today,
        "done_href": f"/list?{urlencode(params)}",
        "jobs_left": _routine_jobs_count(day_evs, now),
        "running": _running_now(store, lane),
        "starts": _merge_day_entries(day_evs, show, now),
        "owner_due": _owner_due(store, owner_key, now),
    }


def month_context(store: CalendarStore, year: int, month: int, show: frozenset[str], lane: str | None,
                  now: dt.datetime | None = None, *, lanes: Lanes, owner_key: str | None = None) -> dict:
    now = (now or dt.datetime.now(local_tz())).astimezone(local_tz())
    today = now.date()
    first = dt.date(year, month, 1)
    last = dt.date(year, month, pycal.monthrange(year, month)[1])
    grid_start = week_start(first)
    grid_end = week_start(last) + dt.timedelta(days=6)  # a Saturday
    is_current = (year, month) == (today.year, today.month)
    fetch_end = max(grid_end, today + dt.timedelta(days=7)) if is_current else grid_end
    data = build(store, _midnight(grid_start), _midnight(fetch_end + ONE_DAY), "day", lane, now)

    done = {dt.date.fromisoformat(d["day"]): d for d in data["days"]}
    top = max((d["done"] for d in done.values()), default=0)
    in_month_top = max((d["done"] for day, d in done.items() if day.month == month), default=0)
    events: dict[dt.date, list[dict]] = defaultdict(list)
    for e in data["events"]:
        events[_when(e["at"]).date()].append(e)
    high_runs = sum(j["runs_per_day"] for j in data["jobs"] if j["freq"] == "high")

    def list_link(day: dt.date, lane_key: str | None = None) -> str:
        params = {"done_on": day.isoformat()}
        if lane_key or lane:
            params["assignee"] = lane_key or lane
        return f"/list?{urlencode(params)}"

    cells = []
    seen_lanes: set[str] = set()
    day = grid_start
    while day <= grid_end:
        kind = "past" if day < today else "today" if day == today else "future"
        cell = {"date": day, "iso": day.isoformat(), "kind": kind, "out": day.month != month,
                "dow": f"{day:%a}",
                "mon": f"{day:%b} " if day.day == 1 or day == grid_start else "",
                "day_num": str(day.day),
                "href": day_url(day, show, lane),
                "n": None, "heat": 0, "is_best": False, "segments": [], "chips": [], "more": 0,
                "today_summary": "", "jobs_text": "", "jobline": ""}
        d = done.get(day) if "done" in show else None
        if kind == "past" and "done" in show:
            cell["n"] = d["done"] if d else 0
            if d:
                cell["heat"] = round(20 * d["done"] / top) if top else 0
                cell["is_best"] = d["done"] == in_month_top and in_month_top > 0 and day.month == month
                cell["count_href"] = list_link(day)
                for k, n in d["by_lane"].items():
                    seen_lanes.add(k)
                    cell["segments"].append({"n": n, "colour": lanes.colour(k), "href": list_link(day, k),
                                             "title": f"{_named(lanes, k)} {n}"})
        if kind == "today":
            starts_n = len(_merge_day_entries(events.get(day, []), show, now))
            jobs_n = _routine_jobs_count(events.get(day, []), now)
            parts = ([f"{starts_n} start"] if starts_n else []) + (
                [f"{jobs_n} job{'s' if jobs_n != 1 else ''}"] if jobs_n else [])
            cell["today_summary"] = ", ".join(parts)
        if kind == "future":
            entries = _merge_day_entries(events.get(day, []), show, now)
            cell["chips"] = entries[:MAX_CHIPS]
            cell["more"] = max(len(entries) - MAX_CHIPS, 0)
            jobs_n = _routine_jobs_count(events.get(day, []))
            cell["jobs_text"] = f"{jobs_n} job{'s' if jobs_n != 1 else ''}" if jobs_n else ""
        if kind != "past" and "every" in show:
            nightly = sum(e["kind"] == "daily" for e in events.get(day, []))
            runs = high_runs + sum(e["kind"] == "hourly" for e in events.get(day, []))
            parts = ([f"{nightly} daily"] if nightly else []) + ([f"~{_count(runs)} timer runs"] if runs else [])
            cell["jobline"] = "↻ " + " · ".join(parts) if parts else ""
        cells.append(cell)
        day += ONE_DAY

    weeks = [cells[i:i + 7] for i in range(0, len(cells), 7)]
    legend_lanes = [{"key": k, "label": lbl, "colour": c} for k, lbl, c in lanes.order if k in seen_lanes]
    for k in sorted(seen_lanes):
        if k not in lanes:
            legend_lanes.append({"key": k, "label": lanes.label(k), "colour": OTHER_COLOUR})

    next_days = []
    if is_current:
        for offset in range(1, 8):
            nd = today + dt.timedelta(days=offset)
            d_evs = events.get(nd, [])
            jobs_n = _routine_jobs_count(d_evs)
            next_days.append({
                "iso": nd.isoformat(),
                "label": f"{nd:%a %b} {nd.day}",
                "href": day_url(nd, show, lane),
                "jobs_text": f"{jobs_n} routine job{'s' if jobs_n != 1 else ''}" if jobs_n else "",
                "entries": _merge_day_entries(d_evs, show, now),
            })

    today_done = done[today]["done"] if today in done else 0
    today_strip = (
        today_strip_context(store, now, events, show, lane, owner_key, done_today=today_done) if is_current else None
    )

    prev, nxt = _shift(year, month, -1), _shift(year, month, 1)
    anchor = today if is_current else first
    chrome_ = chrome("month", anchor, show, lane, lambda sh, ln: month_url(year, month, sh, ln), lanes)
    return {"weeks": weeks, "weekdays": [c["dow"] for c in weeks[0]], **chrome_, "show": show,
            "stale": data["quota"]["stale"],
            "range": f"{first:%B %Y}",
            "best_label": f"a {first:%B} high",
            "prev_href": month_url(*prev, show, lane),
            "next_href": month_url(*nxt, show, lane), "prev_label": "Previous month", "next_label": "Next month",
            "is_current": is_current,
            "today_strip": today_strip,
            "next_days": next_days,
            "legend_lanes": legend_lanes}


def _render(request: Request, db: Database, reg: Registry, year: int, month: int):
    show = parse_show(request.query_params.get("show"))
    lane = request.query_params.get("lane", "").strip() or None
    ctx = {**page_context(request, "calendar"),
           **month_context(CalendarStore(db), year, month, show, lane,
                            lanes=lanes_of(reg.calendar_lanes, reg.label), owner_key=reg.owner_key)}
    return templates.TemplateResponse(request, "calendar/month.html", ctx)


@router.get("/calendar", response_class=HTMLResponse)
def calendar_page(request: Request, db: Db, reg: Reg):
    today = dt.datetime.now(local_tz()).date()
    return _render(request, db, reg, today.year, today.month)


@router.get("/calendar/month/{ym}", response_class=HTMLResponse)
def calendar_month(ym: str, request: Request, db: Db, reg: Reg):
    try:
        year, month = (int(part) for part in ym.split("-"))
        dt.date(year, month, 1)
        if len(ym) != 7 or year < 2000:
            raise ValueError(ym)
    except ValueError:
        raise HTTPException(404, "no such month") from None
    return _render(request, db, reg, year, month)


# -- timeline (week and day, tasks 1565 and 1566) --------------------------------------------------------------------

# Nominal track widths in px: the track is fluid, but packing and "wide enough for a label" need a width to reason
# about. They are also the track's min-width, so on a phone the timeline scrolls inside its own box.
NOMINAL = {"week": 960, "day": 720}
TRACKS = {"week": (7, 7), "day": (6, 17)}  # (max tracks per lane, bar height px)
LABEL_MIN_PX = 70
MARKER_PX = 10
MARKER_PITCH = 14
FLIP_FROM = 80.0  # a marker this far right (percent) gets its label on the left
OTHER = "other"
FAILED = ("error", "failed", "failure")
GLYPH = {"plan": "▷", "due": "⚑", "once": "◆", "weekly": "↻", "monthly": "↻"}


def _pack(spans: list[tuple[float, float]], cap: int | None = None) -> tuple[list[int | None], int]:
    """Greedy packing of (x0, x1) spans into tracks: the track index of each span (None when all *cap* tracks are
    taken) and the number of tracks used."""
    ends: list[float] = []
    slots: list[int | None] = [None] * len(spans)
    for i in sorted(range(len(spans)), key=lambda k: spans[k]):
        x0, x1 = spans[i]
        for t, end in enumerate(ends):
            if end <= x0:
                ends[t] = x1
                slots[i] = t
                break
        else:
            if cap is None or len(ends) < cap:
                ends.append(x1)
                slots[i] = len(ends) - 1
    return slots, len(ends)


def _lane_key(lane: str | None, lanes: Lanes) -> str:
    return lane if lane in lanes else OTHER


def _short(text: str, limit: int = 46) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _fmt_when(t: dt.datetime, now: dt.datetime) -> str:
    return f"{t:%H:%M}" if t.date() == now.date() else f"{t:%a %H:%M}"


def _duration(seconds: float) -> str:
    minutes = seconds / 60
    return "–" if seconds <= 0 else f"{minutes:.0f} min" if minutes < 90 else f"{minutes / 60:.1f} h"


def _axis(start: dt.datetime, end: dt.datetime, mode: str) -> list[dict]:
    span = (end - start).total_seconds()
    pct = lambda t: round(100 * (t - start).total_seconds() / span, 3)  # noqa: E731
    ticks: list[dict] = []
    if mode == "week":
        day = start.date()
        while _midnight(day) < end:
            t = _midnight(day)
            ticks.append({"pct": pct(t), "text": f"{t:%a %b} {t.day}", "end": False})
            day += ONE_DAY
        return ticks
    # day: every 3 h on the clock inside the window, then the window end flush right
    t = _midnight(start.date())
    while t < end:
        if t >= start:
            ticks.append({"pct": pct(t), "text": f"{t:%a %H:%M}" if t.hour == 0 or not ticks else f"{t:%H:%M}",
                          "end": False})
        t = (t + dt.timedelta(hours=3)).replace(minute=0)  # hour arithmetic on the wall clock
    if ticks and ticks[-1]["pct"] >= 94:  # the end label needs room: it replaces a tick right at the edge
        ticks.pop()
    ticks.append({"pct": 100.0, "text": f"{end:%a %H:%M}", "end": True})
    return ticks


def timeline_context(data: dict, jobs: list[dict], start: dt.datetime, end: dt.datetime, now: dt.datetime,
                     show: frozenset[str], lane: str | None, mode: str, *, lanes: Lanes) -> dict:
    """Everything `_timeline.html` draws, positions as percentages of the window computed here.
    *data* is ``build(..., "hour")`` for (a range that holds) [start, end); *jobs* is ``store.jobs()``."""
    span = (end - start).total_seconds()
    nominal = NOMINAL[mode]
    cap, th = TRACKS[mode]
    to_pct = lambda t: round(100 * (min(max(t, start), end) - start).total_seconds() / span, 3)  # noqa: E731
    to_px = lambda t: (min(max(t, start), end) - start).total_seconds() / span * nominal  # noqa: E731
    in_window = lambda t: start <= t < end  # noqa: E731
    lane_keys = [k for k, _, _ in lanes.order]
    runs, markers = defaultdict(list), defaultdict(list)
    for r in data["runs"]:
        runs[_lane_key(r["lane"], lanes)].append(r)
    for e in data["events"]:
        if e["kind"] in ("plan", "due"):
            t = _when(e["at"])
            if in_window(t) and e["kind"] in show:
                markers[_lane_key(e["lane"], lanes)].append((t, e))
    if runs.get(OTHER) or markers.get(OTHER):
        lane_keys.append(OTHER)
    if lane:
        lane_keys = [_lane_key(lane, lanes)]

    now_in = in_window(now)
    lane_rows = []
    for key in lane_keys:
        colour = lanes.colour(key)
        label = lanes.label(key) if key != OTHER else (lanes.label(lane) or "Other")
        bars, spans = [], []
        for r in runs.get(key, []):
            s = _when(r["start"])
            e = now if r["running"] else _when(r["end"])
            if e < start or s >= end or (r["running"] and "running" not in show) \
                    or (not r["running"] and "done" not in show):
                continue
            x0, x1 = to_px(s), to_px(max(e, s))
            wpx = max(x1 - x0, 2.0)
            bars.append({"r": r, "s": s, "e": e, "left": to_pct(s), "w": max(round(to_pct(e) - to_pct(s), 3), 0),
                         "wpx": wpx, "clip": s < start})
            spans.append((x0, x0 + wpx + 1))
        slots, ntracks = _pack(spans, cap)
        out_bars, over = [], 0
        for b, slot in zip(bars, slots, strict=True):
            if slot is None:
                over += 1
                continue
            r = b["r"]
            when = f"{_fmt_when(b['s'], now)} → " + ("now" if r["running"] else _fmt_when(b["e"], now))
            out_bars.append({"left": b["left"], "width": b["w"], "top": 4 + slot * th, "h": th - 2,
                             "href": f"/task/{r['id']}", "running": r["running"], "clip": b["clip"],
                             "title": f"#{r['id']} {r['title']} · {when}",
                             "label": f"#{r['id']} {r['title']}" if mode == "day" and b["wpx"] > LABEL_MIN_PX else ""})
        bars_h = ntracks * th + 8 if ntracks else 0

        # planned starts (first marker track) and due dates (second track); markers still ahead sit on the top
        # tracks, where no bar can be (running bars end at now); markers already past go below the bars
        groups = {"ahead": [], "past": []}
        for t, e in sorted(markers.get(key, []), key=lambda m: m[0]):
            due = "due " if e["kind"] == "due" else ""
            text = f"{GLYPH[e['kind']]} {_short(e['label'])} · {due}{_fmt_when(t, now)}"
            lw = len(text) * 5.8 + 8
            flip = to_pct(t) > FLIP_FROM
            x = to_px(t)
            span_px = (x - lw - 5, x + MARKER_PX) if flip else (x, x + MARKER_PX + 5 + lw)
            groups["ahead" if t >= now else "past"].append(
                {"e": e, "t": t, "text": text, "flip": flip, "span": span_px})
        out_markers, group_h = [], {"ahead": 0, "past": 0}
        mover = 0
        for gname, items in groups.items():
            base = 3 if gname == "ahead" else (bars_h or 3)
            plan = [m for m in items if m["e"]["kind"] == "plan"]
            due = [m for m in items if m["e"]["kind"] == "due"]
            p_slots, p_rows = _pack([m["span"] for m in plan], 3)
            d_slots, d_rows = _pack([m["span"] for m in due], 3)
            offset = max(p_rows, 1)
            for m, slot, row0 in [(m, sl, 0) for m, sl in zip(plan, p_slots, strict=True)] + \
                    [(m, sl, offset) for m, sl in zip(due, d_slots, strict=True)]:
                if slot is None:
                    mover += 1
                    continue
                out_markers.append({"left": to_pct(m["t"]), "top": base + (row0 + slot) * MARKER_PITCH,
                                    "kind": m["e"]["kind"], "flip": m["flip"], "text": m["text"],
                                    "href": f"/task/{m['e']['task_id']}", "ahead": gname == "ahead"})
            rows = (offset + d_rows) if due else p_rows
            group_h[gname] = base + rows * MARKER_PITCH + 3 if items else 0
        height = max(bars_h, group_h["ahead"], group_h["past"], 22)
        stacked = over + mover
        lane_rows.append({"key": key, "title": key if key != OTHER else lane, "label": label, "colour": colour,
                          "bars": out_bars, "markers": out_markers, "height": height, "runs": len(bars),
                          "stacked": stacked,
                          "href": f"/list?{urlencode({'assignee': key})}" if key != OTHER else None})

    return {"mode": mode, "nominal": nominal, "axis": _axis(start, end, mode), "lanes": lane_rows,
            "now": {"pct": to_pct(now), "text": f"now {now:%H:%M}",
                    "edge": "r" if to_pct(now) > 92 else "l" if to_pct(now) < 8 else ""} if now_in else None,
            "future": {"left": to_pct(now) if now_in else 0, "width": round(100 - to_pct(now), 3) if now_in else 100}
            if end > now else None,
            **job_rows(data, jobs, start, end, now, show, mode, to_pct, to_px)}


def job_rows(data: dict, jobs: list[dict], start, end, now, show, mode, to_pct, to_px) -> dict:
    """The Scheduled jobs rows and the Subscriptions row of the timeline."""
    rows = []
    high = [j for j in data["jobs"] if j["freq"] == "high"]
    if high:
        per_day = sum(j["runs_per_day"] for j in high)
        bad = sum(not j["ok"] for j in high)
        state = "all ok" if not bad else f"{bad} failing"
        rows.append({"kind": "band", "name": "Every 1–15 min", "sub": f"{len(high)} jobs",
                     "text": f"≈ {per_day:,.0f} runs/day · {state}", "bad": bool(bad)})

    ticks, seen = [], set()

    def tick(t: dt.datetime, job_id: int, name: str, fail: bool):
        if not start <= t < end:
            return
        key = (round(to_pct(t), 1), fail)
        if key in seen:
            return
        seen.add(key)
        ticks.append({"left": to_pct(t), "future": t > now, "fail": fail, "href": f"/scheduled/{job_id}",
                      "title": f"{name} · {_fmt_when(t, now)}"})

    ticking = set()
    for e in data["events"]:
        if e["kind"] in ("hourly", "daily") and e["job_id"]:
            ticking.add(e["job_id"])
            tick(_when(e["at"]), e["job_id"], e["label"], False)
    for j in jobs:
        freq = (j["detail"] or {}).get("freq")
        if freq not in ("hourly", "daily"):
            continue
        ticking.add(j["id"])
        last = j["last_run_at"]
        if last is not None and start <= (t := _when(last)) < min(end, now + dt.timedelta(seconds=1)):
            tick(t, j["id"], j["name"], (j["last_status"] or "") in FAILED)
    if ticks:
        rows.append({"kind": "ticks", "name": "Hourly + daily", "sub": f"{len(ticking)} jobs", "ticks": ticks})

    chips = []
    if "notable" in show:
        for e in data["events"]:
            if e["kind"] in ("once", "weekly") and (t := _when(e["at"])) and start <= t < end:
                text = f"{GLYPH[e['kind']]} {_short(e['label'], 40)} · {_fmt_when(t, now)}"
                chips.append({"t": t, "kind": e["kind"], "text": text, "href": f"/scheduled/{e['job_id']}"})
    if chips:
        placed = []
        for c in chips:
            lw = len(c["text"]) * 5.8 + 14
            flip = to_pct(c["t"]) > FLIP_FROM
            x = to_px(c["t"])
            placed.append({**c, "left": to_pct(c["t"]), "flip": flip, "span": (x - lw, x) if flip else (x, x + lw)})
        slots, n = _pack([c["span"] for c in placed], 3)
        items = [{**c, "top": 3 + slot * 20} for c, slot in zip(placed, slots, strict=True) if slot is not None]
        rows.append({"kind": "chips", "name": "Weekly / one-off", "sub": f"{len(chips)} in view", "chips": items,
                     "height": n * 20 + 6, "stacked": len(placed) - len(items)})

    subs = None
    if "quota" in show or "5h" in show:
        marks = []
        for e in sorted((e for e in data["events"] if e["kind"] == "quota"), key=lambda e: e["at"]):
            if "quota" not in show and not _is_5h_quota(e):
                continue
            t = _when(e["at"])
            if not start <= t < end:
                continue
            text = f"{e['label']} · {_fmt_when(t, now)}"
            lw = len(text) * 5.8 + 8
            x = to_px(t)
            right = (x, x + MARKER_PX + 5 + lw)
            # a past reset's label must not cross the now line, a late one must not run off the right edge
            crosses_now = t < now and right[1] > to_px(now)
            flip = to_pct(t) > FLIP_FROM or crosses_now
            fits = not flip or x - lw - 5 >= 0  # no room on the left either: marker only, label in the tooltip
            marks.append({"t": t, "text": text, "left": to_pct(t), "flip": flip, "past": t < now, "fits": fits,
                          "span": (x - lw - 5, x + MARKER_PX) if flip else right})
        # every reset keeps its marker (on the first line); a label is shown only where it fits, else it is the
        # marker's tooltip. Future resets claim label space first.
        fitting = [i for i in range(len(marks)) if marks[i]["fits"]]
        order = sorted(fitting, key=lambda i: (marks[i]["past"], marks[i]["t"]))
        slots, n = _pack([marks[i]["span"] for i in order], 3)
        slot_of = {i: s for i, s in zip(order, slots, strict=True)}
        marks = [{**m, "top": 3 + (slot_of.get(i) or 0) * MARKER_PITCH, "label": slot_of.get(i) is not None}
                 for i, m in enumerate(marks)]
        subs = {"marks": marks, "height": max(n, 1) * MARKER_PITCH + 6, "stale": data["quota"]["stale"]}
    return {"job_rows": rows, "subs": subs}


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    return 0.0 if not ordered else ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def week_context(store: CalendarStore, day: dt.date, show: frozenset[str], lane: str | None,
                 now: dt.datetime | None = None, *, lanes: Lanes, owner_key: str | None = None) -> dict:
    now = (now or dt.datetime.now(local_tz())).astimezone(local_tz())
    sunday = week_start(day)
    start, end = _midnight(sunday), _midnight(sunday + dt.timedelta(days=7))
    data = build(store, start, end, "hour", lane, now)
    tl = timeline_context(data, store.jobs(), start, end, now, show, lane, "week", lanes=lanes)

    finished = sum(d["done"] for d in data["days"])
    cost = sum(d["cost_usd"] for d in data["days"])
    durations = [(_when(r["end"]) - _when(r["start"])).total_seconds() for r in data["runs"]
                 if not r["running"] and start <= _when(r["end"]) < end]
    ahead = sum(1 for e in data["events"] if e["kind"] in ("due", "plan", "once") and _when(e["at"]) >= now)
    cards = [{"big": f"{finished:,}", "text": "finished this week", "href": None},
             {"big": _duration(_median(durations)) if durations else "–", "text": "median run", "href": None},
             {"big": str(len(_running_now(store, lane))), "text": "running now", "href": None},
             {"big": str(ahead), "text": "dated items ahead", "href": None},
             {"big": f"${cost:,.2f}", "text": "API cost recorded", "href": None}]
    saturday = sunday + dt.timedelta(days=6)
    text = f"{sunday:%b} {sunday.day} – {saturday.day}, {saturday.year}" if sunday.month == saturday.month else \
        f"{sunday:%b} {sunday.day} – {saturday:%b} {saturday.day}, {saturday.year}"
    is_current = sunday == week_start(now.date())
    today_strip = None
    if is_current:
        events_by_day: dict[dt.date, list[dict]] = defaultdict(list)
        for e in data["events"]:
            events_by_day[_when(e["at"]).date()].append(e)
        today_iso = now.date().isoformat()
        done_today = next((d["done"] for d in data["days"] if d["day"] == today_iso), 0)
        today_strip = today_strip_context(store, now, events_by_day, show, lane, owner_key, done_today=done_today)
    url = lambda sh, ln: week_url(sunday, sh, ln)  # noqa: E731
    return {"tl": tl, "cards": cards, **chrome("week", sunday, show, lane, url, lanes), "show": show,
            "range": text, "sub": "each bar is one task run, one row per lane · Eastern time",
            "prev_href": week_url(sunday - dt.timedelta(days=7), show, lane),
            "next_href": week_url(sunday + dt.timedelta(days=7), show, lane), "prev_label": "Previous week",
            "next_label": "Next week",
            "is_current": is_current,
            "today_strip": today_strip,
            "stale": data["quota"]["stale"], "agenda": None}


AGENDA_DAYS = 8
AGENDA_KINDS = {"plan": "plan", "due": "due", "once": "once", "weekly": "rec", "quota": "quota"}


def agenda_context(events: list[dict], start: dt.datetime, show: frozenset[str], now: dt.datetime) -> list[dict]:
    """The next 8 days from *start*, grouped by Eastern day: planned starts, due dates, one-off and weekly jobs,
    quota resets (the same events list the timeline reads)."""
    end = _midnight(start.date() + dt.timedelta(days=AGENDA_DAYS))
    wanted = {"plan": "plan" in show, "due": "due" in show, "once": "notable" in show, "weekly": "notable" in show,
              "quota": "quota" in show or "5h" in show}
    days: dict[dt.date, list[dict]] = defaultdict(list)
    for e in events:
        t = _when(e["at"])
        if not (start <= t < end and wanted.get(e["kind"])):
            continue
        if e["kind"] == "quota" and "quota" not in show and not _is_5h_quota(e):
            continue
        href = f"/task/{e['task_id']}" if e["task_id"] else f"/scheduled/{e['job_id']}" if e["job_id"] else None
        glyph = GLYPH.get(e["kind"], "⟳")
        days[t.date()].append({"css": AGENDA_KINDS[e["kind"]], "time": f"{t:%H:%M}", "text": f"{glyph} {e['label']}",
                               "href": href})
    out = []
    for d in sorted(days):
        name = "Today" if d == now.date() else "Tomorrow" if d == now.date() + ONE_DAY else f"{d:%a %b} {d.day}"
        out.append({"name": name, "iso": d.isoformat(), "rows": days[d]})
    return out


def day_window(day: dt.date, now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    if day == now.date():
        return now - dt.timedelta(hours=12), now + dt.timedelta(hours=24)
    return _midnight(day), _midnight(day + ONE_DAY)


def day_context(store: CalendarStore, day: dt.date, show: frozenset[str], lane: str | None,
                now: dt.datetime | None = None, *, lanes: Lanes, owner_key: str | None = None) -> dict:
    now = (now or dt.datetime.now(local_tz())).astimezone(local_tz())
    start, end = day_window(day, now)
    a_start = max(now, start)
    a_end = _midnight(a_start.date() + dt.timedelta(days=AGENDA_DAYS))
    if a_start <= end:  # today: one query covers the window and the agenda
        data = build(store, start, max(end, a_end), "hour", lane, now)
        events = data["events"]
    else:
        data = build(store, start, end, "hour", lane, now)
        events = build(store, a_start, a_end, "day", lane, now)["events"]
    tl = timeline_context(data, store.jobs(), start, end, now, show, lane, "day", lanes=lanes)
    agenda = agenda_context(events, a_start, show, now)
    today = now.date()
    is_current = day == today
    today_strip = None
    if is_current:
        events_by_day: dict[dt.date, list[dict]] = defaultdict(list)
        for e in events:
            events_by_day[_when(e["at"]).date()].append(e)
        today_strip = today_strip_context(store, now, events_by_day, show, lane, owner_key)
    url = lambda sh, ln: day_url(day, sh, ln)  # noqa: E731
    if day == today:
        sub = "the last 12 hours and the next 24 · bars labelled when wide enough · Eastern time"
    else:
        sub = "midnight to midnight · bars labelled when wide enough · Eastern time"
    return {"tl": tl, "cards": None, **chrome("day", day, show, lane, url, lanes), "show": show,
            "range": f"{day:%a %b} {day.day}, {day.year}", "sub": sub,
            "prev_href": day_url(day - ONE_DAY, show, lane), "next_href": day_url(day + ONE_DAY, show, lane),
            "prev_label": "Previous day", "next_label": "Next day",
            "is_current": is_current, "today_strip": today_strip,
            "stale": data["quota"]["stale"], "agenda": agenda,
            "window": f"{start:%a %H:%M} → {end:%a %H:%M}"}


def _parse_day(text: str) -> dt.date:
    try:
        day = dt.date.fromisoformat(text)
        if len(text) != 10 or day.year < 2000:
            raise ValueError(text)
    except ValueError:
        raise HTTPException(404, "no such date") from None
    return day


def _view(request: Request, name: str, ctx_fn, day: dt.date, db: Database, reg: Registry):
    show = parse_show(request.query_params.get("show"))
    lane = request.query_params.get("lane", "").strip() or None
    ctx = {**page_context(request, "calendar"),
           **ctx_fn(CalendarStore(db), day, show, lane, lanes=lanes_of(reg.calendar_lanes, reg.label),
                    owner_key=reg.owner_key), "view": name}
    return templates.TemplateResponse(request, "calendar/timeline.html", ctx)


@router.get("/calendar/week/{day}", response_class=HTMLResponse)
def calendar_week(day: str, request: Request, db: Db, reg: Reg):
    return _view(request, "week", week_context, _parse_day(day), db, reg)


@router.get("/calendar/day/{day}", response_class=HTMLResponse)
def calendar_day(day: str, request: Request, db: Db, reg: Reg):
    return _view(request, "day", day_context, _parse_day(day), db, reg)
