"""Finance, Planned page (task 2797): what will the open work use, and what could be cheaper?

One page in place of Risk and Paths (docs/PAGES.md "Planned"). It only puts together what exists: the suggestions and
the committed cost are ``finance_paths.compute``'s (so a suggestion has here the number ``finance_apply`` acts on),
the started tasks that take long are ``finance.survival`` and ``finance.at_risk``, and the rule by size is
``finance._path`` with ``finance.ladder``.

``context(store, sel, lanes=..., finance_task=...)`` is the template context (``ready`` True). Read-only; simulations
seeded. The rule by size is the same for every selection; the projects, the started tasks, the open counts and the
tasks of the suggestions follow ``sel``. Every figure that counts rows links to /list; each link and its row count are
in ``figures`` so a test can follow it.
"""
from datetime import datetime

from taskdesk import finance, finance_paths
from taskdesk import finance_view as fv

IDS_SHOWN = 8  # task ids of a suggestion shown before "and N more"
CLOSED_STATUS = ("done", "cancelled")
SUBTITLE = "What the open work will use, and what could be cheaper."


def _listed(figures: list, rows: int, project=None, **filters) -> str:
    """The /list address of *rows* rows, remembered in *figures*."""
    from taskdesk.views.finance import list_href  # views.finance imports this module
    href = list_href(project=project, **filters)
    figures.append({"href": href, "rows": rows})
    return href


def fmt_time(hours: float) -> str:
    if hours < 1:
        return f"{hours * 60:.0f} min"
    return f"{hours:.1f} h" if hours < 24 else f"{hours / 24:.1f} days"


# ------------------------------------------------------------------ what the open work will use
def _uses(figures: list, p: finance_paths.Paths, names: dict) -> dict:
    """Projects with something to use, the most first; the rest share one line that says where their tasks run."""
    commits = p.commit.projects
    order = sorted(commits, key=lambda k: (-commits[k].average, -(commits[k].p90 or 0),
                                           (names.get(k) or str(k)).casefold()))
    rows, free = [], []
    for key in order:
        c = commits[key]
        row = {"name": names.get(key) or key or "No project", "n": c.rows,
               "href": _listed(figures, c.rows, project=key or "none", routable=True)}
        if not c.average and not c.p90:
            free.append({**row, "key": key})
            continue
        most = max(c.p90 or 0, c.average)  # one rare dear task can lift the average above nine in ten outcomes
        rows.append({**row, "expected": c.average, "most": most, "w": c.average, "w_most": most})
    top = max((r["most"] for r in rows), default=0) or 1
    for r in rows:
        r["w"], r["w_most"] = 100 * r["w"] / top, 100 * r["w_most"] / top
    keys = {r["key"] for r in free}
    lanes = sorted({r["likely_lane"] for r in p.routable if r["project"] in keys})
    return {"rows": rows, "free": free, "free_n": sum(r["n"] for r in free),
            "free_lanes": [p.lanes.name(ln) for ln in lanes]}


# ------------------------------------------------------------------ taking longer than usual
def _late(p: finance_paths.Paths, keep) -> list[dict]:
    open_rows = [r for r in p.facts if r["is_open"]]
    curves = finance.survival(p.all_done, open_rows, p.now, p.lanes)
    by_id = {r["id"]: r for r in open_rows}
    return [{"id": a.id, "title": by_id[a.id]["title"], "time": fmt_time(a.open_hours), "limit": fmt_time(a.lane_p90)}
            for a in finance.at_risk(open_rows, curves, p.now, p.lanes) if keep(by_id[a.id]["project"])]


# ------------------------------------------------------------------ who gets a task first
def _standing(size: str, fin_lanes) -> str | None:
    """The lane a task of *size* goes to when no lane qualifies: the registry's default for the size (the rule the view
    fin_task_facts uses for likely_lane)."""
    return next((ln.key for ln in sorted(fin_lanes, key=lambda ln: (ln.sort, ln.key)) if size in ln.default_sizes),
                None)


def _size_row(size: str, p: finance_paths.Paths, fin_lanes) -> dict:
    lanes = p.lanes
    path = finance._path(size, p.rates, lanes)
    lane = path["lane"] if path else _standing(size, fin_lanes)
    rate = p.rates.get((lane, size))
    then = None
    if path and path["kind"] == "ladder":  # the cheapest lane first, the next one when it fails
        then = lanes.short.get(lanes.rung(1)) or lanes.name(lanes.rung(1))
    alone = p.rates.get((lanes.rung(1), size))
    return {
        "size": size, "goes": lanes.name(lane) if lane else None, "then": then,
        "thin": bool(lane) and (rate is None or rate.n < finance.TARGET_MIN_N),
        "first_pass": rate.first_pass if rate else None,
        "cost": path["cost"] if path else rate.cost if rate else None,
        "alone": alone.cost if alone else None,
    }


