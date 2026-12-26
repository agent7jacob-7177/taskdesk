"""Shared template environment and view helpers for every screen (design system, task 3.1).

Screens render with ``ui.templates`` and pass ``ui.page_context(request, section)`` merged with their own data:

    return templates.TemplateResponse(request, "board/page.html", {**page_context(request, "board"), ...})

The helpers are registered as Jinja globals (and some as filters), see docs/DESIGN_SYSTEM.md.
"""
import contextlib
import re
import time
import urllib.parse
import urllib.request
import zlib
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from markdown_it import MarkdownIt
from markupsafe import Markup

from taskdesk import auth
from taskdesk.registry import EMPTY, OWNER_STATE

HERE = Path(__file__).parent
PROJECT_COLOURS = 8

# Display state (agent_task_dash.state) -> CSS state key and label. The short keys are accepted too. The owner's
# state is OWNER_STATE: the data layer (db.Database) gives it to every row waiting on the owner, whichever value
# the view holds (docs/ENTITIES.md c).
_STATES = {
    OWNER_STATE: ("needs", "Needs you"),
    "todo": ("todo", "To do"),
    "in progress": ("prog", "In progress"),
    "waiting": ("hold", "On hold"),
    "problem": ("prob", "Problem"),
    "done": ("done", "Done"),
    "cancelled": ("cancelled", "Cancelled"),
}
_STATES.update({key: (key, label) for key, label in list(_STATES.values())})

_md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable(
    ["table", "strikethrough"])


# The six items of the sidebar and the phone's bottom bar (docs/PAGES.md, "Navigation"): key, address, label, icon,
# and the ``section`` values that light the item up. The one table both bars are drawn from; More has no address of
# its own, it is the menu.
NAV_ITEMS = (
    {"key": "live", "href": "/live", "label": "Live", "icon": "live", "sections": ("graph",)},
    {"key": "usage", "href": "/finance/usage", "label": "Usage", "icon": "usage", "sections": ("usage",)},
    {"key": "calendar", "href": "/calendar", "label": "Calendar", "icon": "calendar", "sections": ("calendar",)},
    {"key": "tasks", "href": "/tasks", "label": "Tasks", "icon": "tasks",
     "sections": ("tasks", "board", "list", "projects")},
    {"key": "wiki", "href": "/wiki", "label": "Wiki", "icon": "wiki", "sections": ("wiki",)},
    {"key": "more", "href": None, "label": "More", "icon": "more", "sections": ("finance", "scheduled")},
)

# What the More menu holds: (group, ((label, address), ...)). Grafana (when configured) joins System, and the
# theme switch and Sign out make up Appearance, in base.html.
MORE_GROUPS = (
    ("Money", (("Spend", "/finance"), ("Risk", "/finance/risk"), ("Paths", "/finance/paths"),
               ("Efficiency", "/finance/efficiency"))),
    ("System", (("Scheduled jobs", "/scheduled"),)),
    ("Tasks", (("List", "/list"), ("Projects", "/projects"))),  # until task B6 puts them in the Tasks switcher
)


def nav_key(section: str | None) -> str | None:
    """The key of the navigation item a ``section`` lights up, None for a page no item stands for."""
    for item in NAV_ITEMS:
        if section in item["sections"]:
            return item["key"]
    return None


_project_order: dict[str, int] = {}


def set_project_order(keys) -> None:
    """Give each known project its own hue, in the order given (page_context passes the projects
    in creation order). Colours repeat only when there are more than eight projects."""
    _project_order.clear()
    _project_order.update({key: i % PROJECT_COLOURS for i, key in enumerate(keys)})


def project_colour(key: str | None) -> int:
    """Index 0..7 into the colour scale (data-pc). A known project uses its place in the project list,
    so two projects do not share a hue; anything else (assignees, unknown keys) falls back to a stable hash."""
    if key in _project_order:
        return _project_order[key]
    return zlib.crc32((key or "").encode("utf-8")) % PROJECT_COLOURS


# The registry of the page being rendered. A filter cannot take it from the template context: macros imported with
# {% from %} see none.
_rendering: ContextVar = ContextVar("taskdesk_rendering_registry", default=EMPTY)


