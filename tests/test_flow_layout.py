"""The main agent's flow views (tasks 1030, 1031): the pure geometry in taskdesk.flow, with the example registry's
flow lanes."""
import datetime as dt
import math

from registry_example import FLOW_LANES as FL

from taskdesk.flow import (
    ARC_MAX,
    CX,
    CY,
    MAX_ROWS,
    X0,
    X1,
    _ang,
    _fade,
    _pack,
    bow_bars,
    bowtie,
    clock,
    duration,
    fit,
    heartbeat_path,
    lane_bars,
    lanes,
    lanes_bars,
    rail,
    task_handoffs,
)

TZ = dt.timezone(dt.timedelta(hours=-5))
DAY = dt.datetime(2026, 12, 12, tzinfo=TZ)


def t(h, m=0, day=0):
    return DAY + dt.timedelta(days=day, hours=h, minutes=m)


def item(lane, out_h, back_h=None, task_id=None, outcome="done", out_m=0, back_m=0, day=0):
    return {"item": f"x{lane}{out_h}{task_id}", "lane": lane, "out_at": t(out_h, out_m, day),
            "back_at": t(back_h, back_m, day) if back_h is not None else None, "label": "#1 Fix",
            "task_id": task_id, "outcome": outcome if back_h is not None else None, "dur_s": None}


def ev(lane, h, m=0, day=0, **kw):
    return {"at": t(h, m, day), "lane": lane, "label": kw.get("label"), "detail": kw.get("detail"), "task_id": None}


def test_duration():
    assert [duration(x) for x in (None, 20, 600, 3700, 90000)] == ["", "1 min", "10 min", "1 h 01 min", "1 d 1 h"]


def test_rail_rows_ticks_and_arcs():
    events = [ev("desktop", 9), ev("desktop", 10), ev("chat", 11, detail="whatsapp"), ev("peer", 12, detail="beta"),
              ev("cron", 1, label="ingest"), ev("script", 2, label="lan-watchdog"), ev("desktop", 9, day=1)]
    items = [item("cli", 9, 10, outcome="failed"), item("qwen", 11, None, task_id=873),
             item("ask", 8, None, task_id=141, day=-3), item("beta", 13, 14, task_id=951)]
    chart = rail(events, items, DAY, t(15), flow_lanes=FL)
    rows = {r["lane"]: r for r in chart["rows"]}
    assert rows["desktop"]["n"] == 2 and rows["chat"]["n"] == 1 and rows["peer"]["n"] == 1
    assert chart["n_in"] == 4 and chart["n_schedule"] == 2
    assert [tk["tall"] for tk in chart["ticks"]] == [True, False]
    # Two arcs back, one still out today; the ask from three days ago is counted as carried, not drawn.
    assert chart["n_out"] == 3 and chart["n_back"] == 2 and chart["carried"] == 1
    arcs = {a["lane"]: a for a in chart["arcs"]}
    assert arcs["qwen"]["open"] and arcs["qwen"]["end"]["x"] == chart["now_x"]
    assert arcs["qwen"]["href"] == "/task/873" and arcs["cli"]["href"] is None
    assert "failed" in arcs["cli"]["title"] and "still out" in arcs["qwen"]["title"]
    assert {x["lane"]: (x["n"], x["carried"]) for x in chart["legend"]} == {
        "cli": (1, 0), "qwen": (1, 0), "peers": (1, 0), "ask": (0, 1)}
    assert next(x for x in chart["legend"] if x["lane"] == "peers")["split"] == "beta 1"
    # Hour marks fall on clock hours divisible by 3.
    assert [h["label"] for h in chart["hours"]][:3] == ["00:00", "03:00", "06:00"]
    for a in chart["arcs"]:
        assert X0 <= a["x"] <= X1
        if a["end"]:
            assert a["end"]["y"] <= chart["base"] + ARC_MAX
    assert chart["height"] > chart["base"] + ARC_MAX


def test_rolling_window_hours_and_open_arc_left_of_now():
    start = t(11, 6) - dt.timedelta(hours=23)
    chart = rail([], [item("cli", 11, None, out_m=5)], start, t(11, 6), flow_lanes=FL)
    assert [h["label"] for h in chart["hours"]][:2] == ["15:00", "18:00"]
    arc = chart["arcs"][0]
    xs = [float(p.split(",")[0].lstrip("MCL")) for p in arc["d"].replace(" C", " ").replace(" L", " ").split()]
    assert max(xs) <= chart["now_x"]


