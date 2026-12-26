"""Finance, Spend view (task 1593; concept Spend A "Statement"; contract docs/FINANCE.md).

``context(store, sel, lanes=...)``: *store* is a ``fin_db.FinanceStore``; *sel* is the chosen project keys (sorted
list), or None for all projects; *lanes* the registry's Finance lanes (``finance.lanes_of``). Returns the template
context (``ready`` True). Read-only; Eastern time.

Metered = done task rows with ``cost_usd > 0``, dated by ``done_at`` (Eastern). "Rows with a cost" means exactly that
everywhere in this view, so every ``costed=1`` link lists the rows a figure sums. Every link the page makes is also
listed in ``figures`` (href, rows, usd) so a test can follow each one.
"""
from collections import defaultdict
from datetime import datetime, timedelta

from taskdesk import finance, finance_usage, quota
from taskdesk import finance_view as fv
from taskdesk.views.flow import local_tz

TOP_PROJECTS = 5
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


def context(store, sel: list[str] | None, now: datetime | None = None, *, lanes: finance.Lanes) -> dict:
    tz = local_tz()
    now = (now or datetime.now(tz)).astimezone(tz)
    today, month = now.date(), fv.eastern_month(now)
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
    has_power = any(c["cadence"] == "per_kwh" for c in costs)

    # -- quota
    first_start = datetime.combine(day0 or today, datetime.min.time(), tz)
    hist = quota.quota_history(first_start, now, host=lanes.quota_host)
    quota_ok = hist.now_pct is not None and not hist.stale
    cur_start = hist.resets_at - WEEK if hist.resets_at else None
    windows = finance.quota_windows(hist.series, cur_start) if hist.series else []

    # -- aggregates
    proj = defaultdict(lambda: {"month": 0.0, "month_n": 0, "usd": 0.0, "nc": 0, "n": 0})
    lane = defaultdict(lambda: {"month": 0.0, "month_n": 0, "usd": 0.0, "nc": 0, "n": 0})
    for r in done:
        proj[r["project"]]["n"] += 1
        lane[finance.lane_of(r, lanes)]["n"] += 1
    for m in metered:
        for agg in (proj[m["project"]], lane[m["lane"]]):
            agg["usd"] += m["usd"]
            agg["nc"] += 1
            if m["month"]:
                agg["month"] += m["usd"]
                agg["month_n"] += 1

    # -- committed: the routable open rows, one set for the table, the lanes and the total
    rates = finance.rate_table(all_done, lanes)
    routable = [r for r in facts if r["routable"] and keep(r["project"])]
    commit = finance.committed(routable, rates, all_done, lanes=lanes)
    lane_commit = defaultdict(lambda: [0.0, 0])
    for r in routable:
        rate = rates.get((r["likely_lane"], r["size"]))
        lane_commit[r["likely_lane"]][0] += (rate.cost_used or 0.0) if rate else 0.0
        lane_commit[r["likely_lane"]][1] += 1

    # -- cash by project and by lane
    proj_cash = defaultdict(float)
    shared_cash = 0.0
    for c in costs:
        if c["project"]:
            proj_cash[c["project"]] += c["monthly_usd"] or 0
        else:
            shared_cash += c["monthly_usd"] or 0
    lane_cash = defaultdict(float)
    fleet_month = defaultdict(float)  # the subscription splits over the whole fleet, not the selection
    for r in all_done:
        usd = float(r["cost_usd"] or 0)
        d = r["done_at"].astimezone(tz).date() if r["done_at"] else None
        if usd > 0 and d is not None and d.replace(day=1) == month.first and finance.lane_of(r, lanes) in lanes.quota:
            fleet_month[finance.lane_of(r, lanes)] += usd
    fleet_total = sum(fleet_month.values())
    for c in costs:
        amount = c["monthly_usd"] or 0
        if c["category"] == "subscription" and fleet_total:
            for ln, v in fleet_month.items():
                lane_cash[ln] += amount * v / fleet_total
        elif c["category"] == "electricity":
            if lanes.ladder:  # power runs the local model: the ladder's first lane
                lane_cash[lanes.ladder[0]] += amount
    no_lane_cash = cash_total - sum(lane_cash.values())

    # ================================================================ KPI strip
    kpis = {
        "cash": {"usd": cash_total, "lines": lines, "estimate": has_power, "no_power": has_power and kwh is None},
        "metered": {"usd": month_usd, "total": total_usd, "since": day0,
                    "lanes": [{"lane": ln, "usd": lane[ln]["month"], "colour": fv.lane_colour(ln, lanes)}
                              for ln in lanes.all if lane[ln]["month"] > 0]},
        "multiple": month_usd / cash_total if cash_total else None,
        "quota": {"pct": hist.now_pct if quota_ok else None,
                  "resets": hist.resets_at.astimezone(tz) if hist.resets_at else None,
                  "since": cur_start.astimezone(tz) if cur_start else None,
                  "warn": quota_ok and hist.now_pct > 80},
        "revenue": {"usd": revenue_total if revenue else None},
    }
    subtitle = (f"{month.name}: {fv.fmt_money(cash_total, True)} cash and {fv.fmt_money(month_usd, True)} of metered "
                f"quota so far, from {fv.plural(len(month_rows), 'done row')} with a cost. "
                "Cash is paid; metered is quota used.")

    # ================================================================ charts and phone bars
    names_of = {k: names.get(k) or k for k in proj if k}
    charts, phone = {}, {}
    slot = {}  # project -> colour slot: the chart's, so a pill matches its bars; the Other projects are grey
    if day0 is not None:
        last = max(today, max(m["day"] for m in dated))
        first = fv.chart_first(day0, last)  # four weeks at most; the totals and tables keep the whole history
        days = fv.month_days(first, last)
        shown = [m for m in dated if m["day"] >= first]
        win_spend = defaultdict(float)
        for m in metered:  # to date: the legend and the phone bars name every project with spend
            win_spend[m["project"]] += m["usd"]
        pseries = fv.project_series(win_spend, names_of, TOP_PROJECTS, colour_of=_colour_of)
        member_of = {k: s["key"] for s in pseries for k in s["members"]}
        slot = {k: int(s["colour"].removeprefix("var(--pc-").removesuffix(")")) for s in pseries for k in s["members"]}
        lseries = [{"key": ln, "label": lanes.name(ln), "colour": fv.lane_colour(ln, lanes)}
                   for ln in lanes.all if lane[ln]["usd"] > 0]
        by_proj, by_lane = defaultdict(lambda: [0.0, 0]), defaultdict(lambda: [0.0, 0])
        for m in shown:
            s = by_proj[(m["day"], member_of.get(m["project"], "none"))]
            s[0] += m["usd"]
            s[1] += 1
            s = by_lane[(m["day"], m["lane"])]
            s[0] += m["usd"]
            s[1] += 1
        bands, window_rows = _bands(windows, dated, first, tz)
        line = [(fv.day_fraction(t, first, tz), v) for t, v in hist.series]
        cseries = _chart_series(pseries, {m["project"] for m in shown})
        series_of = {s["key"]: s for s in cseries}
        p_values, p_hrefs, p_titles = {}, {}, {}
        for (d, key), (usd, n) in by_proj.items():
            s = series_of[key]
            p_values[d, key] = usd
            p_titles[d, key] = f"{s['label']} · {fv.fmt_day(d)} · {fv.fmt_money(usd)} · {fv.plural(n, 'row')}"
            if s["key"] == "none":
                # Rows without a project: project=none selects them.
                p_hrefs[d, key] = figs.href(project="none", done_on=d, costed=True)
                figs.items.append({"href": p_hrefs[d, key], "rows": n, "usd": usd})
            elif s["members"]:
                p_hrefs[d, key] = figs.href(s["members"], done_on=d, costed=True)
                figs.items.append({"href": p_hrefs[d, key], "rows": n, "usd": usd})
        l_values, l_hrefs, l_titles = {}, {}, {}
        for (d, ln), (usd, n) in by_lane.items():
            l_values[d, ln] = usd
            l_titles[d, ln] = f"{lanes.name(ln)} · {fv.fmt_day(d)} · {fv.fmt_money(usd)} · {fv.plural(n, 'row')}"
            l_hrefs[d, ln] = figs.href(lane=ln, done_on=d, costed=True)
            figs.items.append({"href": l_hrefs[d, ln], "rows": n, "usd": usd})
        charts = {
            "project": fv.stacked_chart(days, cseries, p_values, p_hrefs, p_titles, line=line, bands=bands, height=300,
                                        label="Daily metered dollars by project with the 7-day quota line"),
            "lane": fv.stacked_chart(days, lseries, l_values, l_hrefs, l_titles, line=line, bands=bands, height=260,
                                     label="Daily metered dollars by lane with the 7-day quota line"),
            "project_legend": cseries, "lane_legend": lseries,
            "first": first, "last": last, "since": day0, "clipped": first > day0,
            "undated": len(metered) - len(dated),
        }
        p_tot = defaultdict(lambda: [0.0, 0])
        for m in metered:
            p_tot[member_of.get(m["project"], "none")][0] += m["usd"]
            p_tot[member_of.get(m["project"], "none")][1] += 1
        phone = {
            "projects": [_bar(figs, s["label"], p_tot[s["key"]][0], p_tot[s["key"]][1], s["colour"],
                              project=s["members"], costed=True, state="done") if s["members"] else
                         {"label": s["label"], "usd": p_tot[s["key"]][0], "colour": s["colour"], "href": None}
                         for s in pseries],
            "windows": [{"label": r["label"], "usd": r["usd"], "colour": "var(--acc)", "href": None,
                         "peak": r["peak"]} for r in window_rows],
            "lanes": [_bar(figs, s["label"], lane[s["key"]]["usd"], lane[s["key"]]["nc"], s["colour"],
                           lane=s["key"], costed=True, state="done") for s in lseries],
        }

    # ================================================================ projects table
    keys = ({k for k in proj if k and proj[k]["usd"] > 0} | {k for k in commit.projects if k} | set(proj_cash))
    keys = {k for k in keys if keep(k)}
    ordered = sorted(keys, key=lambda k: (-proj[k]["usd"] if k in proj else 0, (names.get(k) or k).casefold()))

    def prow(label_key, p, cm, cash, project, name, pc):
        return {
            "key": label_key, "name": name, "pc": pc,
            "month": figs.cell(p["month_n"], p["month"], project, costed=True, done_month=month.key),
            "todate": figs.cell(p["nc"], p["usd"], project, costed=True, state="done"),
            "per_row": _per_row(p["usd"], p["nc"], p["n"]),
            "share": fv.share(p["usd"], total_usd),
            "committed": _commit_cell(figs, cm, project) if cm else None,
            "cash": cash or None,
        }

    empty = {"month": 0.0, "month_n": 0, "usd": 0.0, "nc": 0, "n": 0}
    proj_rows = [prow(k, proj.get(k, empty), commit.projects.get(k), proj_cash.get(k), k, names.get(k) or k,
                      slot.get(k, 7 if slot else _colour_of(k))) for k in ordered]
    none_row = None
    if sel is None:  # rows without a project: project=none selects them
        p = proj.get(None, empty)
        cm = commit.projects.get(None)
        none_row = {
            "key": None, "name": "No project", "pc": 7,
            "month": figs.cell(int(p["month_n"]), p["month"], project="none", costed=True, done_month=month.key),
            "todate": figs.cell(int(p["nc"]), p["usd"], project="none", costed=True, state="done"),
            "per_row": _per_row(p["usd"], p["nc"], p["n"]), "share": fv.share(p["usd"], total_usd),
            "committed": _commit_cell(figs, cm, "none") if cm else None, "cash": None,
        }
    all_cash = cash_total if sel is None else sum(proj_cash[k] for k in keys)
    proj_total = {
        "name": "All projects" if sel is None else "Selected projects",
        "month": figs.cell(len(month_rows), month_usd, costed=True, done_month=month.key),
        "todate": figs.cell(len(metered), total_usd, costed=True, state="done"),
        "per_row": _per_row(total_usd, len(metered), len(done)),
        "share": 100.0 if total_usd else None,
        "committed": {"usd": commit.total_avg, "rows": commit.total.rows, "p90": None,
                      "href": figs.href(routable=True) if commit.total.rows else None},
        "cash": all_cash,
    }
    if proj_total["committed"]["href"]:
        figs.items.append({"href": proj_total["committed"]["href"], "rows": commit.total.rows, "usd": commit.total_avg})
    proj_sim = {"p50": commit.total.p50, "p90": commit.total.p90}

    # ================================================================ lanes table
    lane_rows = []
    for ln in lanes.all:
        a = lane.get(ln, empty)
        unmeasured = ln in lanes.unmeasured
        cm_usd, cm_n = lane_commit.get(ln, (0.0, 0))
        lane_rows.append({
            "lane": ln, "colour": fv.lane_colour(ln, lanes), "unmeasured": unmeasured,
            "month": figs.cell(a["month_n"], a["month"], lane=ln, costed=True, done_month=month.key),
            "todate": figs.cell(a["nc"], a["usd"], lane=ln, costed=True, state="done"),
            "per_row": _per_row(a["usd"], a["nc"], a["n"], unmeasured),
            "share": fv.share(a["usd"], total_usd),
            "committed": ({"usd": cm_usd, "rows": cm_n, "p90": None, "href": figs.href(likely=ln, routable=True)}
                          if cm_n else None),
            "cash": lane_cash.get(ln) or None,
        })
        if cm_n:
            figs.items.append({"href": lane_rows[-1]["committed"]["href"], "rows": cm_n, "usd": cm_usd})
    lane_total = {**{k: proj_total[k] for k in ("month", "todate", "per_row", "share", "committed")},
                  "cash": cash_total}

    # ================================================================ ledger
    ledger = [{"item": c["item"], "vendor": c["vendor"], "basis": _basis(c, month, kwh), "usd": c["monthly_usd"],
               "status": c["confidence"], "source": c["source"], "revenue": c["kind"] == "revenue",
               "none": c["monthly_usd"] is None, "once": c["cadence"] == "once" and not c["spread_months"]}
              for c in sorted(cash_rows, key=lambda c: (c["kind"] != "cost", -(c["monthly_usd"] or 0)))]

    return {
        "ready": True, "subtitle": subtitle, "month": month, "today": today, "now": now,
        "kpis": kpis, "charts": charts, "phone": phone,
        "proj_rows": proj_rows, "none_row": none_row, "shared_cash": shared_cash, "proj_total": proj_total,
        "proj_sim": proj_sim, "lane_rows": lane_rows, "no_lane_cash": no_lane_cash, "lane_total": lane_total,
        "ledger": ledger, "ledger_total": cash_total, "ledger_lines": lines, "hardware_pending": not any(
            c["category"] == "hardware" for c in cash_rows),
        "subscriptions": finance_usage.subscriptions(store, today),
        "figures": figs.items,
        "how": fv.how_context(all_done, facts, len(routable), commit.total_avg, month, kwh, lanes),
        "subset": sel is not None, "totals": {"month": month_usd, "todate": total_usd, "cash": cash_total,
                                              "proj_cash": dict(proj_cash), "shared": shared_cash},
    }


