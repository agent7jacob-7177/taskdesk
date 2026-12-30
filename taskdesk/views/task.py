"""Task panel (task 3.4, read-only since task 973): a task in full, its dependencies, comments and history.

GET /task/{id} answers the panel partial for htmx (loaded into #panel, or into #task-page when the
full page reloads itself) and a full page otherwise. The panel has no write forms: comments (views/notes.py)
are the only input; status, edits and dependencies are changed by agents, not in Task Desk.
"""
from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from taskdesk import attachments as store
from taskdesk import deps, wiki
from taskdesk.db import Database
from taskdesk.scheduled_db import ScheduledStore
from taskdesk.ui import page_context, templates
from taskdesk.views.attachments import _canonical

router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]

_MAX_ID = 2**63 - 1
PAGE_HOST = "task-page"


# -- helpers -----------------------------------------------------------------------------------

def short_time(value: datetime | str | None) -> str:
    """'Dec 1, 22:01' in the server's local time."""
    if value is None:
        return ""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    local = value.astimezone()
    return f"{local:%b} {local.day}, {local:%H:%M}"


def _iso(value: datetime | str | None) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else value.isoformat()


def _with(sentence: str, detail: str | None) -> str:
    return f"{sentence}: {detail}" if detail else sentence


def _dep_detail(detail: str) -> tuple[str, str]:
    ref, _, rest = (detail or "").partition(";")
    return ref.strip(), rest.strip()


_NAMED_FIELDS = ("assignee", "worker")  # edited fields whose values are shown by their labels


def _edited(detail: str, label: Callable[[str], str]) -> tuple[list[tuple[str, str, str]], str | None]:
    """Lines 'field: old -> new' and the old brief (everything after 'brief: changed')."""
    text = detail or ""
    old_brief = None
    marker = "brief: changed"
    at = text.find(marker)
    if at >= 0 and (at == 0 or text[at - 1] == "\n"):
        old_brief = text[at + len(marker):].removeprefix("\n")
        text = text[:at]
    changes = []
    for line in text.splitlines():
        if not line.strip():
            continue
        field, sep, rest = line.partition(": ")
        old, arrow, new = rest.partition(" -> ")
        if sep and arrow:
            if field in _NAMED_FIELDS:
                old, new = label(old), label(new)
            changes.append((field, old, new))
        else:
            changes.append((line, "", ""))
    return changes, old_brief


def describe(event: dict, label: Callable[[str], str] = str) -> dict:
    """A readable sentence for one event, plus extra lines for edits. *label* names an agent, lane or worker."""
    kind = event["kind"]
    detail = event.get("detail") or ""
    out = {"text": "", "note": None, "changes": [], "old_brief": None}
    if kind == "created":
        out["text"] = "created the task"
    elif kind == "started":
        out["text"] = "started work" + (f" ({label(detail)})" if detail and detail != event["actor"] else "")
    elif kind == "stopped":
        out["text"] = "stopped work"
    elif kind == "held":
        out["text"] = ("put the task on hold until its dependencies are done" if detail == "deps"
                       else "put the task on hold")
    elif kind == "released":
        out["text"] = {"manual": "released the task",
                       "forced": "released the task without waiting for its dependencies"}.get(
            detail, "released the task" + (f" ({detail})" if detail else ""))
    elif kind == "edited":
        out["changes"], out["old_brief"] = _edited(detail, label)
        out["text"] = "edited the task"
        if out["old_brief"] is not None and not out["changes"]:
            out["text"] = "edited the brief"
    elif kind == "dep_added":
        ref, rest = _dep_detail(detail)
        out["text"] = f"made this task wait on {ref}" + (" and put it on hold" if rest.startswith("hold") else "")
    elif kind == "dep_removed":
        ref, rest = _dep_detail(detail)
        out["text"] = f"removed the dependency on {ref}" + (" and queued the task" if rest == "queued" else "")
    elif kind == "done":
        out["text"] = "marked the task done"
        out["note"] = detail or None
    elif kind == "cancelled":
        out["text"] = "cancelled the task"
    elif kind == "reopened":
        out["text"] = {"hold (manual)": "reopened the task on hold",
                       "hold (deps)": "reopened the task; it waits on its dependencies"}.get(
            detail, "reopened the task")
    elif kind == "retried":
        out["text"] = "retried the task"
        out["note"] = detail or None
    elif kind == "claimed":
        out["text"] = "claimed the task" + (f" ({detail})" if detail else "")
    elif kind == "running":
        out["text"] = "started running the task"
    elif kind == "failed":
        out["text"] = _with("reported the task failed", detail)
    elif kind == "blocked":
        out["text"] = _with("reported the task blocked", detail)
    elif kind == "requeued":
        out["text"] = _with("put the task back in the queue", detail)
    elif kind == "moved":  # task_move: "<from> -> <to>: <reason>"
        route, colon, reason = detail.partition(": ")
        old, arrow, new = route.partition(" -> ")
        out["text"] = _with(kind, f"{label(old)} -> {label(new)}{colon}{reason}" if arrow else detail)
    elif kind == "heartbeat_state":
        out["text"] = _with("reported its state", detail)
    else:
        out["text"] = _with(kind, detail)
    return out


