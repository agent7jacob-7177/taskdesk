"""Finance, Risk view (task 1594; concept Risk A "Rate manual"; contract docs/FINANCE.md).

``context(store, sel)``: *store* is a ``fin_db.FinanceStore``; *sel* is the chosen project keys (sorted list) or
None for all projects. Returns the template context (``ready`` True). Read-only; Eastern time; simulations seeded.

Fleet-wide, whatever is selected: the rate manual, the quota risk, the lane curves and the size stats (a rate needs
every done row). Filtered to the selection: the committed bars, the started rows past their lane's P90 and the
far-off rows. Every figure that counts rows links to /list; the link and its row count are listed in ``figures`` so
a test can follow each one (the quota figures are readings, not rows: they carry tooltips, not links).
"""
import math
from collections import Counter
from datetime import UTC, date, datetime, timedelta

from taskdesk import finance, quota
from taskdesk import finance_view as fv
from taskdesk.finance import K
from taskdesk.views.flow import local_tz

WEEK = timedelta(days=7)
HISTORY = timedelta(days=21)  # the quota readings fetched: one window and a bit, for the burn and the daily increments
INCREMENT_DAYS = 14
PRACTICE_PROJECT = "books"
PRACTICE_ON = date(2026, 12, 14)  # Opus moved to Sonnet
PRACTICE_NOTE = "Opus moved to Sonnet"
TICK_GAP_H = 0.2  # P90 ticks closer than this must not share a row (each lane has its own)
TICK_AXIS_H = 12.0  # the P90 strip's axis; a lane beyond it is marked with an arrow at the edge
FAR_OFF_SHOWN = 8


class _Links:
    """Builds /list links and keeps each one with the rows it must list (``items``)."""

    def __init__(self, sel):
        from taskdesk.views.finance import list_href  # views.finance imports this module
        self._href, self.sel, self.items = list_href, sel, []

    def href(self, rows: int, fleet: bool = True, project=None, **filters) -> str | None:
        """The link for *rows* rows (None when there are none). *fleet* leaves the project selection out."""
        if not rows:
            return None
        project = project if project is not None else (None if fleet else self.sel)
        if filters.get("state") == "done":  # a done row is kind task and status done; epics and admin rows are not
            filters["kind"] = "task"
        href = self._href(project=project, **filters)
        self.items.append({"href": href, "rows": rows})
        return href


def _lane(row: dict, lanes: finance.Lanes) -> str:
    return row["lane"] if row.get("lane") in lanes.lanes else lanes.other


def _colour_of(key):
    from taskdesk.ui import project_colour
    return project_colour(key)


def fmt_hours(h: float | None) -> str:
    if h is None:
        return "–"
    return f"{h * 60:.0f} min" if h < 1 else f"{h:.1f} h"


# ------------------------------------------------------------------ rate manual
def cell_view(rate: finance.Rate, top_cost: float, lanes: finance.Lanes) -> dict:
    """Everything the grid cell and the table row show for one lane x size, decided once so both agree: ``thin`` is
    n < K, and every blended value is italic with it."""
    unmeasured = rate.lane in lanes.unmeasured and not rate.measured
    p90_ok = rate.measured and rate.nc >= K and rate.cost_p90 is not None
    fp = rate.first_pass
    return {
        "lane": rate.lane, "size": rate.size, "n": rate.n, "empty": rate.n == 0, "thin": rate.thin,
        "unmeasured": unmeasured, "have": fv.share(rate.nc, rate.n) if rate.n else None,
        "first_pass": fp, "rework": rate.rework, "cost": rate.cost, "cost_thin": rate.cost_thin,
        "p90": rate.cost_p90 if p90_ok else None, "hours": rate.hours_med,
        "level": 0 if rate.lane not in lanes.pool or not rate.cost or not top_cost
        else round(100 * min(1, rate.cost / top_cost)),
        "tone": "" if fp is None else "good" if fp >= 95 else "warn" if fp >= finance.FIRST_PASS_FLOOR else "bad",
        "title": f"{lanes.name(rate.lane)} · size {rate.size} · "
                 + (fv.plural(rate.n, "done row") if rate.n else "no done rows"),
        "href": None,
    }


