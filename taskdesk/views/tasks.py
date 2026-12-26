"""Tasks: Needs you (docs/PAGES.md, B5): what waits on the owner and what comes up next.

GET /tasks              -> full page (first item open on desktop; list on phone), or detail partial for htmx
GET /tasks/{id}         -> full page or detail partial on task #id
GET /tasks/q/{note_id}  -> full page or detail partial on open agent question #note_id

Read-only except for the notes and answer forms loaded from /notes/task/{id} (or /notes/project/{key}).
"""
import datetime as dt
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from taskdesk import deps, ui
from taskdesk.db import Database
from taskdesk.registry import OWNER_STATE
from taskdesk.views.flow import local_tz

router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]

_MAX_ID = 2**63 - 1
_EXCERPT_CHARS = 120

_NEEDS_QUERY = """
SELECT item_kind, note_id, task_id, title, question, asker, project, project_name, size, since, blocks
FROM (
  SELECT 'task'::text AS item_kind,
         NULL::bigint AS note_id,
         d.id AS task_id,
         d.title,
         NULL::text AS question,
         NULL::text AS asker,
         d.project,
         d.project_name,
         t.size,
         d.updated_at AS since,
         COALESCE((
           SELECT jsonb_agg(jsonb_build_object('id', wt.id, 'title', wt.title) ORDER BY wt.id)
           FROM agent_task_deps x
           JOIN agent_tasks wt ON wt.id = x.task_id
           WHERE x.depends_on = d.id AND wt.status NOT IN ('done', 'cancelled')
         ), '[]'::jsonb) AS blocks
  FROM agent_task_dash d
  JOIN agent_tasks t ON t.id = d.id
  WHERE d.state = ANY(%s)

  UNION ALL

  SELECT 'question'::text AS item_kind,
         n.id AS note_id,
         n.task_id,
         t.title,
         COALESCE(n.question, n.body) AS question,
         n.created_by AS asker,
         COALESCE(d.project, n.project, '(none)') AS project,
         COALESCE(d.project_name, p.name, n.project, '(no project)') AS project_name,
         t.size,
         n.created_at AS since,
         COALESCE((
           SELECT jsonb_agg(jsonb_build_object('id', wt.id, 'title', wt.title) ORDER BY wt.id)
           FROM agent_task_deps x
           JOIN agent_tasks wt ON wt.id = x.task_id
           WHERE n.task_id IS NOT NULL AND x.depends_on = n.task_id AND wt.status NOT IN ('done', 'cancelled')
         ), '[]'::jsonb) AS blocks
  FROM agent_notes n
  LEFT JOIN agent_projects p ON p.key = n.project
  LEFT JOIN agent_tasks t ON t.id = n.task_id
  LEFT JOIN agent_task_dash d ON d.id = n.task_id
  WHERE n.kind = 'ask' AND n.state = 'question'
) items
ORDER BY since ASC, COALESCE(task_id, note_id) ASC
"""

_COMING_UP_QUERY = """
SELECT id, title, start_after, due_at
FROM agent_tasks
WHERE assignee = ANY(%s)
  AND status = 'hold'
  AND hold_reason = 'scheduled'
  AND start_after > now()
ORDER BY start_after ASC, id ASC
LIMIT 3
"""

_QUESTION_QUERY = """
SELECT n.id, n.project, p.name AS project_name, n.task_id, n.created_by, n.created_at,
       COALESCE(n.question, n.body) AS question
FROM agent_notes n
LEFT JOIN agent_projects p ON p.key = n.project
WHERE n.id = %s AND n.kind = 'ask' AND n.state = 'question'
"""


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true" and "HX-History-Restore-Request" not in request.headers


def _valid(value: int) -> bool:
    return 0 < value <= _MAX_ID


