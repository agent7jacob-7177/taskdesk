"""Pure helpers shared by the three Finance views (task 1593; Risk 1594 and Paths 1595 reuse them).

No I/O. Chart geometry is computed here and drawn by the ``stacked_svg`` macro in templates/finance/_macros.html:
a full-width viewBox, every bar segment an ``<a href>`` with a ``<title>`` (the Graph page's Sankey way).
"""
import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from taskdesk.finance import ROUTABLE_SIZES, Lanes

# Lanes use the colour slot of their registry row (entity_fin_lanes.colour_slot, tokens only); cash items use
# --pc-3, so no lane takes slot 3. A lane the registry does not know is slot 7, like Other.
CASH_COLOUR = "var(--pc-3)"
OTHER_COLOUR = "var(--pc-7)"
_PROJECT_SLOTS = (0, 1, 2, 4, 5, 6)  # free slots for a chart series: not 3 (cash), not 7 (Other)


def lane_slot(lane: str | None, lanes: Lanes) -> int:
    return lanes.slot.get(lane or "", 7)


def lane_colour(lane: str | None, lanes: Lanes) -> str:
    return f"var(--pc-{lane_slot(lane, lanes)})"


# ------------------------------------------------------------------ formatting
def fmt_money(x: float | None, short: bool = False) -> str:
    """$1,234 from $1,000, $12.34 below; None is a dash. ``short`` drops the cents from $100 up (sentences)."""
    if x is None:
        return "–"
    sign, x = ("−" if x < 0 else ""), abs(x)
    if x >= 1000 or (short and x >= 100):
        return f"{sign}${x:,.0f}"
    return f"{sign}${x:.2f}"


def fmt_pct(x: float | None, digits: int = 0) -> str:
    return "–" if x is None else f"{x:.{digits}f}%"


def share(part: float, whole: float) -> float | None:
    return 100 * part / whole if whole else None


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def fmt_day(d: date | datetime) -> str:
    return f"{d:%b} {d.day}"


def fmt_when(t: datetime) -> str:
    hour = t.hour % 12 or 12
    return f"{t:%a %b} {t.day}, {hour}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"


# ------------------------------------------------------------------ the Eastern month
@dataclass(frozen=True)
class Month:
    first: date
    days: int
    key: str  # YYYY-MM
    name: str  # December


def eastern_month(now: datetime) -> Month:
    """The calendar month of *now* (an Eastern datetime)."""
    first = now.date().replace(day=1)
    return Month(first, calendar.monthrange(first.year, first.month)[1], f"{first:%Y-%m}", f"{first:%B}")


# ------------------------------------------------------------------ project series for the charts
def project_series(spend: dict[str | None, float], names: dict[str, str], top_n: int = 5,
                   colour_of=None, *, fill: bool = False) -> list[dict]:
    """Chart series: the *top_n* projects by spend (zero spend left out), then "Other projects (N)" where N counts only
    projects with spend in *spend* (pass the window's spend). A null project has spend but no key: it is its own series
    "No project". Each dict: key, label, colour, members (project keys), n (members, Other only).

    Colours follow the app's project colour (``colour_of(key)`` -> 0..7) unless two series would share one, or the
    slot is cash green or the Other grey: the later series then takes the first free slot (within one chart no two
    series share a colour). When *fill* is true, returns chart-fill tokens (``var(--g-N)``)."""
    ranked = sorted(((k, v) for k, v in spend.items() if k is not None and v > 0), key=lambda kv: (-kv[1], kv[0]))
    top, rest = ranked[:top_n], ranked[top_n:]
    taken: set[int] = set()
    prefix = "g" if fill else "pc"

    def pick(key):
        want = colour_of(key) if colour_of else None
        if want in taken or want not in _PROJECT_SLOTS:
            want = next(s for s in _PROJECT_SLOTS if s not in taken)
        taken.add(want)
        return f"var(--{prefix}-{want})"

    out = [{"key": k, "label": names.get(k) or k, "colour": pick(k), "members": [k], "n": 1} for k, _ in top]
    other_colour = f"var(--{prefix}-7)"
    if rest:
        out.append({"key": "other", "label": f"Other projects ({len(rest)})", "colour": other_colour,
                    "members": [k for k, _ in rest], "n": len(rest)})
    if spend.get(None, 0) > 0:
        out.append({"key": "none", "label": "No project", "colour": other_colour if not rest else pick(None),
                    "members": [], "n": 0})
    return out