def _rate_manual(links, all_done, lanes: finance.Lanes):
    rates = finance.rate_table(all_done, lanes)
    top = max((r.cost for k, r in rates.items() if k[0] in lanes.pool and r.n and r.cost), default=0) or 1
    views = {k: cell_view(r, top, lanes) for k, r in rates.items()}
    for v in views.values():
        v["href"] = links.href(v["n"], lane=v["lane"], size=v["size"], state="done")
    grid = [{"lane": ln, "colour": fv.lane_colour(ln, lanes), "cells": [views[ln, sz] for sz in finance.SIZES]}
            for ln in lanes.lanes]
    table = [views[ln, sz] for ln in lanes.lanes for sz in finance.SIZES]
    for v in table:
        v["colour"] = fv.lane_colour(v["lane"], lanes)
    sized = sum(r.n for r in rates.values())
    by_lane = Counter(_lane(r, lanes) for r in all_done)
    unsized = [r for r in all_done if r.get("size") not in finance.SIZES]
    return rates, {
        "grid": grid, "table": table, "sized": sized, "done": len(all_done), "unsized": len(unsized),
        "unsized_other": sum(1 for r in unsized if _lane(r, lanes) == lanes.other),
        "by_lane": [by_lane[ln] for ln in lanes.all],
        "done_href": links.href(len(all_done), state="done"),
    }


# ------------------------------------------------------------------ committed
def _committed(links, commit, names, sel):
    keys = sorted(commit.projects, key=lambda k: (-commit.projects[k].average, (names.get(k) or str(k)).casefold()))
    top = max((commit.projects[k].p90 or 0 for k in keys), default=0) or 1
    bars = []
    for k in keys:
        c = commit.projects[k]
        label = names.get(k) or k or "No project"
        href = links.href(c.rows, fleet=False, project=k or "none", routable=True)  # none: rows without a project
        bars.append({"key": k, "label": label, "avg": c.average, "p90": c.p90 or c.average, "rows": c.rows,
                     "href": href, "text": f"avg {fv.fmt_money(c.average)} · P90 {fv.fmt_money(c.p90)} · "
                                           f"{fv.plural(c.rows, 'row')}",
                     "title": f"{label} · average {fv.fmt_money(c.average)} · P90 {fv.fmt_money(c.p90)} · "
                              f"{fv.plural(c.rows, 'row')}"})
    W, rowh, ml, mr = 1200, 34, 250, 330
    iw = W - ml - mr

    def x(v):
        return ml + iw * v / top

    step = fv.nice_step(top)
    grid, g = [], 0.0
    while g <= top + 1e-9:
        grid.append({"x": x(g), "usd": g})
        g += step
    for i, b in enumerate(bars):
        b.update(y=18 + i * rowh, x0=ml, w=max(x(b["avg"]) - ml, 2), xp=x(b["p90"]), short=_cut(b["label"], 26))
    return {"bars": bars, "w": W, "h": len(bars) * rowh + 44, "ml": ml, "right": W - mr, "grid": grid,
            "text_x": W - mr + 14,
            "total": {"p50": commit.total.p50, "p90": commit.total.p90, "sum": commit.total_avg,
                      "rows": commit.total.rows,
                      "href": links.href(commit.total.rows, fleet=False, routable=True)}}


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


# ------------------------------------------------------------------ quota risk
def _cross(fan, col: int) -> datetime | None:
    """When the fan's column *col* (1 = P10, 2 = P50, 3 = P90) first reaches 100%, joined by straight lines."""
    for (t0, *a), (t1, *b) in zip(fan, fan[1:], strict=False):
        lo, hi = a[col - 1], b[col - 1]
        if lo >= 100:
            return t0
        if hi >= 100:
            return t0 + (t1 - t0) * ((100 - lo) / (hi - lo))
    return fan[-1][0] if fan and fan[-1][col] >= 100 else None


def _spread(ys: list[float], gap: float = 16) -> list[float]:
    """Push label y positions apart so they never overlap."""
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    out = list(ys)
    for a, b in zip(order, order[1:], strict=False):
        if out[b] - out[a] < gap:
            out[b] = out[a] + gap
    return out


