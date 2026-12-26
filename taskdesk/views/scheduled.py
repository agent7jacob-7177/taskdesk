"""Calendar Agenda and Scheduled jobs (tasks 1517, 2721; docs/SCHEDULED.md, docs/PAGES.md): read only.

GET /calendar/agenda  the next 14 days (planned starts, due dates, overdue first, one-shot and sparse recurring jobs,
                      and quota resets), grouped by day, one entry per task and day, with the Calendar Show menu
                      and lane filter.
GET /scheduled        recurring jobs per host and a link to Agenda (`?removed=1` shows removed jobs).
GET /scheduled/{id}   one job: its fields, linked tasks and its full prompt (systemd/launchd: unit or domain and the
                      command instead of the Hermes-only fields, task 1550).
No forms and no state buttons: changes go through notes and comments. All times in Eastern time.
"""
import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from taskdesk import deps, quota
from taskdesk.db import Database
from taskdesk.flow import short_duration
from taskdesk.registry import Registry
from taskdesk.scheduled_db import ScheduledStore
from taskdesk.ui import page_context, templates
from taskdesk.views.calendar import DEFAULT_SHOW, agenda_url, chrome, lanes_of, parse_show
from taskdesk.views.flow import local_tz

router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]
Reg = Annotated[Registry, Depends(deps.get_registry)]

DAYS = 14
# Recurring jobs whose runs are at least this far apart (less often than daily) are listed in the next 14 days;
# daily and more frequent ones (the nightly backup timers) only in /scheduled, or they would fill "Today" every day.
SPARSE = dt.timedelta(hours=36)
_MAX_ID = 2**63 - 1
SOURCES = {"hermes": "Hermes", "systemd": "systemd", "systemd-user": "systemd (user)", "launchd": "launchd"}
KINDS = {"script": "script", "agent": "agent", "agent-gated": "agent, wakes on change"}
# A job with no last run: Hermes records every run; a systemd timer's last run is empty until it fires after a boot
# (unless Persistent=); launchd keeps no run times at all.
NO_RUN = {"hermes": "never", "systemd": "not since boot", "systemd-user": "not since boot", "launchd": "not recorded"}
# Label of a job in the next 14 days; "systemd (user) job 05:30" did not fit the label column.
JOB_LABEL = {"hermes": "Hermes job", "systemd": "Timer", "systemd-user": "Timer", "launchd": "launchd job"}
# Jobs of other hosts and all timers are read every 5 minutes, so a frequent job's next run is often a few minutes
# in the past when the page renders: that is "now", not "4m ago".
STALE_NEXT = dt.timedelta(minutes=10)


def _now() -> dt.datetime:
    return dt.datetime.now(local_tz())


def hm(t: dt.datetime | None) -> str:
    return t.astimezone(local_tz()).strftime("%H:%M") if t else ""


def day_text(t: dt.datetime | None) -> str:
    """'Tue Dec 23'."""
    if t is None:
        return ""
    t = t.astimezone(local_tz())
    return f"{t:%a %b} {t.day}"


def stamp(t: dt.datetime | None) -> str:
    """'Tue Dec 23, 10:00'."""
    return f"{day_text(t)}, {hm(t)}" if t else ""


def short_day(t: dt.datetime) -> str:
    """'Dec 15'."""
    t = t.astimezone(local_tz())
    return f"{t:%b} {t.day}"


def relative(t: dt.datetime | None, now: dt.datetime) -> str:
    if t is None:
        return "–"
    seconds = (t - now).total_seconds()
    if abs(seconds) < 60:
        return "now"
    text = short_duration(abs(seconds))
    return f"in {text}" if seconds > 0 else f"{text} ago"


def next_text(t: dt.datetime | None, now: dt.datetime) -> str:
    """Relative next run; one that passed within STALE_NEXT is "now" (the row is up to 5 minutes old)."""
    if t is not None and now - STALE_NEXT <= t < now:
        return "now"
    return relative(t, now)


def when(t: dt.datetime, now: dt.datetime) -> str:
    """'14:05' today, otherwise 'Dec 15, 14:05'."""
    return hm(t) if t.astimezone(local_tz()).date() == now.date() else f"{short_day(t)}, {hm(t)}"


def _sparse(last: dt.datetime | None, nxt: dt.datetime, now: dt.datetime) -> bool:
    """Runs less often than daily. With no last run (a timer that has not fired since boot), a next run at least
    SPARSE away still proves it: the time to the next run is never longer than the period."""
    return (nxt - last if last is not None else nxt - now) >= SPARSE


def _group_label(day: dt.date, today: dt.date) -> str:
    if day == today:
        return "Today"
    if day == today + dt.timedelta(days=1):
        return "Tomorrow"
    return f"{day:%a %b} {day.day}"