# ------------------------------------------------------------------ chart geometry
def nice_step(top: float, ticks: int = 4) -> float:
    """The smallest round step (1, 2, 2.5 or 5 times a power of ten) so that *ticks* steps cover *top*."""
    for e in range(-2, 8):
        for m in (1, 2, 2.5, 5):
            step = m * 10 ** e
            if step * ticks >= top:
                return step
    return top / ticks


def axis_ticks(top: float, ticks: int = 4) -> tuple[float, list[float]]:
    """(step, [0, step, ... step*ticks]) for a dollar axis that covers *top*."""
    step = nice_step(top if top > 0 else 1, ticks)
    return step, [step * i for i in range(ticks + 1)]


def day_fraction(t: datetime, first: date, tz: tzinfo) -> float:
    """Days from the start of Eastern day *first* to *t*."""
    start = datetime.combine(first, time(), tz)
    return (t.astimezone(tz) - start).total_seconds() / 86400


def svg_path(points: list[tuple[float, float]]) -> str:
    """'x,y x,y ...' for a polyline."""
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in points)


def stacked_chart(days: list[date], series: list[dict], values: dict, hrefs: dict, titles: dict, *,
                  line: list[tuple[float, float]] = (), bands: list[dict] = (), label: str = "",
                  width: int = 1200, height: int = 300, compact: bool = False) -> dict:
    """Geometry of a stacked daily bar chart (optionally with a 0-100% line on a right axis and window bands).

    days: consecutive Eastern days. series: dicts with ``key``, ``label``, ``colour``. values / hrefs / titles:
    keyed ``(day, series key)``; a segment with no value is not drawn. line: (fractional day, percent) points.
    bands: dicts ``start``, ``end`` (fractional days from days[0]), ``label``, ``cur``. Returns what the
    ``stacked_svg`` macro draws."""
    has_quota = bool(line or bands)
    if compact:
        ml, mr, mt, mb = 44, 8, 12, 32
    elif has_quota:
        ml, mr, mt, mb = 52, 64, 52, 46
    else:
        ml, mr, mt, mb = 52, 16, 14, 38
    iw, ih = width - ml - mr, height - mt - mb
    n = max(len(days), 1)
    bw = iw / n
    totals = [sum(values.get((d, s["key"]), 0) for s in series) for d in days]
    step, ticks = axis_ticks(max(totals, default=0))
    ymax = step * 4
    bottom = mt + ih
    grid = [{"y": mt + ih * (1 - i / 4), "usd": t, "pct": i * 25} for i, t in enumerate(ticks)]
    bars, xlabels = [], []
    pad = 1.5 if compact else 3
    for i, d in enumerate(days):
        x, y = ml + i * bw, bottom
        segs = [(s, values.get((d, s["key"]), 0)) for s in series if values.get((d, s["key"]), 0) > 0]
        for j, (s, v) in enumerate(segs):
            h = ih * v / ymax
            y -= h
            draw_h = max(h - (1.0 if j < len(segs) - 1 and h > 2.5 else 0.0), 1.0)
            bars.append({"x": x + pad, "y": y, "w": max(bw - pad * 2, 1), "h": draw_h, "colour": s["colour"],
                         "href": hrefs.get((d, s["key"])), "title": titles.get((d, s["key"]), "")})
        if not compact or i == 0 or i == n - 1 or (i % 7 == 0 and n - 1 - i >= 4):
            xlabels.append({"x": x + bw / 2, "day": f"{d:%b} {d.day}" if compact and (i == 0 or d.day == 1) else d.day,
                            "month": "" if compact else (f"{d:%b}" if i == 0 or d.day == 1 else "")})

    def px(frac: float) -> float:
        return ml + min(max(frac, 0), n) * bw

    rects = [{"x": px(b["start"]), "w": max(px(b["end"]) - px(b["start"]), 0), "label": b["label"],
              "cur": b.get("cur", False), "alt": i % 2 == 1, "usd": b.get("usd"),
              "cap": b.get("cap_hours", 0)} for i, b in enumerate(bands) if b["end"] > 0 and b["start"] < n]
    for r in rects:  # the whole label as plain text: the band's <title>, and the width estimate
        r["text"] = r["label"] + (f" · {fmt_money(r['usd'])}" if r["usd"] is not None else "") + \
            (f" · capped {r['cap']} h" if r["cap"] else "")
    _place_band_labels(rects, width - mr)
    pts = [(px(f), mt + ih * (1 - min(max(v, 0), 100) / 100)) for f, v in line if 0 <= f <= n]
    return {"width": width, "height": height, "ml": ml, "mt": mt, "mb": mb, "ih": ih, "right": width - mr,
            "bottom": bottom, "grid": grid, "bars": bars, "xlabels": xlabels, "bands": rects,
            "line": svg_path(pts), "label": label, "ymax": ymax, "n_days": len(days), "has_quota": has_quota}


