"""Finance, Paths view (task 1595; concept Paths B "Ladder"; contract docs/FINANCE.md).

Two entry points share one computation:

* ``compute(store, now, sel=None, lanes=...) -> Paths``: the suggestions and everything they are built from. The
  page and ``finance_apply`` (run by the main agent, never by the web app) both call it, so a suggestion has the
  same number and key in both. ``finance_apply`` passes no selection. The page passes the chosen projects, so its
  route and order cards list only the selected rows; each card keeps the number it has for all projects, which is
  the number ``apply N`` refers to.
* ``context(store, sel, lanes=..., finance_task=...)``: the template context (``ready`` True). Read-only; Eastern
  time; simulations seeded.

Fleet-wide, whatever is selected: the ladder rates, the quota, the subscription, the scorecard and the review and
resize suggestions. Filtered to the selection: the route summary, the route and order suggestions, the route groups
and the portfolio. Every figure that counts rows links to /list; each link and its row count are in ``figures`` so a
test can follow it.

The lanes are the entity registry's (``finance.lanes_of``); the ladder's steps stand for local, Sonnet and Opus. The
Finance epic (where ``apply N`` comments land) is the registry setting ``finance_epic`` (``finance_epic()``).
"""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from taskdesk import fin_db, finance, quota
from taskdesk import finance_view as fv
from taskdesk.finance import ROUTABLE_SIZES, K
from taskdesk.finance_risk import _colour_of, _lane, _Links, _quota
from taskdesk.views.flow import local_tz

EXTRA_PER_MONTH = 100  # Max 20x costs this much more a month than Max 5x
HISTORY = timedelta(days=56)  # quota readings: enough windows to say how often the cap was hit
WEEK = timedelta(days=7)
GROUP_ROWS = 4  # rows shown per project in "Route the open rows"
APPLY_IDS = 8  # row ids named in a card's apply text


def finance_epic(reg) -> int:
    """The Finance epic's task id (registry setting finance_epic): the owner's ``apply N`` comments land there, where
    the main agent's ingest job reads them. 0 = none: the Paths view hides the apply section."""
    try:
        return max(0, int(reg.setting("finance_epic", "0") or 0))
    except ValueError:
        return 0


def _label_word(lanes: finance.Lanes) -> re.Pattern | None:
    """A label that names a lane: lane:<one of the registry's lane words>."""
    if not lanes.words:
        return None
    return re.compile(r"^lane:\s*(" + "|".join(re.escape(w) for w in lanes.words) + ")", re.IGNORECASE)


@dataclass(frozen=True)
class Paths:
    """Everything the suggestions and the view need. ``suggestions`` are for the selection (``sel``), numbered as for
    all projects; ``fleet`` are the suggestions for all projects, the ones ``finance_apply`` carries out."""

    now: datetime
    sel: list[str] | None
    facts: list[dict]
    all_done: list[dict]
    routable: list[dict]  # the selection's routable rows
    rates: dict
    suggestions: list[finance.Suggestion]
    fleet: list[finance.Suggestion]
    quota_in: dict  # the ``quota`` input of finance.suggestions, for the selection
    quota_view: dict  # finance_risk._quota(): the readings and the simulated risk ({"ok": False} with no reading)
    windows: list[finance.Window]
    history: quota.QuotaHistory
    usd_per_point: float | None
    headroom: float | None
    cash_total: float
    revenue_total: float
    kwh: float | None
    commit: finance.Committed | None = None  # the selection's routable rows, simulated together
    numbers: dict[str, int] = field(default_factory=dict)  # key -> number for all projects
    lanes: finance.Lanes = field(default_factory=finance.Lanes)


def _expected(row: dict, rates: dict) -> float:
    rate = rates.get((row.get("likely_lane"), row.get("size")))
    return (rate.cost_used or 0.0) if rate else 0.0


