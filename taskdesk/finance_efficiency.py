"""Finance, Efficiency view (task 2507): time to an accepted result per size and model, and predicted against real.

Read only. The numbers come from the views worker_efficiency and time_results (migration 050) through FinanceStore;
every number links to /list with the Filters of db.py that select the same tasks. The figures are not split by
project: the views have no project.
"""
import math
from decimal import Decimal
from urllib.parse import urlencode

from taskdesk.fin_db import FinanceStore
from taskdesk.finance import Lanes

SIZES = ("S", "M", "XS", "L")  # panel order; XL is split before work starts
MIN_ROW = 3  # a model needs this many tasks of a size to get a row
MIN_CHART = 20  # finished predicted tasks before the chart shows
GOAL = (80, 95)  # percent within the limit
SLOTS = {"local": 3, "gemini": 1, "sonnet": 0, "opus": 5, "haiku": 7, "gpt": 2}  # colour slot per model
OTHER_SLOT = 6
TICKS = (1, 3, 10, 30, 60, 120, 360, 720, 1440, 2880, 10080)  # minutes, the log axis


def duration(minutes) -> str:
    """'8 min', '1 h 05', '12 h'."""
    m = float(minutes)
    if m < 1:
        return "<1 min"
    whole = round(m)
    if whole < 60:
        return f"{whole} min"
    if whole < 600:
        return f"{whole // 60} h {whole % 60:02d}"
    return f"{m / 60:.0f} h"


def _href(**query) -> str:
    return "/list?" + urlencode({k: v for k, v in query.items() if v})


def _row(e: dict, scale: float) -> dict:
    typical, accepted, limit = (float(e[k]) for k in ("typical_minutes", "accepted_minutes", "limit_minutes"))
    group = f"{e['model']}.{e['size']}.{'review' if e['review'] else 'work'}"

    def pct(v: float) -> float:
        return round(v / scale * 99, 2)  # 99: the limit tick stays inside the bar

    return {
        "label": e["label"], "slot": SLOTS.get(e["model"], OTHER_SLOT), "thin": e["thin"],
        "tasks": e["tasks"], "accepted": e["accepted_first_time"],
        "share": f"{float(e['accepted_share']):.0%}",
        "typical": duration(typical), "time": duration(accepted), "limit": duration(limit),
        "w_typical": pct(typical), "w_redo": max(round(pct(accepted) - pct(typical), 2), 0), "w_limit": pct(limit),
        "href": _href(efficiency=group), "href_accepted": _href(efficiency=group, accepted="1"),
    }


def panels(rows: list[dict], review: bool) -> list[dict]:
    """One per size. Rows: models with MIN_ROW tasks, thin ones last, each part quickest first. ``best`` is the
    quickest to an accepted result, only when two or more models have enough tasks."""
    out = []
    for size in SIZES:
        found = [e for e in rows if e["size"] == size and e["review"] == review and e["tasks"] >= MIN_ROW]
        found.sort(key=lambda e: (e["thin"], e["accepted_minutes"], e["model"]))
        scale = max((float(max(e["limit_minutes"], e["accepted_minutes"])) for e in found), default=0) or 1
        shown = [_row(e, scale) for e in found]
        out.append({"size": size, "rows": shown,
                    "best": shown[0] if sum(not r["thin"] for r in shown) > 1 else None})
    return out


# ------------------------------------------------------------------ predicted against real
def _shares(rows: list[dict], prefix: str, kind: str, part: str) -> list[dict]:
    """Within the limit, and typical time within half to double, of *rows* against the raw (prefix "") or the changed
    ("adjusted_") prediction."""
    within = sum(r["first_run_minutes"] <= r[prefix + "limit_minutes"] for r in rows)
    close = sum(r[prefix + "typical_minutes"] / 2 <= r["first_run_minutes"] <= r[prefix + "typical_minutes"] * 2
                for r in rows)
    return [{"n": n, "of": len(rows), "text": f"{n / len(rows):.0%}",
             "href": _href(predicted=kind, pred_part=part + name)}
            for name, n in (("within", within), ("close", close))]


def axis_top(values: list[Decimal]) -> int:
    top = max(values, default=0)
    return next((t for t in TICKS if t >= top and t >= 360), TICKS[-1])


def chart(rows: list[dict], width: int, height: int, ticks: tuple[int, ...]) -> dict:
    """Log-log dots: the predicted limit across, the real time up. Below 1 minute sits on the axis."""
    top = axis_top([v for r in rows for v in (r["first_run_minutes"], r["limit_minutes"])])

    def at(minutes, size: int) -> float:
        share = math.log10(max(float(minutes), 1)) / math.log10(top)
        return round(min(share, 1) * size, 1)

    shown = [t for t in ticks if t < top]
    # the top of the axis is always labelled; a tick close under it would print over it
    shown = [t for t in shown if at(top, width) - at(t, width) > 36] + [top]
    return {
        "width": width, "height": height,
        "ticks": [{"x": at(t, width), "y": round(height - at(t, height), 1), "label": duration(t)} for t in shown],
        "dots": [{"x": at(r["limit_minutes"], width), "y": round(height - at(r["first_run_minutes"], height), 1),
                  "over": r["first_run_minutes"] > r["limit_minutes"],
                  "title": f"#{r['task_id']}: limit {duration(r['limit_minutes'])},"
                           f" real {duration(r['first_run_minutes'])}"}
                 for r in rows],
    }


def predicted(results: list[dict], review: bool) -> dict:
    kind = "review" if review else "work"
    rows = [r for r in results if r["review"] == review]
    out = {"n": len(rows), "min": MIN_CHART, "href": _href(predicted=kind), "goal": GOAL, "ready": False,
           "changed": None}
    if len(rows) < MIN_CHART:
        return out
    within, close = _shares(rows, "", kind, "")
    out.update(ready=True, within=within, close=close,
               desk=chart(rows, 560, 260, TICKS), phone=chart(rows, 270, 240, (1, 10, 60, 360, 1440, 10080)))
    changed = [r for r in rows if r["adjustment_id"] is not None]
    if changed:
        c_within, c_close = _shares(changed, "adjusted_", kind, "changed_")
        out["changed"] = {"n": len(changed), "href": _href(predicted=kind, pred_part="changed"),
                          "within": c_within, "close": c_close}
    return out


def context(store: FinanceStore, sel: list[str] | None, *, lanes: Lanes, kind: str | None = None) -> dict:
    review = kind == "reviews"
    return {
        "ready": True, "subtitle": "Efficiency: success and time together, per model and size.",
        "reviews": review, "split_note": sel is not None,
        "panels": panels(store.efficiency(), review),
        "pred": predicted(store.time_results(), review),
    }
