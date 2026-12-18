"""Login, sessions, CSRF, lockout, /healthz (contract: docs/ARCHITECTURE.md, "Login module").

Files in TASKDESK_CONFIG_DIR: the directory is mode 700, every file mode 600.
- password.hash: ``scrypt$n$r$p$salt_hex$hash_hex``
- session.key:   random secret that signs the session cookie, created on first use
- lockout.json:  ``{"failures": int, "locked_until": float}`` (epoch seconds)

Open LAN mode (task 947, TASKDESK_OPEN_LAN=1): ``open_lan_middleware`` signs a session in for every
request from a private or loopback address, so the home network needs no password. CSRF still applies.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import itsdangerous
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

FALLBACK_USER = "owner"  # the login name when the entity registry has neither login_user nor an owner
COOKIE = "taskdesk_session"
SESSION_SECONDS = 30 * 24 * 60 * 60
LOCK_SECONDS = 5 * 60
MAX_FAILURES = 5

_HASH_FILE = "password.hash"
_KEY_FILE = "session.key"
_LOCK_FILE = "lockout.json"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1

_MSG_WRONG = "Incorrect password."
_MSG_LOCKED = "Too many wrong passwords. Login is locked for five minutes."
_MSG_UNCONFIGURED = "No login is set up yet. Run scripts/set_password.py to create one."


def _registry(request: Request):
    from taskdesk.registry import EMPTY

    db = getattr(request.app.state, "db", None)
    try:
        reg = getattr(db, "reg", None) if db is not None else None
    except Exception:  # an unreadable registry is the empty one
        reg = None
    return reg if reg is not None else EMPTY


def login_user(request: Request) -> str:
    """The one web login name: the registry setting login_user, else the owner's key, else "owner"."""
    return _registry(request).login_user or FALLBACK_USER


def _config_dir(request: Request) -> Path:
    return request.app.state.settings.config_dir


def _ensure_dir(config_dir: Path) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(config_dir, 0o700)


def _write_private(path: Path, text: str) -> None:
    """Write *text* to *path* atomically; the file is mode 600 from the moment it exists."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def set_password(config_dir: Path, password: str) -> None:
    """Hash *password* with scrypt and store it in *config_dir*/password.hash."""
    _ensure_dir(config_dir)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    line = f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"
    _write_private(config_dir / _HASH_FILE, line)


def _check_password(config_dir: Path, password: str) -> bool:
    """True only when *password* matches the stored hash. No hash file means False."""
    try:
        parts = (config_dir / _HASH_FILE).read_text(encoding="utf-8").strip().split("$")
    except OSError:
        return False
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
    except ValueError:
        return False
    return hmac.compare_digest(derived, expected)


def _session_serializer(config_dir: Path) -> itsdangerous.URLSafeTimedSerializer:
    path = config_dir / _KEY_FILE
    if path.exists():
        key = path.read_text(encoding="utf-8").strip()
    else:
        _ensure_dir(config_dir)
        key = secrets.token_hex(32)
        _write_private(path, key)
    return itsdangerous.URLSafeTimedSerializer(key, salt="taskdesk-session")


def _load_session(request: Request) -> dict | None:
    """The signed session payload ``{"user", "csrf"}`` from the cookie, or None.

    In open LAN mode a session minted by ``open_lan_middleware`` for this request counts too.
    """
    auto = getattr(request.state, "open_lan_session", None)
    if auto is not None:
        return auto
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    try:
        data = _session_serializer(_config_dir(request)).loads(raw, max_age=SESSION_SECONDS)
    except itsdangerous.BadData:
        return None
    if not isinstance(data, dict) or data.get("user") != login_user(request) or not isinstance(data.get("csrf"), str):
        return None
    return data


def _read_lockout(config_dir: Path) -> dict:
    try:
        data = json.loads((config_dir / _LOCK_FILE).read_text(encoding="utf-8"))
        return {"failures": int(data["failures"]), "locked_until": float(data["locked_until"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"failures": 0, "locked_until": 0.0}


def _write_lockout(config_dir: Path, state: dict) -> None:
    _ensure_dir(config_dir)
    _write_private(config_dir / _LOCK_FILE, json.dumps(state))


def is_local_client(request: Request) -> bool:
    """True when the peer address is private (home network) or loopback. Proxy headers are not trusted."""
    host = request.client.host if request.client else ""
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        mapped = addr.ipv4_mapped
        return mapped.is_private or mapped.is_loopback
    return addr.is_private or addr.is_loopback


def open_lan_active(request: Request) -> bool:
    """Open LAN mode is on and this request comes from the home network."""
    return bool(getattr(request.app.state.settings, "open_lan", False)) and is_local_client(request)


async def open_lan_middleware(request: Request, call_next):
    """Sign home-network requests in without a password (task 947).

    A request with a valid session cookie is left alone. Otherwise a new session is minted for this
    request and its cookie set on the response, so the CSRF token in the page matches later posts.
    """
    if not open_lan_active(request) or _load_session(request) is not None:
        return await call_next(request)
    data = {"user": login_user(request), "csrf": secrets.token_urlsafe(32)}
    request.state.open_lan_session = data
    response = await call_next(request)
    cookie = _session_serializer(_config_dir(request)).dumps(data)
    response.set_cookie(COOKIE, cookie, max_age=SESSION_SECONDS, httponly=True, samesite="lax")
    return response


def current_user(request: Request) -> str:
    """Signed-in user name. Otherwise 401 for htmx requests (HX-Request), 303 to /login for pages."""
    session = _load_session(request)
    if session is None:
        if request.headers.get("HX-Request"):
            raise HTTPException(status_code=401, detail="Not signed in")
        # Pass the original path+query as `next` so we can return to it after login.
        next_url = request.url.path
        if request.url.query:
            next_url += f"?{request.url.query}"
        raise HTTPException(status_code=303, headers={"Location": f"/login?next={quote(next_url, safe='')}"})
    return session["user"]


def check_csrf(request: Request, form_token: str | None = None) -> None:
    """403 unless X-CSRF-Token (or *form_token*, the csrf_token form field) matches the session's token."""
    session = _load_session(request)
    if session is None:
        raise HTTPException(status_code=403, detail="CSRF check failed")
    expected = session["csrf"].encode("utf-8")
    for given in (request.headers.get("X-CSRF-Token"), form_token):
        if given and hmac.compare_digest(given.encode("utf-8"), expected):
            return
    raise HTTPException(status_code=403, detail="CSRF check failed")