def test_rail_spreads_open_arcs_oldest_deepest():
    items = [item("cli", h, None) for h in (9, 10, 11, 12)]
    ends = [a["end"]["y"] for a in sorted(rail([], items, DAY, t(14), flow_lanes=FL)["arcs"], key=lambda a: a["x"])]
    assert ends == sorted(ends, reverse=True) and len(set(ends)) == 4


def test_heartbeat_is_flat_after_now():
    path = heartbeat_path([t(9), t(9, 5), t(20)], DAY, DAY + dt.timedelta(days=1), t(12), 100)
    # Blips at 09:00 only (20:00 is after now); the line ends at now.
    assert path.count("L") == 4 + 1
    assert path.endswith(f",{100}")


def test_lane_bars():
    chart = rail([ev("desktop", 9), ev("desktop", 10), ev("cron", 1)], [item("cli", 9, 10)], DAY, t(15), flow_lanes=FL)
    bars = lane_bars(chart)
    assert [(b["label"], b["n"]) for b in bars] == [("You · desktop", 2), ("Scheduled runs", 1), ("CLI runs (out)", 1)]
    assert bars[0]["w"] == 100.0


def test_bowtie_counts_cuts_and_balance():
    start = DAY - dt.timedelta(days=6)
    events = [ev("chat", 9)] * 400 + [ev("desktop", 10)] * 5 + [ev("cron", 1)] * 3
    items = ([item("cli", 9, 10)] * 10 + [item("cli", 11, None)] * 2
             + [item("beta", 9, 10, task_id=1), item("beta", 12, None, task_id=2), item("beta", 13, 14)])
    chart = bowtie(events, items, start, 7, {"beta": {"tasks": 2, "back": 1}}, flow_lanes=FL)
    left = {r["key"]: r for r in chart["left"]}
    assert left["chat"]["n"] == 400 and left["chat"]["cut"] and not left["desktop"]["cut"]
    right = {r["key"]: r for r in chart["right"]}
    assert (right["cli"]["n"], right["cli"]["back"], right["cli"]["tasks"]) == (12, 10, False)
    # Task lanes take their numbers from SQL (task_counts); the chat message is an extra.
    assert (right["beta"]["n"], right["beta"]["back"], right["beta"]["extra"]) == (2, 1, 1)
    assert right["beta"]["bar_open"] is not None and right["cli"]["bar_open"] is not None
    assert chart["n_in"] == 408 and chart["n_out"] == 14 and chart["n_back"] == 11 and chart["n_open"] == 3
    assert chart["cut"] == ["You · chat"]
    assert right["cli"]["median"] == "1h 00m"
    # Rows never overlap and stay inside the chart.
    for side in (chart["left"], chart["right"]):
        for a, b in zip(side, side[1:], strict=False):
            assert b["y"] >= a["y"] + a["h"]
        assert side[-1]["y"] + side[-1]["h"] <= chart["height"]
    assert len(right["cli"]["spark"]) == 7


def test_bowtie_skips_empty_lanes_and_excludes_lost_runs_from_medians():
    start = DAY - dt.timedelta(days=6)
    items = [item("cli", 9, 10), item("cli", 9, 9, outcome="lost")]
    chart = bowtie([], items, start, 7, {}, flow_lanes=FL)
    assert [r["key"] for r in chart["right"]] == ["cli"]
    assert chart["right"][0]["median"] == "1h 00m"
    assert bow_bars(chart)[0]["n"] == 2


# ── lanes (task 1033) ──────────────────────────────────────────────────────────

def test_fit_cuts_with_an_ellipsis_or_not_at_all():
    assert fit("#1003 UPS: confirm low-battery limits", 400) == "#1003 UPS: confirm low-battery limits"
    cut = fit("#1003 UPS: confirm low-battery limits", 90)
    assert cut.endswith("…") and len(cut) <= 13
    assert fit("subagent", 20) == ""  # never a bare 2-3 letter stub