def _sizes(figures: list, p: finance_paths.Paths, sel, keep, fin_lanes) -> list[dict]:
    """One line per size. XL is never routed (it is split first), so it has a line only while such a task is open."""
    if not p.all_done:
        return []
    out = []
    for size in finance.ROUTABLE_SIZES:
        n = sum(1 for r in p.routable if r["size"] == size)
        href = _listed(figures, n, project=sel, size=size, routable=True) if n else None
        out.append({**_size_row(size, p, fin_lanes), "open": n, "href": href})
    n = sum(1 for r in p.facts if r["kind"] == "task" and r["size"] == "XL" and r["status"] not in CLOSED_STATUS
            and keep(r["project"]))
    if n:
        out.append({"size": "XL", "split": True, "goes": None, "then": None, "thin": False, "first_pass": None,
                    "cost": None, "alone": None, "open": n,
                    "href": _listed(figures, n, project=sel, size="XL", kind="task", state="open")})
    return out


# ------------------------------------------------------------------ what could be cheaper
def changes_something(s: finance.Suggestion) -> bool:
    """False for "keep the plan" and for an order or review suggestion that names no row. The others keep their
    number, so the numbers on the page can have gaps."""
    if s.kind == "tier":
        return s.title.startswith("Consider")
    return bool(s.rows) or s.kind not in ("order", "review")


def _tasks(n: int, word: str = "task") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _suggestion(figures: list, p: finance_paths.Paths, s: finance.Suggestion, names: dict, sel) -> dict:
    """The page's words for one suggestion: what to do, why or by whom, its tasks, what it saves."""
    lanes, rows = p.lanes, list(s.rows)
    note, ids, href = None, rows, None
    match s.kind:
        case "route":
            size = s.key.split("-")[1]
            wanted = set(rows)
            froms = sorted({r["likely_lane"] for r in p.routable if r["id"] in wanted})
            path = finance._path(size, p.rates, lanes)
            what = (f"Move {_tasks(len(rows), f'open {size} task')} from "
                    f"{' and '.join(lanes.name(ln) for ln in froms)} to {path['name']}")
        case "tier":
            what = "Consider Max 20x: the quota runs out often"
            note = f"{lanes.owner} decides; apply changes nothing."
        case "order":
            order = next(x for x in p.fleet if x.key == s.key).apply["value"]  # what apply does, whatever is picked
            what = ("Start the cheaper projects first, so that more finishes before the quota resets: "
                    + ", ".join(names.get(k) or ("No project" if k == "(none)" else k) for k in order))
            note = f"{_tasks(len(rows), 'open task')}."
            ids, href = [], _listed(figures, len(rows), project=sel, routable=True)
        case "review":
            what = f"Add a VERDICT line to {_tasks(len(rows), 'finished review')}, so that the result can be counted"
            note = f"{lanes.main} does this by hand; apply changes nothing."
        case _:  # resize
            what = (f"Give {_tasks(len(rows), 'finished task')} a larger size: "
                    f"{'it' if len(rows) == 1 else 'they'} cost far more than the size usually does")
            note = "Keeps the estimates honest."
    return {"number": s.number, "kind": s.kind, "what": what, "note": note, "href": href, "saving": s.saving,
            "ids": ids[:IDS_SHOWN], "more": ids[IDS_SHOWN:]}


# ------------------------------------------------------------------ the page
def context(store, sel: list[str] | None, now: datetime | None = None, *, lanes: finance.Lanes,
            finance_task: int = 0) -> dict:
    p = finance_paths.compute(store, now, sel, lanes=lanes)
    keep = (lambda x: True) if sel is None else (lambda x: x in sel)
    names = {x["key"]: x["name"] for x in store._db.options()["projects"]}
    figures: list[dict] = []

    total = p.commit.total
    uses = _uses(figures, p, names)
    late = _late(p, keep)
    sizes = _sizes(figures, p, sel, keep, store._db.reg.fin_lanes)
    cards = [_suggestion(figures, p, s, names, sel) for s in p.suggestions if changes_something(s)]
    open_href = _listed(figures, total.rows, project=sel, routable=True) if total.rows else None
    done_href = _listed(figures, len(p.all_done), state="done", kind="task") if p.all_done else None
    step = lanes.rung(1)
    return {
        "ready": True, "subtitle": SUBTITLE, "subset": sel is not None,
        # the expected amount, so that the lines below add up to it; nine in ten outcomes of all of them together
        "open": {"n": total.rows, "expected": p.commit.total_avg, "most": max(total.p90 or 0, p.commit.total_avg),
                 "href": open_href},
        "uses": uses, "late": late, "sizes": sizes, "done_n": len(p.all_done), "done_href": done_href,
        "alone": lanes.short.get(step) or lanes.name(step), "cards": cards,
        "quota_ok": p.quota_view["ok"], "finance_task": finance_task, "figures": figures,
        "how": fv.how_context(p.all_done, p.facts, total.rows, p.commit.total_avg, fv.eastern_month(p.now), p.kwh,
                              lanes),
    }
