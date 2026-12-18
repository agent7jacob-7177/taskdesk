"""Notes thread (task 6.4): project notes and task comments, with the Ingested tray.

GET  /notes/project/{key}, /notes/task/{id}   -> thread partial (404 when the project or task is unknown)
POST /notes/project/{key}, /notes/task/{id}   -> field body; thread partial, 422 when empty
POST /note/{id}/edit | delete | restore        -> thread partial of the note's owner;
                                                  403 not_author, 409 not_open / not_ingested, 422 invalid
POST /note/{id}/answer                         -> field body; answers an agent question (SQL 014 note_answer):
                                                  thread partial, 409 already answered, 422 empty, 404 unknown

An open agent question (kind 'ask', state 'question') is shown first in the thread with an answer box. A
project thread also carries the project's open question count out of band (#pnotes-qn on the project page).

Refusals are one plain-text sentence (app.js and notes.js show them as a toast). Every success sends
HX-Trigger: notes-changed. The thread is swapped whole (outerHTML) by its own forms.
"""
import json
import zlib
from collections.abc import Mapping
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from taskdesk import auth, deps
from taskdesk.db import Database
from taskdesk.notes_db import NotesStore
from taskdesk.ui import templates
from taskdesk.views.task import short_time

router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]
Csrf = [Depends(deps.csrf_protect)]

_MAX_ID = 2**63 - 1
HINT = "{main} reads new notes about 10 minutes after you stop writing."  # {main}: Registry.main_name
_NO_NOTE = "There is no such note."
_NO_PROJECT = "There is no such project."
_NO_TASK = "There is no such task."


def _store(db: Database) -> NotesStore:
    return NotesStore(db, db.actor)


def _valid(value: int) -> bool:
    return 0 < value <= _MAX_ID


def _refuse(status: int, message: str) -> Response:
    return PlainTextResponse(message, status_code=status)


async def _body(request: Request) -> str | None:
    """The body field with CRLF made LF, or None when it is missing, not text or contains NUL."""
    form: Mapping = await request.form()
    value = form.get("body", "")
    if not isinstance(value, str) or "\x00" in value:
        return None
    return value.replace("\r\n", "\n")


Body = Annotated[str | None, Depends(_body)]


# -- rendering ---------------------------------------------------------------------------------

def _owner(project: str | None, task_id: int | None) -> dict:
    if task_id is not None:
        return {"kind": "task", "label": f"task #{task_id}", "url": f"/notes/task/{task_id}",
                "dom": f"notes-t{task_id}"}
    crc = zlib.crc32(project.encode("utf-8"))
    return {"kind": "project", "label": project, "url": f"/notes/project/{quote(project, safe='')}",
            "dom": f"notes-p{crc:08x}"}


def _item(note: dict, actor: str) -> dict:
    ask = note.get("kind") == "ask"
    return {
        **note,
        "ask": ask,                                          # an agent's question (SQL 014)
        "waiting": ask and note["state"] == "question",      # ... still waiting for the owner's answer
        "answer_when": short_time(note.get("answer_at")),
        "answer_iso": note["answer_at"].isoformat() if note.get("answer_at") else "",
        "mine": note["created_by"] == actor,
        "at": short_time(note["created_at"]),
        "iso": note["created_at"].isoformat(),
        "ingested": short_time(note.get("ingested_at")),
        "ingested_iso": note["ingested_at"].isoformat() if note.get("ingested_at") else "",
    }


def _thread(request: Request, db: Database, *, project: str | None = None, task_id: int | None = None,
            headers: dict | None = None) -> Response:
    """The thread partial. A GET (the first load into a host element) also links notes.css and notes.js;
    a POST answer replaces only the .nthread element, so the links already on the page stay."""
    store = _store(db)
    found = store.thread(project=project, task_id=task_id)
    actor = store.actor
    open_items = [_item(n, actor) for n in found["open"]]
    ctx = {
        "request": request,
        "csrf_token": auth.csrf_token(request),
        "owner": _owner(project, task_id),
        "open": open_items,
        "waiting": sum(1 for n in open_items if n["waiting"]),
        "tray": [_item(n, actor) for n in found["tray"]],
        "hint": HINT.format(main=db.reg.main_name),
        "reg": db.reg,
        "assets": request.method == "GET",
    }
    return templates.TemplateResponse(request, "notes/_thread.html", ctx, headers=headers)


def _changed(project: str | None, task_id: int | None) -> dict:
    detail = {"task": task_id} if task_id is not None else {"project": project}
    return {"HX-Trigger": json.dumps({"notes-changed": detail})}


def _task_exists(db: Database, task_id: int) -> bool:
    return _valid(task_id) and db.task(task_id) is not None