def compute(store, now: datetime | None = None, sel: list[str] | None = None, *, lanes: finance.Lanes) -> Paths:
    """Build the suggestions from the stores. *now* is an aware datetime (default: now, Eastern)."""
    tz = local_tz()
    now = (now or datetime.now(tz)).astimezone(tz)
    keep = (lambda p: True) if sel is None else (lambda p: p in sel)
    month = fv.eastern_month(now)

    facts = store.facts()
    all_done = [r for r in facts if r["kind"] == "task" and r["status"] == "done"]
    fleet_routable = [r for r in facts if r["routable"]]
    routable = fleet_routable if sel is None else [r for r in fleet_routable if keep(r["project"])]
    rates = finance.rate_table(all_done, lanes)

    # quota: the readings, the windows that ended, the cap and the simulated risk
    hist = quota.quota_history(now - HISTORY, now, host=lanes.quota_host)
    qv = _quota(now, tz, hist)
    start = hist.resets_at - WEEK if hist.resets_at else None
    windows = finance.quota_windows(hist.series, start) if hist.series else []
    ended = [w for w in windows if w.ended]
    dpp = fin_db.dollars_per_point(hist, facts, lanes) if qv["ok"] else None
    headroom = max(0.0, 100 - qv["pct"]) * dpp["usd_per_point"] if qv["ok"] and dpp else None

    # cash: the whole ledger (it is not split by project)
    power = quota.power_kwh(now - WEEK, now)
    watts = sum(power.watts_avg.values()) if power.watts_avg else None
    kwh = watts * 24 * month.days / 1000 if watts is not None else None
    cash_rows = store.cash_month(month.first, kwh)
    cash_total = sum(c["monthly_usd"] or 0 for c in cash_rows if c["kind"] == "cost")
    revenue_total = sum(c["monthly_usd"] or 0 for c in cash_rows if c["kind"] == "revenue")

    def quota_in(rows):
        if not ended and not qv["ok"]:
            return {}
        q = {"extra_per_month": EXTRA_PER_MONTH, "headroom_usd": headroom,
             "committed_usd": sum(_expected(r, rates) for r in rows)}
        if ended:
            q["windows"], q["cap_windows"] = len(ended), sum(1 for w in ended if w.cap_hours)
        if qv["ok"]:
            q["risk"] = qv["risk"].p_cap
        return q

    cash_in = {"total_month": cash_total}
    fleet = finance.suggestions(fleet_routable, rates, quota_in(fleet_routable), cash_in, all_done, lanes=lanes)
    numbers = {s.key: s.number for s in fleet}
    if sel is None:
        shown, q_sel = fleet, quota_in(fleet_routable)
    else:
        q_sel = quota_in(routable)
        shown = [replace(s, number=numbers.get(s.key, 0))
                 for s in finance.suggestions(routable, rates, q_sel, cash_in, all_done, lanes=lanes)]
        shown.sort(key=lambda s: s.number)
    commit = finance.committed(routable, rates, all_done, draws=1000, lanes=lanes)
    return Paths(now=now, sel=sel, facts=facts, all_done=all_done, routable=routable, rates=rates,
                 suggestions=shown, fleet=fleet, quota_in=q_sel, quota_view=qv, windows=windows, history=hist,
                 usd_per_point=dpp["usd_per_point"] if dpp else None, headroom=headroom, cash_total=cash_total,
                 revenue_total=revenue_total, kwh=kwh, commit=commit, numbers=numbers, lanes=lanes)


# ------------------------------------------------------------------ route summary
def _routes(p: Paths) -> list[dict]:
    """finance.route() for each selected routable row that has a suggestion."""
    out = []
    for r in p.routable:
        s = finance.route(r, p.rates, p.lanes)
        if s:
            out.append({**s, "row": r})
    return out


def _summary(links, p: Paths, routes: list[dict], keep) -> dict:
    saving = sum(r["saving"] for r in routes)
    high = sum(1 for r in routes if r["confidence"] == "high")
    n_main = sum(1 for r in p.facts
                 if r["is_open"] and r["size"] in ROUTABLE_SIZES and not r["routable"] and keep(r["project"]))
    n_unsized = sum(1 for r in p.facts if r["is_open"] and not r["size"] and keep(r["project"]))
    avg = sum(_expected(r, p.rates) for r in p.routable)
    return {"routed": len(p.routable), "routed_href": links.href(len(p.routable), fleet=False, routable=True),
            "n_main": n_main, "n_unsized": n_unsized, "suggested": len(routes), "high": high,
            "medium": len(routes) - high, "saving": saving, "committed": avg,
            "revenue": p.revenue_total or None}