def _quota(now: datetime, tz, hist) -> dict:
    if hist.now_pct is None or hist.stale or hist.resets_at is None:
        return {"ok": False}
    reset, start = hist.resets_at, hist.resets_at - WEEK
    series = hist.series
    windows = finance.quota_windows(series, start) if series else []
    east = [(t.astimezone(tz), v) for t, v in series]
    incs = finance.daily_increments(east, windows, now - timedelta(days=INCREMENT_DAYS)) if windows else []
    if not incs:
        return {"ok": False, "no_burn": True, "pct": hist.now_pct}
    burn_win = finance.burn_since(series, start) if series else None
    risk = finance.quota_risk(hist.now_pct, now, reset, incs, sims=4000, burn_window=burn_win)
    days_left = max(0.0, (reset - now).total_seconds() / 86400)
    tone = "good" if risk.p_cap < 25 else "warn" if risk.p_cap < 50 else "bad"
    crossings = {k: _cross(risk.fan, c) for k, c in (("mid", 2), ("early", 3), ("late", 1))}
    return {
        "ok": True, "pct": hist.now_pct, "risk": risk, "tone": tone, "days_left": days_left,
        "resets_text": fv.fmt_when(reset.astimezone(tz)), "since_text": fv.fmt_when(start.astimezone(tz)),
        "since_day": fv.fmt_day(start.astimezone(tz)),
        "cross_text": _when(risk.median_cross_at, tz) if risk.median_cross_at else None,
        "busiest": max(incs, default=None),
        "sims": risk.sims, "crossings": crossings,
        "chart": _fan_chart(now, tz, start, reset, series, risk, hist.now_pct, crossings),
    }


def _fan_chart(now, tz, t0, t1, series, risk, now_pct, crossings, h=300) -> dict:
    W, H, ml, mr, mt, mb = 1200, h, 52, 190, 24, 46
    iw, ih = W - ml - mr, H - mt - mb
    span = (t1 - t0).total_seconds()
    top = min(300, max(125, math.ceil(max(f[3] for f in risk.fan) / 25) * 25))

    def x(t):
        return ml + iw * (t - t0).total_seconds() / span

    def y(v):
        return mt + ih * (1 - min(max(v, 0), top) / top)

    def poly(pts):
        return " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)

    ticks, d = [], t0.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    while d < t1:
        ticks.append({"x": x(d), "dow": f"{d:%a}", "day": fv.fmt_day(d)})
        d += timedelta(days=1)
    fan = risk.fan
    band = poly([(x(t), y(hi)) for t, _lo, _mid, hi in fan] + [(x(t), y(lo)) for t, lo, _mid, _hi in reversed(fan)])
    mid = poly([(x(t), y(m)) for t, _lo, m, _hi in fan])
    line = poly([(x(t), y(v)) for t, v in series if t0 <= t <= now])
    ends = [("P90", fan[-1][3]), ("median", fan[-1][2]), ("cap", 100), ("P10", fan[-1][1])]
    ys = _spread([y(v) + 4 for _n, v in ends])
    labels = [{"y": yy, "cap": n == "cap", "text": "cap 100%" if n == "cap" else f"{n} {v:.0f}% at reset"}
              for (n, v), yy in zip(ends, ys, strict=True)]
    notes, marks = [], []
    for key, name in (("mid", "Median path"), ("early", "Fast path (P90)"), ("late", "Slow path (P10)")):
        t = crossings[key]
        if t is not None:
            marks.append({"x": x(t), "title": f"{name} reaches 100% around {_when(t, tz)}"})
            notes.append(f"{name} reaches 100% around {_when(t, tz)}")
        else:
            notes.append(f"{name} stays under 100% to the reset")
    points = [{"x": x(t), "title": f"{_when(t, tz)} · P10 {lo:.0f}% · median {m:.0f}% · P90 {hi:.0f}%"}
              for t, lo, m, hi in fan[1:]]
    return {"w": W, "h": H, "ml": ml, "mt": mt, "right": W - mr, "ih": ih, "top": top, "ticks": ticks, "band": band,
            "mid": mid, "line": line, "now_x": x(now), "now_label": f"now {now_pct:.0f}%", "base_y": y(0),
            "cap_y": y(100), "grid": [{"y": y(g), "v": g} for g in range(0, top + 1, 25)], "labels": labels,
            "notes": notes, "note_y": y(36), "marks": marks, "points": points,
            "title": "The 7-day Claude quota so far this window, and its projection to the reset"}


def _when(t: datetime, tz) -> str:
    return fv.fmt_when(t.astimezone(tz))


# ------------------------------------------------------------------ time to done
def p90_ticks(curves: dict, lanes: finance.Lanes) -> dict:
    """One tick per lane at its P90 hours (lanes with at least K timed rows), shortest first. Every lane has its own
    row, with its label in the left gutter, so two P90s closer than ``TICK_GAP_H`` (or any others) are always drawn
    apart and no label overlaps another. A P90 beyond the axis is drawn at its edge with ``over`` set."""
    ticks = sorted((c.p90, ln) for ln, c in curves.items() if c.n_done >= K and c.p90 is not None)
    out = [{"lane": ln, "colour": fv.lane_colour(ln, lanes), "hours": h, "row": i,
            "x": 100 * min(h, TICK_AXIS_H) / TICK_AXIS_H, "over": h > TICK_AXIS_H,
            "text": f"{lanes.name(ln)} · {fmt_hours(h)}"} for i, (h, ln) in enumerate(ticks)]
    return {"ticks": out, "rows": len(out), "axis": TICK_AXIS_H,
            "marks": [{"x": 100 * h / TICK_AXIS_H, "text": f"{h} h"} for h in range(0, int(TICK_AXIS_H) + 1, 2)]}


