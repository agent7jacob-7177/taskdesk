"""Global search box API (piece A3, docs/PAGES.md): GET /find?q= returning JSON groups
``pages``, ``tasks``, ``projects``, and ``wiki`` (at most 6 each), behind the login like every router.
"""
import posixpath
import threading
import time
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from taskdesk import deps, ui, wiki
from taskdesk.db import Database

router = APIRouter(dependencies=[Depends(deps.require_login)])

Db = Annotated[Database, Depends(deps.get_db)]

MAX_GROUP = 6
EMPTY_TASK_LIMIT = 5
MAX_QUERY = 200
WIKI_CACHE_TTL_S = 60.0
_NO_STORE = {"Cache-Control": "no-store"}

_wiki_lock = threading.Lock()
_wiki_cache: dict[str, tuple[float, list[dict[str, str]]]] = {}


def _menu_pages(request: Request) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return (primary_pages, all_menu_pages) from ui.NAV_ITEMS and ui.MORE_GROUPS."""
    primary = [
        {"text": item["label"], "sub": "", "href": item["href"]}
        for item in ui.NAV_ITEMS
        if item.get("href")
    ]
    more = [
        {"text": label, "sub": group, "href": href}
        for group, links in ui.MORE_GROUPS
        for label, href in links
    ]
    settings = getattr(request.app.state, "settings", None)
    grafana_url = ui.safe_url(getattr(settings, "grafana_url", None)) if settings else None
    if grafana_url:
        more.append({"text": "Grafana", "sub": "System", "href": grafana_url})
    return primary, primary + more


def _wiki_entries(root: Path | None) -> list[dict[str, str]]:
    """Visible wiki page titles from the file list, cached for 60 s (no search engine call)."""
    if root is None or not root.is_dir():
        return []
    key = str(root.resolve())
    now = time.monotonic()
    with _wiki_lock:
        hit = _wiki_cache.get(key)
        if hit and now - hit[0] < WIKI_CACHE_TTL_S:
            return hit[1]
    entries: list[dict[str, str]] = []
    for rel, real in wiki._markdown_files(root, show_all=False):
        text = wiki.read_text(real)
        if text is None:
            continue
        title = wiki.title_of(text, posixpath.basename(rel))
        folder = posixpath.dirname(rel)
        entries.append({
            "text": title,
            "sub": folder or "Wiki",
            "href": wiki.wiki_url(rel),
            "_rel": rel.casefold(),
            "_title": title.casefold(),
        })
    with _wiki_lock:
        _wiki_cache[key] = (now, entries)
    return entries


def _match_pages(pages: list[dict[str, str]], needles: list[str]) -> list[dict[str, str]]:
    title_hits = []
    group_hits = []
    for entry in pages:
        t = entry["text"].casefold()
        s = entry["sub"].casefold()
        if all(n in t for n in needles):
            title_hits.append(entry)
        elif all(n in t or n in s for n in needles):
            group_hits.append(entry)
    return (title_hits + group_hits)[:MAX_GROUP]


def _match_projects(projects: list[dict], needles: list[str]) -> list[dict[str, str]]:
    hits = []
    for p in projects:
        haystack = f"{p['key']} {p['name']} {p.get('repo') or ''}".casefold()
        if all(n in haystack for n in needles):
            hits.append({
                "text": ui.short_name(p["name"]) or p["key"],
                "sub": p.get("repo") or p["key"],
                "href": f"/project/{quote(p['key'], safe='')}",
            })
            if len(hits) >= MAX_GROUP:
                break
    return hits


def _match_wiki(entries: list[dict[str, str]], needles: list[str]) -> list[dict[str, str]]:
    title_hits = []
    path_hits = []
    for e in entries:
        if all(n in e["_title"] for n in needles):
            title_hits.append({"text": e["text"], "sub": e["sub"], "href": e["href"]})
        elif all(n in e["_title"] or n in e["_rel"] for n in needles):
            path_hits.append({"text": e["text"], "sub": e["sub"], "href": e["href"]})
    return (title_hits + path_hits)[:MAX_GROUP]


def _format_tasks(tasks: list[dict], project_names: dict[str, str]) -> list[dict[str, str]]:
    out = []
    for t in tasks:
        state_text = ui.state_label(t.get("state"))
        proj = t.get("project") or ""
        proj_label = project_names.get(proj, "") if proj and proj != "(none)" else ""
        sub = f"{state_text} · {proj_label}" if proj_label else state_text
        out.append({
            "text": f"#{t['id']} {t['title']}",
            "sub": sub,
            "href": f"/task/{t['id']}",
        })
    return out


@router.get("/find")
def find(request: Request, db: Db, q: str = "") -> JSONResponse:
    query = q.replace("\x00", "").strip()[:MAX_QUERY]
    needles = [w.casefold() for w in query.split()]
    primary_pages, all_pages = _menu_pages(request)
    projects = db.projects()
    project_names = {p["key"]: ui.short_name(p["name"]) or p["key"] for p in projects}

    if not needles:
        tasks = _format_tasks(db.search_tasks("", limit=EMPTY_TASK_LIMIT), project_names)
        return JSONResponse({
            "q": "",
            "pages": primary_pages[:MAX_GROUP],
            "tasks": tasks,
            "projects": [],
            "wiki": [],
        }, headers=_NO_STORE)

    settings = getattr(request.app.state, "settings", None)
    wiki_root = getattr(settings, "wiki_dir", None) if settings else None
    tasks = _format_tasks(db.search_tasks(query, limit=MAX_GROUP), project_names)
    return JSONResponse({
        "q": query,
        "pages": _match_pages(all_pages, needles),
        "tasks": tasks,
        "projects": _match_projects(projects, needles),
        "wiki": _match_wiki(_wiki_entries(wiki_root), needles),
    }, headers=_NO_STORE)
