"""Board screen (task 3.2, B6): six status columns, one-line filters, live refresh; read-only since task 973.

GET /              -> 303 to /live (Live flow, the landing page since task 2474; was /graph/now, task 1045)
GET /board         -> page; query: project, phase, assignee, kind, q, quiet
GET /board/columns -> the columns partial only (polled every 10 s and swapped by the filter form)

Needs you also holds the open agent questions (task 975), as question cards above the task cards.
"""
import datetime as dt
import re
from dataclasses import replace
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response

from taskdesk import deps, ui
from taskdesk.db import Database, Filters
from taskdesk.flow import duration
from taskdesk.views.flow import local_tz

router = APIRouter(dependencies=[Depends(deps.require_login)])

# Board key, header label.
COLUMNS = (
    ("needs", "Needs you"),
    ("todo", "To do"),
    ("prog", "In progress"),
    ("hold", "On hold"),
    ("prob", "Problem"),
    ("done", "Done, 7 days"),
)
HOLD_KINDS = (
    ("manual", "Held by hand"),
    ("deps", "Waiting for another task"),
    ("scheduled", "Waiting for a date"),
)
CARD_LIMIT = 50
QUESTION_CHARS = 120  # a question card shows this much of the question
KINDS = ("task", "epic", "admin", "gate")
FILTER_KEYS = ("project", "phase", "assignee", "kind", "q", "quiet")
FORM_ID = "filters"  # id of the filter form; htmx sends it as the HX-Trigger request header
UP_WITHIN = dt.timedelta(minutes=3)  # lanes: a sign of life newer than this means up
STALE_WITHIN = dt.timedelta(minutes=15)  # up to this old it is stale, beyond it off or down
STATE_WORDS = {"off": "off (part-time)"}  # lane states shown in other words than their key
_FILE_REASON = re.compile(r"^(?:(?:~|/|[A-Za-z]:[\\/])[^\s<>]+|[^\s<>]+\.pause)$", re.I)

Db = Annotated[Database, Depends(deps.get_db)]


def _filters(project: str | None = Query(None), phase: str | None = Query(None),
             assignee: str | None = Query(None), kind: str | None = Query(None),
             q: str | None = Query(None), quiet: str | None = Query(None)) -> Filters:
    """Empty or blank values mean no filter."""
    def clean(value: str | None) -> str | None:
        value = (value or "").strip()
        return value or None
    return Filters(project=clean(project), phase=clean(phase), assignee=clean(assignee),
                   kind=clean(kind), q=clean(q), quiet=clean(quiet) == "1")


Current = Annotated[Filters, Depends(_filters)]


def _query(filters: Filters, **extra: str) -> str:
    """Query string of the set filters (plus ``extra``), in a stable order."""
    pairs = [(key, "1" if key == "quiet" else getattr(filters, key)) for key in FILTER_KEYS if getattr(filters, key)]
    return urlencode([*extra.items(), *pairs])


def _list_query(filters: Filters, **extra: str) -> str:
    """Query string for /list drill-downs: board-only flags like quiet are omitted."""
    pairs = [(key, getattr(filters, key)) for key in FILTER_KEYS if key != "quiet" and getattr(filters, key)]
    return urlencode([*extra.items(), *pairs])


def _question(row: dict) -> dict:
    """A question card: the task's panel for a task question, the project's notes for a project question."""
    text = " ".join((row["question"] or "").split())
    if row["task_id"] is not None:
        href = f"/task/{row['task_id']}"
        target = {"id": row["task_id"], "title": row["task_title"] or ""}
    else:
        href = f"/project/{quote(row['project'] or '', safe='')}#notes"
        target = None
    return {**row, "excerpt": text if len(text) <= QUESTION_CHARS else text[:QUESTION_CHARS - 1].rstrip() + "…",
            "href": href, "task": target}


def pause_end(until: dt.datetime | None, now: dt.datetime) -> str:
    """When a lane pause ends, in local time: "14:30" today, "Sun 14:30" within 6 days, else "3 Jan 14:30"."""
    if until is None:
        return "resumed"
    local = until.astimezone(local_tz())
    days = (local.date() - now.astimezone(local_tz()).date()).days
    if days <= 0:
        return f"{local:%H:%M}"
    return f"{local:%a %H:%M}" if days <= 6 else f"{local.day} {local:%b %H:%M}"


