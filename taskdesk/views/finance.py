"""Finance tab (task 1592): Spend, Risk, Paths, Usage and Efficiency. Read-only GET pages (docs/FINANCE.md).

The projects dropdown works like the Graph tab's: nothing or every project chosen is the default (``sel`` None);
otherwise ``sel`` is the sorted list of chosen keys. Tasks 1593-1595 fill in the three ``context`` functions; the
page, the header and this module stay as they are. Every drill-down goes through ``list_href``.
"""
from collections import Counter
from datetime import UTC, date, datetime
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from taskdesk import deps, finance, finance_efficiency, finance_paths, finance_planned, finance_risk, finance_spend, finance_usage
from taskdesk.db import Database, Filters, project_keys
from taskdesk.fin_db import FinanceStore
from taskdesk.registry import Registry
from taskdesk.ui import page_context, templates

router = APIRouter(dependencies=[Depends(deps.require_login)])

VIEWS = {
    "spend": ("/finance", finance_spend, 1593),
    "planned": ("/finance/planned", finance_planned, 2797),
    "usage": ("/finance/usage", finance_usage, 1796),
    "efficiency": ("/finance/efficiency", finance_efficiency, 2507),
}
_FILTER_NAMES = frozenset(Filters.__dataclass_fields__)
Db = Annotated[Database, Depends(deps.get_db)]
Reg = Annotated[Registry, Depends(deps.get_registry)]


def list_href(**filters) -> str:
    """/list?... for Filters names. ``project`` may be a key, a comma-joined string or a list of keys (folded into one
    comma-joined value, sorted). Empty values are left out; True is "1"; dates are ISO. Unknown names raise."""
    query = {}
    for name, value in filters.items():
        if name not in _FILTER_NAMES:
            raise TypeError(f"not a Filters field: {name}")
        if name == "project" and not isinstance(value, str | None):
            value = ",".join(sorted(value))
        if value is None or value is False or value == "":
            continue
        query[name] = "1" if value is True else value.isoformat() if isinstance(value, date | datetime) else value
    return "/list?" + urlencode(query) if query else "/list"


def project_menu(facts: list[dict], names: dict[str, str], selected: set[str]) -> list[dict]:
    """Projects in fin_task_facts, most rows first: key, name, n (rows), done, on (selected)."""
    counts, done = Counter(), Counter()
    for r in facts:
        if r["project"]:
            counts[r["project"]] += 1
            done[r["project"]] += r["status"] == "done"
    shown = {key: names.get(key) or key for key in counts}
    return [{"key": k, "name": shown[k], "n": n, "done": done[k], "on": k in selected}
            for k, n in sorted(counts.items(), key=lambda item: (-item[1], shown[item[0]].casefold()))]


def _page(request: Request, db: Database, reg: Registry, view: str):
    path, module, task = VIEWS[view]
    store = FinanceStore(db)
    facts = store.facts()
    known = {r["project"] for r in facts if r["project"]}
    asked = {key for value in request.query_params.getlist("project") for key in project_keys(value)} & known
    filtered = bool(asked) and asked != known
    selected = asked if filtered else known
    names = {p["key"]: p["name"] for p in db.options()["projects"]}
    menu = project_menu(facts, names, selected)
    sel = sorted(selected) if filtered else None
    extra = {}
    if module is finance_spend:
        extra["by"] = request.query_params.get("by")
    elif module is finance_planned:  # Planned also names the Finance epic (setting finance_epic)
        extra["finance_task"] = finance_planned.finance_epic(reg)
    elif module is finance_efficiency:
        extra["kind"] = request.query_params.get("kind")
    context = {
        **page_context(request, "usage" if view == "usage" else "finance"),
        **module.context(store, sel, now=datetime.now(UTC) if module is finance_planned else None,
                         lanes=finance.lanes_of(reg), **extra),  # the lanes are the registry's
        "view": view, "path": path, "task": task,
        "projects": [] if view == "usage" else menu,
        "filtered": filtered, "n_selected": len(selected), "sel": sel,
    }
    return templates.TemplateResponse(request, "finance/page.html", context)


@router.get("/finance", response_class=HTMLResponse)
def finance_spend_page(request: Request, db: Db, reg: Reg):
    return _page(request, db, reg, "spend")


@router.get("/finance/risk")
def finance_risk_page(request: Request):
    """Redirect to /finance/planned, keeping ?project=."""
    qs = request.url.query
    target = "/finance/planned" + ("?" + qs if qs else "")
    return RedirectResponse(target, status_code=303)


@router.get("/finance/paths")
def finance_paths_page(request: Request):
    """Redirect to /finance/planned, keeping ?project=."""
    qs = request.url.query
    target = "/finance/planned" + ("?" + qs if qs else "")
    return RedirectResponse(target, status_code=303)


@router.get("/finance/planned", response_class=HTMLResponse)
def finance_planned_page(request: Request, db: Db, reg: Reg):
    return _page(request, db, reg, "planned")


@router.get("/finance/usage", response_class=HTMLResponse)
def finance_usage_page(request: Request, db: Db, reg: Reg):
    return _page(request, db, reg, "usage")


@router.get("/finance/efficiency", response_class=HTMLResponse)
def finance_efficiency_page(request: Request, db: Db, reg: Reg):
    return _page(request, db, reg, "efficiency")