def _colour_of(key):
    from taskdesk.ui import project_colour
    return project_colour(key)


def _per_row(usd: float, nc: int, n: int, unmeasured: bool = False) -> dict:
    """Per row with a cost: dollars ÷ rows with a cost, over the same period (to date). Not-measured lanes show no
    dollars, only how many of their done rows have a cost."""
    return {"usd": None if unmeasured or not nc else usd / nc, "nc": nc, "n": n, "unmeasured": unmeasured,
            "have": fv.share(nc, n)}


def _commit_cell(figs, cm, project) -> dict:
    href = None
    if figs is not None and cm.rows:
        href = figs.href(project, routable=True)
        figs.items.append({"href": href, "rows": cm.rows, "usd": cm.average})
    return {"usd": cm.average, "p90": cm.p90, "rows": cm.rows, "href": href}


def _bar(figs, label, usd, rows, colour, **filters) -> dict:
    href = figs.href(**filters) if rows else None
    if href:
        figs.items.append({"href": href, "rows": rows, "usd": usd})
    return {"label": label, "usd": usd, "colour": colour, "href": href}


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


def _bands(windows, dated, day0, tz):
    """Quota windows as chart bands (fractional days from day0, the chart's first day) and as phone rows (dollars and
    peak per window). Windows that ended before day0 are left out of both."""
    bands, rows = [], []
    for w in windows:
        if fv.day_fraction(w.end, day0, tz) <= 0:
            continue
        usd = sum(m["usd"] for m in dated if m["at"] is not None and w.start <= m["at"] < w.end)
        cur = not w.ended
        a, b = w.start.astimezone(tz), w.end.astimezone(tz)
        label = f"{fv.fmt_day(a)}–{fv.fmt_day(b)}{' so far' if cur else ''}"
        bands.append({"start": fv.day_fraction(w.start, day0, tz), "end": fv.day_fraction(w.end, day0, tz),
                      "label": label, "usd": usd, "cur": cur, "cap_hours": w.cap_hours})
        rows.append({"label": f"{label} · peak {w.peak:.0f}%", "usd": usd, "peak": w.peak})
    return bands, rows
