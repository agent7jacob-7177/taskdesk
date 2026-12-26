"""Calendar Agenda and Scheduled jobs (tasks 1517, 2721, 2799; docs/SCHEDULED.md, docs/PAGES.md): read only.

GET /calendar/agenda  the next 14 days (planned starts, due dates, overdue first, one-shot and sparse recurring jobs,
                      and quota resets), grouped by day, one entry per task and day, with the Calendar Show menu
                      and lane filter.
GET /scheduled        summary sentence, host warnings, failed recurring jobs first, then one <details> line per machine
                      without Source/Kind, and a link to removed jobs (`?removed=1`).
GET /scheduled/{id}   one job: its fields (including Source and Kind), linked tasks and its full prompt
                      (systemd/launchd: unit or domain and the command instead of the Hermes-only fields, task 1550).
No forms and no state buttons: changes go through notes and comments. All times in Eastern time.
"""
import datetime as dt
import re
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

_MONTHS = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTH_MAP = {name.lower(): i for i, name in enumerate(_MONTHS) if name}
_DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
_DOW_MAP = {name.lower(): i for i, name in enumerate(_DAYS)}
_CRON_TOKEN = re.compile(r"^(?:\*|\d+|[a-z]{3})(?:-(?:\d+|[a-z]{3}))?(?:/\d+)?$", re.I)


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


def _parse_cron_part(part: str, lo: int, hi: int, names: dict[str, int] | None = None) -> list[int] | None:
    """Parse one comma-separated cron atom (single int, range, or */step) or return None if invalid."""
    if not _CRON_TOKEN.match(part):
        return None

    def atom(tok: str) -> int | None:
        if tok.isdigit():
            v = int(tok)
            return v if lo <= v <= hi else None
        if names and tok.lower() in names:
            return names[tok.lower()]
        return None

    body, _, step_s = part.partition("/")
    step = int(step_s) if step_s else 1
    if step <= 0:
        return None
    if body == "*":
        return list(range(lo, hi + 1, step))
    if "-" in body:
        a_s, _, b_s = body.partition("-")
        a, b = atom(a_s), atom(b_s)
        if a is None or b is None or a > b:
            return None
        return list(range(a, b + 1, step))
    val = atom(body)
    if val is None or step_s:
        return None
    return [val]


def _valid_cron_field(field: str, lo: int, hi: int, names: dict[str, int] | None = None) -> bool:
    return all(_parse_cron_part(p, lo, hi, names) is not None for p in field.split(","))


def _expand_cron_field(field: str, lo: int, hi: int, names: dict[str, int] | None = None) -> list[int] | None:
    out: list[int] = []
    for p in field.split(","):
        vals = _parse_cron_part(p, lo, hi, names)
        if vals is None:
            return None
        out.extend(vals)
    return out


def _describe_dow(field: str) -> str:
    if field == "*":
        return ""
    if "," not in field and "/" not in field and "-" in field:
        vals = _expand_cron_field(field, 0, 7, _DOW_MAP)
        if vals and len(vals) >= 2:
            return f"{_DAYS[vals[0] % 7]}–{_DAYS[vals[-1] % 7]}"
    vals = _expand_cron_field(field, 0, 7, _DOW_MAP)
    if vals:
        seen: list[str] = []
        for v in vals:
            name = _DAYS[v % 7]
            if name not in seen:
                seen.append(name)
        return ", ".join(seen)
    return field


def _describe_time(min_f: str, hour_f: str) -> str:
    if min_f == "*" and hour_f == "*":
        return "every minute"
    if min_f.startswith("*/") and "/" not in hour_f and min_f[2:].isdigit():
        step = int(min_f[2:])
        base = "every minute" if step == 1 else f"every {step} minutes"
        if hour_f == "*":
            return base
        return f"{base}, hours {hour_f}"
    mins = _expand_cron_field(min_f, 0, 59) or []
    if len(mins) == 1:
        m = mins[0]
        if hour_f == "*":
            return "hourly" if m == 0 else f"hourly at :{m:02d}"
        if hour_f.startswith("*/") and hour_f[2:].isdigit():
            step = int(hour_f[2:])
            base = "hourly" if step == 1 else f"every {step} hours"
            return base if m == 0 else f"{base} at :{m:02d}"
        if "," not in hour_f and "/" in hour_f and "-" in hour_f:
            rng, _, step_s = hour_f.partition("/")
            a_s, _, b_s = rng.partition("-")
            if a_s.isdigit() and b_s.isdigit() and step_s.isdigit():
                base = f"every {int(step_s)} hours from {int(a_s):02d}:00 to {int(b_s):02d}:00"
                return base if m == 0 else f"{base} at :{m:02d}"
        hours = _expand_cron_field(hour_f, 0, 23)
        if hours and len(hours) <= 6 and "/" not in hour_f:
            return "at " + ", ".join(f"{h:02d}:{m:02d}" for h in hours)
        return f"hours {hour_f} at :{m:02d}"
    if hour_f == "*":
        return f"minutes {min_f}, every hour"
    return f"minutes {min_f}, hours {hour_f}"


