"""GET /wall (tasks 2546, 2553): one address for a TV that shows several wall views. It redirects to the view whose turn
it is, or to the one that is pinned. The choice (turns, clock, live) is one setting for every screen on /wall, made on
the wall itself or on the pages of the two views; it stays until it is changed. A view opened through /wall gets
?turns=1: it asks GET /wall/show every few seconds and goes back to /wall when the choice has changed or its turn is
over (static/js/wall.js, only once /healthz answers). To change what the TV can show, change VIEWS; the TV keeps its
address."""
import logging
import time
from typing import Annotated
from urllib.parse import urlencode

import psycopg
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from psycopg_pool import PoolTimeout

from taskdesk import auth, deps
from taskdesk.db import Database
from taskdesk.ui import templates

log = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(deps.require_login)])
Db = Annotated[Database, Depends(deps.get_db)]

TURNS = "turns"
VIEWS = {"clock": "/graph/clock/wall", "live": "/live/wall"}
CHOICES = ((TURNS, "Take turns"), ("clock", "Clock"), ("live", "Live flow"))
TURN_S = 300
WALL_THEMES = ("dark", "light", "auto")
_NO_STORE = {"Cache-Control": "no-store"}


def current(now: float) -> str:
    return list(VIEWS)[int(now // TURN_S) % len(VIEWS)]


def chosen(db: Database | None) -> str:
    """The stored choice. Without a database the wall takes turns; it asks again a few seconds later."""
    try:
        show = db.wall_show() if db is not None else None
    except (psycopg.Error, PoolTimeout):
        log.warning("wall: the choice could not be read, taking turns")
        show = None
    return show if show in VIEWS else TURNS


def switch_context(request: Request) -> dict:
    return {"wall_show": chosen(getattr(request.app.state, "db", None)), "wall_choices": CHOICES}


def turn_context(request: Request, turns: bool, theme: str, view: str) -> dict:
    """For a wall view's template, only with ?turns=1: the choice, where to go when it changes and, unless this view is
    pinned, the seconds until then. The extra second makes sure that the next turn has begun."""
    if not turns:
        return {}
    context = switch_context(request)
    show = context["wall_show"]
    left = int(TURN_S - time.time() % TURN_S) + 1 if show == TURNS else 0 if show == view else 1
    return {**context, "turn_s": left, "turn_next": "/wall" + ("" if theme == "dark" else f"?theme={theme}"),
            "wall_token": auth.csrf_token(request)}


@router.get("/wall")
def wall(request: Request, theme: str = "dark") -> RedirectResponse:
    show = chosen(getattr(request.app.state, "db", None))
    query = {"turns": 1, **({"theme": theme} if theme in WALL_THEMES and theme != "dark" else {})}
    path = VIEWS[current(time.time()) if show == TURNS else show]
    return RedirectResponse(f"{path}?{urlencode(query)}", status_code=303, headers=_NO_STORE)


@router.get("/wall/show")
def show(db: Db) -> JSONResponse:
    """For the wall. A database error is an error here, so that a pinned wall stays where it is."""
    value = db.wall_show()
    return JSONResponse({"show": value if value in VIEWS else TURNS}, headers=_NO_STORE)


@router.get("/wall/switch", response_class=HTMLResponse)
def switch(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "wall_switch.html", switch_context(request), headers=_NO_STORE)


@router.post("/wall/show", response_class=HTMLResponse, dependencies=[Depends(deps.csrf_protect)])
def choose(request: Request, db: Db, show: Annotated[str, Form()]) -> HTMLResponse:
    if show != TURNS and show not in VIEWS:
        raise HTTPException(status_code=422, detail="unknown choice")
    db.wall_show_set(show)
    return switch(request)