# ------------------------------------------------------------------ the ladder
def _ladder(links, p: Paths) -> list[dict]:
    out = []
    for size in finance.SIZES:
        lad = finance.ladder(size, p.rates, p.lanes)
        path = finance._path(size, p.rates, p.lanes)  # the same rule as route()
        rungs = []
        for i, rg in enumerate(lad.rungs):
            fail = 100 - (rg.first_pass_used or 0.0)
            if rg.n == 0:
                flag = "no done rows: size average used"
            elif rg.target_ok:
                flag = ""
            elif rg.n < finance.TARGET_MIN_N:
                flag = f"under {finance.TARGET_MIN_N} rows: not a route target"
            else:
                flag = f"first-pass under {finance.FIRST_PASS_FLOOR}%: not a route target"
            rungs.append({
                "lane": rg.lane, "colour": fv.lane_colour(rg.lane, p.lanes), "n": rg.n,
                "n_href": links.href(rg.n, lane=rg.lane, size=size, state="done"),
                "first_pass": rg.first_pass_used, "size_avg": rg.n == 0, "thin": rg.n > 0 and rg.thin,
                "cost": rg.cost_used, "reached": 100 * rg.reached_by, "done_here": 100 * rg.done_here,
                "fails": fail, "flag": flag, "last": i == len(lad.rungs) - 1,
            })
        sonnet, opus = p.rates.get((p.lanes.rung(1), size)), p.rates.get((p.lanes.rung(2), size))
        n_open = sum(1 for r in p.routable if r["size"] == size)
        if path and path["kind"] == "ladder":
            head = {"kind": "ladder", "cost": lad.expected}
        elif path:
            local = p.rates.get((p.lanes.rung(0), size))
            head = {"kind": "lane", "name": path["name"], "cost": path["cost"], "ladder": lad.expected,
                    "local_n": local.n if local else 0}
        else:
            head = {"kind": "none", "ladder": lad.expected}
        out.append({
            "size": size, "rungs": rungs, "head": head, "expected": lad.expected,
            "sonnet": sonnet.cost_used if sonnet else None, "opus": opus.cost_used if opus else None,
            "open": n_open, "open_href": links.href(n_open, fleet=False, size=size, routable=True),
        })
    return out


# ------------------------------------------------------------------ suggestion cards
def _id_links(ids, shown=APPLY_IDS) -> dict:
    return {"ids": [{"id": i, "href": f"/task/{i}"} for i in ids[:shown]], "more": max(0, len(ids) - shown)}


def _apply_view(s: finance.Suggestion, lanes: finance.Lanes) -> dict:
    """What ``apply N`` does, for the card: a sentence and the rows it names (each a link to its task)."""
    a, rows = s.apply, list(s.apply.get("rows") or [])
    match a.get("action"):
        case "label":
            return {"lead": f"apply sets label {a['value']} on", **_id_links(rows)}
        case "priority":
            order = ", ".join(a["value"] or [])
            lead = f"apply sets priorities on {len(rows)} open rows, highest first, project order {order}; first"
            return {"lead": lead, **_id_links(rows)}
        case "size":
            return {"lead": f"apply {s.number}: M (the size is {_possessive(lanes.owner)} call) sets the size of "
                            f"{len(rows)} rows; first",
                    **_id_links(rows)}
    return {"lead": "nothing to apply automatically: " + (
        f"{lanes.owner} decides the plan" if s.kind == "tier" else f"{lanes.main} adds the line to the review prompt"),
        "ids": [], "more": 0}


def _possessive(name: str) -> str:
    """"Alex's", "the owner's"."""
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def _cards(links, p: Paths) -> list[dict]:
    cards = []
    for s in p.suggestions:
        parts = []
        if s.kind == "route":
            size = s.key.split("-")[1]
            by_lane = Counter(r["likely_lane"] for r in p.routable if r["id"] in set(s.rows))
            for lane, n in sorted(by_lane.items()):
                parts.append({"lane": lane, "n": n, "href": links.href(n, fleet=False, size=size, likely=lane,
                                                                      routable=True)})
        elif s.kind == "order" and s.rows:
            parts.append({"lane": None, "n": len(s.rows), "href": links.href(len(s.rows), fleet=False, routable=True)})
        tag = {"tier": "keeps cash steady", "order": "protects the quota", "review": "measurement",
               "resize": "data quality"}.get(s.kind)
        cards.append({
            "number": s.number, "key": s.key, "kind": s.kind, "title": s.title, "text": s.text,
            "saving": s.saving or None, "tag": tag, "confidence": s.confidence, "n_rows": len(s.rows),
            "parts": parts, "apply": _apply_view(s, p.lanes),
            "subset_note": p.sel is not None and s.kind in ("route", "order"),
        })
    return cards