def cron_words(expr: str | None) -> str | None:
    """Turn a 5-field cron expression into plain English words for its tooltip, or None if not cron."""
    fields = (expr or "").strip().split()
    if len(fields) != 5:
        return None
    min_f, hour_f, dom_f, mon_f, dow_f = fields
    if not (
        _valid_cron_field(min_f, 0, 59)
        and _valid_cron_field(hour_f, 0, 23)
        and _valid_cron_field(dom_f, 1, 31)
        and _valid_cron_field(mon_f, 1, 12, _MONTH_MAP)
        and _valid_cron_field(dow_f, 0, 7, _DOW_MAP)
    ):
        return None

    time_part = _describe_time(min_f, hour_f)
    if dom_f == "*" and mon_f == "*" and dow_f == "*":
        return f"every day {time_part}" if time_part.startswith("at ") else time_part

    date_bits: list[str] = []
    if mon_f != "*":
        mons = _expand_cron_field(mon_f, 1, 12, _MONTH_MAP)
        mon_text = ", ".join(_MONTHS[m] for m in mons) if mons else mon_f
        if dom_f != "*" and dom_f.isdigit():
            date_bits.append(f"{mon_text} {int(dom_f)}")
        else:
            date_bits.append(mon_text)
            if dom_f != "*":
                date_bits.append(f"day {dom_f}")
    elif dom_f != "*":
        prefix = "day" if dom_f.isdigit() else "days"
        date_bits.append(f"{prefix} {dom_f} of the month")
    if dow_f != "*":
        date_bits.append(_describe_dow(dow_f))
    where = ", ".join(date_bits)
    return f"{where} {time_part}" if time_part.startswith("at ") else f"{where}, {time_part}"


def is_failed(job: dict) -> bool:
    """Whether a recurring job's last run failed (uses failure_streak, excluding paused and removed jobs)."""
    return (
        not job["one_shot"]
        and job["removed_at"] is None
        and job["enabled"] is not False
        and (job.get("failure_streak") or 0) > 0
    )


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


def machines(jobs: list[dict], stale: dict, now: dt.datetime) -> list[dict]:
    """Build per-machine recurring job groups with summary counts and soonest next run."""
    by_host: dict[str, list[dict]] = {}
    for j in jobs:
        if j["one_shot"]:
            continue
        j = dict(j)
        j["last"] = relative(j["last_run_at"], now) if j["last_run_at"] else NO_RUN.get(j["source"], "never")
        j["next"] = next_text(j["next_run_at"], now)
        j["paused"] = j["enabled"] is False
        j["removed"] = f"removed {short_day(j['removed_at'])}" if j["removed_at"] else ""
        j["failed"] = is_failed(j)
        j["schedule_title"] = cron_words(j["schedule"])
        by_host.setdefault(j["host"], []).append(j)
    out = []
    for host, rows in by_host.items():
        asof = [stale[(host, s)] for s in {r["source"] for r in rows} if (host, s) in stale and stale[(host, s)]]
        upcoming = [
            r["next_run_at"] for r in rows
            if not r["paused"] and not r["removed"] and r["next_run_at"] is not None
            and r["next_run_at"] >= now - STALE_NEXT
        ]
        out.append({
            "host": host,
            "jobs": rows,
            "as_of": hm(min(asof)) if asof else "",
            "failed_count": sum(1 for r in rows if r["failed"]),
            "paused_count": sum(1 for r in rows if r["paused"] and not r["removed"]),
            "soonest": next_text(min(upcoming), now) if upcoming else "",
        })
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
    host_groups = machines(all_jobs if show_removed else live, stale, now)
    failed_jobs = sorted(
        (j for g in host_groups for j in g["jobs"] if j["failed"]),
        key=lambda j: (-(j.get("failure_streak") or 0), j["host"], j["name"].lower(), j["id"]),
    )
    removed_count = sum(1 for j in all_jobs if not j["one_shot"] and j["removed_at"] is not None)
    # The sentence counts what runs, also while the removed jobs are listed below it.
    running = [j for j in live if not j["one_shot"]]
    ctx = {
        **page_context(request, "scheduled"),
        "notes": notes,
        "machines": host_groups,
        "failed_jobs": failed_jobs,
        "total_jobs": len(running),
        "machine_count": len({j["host"] for j in running}),
        "failed_count": len(failed_jobs),
        "show_removed": show_removed,
        "removed_count": removed_count,
        "empty": not host_groups and not notes,
        "now_text": f"{hm(now)} Eastern",
    }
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
    ctx = {
        **page_context(request, "scheduled"),
        "job": job,
        "now": now,
        "tasks": store.tasks(job["task_ids"]),
        "source_label": SOURCES.get(job["source"], job["source"]),
        "kind_label": KINDS.get(job["kind"], job["kind"] or ""),
        "no_run": NO_RUN.get(job["source"], "never"),
        "next_rel": next_text(job["next_run_at"], now),
        "schedule_title": cron_words(job["schedule"]),
        "stamp": stamp,
        "relative": lambda t: relative(t, now),
        "monitor_changed": monitor,
    }
    return templates.TemplateResponse(request, "scheduled/job.html", ctx)