def history(events: list[dict], actor: str, names: dict[str, str] | None = None,
            label: Callable[[str], str] = str, signer: Callable[[str], str] = str) -> list[dict]:
    """The timeline rows. *actor* is the UI's own actor: its events are "mine" and show its display name from
    *names* (the registry's people), else the key capitalised. Others show *signer* of their actor (an agent signs
    with its machine's key, whichever of its lanes worked); ``key`` keeps the actor as stored."""
    rows = []
    for event in events:
        mine = event["actor"] == actor
        shown = (names or {}).get(actor) or event["actor"][:1].upper() + event["actor"][1:]
        name = shown if mine else signer(event["actor"])
        rows.append({"actor": name, "key": event["actor"], "mine": mine, "at": short_time(event["at"]),
                     "iso": _iso(event["at"]), "kind": event["kind"], **describe(event, label)})
    return rows


def _valid(task_id: int) -> bool:
    return 0 < task_id <= _MAX_ID


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true" and "HX-History-Restore-Request" not in request.headers


THIN = 20  # fewer similar tasks than this: the expected time is shown pale


def _minutes(value) -> str | None:
    if value is None:
        return None
    m = round(float(value))
    return "under 1 min" if m < 1 else f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d}"


def _prediction_context(db: Database, task: dict) -> dict | None:
    row = db.task_time_prediction(task["id"])
    if row is None or (row["adjusted_typical_minutes"] is None and row["real_minutes"] is None):
        return None
    similar = row["similar_tasks"] or 0
    return {
        "typical": _minutes(row["adjusted_typical_minutes"]),
        "limit": _minutes(row["adjusted_limit_minutes"]),
        "before": _minutes(row["typical_minutes"]),
        "real": _minutes(row["real_minutes"]),
        "model": row["model"],
        "similar": similar,
        "predicted": row["typical_minutes"] is not None,
        "thin": row["typical_minutes"] is not None and row["adjustment_id"] is None and similar < THIN,
        "adjusted": row["adjustment_id"] is not None,
        "adjusted_by": row["adjusted_by"],
        "reason": row["adjustment_reason"],
    }


def _panel_context(request: Request, db: Database | None, task: dict | None, in_page: bool) -> dict:
    ctx = {"request": request, "in_page": in_page, "host": f"#{PAGE_HOST}" if in_page else "#panel", "task": task}
    if task is not None and db is not None:
        is_closed = task["status"] in ("done", "cancelled")
        more_count = 9 + (1 if task.get("workdir") else 0)
        ctx.update(
            events=history(task["events"], db.actor, {p.key: p.display for p in db.reg.people}, db.reg.label,
                           db.reg.host_label),
            created=short_time(task.get("created_at")),
            updated=short_time(task["updated_at"]),
            is_closed=is_closed,
            more_count=more_count,
            prediction=None if is_closed else _prediction_context(db, task),
            **_schedule_context(db, task),
        )
    return ctx


