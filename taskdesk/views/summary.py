"""GET /api/summary (task 1746): the Needs-you count, open agent questions, build sha and server time as
JSON, for desktop clients (Dock badge, menu-bar list). Read-only and behind the login like every page: in
open-LAN mode a home-network client gets its session automatically, a public address gets the login.
"""
import subprocess  # noqa: S404 - git with fixed arguments, see _build_sha
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from taskdesk import deps
from taskdesk.db import Database
from taskdesk.views.tasks import needs_items

router = APIRouter(dependencies=[Depends(deps.require_login)])

Db = Annotated[Database, Depends(deps.get_db)]

MAX_QUESTIONS = 20
MAX_WAITING = 20
REPO_ROOT = Path(__file__).resolve().parents[2]


@cache
def _build_sha() -> str:
    """The commit the service runs (read once per process), or 'unknown' outside a git checkout."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,  # noqa: S603, S607
                             timeout=5, cwd=REPO_ROOT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and len(sha) == 40 else "unknown"


def _first_line(text: str | None) -> str:
    """The first non-blank line of *text*, stripped."""
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _url(row: dict) -> str:
    if row["task_id"] is not None:
        return f"/task/{row['task_id']}"
    return f"/project/{quote(row['project'] or '', safe='')}#notes"  # same link as the board's Needs you card


@router.get("/api/summary")
def summary(db: Db) -> JSONResponse:
    now = datetime.now(UTC)
    newest = list(reversed(db.questions()))[:MAX_QUESTIONS]  # db.questions() is oldest first (board column)
    waits, later = needs_items(db, now)
    waiting = [
        {
            "id": item["note_id"] if item["item_kind"] == "question" else item["task_id"],
            "kind": item["item_kind"],
            "task_id": item["task_id"],
            "project": item["project"],
            "project_name": item["project_name"],
            "title": item["title"],
            "group": group,
            "holds_up": item["blocks"][0]["id"] if item["blocks"] else None,
            "url": item["href"],
        }
        for group, items in (("work waits", waits), ("when you have time", later))
        for item in items
    ][:MAX_WAITING]
    return JSONResponse({
        "needs_you": db.needs_count(),
        "questions": [{"id": q["id"], "task_id": q["task_id"], "project": q["project"],
                       "first_line": _first_line(q["question"]), "url": _url(q)} for q in newest],
        "waiting": waiting,
        "build": _build_sha(),
        "server_time": now.isoformat(),
    })