def csrf_token(request: Request) -> str:
    """Token for templates (<meta name="csrf-token">); empty when there is no session."""
    session = _load_session(request)
    return session["csrf"] if session else ""


def _is_safe_next(next_url: str | None) -> bool:
    """Return True when *next_url* is a safe local path for post-login redirect.

    Browsers treat a backslash as a slash and drop tabs/newlines, so `/\\evil.example` or
    `/\t/evil.example` would become `//evil.example` (another site). Reject both outright.
    """
    if not next_url or not next_url.startswith("/") or next_url.startswith("//"):
        return False
    if "\\" in next_url or any(ord(c) < 0x20 or ord(c) == 0x7F for c in next_url):
        return False
    parts = urlsplit(next_url)
    return not parts.scheme and not parts.netloc


def _login_page(request: Request, message: str | None, status_code: int, next_url: str | None = None):
    return templates.TemplateResponse(request, "login.html", {
        "message": message, "next": next_url, "site_label": _registry(request).setting("site_label", ""),
    }, status_code=status_code)


@router.get("/login")
def login_get(request: Request):
    if open_lan_active(request):  # no password on the home network: go straight in
        next_url = request.query_params.get("next")
        target = next_url if next_url is not None and _is_safe_next(next_url) else "/"
        return RedirectResponse(url=target, status_code=303)
    next_url = request.query_params.get("next")
    return _login_page(request, None, 200, next_url)


@router.post("/login")
async def login_post(request: Request, password: str = Form()):
    config_dir = _config_dir(request)
    if not (config_dir / _HASH_FILE).exists():
        return _login_page(request, _MSG_UNCONFIGURED, 401)

    now = time.time()
    state = _read_lockout(config_dir)
    if now < state["locked_until"]:
        return _login_page(request, _MSG_LOCKED, 429)
    if state["locked_until"]:  # the lock has run out: start counting again
        state = {"failures": 0, "locked_until": 0.0}

    form = await request.form()
    next_url = form.get("next")
    if isinstance(next_url, str):
        pass
    else:
        next_url = None

    if not _check_password(config_dir, password):
        state["failures"] += 1
        if state["failures"] >= MAX_FAILURES:
            state["locked_until"] = now + LOCK_SECONDS
        _write_lockout(config_dir, state)
        return _login_page(request, _MSG_WRONG, 401, next_url)

    _write_lockout(config_dir, {"failures": 0, "locked_until": 0.0})
    cookie = _session_serializer(config_dir).dumps({"user": login_user(request), "csrf": secrets.token_urlsafe(32)})
    if _is_safe_next(next_url):
        redirect_to = next_url
    else:
        redirect_to = "/"
    response = RedirectResponse(url=str(redirect_to), status_code=303)
    response.set_cookie(COOKIE, cookie, max_age=SESSION_SECONDS, httponly=True, samesite="lax")
    return response


@router.post("/logout")
async def logout_post(request: Request):
    form = await request.form()
    token = form.get("csrf_token")
    check_csrf(request, token if isinstance(token, str) else None)
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(COOKIE, httponly=True, samesite="lax")
    return response


@router.get("/healthz")
def healthz(request: Request):
    db = getattr(request.app.state, "db", None)
    ok = False
    if db is not None:
        try:
            ok = bool(db.ping())
        except Exception:  # any failure to reach the database means "not healthy"
            ok = False
    return JSONResponse({"ok": ok}, status_code=200 if ok else 503)