# -- threads -----------------------------------------------------------------------------------

@router.get("/notes/project/{key}", response_class=HTMLResponse)
def project_thread(key: str, request: Request, db: Db) -> Response:
    if _store(db).project(key) is None:
        return _refuse(404, _NO_PROJECT)
    return _thread(request, db, project=key)


@router.get("/notes/task/{id}", response_class=HTMLResponse)
def task_thread(id: int, request: Request, db: Db) -> Response:
    if not _task_exists(db, id):
        return _refuse(404, _NO_TASK)
    return _thread(request, db, task_id=id)


def _add(request: Request, db: Database, body: str | None, *, project: str | None = None,
         task_id: int | None = None) -> Response:
    if body is None or not body.strip():
        return _refuse(422, "Write something first: the note is empty.")
    try:
        _store(db).add(body, project=project, task_id=task_id)
    except ValueError as exc:
        reason = str(exc)
        if reason == "invalid:project":
            return _refuse(404, _NO_PROJECT)
        if reason == "invalid:task":
            return _refuse(404, _NO_TASK)
        return _refuse(422, "Write something first: the note is empty.")
    return _thread(request, db, project=project, task_id=task_id, headers=_changed(project, task_id))


@router.post("/notes/project/{key}", response_class=HTMLResponse, dependencies=Csrf)
def add_project_note(key: str, request: Request, db: Db, body: Body) -> Response:
    return _add(request, db, body, project=key)


@router.post("/notes/task/{id}", response_class=HTMLResponse, dependencies=Csrf)
def add_task_comment(id: int, request: Request, db: Db, body: Body) -> Response:
    if not _valid(id):
        return _refuse(404, _NO_TASK)
    return _add(request, db, body, task_id=id)


# -- one note ----------------------------------------------------------------------------------

_OUTCOMES = {
    "not_found": (404, _NO_NOTE),
    "not_author": (403, "Only the author can change this note."),
    "not_open": (409, "{main} has already read this note, so it cannot be changed; the thread is reloaded."),
    "not_ingested": (409, "This note is not in the Ingested tray any more; the thread is reloaded."),
    "invalid:body": (422, "Write something first: the note is empty."),
}


def _change(request: Request, db: Database, note_id: int, run) -> Response:
    """Load the note (for its owner), run the change, answer with the owner's thread."""
    store = _store(db)
    note = store.note(note_id) if _valid(note_id) else None
    if note is None:
        return _refuse(404, _NO_NOTE)
    outcome = run(store)
    if outcome != "ok":
        status, message = _OUTCOMES.get(outcome, (422, "The note could not be changed."))
        return _refuse(status, message.format(main=db.reg.main_name))
    project, task_id = (None, note["task_id"]) if note["task_id"] is not None else (note["project"], None)
    return _thread(request, db, project=project, task_id=task_id, headers=_changed(project, task_id))


@router.post("/note/{id}/edit", response_class=HTMLResponse, dependencies=Csrf)
def edit_note(id: int, request: Request, db: Db, body: Body) -> Response:
    def run(store: NotesStore) -> str:
        return store.edit(id, body) if body is not None and body.strip() else "invalid:body"
    return _change(request, db, id, run)


@router.post("/note/{id}/delete", response_class=HTMLResponse, dependencies=Csrf)
def delete_note(id: int, request: Request, db: Db) -> Response:
    return _change(request, db, id, lambda store: store.delete(id))


@router.post("/note/{id}/restore", response_class=HTMLResponse, dependencies=Csrf)
def restore_note(id: int, request: Request, db: Db) -> Response:
    return _change(request, db, id, lambda store: store.restore(id))


_ANSWER_REFUSALS = {
    "not_found": (404, _NO_NOTE),
    "not_question": (409, "This question is not open any more (it may already be answered); the thread is reloaded."),
    "invalid:body": (422, "Write your answer first: it is empty."),
}


@router.post("/note/{id}/answer", response_class=HTMLResponse, dependencies=Csrf)
def answer_question(id: int, request: Request, db: Db, body: Body) -> Response:
    """Answer an agent question: note_answer adds the answer as the owner's open note and closes the question."""
    store = _store(db)
    note = store.note(id) if _valid(id) else None
    if note is None:
        return _refuse(404, _NO_NOTE)
    if body is None or not body.strip():
        return _refuse(*_ANSWER_REFUSALS["invalid:body"])
    try:
        store.answer(id, body)
    except ValueError as exc:
        return _refuse(*_ANSWER_REFUSALS.get(str(exc), (422, "The answer could not be saved.")))
    project, task_id = (None, note["task_id"]) if note["task_id"] is not None else (note["project"], None)
    return _thread(request, db, project=project, task_id=task_id, headers=_changed(project, task_id))