def _pause_reason(reason: str | None) -> str:
    """Clean a pause reason so a raw pause-file path or empty file marker reads cleanly."""
    text = " ".join((reason or "").split())
    if not text:
        return "paused"
    if text.lower().startswith("pause file:"):
        inner = text.split(":", 1)[1].strip()
        if not inner or inner == "(no text)" or _FILE_REASON.match(inner):
            return "paused on host"
        if inner.startswith("role-switch"):
            return "role switch"
        return inner
    if _FILE_REASON.match(text):
        return "paused on host"
    return text


def lane_state(now: dt.datetime, *, paused: bool, inbox_at: dt.datetime | None,
               run_heartbeat_at: dt.datetime | None, power: str | None) -> str:
    """paused, up, stale, off, down or unknown; the first that applies.

    The sign of life is the inbox heartbeat, else the running task's. A fresh task heartbeat also means up.
    A silent host that runs on demand is off; any other is down."""
    if paused:
        return "paused"
    seen = inbox_at or run_heartbeat_at
    if any(at is not None and now - at < UP_WITHIN for at in (seen, run_heartbeat_at)):
        return "up"
    if seen is None:
        return "unknown"
    if now - seen <= STALE_WITHIN:
        return "stale"
    return "off" if power == "on_demand" else "down"


def _lane_alerts(db: Database) -> list[dict]:
    """One-line alerts above the columns, present only when a lane is paused or down."""
    now = dt.datetime.now(dt.UTC)
    alerts = []
    for row in db.lane_status():
        state = lane_state(now, paused=row["pause_reason"] is not None, inbox_at=row["inbox_at"],
                           run_heartbeat_at=row["run_heartbeat_at"], power=row["power"])
        if state not in ("paused", "down"):
            continue
        item = {
            "key": row["agent"],
            "label": row["label"],
            "state": state,
            "model_down": (row["pause_actor"] == f"dispatcher:{row['agent']}"
                           and (row["pause_reason"] or "").startswith("model unavailable")),
        }
        if state == "paused":
            item["until"] = pause_end(row["paused_until"], now)
            item["reason"] = _pause_reason(row["pause_reason"])
        else:
            seen = row["inbox_at"] or row["run_heartbeat_at"]
            item["down_for"] = duration(max(0, (now - seen).total_seconds())) if seen else None
        alerts.append(item)
    return alerts


def _columns_context(db: Database, filters: Filters) -> dict:
    board = db.board(filters)
    now = dt.datetime.now(dt.UTC)
    # Open agent questions (task 975) sit at the top of Needs you. They follow the project filter only.
    questions = [] if filters.quiet else [_question(q) for q in db.questions(filters.project)]
    hold_counts = board.hold_counts
    columns = []
    for key, label in COLUMNS:
        if key == "hold":
            hold_rows = [
                {"key": reason, "label": text, "count": hold_counts[reason],
                 "href": f"/list?{_list_query(filters, state='hold', hold=reason)}"}
                for reason, text in HOLD_KINDS
            ]
            columns.append({
                "key": key,
                "label": label,
                "count": hold_counts["total"],
                "hold_rows": hold_rows,
                "rail": False,
            })
        elif key == "done":
            columns.append({
                "key": key,
                "label": label,
                "count": board.done_count,
                "href": f"/list?{_list_query(filters, state='done')}",
                "rail": True,
            })
        elif key == "prog":
            rows = board.get("prog", [])
            moving = []
            quiet = []
            for row in rows:
                if row.get("idle_hours") is not None:
                    quiet.append(row)
                else:
                    started = row.get("started_at")
                    running_for = duration(max(0, (now - started).total_seconds())) if started else None
                    moving.append({**row, "running_for": running_for})
            columns.append({
                "key": key,
                "label": label,
                "count": len(rows),
                "moving": moving[:CARD_LIMIT],
                "quiet": quiet,
                "more_href": f"/list?{_list_query(filters, state='prog')}" if len(moving) > CARD_LIMIT else None,
                "rail": False,
            })
        else:
            rows = board.get(key, [])
            asks = questions if key == "needs" else []
            total = len(rows) + len(asks)
            columns.append({
                "key": key,
                "label": label,
                "count": total,
                "questions": asks,
                "cards": rows[:CARD_LIMIT],
                "more_href": f"/list?{_list_query(filters, state=key)}" if len(rows) > CARD_LIMIT else None,
                "rail": key in ("todo", "prob") and total == 0,
            })
    return {
        "columns": columns,
        "query": _query(filters),
        "filters": filters,
        "alerts": _lane_alerts(db),
    }


