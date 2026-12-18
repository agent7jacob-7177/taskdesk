"""Geometry for the Graph tab views of the main agent's work (tasks 1026, 1030, 1031, 1033, 1034): pure functions,
no I/O.

"<main agent> now" (Heartbeat rail): the last 24 hours on one time axis, now near the right edge. What came in
(messages from the owner by surface, Task Desk notes, peer agents) sits above the main agent's line, scheduled runs
tick along it, and every hand-off leaves below as an arc that lands when the answer comes back (deeper = longer
away). Hand-offs still out hang at "now".

"<main agent> week" (bow-tie): seven days of volume. Sources on the left flow into the main agent, destinations
leave on the right, each split into came back vs still out, with the median round trip.

"<main agent> lanes" (task 1033): the last 18 hours as swimlanes, one per destination, every hand-off a bar from
out to back (still out: dashed, ending in a ring at now). "<main agent> clock" (task 1034): the last 24 hours on a
24-hour dial, inputs on the outer rings, hand-offs on one track per destination, quiet hours hatched.

Rows come from agent_flow_events / agent_flow_items (db/migrations/018), written by the flow collector on the main
agent. The lanes are the entity registry's flow lanes (``Registry.flow_lanes``, docs/ENTITIES.md b), passed in as
``flow_lanes``. Colours are token classes (``l-<style>`` in flow.css), so both themes work without JS.
"""
import datetime as dt
import math
import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from taskdesk.registry import FlowLane


@dataclass(frozen=True)
class Lanes:
    """The flow lanes of the registry, sorted into what the views need. Colour classes are the lane styles: blue =
    the owner (you), yellow = peer agents, grey = schedules."""

    ins: dict[str, tuple[str, str]]  # in lanes except schedules: key -> (label, style), in sort order
    out: dict[str, tuple[str, str]]  # out lanes: key -> (label, style), in sort order
    schedule: tuple[str, ...]  # in lanes with the style sched; the first one is the scheduled agent run
    task: tuple[str, ...]  # out lanes whose hand-offs are agent_tasks rows (counted as tasks, linked to the list)
    peer: tuple[str, ...]  # out lanes that are a peer agent: one legend entry and one colour
    owner_input: tuple[str, ...]  # in lanes that count as input from the owner (quiet hours, clock ring)

    @property
    def cron(self) -> str | None:
        return self.schedule[0] if self.schedule else None

    def in_label(self, key: str) -> str:
        return self.ins.get(key, (key, "you"))[0]


def lanes_of(flow_lanes: Sequence[FlowLane]) -> Lanes:
    """Lanes from ``Registry.flow_lanes`` (sort order kept)."""
    ordered = sorted(flow_lanes, key=lambda ln: (ln.sort, ln.key))
    ins = [ln for ln in ordered if ln.dir == "in"]
    out = [ln for ln in ordered if ln.dir == "out"]
    return Lanes(
        ins={ln.key: (ln.label, ln.style) for ln in ins if ln.style != "sched"},
        out={ln.key: (ln.label, ln.style) for ln in out},
        schedule=tuple(ln.key for ln in ins if ln.style == "sched"),
        task=tuple(ln.key for ln in out if ln.task_lane),
        peer=tuple(ln.key for ln in out if ln.agent_key is not None),
        owner_input=tuple(ln.key for ln in ins if ln.owner_input),
    )


# Heartbeat rail geometry (viewBox units; the SVG scales to the card width).
RAIL_W, X0, X1 = 1200, 150, 1180
ROW_TOP, ROW_GAP = 50, 30
ARC_MIN, ARC_MAX = 14, 210


def hm(t: dt.datetime) -> str:
    return t.strftime("%H:%M")


def short_duration(seconds) -> str:
    """Compact form for table columns: 7m, 1h 15m, 2d 3h."""
    if seconds is None:
        return "–"
    s = int(seconds)
    if s < 3600:
        return f"{max(1, s // 60)}m"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60:02d}m"
    return f"{s // 86400}d {s % 86400 // 3600}h"


def duration(seconds) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    if s < 3600:
        return f"{max(1, s // 60)} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60:02d} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


def _x(t: dt.datetime, start: dt.datetime, end: dt.datetime, x0=X0, x1=X1) -> float:
    span = (end - start).total_seconds() or 1
    return round(x0 + (x1 - x0) * (t - start).total_seconds() / span, 1)


