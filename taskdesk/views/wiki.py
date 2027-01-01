"""Wiki screen (task 841, updated task 2727): the agent-notes clone, read-only, behind the login.

GET /wiki                   -> front page (search first, what changed, pinned, folders)
GET /wiki/{path}            -> a .md page, or a folder (its README.md and a listing); ?all=1 lists
                               _Archive and 00_Raw_Sources too
GET /wiki/search?q=&all=1   -> results from QMD, or from a scan of the files when QMD does not answer
GET /wiki-file/{path}       -> images and PDFs
"""
import logging
import posixpath
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response

from taskdesk import deps, qmd, wiki
from taskdesk.ui import page_context, templates
from taskdesk.views.flow import local_tz

router = APIRouter(dependencies=[Depends(deps.require_login)])
log = logging.getLogger(__name__)

_MAX_QUERY = 200
_QMD_TIMEOUT = 5.0
_QMD_LIMIT = 20
_SCAN_LIMIT = 50
_SVG_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    # shown by <img>, downloaded when opened directly, so its markup never runs as a page of this site
    "Content-Disposition": "attachment",
}


def _root(request: Request) -> Path | None:
    """The wiki folder, or None when none is configured or it is not a folder (task 1682)."""
    root = request.app.state.settings.wiki_dir
    return root if root is not None and root.is_dir() else None


def _unconfigured(request: Request) -> Response:
    """200 with a short page: the wiki is optional, so having no folder is not an error."""
    return _render(request, "wiki/page.html", {"unconfigured": True, "crumbs": wiki.crumbs(""), "show_all": False})


def _render(request: Request, template: str, context: dict, status: int = 200) -> Response:
    return templates.TemplateResponse(request, template, {**page_context(request, "wiki"), **context},
                                      status_code=status)


def _missing(request: Request, rel: str, message: str = "There is no such page in the wiki.",
             status: int = 404) -> Response:
    return _render(request, "wiki/page.html", {"missing": message, "crumbs": wiki.crumbs(""), "show_all": False},
                   status)


def _show(request: Request, rel: str, show_all: bool) -> Response:
    root = _root(request)
    if root is None:
        return _unconfigured(request)
    real = wiki.resolve(root, rel)
    if real is None:
        return _missing(request, rel)
    rel = "/".join(p for p in rel.split("/") if p)
    context = {"crumbs": wiki.crumbs(rel, show_all), "show_all": show_all}

    if real.is_dir():
        readme = f"{rel}/README.md" if rel else "README.md"
        found = wiki.resolve(root, readme)
        text = wiki.read_text(found) if found and found.is_file() else None
        context.update(
            page=wiki.render(root, readme, text) if text is not None else None,
            listing=wiki.listing(root, rel, show_all),
            toggle=wiki.wiki_url(rel, not show_all),
        )
        return _render(request, "wiki/page.html", context)

    # the name asked for and the file it leads to must both be markdown
    if not (real.is_file() and rel.lower().endswith(".md") and real.suffix.lower() == ".md"):
        return _missing(request, rel)
    text = wiki.read_text(real)
    if text is None:
        return _missing(request, rel, "This page is over 2 MB or cannot be read, so it is not shown.", 413)
    context["page"] = wiki.render(root, rel, text)
    return _render(request, "wiki/page.html", context)


@router.get("/wiki", response_class=HTMLResponse)
def wiki_home(request: Request) -> Response:
    root = _root(request)
    if root is None:
        return _unconfigured(request)
    ctx = page_context(request, "wiki")
    changes = wiki.recent_changes(root)
    now = datetime.now(local_tz())
    entries = [{**item, "when": wiki.format_when(item["ts"], now)} for item in changes["items"]]
    readme = wiki.resolve(root, "README.md")
    return templates.TemplateResponse(request, "wiki/home.html", {
        **ctx,
        "changes_source": changes["source"],
        "changes": entries,
        "pins": wiki.pinned_pages(root, ctx["reg"].setting("wiki_pins")),
        "folders": wiki.top_folders(root),
        "has_readme": readme is not None and readme.is_file(),
    })


def _qmd_results(root: Path, hits: list[dict], show_all: bool, query: str = "") -> list[dict]:
    """QMD names files '<collection>/<path>' (maybe behind qmd://). Keep those that are visible pages here."""
    results, seen = [], set()
    for hit in hits:
        name = hit["file"].removeprefix("qmd://").lstrip("/")
        for rel in (name.partition("/")[2], name):
            real = wiki.resolve(root, rel) if rel.lower().endswith(".md") else None
            if real is None or not real.is_file():
                continue
            if rel not in seen and wiki.visible(rel, show_all):
                seen.add(rel)
                text = wiki.read_text(real) or ""
                # A hit in the metadata block leaves nothing to show: take the snippet from the page itself.
                shown = wiki.plain(hit["snippet"]) or wiki.plain(text)
                results.append({"path": rel, "snippet": wiki.snippet_parts(shown, query), "href": wiki.wiki_url(rel),
                                "title": wiki.hit_title(hit["title"], text, posixpath.basename(rel))})
            break
    return results


@router.get("/wiki/search", response_class=HTMLResponse)
def wiki_search(request: Request, q: str = "", all: str = "") -> Response:
    root = _root(request)
    if root is None:
        return _unconfigured(request)
    show_all = all == "1"
    query = q.replace("\x00", "").strip()[:_MAX_QUERY]
    results, backend, capped = [], None, False
    if query:
        try:
            settings = request.app.state.settings
            hits = qmd.search(settings.qmd_url, query, limit=_QMD_LIMIT, timeout=_QMD_TIMEOUT,
                              collections=settings.qmd_all_collections if show_all else ())
            results, backend = _qmd_results(root, hits, show_all, query), "QMD"
            capped = len(hits) >= _QMD_LIMIT  # there may be more; hits on hidden pages are dropped after this
        except qmd.QmdError as exc:
            log.warning("QMD search failed, scanning the files instead: %s", exc)
            results, backend = wiki.scan(root, query, show_all, _SCAN_LIMIT), "file scan"
            capped = len(results) >= _SCAN_LIMIT
    return _render(request, "wiki/search.html", {
        "q": query, "results": results, "backend": backend, "capped": capped, "show_all": show_all,
        "crumbs": [*wiki.crumbs("", show_all)[:1], {"name": "Search", "href": None}],
    })


@router.get("/wiki/{path:path}", response_class=HTMLResponse)
def wiki_page(path: str, request: Request, all: str = "") -> Response:
    return _show(request, path, all == "1")


@router.get("/wiki-file/{path:path}")
def wiki_file(path: str, request: Request) -> Response:
    root = _root(request)
    real = wiki.resolve(root, path) if root is not None else None
    suffix = posixpath.splitext(path)[1].lower()
    if real is None or not real.is_file() or suffix not in wiki.FILE_TYPES or real.suffix.lower() != suffix:
        return PlainTextResponse("Not found", status_code=404)
    headers = {"X-Content-Type-Options": "nosniff", **(_SVG_HEADERS if suffix == ".svg" else {})}
    return FileResponse(real, media_type=wiki.FILE_TYPES[suffix], headers=headers)
