"""Project page (task 6.5): header, description, phase progress, open tasks, notes thread.

GET /project/{key} -> page (404 page when the key is unknown)

Read-only since task 973: the notes thread is the page's only input. The task-changed refresh re-reads
the page and picks #pwork with hx-select, so the page needs no other partial routes.
"""
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from taskdesk import deps
from taskdesk.db import Database, Filters
from taskdesk.notes_db import NotesStore
from taskdesk.ui import page_context, templates
from taskdesk.views.board import COLUMNS
from taskdesk.views.projects import _card

router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]

OPEN_COLUMNS = tuple((key, label) for key, label in COLUMNS if key != "done")
STATUSES = (("active", "Active"), ("paused", "Paused"), ("done", "Done"))
# project status -> state colour key for the pill
STATUS_STATE = {"active": "prog", "paused": "hold", "done": "done"}


def _store(db: Database) -> NotesStore:
    return NotesStore(db, db.settings.actor)


def _urls(key: str) -> dict:
    path = quote(key, safe="")
    return {
        "page": f"/project/{path}",
        "notes": f"/notes/project/{path}",
        "done": "/list?" + urlencode({"project": key, "state": "done"}),
    }


def _header_context(project: dict) -> dict:
    status = project["status"] or ""
    return {
        "project": project,
        "urls": _urls(project["key"]),
        "status_state": STATUS_STATE.get(status, "hold"),
        "status_label": dict(STATUSES).get(status, status or "No status"),
    }


def _groups(db: Database, key: str) -> list[dict]:
    board = db.board(Filters(project=key))
    rows = {**board, "hold": db.tasks(Filters(project=key, state="hold"), sort="-priority")}
    return [{"key": col, "label": label, "rows": rows.get(col, [])} for col, label in OPEN_COLUMNS]


def _phases(db: Database, key: str) -> dict | None:
    for row in db.projects():
        if row["key"] == key:
            return _card(row)
    return None


def _split_phases(card: dict | None) -> tuple[list[dict], list[dict]]:
    """Return (visible_phases, folded_finished_phases).

    Finished phases (all tasks done) fold into one closed line only when two or more are finished;
    with zero or one finished, every phase stays visible in order.
    """
    if not card or not card["phases"]:
        return [], []
    phases = card["phases"]
    finished = [p for p in phases if p["total"] > 0 and p["done"] >= p["total"]]
    if len(finished) <= 1:
        return phases, []
    unfinished = [p for p in phases if not (p["total"] > 0 and p["done"] >= p["total"])]
    return unfinished, finished


# -- page --------------------------------------------------------------------------------------

@router.get("/project/{key}", response_class=HTMLResponse)
def project_page(key: str, request: Request, db: Db) -> Response:
    project = _store(db).project(key)
    if project is None:
        ctx = {**page_context(request, "projects"), "project": None, "key": key}
        return templates.TemplateResponse(request, "project/page.html", ctx, status_code=404)
    groups = _groups(db, key)
    card = _phases(db, key)
    open_phases, finished_phases = _split_phases(card)
    ctx = {
        **page_context(request, "projects"),
        **_header_context(project),
        "card": card,
        "open_phases": open_phases,
        "finished_phases": finished_phases,
        "groups": groups,
        "open_count": sum(len(g["rows"]) for g in groups),
        "questions": _store(db).open_questions(key),
    }
    return templates.TemplateResponse(request, "project/page.html", ctx)