def _schedule_context(db: Database, task: dict) -> dict:
    """Planned start, due date (Eastern time) and the jobs that name this task (task 1517)."""
    from taskdesk.views.flow import local_tz
    from taskdesk.views.scheduled import _now, relative, stamp
    now = _now()
    due = task.get("due_at")
    start = task.get("start_after")
    recheck = task["recheck_at"].astimezone(local_tz()) if task.get("recheck_at") else None
    jobs = ScheduledStore(db).jobs_for_task(task["id"])
    for job in jobs:
        job["next"] = stamp(job["next_run_at"]) if job["next_run_at"] else "–"
        job["rel"] = relative(job["next_run_at"], now) if job["next_run_at"] else ""
    return {"planned_text": stamp(start) if start else "", "due_text": stamp(due) if due else "",
            "overdue": bool(due and due < now and task["status"] not in ("done", "cancelled")),
            "recheck_text": f"{recheck:%b} {recheck.day}" if recheck else "",
            "sched_jobs": jobs}


def _not_found(request: Request, partial: bool) -> Response:
    if partial:
        ctx = _panel_context(request, None, None, request.headers.get("HX-Target") == PAGE_HOST)
        return templates.TemplateResponse(request, "task/_panel.html", ctx, status_code=404)
    ctx = {**page_context(request, None), "task": None, "in_page": True, "host": f"#{PAGE_HOST}"}
    return templates.TemplateResponse(request, "task/page.html", ctx, status_code=404)


# -- routes ------------------------------------------------------------------------------------

@router.get("/task/{id}", response_class=HTMLResponse)
def task_panel(id: int, request: Request, db: Db):
    partial = _is_htmx(request)
    task = db.task(id) if _valid(id) else None
    if task is None:
        return _not_found(request, partial)
    if partial:
        in_page = request.headers.get("HX-Target") == PAGE_HOST
        return templates.TemplateResponse(request, "task/_panel.html", _panel_context(request, db, task, in_page))
    ctx = {**page_context(request, None), **_panel_context(request, db, task, True)}
    return templates.TemplateResponse(request, "task/page.html", ctx)


# -- attachments partial (task 992, docs/ATTACHMENTS_PLAN.md section 4) -------------------------

def human_size(n: int | None) -> str:
    if n is None:
        return ""
    if n < 1024:
        return f"{n} B"
    value = float(n)
    for unit in ("KB", "MB", "GB"):
        value /= 1024
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if value >= 100 else f"{value:.1f} {unit}"
    return ""


def present_attachment(row: dict, attach_dir, wiki_dir) -> dict:
    """The row plus what the template needs: viewer group, state (ok | missing | removed), links, times."""
    out = dict(row)
    kind = store.kind_of(row["name"]) if row["kind"] == "file" and row["name"] else None
    out["group"] = kind.group if kind else ("wiki" if row["kind"] == "wiki" else "url" if row["kind"] == "url"
                                            else "other")
    out["media_type"] = kind.media_type if kind else None
    out["size"] = human_size(row["size_bytes"])
    out["at"], out["iso"] = short_time(row["added_at"]), _iso(row["added_at"])
    out["removed"], out["removed_iso"] = short_time(row["removed_at"]), _iso(row["removed_at"])
    out["href"] = out["download"] = None
    out["wiki_href"] = None
    out["first_md"] = False
    if row["removed_at"] is not None:
        out["state"] = "removed"
    elif row["kind"] == "file":
        path = store.path_for(attach_dir, row["sha256"])
        out["state"] = "ok" if path is not None and path.is_file() else "missing"
        if out["state"] == "ok":
            out["href"] = _canonical(row["id"], row["name"])
            out["download"] = f"/attachment/{row['id']}?download=1"
    else:
        out["state"] = "ok"
        if row["kind"] == "wiki" and wiki_dir is not None and wiki.resolve(wiki_dir, row["ref"] or "") is not None:
            out["wiki_href"] = wiki.wiki_url(row["ref"])
    return out


@router.get("/task/{id}/attachments", response_class=HTMLResponse)
def task_attachments(id: int, request: Request, db: Db):
    if not _valid(id) or not db.task_exists(id):
        return PlainTextResponse("There is no such task.", status_code=404)
    settings = request.app.state.settings
    items = [present_attachment(r, settings.attach_dir, settings.wiki_dir) for r in db.task_attachments(id)]
    for item in items:
        if item["group"] == "text" and item["state"] == "ok" and store.extension(item.get("name") or "") == ".md":
            item["first_md"] = True
            break
    return templates.TemplateResponse(request, "task/_attachments.html", {"items": items, "task_id": id})