def test_pack_never_overlaps_and_reports_overflow():
    bars = sorted(({"x": x, "w": w} for x, w in [(0, 100), (10, 20), (35, 10), (50, 300), (120, 5), (130, 40)]
                   + [(200, 50)] * 14), key=lambda b: b["x"])
    rows = _pack(bars)
    assert rows <= MAX_ROWS
    placed = [b for b in bars if b["row"] is not None]
    for a in placed:
        for b in placed:
            if a is not b and a["row"] == b["row"]:
                assert a["x"] + a["w"] + 6 <= b["x"] or b["x"] + b["w"] + 6 <= a["x"]
    assert any(b["row"] is None for b in bars)  # 14 bars at the same time cannot all fit


def test_lanes_counts_clipping_carry_and_unknown_ends():
    start, now = t(6), t(15)
    end = now + dt.timedelta(minutes=30)
    items = [item("ask", 8, 9, task_id=1), item("ask", 10, None, task_id=2),
             item("ask", 4, 7, task_id=3),                 # out before the window, back inside: clipped, marked
             item("ask", 2, None, task_id=4, day=-2),      # out since two days: one striped bar
             item("ask", 1, None, task_id=5, day=-1),
             item("cli", 9, 9, outcome="lost", back_m=40),  # closed without a completion notice
             item("cli", 3, 4)]                             # entirely before the window: not drawn
    events = [ev("desktop", 9), ev("chat", 10, detail="whatsapp"), ev("cron", 7), ev("script", 7)]
    chart = lanes(events, items, start, now, end, flow_lanes=FL)
    g = {x["lane"]: x for x in chart["groups"]}
    ask = g["ask"]
    assert (ask["n_out"], ask["n_back"], ask["n_open"], ask["n_carried"]) == (2, 1, 1, 2)
    assert ask["sub"] == "2 out · 1 back" and ask["sub2"] == "1 still out · 2 older still out"
    clipped = next(b for b in ask["bars"] if b["clip"])
    assert clipped["x"] == X0 and clipped["text"].startswith("‹ ")
    assert ask["carry"]["n"] == 2 and "oldest 2d" in ask["carry"]["text"] and ask["carry"]["tw"] > 0
    open_bar = next(b for b in ask["bars"] if b["open"])
    assert round(open_bar["x"] + open_bar["w"], 1) == chart["now_x"]
    lost = g["cli"]["bars"][0]
    assert lost["noend"] and lost["w"] == 6 and "end not recorded" in lost["title"]
    assert g["cli"]["n_out"] == 1  # the run before the window is not counted
    assert [b["href"] for b in ask["bars"]] == ["/task/3", "/task/1", "/task/2"]  # by out time, linked to the task
    assert chart["n_in"] == 2 and chart["n_schedule"] == 1  # script checks are not drawn
    assert chart["n_carried"] == 2
    # Lanes stack without overlapping, and the hour label next to "now" gives way to it.
    for a, b in zip(chart["groups"], chart["groups"][1:], strict=False):
        assert b["y"] >= a["y"] + a["h"]
    assert all(h["hide"] == (abs(h["x"] - chart["now_x"]) < 40) for h in chart["hours"])
    assert [b["n"] for b in lanes_bars(chart)] == [1, 2]


# ── 24-hour clock (task 1034) ──────────────────────────────────────────────────

NY = __import__("zoneinfo").ZoneInfo("America/New_York")


def test_clock_quiet_hours_are_local_time_and_match_the_inputs():
    now = dt.datetime(2026, 12, 12, 23, 45, tzinfo=NY)
    utc = dt.UTC
    # 08:44 New York is 13:44 UTC: hatching by UTC hour would mark 08 as quiet (the concept's bug).
    events = [{"at": dt.datetime(2026, 12, 12, 13, 44, tzinfo=utc), "lane": "chat", "label": None,
               "detail": "whatsapp", "task_id": None},
              {"at": dt.datetime(2026, 12, 12, 19, 5, tzinfo=NY), "lane": "desktop", "label": None, "detail": None,
               "task_id": None},
              {"at": dt.datetime(2026, 12, 12, 19, 30, tzinfo=NY), "lane": "peer", "label": "hi", "detail": "beta",
               "task_id": None}]
    c = clock(events, [], now, flow_lanes=FL)
    quiet_hours = {q["title"][:2] for q in c["quiet"]}
    assert "08" not in quiet_hours and "19" not in quiet_hours and len(quiet_hours) == 22
    assert c["stats"]["quiet"] == 22 and c["stats"]["first"] == "08:44"
    assert c["stats"]["busiest"] in ("08:00 (1 input)", "19:00 (1 input)")
    assert [r["n"] for r in c["rings"]] == [2, 1]  # you (all surfaces), peers
    assert c["n_in"] == 3