def _without(filters: Filters, *keys: str) -> Filters:
    return Filters(**{k: (None if k in keys else getattr(filters, k)) for k in FILTER_KEYS if k != "quiet"},
                   quiet=filters.quiet)


def _active_chips(db: Database, filters: Filters, project_names: dict[str, str]) -> list[dict]:
    """Chips shown on the one-line filter bar: only the filters that are currently set."""
    chips = []
    if filters.project:
        full = project_names.get(filters.project, filters.project)
        q = _query(_without(filters, "project", "phase"))
        chips.append({"name": "project", "label": ui.short_name(full) or filters.project,
                      "title": full, "href": "/board" + (f"?{q}" if q else "")})
    if filters.phase:
        q = _query(_without(filters, "phase"))
        chips.append({"name": "phase", "label": f"Phase: {filters.phase}",
                      "title": filters.phase, "href": "/board" + (f"?{q}" if q else "")})
    if filters.assignee:
        q = _query(_without(filters, "assignee"))
        chips.append({"name": "assignee", "label": f"Assignee: {db.reg.label(filters.assignee)}",
                      "title": filters.assignee, "href": "/board" + (f"?{q}" if q else "")})
    if filters.kind:
        q = _query(_without(filters, "kind"))
        chips.append({"name": "kind", "label": f"Kind: {filters.kind}",
                      "title": filters.kind, "href": "/board" + (f"?{q}" if q else "")})
    if filters.quiet:
        q = _query(replace(filters, quiet=False))
        chips.append({"name": "quiet", "label": "Quiet only",
                      "title": "Only quiet tasks", "href": "/board" + (f"?{q}" if q else "")})
    if filters.q:
        q = _query(_without(filters, "q"))
        chips.append({"name": "q", "label": f"Search: {filters.q}",
                      "title": filters.q, "href": "/board" + (f"?{q}" if q else "")})
    return chips


@router.get("/")
def home() -> RedirectResponse:
    # The default page (the owner, task 2474): Live flow. Login and the logo land here.
    return RedirectResponse("/live", status_code=303)


@router.get("/board")
def page(request: Request, filters: Current, db: Db) -> Response:
    options = db.options()
    all_phases = sorted({p for found in options["phases"].values() for p in found})
    phases = options["phases"].get(filters.project, []) if filters.project in options["phases"] else all_phases
    if filters.phase and filters.phase not in phases:
        phases = [*phases, filters.phase]
    assignees = list(options["assignees"])
    if filters.assignee and filters.assignee not in assignees:
        assignees.append(filters.assignee)
    projects = [{"key": p["key"], "name": p["name"] or p["key"]} for p in options["projects"]]
    if filters.project and filters.project not in {p["key"] for p in projects}:
        projects.append({"key": filters.project, "name": filters.project})
    project_names = {p["key"]: p["name"] for p in projects}
    phases_by_project = {"": all_phases, **options["phases"]}
    return ui.templates.TemplateResponse(request, "board/page.html", {
        **ui.page_context(request, "board"),
        **_columns_context(db, filters),
        "projects": projects,
        "project_count": len(options["projects"]),
        "phases": phases,
        "phases_by_project": phases_by_project,
        "assignees": assignees,
        "kinds": KINDS,
        "active_chips": _active_chips(db, filters, project_names),
        "form_id": FORM_ID,
    })


@router.get("/board/columns")
def columns(request: Request, filters: Current, db: Db) -> Response:
    response = ui.templates.TemplateResponse(request, "board/_columns.html", _columns_context(db, filters))
    # A filter change pushes the board's own address; the 10 s poll does not touch history.
    if request.headers.get("HX-Trigger") == FORM_ID:
        query = _query(filters)
        response.headers["HX-Push-Url"] = "/board" + (f"?{query}" if query else "")
    return response