# ------------------------------------------------------------------ practice scorecard
def _fp(rows) -> float | None:
    return 100 * sum(1 for r in rows if not r["trouble_events"]) / len(rows) if rows else None


def _numbers_for(p: Paths, *, kind=None, key=None, suffix=None) -> list[dict]:
    out = []
    for s in p.fleet:
        if (kind and s.kind != kind) or (key and s.key != key) or (suffix and not s.key.endswith(suffix)):
            continue
        out.append({"n": s.number, "key": s.key})
    return out


def _scorecard(links, p: Paths) -> list[dict]:
    done, rates = p.all_done, p.rates
    by = defaultdict(list)
    for r in done:
        by[_lane(r, p.lanes), r.get("size")].append(r)

    local_lane, sonnet_lane, opus_lane = p.lanes.rung(0), p.lanes.rung(1), p.lanes.rung(2)
    # Local first for XS and S
    sizes = []
    for size in ("XS", "S"):
        loc = len(by[local_lane, size])
        tot = sum(len(v) for (_ln, sz), v in by.items() if sz == size)
        sizes.append({"size": size, "local": loc, "total": tot,
                      "local_href": links.href(loc, lane=local_lane, size=size, state="done"),
                      "total_href": links.href(tot, size=size, state="done")})
    loc_rows = by[local_lane, "XS"] + by[local_lane, "S"]
    cc_rows = [r for sz in ("XS", "S") for ln in p.lanes.pool for r in by[ln, sz]]
    loc_fp, cc_fp = _fp(loc_rows), _fp(cc_rows)
    cc_costs = [finance.row_cost(r, p.lanes) for r in cc_rows]
    cc_costs = [float(c) for c in cc_costs if c is not None]
    local = {"sizes": sizes, "local": len(loc_rows), "total": sum(s["total"] for s in sizes), "fp": loc_fp,
             "cc_fp": cc_fp, "cc_n": len(cc_rows), "cc_cost": sum(cc_costs), "cc_nc": len(cc_costs),
             "verdict": "keep" if loc_fp is not None and loc_fp >= finance.FIRST_PASS_FLOOR else "tune",
             "apply": _numbers_for(p, suffix="-local")}

    # Opus only for L, or with a reason
    opus_by = {sz: by[opus_lane, sz] for sz in finance.SIZES}
    opus_n = sum(1 for r in done if _lane(r, p.lanes) == opus_lane)
    non_l = [r for r in done if _lane(r, p.lanes) == opus_lane and r.get("size") != "L"]
    non_l_costs = [float(c) for r in non_l if (c := finance.row_cost(r, p.lanes)) is not None]
    opus = {
        "n": opus_n, "n_href": links.href(opus_n, lane=opus_lane, state="done"),
        "non_l": len(non_l), "non_l_cost": sum(non_l_costs), "non_l_nc": len(non_l_costs),
        "by_size": [{"size": sz, "n": len(opus_by[sz]),
                     "href": links.href(len(opus_by[sz]), lane=opus_lane, size=sz, state="done")}
                    for sz in finance.SIZES],
        "unsized": sum(1 for r in done if _lane(r, p.lanes) == opus_lane and r.get("size") not in finance.SIZES),
        "m": [], "open_opus": sum(1 for r in p.routable if r["likely_lane"] == opus_lane),
        "verdict": "tune" if opus_n and len(non_l) / opus_n > 0.25 else "keep",
        "apply": _numbers_for(p, suffix="-sonnet"),
    }
    for lane in (sonnet_lane, opus_lane):
        rt = rates.get((lane, "M"))
        opus["m"].append({"lane": lane, "short": p.lanes.short.get(lane, lane), "cost": rt.cost if rt else None,
                          "fp": rt.first_pass if rt else None, "n": rt.n if rt else 0,
                          "href": links.href(rt.n if rt else 0, lane=lane, size="M", state="done"),
                          "thin": bool(rt and rt.n and rt.thin)})

    # Agent review of every PR: counted from the view's has_verdict flag (it never exposes result text)
    reviews = [r for r in done if str(r.get("title") or "").startswith("Review ")]
    with_v = [r for r in reviews if r.get("has_verdict")]
    rev_cost = sum(float(r["cost_usd"]) for r in reviews if r.get("cost_usd") is not None)
    review = {"n": len(reviews), "with_verdict": len(with_v), "without": len(reviews) - len(with_v), "cost": rev_cost,
              "verdict": "keep", "apply": _numbers_for(p, key="review-verdict")}

    # Plan first
    plans = [r for r in p.facts if r["kind"] == "task" and str(r.get("title") or "").startswith("Plan")]
    plan_ids = {r["id"] for r in plans}
    plan = {"n": len(plans), "cost": sum(float(r["cost_usd"]) for r in plans if r.get("cost_usd") is not None),
            "children": sum(1 for r in done if r.get("parent_id") in plan_ids), "verdict": "unknown"}

    # Row sizing
    sizing = finance.sizing_check(done, p.lanes)
    far = sum(sizing[sz].n_far for sz in finance.SIZES)  # every far-off row (far_off lists 8): the resize card's count
    costed = sum(sizing[sz].n_costed for sz in finance.SIZES)
    sz = {"sizes": [{"size": s, "n": sizing[s].n, "href": links.href(sizing[s].n, size=s, state="done"),
                     "avg": sizing[s].cost_avg} for s in ("S", "M")],
          "far": far, "costed": costed, "verdict": "tune" if costed and far / costed > 0.15 else "keep",
          "apply": _numbers_for(p, key="resize")}
    return [{"id": "local", **local}, {"id": "opus", **opus}, {"id": "review", **review}, {"id": "plan", **plan},
            {"id": "sizing", **sz}]


