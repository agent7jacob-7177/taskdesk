"""Graph tab views of the main agent's work (tasks 1026, 1030, 1031, 1033, 1034): "<main agent> now",
"<main agent> lanes", "<main agent> clock" and "<main agent> week" (the main agent is the entity registry's).

The owner picked now and week first, then asked for lanes and clock too
(all four concepts in the private design archive (flow/)).
All read agent_flow_events, which the flow collector on the main agent fills every minute. Now, lanes and
clock refresh every 60 s through htmx (GET /graph/<view>/live returns the block alone; the now block comes back
without entrance animations, so nothing replays). Task arcs and bars link to the task; the week view's task lanes
link to /list?handoff=<lane>&week=7, which lists exactly the number shown. The clock and its wall view show the last
24 hours, or the last hour with ?window=1h (task 1312); the switch, the poll and the wall link keep the window.
"""
import datetime as dt
import os
from typing import Annotated
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from taskdesk import deps
from taskdesk.db import Database
from taskdesk.flow import (
    CLOCK_WINDOWS,
    bow_bars,
    bowtie,
    clock,
    duration,
    lane_bars,
    lanes,
    lanes_bars,
    rail,
    task_handoffs,
)
from taskdesk.flow_db import FlowStore
from taskdesk.registry import Registry
from taskdesk.ui import page_context, templates
from taskdesk.views.walls import switch_context, turn_context

router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]
Reg = Annotated[Registry, Depends(deps.get_registry)]
DAYS = 7
REFRESH_S = 60
LANES_HOURS = 18
OPEN_SINCE = dt.timedelta(days=35)  # hand-offs still out are looked for this far back


def local_tz() -> ZoneInfo:
    return ZoneInfo(os.environ.get("TASKDESK_TZ", "America/New_York"))


def _now() -> dt.datetime:
    return dt.datetime.now(local_tz())


def freshness(collector: dict, main: str) -> str:
    """The collector line; *main* names the main agent (Registry.main_name)."""
    if collector["at"] is None:
        return f"The flow collector on {main} has not reported yet."
    age = collector["age_s"]
    when = "just now" if age < 90 else f"{duration(age)} ago"
    return f"Collector last ran {when}" + (f" — the view is not live (check agent-flow.timer on {main})."
                                           if collector["stale"] else ".")


def now_context(db: Database, reg: Registry, animate: bool) -> dict:
    store = FlowStore(db)
    now = _now()
    start = now - dt.timedelta(hours=24)  # the last 24 hours, with half an hour of room right of "now"
    end = now + dt.timedelta(minutes=30)
    chart = rail(store.events(start, end), store.items(start, end, open_since=now - dt.timedelta(days=35)), start, now,
                 end, flow_lanes=reg.flow_lanes)
    collector = store.collector(now)
    counts = store.strip()
    open_cli = sum(1 for a in chart["arcs"] if a["open"] and a["lane"] == "cli")
    open_sub = sum(1 for a in chart["arcs"] if a["open"] and a["lane"] == "subagent")
    strip = [
        {"label": "In progress", "n": counts["prog"], "href": "/list?state=prog", "cls": "s-prog"},
        {"label": "Problem", "n": counts["prob"], "href": "/list?state=prob", "cls": "s-prob"},
        {"label": "Needs you", "n": counts["needs"], "href": "/list?state=needs", "cls": "s-needs"},
        {"label": "CLI runs out", "n": open_cli, "href": None, "cls": "l-cli"},
        {"label": "Subagents out", "n": open_sub, "href": None, "cls": "l-sub"},
    ]
    return {"chart": chart, "bars": lane_bars(chart), "strip": strip, "collector": collector, "reg": reg,
            "freshness": freshness(collector, reg.main_name), "animate": animate, "refresh_s": REFRESH_S,
            "day": now.strftime("%a %b %-d"), "handoffs": task_handoffs(chart)}


@router.get("/graph/now", response_class=HTMLResponse)
def graph_now(request: Request, db: Db, reg: Reg):
    context = {**page_context(request, "graph"), "view": "now", **now_context(db, reg, animate=True)}
    return templates.TemplateResponse(request, "graph/now.html", context)


@router.get("/graph/now/live", response_class=HTMLResponse)
def graph_now_live(request: Request, db: Db, reg: Reg):
    return templates.TemplateResponse(request, "graph/_now_live.html",
                                      {"request": request, **now_context(db, reg, animate=False)})


@router.get("/graph/inout", response_class=HTMLResponse)
def graph_inout(request: Request, db: Db, reg: Reg):
    store = FlowStore(db)
    now = _now()
    end = now.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)
    start = end - dt.timedelta(days=DAYS)
    chart = bowtie(store.events(start, end), store.items(start, end), start, DAYS, store.task_counts(DAYS),
                   flow_lanes=reg.flow_lanes)
    for r in chart["right"]:
        r["href"] = "/list?" + urlencode({"handoff": r["key"], "week": DAYS}) if r["tasks"] else None
    collector = store.collector(now)
    context = {**page_context(request, "graph"), "view": "inout", "chart": chart, "bars": bow_bars(chart),
               "days": DAYS, "collector": collector, "freshness": freshness(collector, reg.main_name),
               "day_labels": [(start + dt.timedelta(days=d)).strftime("%a") for d in range(DAYS)],
               "scripts_per_day": store.script_runs(now - dt.timedelta(days=1), now)}
    return templates.TemplateResponse(request, "graph/inout.html", context)


