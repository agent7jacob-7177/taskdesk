"""Tests for taskdesk/finance.py part 2 (task 1590): committed, survival, quota risk, sizing, practice change.
Numbers are worked out by hand in the comments."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from registry_example import FIN

from taskdesk import finance as f

T0 = datetime(2026, 12, 1, 0, tzinfo=UTC)
SONNET, OPUS, QWEN = "Claude Code Sonnet", "Claude Code Opus", "Local Qwen"


def row(id=1, lane=SONNET, size="S", cost=None, trouble=0, **kw):
    base = dict(
        id=id,
        project="p",
        kind="task",
        size=size,
        status="done",
        cost_usd=None if cost is None else Decimal(str(cost)),
        lane=lane,
        first_start_at=None,
        done_at=None,
        trouble_events=trouble,
        likely_lane=SONNET,
    )
    base.update(kw)
    return base


def costed_done(costs, lane=SONNET, size="S", start=1):
    return [row(start + i, lane, size, c) for i, c in enumerate(costs)]


# ------------------------------------------------------------------ committed
def test_committed_average_per_project():
    # Sonnet S cell: costs 0,0,0,10,10 -> n = nc = 5 (not thin), mean 4, size mean 4, so the blend stays 4.
    done = costed_done([0, 0, 0, 10, 10])
    rates = f.rate_table(done, lanes=FIN)
    open_rows = [
        row(101, status="queued", project="a"),
        row(102, status="queued", project="a"),
        row(103, status="queued", project="b"),
        row(104, status="queued", project="b", lane=None, likely_lane=QWEN),  # local: $0
    ]
    res = f.committed(open_rows, rates, done, lanes=FIN)
    assert res.projects["a"].average == pytest.approx(8)  # 2 rows x 4
    assert res.projects["a"].rows == 2
    assert res.projects["b"].average == pytest.approx(4)  # 4 + 0
    assert res.projects["b"].rows == 2
    assert res.total_avg == pytest.approx(12)
    assert res.total.rows == 4
    assert res.note == "percentiles of a total are not sums of percentiles"


def test_committed_total_percentile_is_not_the_sum():
    # One row per project, each drawing from [0, 0, 0, 10, 10]: P(10) = 0.4, so each project's P50 is 0.
    # Together: 0 w.p. .36, 10 w.p. .48, 20 w.p. .16, so the total P50 is 10 (not 0 + 0) and P90 is 20.
    done = costed_done([0, 0, 0, 10, 10])
    rates = f.rate_table(done, lanes=FIN)
    open_rows = [row(101, status="queued", project="a"), row(102, status="queued", project="b")]
    res = f.committed(open_rows, rates, done, lanes=FIN)
    assert res.projects["a"].p50 == 0
    assert res.projects["b"].p50 == 0
    assert res.projects["a"].p90 == 10
    assert res.total.p50 == 10
    assert res.total.p90 == 20


def test_committed_thin_cell_draws_from_size_pool_and_deterministic():
    # Opus S has 1 row (nc < 5), so a likely-Opus row draws from the Claude Code S costs: 2 and 4 -> 2 and 4 only.
    done = [row(1, OPUS, "S", 2), row(2, SONNET, "S", 4)]
    rates = f.rate_table(done, lanes=FIN)
    open_rows = [row(101, status="queued", likely_lane=OPUS)]
    a = f.committed(open_rows, rates, done, lanes=FIN)
    b = f.committed(open_rows, rates, done, lanes=FIN)
    assert a == b
    assert a.total.p50 in (2, 4) and a.total.p90 in (2, 4)
    assert a.total.p90 == 4


def test_committed_row_without_cost_source_adds_its_average():
    # No done rows at all: no samples; the average is 0 and the draws are 0.
    res = f.committed([row(101, status="queued")], f.rate_table([], lanes=FIN), [], lanes=FIN)
    assert res.total.average == 0 and res.total.p50 == 0 and res.total.p90 == 0


# ------------------------------------------------------------------ survival
def timed(id, hours, lane=OPUS):
    return row(id, lane, first_start_at=T0, done_at=T0 + timedelta(hours=hours))


def test_survival_kaplan_meier_with_one_censored_row():
    now = T0 + timedelta(days=1)
    done = [timed(1, 1), timed(2, 2), timed(3, 4)]
    live = [row(9, OPUS, status="running", first_start_at=now - timedelta(hours=3))]  # censored at 3 h
    c = f.survival(done, live, now, lanes=FIN)[OPUS]
    # t=1: 4 at risk, 1 event -> 3/4. t=2: 3 at risk, 1 event -> 3/4 * 2/3 = 1/2.
    # t=4: the 3 h row is gone, 1 at risk, 1 event -> 0.
    assert [t for t, _ in c.points] == [0, 1, 2, 4]
    assert [s for _, s in c.points] == pytest.approx([1, 0.75, 0.5, 0])
    assert c.median == 2  # first share <= 50%
    assert c.p90 == 4  # first share <= 10%
    assert (c.n_done, c.n_censored) == (3, 1)


def test_survival_never_crossing_gives_none_and_queued_with_start_is_censored():
    now = T0 + timedelta(days=1)
    done = [timed(1, 1)]
    live = [
        row(8, OPUS, status="queued", first_start_at=now - timedelta(hours=2)),  # started once, censored
        row(7, OPUS, status="queued"),  # never started: not counted
        row(6, OPUS, status="hold", first_start_at=now - timedelta(hours=2)),  # not live: not counted
    ]
    c = f.survival(done, live, now, lanes=FIN)[OPUS]
    assert c.n_censored == 1
    # t=1: 2 at risk (the 2 h row is >= 1), 1 event -> 0.5, so the median is 1; the share never reaches 10%.
    assert c.median == 1 and c.p90 is None


def test_at_risk_only_rows_past_their_lane_p90():
    now = T0 + timedelta(days=1)
    done = [timed(i, i) for i in range(1, 6)]  # hours 1..5: shares .8 .6 .4 .2 0, so P90 = 5 h, median 3 h
    curves = f.survival(done, [], now, lanes=FIN)
    assert curves[OPUS].p90 == 5

    def live(id, hours, **kw):
        kw.setdefault("status", "running")
        kw.setdefault("lane", OPUS)
        return row(id, first_start_at=now - timedelta(hours=hours), **kw)

    rows = [
        live(1, 6),  # past P90
        live(2, 5),  # exactly P90: not past it
        live(3, 2),  # young
        live(4, 100, lane=SONNET),  # lane has no P90 yet
        live(5, 7, status="hold"),  # not running
        row(6, OPUS, status="queued"),  # never started
        live(7, 9),  # past P90, older: listed first
    ]
    got = f.at_risk(rows, curves, now, lanes=FIN)
    assert [a.id for a in got] == [7, 1]
    assert got[0].lane == OPUS and got[0].open_hours == pytest.approx(9) and got[0].lane_p90 == 5


# ------------------------------------------------------------------ quota windows
def hourly(values, start=T0):
    return [(start + timedelta(hours=i), v) for i, v in enumerate(values)]


def test_quota_windows_two_drops_make_three_windows():
    # Drops: 99.5 -> 5 (94.5 points) and 60 -> 10 (50 points). 20 -> 21 etc. are not drops.
    series = hourly([10, 50, 99.4, 100, 100, 99.5, 5, 30, 60, 10, 20])
    w = f.quota_windows(series)
    assert len(w) == 3
    assert [x.ended for x in w] == [True, True, False]
    assert w[0].peak == 100
    assert w[0].cap_hours == 3  # 100, 100, 99.5 count; 99.4 does not
    assert w[0].cap_from == series[3][0] and w[0].cap_to == series[5][0]
    assert w[0].end == series[6][0] == w[1].start  # an ended window ends at the drop reading
    assert w[1].peak == 60 and w[1].cap_hours == 0 and w[1].cap_from is None
    assert w[2].start == series[9][0] and w[2].peak == 20


def test_quota_windows_drop_of_exactly_20_is_not_a_reset():
    assert len(f.quota_windows(hourly([50, 30, 31]))) == 1


def test_quota_windows_current_start_is_passed_in():
    series = hourly([10, 50, 5, 30])
    start = T0 + timedelta(hours=2, minutes=-10)  # reset_at - 7 days
    cur = f.quota_windows(series, current_start=start)[-1]
    assert cur.start == start and cur.end == start + timedelta(days=7) and not cur.ended


# ------------------------------------------------------------------ daily increments
def test_daily_increments_ignore_the_reset_drop():
    # One reading at the start of each day (v - 5) and one at 23:00 (v); day ends: 10, 30, 60, | reset | 5, 15, 14.
    ends = [10, 30, 60, 5, 15, 14]
    series = []
    for d, v in enumerate(ends):
        day = T0 + timedelta(days=d)
        series += [(day, 0 if v < 10 else v - 5), (day + timedelta(hours=23), v)]
    wins = f.quota_windows(series)
    assert len(wins) == 2  # the reset between day 2 and day 3
    # +20, +30, (60 -> 5 reset: skipped), +10, (15 -> 14: not positive)
    assert f.daily_increments(series, wins) == [20, 30, 10]
    # `since` keeps only the later days: day 4 -> day 5 is negative, so only day 3 -> 4's +10 survives
    assert f.daily_increments(series, wins, since=T0 + timedelta(days=3)) == [10]


# ------------------------------------------------------------------ quota risk
def test_quota_risk_zero_increment_never_caps():
    q = f.quota_risk(50, T0, T0 + timedelta(days=3), [0, 0, 0])
    assert q.p_cap == 0 and q.median_cross_at is None
    assert (q.p10, q.p50, q.p90) == (50, 50, 50)
    assert q.burn_7d is None  # no positive increments


def test_quota_risk_constant_increment_crosses_by_hand():
    # 50 now, +30 a day for 3 days: 80, 110, 140. 100 is reached 20/30 of the way into day 2, i.e. 1 d 16 h from now.
    q = f.quota_risk(50, T0, T0 + timedelta(days=3), [30])
    assert q.p_cap == 100
    assert q.median_cross_at == T0 + timedelta(days=1, hours=16)
    assert (q.p10, q.p50, q.p90) == (140, 140, 140)
    assert q.burn_7d == 30


def test_quota_risk_prorates_the_last_day():
    # 2.5 days left: +30, +30, +15 -> 50 + 75 = 125
    q = f.quota_risk(50, T0, T0 + timedelta(days=2, hours=12), [30], burn_window=12.5)
    assert q.p50 == 125 and q.burn_window == 12.5


def test_quota_risk_mixed_increments_deterministic():
    # 3 days, each day +0 or +40: reaching 100 from 50 needs two or three +40s: P = 3/8 + 1/8... = 4/8 = 50%.
    args = (50, T0, T0 + timedelta(days=3), [0, 40])
    a, b = f.quota_risk(*args), f.quota_risk(*args)
    assert a == b
    assert 45 < a.p_cap < 55
    # extra +40s ~ Binomial(3, .5): P(0) = 1/8, P(<=1) = 1/2, P(<=2) = 7/8, so P10 = 50 + 0 and P90 = 50 + 3 x 40
    assert a.p10 == 50 and a.p90 == 170
    assert f.quota_risk(*args, sims=500).sims == 500


def test_quota_risk_burn_7d_is_mean_of_last_seven_positive_increments():
    inc = [99, 0, 1, 2, 3, 4, 5, 6, 7]  # positives: 99, 1..7; the last seven are 1..7 -> mean 4
    assert f.quota_risk(10, T0, T0 + timedelta(days=1), inc).burn_7d == 4


def test_burn_since():
    series = hourly([0, 12, 24, 48])  # hours 1..3: +36 points over 2 days
    assert f.burn_since(series, T0 + timedelta(hours=1)) == pytest.approx((48 - 12) / (2 / 24))


# ------------------------------------------------------------------ sizing check
def test_sizing_check_p90_nearest_rank_and_far_off():
    # S: costs 1..10, P90 = ceil(0.9 * 10) = 9th value = 9; only the $10 row is far off.
    rows = [row(i, OPUS, "S", i, first_start_at=T0, done_at=T0 + timedelta(hours=i)) for i in range(1, 11)]
    rows.append(row(50, OPUS, None, 99))  # no size: not in the row set
    rows.append(row(51, OPUS, "S"))  # no known cost (not Qwen/Gemini): counted in n, not n_costed
    rows.append(row(52, QWEN, "S"))  # Qwen with no cost counts as $0
    s = f.sizing_check(rows, lanes=FIN)["S"]
    assert (s.n, s.n_costed) == (12, 11)
    assert s.cost_p90 == 9  # costs 0,1..10 (11 values): ceil(9.9) = 10th = 9
    assert s.cost_avg == pytest.approx(55 / 11)
    assert s.far_off == (10,)
    assert s.hours_med == 5.5 and s.hours_p90 == 9  # hours 1..10
    assert f.sizing_check(rows, lanes=FIN)["L"].n == 0 and f.sizing_check(rows, lanes=FIN)["L"].cost_avg is None


def test_sizing_far_off_newest_first_at_most_eight():
    # 100 rows costing 1..100: P90 = 90th value = 90; 91..100 are above (10 rows); the newest 8 are listed.
    rows = [row(i, OPUS, "M", i, done_at=T0 + timedelta(hours=i)) for i in range(1, 101)]
    assert f.sizing_check(rows, lanes=FIN)["M"].far_off == tuple(range(100, 92, -1))
    assert f.sizing_check(rows, lanes=FIN)["M"].n_far == 10  # the count is whole; only the list stops at 8


# ------------------------------------------------------------------ practice change
def test_practice_change_one_denominator_and_drop():
    et = ZoneInfo("America/New_York")
    cut = datetime(2026, 12, 14, tzinfo=et)  # 05:00 UTC
    rows = [
        # before: 23:59 Eastern on Dec 13 is still before
        row(1, project="books", cost=4, done_at=cut - timedelta(minutes=1)),
        row(2, project="books", cost=4, done_at=cut - timedelta(days=1), trouble=1),
        row(3, project="books", done_at=cut - timedelta(days=2)),  # no recorded cost
        # after: midnight Eastern exactly is on the date
        row(4, project="books", cost=1, done_at=cut),
        row(5, project="books", cost=2, done_at=cut + timedelta(days=1)),
        row(6, project="books", done_at=cut + timedelta(days=2)),  # no recorded cost
        row(7, project="other", cost=100, done_at=cut + timedelta(days=1)),  # another project
    ]
    c = f.practice_change(rows, "books", date(2026, 12, 14), et)
    assert (c.before.rows, c.before.n_cost, c.before.dollars) == (3, 2, 8)
    assert c.before.per_row == 4  # 8 / 2, not 8 / 3
    assert c.before.first_pass == pytest.approx(200 / 3)  # row 2 had trouble
    assert (c.after.rows, c.after.n_cost, c.after.dollars) == (3, 2, 3)
    assert c.after.per_row == 1.5
    assert c.after.first_pass == 100
    assert c.drop_pct == pytest.approx(62.5)  # 100 * (1 - 1.5 / 4)


def test_practice_change_no_before_cost_gives_no_drop():
    et = ZoneInfo("America/New_York")
    only = [row(1, project="books", cost=1, done_at=T0 + timedelta(days=1))]
    c = f.practice_change(only, "books", date(2026, 12, 1), et)
    assert c.before.rows == 0 and c.before.per_row is None and c.drop_pct is None