def _time_to_done(links, all_done, facts, now, keep, names, lanes: finance.Lanes):
    open_rows = [r for r in facts if r["is_open"]]
    curves = finance.survival(all_done, open_rows, now, lanes)
    late_all = finance.at_risk(open_rows, curves, now, lanes)
    by_id = {r["id"]: r for r in facts}
    late_lane = Counter(a.lane for a in late_all)
    rows_by_lane = []
    for ln in lanes.all:
        c = curves[ln]
        n_done = sum(1 for r in all_done if _lane(r, lanes) == ln)
        rows_by_lane.append({
            "lane": ln, "colour": fv.lane_colour(ln, lanes), "done": n_done,
            "done_href": links.href(n_done, lane=ln, state="done"), "timed": c.n_done,
            "timed_href": links.href(c.n_done, lane=ln, state="done", timed=True),
            "median": c.median if c.n_done else None, "median_thin": c.n_done < K,
            "p90": c.p90 if c.n_done >= K else None, "late": late_lane[ln],
        })
    n_timed = sum(ln["timed"] for ln in rows_by_lane)
    rows = []
    for a in late_all:
        r = by_id[a.id]
        if not keep(r["project"]):
            continue
        rows.append({"id": a.id, "href": f"/task/{a.id}", "title": r["title"], "project": r["project"],
                     "name": names.get(r["project"]) or r["project"], "pc": _colour_of(r["project"]),
                     "lane": a.lane, "colour": fv.lane_colour(a.lane, lanes), "open_days": a.open_hours / 24,
                     "p90": a.lane_p90})
    return {
        "lanes": rows_by_lane, "total": {"done": len(all_done), "done_href": links.href(len(all_done), state="done"),
                                  "timed": n_timed,
                                  "timed_href": links.href(n_timed, state="done", timed=True), "late": len(late_all)},
        "late": rows, "late_all": len(late_all), "ticks": p90_ticks(curves, lanes),
    }


# ------------------------------------------------------------------ sizing check
def _sizing(links, all_done, keep, lanes: finance.Lanes):
    sizing = finance.sizing_check(all_done, lanes)
    stats = finance.size_stats(all_done, lanes)
    out = []
    for size in finance.SIZES:
        s = sizing[size]
        top_c = max(s.cost_p90 or 0, s.cost_avg or 0, 0.05) * 1.15
        top_h = max(s.hours_p90 or 0, s.hours_med or 0, 0.05) * 1.15
        far = []
        if s.cost_p90 is not None:  # the far-off rows of the selection: above the fleet's size P90, newest first
            epoch = datetime.min.replace(tzinfo=UTC)
            cand = [r for r in all_done if r.get("size") == size and keep(r["project"])
                    and (c := finance.row_cost(r, lanes)) is not None and float(c) > s.cost_p90]
            cand.sort(key=lambda r: (r["done_at"] or epoch, r["id"]), reverse=True)
            far = [{"id": r["id"], "href": f"/task/{r['id']}", "usd": float(finance.row_cost(r, lanes))}
                   for r in cand[:FAR_OFF_SHOWN]]
            far_n = len(cand)
        else:
            far_n = 0
        n_timed = len(stats[size].hours)
        out.append({
            "size": size, "n": s.n, "n_href": links.href(s.n, size=size, state="done"),
            "n_costed": s.n_costed, "n_timed": n_timed,
            "timed_href": links.href(n_timed, size=size, state="done", timed=True),
            "cost_avg": s.cost_avg, "cost_p90": s.cost_p90, "hours_med": s.hours_med, "hours_p90": s.hours_p90,
            "cost_w": 100 * (s.cost_avg or 0) / top_c, "cost_x": 100 * (s.cost_p90 or 0) / top_c,
            "hours_w": 100 * (s.hours_med or 0) / top_h, "hours_x": 100 * (s.hours_p90 or 0) / top_h,
            "far": far, "far_n": far_n,
        })
    return out