def lanes_context(db: Database, reg: Registry) -> dict:
    store = FlowStore(db)
    now = _now()
    start = now - dt.timedelta(hours=LANES_HOURS)
    end = now + dt.timedelta(minutes=30)
    chart = lanes(store.events(start, end), store.overlapping(start, end, now - OPEN_SINCE), start, now, end,
                  flow_lanes=reg.flow_lanes)
    collector = store.collector(now)
    return {"chart": chart, "bars": lanes_bars(chart), "collector": collector, "reg": reg,
            "freshness": freshness(collector, reg.main_name),
            "refresh_s": REFRESH_S, "hours": LANES_HOURS, "scripts": store.script_runs(start, now)}


@router.get("/graph/lanes", response_class=HTMLResponse)
def graph_lanes(request: Request, db: Db, reg: Reg):
    context = {**page_context(request, "graph"), "view": "lanes", **lanes_context(db, reg)}
    return templates.TemplateResponse(request, "graph/lanes.html", context)


@router.get("/graph/lanes/live", response_class=HTMLResponse)
def graph_lanes_live(request: Request, db: Db, reg: Reg):
    return templates.TemplateResponse(request, "graph/_lanes_live.html",
                                      {"request": request, **lanes_context(db, reg)})


# The clock's window (task 1312, the owner's pick of the 1-hour concept): the last 24 hours by default, a plain URL, or
# the last hour with ?window=1h. Any other value shows the default.
CLOCK_WINDOW_LABELS = {k: k.replace("h", " h") for k in CLOCK_WINDOWS}  # "24 h", "1 h"


def _query(**params: str | None) -> str:
    """'?k=v&...' of the params that are set; '' when none are, so the default view is the plain URL."""
    q = urlencode({k: v for k, v in params.items() if v})
    return f"?{q}" if q else ""


def clock_context(db: Database, reg: Registry, window: str = "24h", theme: str = "dark") -> dict:
    window = window if window in CLOCK_WINDOWS else "24h"
    store = FlowStore(db)
    now = _now()
    # Always the last 24 hours of rows: the 1-hour face takes its lanes and "first message today" from the day.
    start = now - dt.timedelta(days=1)
    end = now + dt.timedelta(minutes=1)
    chart = clock(store.events(start, end), store.overlapping(start, end, now - OPEN_SINCE), now, window,
                  flow_lanes=reg.flow_lanes)
    collector = store.collector(now)
    w = None if window == "24h" else window
    t = None if theme == "dark" else theme
    windows = [{"key": k, "label": label,
                "page": "/graph/clock" + _query(window=None if k == "24h" else k),
                "wall": "/graph/clock/wall" + _query(window=None if k == "24h" else k, theme=t)}
               for k, label in CLOCK_WINDOW_LABELS.items()]
    return {"chart": chart, "collector": collector, "freshness": freshness(collector, reg.main_name), "reg": reg,
            "refresh_s": REFRESH_S,
            "scripts": store.script_runs(now - dt.timedelta(seconds=CLOCK_WINDOWS[window]), now),
            "window": window, "windows": windows, "live_href": "/graph/clock/live" + _query(window=w),
            "wall_href": "/graph/clock/wall" + _query(window=w),
            "wall_live_href": "/graph/clock/wall/live" + _query(window=w)}


@router.get("/graph/clock", response_class=HTMLResponse)
def graph_clock(request: Request, db: Db, reg: Reg, window: str = "24h"):
    context = {**page_context(request, "graph"), "view": "clock", **clock_context(db, reg, window),
               **switch_context(request)}
    return templates.TemplateResponse(request, "graph/clock.html", context)


@router.get("/graph/clock/live", response_class=HTMLResponse)
def graph_clock_live(request: Request, db: Db, reg: Reg, window: str = "24h"):
    return templates.TemplateResponse(request, "graph/_clock_live.html",
                                      {"request": request, **clock_context(db, reg, window)})


# Wall view (task 1114, the owner's layout B): the dial alone on a monitor, stats in the corners, no app chrome.
# Dark unless ?theme=light|auto (a kiosk browser has no saved theme). The block refreshes like /graph/clock.
WALL_THEMES = ("dark", "light", "auto")


@router.get("/graph/clock/wall", response_class=HTMLResponse)
def graph_clock_wall(request: Request, db: Db, reg: Reg, theme: str = "dark", window: str = "24h",
                     turns: bool = False):
    theme = theme if theme in WALL_THEMES else "dark"
    context = {"request": request, "theme": theme, **turn_context(request, turns, theme, "clock"),
               **clock_context(db, reg, window, theme)}
    return templates.TemplateResponse(request, "graph/clock_wall.html", context)


@router.get("/graph/clock/wall/live", response_class=HTMLResponse)
def graph_clock_wall_live(request: Request, db: Db, reg: Reg, window: str = "24h"):
    return templates.TemplateResponse(request, "graph/_clock_wall_live.html",
                                      {"request": request, **clock_context(db, reg, window)})
