"""The Finance suggestions (task 1595; contract docs/FINANCE.md "Suggestions").

``compute(store, now, sel=None, lanes=...) -> Paths``: the suggestions and everything they are built from. The Planned
page (``finance_planned``) and ``finance_apply`` (run by the main agent, never by the web app) both call it, so a
suggestion has the same number and key in both. ``finance_apply`` passes no selection. The page passes the chosen
projects, so its route and order suggestions list only the selected rows; each keeps the number it has for all
projects, which is the number ``apply N`` refers to.

Fleet-wide, whatever is selected: the rates, the quota, and the plan, review and resize suggestions. The lanes are the
entity registry's (``finance.lanes_of``). The Finance epic (where ``apply N`` comments land) is the registry setting
``finance_epic`` (``finance_epic()``).
"""
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from taskdesk import fin_db, finance, quota
from taskdesk import finance_view as fv
from taskdesk.finance_risk import _quota
from taskdesk.views.flow import local_tz

EXTRA_PER_MONTH = 100  # Max 20x costs this much more a month than Max 5x
HISTORY = timedelta(days=56)  # quota readings: enough windows to say how often the cap was hit
WEEK = timedelta(days=7)


def finance_epic(reg) -> int:
    """The Finance epic's task id (registry setting finance_epic): the owner's ``apply N`` comments land there, where
    the main agent's ingest job reads them. 0 = none: the Planned page hides the note box."""
    try:
        return max(0, int(reg.setting("finance_epic", "0") or 0))
    except ValueError:
        return 0


@dataclass(frozen=True)
class Paths:
    """Everything the suggestions and the page need. ``suggestions`` are for the selection (``sel``), numbered as for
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
    quota_view: dict  # finance_risk._quota(): the simulated risk ({"ok": False} with no reading)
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