def heartbeat_path(times, start, end, now, y, bins=144, amp=22.0) -> str:
    """The main agent's line as an ECG: a blip per 10-minute bin with activity (taller = busier), flat after now."""
    width = (X1 - X0) / bins
    per_bin = (end - start).total_seconds() / bins
    counts = Counter(int((t - start).total_seconds() // per_bin) for t in times if start <= t < end)
    last = min(bins - 1, int((now - start).total_seconds() // per_bin))
    parts = [f"M{X0},{y}"]
    for b in range(last + 1):
        n = counts.get(b, 0)
        if n:
            bx = X0 + b * width
            a = min(amp, 5 + 4 * math.sqrt(n))
            parts += [f"L{bx + width * .2:.1f},{y}", f"L{bx + width * .4:.1f},{y - a:.1f}",
                      f"L{bx + width * .6:.1f},{y + a * .45:.1f}", f"L{bx + width * .8:.1f},{y}"]
    parts.append(f"L{_x(now, start, end):.1f},{y}")
    return " ".join(parts)


def rail(events: list[dict], items: list[dict], start: dt.datetime, now: dt.datetime,
         end: dt.datetime | None = None, *, flow_lanes: Sequence[FlowLane]) -> dict:
    """The Heartbeat rail for [start, end) (default one day), drawn up to *now*. The view passes the last 24 hours
    plus half an hour of room right of "now".

    events: in rows ({at, lane, label, detail}); items: hand-offs ({lane, out_at, back_at, label, task_id,
    outcome}) that went out today or are still out. Items still out that went out before *start* are not drawn;
    they are counted per lane in ``carried``.
    """
    fl = lanes_of(flow_lanes)
    end = end or start + dt.timedelta(days=1)
    now = min(max(now, start), end)
    rows, y = [], ROW_TOP
    for lane in reversed(fl.ins):  # the last in lane on top
        label, colour = fl.ins[lane]
        # A Task Desk comment or answer names its task: its dot opens the task (task 1251).
        dots = [{"x": _x(e["at"], start, end), "title": f"{hm(e['at'])} {_in_title(e)}",
                 "href": f"/task/{e['task_id']}" if e.get("task_id") else None}
                for e in events if e["lane"] == lane and start <= e["at"] < end]
        rows.append({"lane": lane, "label": label, "colour": colour, "y": y, "dots": dots, "n": len(dots)})
        y += ROW_GAP
    spine = y + 34
    ticks = [{"x": _x(e["at"], start, end), "tall": e["lane"] == fl.cron,
              "title": f"{hm(e['at'])} {e.get('label') or ''}"}
             for e in events if e["lane"] in fl.schedule and start <= e["at"] < end]

    today = [i for i in items if i["out_at"] and start <= i["out_at"] < end]
    carried = Counter(i["lane"] for i in items if i["out_at"] and i["out_at"] < start and not i["back_at"])
    activity = ([e["at"] for e in events if e["lane"] not in fl.schedule]
                + [i["out_at"] for i in today] + [i["back_at"] for i in today if i["back_at"]])
    base = spine + 10
    opens = sorted((i for i in today if not i["back_at"]), key=lambda i: i["out_at"])
    # Still out: spread over the lower band, oldest deepest, so their ends don't pile up at "now".
    open_depth = {id(i): ARC_MAX - (ARC_MAX - 70) * k / max(1, len(opens) - 1) for k, i in enumerate(opens)}
    xn = _x(now, start, end)
    arcs = []
    for i in sorted(today, key=lambda i: -((i["back_at"] or now) - i["out_at"]).total_seconds()):
        label, colour = fl.out.get(i["lane"], (i["lane"], "cli"))
        a = _x(i["out_at"], start, end)
        away = ((i["back_at"] or now) - i["out_at"]).total_seconds()
        title = f"{label}: {i.get('label') or ''} · out {hm(i['out_at'])}"
        when = f"out {hm(i['out_at'])}"
        if i["back_at"]:
            # A run closed without a completion notice ("lost"): its end is unknown, draw a minimal arc.
            b = a + 1.5 if i.get("outcome") in NO_END else max(_x(i["back_at"], start, end), a + 1.5)
            h = min(ARC_MAX - 20, ARC_MIN + 24 * math.log2(1 + away / 120))
            # A cubic's lowest point sits at 3/4 of its control offset.
            d = f"M{a},{base} C{a},{base + h * 4 / 3:.1f} {b},{base + h * 4 / 3:.1f} {b},{base}"
            note = "" if i.get("outcome") in (None, "done", "finished", "reply", "answered") else f", {i['outcome']}"
            title += (", end not recorded" if i.get("outcome") in NO_END
                      else f", back {hm(i['back_at'])} ({duration(away)}{note})")
            when += (" · end not recorded" if i.get("outcome") in NO_END
                     else f" → back {hm(i['back_at'])} · {duration(away)}{note}")
            status = ("end not recorded" if i.get("outcome") in NO_END
                      else f"back · {short_duration(away)}{note}")
            end_pt = None
        else:
            h = open_depth[id(i)]
            y = f"{base + h:.1f}"
            # Started just before now: keep the bend left of the now line.
            d = f"M{a},{base} C{a},{y} {min(a + 8, xn):.1f},{y} {min(a + 24, xn):.1f},{y} L{xn},{y}"
            title += f" · still out ({duration(away)})"
            when += f" · still out, {duration(away)}"
            status = f"still out · {short_duration(away)}"
            end_pt = {"x": xn, "y": round(base + h, 1)}
        task = i.get("task_id")
        name = i.get("label") or ""
        if task:
            # The pick card (task 1251) shows the id on its own line: the task's title, else the label minus "#<id> ".
            name = i.get("task_title") or name.removeprefix(f"#{task} ")
        arcs.append({"n": len(arcs), "d": d, "colour": colour, "lane": i["lane"], "x": a, "title": title,
                     "open": not i["back_at"], "end": end_pt, "href": f"/task/{task}" if task else None,
                     "task_id": task, "lane_label": label, "name": name, "when": when, "status": status,
                     "out_hm": hm(i["out_at"]), "out_at": i["out_at"]})
    mark = start.replace(minute=0, second=0, microsecond=0)
    hours = []
    while mark <= end:
        if mark >= start and mark.hour % 3 == 0:
            hours.append({"x": _x(mark, start, end), "label": f"{mark.hour:02d}:00"})
        mark += dt.timedelta(hours=1)
    legend = []
    for k, (label, colour) in fl.out.items():
        if k in fl.peer:
            if k != fl.peer[0]:
                continue
            # peers share one colour: one legend entry where the first peer lane sits, split in its title
            per = {p: sum(1 for i in today if i["lane"] == p) for p in fl.peer}
            back = sum(carried.get(p, 0) for p in fl.peer)
            if any(per.values()) or back:
                legend.append({"lane": "peers", "label": "Peer agents", "colour": "peer", "n": sum(per.values()),
                               "carried": back, "split": " · ".join(f"{p} {n}" for p, n in per.items() if n)})
            continue
        n = sum(1 for i in today if i["lane"] == k)
        if n or carried.get(k):
            legend.append({"lane": k, "label": label, "colour": colour, "n": n, "carried": carried.get(k, 0)})
    height = base + ARC_MAX + 46
    return {"width": RAIL_W, "height": round(height), "x0": X0, "x1": X1, "rows": rows, "top": ROW_TOP,
            "spine": spine, "base": base,
            "ticks": ticks, "path": heartbeat_path(activity, start, end, now, spine), "now_x": xn, "now": hm(now),
            "arcs": arcs, "hours": hours, "axis_y": round(height - 16), "legend": legend,
            "n_in": sum(r["n"] for r in rows), "n_out": len(today), "n_back": sum(1 for i in today if i["back_at"]),
            "n_open": sum(1 for i in today if not i["back_at"]),
            "n_schedule": len(ticks), "carried": sum(carried.values())}


def task_handoffs(rail_chart: dict) -> list[dict]:
    """The list under the rail (task 1255): one row per task handed out in the window, its latest hand-off, newest
    first. A row keeps its arc's ``n``, so the row and the arc light up together."""
    latest: dict = {}
    for a in rail_chart["arcs"]:
        task = a.get("task_id")
        if task and (task not in latest or a["out_at"] > latest[task]["out_at"]):
            latest[task] = a
    return sorted(latest.values(), key=lambda a: (a["out_at"], a["task_id"]), reverse=True)


def _in_title(e: dict) -> str:
    lane = e["lane"]
    if lane == "peer":
        return f"{e.get('detail') or 'peer'}: {e.get('label') or 'message'}"
    if lane == "taskdesk":
        return e.get("label") or "Task Desk note"
    return {"desktop": "message on the desktop app", "tui": "message in the terminal",
            "chat": f"message on {e.get('detail') or 'chat'}"}.get(lane, lane)


def lane_bars(rail_chart: dict) -> list[dict]:
    """Phone fallback for the rail: today's counts per lane as bars (widths relative to the busiest lane)."""
    bars = [{"label": r["label"], "colour": r["colour"], "n": r["n"], "dir": "in"}
            for r in rail_chart["rows"] if r["n"]]
    bars.append({"label": "Scheduled runs", "colour": "sched", "n": rail_chart["n_schedule"], "dir": "in"})
    bars += [{"label": f"{x['label']} (out)", "colour": x["colour"], "n": x["n"], "dir": "out", "lane": x["lane"]}
             for x in rail_chart["legend"] if x["n"]]
    top = max((b["n"] for b in bars), default=1) or 1
    for b in bars:
        b["w"] = round(b["n"] * 100 / top, 1)
    return [b for b in bars if b["n"]]


# ── bow-tie ──────────────────────────────────────────────────────────────────────

BOW_W = 1200
PX, CUT, PITCH, TOP = 0.42, 120, 50, 60


def _days(start: dt.datetime, days: int) -> list[dt.datetime]:
    return [start + dt.timedelta(days=d) for d in range(days)]


def _spark(times, start, days, w, h):
    counts = [sum(1 for t in times if d <= t < d + dt.timedelta(days=1)) for d in _days(start, days)]
    top = max(counts) or 1
    bw = w / days
    return [{"x": round(i * bw + 1, 1), "y": round(h - h * v / top, 1), "w": round(bw - 2, 1),
             "h": round(max(1.0, h * v / top), 1), "n": v} for i, v in enumerate(counts)]


def _layout(rows, top):
    y = top
    for r in rows:
        true_h = r["n"] * PX
        r["h"] = round(max(2.5, min(true_h, CUT)), 1)
        r["cut"] = true_h > CUT
        r["y"] = round(y, 1)
        y += max(r["h"] + 22, PITCH)
    return y


def bowtie(events: list[dict], items: list[dict], start: dt.datetime, days: int, task_counts: dict, *,
           flow_lanes: Sequence[FlowLane]) -> dict:
    """Seven days (from *start*) of sources -> the main agent -> destinations.

    events: in rows in the window. items: hand-offs that went out in the window ({lane, out_at, back_at, task_id,
    outcome}). task_counts: lane -> {tasks, back} counted in SQL with the list's handoff filter, so a click on a
    task lane lists exactly the number shown.
    """
    fl = lanes_of(flow_lanes)
    left = []
    you = [e["at"] for e in events if e["lane"] in ("desktop", "tui")]
    for key, label, times, colour in (
            ("chat", fl.in_label("chat"), [e["at"] for e in events if e["lane"] == "chat"], "you"),
            ("desktop", "You · desktop + TUI", you, "you"),
            ("taskdesk", fl.in_label("taskdesk"), [e["at"] for e in events if e["lane"] == "taskdesk"], "you"),
            ("peer", fl.in_label("peer"), [e["at"] for e in events if e["lane"] == "peer"], "peer"),
            ("cron", "Scheduled agent runs", [e["at"] for e in events if e["lane"] == fl.cron], "sched")):
        if times:
            left.append({"key": key, "label": label, "colour": colour, "n": len(times),
                         "spark": _spark(times, start, days, 84, 22)})
    right = []
    for key, (label, colour) in fl.out.items():
        mine = [i for i in items if i["lane"] == key]
        if key in fl.task:
            tc = task_counts.get(key) or {}
            n, back = tc.get("tasks", 0), tc.get("back", 0)
            extra = sum(1 for i in mine if not i.get("task_id"))  # chat messages / agent questions
        else:
            n, back, extra = len(mine), sum(1 for i in mine if i["back_at"]), 0
        if not n and not extra:
            continue
        trips = [(i["back_at"] - i["out_at"]).total_seconds() for i in mine
                 if i["back_at"] and i.get("outcome") != "lost"]
        right.append({"key": key, "label": label, "colour": colour, "n": n, "back": min(back, n), "extra": extra,
                      "tasks": key in fl.task, "median": short_duration(statistics.median(trips)) if trips else "–",
                      "spark": _spark([i["out_at"] for i in mine if i.get("task_id") or key not in fl.task],
                                      start, days, 70, 18)})
    right = [r for r in right if r["n"]]
    lend, rend = _layout(left, TOP), _layout(right, TOP)
    cx0, cx1 = 500, 700
    ch = max(lend, rend) - TOP - 20
    ltot, rtot = sum(r["h"] for r in left), sum(r["h"] for r in right)
    ly = TOP + (ch - ltot) / 2
    for r in left:
        y, h = r["y"], r["h"]
        r["bar"] = {"x": 300, "y": y, "w": 18, "h": h}
        r["d"] = (f"M318,{y} C410,{y} 410,{ly:.1f} {cx0},{ly:.1f} L{cx0},{ly + h:.1f} "
                  f"C410,{ly + h:.1f} 410,{y + h:.1f} 318,{y + h:.1f} Z")
        r["mid"] = round(y + h / 2, 1)
        ly += h
    ry = TOP + (ch - rtot) / 2
    for r in right:
        y, h = r["y"], r["h"]
        hb = h * r["back"] / r["n"]
        if r["back"] < r["n"]:
            hb = min(hb, h - 3)  # keep a visible sliver for anything still out
        r["d"] = (f"M{cx1},{ry:.1f} C790,{ry:.1f} 790,{y} 880,{y} L880,{y + h:.1f} "
                  f"C790,{y + h:.1f} 790,{ry + h:.1f} {cx1},{ry + h:.1f} Z")
        r["bar_back"] = {"x": 880, "y": y, "w": 18, "h": round(max(hb, .5), 1)}
        r["bar_open"] = {"x": 880, "y": round(y + hb, 1), "w": 18, "h": round(h - hb, 1)} if h - hb > .5 else None
        r["mid"] = round(y + h / 2, 1)
        ry += h
    n_in = sum(r["n"] for r in left)
    n_out = sum(r["n"] for r in right)
    n_back = sum(r["back"] for r in right)
    return {"width": BOW_W, "height": round(max(lend, rend) + 10), "left": left, "right": right,
            "core": {"x": cx0, "y": TOP, "w": cx1 - cx0, "h": round(ch), "mid": round(TOP + ch / 2, 1)},
            "n_in": n_in, "n_out": n_out, "n_back": n_back, "n_open": n_out - n_back,
            "cut": [r["label"] for r in left + right if r["cut"]], "px": PX,
            "first_day": start, "days": days}


def bow_bars(chart: dict) -> list[dict]:
    """Phone fallback for the bow-tie: in and out per lane as bars."""
    bars = [{"label": r["label"], "colour": r["colour"], "n": r["n"], "dir": "in"} for r in chart["left"]]
    bars += [{"label": r["label"], "colour": r["colour"], "n": r["n"], "back": r["back"], "dir": "out",
              "href": r.get("href")} for r in chart["right"]]
    top = max((b["n"] for b in bars), default=1) or 1
    for b in bars:
        b["w"] = round(b["n"] * 100 / top, 1)
    return bars


# ── lanes (task 1033) ────────────────────────────────────────────────────────────
# Fixes from the concept review: labels are cut to fit with an ellipsis (no bare cut), items that went out before
# the window are marked "‹" instead of looking like they started at its edge, every still-out bar has a label or
# a tooltip, and the legend uses the lane colours.



def _in_rows(fl: Lanes) -> tuple:
    """The lanes view's input rows: the owner's desktop and terminal together, then chat, Task Desk and peers."""
    return (("you", "You · desktop/TUI", ("desktop", "tui"), "you"),
            ("chat", fl.in_label("chat"), ("chat",), "you"),
            ("taskdesk", fl.in_label("taskdesk"), ("taskdesk",), "you"),
            ("peer", fl.in_label("peer"), ("peer",), "peer"))


BAR_H, BAR_PITCH, MAX_ROWS = 14, 18, 10
NO_END = ("lost",)  # the collector closed the run without knowing when it ended (code7 agent-flow, sweep)
CHAR_W = 6.2  # average width of one character of an 11 px bar label, viewBox units


def fit(text: str, width: float, char_w: float = CHAR_W) -> str:
    """*text* cut to fit *width* with an ellipsis; '' when not even four characters fit."""
    n = int((width - 8) // char_w)
    if n < 4:
        return ""
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _pack(bars: list[dict], gap: float = 6) -> int:
    """Greedy rows: each bar (sorted by x) goes to the first row it fits in. Bars never overlap: past MAX_ROWS a
    bar that fits nowhere gets row None (not drawn, counted by the caller). Returns the number of rows."""
    ends: list[float] = []
    for b in bars:
        for k, e in enumerate(ends):
            if b["x"] >= e + gap:
                b["row"], ends[k] = k, b["x"] + b["w"]
                break
        else:
            if len(ends) < MAX_ROWS:
                b["row"] = len(ends)
                ends.append(b["x"] + b["w"])
            else:
                b["row"] = None
    return len(ends)


def _when(t: dt.datetime, now: dt.datetime) -> str:
    t = t.astimezone(now.tzinfo) if now.tzinfo else t
    return hm(t) if t.date() == now.date() else t.strftime("%a %H:%M")


def _trip(i: dict, label: str, now: dt.datetime) -> str:
    text = i.get("label") or label
    away = ((i["back_at"] or now) - i["out_at"]).total_seconds()
    title = f"{label}: {text} · out {_when(i['out_at'], now)}"
    if i["back_at"] and i.get("outcome") in NO_END:
        return title + ", end not recorded (closed without a completion notice)"
    if i["back_at"]:
        note = "" if i.get("outcome") in (None, "done", "finished", "reply", "answered") else f", {i['outcome']}"
        return title + f", back {_when(i['back_at'], now)} ({duration(away)}{note})"
    return title + f" · still out ({duration(away)})"


def _visible(items: list[dict], start: dt.datetime, now: dt.datetime) -> list[dict]:
    """Hand-offs that overlap [start, now]: went out before now and came back after start (or not yet)."""
    return [i for i in items if i["out_at"] and i["out_at"] <= now and (i["back_at"] is None or i["back_at"] >= start)]


def lanes(events: list[dict], items: list[dict], start: dt.datetime, now: dt.datetime, end: dt.datetime, *,
          flow_lanes: Sequence[FlowLane]) -> dict:
    """Swimlanes for [start, end), drawn up to *now*. items: hand-offs overlapping the window (out before it and
    back inside it are drawn clipped and marked; out before it and still out collapse into one striped bar)."""
    fl = lanes_of(flow_lanes)
    now = min(max(now, start), end)
    xn = _x(now, start, end)
    rows, y = [], 40
    for key, label, srcs, colour in _in_rows(fl):
        dots = [{"x": _x(e["at"], start, end), "title": f"{_when(e['at'], now)} {_in_title(e)}"}
                for e in events if e["lane"] in srcs and start <= e["at"] < end]
        rows.append({"lane": key, "label": label, "colour": colour, "y": y, "dots": dots, "n": len(dots)})
        y += 22
    tick_y = y + 4
    ticks = [{"x": _x(e["at"], start, end), "title": f"{_when(e['at'], now)} {e.get('label') or ''}"}
             for e in events if e["lane"] == fl.cron and start <= e["at"] < end]
    spine = tick_y + 34
    visible = _visible(items, start, now)
    activity = ([e["at"] for e in events if e["lane"] not in fl.schedule]
                + [i["out_at"] for i in visible if i["out_at"] >= start]
                + [i["back_at"] for i in visible if i["back_at"]])
    bins = max(24, int((end - start).total_seconds() // 600))
    y = spine + 34
    groups = []
    for key, (label, colour) in fl.out.items():
        mine = [i for i in visible if i["lane"] == key]
        drawn = sorted((i for i in mine if i["out_at"] >= start or i["back_at"]), key=lambda i: i["out_at"])
        carried = [i for i in mine if i["out_at"] < start and not i["back_at"]]
        if not drawn and not carried:
            continue
        bars = []
        for i in drawn:
            clip = i["out_at"] < start
            x = _x(max(i["out_at"], start), start, end)
            noend = i["back_at"] is not None and i.get("outcome") in NO_END
            right = _x(i["back_at"], start, end) if i["back_at"] else xn
            w = 6 if noend else max(right - x, 3 if i["back_at"] else 6)
            text = i.get("label") or label
            bars.append({"x": x, "w": round(w, 1), "open": not i["back_at"], "clip": clip, "noend": noend,
                         "text": fit(("‹ " if clip else "") + text, w), "title": _trip(i, label, now),
                         "href": f"/task/{i['task_id']}" if i.get("task_id") else None})
        n_rows = _pack(bars)
        hidden = sum(1 for b in bars if b["row"] is None)
        bars = [b for b in bars if b["row"] is not None]
        for b in bars:
            b["y"] = round(y + 6 + b["row"] * BAR_PITCH, 1)
        carry = None
        if carried:
            oldest = min(i["out_at"] for i in carried)
            names = sorted((i.get("label") or label) for i in carried)
            text = fit(f"{len(carried)} carried over, still out · oldest "
                       f"{short_duration((now - oldest).total_seconds())}", xn - X0 - 12)
            carry = {"y": round(y + 6 + n_rows * BAR_PITCH, 1), "x": X0, "w": round(max(xn - X0, 3), 1),
                     "n": len(carried), "title": f"{len(carried)} out since before the window: " + "; ".join(
                         names[:12]) + (f"; +{len(names) - 12} more" if len(names) > 12 else ""),
                     "text": text, "tw": round(len(text) * CHAR_W + 8, 1)}  # tw: the label's solid backing
        inside = [i for i in drawn if i["out_at"] >= start]
        n_back = sum(1 for i in inside if i["back_at"])
        sub2 = " · ".join(p for p in (f"{len(inside) - n_back} still out" if len(inside) > n_back else "",
                                      f"{len(carried)} older still out" if carried else "",
                                      f"{hidden} not drawn" if hidden else "") if p)
        h = max((n_rows + (1 if carry else 0)) * BAR_PITCH + 10, 46)
        groups.append({"lane": key, "label": label, "colour": colour, "y": y, "h": h, "bars": bars, "carry": carry,
                       "sub": f"{len(inside)} out · {n_back} back", "sub2": sub2, "hidden": hidden,
                       "n_out": len(inside), "n_back": n_back, "n_open": len(inside) - n_back,
                       "n_carried": len(carried)})
        y += h + 6
    hours, mark = [], start.replace(minute=0, second=0, microsecond=0)
    while mark <= end:
        if mark >= start and mark.hour % 2 == 0:
            hx = _x(mark, start, end)
            hours.append({"x": hx, "label": f"{mark.hour:02d}:00", "hide": abs(hx - xn) < 40})  # "now" sits there
        mark += dt.timedelta(hours=1)
    height = y + 8
    return {"width": RAIL_W, "height": round(height), "x0": X0, "x1": X1, "rows": rows, "tick_y": tick_y,
            "ticks": ticks, "spine": spine, "path": heartbeat_path(activity, start, end, now, spine, bins=bins, amp=16),
            "groups": groups, "hours": hours, "axis_y": 18, "now_x": xn, "now": hm(now), "bottom": round(y),
            "n_in": sum(r["n"] for r in rows), "n_out": sum(g["n_out"] for g in groups),
            "n_back": sum(g["n_back"] for g in groups), "n_open": sum(g["n_open"] for g in groups),
            "n_carried": sum(g["n_carried"] for g in groups), "n_schedule": len(ticks)}


def lanes_bars(chart: dict) -> list[dict]:
    """Phone fallback for the lanes: per destination, out / back / still out."""
    bars = [{"label": g["label"], "colour": g["colour"], "n": g["n_out"], "back": g["n_back"], "open": g["n_open"],
             "older": g["n_carried"], "lane": g["lane"]} for g in chart["groups"]]
    top = max((b["n"] for b in bars), default=1) or 1
    for b in bars:
        b["w"] = round(b["n"] * 100 / top, 1)
    return bars


# ── 24-hour clock (task 1034) and its 1-hour face (task 1312) ─────────────────────
# Fixes from the concept review: hours are local time (an hour with input is never hatched), lanes still out from
# before the window are a dotted ring (never a solid band), only lanes with work get a track, nothing is drawn past
# the hand (the window ends at now and starts 24 h earlier, at the same angle), and swatches use the lane colours.
# Task 1304: tracks carry no names on the dial (the owner: cleaner); a track's name is its hover title.
# Task 1312 (the owner's pick of the concept in the private design archive (flow/clock_hour/)):
# the same dial with a 1-hour window,
# switched with ?window=1h. 6° a minute, minute labels and ticks, scheduled runs as diamonds (evenly spaced radial
# ticks read as a second scale on a minute face). Each lane keeps the radius the 24-hour face gives it; a lane idle
# this hour leaves its radius empty, so the dial never re-stacks and the centre keeps its size.
# Task 1357 (the owner: "the jump is jerky"): static/js/clock.js moves the hand on from a_now between polls (the hand,
# its tip and the open arcs' ring markers are drawn pointing up in a group rotated by a_now), lengthens the open
# arcs (a0, span, r), moves the seam label (r_seam, same anchor rule as _seam_anchor) and wipes what the hand passes
# (marks older than the window), so the minute poll swaps in the picture the page already shows.

CLOCK_W = 760
CX = CY = 380
R_TICK = (247, 258)


def _clock_in(fl: Lanes) -> tuple:
    """The clock's input rings: the owner's input (every owner_input lane), then peer agents."""
    return (("you", "You · desktop/TUI, chat, Task Desk", fl.owner_input, "you"),
            ("peer", fl.in_label("peer"), ("peer",), "peer"))


R_IN = {"you": 280, "peer": 302}
R_HATCH = (267, 316)
R_LABEL = 340
R_MIN, R_MIN5 = (318, 324), (315, 327)  # 1-hour face: a tick each minute, a longer one every five
TRACK0, TRACK_PITCH, TRACK_W = 226, 18, 9
# The breathing hand (task 1099): a seconds ring INSIDE the centre disc (just outside it reads as another data
# track) fills over the minute until the next refresh; static/js/clock.js drives it and the tip ping.
RING_INSET = 6
# The windows the clock can show, in seconds. 24h is the default (a plain URL); 1h is ?window=1h.
CLOCK_WINDOWS = {"24h": 86400, "1h": 3600}
DAY_S = CLOCK_WINDOWS["24h"]


def _ang(t: dt.datetime, tz, span_s: int = DAY_S) -> float:
    """Clock angle in degrees, clockwise from the top (local time): 15° an hour from 00:00 on the 24-hour face,
    6° a minute from :00 on the 1-hour face."""
    lt = t.astimezone(tz) if tz else t
    return (lt.hour * 3600 + lt.minute * 60 + lt.second + lt.microsecond / 1e6) % span_s * 360 / span_s


def _pt(a: float, r: float) -> tuple[float, float]:
    rad = math.radians(a)
    return round(CX + r * math.sin(rad), 1), round(CY - r * math.cos(rad), 1)


def _arc(a0: float, span: float, r: float) -> str:
    """Clockwise arc of *span* degrees from angle *a0* at radius *r* (a full circle from 359.5° up)."""
    if span >= 359.5:
        (x0, y0), (x1, y1) = _pt(a0, r), _pt(a0 + 180, r)
        return f"M{x0},{y0} A{r},{r} 0 1 1 {x1},{y1} A{r},{r} 0 1 1 {x0},{y0}"
    (x0, y0), (x1, y1) = _pt(a0, r), _pt(a0 + span, r)
    return f"M{x0},{y0} A{r},{r} 0 {1 if span > 180 else 0} 1 {x1},{y1}"


def _sector(a0: float, a1: float, r0: float, r1: float) -> str:
    (ax, ay), (bx, by) = _pt(a0, r1), _pt(a1, r1)
    (cx, cy), (dx, dy) = _pt(a1, r0), _pt(a0, r0)
    return f"M{ax},{ay} A{r1},{r1} 0 0 1 {bx},{by} L{cx},{cy} A{r0},{r0} 0 0 0 {dx},{dy} Z"


def _fade(t: dt.datetime, now: dt.datetime, span_s: int = DAY_S) -> float:
    """Opacity by age over the dial's window: recent marks strong, those from a whole window ago (just clockwise of
    the hand, where the window starts) faint, so the seam at the hand does not read as the future."""
    age = min(max((now - t).total_seconds() / span_s, 0), 1)
    return round(0.3 + 0.7 * (1 - age) ** 2, 2)


def _seam_anchor(a_now: float) -> str:
    """Text anchor of the seam label, which sits 9° clockwise of the hand. On the sides it runs outward; near the
    top and the bottom it runs on clockwise, away from the hand. The old rule (outward everywhere: 'start' while the
    hand is right of 12 o'clock) laid it across the hand with the hand at 120°-180° and 308°-360°, on the 24-hour
    face 08:00-12:00 and 20:30-24:00 (task 1312; tests/test_flow_layout.py checks every angle)."""
    a = (a_now + 9) % 360
    if 125 < a < 225:
        return "end"
    if a > 315 or a < 45:
        return "start"
    return "start" if a_now < 180 else "end"


def _lane_split(visible: list[dict], key: str, start: dt.datetime) -> tuple[list[dict], list[dict]]:
    """A lane's hand-offs in a window: drawn (went out inside it, or came back inside it) and carried (out since
    before it, still out)."""
    mine = [i for i in visible if i["lane"] == key]
    return ([i for i in mine if i["out_at"] >= start or i["back_at"]],
            [i for i in mine if i["out_at"] < start and not i["back_at"]])


def clock(events: list[dict], items: list[dict], now: dt.datetime, window: str = "24h", *,
          flow_lanes: Sequence[FlowLane]) -> dict:
    """The last 24 hours (or, window "1h", the last hour) up to *now* on a dial. events: the last 24 hours at least
    (the 1-hour face takes "last from you" from them); items: hand-offs overlapping the last 24 hours, plus those
    still out from before (dotted ring, counted)."""
    fl = lanes_of(flow_lanes)
    clock_in = _clock_in(fl)
    span_s = CLOCK_WINDOWS[window]
    hour = window == "1h"
    tz = now.tzinfo
    start = now - dt.timedelta(seconds=span_s)

    def ang(t):
        return _ang(t, tz, span_s)

    def fade(t):
        return _fade(t, now, span_s)

    a_now = ang(now)
    inside_ev = [e for e in events if start <= e["at"] <= now]
    dots = []
    for key, _label, srcs, colour in clock_in:
        for e in inside_ev:
            if e["lane"] in srcs:
                x, y = _pt(ang(e["at"]), R_IN[key])
                dots.append({"x": x, "y": y, "colour": colour, "op": fade(e["at"]),
                             "title": f"{_when(e['at'], now)} {_in_title(e)}"})
    per_src = Counter(e["lane"] for e in inside_ev)
    rings = [{"key": k, "label": lab, "colour": c, "r": R_IN[k], "n": sum(per_src[s] for s in srcs),
              "split": " · ".join(f"{fl.in_label(s).removeprefix('You · ')} {per_src[s]}" for s in srcs
                                  if per_src[s]) if k == "you" else ""}
             for k, lab, srcs, c in clock_in]
    mine_in = [e for e in inside_ev if e["lane"] in fl.owner_input]
    by_hour = Counter(e["at"].astimezone(tz).hour if tz else e["at"].hour for e in mine_in)
    quiet = [] if hour else [{"d": _sector(h * 15, (h + 1) * 15, *R_HATCH),
                              "title": f"{h:02d}:00–{(h + 1) % 24:02d}:00 · no input from you"}
                             for h in range(24) if not by_hour.get(h)]
    ticks = []
    for e in inside_ev:
        if e["lane"] == fl.cron:
            a = ang(e["at"])
            (x0, y0), (x1, y1) = _pt(a, R_TICK[0]), _pt(a, R_TICK[1])
            tick = {"x1": x0, "y1": y0, "x2": x1, "y2": y1, "op": fade(e["at"]),
                    "title": f"{_when(e['at'], now)} {e.get('label') or ''}"}
            if hour:  # a diamond at the middle of the tick
                mx, my = round((x0 + x1) / 2, 1), round((y0 + y1) / 2, 1)
                tick["d"] = f"M{mx},{my - 4.2} L{mx + 4.2},{my} L{mx},{my + 4.2} L{mx - 4.2},{my} Z"
            ticks.append(tick)
    day_start = now - dt.timedelta(seconds=DAY_S)
    day_visible = _visible(items, day_start, now)
    visible = _visible(items, start, now)
    since = "the last hour" if hour else "the last 24 hours"
    tracks, r = [], TRACK0
    for key, (label, colour) in fl.out.items():
        if not any(_lane_split(day_visible, key, day_start)):
            continue  # no work in the last 24 hours: no track on either face
        drawn, carried = _lane_split(visible, key, start)
        if not drawn and not carried:  # 1-hour face, idle this hour: the radius stays empty
            r -= TRACK_PITCH
            continue
        bands, opens = [], []
        for i in sorted(drawn, key=lambda i: i["out_at"]):
            t0 = max(i["out_at"], start)
            noend = i["back_at"] is not None and i.get("outcome") in NO_END
            t1 = t0 if noend else min(i["back_at"] or now, now)
            span = max((t1 - t0).total_seconds() * 360 / span_s, 0.8)
            mark = {"d": _arc(ang(t0), span, r), "a0": ang(t0), "span": span, "r": r,
                    "title": _trip(i, label, now), "op": fade(t1),
                    "href": f"/task/{i['task_id']}" if i.get("task_id") else None}
            (opens if not i["back_at"] else bands).append(mark)
        inside = [i for i in drawn if i["out_at"] >= start]
        n_back = sum(1 for i in inside if i["back_at"])
        tracks.append({"lane": key, "label": label, "colour": colour, "r": r, "bands": bands, "opens": opens,
                       "ring": _pt(a_now, r) if opens else None, "carried": len(carried),
                       "r_carried": r - TRACK_W / 2 - 3.5,
                       "carried_title": f"{len(carried)} out since before {since}: " + "; ".join(
                           sorted((i.get("label") or label) for i in carried)[:12]) if carried else "",
                       "n_out": len(inside), "n_back": n_back, "n_open": len(inside) - n_back})
        r -= TRACK_PITCH
    disc = max(84, r + TRACK_PITCH - 16)
    hand = {"x1": _pt(a_now, disc + 4)[0], "y1": _pt(a_now, disc + 4)[1],
            "x2": _pt(a_now, R_TICK[1] + 4)[0], "y2": _pt(a_now, R_TICK[1] + 4)[1]}
    seam_x, seam_y = _pt(a_now + 9, R_TICK[0] - 13)
    if hour:
        labels = [{"x": _pt(m * 6, R_LABEL)[0], "y": round(_pt(m * 6, R_LABEL)[1] + 4, 1), "label": f"{m:02d}",
                   "major": m % 15 == 0} for m in range(0, 60, 5)]
        spokes = []
        minutes = []
        for m in range(60):
            r0, r1 = R_MIN5 if m % 5 == 0 else R_MIN
            (x0, y0), (x1, y1) = _pt(m * 6, r0), _pt(m * 6, r1)
            minutes.append({"x1": x0, "y1": y0, "x2": x1, "y2": y1, "five": m % 5 == 0})
    else:
        labels = [{"x": _pt(h * 15, R_LABEL)[0], "y": round(_pt(h * 15, R_LABEL)[1] + 4, 1), "label": f"{h:02d}",
                   "major": h % 6 == 0} for h in range(24)]
        spokes = [{"x1": _pt(h * 15, R_HATCH[1])[0], "y1": _pt(h * 15, R_HATCH[1])[1],
                   "x2": _pt(h * 15, R_LABEL - 10)[0], "y2": _pt(h * 15, R_LABEL - 10)[1]} for h in range(0, 24, 3)]
        minutes = []
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    mine_today = sorted(e["at"] for e in events if e["lane"] in fl.owner_input and midnight <= e["at"] <= now)
    mine_all = sorted(e["at"] for e in events if e["lane"] in fl.owner_input and e["at"] <= now)
    busiest = max(by_hour.items(), key=lambda kv: (kv[1], kv[0])) if by_hour and not hour else None
    open_all = [i for i in visible if not i["back_at"]]
    oldest = min(open_all, key=lambda i: i["out_at"]) if open_all else None
    stats = {
        "first": _when(mine_today[0], now) if mine_today else None,
        "last": _when(mine_all[-1], now) if mine_all else None,
        "busiest": f"{busiest[0]:02d}:00 ({busiest[1]} input{'s' if busiest[1] != 1 else ''})" if busiest else None,
        "quiet": len(quiet),
        "oldest": {"age": short_duration((now - oldest["out_at"]).total_seconds()),
                   "label": f"{fl.out.get(oldest['lane'], (oldest['lane'],))[0]}: {oldest.get('label') or ''}",
                   "href": f"/task/{oldest['task_id']}" if oldest.get("task_id") else None} if oldest else None,
    }
    # Phone: your inputs per sector of the face (an hour, or five minutes on the 1-hour face), oldest first: the
    # sector after the hand's comes first, and the hand's own sector holds both ends of the window, like the dial.
    if hour:
        n_bins, cur = 12, now.minute // 5
        per_bin = Counter((e["at"].astimezone(tz) if tz else e["at"]).minute // 5 for e in mine_in)

        def bin_label(s):
            return f"{(now.hour if s <= cur else (now.hour - 1) % 24):02d}:{s * 5:02d}"
    else:
        n_bins, cur, per_bin = 24, now.hour, by_hour

        def bin_label(s):
            return f"{s:02d}:00"
    bins = [{"label": bin_label(s), "n": per_bin.get(s, 0)} for s in ((cur + 1 + k) % n_bins for k in range(n_bins))]
    top = max((b["n"] for b in bins), default=1) or 1
    for b in bins:
        b["w"] = round(b["n"] * 100 / top, 1)
    off = now.utcoffset()
    return {"width": CLOCK_W, "cx": CX, "cy": CY, "dots": dots, "rings": rings, "quiet": quiet, "ticks": ticks,
            "tracks": tracks, "disc": disc, "ring_r": disc - RING_INSET, "hand": hand,
            "a_now": round(a_now, 3), "now_ms": int(now.timestamp() * 1000),
            "span_s": span_s, "r_seam": R_TICK[0] - 13, "r_tip": R_TICK[1] + 4,
            "utc_offset_min": int(off.total_seconds() // 60) if off is not None else 0,
            "tip": _pt(a_now, R_TICK[1] + 4), "labels": labels, "spokes": spokes, "minutes": minutes,
            "seam": {"x": seam_x, "y": seam_y, "anchor": _seam_anchor(a_now),
                     "text": "← 1 h ago" if hour else "← 24 h ago"},
            "window": window, "span": "last hour" if hour else "last 24 hours",
            "r_hatch": R_HATCH, "track_w": TRACK_W, "now": hm(now), "date": f"{now:%A} {now.day} {now:%B}",
            "stats": stats, "bins": bins, "bin_label": "per 5 minutes over the last hour" if hour else
            "per hour over the last 24 hours", "n_in": len(dots), "n_out": sum(t["n_out"] for t in tracks),
            "n_back": sum(t["n_back"] for t in tracks), "n_open": sum(t["n_open"] for t in tracks),
            "n_carried": sum(t["carried"] for t in tracks), "n_schedule": len(ticks)}
