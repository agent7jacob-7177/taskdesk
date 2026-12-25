"""Live flow (task 2455): GET /live/data and GET /live/version, behind the login like every page (docs/LIVE.md)."""
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from taskdesk import deps, live_db
from taskdesk.db import Database

router = APIRouter(dependencies=[Depends(deps.require_login)])

Db = Annotated[Database, Depends(deps.get_db)]
_NO_STORE = {"Cache-Control": "no-store"}


@router.get("/live/data")
def data(db: Db) -> JSONResponse:
    return JSONResponse(live_db.store(db).data(), headers=_NO_STORE)


@router.get("/live/version")
def version(db: Db) -> JSONResponse:
    return JSONResponse({"version": live_db.store(db).version()}, headers=_NO_STORE)
