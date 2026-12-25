"""Live flow (tasks 2455, 2456): the page GET /live and its GET /live/data and GET /live/version, behind the login like
every page (docs/LIVE.md)."""
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from taskdesk import deps, live_db
from taskdesk.db import Database
from taskdesk.ui import page_context, templates

router = APIRouter(dependencies=[Depends(deps.require_login)])

Db = Annotated[Database, Depends(deps.get_db)]
_NO_STORE = {"Cache-Control": "no-store"}


@router.get("/live", response_class=HTMLResponse)
def page(request: Request) -> HTMLResponse:
    """The empty boxes; static/js/live.js fills them from /live/data."""
    return templates.TemplateResponse(request, "live/page.html", {**page_context(request, "graph"), "view": "live"})


@router.get("/live/data")
def data(db: Db) -> JSONResponse:
    return JSONResponse(live_db.store(db).data(), headers=_NO_STORE)


@router.get("/live/version")
def version(db: Db) -> JSONResponse:
    return JSONResponse({"version": live_db.store(db).version()}, headers=_NO_STORE)
