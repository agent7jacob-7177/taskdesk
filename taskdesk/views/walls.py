"""GET /wall (task 2546): one address for a TV that shows several wall views in turn. It redirects to the view whose
turn it is, from the clock alone, so nothing is stored. The view gets ?turns=1, waits for the end of its turn and goes
back to /wall (static/js/wall.js, only once /healthz answers). To change what the TV shows, change WALLS; the TV keeps
its address."""
import time
from urllib.parse import urlencode

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from taskdesk import deps

router = APIRouter(dependencies=[Depends(deps.require_login)])

WALLS = ("/graph/clock/wall", "/live/wall")
TURN_S = 300
WALL_THEMES = ("dark", "light", "auto")


def current(now: float) -> str:
    return WALLS[int(now // TURN_S) % len(WALLS)]


def turn_context(turns: bool, theme: str) -> dict:
    """For a wall view's template: with ?turns=1 the seconds it stays and where it goes then. The extra second makes
    sure that the next turn has begun."""
    if not turns:
        return {}
    return {"turn_s": int(TURN_S - time.time() % TURN_S) + 1,
            "turn_next": "/wall" + ("" if theme == "dark" else f"?theme={theme}")}


@router.get("/wall")
def wall(theme: str = "dark") -> RedirectResponse:
    query = {"turns": 1, **({"theme": theme} if theme in WALL_THEMES and theme != "dark" else {})}
    return RedirectResponse(f"{current(time.time())}?{urlencode(query)}", status_code=303,
                            headers={"Cache-Control": "no-store"})
