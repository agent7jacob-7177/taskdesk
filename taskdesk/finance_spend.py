"""Finance, Spend view (task 2795; contract docs/PAGES.md "Spend", definitions docs/FINANCE.md).

``context(store, sel, lanes=..., by=...)``: *store* is a ``fin_db.FinanceStore``; *sel* is the chosen project keys
(sorted list), or None for all projects; *lanes* the registry's Finance lanes (``finance.lanes_of``); *by* is
``"model"`` or anything else for ``"project"``. Returns the template context (``ready`` True). Read-only; Eastern time.

Metered = done task rows with ``cost_usd > 0``, dated by ``done_at`` (Eastern). Every drill-down link is listed in
``figures`` (href, rows, usd) so tests can verify each link matches ``/list``.
"""
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlencode

from taskdesk import finance, quota
from taskdesk import finance_view as fv
from taskdesk.views.flow import local_tz

TOP_CHART_PROJECTS = 5
TOP_LIST_PROJECTS = 8
WEEK = timedelta(days=7)


def _basis(row: dict, month: fv.Month, kwh: float | None) -> str:
    amount = float(row["amount_usd"])
    match row["cadence"]:
        case "month":
            return f"{fv.fmt_money(amount)} / month"
        case "year":
            return f"{fv.fmt_money(amount)} / year"
        case "once" if row["spread_months"]:
            return f"{fv.fmt_money(amount)} one time, spread over {row['spread_months']} months"
        case "once":
            return f"{fv.fmt_money(amount)} one time, in {row['starts_on']:%b %Y}"
        case "per_kwh":
            used = f"{kwh:,.0f} kWh in {month.name}" if kwh is not None else "no power reading"
            return f"{fv.fmt_money(amount)} per kWh, {used}"
    return ""


def _ledger_group(row: dict) -> str:
    """Group a ledger cost row by what it is (category or per-kWh cadence), never by its item or vendor name."""
    if row["category"] == "electricity" or row["cadence"] == "per_kwh":
        return "power"
    if row["category"] == "hardware":
        return "hardware"
    return "subscriptions"


def _spend_href(sel: list[str] | None, by: str) -> str:
    q = {}
    if sel:
        q["project"] = ",".join(sel)
    if by == "model":
        q["by"] = "model"
    return "/finance?" + urlencode(q) if q else "/finance"


class _Figures:
    """Collects every drill-down link with the rows and dollars it must list."""

    def __init__(self, sel):
        from taskdesk.views.finance import list_href  # views.finance imports this module
        self._href, self.sel, self.items = list_href, sel, []

    def href(self, project=None, **filters) -> str:
        return self._href(project=project if project is not None else self.sel, **filters)

    def cell(self, rows: int, usd: float, project=None, **filters) -> dict:
        """A dollar figure that links to its rows (none, when it sums none)."""
        if not rows:
            return {"usd": None, "href": None, "rows": 0}
        href = self.href(project, **filters)
        self.items.append({"href": href, "rows": rows, "usd": usd})
        return {"usd": usd, "href": href, "rows": rows}


