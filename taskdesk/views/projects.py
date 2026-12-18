"""Projects screen (task 3.5): summary tiles and one card per project with progress per phase."""
import re
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from taskdesk import deps
from taskdesk.db import Database, Filters
from taskdesk.ui import page_context, templates

router = APIRouter(dependencies=[Depends(deps.require_login)])

NO_PHASE = "No phase"


def _phase_order(phase: str | None) -> tuple:
    """By the leading number ('2' before '10', '3' before '3b'), then unnumbered names, then no phase."""
    if not phase:
        return (2, 0, "")
    numbered = re.match(r"\s*([0-9]+)(.*)", phase, re.S)
    if numbered:
        return (0, int(numbered.group(1)), numbered.group(2).casefold())
    return (1, 0, phase.casefold())


def _percent(part: int, total: int) -> float:
    return round(part * 100 / total, 1) if total else 0


def _card(project: dict) -> dict:
    key = project["key"]
    # NULL and "" are both "no phase".
    merged: dict[str | None, dict] = {}
    for row in project["phases"]:
        found = merged.setdefault(row["phase"] or None, {"total": 0, "done": 0, "in_progress": 0})
        for name in found:
            found[name] += row[name]
    phases = []
    for phase in sorted(merged, key=_phase_order):
        figures = merged[phase]
        phases.append({
            **figures,
            "name": phase or NO_PHASE,
            # the board cannot filter for "no phase", so that row is not a link
            "href": "/board?" + urlencode({"project": key, "phase": phase}) if phase else None,
            "done_width": _percent(figures["done"], figures["total"]),
            "progress_width": _percent(figures["in_progress"], figures["total"]),
        })
    total = sum(p["total"] for p in phases)
    done = sum(p["done"] for p in phases)
    in_progress = sum(p["in_progress"] for p in phases)
    percent = round(done * 100 / total) if total else 0
    if done < total:
        percent = min(percent, 99)  # 100% only when nothing is left
    return {
        "key": key, "name": project["name"], "phases": phases,
        "total": total, "done": done, "in_progress": in_progress, "open": total - done - in_progress,
        "percent": percent,
        "href": "/project/" + quote(key, safe=""),
        "board_href": "/board?" + urlencode({"project": key}),
    }


@router.get("/projects", response_class=HTMLResponse)
def projects_page(request: Request, db: Annotated[Database, Depends(deps.get_db)]):
    counts = db.counts(Filters())
    tiles = (
        ("needs", counts["needs"], "waiting on you"),
        ("prog", counts["prog"], "in progress"),
        ("todo", counts["todo"], "ready to start"),
        ("hold", counts["hold"], "on hold"),
        ("done", len(db.board(Filters())["done"]), "done in 7 days"),
    )
    context = {
        **page_context(request, "projects"),
        "tiles": tiles,
        "cards": [_card(project) for project in db.projects()],
    }
    return templates.TemplateResponse(request, "projects/page.html", context)
