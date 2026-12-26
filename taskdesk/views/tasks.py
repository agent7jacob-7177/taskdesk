"""Tasks (docs/PAGES.md, "Navigation"): the third item of the sidebar and the phone's bottom bar.

GET /tasks -> 303 to /board until the Needs you page is built (task B5, which replaces this file).
"""
from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from taskdesk import deps

router = APIRouter(dependencies=[Depends(deps.require_login)])


@router.get("/tasks")
def tasks() -> RedirectResponse:
    return RedirectResponse("/board", status_code=303)