# ------------------------------------------------------------------ practice change
def _mix(rows, lanes: finance.Lanes) -> str:
    def short(lane):
        return lanes.short.get(lane, lane)
    counts = Counter(short(_lane(r, lanes)) for r in rows)
    return ", ".join(f"{n} {ln}" for ln, n in counts.most_common(3))


def _practice(links, all_done, tz, sel, lanes: finance.Lanes):
    base = {"project": PRACTICE_PROJECT, "on": PRACTICE_ON, "note": PRACTICE_NOTE,
            "label": f"{PRACTICE_ON:%b} {PRACTICE_ON.day}"}
    if sel is not None and PRACTICE_PROJECT not in sel:
        return {**base, "present": False, "missing": "Books is not in the selected projects"}
    ch = finance.practice_change(all_done, PRACTICE_PROJECT, PRACTICE_ON, tz)
    cut = datetime(PRACTICE_ON.year, PRACTICE_ON.month, PRACTICE_ON.day, tzinfo=tz)
    rows = [r for r in all_done if r.get("project") == PRACTICE_PROJECT and r.get("done_at") is not None]
    top = max(ch.before.per_row or 0, ch.after.per_row or 0) or 1
    sides = []
    for name, side, part, key in (("Before", ch.before, [r for r in rows if r["done_at"] < cut], "done_before"),
                                  ("After", ch.after, [r for r in rows if r["done_at"] >= cut], "done_after")):
        f = {"project": PRACTICE_PROJECT, "state": "done", key: PRACTICE_ON}
        costed = [r for r in part if r.get("cost_usd") is not None]
        sides.append({
            "name": name, "mostly": "mostly Opus" if name == "Before" else "mostly Sonnet", "side": side,
            "rows_href": links.href(side.rows, fleet=True, **f),
            "cost_href": links.href(side.n_cost, fleet=True, has_cost=True, **f),
            "w": 100 * (side.per_row or 0) / top, "mix": _mix(costed, lanes),
            "colour": fv.lane_colour(lanes.rung(2) if name == "Before" else lanes.rung(1), lanes),
        })
    after_share = None
    if ch.before.per_row and ch.after.per_row is not None:
        after_share = 100 * ch.after.per_row / ch.before.per_row
    return {**base, "present": True, "change": ch, "sides": sides, "after_share": after_share,
            "early": ch.after.rows < 30}


# ------------------------------------------------------------------ the page
def context(store, sel: list[str] | None, now: datetime | None = None, *, lanes: finance.Lanes) -> dict:
    tz = local_tz()
    now = (now or datetime.now(tz)).astimezone(tz)
    keep = (lambda p: True) if sel is None else (lambda p: p in sel)
    links = _Links(sel)

    facts = store.facts()
    names = {p["key"]: p["name"] for p in store._db.options()["projects"]}
    all_done = [r for r in facts if r["kind"] == "task" and r["status"] == "done"]
    routable = [r for r in facts if r["routable"] and keep(r["project"])]

    rates, manual = _rate_manual(links, all_done, lanes)
    commit = finance.committed(routable, rates, all_done, draws=1000, lanes=lanes)
    committed = _committed(links, commit, names, sel)
    hist = quota.quota_history(now - HISTORY, now, host=lanes.quota_host)
    q = _quota(now, tz, hist)
    ttd = _time_to_done(links, all_done, facts, now, keep, names, lanes)
    sizing = _sizing(links, all_done, keep, lanes)
    practice = _practice(links, all_done, tz, sel, lanes)

    if q["ok"]:
        quota_part = f"the 7-day quota at {q['pct']:.0f}%"
    elif q.get("no_burn"):
        quota_part = f"the 7-day quota at {q['pct']:.0f}% (not enough readings to tell)"
    else:
        quota_part = "no 7-day quota reading"
    subtitle = (f"How likely and how much: {fv.plural(len(all_done), 'done row')} behind the rates, "
                f"{fv.plural(len(routable), 'open routable row')} to come, {quota_part}.")
    return {
        "ready": True, "subtitle": subtitle, "now": now, "subset": sel is not None,
        "manual": manual, "committed": committed, "quota": q, "ttd": ttd, "sizing": sizing, "practice": practice,
        "thin_k": K, "figures": links.items,
        "how": fv.how_context(all_done, facts, len(routable), commit.total_avg, fv.eastern_month(now), None, lanes),
        "month": fv.eastern_month(now),
        "headline": {"commit_p50": commit.total.p50, "commit_p90": commit.total.p90, "n_routable": len(routable)},
    }