def _task_entry(task: dict, start: dt.datetime | None, due: dt.datetime | None) -> dict:
    """One agenda row for a task on one day, combining planned start and due date when both land on that day."""
    if start and due:
        return {"at": min(start, due), "kind": "start", "task": task, "text": f"{hm(start)}, due {hm(due)}"}
    if start:
        return {"at": start, "kind": "start", "task": task, "text": f"Starts {hm(start)}"}
    return {"at": due, "kind": "due", "task": task, "text": f"Due {hm(due)}"}


def timeline(store: ScheduledStore, jobs: list[dict], now: dt.datetime, show: frozenset[str] = DEFAULT_SHOW,
             lane: str | None = None) -> tuple[list[dict], bool]:
    """Groups [{label, overdue, items}] for the next 14 days: Overdue first, then one group per day that has entries.
    Returns (groups, quota_stale)."""
    today = now.date()
    tz = now.tzinfo
    end = dt.datetime.combine(today + dt.timedelta(days=DAYS), dt.time.min, tzinfo=tz)
    overdue: list[dict] = []
    by_task_day: dict[tuple[dt.date, int], dict] = {}
    if "plan" in show:
        for t in store.planned_starts(end):
            if lane and t["assignee"] != lane:
                continue
            day = max(t["start_after"].astimezone(tz).date(), today)
            by_task_day.setdefault((day, t["id"]), {"task": t, "start": None, "due": None})["start"] = t["start_after"]
    if "due" in show:
        for t in store.due(end):
            if lane and t["assignee"] != lane:
                continue
            if t["due_at"] < now:
                overdue.append({"at": t["due_at"], "kind": "overdue", "task": t,
                                "text": f"was due {short_day(t['due_at'])}"})
            else:
                day = t["due_at"].astimezone(tz).date()
                by_task_day.setdefault((day, t["id"]), {"task": t, "start": None, "due": None})["due"] = t["due_at"]

    copies = store.lane_copies(sorted({i for _, i in by_task_day}))
    for day, i in list(by_task_day):  # a lane's copy with its main task's date is the same piece of work
        own, main = by_task_day[day, i], by_task_day.get((day, copies.get(i)))
        if main and (main["start"] or not own["start"]) and (main["due"] or not own["due"]):
            del by_task_day[day, i]
    copies = store.lane_copies([o["task"]["id"] for o in overdue])
    late = {o["task"]["id"] for o in overdue}
    overdue = [o for o in overdue if copies.get(o["task"]["id"]) not in late]

    items: list[dict] = [_task_entry(v["task"], v["start"], v["due"]) for v in by_task_day.values()]

    for j in jobs:
        nxt = j["next_run_at"]
        if j["removed_at"] is not None or nxt is None or nxt >= end or j["enabled"] is False:
            continue
        label = JOB_LABEL.get(j["source"], j["source"])
        if j["one_shot"] or _sparse(j["last_run_at"], nxt, now):
            if "notable" not in show:
                continue
            kind = "oneshot" if j["one_shot"] else "recurring"
            items.append({"at": nxt, "kind": kind, "job": j, "text": f"{label} {hm(nxt)}"})
        elif "every" in show:
            items.append({"at": nxt, "kind": "recurring", "job": j, "text": f"{label} {hm(nxt)}"})

    q = quota.quota_events(now, end, now) if ("quota" in show or "5h" in show) else {"stale": False, "events": []}
    for ev in q["events"]:
        is_5h = ev["window"] == "5h"
        if (is_5h and "5h" not in show) or (not is_5h and "quota" not in show):
            continue
        at_local = ev["at"].astimezone(tz)
        if not now <= at_local < end:
            continue
        used = f" · {ev['used_pct']:.0f} % used" if ev.get("used_pct") is not None else ""
        items.append({"at": at_local, "kind": "quota", "text": hm(at_local),
                      "title": f"{ev['provider']} {ev['window']} reset{used}"})

    titles = {}
    ids = sorted({i for it in items if "job" in it for i in it["job"]["task_ids"]})
    for t in store.tasks(ids):
        titles[t["id"]] = t
    for it in items:
        if "job" in it:
            it["chips"] = [titles[i] for i in it["job"]["task_ids"] if i in titles]

    groups = []
    if overdue:
        groups.append({"label": "Overdue", "overdue": True, "items": overdue})
    by_day: dict[dt.date, list[dict]] = {}
    for it in sorted(items, key=lambda x: x["at"]):
        by_day.setdefault(max(it["at"].astimezone(tz).date(), today), []).append(it)
    for day in sorted(by_day):
        groups.append({"label": _group_label(day, today), "overdue": False, "items": by_day[day]})
    return groups, bool(q["stale"])