def waiting_ago(since: dt.datetime | str | None, now: dt.datetime) -> str:
    """How long an item has waited: '12 min', '15 h 31 min', '11 d'."""
    if since is None:
        return ""
    if isinstance(since, str):
        since = dt.datetime.fromisoformat(since)
    minutes = max(1, int((now - since).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 24 * 60:
        return f"{minutes // 60} h {minutes % 60:02d} min"
    return f"{minutes // (24 * 60)} d"


def _excerpt(text: str | None) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= _EXCERPT_CHARS:
        return collapsed
    return collapsed[:_EXCERPT_CHARS - 1].rstrip() + "…"


def _waits_text(blocks: list[dict]) -> str:
    if not blocks:
        return ""
    nums = ", ".join(f"#{b['id']}" for b in blocks)
    return f"{nums} {'waits' if len(blocks) == 1 else 'wait'} for this"


def _present_items(rows: list[dict], now: dt.datetime) -> tuple[list[dict], list[dict]]:
    """Split Needs you rows into (work_waits, when_you_have_time), keeping longest waiting first."""
    owner_task_ids = {r["task_id"] for r in rows if r["item_kind"] == "task"}
    waits: list[dict] = []
    later: list[dict] = []
    for row in rows:
        is_q = row["item_kind"] == "question"
        blocks = row["blocks"] or []
        if not is_q:
            href = f"/tasks/{row['task_id']}"
        elif row["task_id"] is not None and row["task_id"] not in owner_task_ids:
            href = f"/tasks/{row['task_id']}"
        else:
            href = f"/tasks/q/{row['note_id']}"
        item = {
            "key": f"q{row['note_id']}" if is_q else f"t{row['task_id']}",
            "item_kind": row["item_kind"],
            "note_id": row["note_id"],
            "task_id": row["task_id"],
            "title": row["title"] if row["task_id"] is not None else _excerpt(row["question"]),
            "asker": row["asker"],
            "project": row["project"],
            "project_name": row["project_name"],
            "size": row["size"],
            "blocks": blocks,
            "waits_text": _waits_text(blocks),
            "since": row["since"],
            "waiting": waiting_ago(row["since"], now),
            "href": href,
        }
        if blocks or is_q:
            waits.append(item)
        else:
            later.append(item)
    return waits, later


def needs_items(db: Database, now: dt.datetime) -> tuple[list[dict], list[dict]]:
    """Needs you items split into (work_waits, when_you_have_time), longest waiting first."""
    rows = db._all(_NEEDS_QUERY, (list(db.reg.owner_states),))
    return _present_items(rows, now)


_needs_items = needs_items


def _coming_up(db: Database) -> list[dict]:
    owners = sorted({k for k in (db.reg.owner_key, db.actor) if k})
    tz = local_tz()
    out = []
    for row in db._all(_COMING_UP_QUERY, (owners,)):
        start = row["start_after"].astimezone(tz)
        tip = f"Starts {start:%a %b} {start.day}, {start:%H:%M}"
        if row["due_at"] is not None:
            due = row["due_at"].astimezone(tz)
            tip += f" · due {due:%b} {due.day}"
        out.append({
            "id": row["id"],
            "title": row["title"],
            "date": f"{start:%b} {start.day}",
            "iso": row["start_after"].isoformat(),
            "title_tip": tip,
        })
    return out


def _task_since(db: Database, task: dict) -> dt.datetime | str | None:
    if task["state"] != OWNER_STATE:
        found = db._all(
            "SELECT created_at FROM agent_notes"
            " WHERE task_id = %s AND kind = 'ask' AND state = 'question'"
            " ORDER BY created_at ASC, id ASC LIMIT 1",
            (task["id"],),
        )
        if found:
            return found[0]["created_at"]
    return task["updated_at"]


def _task_item_key(db: Database, task: dict) -> str:
    if task["state"] != OWNER_STATE:
        found = db._all(
            "SELECT id FROM agent_notes"
            " WHERE task_id = %s AND kind = 'ask' AND state = 'question'"
            " ORDER BY created_at ASC, id ASC LIMIT 1",
            (task["id"],),
        )
        if found:
            return f"q{found[0]['id']}"
    return f"t{task['id']}"


def _detail_for_task(db: Database, task: dict, now: dt.datetime, *, item_key: str,
                     since: dt.datetime | str | None = None, needs_count: int, opened: bool) -> dict:
    blocks = [b for b in task["blocks"] if b["state"] not in ("done", "cancelled")]
    return {
        "kind": "task",
        "item_key": item_key,
        "task": task,
        "blocks": blocks,
        "waiting": waiting_ago(since if since is not None else _task_since(db, task), now),
        "needs_count": needs_count,
        "opened": opened,
        "reg": db.reg,
    }


def _detail_for_project_question(db: Database, q: dict, now: dt.datetime, *, needs_count: int,
                                 opened: bool) -> dict:
    project = q["project"] or ""
    return {
        "kind": "question",
        "item_key": f"q{q['id']}",
        "note_id": q["id"],
        "project": project,
        "project_name": q["project_name"] or project,
        "project_href": f"/project/{quote(project, safe='')}",
        "notes_url": f"/notes/project/{quote(project, safe='')}",
        "asker": q["created_by"],
        "question": q["question"],
        "waiting": waiting_ago(q["created_at"], now),
        "needs_count": needs_count,
        "opened": opened,
        "reg": db.reg,
    }


def _first_detail(db: Database, waits: list[dict], later: list[dict], now: dt.datetime,
                  needs_count: int) -> dict | None:
    first = waits[0] if waits else (later[0] if later else None)
    if first is None:
        return None
    if first["task_id"] is not None:
        task = db.task(first["task_id"])
        if task is not None:
            return _detail_for_task(db, task, now, item_key=first["key"], since=first["since"],
                                    needs_count=needs_count, opened=False)
    if first["note_id"] is not None:
        found = db._all(_QUESTION_QUERY, (first["note_id"],))
        if found:
            return _detail_for_project_question(db, found[0], now, needs_count=needs_count, opened=False)
    return None


def _page_response(request: Request, db: Database, waits: list[dict], later: list[dict],
                   detail: dict | None, *, status_code: int = 200) -> HTMLResponse:
    ctx = {
        **ui.page_context(request, "tasks"),
        "waits": waits,
        "later": later,
        "coming_up": _coming_up(db),
        "detail": detail,
        "selected_key": detail["item_key"] if detail else None,
        "opened": bool(detail and detail["opened"]),
    }
    ctx["needs_count"] = len(waits) + len(later)
    return ui.templates.TemplateResponse(request, "tasks/page.html", ctx, status_code=status_code)


def _not_found(request: Request, db: Database, partial: bool, message: str) -> HTMLResponse:
    if partial:
        ctx = {"request": request, "detail": None, "opened": True, "needs_count": db.needs_count(),
               "not_found": message, "reg": db.reg}
        return ui.templates.TemplateResponse(request, "tasks/_detail.html", ctx, status_code=404)
    now = dt.datetime.now(dt.UTC)
    waits, later = _needs_items(db, now)
    ctx = {
        **ui.page_context(request, "tasks"),
        "waits": waits,
        "later": later,
        "coming_up": _coming_up(db),
        "detail": None,
        "selected_key": None,
        "opened": True,
        "not_found": message,
    }
    ctx["needs_count"] = len(waits) + len(later)
    return ui.templates.TemplateResponse(request, "tasks/page.html", ctx, status_code=404)


@router.get("/tasks", response_class=HTMLResponse)
def tasks(request: Request, db: Db):
    now = dt.datetime.now(dt.UTC)
    waits, later = _needs_items(db, now)
    needs_count = len(waits) + len(later)
    detail = _first_detail(db, waits, later, now, needs_count)
    if _is_htmx(request):
        return ui.templates.TemplateResponse(
            request, "tasks/_detail.html",
            {"request": request, "detail": detail, "opened": False, "needs_count": needs_count, "reg": db.reg},
        )
    return _page_response(request, db, waits, later, detail)


@router.get("/tasks/{task_id:int}", response_class=HTMLResponse)
def task_item(task_id: int, request: Request, db: Db):
    partial = _is_htmx(request)
    task = db.task(task_id) if _valid(task_id) else None
    if task is None:
        return _not_found(request, db, partial, "There is no such task.")
    now = dt.datetime.now(dt.UTC)
    if partial:
        needs_count = db.needs_count()
        detail = _detail_for_task(db, task, now, item_key=_task_item_key(db, task),
                                  needs_count=needs_count, opened=True)
        return ui.templates.TemplateResponse(
            request, "tasks/_detail.html",
            {"request": request, "detail": detail, "opened": True, "needs_count": needs_count, "reg": db.reg},
        )
    waits, later = _needs_items(db, now)
    needs_count = len(waits) + len(later)
    match = (
        next((it for it in (*waits, *later) if it["task_id"] == task_id and it["item_kind"] == "task"), None)
        or next((it for it in (*waits, *later) if it["task_id"] == task_id), None)
    )
    detail = _detail_for_task(
        db, task, now,
        item_key=match["key"] if match else _task_item_key(db, task),
        since=match["since"] if match else None,
        needs_count=needs_count, opened=True,
    )
    return _page_response(request, db, waits, later, detail)


@router.get("/tasks/q/{note_id:int}", response_class=HTMLResponse)
def question_item(note_id: int, request: Request, db: Db):
    partial = _is_htmx(request)
    rows = db._all(_QUESTION_QUERY, (note_id,)) if _valid(note_id) else []
    if not rows:
        return _not_found(request, db, partial, "There is no such open question.")
    q = rows[0]
    now = dt.datetime.now(dt.UTC)
    if q["task_id"] is not None:
        task = db.task(q["task_id"])
        if task is None:
            return _not_found(request, db, partial, "There is no such task.")
        if partial:
            needs_count = db.needs_count()
            detail = _detail_for_task(db, task, now, item_key=f"q{note_id}", since=q["created_at"],
                                      needs_count=needs_count, opened=True)
            return ui.templates.TemplateResponse(
                request, "tasks/_detail.html",
                {"request": request, "detail": detail, "opened": True, "needs_count": needs_count, "reg": db.reg},
            )
        waits, later = _needs_items(db, now)
        needs_count = len(waits) + len(later)
        detail = _detail_for_task(db, task, now, item_key=f"q{note_id}", since=q["created_at"],
                                  needs_count=needs_count, opened=True)
        return _page_response(request, db, waits, later, detail)
    if partial:
        needs_count = db.needs_count()
        detail = _detail_for_project_question(db, q, now, needs_count=needs_count, opened=True)
        return ui.templates.TemplateResponse(
            request, "tasks/_detail.html",
            {"request": request, "detail": detail, "opened": True, "needs_count": needs_count, "reg": db.reg},
        )
    waits, later = _needs_items(db, now)
    needs_count = len(waits) + len(later)
    detail = _detail_for_project_question(db, q, now, needs_count=needs_count, opened=True)
    return _page_response(request, db, waits, later, detail)