def lane_label(key: str | None) -> str:
    """An assignee, lane or worker as it is shown (Registry.label): the label, never the key."""
    return _rendering.get().label(key)


def host_label(key: str | None) -> str:
    """A machine, or whoever signed an event, a note or a file (Registry.host_label)."""
    return _rendering.get().host_label(key)


def initials(assignee: str | None) -> str:
    """Avatar letters: 'Claude Code' -> 'CC', 'owner' -> 'O', empty -> '?'. Numbered names keep their
    full number, because node7, node07 and node007 are three different hosts: '7', '07', '007'."""
    numbered = re.match(r"[A-Za-z]+(\d+)", assignee or "")
    if numbered:
        return numbered.group(1)[:3]
    words = [w for w in re.split(r"[\W_]+", assignee or "") if w]
    if not words:
        return "?"
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    return words[0][0].upper()


def short_name(name: str | None) -> str:
    """Project name for chips and pills: the part before a bracketed note.
    'Task Desk (task management UI)' -> 'Task Desk'. The full name stays in the title attribute."""
    text = (name or "").strip()
    head = text.split(" (", 1)[0].strip()
    return head or text


def starts_text(start: datetime | None) -> str:
    """'Tue 10:00' (Eastern), or 'Dec 30' when the start is more than 6 days away (task 1518)."""
    from taskdesk.views.flow import local_tz
    if start is None:
        return ""
    local = start.astimezone(local_tz())
    if start - datetime.now(UTC) > timedelta(days=6):
        return f"{local:%b} {local.day}"
    return f"{local:%a %H:%M}"


def due_info(task: dict) -> dict | None:
    """{text, overdue} for an open task with a due date, else None (task 1518)."""
    from taskdesk.views.flow import local_tz
    due = task.get("due_at")
    if due is None or task.get("state") in ("done", "cancelled") or task.get("status") in ("done", "cancelled"):
        return None
    if due < datetime.now(UTC):
        was = due.astimezone(local_tz())
        return {"text": "overdue", "overdue": True, "title": f"Was due {was:%b} {was.day}"}
    local = due.astimezone(local_tz())
    near = due - datetime.now(UTC) <= timedelta(days=6)
    return {"text": f"due {local:%a}" if near else f"due {local:%b} {local.day}", "overdue": False,
            "title": f"Due {local:%a %b} {local.day}, {local:%H:%M}"}


def is_scheduled(task: dict) -> bool:
    return (task.get("status") == "hold" and task.get("hold_reason") == "scheduled"
            and task.get("start_after") is not None)


def state_class(state: str | None) -> str:
    """CSS key for a display state: 'needs owner' -> 'needs', 'in progress' -> 'prog', 'waiting' -> 'hold'."""
    return _STATES.get((state or "").strip().lower(), ("hold", ""))[0]


def state_label(state: str | None) -> str:
    """Column label for a display state: 'needs owner' -> 'Needs you'. Unknown states are shown as given."""
    found = _STATES.get((state or "").strip().lower())
    return found[1] if found else (state or "")


def safe_url(text: str | None) -> str | None:
    """The text when it is an http:// or https:// URL, else None (so it is never rendered as a link)."""
    if not isinstance(text, str):
        return None
    url = text.strip()
    if url.lower().startswith(("http://", "https://")) and not any(c.isspace() or ord(c) < 32 for c in url):
        return url
    return None


_GRAFANA_UP_TTL_S = 30
_grafana_up_cache: dict[str, tuple[float, bool]] = {}


def _grafana_up(url: str, timeout: float = 1.0) -> bool:
    """True when the Grafana at url's origin answers /api/health. Cached for 30 s per origin, so at most one
    1-second probe per half minute is added to page loads."""
    parts = urllib.parse.urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    now = time.monotonic()
    hit = _grafana_up_cache.get(origin)
    if hit and now - hit[0] < _GRAFANA_UP_TTL_S:
        return hit[1]
    try:
        # url passed safe_url (http/https only), so the scheme is checked.
        with urllib.request.urlopen(f"{origin}/api/health", timeout=timeout) as r:  # noqa: S310
            up = r.status == 200
    except Exception:
        up = False
    _grafana_up_cache[origin] = (now, up)
    return up