def host_notes(hosts: list[dict], now: dt.datetime) -> tuple[list[dict], dict]:
    """One line per host and error for reads that failed (a part-time host that is off fails for every source, which
    used to give one warning per source), and {(host, source): ok_at} for the table headings."""
    stale: dict = {}
    failed: dict[tuple[str, str], list[dict]] = {}
    for h in hosts:
        if h["ok"]:
            continue
        stale[(h["host"], h["source"])] = h["ok_at"]
        failed.setdefault((h["host"], h["error"] or "no answer"), []).append(h)
    notes = []
    for (host, error), rows in failed.items():
        oks = [h["ok_at"] for h in rows if h["ok_at"]]
        had = f"showing what it had at {when(max(oks), now)}" if oks else "nothing was read yet"
        sources = ", ".join(SOURCES.get(h["source"], h["source"]) for h in rows)
        notes.append({"host": host, "text": f"{sources}: {error}; {had}"})
    return notes, stale


def tables(jobs: list[dict], stale: dict, now: dt.datetime) -> list[dict]:
    by_host: dict[str, list[dict]] = {}
    for j in jobs:
        if j["one_shot"]:
            continue
        j = dict(j)
        j["source_label"] = SOURCES.get(j["source"], j["source"])
        j["kind_label"] = KINDS.get(j["kind"], j["kind"] or "")
        j["last"] = relative(j["last_run_at"], now) if j["last_run_at"] else NO_RUN.get(j["source"], "never")
        j["next"] = next_text(j["next_run_at"], now)
        j["paused"] = j["enabled"] is False
        j["removed"] = f"removed {short_day(j['removed_at'])}" if j["removed_at"] else ""
        by_host.setdefault(j["host"], []).append(j)
    out = []
    for host, rows in by_host.items():
        asof = [stale[(host, s)] for s in {r["source"] for r in rows} if (host, s) in stale and stale[(host, s)]]
        out.append({"host": host, "jobs": rows, "as_of": hm(min(asof)) if asof else ""})
    return out


@router.get("/calendar/agenda", response_class=HTMLResponse)
def calendar_agenda(request: Request, db: Db, reg: Reg):
    store = ScheduledStore(db)
    now = _now()
    show = parse_show(request.query_params.get("show"))
    lane = request.query_params.get("lane", "").strip() or None
    live = store.jobs(removed=False)
    groups, stale = timeline(store, live, now, show, lane)
    lanes = lanes_of(reg.calendar_lanes, reg.label)
    ctx = {
        **page_context(request, "calendar"),
        **chrome("agenda", now.date(), show, lane, agenda_url, lanes),
        "range": "Next 14 days",
        "prev_href": None, "next_href": None, "prev_label": "", "next_label": "",
        "groups": groups, "stale": stale, "show": show,
        "kinds": {it["kind"] for g in groups for it in g["items"]},
    }
    return templates.TemplateResponse(request, "calendar/agenda.html", ctx)


@router.get("/scheduled", response_class=HTMLResponse)
def scheduled_page(request: Request, db: Db):
    store = ScheduledStore(db)
    now = _now()
    show_removed = request.query_params.get("removed") == "1"
    all_jobs = store.jobs(removed=True)
    live = [j for j in all_jobs if j["removed_at"] is None]
    notes, stale = host_notes(store.hosts(), now)
    host_tables = tables(all_jobs if show_removed else live, stale, now)
    removed_count = len(all_jobs) - len(live)
    ctx = {**page_context(request, "scheduled"), "notes": notes, "host_tables": host_tables,
           "show_removed": show_removed, "removed_count": removed_count,
           "empty": not host_tables and not notes, "now_text": f"{hm(now)} Eastern"}
    return templates.TemplateResponse(request, "scheduled/page.html", ctx)


@router.get("/scheduled/{id}", response_class=HTMLResponse)
def scheduled_job(id: int, request: Request, db: Db):
    store = ScheduledStore(db)
    now = _now()
    job = store.job(id) if 0 < id <= _MAX_ID else None
    if job is None:
        ctx = {**page_context(request, "scheduled"), "job": None}
        return templates.TemplateResponse(request, "scheduled/job.html", ctx, status_code=404)
    monitor = (job["detail"] or {}).get("monitor_last_changed_at")
    ctx = {**page_context(request, "scheduled"), "job": job, "now": now, "tasks": store.tasks(job["task_ids"]),
           "source_label": SOURCES.get(job["source"], job["source"]),
           "kind_label": KINDS.get(job["kind"], job["kind"] or ""), "no_run": NO_RUN.get(job["source"], "never"),
           "next_rel": next_text(job["next_run_at"], now),
           "stamp": stamp, "relative": lambda t: relative(t, now), "monitor_changed": monitor}
    return templates.TemplateResponse(request, "scheduled/job.html", ctx)