# ------------------------------------------------------------------ subscription
def _subscription(p: Paths) -> dict:
    q = p.quota_view
    tz = local_tz()
    ended = [w for w in p.windows if w.ended]
    capped = [w for w in ended if w.cap_hours]
    tier = next((s for s in p.fleet if s.kind == "tier"), None)
    consider = bool(tier and tier.title.startswith("Consider"))
    cap = capped[-1] if capped else None
    cur = next((w for w in p.windows if not w.ended), None)
    first = ended[0].start.astimezone(tz) if ended else None
    plus = EXTRA_PER_MONTH
    return {
        "ok": q["ok"], "no_burn": bool(q.get("no_burn")), "ended": len(ended), "capped": len(capped),
        "since": fv.fmt_day(first) if first else None,
        "cap_hours": cap.cap_hours if cap else 0,
        "cap_text": (f"{fv.fmt_when(cap.cap_from.astimezone(tz))} to {fv.fmt_when(cap.cap_to.astimezone(tz))}; reset "
                     f"{fv.fmt_when(cap.end.astimezone(tz))}") if cap and cap.cap_from else None,
        "risk": q["risk"].p_cap if q["ok"] else None, "pct": q.get("pct"), "tone": q.get("tone", ""),
        "resets": q.get("resets_text"), "reset_day": q["resets_text"].rsplit(",", 1)[0] if q["ok"] else None,
        "cur_since": fv.fmt_day(cur.start.astimezone(tz)) if cur else None,
        "plus": plus, "cash": p.cash_total, "cash_after": p.cash_total + plus,
        "cash_up": 100 * plus / p.cash_total if p.cash_total else None,
        "per_week": plus / (30.44 / 7), "verdict": "Consider 20x" if consider else "Stay on 5x",
        "keep": not consider, "usd_per_point": p.usd_per_point,
        "full_window": p.usd_per_point * 100 if p.usd_per_point else None,
        "tier_number": tier.number if tier else None,
    }


# ------------------------------------------------------------------ route groups and portfolio
def _src(row: dict, label_word: re.Pattern | None) -> str:
    labels = row.get("labels") or []
    if any(label_word and label_word.match(x) for x in labels) or "local-agent" in labels:
        return "label"
    return "brief" if row.get("lane_hint") else "rule"


