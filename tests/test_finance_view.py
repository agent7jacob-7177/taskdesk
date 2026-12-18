"""finance_view chart helpers (task 1593 review): band labels never run off the plot or into each other, daily charts
show four weeks at most, and a chart's legend counts only the projects it draws."""

from datetime import date, timedelta

from taskdesk import finance_view as fv
from taskdesk.finance_spend import _chart_series

DAYS = [date(2026, 12, 1) + timedelta(days=i) for i in range(18)]


def _chart(bands, days=DAYS):
    return fv.stacked_chart(days, [], {}, {}, {}, bands=bands)


def test_a_label_that_fits_its_band_starts_at_the_band():
    c = _chart([{"start": 1, "end": 8, "label": "Dec 2–Dec 9", "usd": 501.48, "cap_hours": 19}])
    (b,) = c["bands"]
    assert b["anchor"] == "start" and b["lx"] == b["x"] + 6
    assert b["text"] == "Dec 2–Dec 9 · $501.48 · capped 19 h"


def test_the_current_window_just_after_a_reset_ends_at_the_plots_right_edge():
    # 18 days: the current band is 6 px wide, its label ~196 px; the 7-day band before it has room for its own label
    c = _chart([{"start": 8, "end": 15, "label": "Dec 9–Dec 16", "usd": 161.89},
                {"start": 17.9, "end": 24.9, "label": "Dec 18–Dec 25 so far", "usd": 2.5, "cur": True}])
    prev, cur = c["bands"]
    assert cur["anchor"] == "end" and cur["lx"] == c["right"]
    assert prev["anchor"] == "start" and prev["lx"] + len(prev["text"]) * 7 < c["right"] - len(cur["text"]) * 7


def test_an_earlier_label_that_would_touch_the_current_one_is_not_drawn_but_keeps_its_title():
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(28)]
    c = _chart([{"start": 20.9, "end": 27.9, "label": "Dec 22–Dec 29", "usd": 161.89},
                {"start": 27.9, "end": 34.9, "label": "Dec 29–Jan 5 so far", "usd": 2.5, "cur": True}], days)
    prev, cur = c["bands"]
    assert cur["anchor"] == "end"
    assert prev["lx"] is None and prev["text"] == "Dec 22–Dec 29 · $161.89"


def test_daily_charts_show_four_weeks_at_most():
    assert fv.chart_first(date(2026, 11, 30), date(2026, 12, 17)) == date(2026, 11, 30)  # less history: all of it
    first = fv.chart_first(date(2026, 11, 30), date(2027, 1, 31))
    assert first == date(2027, 1, 4)
    assert len(fv.month_days(first, date(2027, 1, 31))) == fv.CHART_DAYS == 28


def test_a_charts_legend_counts_only_projects_with_bars_in_its_days():
    pseries = fv.project_series({"a": 50, "b": 40, "c": 30, "d": 20, "e": 10, "f": 5, "g": 2}, {}, 5)
    assert pseries[-1]["label"] == "Other projects (2)"  # to date: f and g
    cs = _chart_series(pseries, {"a", "g"})  # only a and g have rows in the four weeks shown
    assert [s["key"] for s in cs] == ["a", "other"]
    assert cs[1]["label"] == "Other projects (1)"
    assert cs[1]["members"] == ["f", "g"]  # links keep every Other project; done_on limits them to that day's rows