def context(store, sel: list[str] | None, now: datetime | None = None, *, lanes: finance.Lanes,
            by: str | None = None) -> dict:
    tz = local_tz()
    now = (now or datetime.now(tz)).astimezone(tz)
    today, month = now.date(), fv.eastern_month(now)
    by_mode = "model" if by == "model" else "project"
    figs = _Figures(sel)
    keep = (lambda p: True) if sel is None else (lambda p: p in sel)

    facts = store.facts()
    names = {p["key"]: p["name"] for p in store._db.options()["projects"]}
    all_done = [r for r in facts if r["kind"] == "task" and r["status"] == "done"]
    done = [r for r in all_done if keep(r["project"])]

    # -- metered rows: done, cost > 0, dated by done_at
    metered = []
    for r in done:
        usd = float(r["cost_usd"] or 0)
        if usd > 0:
            day = r["done_at"].astimezone(tz).date() if r["done_at"] else None
            metered.append({"usd": usd, "project": r["project"], "lane": finance.lane_of(r, lanes), "day": day,
                            "at": r["done_at"], "month": day is not None and day.replace(day=1) == month.first})
    dated = [m for m in metered if m["day"] is not None]
    day0 = min((m["day"] for m in dated), default=None)
    total_usd = sum(m["usd"] for m in metered)
    month_rows = [m for m in metered if m["month"]]
    month_usd = sum(m["usd"] for m in month_rows)

    # -- power and cash (the ledger is whole: it is not split by the project selection)
    power = quota.power_kwh(now - WEEK, now)
    watts = sum(power.watts_avg.values()) if power.watts_avg else None
    kwh = watts * 24 * month.days / 1000 if watts is not None else None
    cash_rows = store.cash_month(month.first, kwh)
    costs = [c for c in cash_rows if c["kind"] == "cost"]
    revenue = [c for c in cash_rows if c["kind"] == "revenue"]
    cash_total = sum(c["monthly_usd"] or 0 for c in costs)
    revenue_total = sum(c["monthly_usd"] or 0 for c in revenue)
    lines = sum(1 for c in costs if c["monthly_usd"])
    has_power = any(c["category"] == "electricity" or c["cadence"] == "per_kwh" for c in costs)
    no_power = any(c["cadence"] == "per_kwh" for c in costs) and kwh is None

    # -- month and lane aggregates
    proj_month = defaultdict(lambda: [0.0, 0])
    lane_month = defaultdict(float)
    for m in month_rows:
        proj_month[m["project"]][0] += m["usd"]
        proj_month[m["project"]][1] += 1
        lane_month[m["lane"]] += m["usd"]

    # -- how-note context (reuses shared finance rules)
    rates = finance.rate_table(all_done, lanes)
    routable = [r for r in facts if r["routable"] and keep(r["project"])]
    commit = finance.committed(routable, rates, all_done, lanes=lanes)

    # ================================================================ KPI strip
    kpis = {
        "cash": {"usd": cash_total, "lines": lines, "estimate": has_power, "no_power": no_power},
        "metered": {
            "usd": month_usd, "total": total_usd, "since": day0,
            "lanes": [{"lane": ln, "usd": lane_month[ln], "colour": f"var(--g-{fv.lane_slot(ln, lanes)})"}
                      for ln in lanes.all if lane_month[ln] > 0],
        },
        "multiple": month_usd / cash_total if cash_total else None,
        "revenue": {
            "usd": revenue_total if revenue_total > 0 else None,
            "items": [{"item": r["item"], "vendor": r["vendor"], "usd": r["monthly_usd"], "source": r["source"]}
                      for r in revenue if (r["monthly_usd"] or 0) > 0],
        },
    }
    subtitle = (f"{month.name}: {fv.fmt_money(cash_total, True)} cash and {fv.fmt_money(month_usd, True)} of metered "
                f"quota so far, from {fv.plural(len(month_rows), 'done row')} with a cost. "
                "Cash is paid; metered is quota used.")

    # ================================================================ one chart (by project / by model)
    names_of = {k: names.get(k) or k for k in {m["project"] for m in metered} if k}
    chart_data = None
    if dated:
        last = max(today, max(m["day"] for m in dated))
        first = fv.chart_first(day0, last)  # four weeks at most
        days = fv.month_days(first, last)
        shown = [m for m in dated if m["day"] >= first]
        values, hrefs, titles = {}, {}, {}
        if by_mode == "model":
            shown_lane = defaultdict(float)
            by_lane = defaultdict(lambda: [0.0, 0])
            for m in shown:
                shown_lane[m["lane"]] += m["usd"]
                s = by_lane[(m["day"], m["lane"])]
                s[0] += m["usd"]
                s[1] += 1
            legend = [{"key": ln, "label": lanes.name(ln), "colour": f"var(--g-{fv.lane_slot(ln, lanes)})"}
                      for ln in lanes.all if shown_lane[ln] > 0]
            for (d, ln), (usd, n) in by_lane.items():
                values[d, ln] = usd
                titles[d, ln] = f"{lanes.name(ln)} · {fv.fmt_day(d)} · {fv.fmt_money(usd)} · {fv.plural(n, 'row')}"
                hrefs[d, ln] = figs.href(lane=ln, done_on=d, kind="task", costed=True)
                figs.items.append({"href": hrefs[d, ln], "rows": n, "usd": usd})
            aria = "Daily metered dollars by model"
        else:
            win_spend = defaultdict(float)
            for m in shown:
                win_spend[m["project"]] += m["usd"]
            pseries = fv.project_series(win_spend, names_of, TOP_CHART_PROJECTS, colour_of=_colour_of, fill=True)
            member_of = {k: s["key"] for s in pseries for k in s["members"]}
            legend = _chart_series(pseries, {m["project"] for m in shown})
            series_of = {s["key"]: s for s in legend}
            by_proj = defaultdict(lambda: [0.0, 0])
            for m in shown:
                s = by_proj[(m["day"], member_of.get(m["project"], "none"))]
                s[0] += m["usd"]
                s[1] += 1
            for (d, key), (usd, n) in by_proj.items():
                s = series_of[key]
                values[d, key] = usd
                titles[d, key] = f"{s['label']} · {fv.fmt_day(d)} · {fv.fmt_money(usd)} · {fv.plural(n, 'row')}"
                if s["key"] == "none":
                    hrefs[d, key] = figs.href(project="none", done_on=d, kind="task", costed=True)
                    figs.items.append({"href": hrefs[d, key], "rows": n, "usd": usd})
                elif s["members"]:
                    hrefs[d, key] = figs.href(s["members"], done_on=d, kind="task", costed=True)
                    figs.items.append({"href": hrefs[d, key], "rows": n, "usd": usd})
            aria = "Daily metered dollars by project"

        chart_data = {
            "desktop": fv.stacked_chart(days, legend, values, hrefs, titles, height=250, label=aria),
            "phone": fv.stacked_chart(days, legend, values, hrefs, titles, width=380, height=180, compact=True,
                                      label=aria),
            "legend": legend,
            "first": first, "last": last, "since": day0, "clipped": first > day0,
            "undated": len(metered) - len(dated),
        }

    switch = {
        "by": by_mode,
        "project_href": _spend_href(sel, "project"),
        "model_href": _spend_href(sel, "model"),
    }

    # ================================================================ Projects (top 8 + rest closed)
    proj_items = []
    for key, (usd, n) in proj_month.items():
        if usd <= 0:
            continue
        name = "No project" if key is None else (names.get(key) or key)
        proj_items.append({
            "key": key,
            "name": name,
            "usd": usd,
            "rows": n,
            "amount": figs.cell(n, usd, "none" if key is None else key, kind="task", costed=True,
                                 done_month=month.key),
            "per_task": usd / n if n else None,
        })
    proj_items.sort(key=lambda r: (-r["usd"], r["key"] is None, r["name"].casefold()))
    max_proj_usd = proj_items[0]["usd"] if proj_items else 1.0
    for r in proj_items:
        r["bar_pct"] = 100.0 * r["usd"] / max_proj_usd
    proj_top = proj_items[:TOP_LIST_PROJECTS]
    proj_rest = proj_items[TOP_LIST_PROJECTS:]
    proj_rest_usd = sum(r["usd"] for r in proj_rest)
    proj_rest_rows = sum(r["rows"] for r in proj_rest)

    # ================================================================ What I pay a month (3 closed groups)
    grouped = {"subscriptions": [], "hardware": [], "power": []}
    for c in costs:
        grouped[_ledger_group(c)].append({
            "item": c["item"],
            "vendor": c["vendor"],
            "basis": _basis(c, month, kwh),
            "usd": c["monthly_usd"],
            "status": c["confidence"],
            "source": c["source"],
            "spread_months": c["spread_months"],
            "none": c["monthly_usd"] is None,
            "once": c["cadence"] == "once" and not c["spread_months"],
        })
    for items in grouped.values():
        items.sort(key=lambda i: (-(i["usd"] or 0), i["item"].casefold()))

    hw_items = grouped["hardware"]
    hw_spreads = {i["spread_months"] for i in hw_items if i["spread_months"]}
    if hw_items:
        if len(hw_spreads) == 1:
            m = next(iter(hw_spreads))
            spread_txt = f"{m // 12} years" if m >= 24 and m % 12 == 0 else fv.plural(m, "month")
            hw_sub = f"{fv.plural(len(hw_items), 'purchase')}, spread over {spread_txt}"
        else:
            hw_sub = f"{fv.plural(len(hw_items), 'purchase')}, spread over their months"
    else:
        hw_sub = "import pending"

    pw_items = grouped["power"]
    if no_power:
        pw_sub = "no power reading"
    elif pw_items and any(i["status"] == "assumed" for i in pw_items):
        pw_sub = "estimate"
    elif pw_items:
        pw_sub = fv.plural(len(pw_items), "item")
    else:
        pw_sub = "none in the ledger"

    sub_items = grouped["subscriptions"]
    sub_sub = fv.plural(len(sub_items), "item") if sub_items else "none in the ledger"

    ledger_groups = [
        {"key": "subscriptions", "title": "Subscriptions and accounts", "sub": sub_sub,
         "usd": sum(i["usd"] or 0 for i in sub_items), "items": sub_items,
         "empty_note": "No subscriptions or accounts in the ledger."},
        {"key": "hardware", "title": "Hardware", "sub": hw_sub,
         "usd": sum(i["usd"] or 0 for i in hw_items), "items": hw_items,
         "empty_note": "Home-lab purchases are not imported yet."},
        {"key": "power", "title": "Power", "sub": pw_sub,
         "usd": sum(i["usd"] or 0 for i in pw_items), "items": pw_items,
         "empty_note": "No electricity line in the ledger."},
    ]

    return {
        "ready": True, "by": by_mode, "subtitle": subtitle, "month": month, "today": today, "now": now,
        "kpis": kpis, "chart": chart_data, "switch": switch,
        "proj_top": proj_top, "proj_rest": proj_rest, "proj_rest_usd": proj_rest_usd, "proj_rest_rows": proj_rest_rows,
        "ledger_groups": ledger_groups, "ledger_total": cash_total, "ledger_lines": lines,
        "hardware_pending": not hw_items,
        "figures": figs.items,
        "how": fv.how_context(all_done, facts, len(routable), commit.total_avg, month, kwh, lanes),
        "subset": sel is not None,
    }


def _colour_of(key):
    from taskdesk.ui import project_colour
    return project_colour(key)


def _chart_series(pseries, shown):
    """The series a daily chart draws: those with spend on its days (*shown*: the projects of the rows it shows).
    "Other projects (N)" counts only the projects with spend on those days (FINANCE.md review finding)."""
    out = []
    for s in pseries:
        if s["key"] == "none":
            if None in shown:
                out.append(s)
            continue
        members = [k for k in s["members"] if k in shown]
        if not members:
            continue
        if s["key"] == "other":  # members stay whole: a bar's link adds done_on, so it counts that day's rows only
            s = {**s, "label": f"Other projects ({len(members)})", "n": len(members)}
        out.append(s)
    return out