def _groups(links, p: Paths, routes: list[dict], names) -> list[dict]:
    by_id = {r["id"]: r for r in routes}
    label_word = _label_word(p.lanes)
    groups: dict = defaultdict(list)
    for r in p.routable:
        groups[r["project"]].append(r)
    out = []
    for key, rows in groups.items():
        items = []
        for r in rows:
            s = by_id.get(r["id"])
            items.append({"id": r["id"], "href": f"/task/{r['id']}", "title": r["title"], "size": r["size"],
                          "likely": r["likely_lane"], "src": _src(r, label_word),
                          "route": s["target_name"] if s else None,
                          "then_up": bool(s and s["kind"] == "ladder"), "saving": s["saving"] if s else 0.0,
                          "confidence": s["confidence"] if s else None})
        items.sort(key=lambda i: (-i["saving"], i["id"]))
        saving = sum(i["saving"] for i in items)
        out.append({"key": key, "name": names.get(key) or key or "No project", "pc": _colour_of(key),
                    "rows": len(rows),  # project=none lists the rows without a project (task 1621)
                    "href": links.href(len(rows), fleet=False, project=key or "none", routable=True),
                    "n_sugg": sum(1 for i in items if i["route"]), "saving": saving,
                    "shown": items[:GROUP_ROWS], "left": max(0, len(items) - GROUP_ROWS)})
    out.sort(key=lambda g: (-g["saving"], -g["rows"], g["name"].casefold()))
    for i, g in enumerate(out):
        g["open"] = i == 0
    return out


def _portfolio(links, p: Paths, names) -> dict:
    commit, head = p.commit, p.headroom
    rows, running = [], 0.0
    for key in sorted(commit.projects, key=lambda k: (commit.projects[k].average, str(k))):
        c = commit.projects[key]
        before = running
        running += c.average
        fits = None if head is None else running <= head
        rows.append({
            "key": key, "name": names.get(key) or key or "No project", "pc": _colour_of(key), "rows": c.rows,
            "href": links.href(c.rows, fleet=False, project=key or "none", routable=True),  # none: no project
            "avg": c.average, "p50": c.p50, "p90": c.p90, "running": running, "fits": fits,
            "p90_over": head is not None and c.p90 is not None and c.p90 > max(head - before, 0),
        })
    total = commit.total
    return {
        "rows": rows, "headroom": head, "usd_per_point": p.usd_per_point, "left_pct": (
            100 - p.quota_view["pct"] if p.quota_view["ok"] else None),
        "total": {"avg": commit.total_avg, "p50": total.p50, "p90": total.p90, "rows": total.rows,
                  "href": links.href(total.rows, fleet=False, routable=True),
                  "fits": None if head is None else commit.total_avg <= head},
        "n": len(rows),
    }


# ------------------------------------------------------------------ the page
def context(store, sel: list[str] | None, now: datetime | None = None, *, lanes: finance.Lanes,
            finance_task: int = 0) -> dict:
    p = compute(store, now, sel, lanes=lanes)
    keep = (lambda x: True) if sel is None else (lambda x: x in sel)
    links = _Links(sel)
    names = {x["key"]: x["name"] for x in store._db.options()["projects"]}
    routes = _routes(p)

    summary = _summary(links, p, routes, keep)
    ladder = _ladder(links, p)
    cards = _cards(links, p)
    score = _scorecard(links, p)
    sub = _subscription(p)
    groups = _groups(links, p, routes, names)
    portfolio = _portfolio(links, p, names)

    subtitle = (f"Suggestions only: {fv.plural(len(p.suggestions), 'way')} to spend less or stay inside the quota, "
                f"from {fv.plural(len(p.all_done), 'done row')} and {fv.plural(len(p.routable), 'open routable row')}. "
                "Comment apply N to take one.")
    return {
        "ready": True, "subtitle": subtitle, "now": p.now, "subset": sel is not None, "summary": summary,
        "ladder": ladder, "cards": cards, "score": score, "sub": sub, "groups": groups, "portfolio": portfolio,
        "n_routable": len(p.routable), "finance_task": finance_task, "main": lanes.main, "thin_k": K,
        "figures": links.items,
        "month": fv.eastern_month(p.now),
        "how": fv.how_context(p.all_done, p.facts, len(p.routable), p.commit.total_avg, fv.eastern_month(p.now), p.kwh,
                              p.lanes),
    }
