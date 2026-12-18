"""Graph tab (tasks 976, 1000): "This week", a flow of every task worked on in the last 7 days.

The owner picked this view from four concepts
(the private design archive (graph/)). Left: carried over vs new this week;
right: where each task is now. The Sankey geometry is computed here (pure function, no JS) and drawn as
inline SVG whose colours come from tokens.css classes, so it follows the theme. The chart spans the full
width; a project dropdown (all selected by default) narrows it, and every ribbon, node and the total link
to /list with the same filters (week, origin, state, projects), so the list shows exactly those tasks.
"""
from collections import Counter
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from taskdesk import deps
from taskdesk.db import BOARD_STATES, Database, project_keys
from taskdesk.ui import page_context, templates

router = APIRouter(dependencies=[Depends(deps.require_login)])

DAYS = 7
SOURCES = (("carried", "Carried over"), ("new", "New this week"))
# Display order of the outcomes (top to bottom) with their labels; keys match the board's state keys.
OUTCOMES = (("done", "Done"), ("prog", "In progress"), ("todo", "To do"), ("needs", "Needs you"),
            ("hold", "On hold"), ("prob", "Problem"), ("cancelled", "Cancelled"))
STATE_KEY = {state: key for key, state in BOARD_STATES.items()} | {"cancelled": "cancelled"}

# Geometry of the SVG (viewBox units).
W, H, PAD, GAP_L, GAP_R, NODE_W = 1200, 500, 14, 56, 16, 18
X_LEFT, X_RIGHT = 190, 1010
MIN_NODE = 3


def sankey(rows: list[dict]) -> dict:
    """Nodes and ribbons for *rows* (dicts with ``state`` and ``new``). Pure; returns plain numbers.

    Ribbon widths are proportional to task counts. Every node gets at least MIN_NODE units of height so a
    single task stays visible; the scale is reduced to make room for those minimums.
    """
    flows = Counter()
    for r in rows:
        flows[("new" if r["new"] else "carried", STATE_KEY.get(r["state"], "todo"))] += 1
    total = sum(flows.values())
    if not total:
        return {"total": 0, "sources": [], "outcomes": [], "links": [], "width": W, "height": H}

    src_n = {k: sum(c for (s, _), c in flows.items() if s == k) for k, _ in SOURCES}
    out_n = {k: sum(c for (_, o), c in flows.items() if o == k) for k, _ in OUTCOMES}
    sources = [(k, label) for k, label in SOURCES if src_n[k]]
    outcomes = [(k, label) for k, label in OUTCOMES if out_n[k]]
    avail = H - 2 * PAD - GAP_R * (len(outcomes) - 1)
    scale = avail / total
    # Reserve the minimum height for tiny outcomes, then rescale the rest.
    small = [k for k, _ in outcomes if out_n[k] * scale < MIN_NODE]
    if small:
        big_total = sum(out_n[k] for k, _ in outcomes if k not in small)
        scale = (avail - MIN_NODE * len(small)) / big_total if big_total else scale
    h = {k: max(out_n[k] * scale, MIN_NODE) for k, _ in outcomes}
    hs = {k: src_n[k] * scale for k, _ in sources}

    left_total = sum(hs.values()) + GAP_L * (len(sources) - 1)
    y = (H - left_total) / 2
    src_nodes, src_cursor = [], {}
    for k, label in sources:
        src_nodes.append({"key": k, "label": label, "n": src_n[k], "x": X_LEFT, "y": round(y, 1),
                          "h": round(hs[k], 1)})
        src_cursor[k] = y
        y += hs[k] + GAP_L

    y = PAD
    out_nodes, out_cursor = [], {}
    for k, label in outcomes:
        out_nodes.append({"key": k, "label": label, "n": out_n[k], "x": X_RIGHT, "y": round(y, 1),
                          "h": round(h[k], 1)})
        out_cursor[k] = y
        y += h[k] + GAP_R

    links = []
    mid = (X_LEFT + NODE_W + X_RIGHT) / 2
    for o, _ in outcomes:
        for s, _ in sources:
            c = flows.get((s, o), 0)
            if not c:
                continue
            # Share the outcome's (possibly minimum) height by count.
            th = h[o] * c / out_n[o]
            sh = hs[s] * c / src_n[s]
            y0, y1 = src_cursor[s], out_cursor[o]
            src_cursor[s] += sh
            out_cursor[o] += th
            x0, x1 = X_LEFT + NODE_W, X_RIGHT
            d = (f"M{x0},{y0:.1f} C{mid},{y0:.1f} {mid},{y1:.1f} {x1},{y1:.1f} L{x1},{y1 + th:.1f} "
                 f"C{mid},{y1 + th:.1f} {mid},{y0 + sh:.1f} {x0},{y0 + sh:.1f} Z")
            links.append({"source": s, "outcome": o, "outcome_label": dict(OUTCOMES)[o].lower(), "n": c, "d": d})
    return {"total": total, "sources": src_nodes, "outcomes": out_nodes, "links": links,
            "width": W, "height": H, "node_w": NODE_W}


def project_menu(rows: list[dict], selected: set[str]) -> list[dict]:
    """Projects that had work this week, most tasks first: key, name, n (tasks), done, on (selected)."""
    names, counts, done = {}, Counter(), Counter()
    for r in rows:
        counts[r["project"]] += 1
        done[r["project"]] += r["state"] == "done"
        names[r["project"]] = r.get("project_name") or r["project"]
    return [{"key": k, "name": names[k], "n": n, "done": done[k], "on": k in selected}
            for k, n in sorted(counts.items(), key=lambda item: (-item[1], names[item[0]].casefold()))]


def list_href(base: dict, **extra) -> str:
    return "/list?" + urlencode({**base, **extra})


@router.get("/graph", response_class=HTMLResponse)
def graph_page(request: Request, db: Annotated[Database, Depends(deps.get_db)]):
    all_rows = db.week_flow(DAYS)
    known = {r["project"] for r in all_rows}
    asked = {key for value in request.query_params.getlist("project") for key in project_keys(value)} & known
    # Nothing chosen, or every project chosen, is the default view: all projects.
    filtered = bool(asked) and asked != known
    selected = asked if filtered else known
    rows = [r for r in all_rows if r["project"] in selected]

    base = {"week": DAYS}
    if filtered:
        base["project"] = ",".join(sorted(selected))
    chart = sankey(rows)
    for link in chart["links"]:
        link["href"] = list_href(base, origin=link["source"], state=link["outcome"])
    for node in chart["sources"]:
        node["href"] = list_href(base, origin=node["key"])
    for node in chart["outcomes"]:
        node["href"] = list_href(base, state=node["key"])
    menu = project_menu(all_rows, selected)
    context = {
        **page_context(request, "graph"),
        "view": "tasks",
        "chart": chart,
        "days": DAYS,
        "projects": menu,
        "filtered": filtered,
        "n_selected": len(selected),
        "selected_names": [p["name"] for p in menu if p["on"]],
        "total_href": list_href(base),
    }
    return templates.TemplateResponse(request, "graph/page.html", context)