def test_clock_never_draws_past_the_hand_and_only_tracks_with_work():
    now = t(15)
    items = [item("cli", 14, 14, back_m=30), item("qwen", 13, None, task_id=9),
             item("ask", 10, 12, task_id=7, day=-1),       # out 29 h ago, back 27 h ago: outside the window
             item("ask", 9, 9, task_id=8, day=-1, back_m=0) | {"back_at": t(16, day=-1)},  # back inside: clipped
             item("ask", 3, None, task_id=6, day=-3)]        # still out from before: dotted ring
    c = clock([], items, now, flow_lanes=FL)
    assert [tr["lane"] for tr in c["tracks"]] == ["cli", "qwen", "ask"]  # no empty tracks
    for tr in c["tracks"]:
        for m in tr["bands"] + tr["opens"]:
            assert m["span"] <= 360
            start_age = (now - (now - dt.timedelta(days=1))).total_seconds()
            assert 0 <= ((_ang(now, now.tzinfo) - m["a0"]) % 360) * 240 <= start_age
    ask = c["tracks"][2]
    assert ask["carried"] == 1 and ask["r_carried"] < ask["r"] - 4.5  # in the gap, not under the band
    assert len(ask["bands"]) == 1
    qwen = c["tracks"][1]
    assert qwen["opens"] and qwen["ring"] is not None and qwen["n_open"] == 1
    assert all("name" not in tr for tr in c["tracks"])  # task 1304: no track names on the dial
    assert c["stats"]["oldest"]["href"] == "/task/6"
    # task 1099: the seconds ring sits inside the centre disc; the browser ticks seconds in the server's zone
    assert 0 < c["ring_r"] < c["disc"] and c["utc_offset_min"] == int(now.utcoffset().total_seconds() // 60)


def test_clock_date_for_the_wall_view():
    assert clock([], [], dt.datetime(2026, 12, 13, 0, 5, tzinfo=NY), flow_lanes=FL)["date"] == "Sunday 13 December"


def test_clock_utc_offset_follows_daylight_saving():
    assert clock([], [], dt.datetime(2026, 12, 12, 12, 0, tzinfo=NY), flow_lanes=FL)["utc_offset_min"] == -300
    assert clock([], [], dt.datetime(2026, 7, 12, 12, 0, tzinfo=NY), flow_lanes=FL)["utc_offset_min"] == -240


def test_fade_goes_from_strong_to_faint_over_the_day():
    now = t(15)
    ages = [_fade(now - dt.timedelta(hours=h), now) for h in (0, 6, 12, 18, 24, 30)]
    assert ages == sorted(ages, reverse=True) and ages[0] == 1 and ages[-1] == 0.3



def _ev(at, lane, label=None, detail=None):
    return {"at": at, "lane": lane, "label": label, "detail": detail, "task_id": None}


def test_clock_1h_window():
    """Task 1312: the same dial over the last hour: minutes 00-55, a tick each minute, no hatched hours."""
    now = dt.datetime(2026, 12, 12, 23, 45, tzinfo=NY)
    events = [_ev(dt.datetime(2026, 12, 12, 23, 40, tzinfo=NY), "chat", detail="whatsapp"),
              _ev(dt.datetime(2026, 12, 12, 23, 30, tzinfo=NY), "desktop"),
              _ev(dt.datetime(2026, 12, 12, 23, 15, tzinfo=NY), "peer", "hi", "beta"),
              _ev(dt.datetime(2026, 12, 12, 22, 30, tzinfo=NY), "desktop")]  # before the hour
    c = clock(events, [], now, window="1h", flow_lanes=FL)
    assert (c["window"], c["span"], c["seam"]["text"]) == ("1h", "last hour", "← 1 h ago")
    assert [lab["label"] for lab in c["labels"]] == [f"{m:02d}" for m in range(0, 60, 5)]
    assert [lab["label"] for lab in c["labels"] if lab["major"]] == ["00", "15", "30", "45"]
    assert len(c["minutes"]) == 60 and sum(m["five"] for m in c["minutes"]) == 12
    assert c["quiet"] == [] and c["spokes"] == [] and c["stats"]["quiet"] == 0
    assert c["n_in"] == 3 and c["n_schedule"] == 0
    # "first today" looks at the whole day; "last from you" is the newest input; no busiest hour on a 1-hour face
    assert (c["stats"]["first"], c["stats"]["last"], c["stats"]["busiest"]) == ("22:30", "23:40", None)
    # 06:00 on the 24-hour face is :15 on the 1-hour face (hand at 23:45 -> 270°, left)
    assert c["hand"]["x2"] < CX and abs(c["hand"]["y2"] - CY) < 0.1
    # Phone bars: five-minute sectors of the face, oldest first; the hand's sector closes the list
    assert [b["label"] for b in c["bins"]][:3] == ["22:50", "22:55", "23:00"] and c["bins"][-1]["label"] == "23:45"
    assert {b["label"]: b["n"] for b in c["bins"] if b["n"]} == {"23:30": 1, "23:40": 1}
    assert c["bin_label"] == "per 5 minutes over the last hour"


def test_clock_1h_draws_scheduled_runs_as_diamonds():
    now = dt.datetime(2026, 12, 12, 23, 45, tzinfo=NY)
    events = [_ev(dt.datetime(2026, 12, 12, 23, 30, tzinfo=NY), "cron", "ingest"),
              _ev(dt.datetime(2026, 12, 12, 21, 30, tzinfo=NY), "cron", "backup")]
    hour, day = clock(events, [], now, window="1h", flow_lanes=FL), clock(events, [], now, flow_lanes=FL)
    assert hour["n_schedule"] == 1 and hour["ticks"][0]["d"].startswith("M") and hour["ticks"][0]["d"].endswith("Z")
    assert day["n_schedule"] == 2 and all("d" not in t for t in day["ticks"])  # radial ticks on the 24-hour face


def test_clock_24h_is_the_default():
    now = dt.datetime(2026, 12, 12, 23, 45, tzinfo=NY)
    events = [_ev(dt.datetime(2026, 12, 12, 23, 40, tzinfo=NY), "chat", detail="whatsapp"),
              _ev(dt.datetime(2026, 12, 12, 23, 30, tzinfo=NY), "desktop"),
              _ev(dt.datetime(2026, 12, 12, 23, 15, tzinfo=NY), "peer", "hi", "beta")]
    c = clock(events, [], now, flow_lanes=FL)
    assert c == clock(events, [], now, window="24h", flow_lanes=FL)
    assert (c["window"], c["span"], c["seam"]["text"]) == ("24h", "last 24 hours", "← 24 h ago")
    assert len(c["labels"]) == 24 and len(c["spokes"]) == 8 and c["minutes"] == []
    assert len(c["quiet"]) == 23 and c["stats"]["busiest"] == "23:00 (2 inputs)"
    assert [b["label"] for b in c["bins"]][:2] == ["00:00", "01:00"] and c["bins"][-1] == {"label": "23:00", "n": 2,
                                                                                         "w": 100.0}
    assert c["bin_label"] == "per hour over the last 24 hours"


def test_clock_seam_label_never_crosses_the_hand():
    """The seam label sits 9° clockwise of the hand. Its text box (monospace, 0.6 em a glyph, page and wall sizes,
    the 2px halo) must stay clear of the hand and its tip at every angle, on both faces (task 1312: the old rule
    crossed it with the hand at 120°-180° and 308°-360°)."""
    def crosses(c, fs):
        w = len(c["seam"]["text"]) * 0.6 * fs
        x0 = c["seam"]["x"] - (w if c["seam"]["anchor"] == "end" else 0)
        box = (x0 - 3, c["seam"]["y"] - 0.8 * fs - 3, x0 + w + 3, c["seam"]["y"] + 0.25 * fs + 3)
        h = c["hand"]
        for k in range(201):
            x, y = h["x1"] + (h["x2"] - h["x1"]) * k / 200, h["y1"] + (h["y2"] - h["y1"]) * k / 200
            if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                return True
        tx, ty = c["tip"]
        return math.hypot(tx - min(max(tx, box[0]), box[2]), ty - min(max(ty, box[1]), box[3])) < 4.5
    day0 = dt.datetime(2026, 12, 12, tzinfo=NY)
    for window, step_s in (("24h", 240), ("1h", 10)):  # every 1° of the face
        for k in range(360):
            c = clock([], [], day0 + dt.timedelta(seconds=k * step_s), window=window, flow_lanes=FL)
            for fs in (11, 12.5):
                assert not crosses(c, fs), (window, k, fs, c["seam"])


def test_clock_1h_keeps_each_lanes_radius():
    """A lane with work in the last 24 hours keeps its 24-hour radius on the 1-hour face; idle this hour, it is
    left empty, so nothing re-stacks when a lane starts or stops."""
    now = t(15)
    items = [item("cli", 12, 12, back_m=30), item("qwen", 13, None, task_id=9), item("ask", 14, 14, back_m=50)]
    day, hour = clock([], items, now, flow_lanes=FL), clock([], items, now, window="1h", flow_lanes=FL)
    radius = {tr["lane"]: tr["r"] for tr in day["tracks"]}
    assert [tr["lane"] for tr in day["tracks"]] == ["cli", "qwen", "ask"]
    assert [tr["lane"] for tr in hour["tracks"]] == ["qwen", "ask"]  # cli was back at 12:30, before the hour
    assert hour["tracks"][0]["carried"] == 1  # qwen: out since 13:00, a dotted ring on the 1-hour face
    assert all(tr["r"] == radius[tr["lane"]] for tr in hour["tracks"]) and hour["disc"] == day["disc"]


def test_rail_draws_runs_without_a_known_end_as_a_tick():
    chart = rail([], [item("cli", 9, 12, outcome="lost")], DAY, t(15), flow_lanes=FL)
    arc = chart["arcs"][0]
    assert "end not recorded" in arc["title"] and arc["d"].count("C") == 1
    a, b = arc["d"].split()[0][1:].split(",")[0], arc["d"].split()[-1].split(",")[0]
    assert float(b) - float(a) <= 1.5


def test_rail_arcs_carry_the_pick_card_fields():
    # Task 1251: the pick card shows #id, lane, the task's title and out -> back; arcs with no task have no link.
    items = [item("qwen", 9, 10, task_id=873), item("ask", 11, None, task_id=141), item("cli", 12, 13),
             {**item("claude-code", 13, 14, task_id=950), "task_title": "Ship the picker"}]
    items[0]["label"] = "#873 Audit tests"
    items[1]["label"] = "question on #141"
    arcs = {a["lane"]: a for a in rail([], items, DAY, t(15), flow_lanes=FL)["arcs"]}
    qwen = arcs["qwen"]
    assert (qwen["task_id"], qwen["lane_label"], qwen["name"]) == (873, "Local Qwen", "Audit tests")
    assert qwen["when"] == "out 09:00 → back 10:00 · 1 h 00 min"
    assert arcs["ask"]["name"] == "question on #141" and arcs["ask"]["when"] == "out 11:00 · still out, 4 h 00 min"
    assert arcs["claude-code"]["name"] == "Ship the picker"  # the task's current title wins over the label
    assert arcs["cli"]["task_id"] is None and arcs["cli"]["href"] is None


def test_rail_strips_the_id_prefix_from_task_labels():
    it = item("beta", 9, 10, task_id=951)
    it["label"] = "#951 Walk the wiki"
    assert rail([], [it], DAY, t(15), flow_lanes=FL)["arcs"][0]["name"] == "Walk the wiki"


def test_rail_comment_dots_link_to_their_task():
    events = [{**ev("taskdesk", 9, label="comment on #1178", detail="comment"), "task_id": 1178}, ev("desktop", 10)]
    rows = {r["lane"]: r for r in rail(events, [], DAY, t(15), flow_lanes=FL)["rows"]}
    assert rows["taskdesk"]["dots"][0]["href"] == "/task/1178"
    assert rows["desktop"]["dots"][0]["href"] is None


def test_task_handoffs_one_row_per_task_newest_first():
    # Task 1255: the list under the rail keeps each task's latest hand-off; tasks only, newest first.
    items = [item("qwen", 9, 10, task_id=7), item("qwen", 12, 13, task_id=7), item("beta", 11, None, task_id=8),
             item("cli", 13, 14)]
    chart = rail([], items, DAY, t(15), flow_lanes=FL)
    rows = task_handoffs(chart)
    assert [(r["task_id"], r["out_hm"]) for r in rows] == [(7, "12:00"), (8, "11:00")]
    assert rows[0]["status"] == "back · 1h 00m" and rows[1]["status"] == "still out · 4h 00m"
    by_n = {a["n"]: a for a in chart["arcs"]}
    assert all(by_n[r["n"]] is r for r in rows)  # a row is its arc, so the two light up together