def how_context(all_done: list[dict], facts: list[dict], n_routable: int, committed_sum: float, month: Month,
                kwh: float | None, lanes: Lanes) -> dict:
    """The numbers the shared "How this is computed" note (templates/finance/_how.html) quotes: every view adds this
    to its context as ``how``. *all_done* = every done task row, *facts* = every fin_task_facts row."""
    by_lane: dict[str, int] = {}
    for r in all_done:
        lane = r.get("lane") if r.get("lane") in lanes.lanes else lanes.other
        by_lane[lane] = by_lane.get(lane, 0) + 1
    return {
        "n_done": len(all_done), "by_lane": [(ln, by_lane.get(ln, 0)) for ln in lanes.all],
        "zero": lanes.zero, "unmeasured": lanes.unmeasured,
        "step": lanes.steps(), "step_short": lanes.steps(short=True),
        "n_timed": sum(1 for r in all_done
                       if r["first_start_at"] and r["done_at"] and r["done_at"] > r["first_start_at"]),
        "n_routable": n_routable, "committed_sum": committed_sum,
        "n_main": sum(1 for r in facts if r["is_open"] and r["size"] in ROUTABLE_SIZES and not r["routable"]),
        "n_unsized": sum(1 for r in facts if r["is_open"] and not r["size"]),
        "month": month, "kwh": kwh,
    }


def month_days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


CHART_DAYS = 28  # daily charts show at most four weeks: each 7-day band keeps room for its label, bars stay readable


def chart_first(day0: date, last: date, days: int = CHART_DAYS) -> date:
    """First day a daily chart shows: the first metered day, or *days* before *last* once there is more history."""
    return max(day0, last - timedelta(days=days - 1))


_LABEL_PX = 7.0  # .wlab is 12 px; 7 a character over-estimates a little, so two drawn labels never touch


def _place_band_labels(rects: list[dict], right: float) -> None:
    """Set ``lx``/``anchor`` on each band (``lx`` None = not drawn; its <title> still names it). Right to left, so the
    current window always shows: at its start when it fits, else ending at the plot's right edge (a window that began
    hours ago). An earlier label is drawn only inside its own band and clear of the label to its right."""
    limit = right  # where the next drawn label to the right begins
    for i in range(len(rects) - 1, -1, -1):
        r = rects[i]
        w = len(r["text"]) * _LABEL_PX
        start = r["x"] + 6
        last = i == len(rects) - 1
        if start + w <= (right if last else min(r["x"] + r["w"], limit - 8)):
            r["lx"], r["anchor"] = start, "start"
            limit = start
        elif last:
            r["lx"], r["anchor"] = right, "end"
            limit = right - w
        else:
            r["lx"], r["anchor"] = None, None
