"""List screen (task 3.3): every task in a table, with tabs, filters, search, sort and paging."""
import re
from dataclasses import replace
from datetime import date, datetime
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from taskdesk import deps
from taskdesk.db import (
    DEFAULT_SORT,
    EFFICIENCY_GROUP,
    PREDICTED_PARTS,
    SORT_KEYS,
    Database,
    Filters,
    project_keys,
)
from taskdesk.registry import Registry
from taskdesk.ui import page_context, templates

router = APIRouter(dependencies=[Depends(deps.require_login)])

PAGE_SIZE = 50
OPEN_KEYS = ("needs", "todo", "prog", "hold", "prob")
STATES = ("all", "open", *OPEN_KEYS, "done", "cancelled")
TABS = (("all", "All"), ("open", "Open"), ("needs", "Needs you"), ("done", "Done"), ("cancelled", "Cancelled"))
FILTER_NAMES = ("project", "phase", "assignee", "kind", "q", "week", "origin", "handoff", "due", "hold",
                "done_days", "scheduled", "queued", "done_on", "lane", "likely", "size", "costed", "routable",
                "done_month", "timed", "has_cost", "done_after", "done_before", "done_since", "efficiency", "accepted",
                "predicted", "pred_part")
ORIGINS = {"new": "New this week", "carried": "Carried over"}
HOLD_LABELS = {"manual": "Held by hand", "deps": "Waiting for another task", "scheduled": "Waiting for a date"}


def handoffs(reg: Registry) -> dict[str, str]:
    """Graph "<main agent> week" click-through (task 1031): tasks the main agent handed to this lane. Lane key ->
    the name in the filter chip; the asks lane (style you) reads "you"."""
    return {ln.key: "you" if ln.style == "you" else ln.label
            for ln in reg.flow_lanes if ln.dir == "out" and ln.task_lane}


COLUMNS = (("id", "ID"), ("state", "Status"), (None, "Due"), ("title", "Title"), ("project", "Project"),
           ("phase", "Phase"), ("assignee", "Assignee"), (None, "Size"), ("updated_at", "Updated"))
DUES = ("overdue", "7d")
SIZES = ("XS", "S", "M", "L", "XL")
_ALL_ROWS = 100_000  # per open state: far above what the table holds
_MAX_PAGE = 10**9  # keeps the offset inside a bigint


def short_time(value: datetime) -> str:
    """'Dec 1, 22:01' in the server's local time."""
    local = value.astimezone()
    return f"{local:%b} {local.day}, {local:%H:%M}"


def month_label(month: str) -> str:
    """'2026-12' -> 'Dec 2026'; empty stays empty."""
    return datetime.strptime(month, "%Y-%m").strftime("%b %Y") if month else ""


def _parse_since(text: str) -> datetime | None:
    """Parse an ISO datetime for done_since (must include a time), returning an aware Eastern datetime."""
    if not text or ("T" not in text and " " not in text and ":" not in text):
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    from taskdesk.views.flow import local_tz
    tz = local_tz()
    return (dt.replace(tzinfo=tz) if dt.tzinfo is None else dt).astimezone(tz)


def since_label(text: str) -> str:
    """'2026-12-22T20:00:00-05:00' -> 'Tue 20:00' (or 'Dec 22, 20:00' when older); empty stays empty."""
    dt = _parse_since(text)
    return f"{dt:%b} {dt.day}, {dt:%H:%M}" if dt else ""


def _sorted(rows: list[dict], sort: str) -> list[dict]:
    """The order db.tasks gives (missing values last, ties by id), for rows merged from several calls."""
    column = sort.removeprefix("-")
    descending = sort.startswith("-")
    # Board rows carry no created_at; ids are handed out in creation order.
    if column == "created_at":
        column = "id"

    def key(row):
        value = row[column]
        return (value.casefold() if isinstance(value, str) else value), row["id"]

    present = sorted((r for r in rows if r[column] is not None), key=key, reverse=descending)
    missing = sorted((r for r in rows if r[column] is None), key=lambda r: r["id"], reverse=descending)
    return present + missing