def grafana_link(settings) -> str | None:
    """The Grafana link: the primary URL, or the standby one while the primary does not answer (task 565).
    With no valid fallback configured the primary is returned unprobed."""
    primary = safe_url(settings.grafana_url)
    fallback = safe_url(getattr(settings, "grafana_fallback_url", None))
    if not primary or not fallback or fallback == primary:
        return primary
    return primary if _grafana_up(primary) else fallback


class RenderedMarkdown(Markup):
    """HTML produced by markdown-it with html=False. Only render_markdown constructs it: every character of the
    input is either markdown syntax or escaped by markdown-it, so the result is safe to insert unescaped."""

    __slots__ = ()


def render_markdown(text: str | None) -> Markup:
    """Brief markdown to HTML. Raw HTML in the text is escaped, not passed through; no auto-linking;
    links other than http(s), mailto and relative ones are dropped by markdown-it's validateLink."""
    return RenderedMarkdown(_md.render(text or ""))


def _make_env() -> Environment:
    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=True,
                      trim_blocks=True, lstrip_blocks=True)
    env.globals.update(project_colour=project_colour, initials=initials, state_class=state_class,
                       state_label=state_label, starts_text=starts_text, due_info=due_info,
                       is_scheduled=is_scheduled, safe_url=safe_url, render_markdown=render_markdown,
                       short_name=short_name, NAV_ITEMS=NAV_ITEMS, MORE_GROUPS=MORE_GROUPS, nav_key=nav_key)
    env.filters.update(short_name=short_name, markdown=render_markdown, safe_url=safe_url, initials=initials,
                       state_class=state_class, project_colour=project_colour, lane_label=lane_label,
                       host_label=host_label)
    return env


class _Templates(Jinja2Templates):
    """Renders with the registry in reach of lane_label: the context's ``reg``, else the app's."""

    def TemplateResponse(self, request: Request, name: str, context: dict | None = None, *args, **kwargs):  # noqa: N802
        reg = (context or {}).get("reg")
        if reg is None:
            with contextlib.suppress(Exception):  # as in page_context: an unreadable registry is the empty one
                reg = registry_of(request)
        token = _rendering.set(reg or EMPTY)
        try:
            return super().TemplateResponse(request, name, context, *args, **kwargs)
        finally:
            _rendering.reset(token)


templates = _Templates(env=_make_env())


def _user(request: Request) -> str | None:
    try:
        return auth.current_user(request)
    except HTTPException:
        return None


def registry_of(request: Request):
    """The entity registry of the app's database (deps.get_registry), EMPTY when there is none."""
    db = getattr(request.app.state, "db", None)
    reg = getattr(db, "reg", None) if db is not None else None
    return reg if reg is not None else EMPTY


def page_context(request: Request, section: str | None) -> dict:
    """Context every page needs for base.html: request, section (a value of NAV_ITEMS: the item
    the page lights up), csrf_token, grafana_url, user, open_lan (no Sign out when the home network needs no password,
    task 947), needs_count (the Tasks nav badge: tasks waiting on the owner plus open agent questions, task 975) and reg
    (the entity registry: ``{{ reg.main_name }} now``, ``{{ reg.owner_name }}``; empty shows a banner)."""
    db = getattr(request.app.state, "db", None)
    reg = EMPTY
    with contextlib.suppress(Exception):  # an unreadable registry is the empty one (banner), never a 500
        reg = registry_of(request)
    needs_count = 0
    if db is not None:
        with contextlib.suppress(Exception):  # colours are cosmetic; the page must still render
            set_project_order(sorted(p["key"] for p in db.projects()))
        with contextlib.suppress(Exception):  # so is the badge
            needs_count = db.needs_count()
    return {
        "request": request,
        "section": section,
        "csrf_token": auth.csrf_token(request),
        "grafana_url": grafana_link(request.app.state.settings),
        "user": _user(request),
        "open_lan": auth.open_lan_active(request),
        "needs_count": needs_count,
        "reg": reg,
    }
