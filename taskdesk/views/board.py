"""Board screen (task 3.2): six status columns, filters, search, live refresh; read-only since task 973.

GET /              -> 303 to /live (Live flow, the landing page since task 2474; was /graph/now, task 1045)
GET /board         -> page; query: project, phase, assignee, kind, q
GET /board/columns -> the columns partial only (polled every 10 s and swapped by the filter form)

Needs you also holds the open agent questions (task 975), as question cards above the task cards.
"""
import datetime as dt
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response

from taskdesk import deps, ui
from taskdesk.db import Database, Filters
from taskdesk.views.flow import local_tz as _local_tz

router = APIRouter(dependencies=[Depends(deps.require_login)])

# Board key, header label, label in the phone tabs.
COLUMNS = (
    ("needs", "Needs you"),
    ("todo", "To do"),
    ("prog", "In progress"),
    ("hold", "On hold"),
    ("prob", "Problem"),
    ("done", "Done (7 days)"),
)
CARD_LIMIT = 50
QUESTION_CHARS = 120  # a question card shows this much of the question
KINDS = ("task", "epic", "admin", "gate")
FILTER_KEYS = ("project", "phase", "assignee", "kind", "q", "quiet")
FORM_ID = "filters"  # id of the filter form; htmx sends it as the HX-Trigger request header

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


def _columns_context(db: Database, filters: Filters) -> dict:
    board = db.board(filters)
    # Open agent questions (task 975) sit at the top of Needs you. They follow the project filter only:
    # the other filters describe tasks.
    questions = [_question(q) for q in db.questions(filters.project)]
    # Active lane pauses (task 1469): read the registry to map agent keys to display names.
    reg = db.reg
    agent_keys = [a.key for a in reg.agents]
    now_date = dt.datetime.now(_local_tz()).date()
    pauses = []
    for p in db.lane_pauses(agent_keys):
        agent = reg.agent(p["agent"])
        label = agent.label if agent else p["agent"]
        # Format the display time in Python so we don't fight Jinja datetime methods.
        paused_until = p["paused_until"]
        if paused_until:
            local = paused_until.astimezone(_local_tz())
            until_str = local.strftime("%H:%M")
            until_date = local.date()
            days_diff = (until_date - now_date).days
            if days_diff <= 0:
                until_display = "today " + until_str
            elif days_diff == 1:
                until_display = "tomorrow " + until_str
            elif days_diff <= 7:
                until_display = local.strftime("%a %H:%M")
            else:
                until_display = local.strftime("%-d %b %H:%M")
        else:
            until_display = "resumed"
        pauses.append({"agent": p["agent"], "label": label, "until_display": until_display,
                        "reason": p["reason"]})
    columns = []
    for key, label in COLUMNS:
        rows = board.get(key, [])
        asks = questions if key == "needs" else []
        columns.append({
            "key": key,
            "label": label,
            "count": len(rows) + len(asks),
            "questions": asks,
            "cards": rows[:CARD_LIMIT],
            "more_href": f"/list?{_query(filters, state=key)}" if len(rows) > CARD_LIMIT else None,
        })
    # The phone shows one column at a time: start on Needs you when it has cards, else To do.
    shown = "needs" if board.get("needs") or questions else "todo"
    return {"columns": columns, "shown": shown, "query": _query(filters), "filters": filters, "pauses": pauses}


@router.get("/")
def home() -> RedirectResponse:
    # The default page (the owner, task 2474): Live flow. Login and the logo land here.
    return RedirectResponse("/live", status_code=303)


@router.get("/board")
def page(request: Request, filters: Current, db: Db) -> Response:
    options = db.options()
    phases = sorted({p for found in options["phases"].values() for p in found})
    if filters.project and filters.project in options["phases"]:
        phases = options["phases"][filters.project]
    if filters.phase and filters.phase not in phases:
        phases = [*phases, filters.phase]
    assignees = list(options["assignees"])
    if filters.assignee and filters.assignee not in assignees:
        assignees.append(filters.assignee)
    project_links = [
        {"key": None, "name": "All projects", "href": "/board?" + _query(_without(filters, "project", "phase"))}]
    project_links += [
        {"key": p["key"], "name": p["name"] or p["key"],
         "href": "/board?" + _query(_without(filters, "project", "phase"), project=p["key"])}
        for p in options["projects"]]
    return ui.templates.TemplateResponse(request, "board/page.html", {
        **ui.page_context(request, "board"),
        **_columns_context(db, filters),
        "project_links": project_links,
        "project_count": len(options["projects"]),
        "phases": phases,
        "assignees": assignees,
        "kinds": KINDS,
        "form_id": FORM_ID,
    })


def _without(filters: Filters, *keys: str) -> Filters:
    return Filters(**{k: (None if k in keys else getattr(filters, k)) for k in FILTER_KEYS if k != "quiet"},
                   quiet=filters.quiet)


@router.get("/board/columns")
def columns(request: Request, filters: Current, db: Db) -> Response:
    response = ui.templates.TemplateResponse(request, "board/_columns.html", _columns_context(db, filters))
    # A filter change pushes the board's own address; the 10 s poll does not touch history.
    if request.headers.get("HX-Trigger") == FORM_ID:
        query = _query(filters)
        response.headers["HX-Push-Url"] = "/board" + (f"?{query}" if query else "")
    return response
