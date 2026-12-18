"""FastAPI dependencies every router uses. The bodies delegate to modules that later tasks add,
so routers can be written and tested before those modules exist (tests override the dependency).
"""
from fastapi import HTTPException, Request


def require_login(request: Request) -> str:
    """Return the signed-in user name, or raise. Implemented by taskdesk.auth.current_user."""
    try:
        from taskdesk import auth
    except ModuleNotFoundError as exc:  # auth task not merged yet
        raise HTTPException(status_code=503, detail="login is not installed yet") from exc
    return auth.current_user(request)


async def csrf_protect(request: Request) -> None:
    """Reject a write without a valid CSRF token: the X-CSRF-Token header (htmx, fetch) or, for a plain
    form post, the form field csrf_token. Implemented by taskdesk.auth.check_csrf."""
    try:
        from taskdesk import auth
    except ModuleNotFoundError as exc:
        raise HTTPException(status_code=503, detail="login is not installed yet") from exc
    form_token = None
    content_type = request.headers.get("content-type", "")
    if not request.headers.get("X-CSRF-Token") and content_type.startswith(
            ("application/x-www-form-urlencoded", "multipart/form-data")):
        value = (await request.form()).get("csrf_token")  # Starlette caches the form for the route
        form_token = value if isinstance(value, str) else None
    auth.check_csrf(request, form_token)


def get_db(request: Request):
    """Return the taskdesk.db.Database created at startup (app.state.db)."""
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="database layer is not installed yet")
    return db


def get_registry(request: Request):
    """Return the entity registry (taskdesk.registry.Registry) of the app's database: loaded at start-up, reloaded
    after its 60-second TTL, empty when it cannot be read (docs/ENTITIES.md f)."""
    from taskdesk.registry import EMPTY

    db = getattr(request.app.state, "db", None)
    return getattr(db, "reg", EMPTY) if db is not None else EMPTY