def _page_number(text: str) -> int:
    try:
        return min(max(int(text), 1), _MAX_PAGE)
    except ValueError:
        return 1


@router.get("/list", response_class=HTMLResponse)
def list_page(request: Request, db: Annotated[Database, Depends(deps.get_db)],
              reg: Annotated[Registry, Depends(deps.get_registry)]):
    def param(name: str) -> str:
        return request.query_params.get(name, "").replace("\x00", "").strip()

    chosen = {name: param(name) for name in FILTER_NAMES}
    # From the Graph tab: worked on in the last N days, optionally only new or carried-over tasks.
    chosen["week"] = chosen["week"] if chosen["week"].isdigit() and 1 <= int(chosen["week"]) <= 366 else ""
    chosen["origin"] = chosen["origin"] if chosen["week"] and chosen["origin"] in ORIGINS else ""
    lanes_out = handoffs(reg)
    chosen["handoff"] = chosen["handoff"] if chosen["handoff"] in lanes_out else ""
    if chosen["handoff"]:
        chosen["week"] = chosen["week"] or "7"
        chosen["origin"] = ""
    chosen["due"] = chosen["due"] if chosen["due"] in DUES else ""
    chosen["hold"] = chosen["hold"] if chosen["hold"] in HOLD_LABELS else ""
    chosen["done_days"] = (chosen["done_days"]
                           if re.fullmatch(r"[1-9][0-9]{0,2}", chosen["done_days"]) and int(chosen["done_days"]) <= 366
                           else "")
    try:  # Calendar drill-down (task 1564): finished on this Eastern day
        chosen["done_on"] = date.fromisoformat(chosen["done_on"]).isoformat() if chosen["done_on"] else ""
    except ValueError:
        chosen["done_on"] = ""
    # Finance drill-downs (task 1592): anything outside the known values is dropped.
    finance_lanes = [ln.key for ln in reg.fin_lanes]
    chosen["lane"] = chosen["lane"] if chosen["lane"] in finance_lanes else ""
    chosen["likely"] = chosen["likely"] if chosen["likely"] in finance_lanes else ""
    chosen["size"] = chosen["size"] if chosen["size"] in SIZES else ""
    chosen["costed"] = "1" if chosen["costed"] == "1" else ""
    chosen["routable"] = "1" if chosen["routable"] == "1" else ""
    try:
        chosen["done_month"] = (datetime.strptime(chosen["done_month"], "%Y-%m").strftime("%Y-%m")
                                if re.fullmatch(r"\d{4}-\d{2}", chosen["done_month"]) else "")
    except ValueError:
        chosen["done_month"] = ""
    chosen["timed"] = "1" if chosen["timed"] == "1" else ""
    chosen["has_cost"] = "1" if chosen["has_cost"] == "1" else ""
    for name in ("done_after", "done_before"):  # Finance Risk (task 1594): Eastern dates
        try:
            chosen[name] = date.fromisoformat(chosen[name]).isoformat() if chosen[name] else ""
        except ValueError:
            chosen[name] = ""
    since_dt = _parse_since(chosen["done_since"])
    chosen["done_since"] = since_dt.isoformat() if since_dt else ""
    # Finance Efficiency (task 2507)
    chosen["efficiency"] = chosen["efficiency"] if EFFICIENCY_GROUP.fullmatch(chosen["efficiency"]) else ""
    chosen["accepted"] = "1" if chosen["accepted"] == "1" and chosen["efficiency"] else ""
    chosen["predicted"] = chosen["predicted"] if chosen["predicted"] in ("work", "review") else ""
    chosen["pred_part"] = (chosen["pred_part"]
                           if chosen["predicted"] and chosen["pred_part"] in PREDICTED_PARTS else "")
    chosen["scheduled"] = "1" if chosen["scheduled"] in ("1", "true") else ""
    chosen["queued"] = "1" if chosen["queued"] == "1" else ""
    state = param("state") if param("state") in STATES else "all"
    sort = param("sort") if param("sort").removeprefix("-") in SORT_KEYS else DEFAULT_SORT
    page = _page_number(param("page"))
    selected = param("selected")
    current = {**chosen, "state": state, "sort": sort, "page": page, "selected": selected}
    defaults = {"state": "all", "sort": DEFAULT_SORT, "page": 1}

    def url(**changes) -> str:
        """/list with the current query and the changes; any change but ``page`` goes back to page 1."""
        query = {**current, "page": 1, **changes}
        query = {name: value for name, value in query.items() if value and value != defaults.get(name)}
        return f"/list?{urlencode(query)}" if query else "/list"

    filters = Filters(**{name: value or None for name, value in chosen.items()
                         if name not in ("week", "done_days", "scheduled", "queued", "done_on", "costed", "routable",
                                         "timed", "has_cost", "done_after", "done_before", "done_since", "accepted")},
                      accepted=bool(chosen["accepted"]),
                      costed=bool(chosen["costed"]), routable=bool(chosen["routable"]),
                      timed=bool(chosen["timed"]), has_cost=bool(chosen["has_cost"]),
                      done_after=date.fromisoformat(chosen["done_after"]) if chosen["done_after"] else None,
                      done_before=date.fromisoformat(chosen["done_before"]) if chosen["done_before"] else None,
                      done_since=since_dt,
                      scheduled=bool(chosen["scheduled"]), queued=bool(chosen["queued"]),
                      done_on=date.fromisoformat(chosen["done_on"]) if chosen["done_on"] else None,
                      done_days=int(chosen["done_days"]) if chosen["done_days"] else None,
                      week=int(chosen["week"]) if chosen["week"] else None)
    offset = (page - 1) * PAGE_SIZE
    counts = db.counts(filters)
    date_counts = db.date_counts(filters)
    counts["open"] = sum(counts[key] for key in OPEN_KEYS)
    if state == "open":
        merged = []
        for key in OPEN_KEYS:
            merged += db.tasks(replace(filters, state=key), sort=sort, limit=_ALL_ROWS)
        total = len(merged)
        rows = _sorted(merged, sort)[offset:offset + PAGE_SIZE]
    else:
        total = counts[state]
        rows = db.tasks(replace(filters, state=None if state == "all" else state),
                        sort=sort, limit=PAGE_SIZE, offset=offset)
    for row in rows:
        row["updated"] = short_time(row["updated_at"])

    columns = []
    for key, label in COLUMNS:
        direction = None
        href = None
        if key:
            if sort.removeprefix("-") == key:
                direction = "descending" if sort.startswith("-") else "ascending"
                href = url(sort=key if sort.startswith("-") else f"-{key}")
            else:
                href = url(sort=f"-{key}" if key == "updated_at" else key)
        columns.append({"label": label, "href": href, "direction": direction})

    options = db.options()
    chosen_projects = project_keys(chosen["project"])
    if len(chosen_projects) == 1:
        phases = options["phases"].get(chosen_projects[0], [])
    elif chosen_projects:
        phases = sorted({phase for key in chosen_projects for phase in options["phases"].get(key, [])})
    else:
        phases = sorted({phase for found in options["phases"].values() for phase in found})

    last_page = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    context = {
        **page_context(request, "list"),
        "date_counts": date_counts, "rows": rows, "columns": columns, "counts": counts, "tabs": TABS,
        "state": state, "sort": sort,
        "done_month_label": month_label(chosen["done_month"]),
        "done_since_label": since_label(chosen["done_since"]),
        "chosen": chosen, "chosen_projects": chosen_projects, "origins": ORIGINS, "handoffs": lanes_out,
        "hold_labels": HOLD_LABELS,
        "selected": selected, "url": url, "self_url": url(page=page),
        "projects": options["projects"], "phases": phases, "assignees": options["assignees"],
        "page": page, "total": total, "last_page": last_page,
        "first_row": offset + 1, "last_row": offset + len(rows),
    }
    partial = (request.headers.get("HX-Request") is not None
               and request.headers.get("HX-Target") == "list-body")
    response = templates.TemplateResponse(request, "list/_table.html" if partial else "list/page.html", context)
    response.headers["Vary"] = "HX-Request, HX-Target"
    return response
