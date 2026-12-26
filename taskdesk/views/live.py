"""Live flow (tasks 2455, 2456, 2496): the pages GET /live and GET /live/wall and their GET /live/data and
GET /live/version, behind the login like every page (docs/LIVE.md)."""
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from taskdesk import deps, live_db
from taskdesk.db import Database
from taskdesk.live import QUIET_AFTER
from taskdesk.ui import page_context, templates
from taskdesk.views.walls import switch_context, turn_context

router = APIRouter(dependencies=[Depends(deps.require_login)])

Db = Annotated[Database, Depends(deps.get_db)]
_NO_STORE = {"Cache-Control": "no-store"}


@router.get("/live", response_class=HTMLResponse)
def page(request: Request) -> HTMLResponse:
    """The empty boxes; static/js/live.js fills them from /live/data."""
    quiet_hours = QUIET_AFTER.total_seconds() / 3600  # the key says it in hours: "silent for 3 h"
    context = {**page_context(request, "graph"), "view": "live", **switch_context(request),
               "quiet_hours": f"{quiet_hours:g}"}
    return templates.TemplateResponse(request, "live/page.html", context)


# Dark unless ?theme=light|auto, as the clock wall (a TV browser has no saved theme).
WALL_THEMES = ("dark", "light", "auto")


@router.get("/live/wall", response_class=HTMLResponse)
def wall(request: Request, theme: str = "dark", turns: bool = False) -> HTMLResponse:
    """The full-screen view for a TV; static/js/live_wall.js fills it from /live/data. Its clock shows the server's
    time zone, because a TV browser's is often not set."""
    offset = datetime.now().astimezone().utcoffset() // timedelta(minutes=1)
    theme = theme if theme in WALL_THEMES else "dark"
    context = {"theme": theme, "utc_offset": offset, **turn_context(request, turns, theme, "live")}
    return templates.TemplateResponse(request, "live/wall.html", context)


@router.get("/live/data")
def data(db: Db) -> JSONResponse:
    return JSONResponse(live_db.store(db).data(), headers=_NO_STORE)


@router.get("/live/version")
def version(db: Db) -> JSONResponse:
    return JSONResponse({"version": live_db.store(db).version()}, headers=_NO_STORE)
