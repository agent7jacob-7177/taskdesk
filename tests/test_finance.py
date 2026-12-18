"""Pure-function tests for taskdesk/finance.py part 1 (task 1589). Numbers are worked out by hand in comments."""

import random
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from registry_example import FIN

from taskdesk import finance as f

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def row(id=1, lane="Claude Code Opus", size="S", cost=None, trouble=0, **kw):
    base = dict(
        id=id,
        project="p",
        kind="task",
        size=size,
        assignee="x",
        worker=None,
        status="done",
        labels=[],
        cost_usd=None if cost is None else Decimal(str(cost)),
        cost_source=None,
        lane=lane,
        first_start_at=None,
        done_at=None,
        trouble_events=trouble,
        likely_lane="Claude Code Sonnet",
        main_work=False,
        is_open=False,
        routable=False,
        title=f"row {id}",
        due_at=None,
    )
    base.update(kw)
    return base


def rate(lane, size, n, fp, cost, **kw):
    """A Rate built by hand (what blend gives for a well-filled cell)."""
    return f.Rate(
        lane=lane,
        size=size,
        n=n,
        nc=n,
        thin=n < 5,
        first_pass=fp,
        rework=100 - fp,
        cost=cost,
        cost_thin=False,
        cost_p90=cost,
        hours_med=1.0,
        hours_p90=2.0,
        measured=True,
        measured_share=1.0,
        first_pass_used=fp,
        cost_used=cost,
        **kw,
    )


def rates3(size, local, sonnet, opus):
    """Each argument is (n, first_pass, cost)."""
    return {(lane, size): rate(lane, size, *vals) for lane, vals in zip(FIN.ladder, (local, sonnet, opus), strict=True)}


# ------------------------------------------------------------------ row_cost
def test_row_cost_local_without_cost_is_zero():
    assert f.row_cost(row(lane="Local Qwen"), lanes=FIN) == Decimal(0)
    assert f.row_cost(row(lane="Gemini (Antigravity)"), lanes=FIN) == Decimal(0)


def test_row_cost_opus_without_cost_is_unknown():
    assert f.row_cost(row(lane="Claude Code Opus"), lanes=FIN) is None
    assert f.row_cost(row(lane="Other / unattributed"), lanes=FIN) is None


def test_row_cost_recorded_cost_wins():
    assert f.row_cost(row(lane="Local Qwen", cost="0.5"), lanes=FIN) == Decimal("0.5")
    assert f.row_cost(row(lane="Claude Code Opus", cost="1.25"), lanes=FIN) == Decimal("1.25")


def test_unmeasured_lane_follows_measured_share():
    # 10 alpha main S rows. 6 costed = 60% < 70%: not measured, no dollars. 7 costed = 70%: measured, mean shown.
    def table(costed):
        rows = [row(i, lane="alpha main (Opus)", cost=2 if i <= costed else None) for i in range(1, 11)]
        return f.rate_table(rows, lanes=FIN)["alpha main (Opus)", "S"]

    low, ok = table(6), table(7)
    assert (low.measured, low.measured_share, low.cost, low.cost_p90) == (False, 0.6, None, None)
    assert (ok.measured, ok.measured_share, ok.cost) == (
        True,
        0.7,
        2.0,
    )  # 7 rows at $2: mean 2, Z = 7/12 on a missing pool


def test_unmeasured_never_enters_savings():
    rates = f.rate_table([row(i, lane="alpha main (Opus)", cost=None) for i in range(1, 30)], lanes=FIN)
    r = row(1, likely_lane="alpha main (Opus)", routable=True)
    assert f.route(r, rates, lanes=FIN) is None


# ------------------------------------------------------------------ cells and blending
def test_cells_basic_numbers():
    # Local Qwen S: 4 done rows, 1 with trouble -> first-pass 75. Costs unrecorded -> $0 each, nc = 4.
    # Hours: 2 rows with start/done 1 h and 3 h apart; one done<=start (ignored); one no times.
    rows = [row(1, "Local Qwen", trouble=1), row(2, "Local Qwen"), row(3, "Local Qwen"), row(4, "Local Qwen")]
    rows[1].update(first_start_at=T0, done_at=T0 + timedelta(hours=1))
    rows[2].update(first_start_at=T0, done_at=T0 + timedelta(hours=3))
    rows[3].update(first_start_at=T0, done_at=T0)
    c = f.cells(rows, lanes=FIN)["Local Qwen", "S"]
    assert (c.n, c.nc, c.nh, c.first_pass) == (4, 4, 2, 75.0)
    assert (c.cost_mean, c.cost_p90, c.hours_med, c.hours_p90) == (
        0.0,
        0.0,
        2.0,
        3.0,
    )  # median of 1,3; nearest-rank P90 = 3


def test_cells_ignore_open_rows_and_other_kinds():
    rows = [row(1), row(2, status="queued"), row(3, kind="note"), row(4, size=None)]
    assert f.cells(rows, lanes=FIN)["Claude Code Opus", "S"].n == 1


def test_unknown_lane_goes_to_other():
    assert f.cells([row(1, lane="mystery")], lanes=FIN)[FIN.other, "S"].n == 1


def test_cost_p90_nearest_rank():
    # 10 costs 1..10: ceil(0.9*10) = 9th = 9. Mean 5.5.
    c = f.cells([row(i, cost=i) for i in range(1, 11)], lanes=FIN)["Claude Code Opus", "S"]
    assert (c.cost_p90, c.cost_mean) == (9.0, 5.5)


def _cell(n, fp, nc=None, cost=None, lane="Claude Code Opus"):
    return f.Cell(
        lane=lane,
        size="S",
        n=n,
        nc=n if nc is None else nc,
        nh=n,
        first_pass=fp,
        cost_mean=cost,
        cost_p90=cost,
        hours_med=1.0 if n else None,
        hours_p90=None,
    )


STATS = f.SizeStats(
    size="S",
    n=100,
    first_pass=90.0,
    cost_mean=2.0,
    hours_med=3.0,
    hours_p90=None,
    nc_all=100,
    cost_mean_all=2.0,
    cost_p90_all=5.0,
)


def test_blend_n0_is_none():
    r = f.blend(_cell(0, None, cost=None), STATS, "Claude Code Opus", lanes=FIN)
    assert (r.n, r.thin, r.first_pass, r.rework, r.cost, r.hours_med) == (0, True, None, None, None, None)
    assert (r.first_pass_used, r.cost_used) == (90.0, 2.0)  # routing falls back to the size mean (Z = 0)


def test_blend_n2():
    # Z = 2/7. first-pass 50 towards 90: 2/7*50 + 5/7*90 = 78.571. cost 4 towards 2: 2/7*4 + 5/7*2 = 2.571.
    r = f.blend(_cell(2, 50.0, cost=4.0), STATS, "Claude Code Opus", lanes=FIN)
    assert r.thin and r.cost_thin
    assert r.first_pass == pytest.approx(78.5714, abs=1e-3)
    assert r.cost == pytest.approx(2.5714, abs=1e-3)
    assert r.hours_med == pytest.approx(2 / 7 * 1 + 5 / 7 * 3)


def test_blend_n5_is_not_thin():
    # Z = 0.5. first-pass 100 towards 90 = 95; cost 4 towards 2 = 3.
    r = f.blend(_cell(5, 100.0, cost=4.0), STATS, "Claude Code Opus", lanes=FIN)
    assert not r.thin and not r.cost_thin
    assert (r.first_pass, r.cost) == (95.0, 3.0)


def test_blend_zero_lane_cost_is_zero_not_blended():
    r = f.blend(_cell(2, 100.0, cost=None, lane="Local Qwen"), STATS, "Local Qwen", lanes=FIN)
    assert r.cost == 0.0 and not r.cost_thin


def test_rework_is_100_minus_first_pass():
    r = f.blend(_cell(5, 100.0, cost=4.0), STATS, "Claude Code Opus", lanes=FIN)
    assert r.rework == 100 - r.first_pass == 5.0


def test_rate_table_covers_every_cell():
    t = f.rate_table([row(1)], lanes=FIN)
    assert len(t) == len(FIN.all) * len(f.SIZES)
    assert t["Local Qwen", "L"].first_pass is None


# ------------------------------------------------------------------ ladder
def test_ladder_reached_by_and_expected():
    # Local: fp 60, $0. Sonnet: fp 80, $1. Opus: fp 90, $4.
    # reached_by: 1, 1-.6 = .4, .4*.2 = .08. expected = 0 + .4*1 + .08*4 = 0.72.
    lad = f.ladder("S", rates3("S", (30, 60.0, 0.0), (30, 80.0, 1.0), (30, 90.0, 4.0)), lanes=FIN)
    assert [r.lane for r in lad.rungs] == list(FIN.ladder)
    assert [r.reached_by for r in lad.rungs] == pytest.approx([1.0, 0.4, 0.08])
    assert [r.done_here for r in lad.rungs] == pytest.approx([0.6, 0.32, 0.072])
    assert lad.expected == pytest.approx(0.72)


def test_ladder_expected_unknown_when_cost_unknown():
    rs = rates3("S", (30, 60.0, 0.0), (30, 80.0, 1.0), (30, 90.0, 4.0))
    rs["Claude Code Opus", "S"] = rate("Claude Code Opus", "S", 30, 90.0, None)
    assert f.ladder("S", rs, lanes=FIN).expected is None


@pytest.mark.parametrize(
    "n,fp,ok", [(19, 90.0, False), (20, 90.0, True), (20, 84.9, False), (20, 85.0, True), (50, 85.0, True)]
)
def test_target_ok_boundaries(n, fp, ok):
    lad = f.ladder("S", rates3("S", (n, fp, 0.0), (1, 50.0, 1.0), (1, 50.0, 1.0)), lanes=FIN)
    assert lad.rungs[0].target_ok is ok


# ------------------------------------------------------------------ route
def _r(**kw):
    kw.setdefault("routable", True)
    return row(1, size=kw.pop("size", "S"), is_open=True, status="queued", **kw)


# Local fp 90 $0; Sonnet fp 90 $1; Opus fp 95 $3. Ladder from Local: 0 + .1*1 + .1*.1*3 = 0.13.
def _rs(size="S", n=60, local_n=None):
    return rates3(size, (local_n or n, 90.0, 0.0), (n, 90.0, 1.0), (n, 95.0, 3.0))


def test_route_high_confidence_and_saving():
    out = f.route(_r(likely_lane="Claude Code Sonnet"), _rs(), lanes=FIN)
    assert out["target"] == "local" and out["kind"] == "ladder" and out["confidence"] == "high"
    assert out["saving"] == pytest.approx(1.0 - 0.13)  # expected(likely) 1.0 minus ladder 0.13
    assert out["expected_likely"] == 1.0


def test_route_medium_confidence_when_a_cell_is_below_50():
    # likely cell n = 30, target n = 60: min 30 -> medium.
    rs = _rs()
    rs["Claude Code Sonnet", "S"] = rate("Claude Code Sonnet", "S", 30, 90.0, 1.0)
    assert f.route(_r(likely_lane="Claude Code Sonnet"), rs, lanes=FIN)["confidence"] == "medium"


def test_route_none_when_a_cell_is_below_20():
    rs = _rs()
    rs["Claude Code Sonnet", "S"] = rate("Claude Code Sonnet", "S", 19, 90.0, 1.0)
    assert f.route(_r(likely_lane="Claude Code Sonnet"), rs, lanes=FIN) is None


def test_route_saving_zero_or_less_gives_none():
    # Likely lane is already Local: expected 0 vs ladder 0.13 -> negative.
    assert f.route(_r(likely_lane="Local Qwen"), _rs(), lanes=FIN) is None
    # Exactly zero: Local does not qualify, so the best path is single-lane Sonnet, the same $1 as the likely lane.
    rs = _rs()
    rs["Local Qwen", "S"] = rate("Local Qwen", "S", 5, 90.0, 0.0)  # n < 20: Local does not qualify
    assert f.route(_r(likely_lane="Claude Code Sonnet"), rs, lanes=FIN) is None


def test_route_m_down_step_lowers_confidence():
    # M row, Sonnet -> Local is down the ladder: high becomes medium.
    assert f.route(_r(size="M", likely_lane="Claude Code Sonnet"), _rs("M"), lanes=FIN)["confidence"] == "medium"
    # medium becomes none.
    assert f.route(_r(size="M", likely_lane="Claude Code Sonnet"), _rs("M", n=30), lanes=FIN) is None
    # an S row keeps its confidence.
    assert f.route(_r(size="S", likely_lane="Claude Code Sonnet"), _rs("S"), lanes=FIN)["confidence"] == "high"


def test_route_l_down_step_lowers_confidence():
    assert f.route(_r(size="L", likely_lane="Claude Code Opus"), _rs("L"), lanes=FIN)["confidence"] == "medium"


def test_route_main_work_never_routed():
    assert f.route(_r(likely_lane="Claude Code Opus", main_work=True), _rs(), lanes=FIN) is None
    assert f.route(_r(likely_lane="alpha main (Opus)"), _rs(), lanes=FIN) is None
    assert f.route(_r(likely_lane="Claude Code Opus", routable=False), _rs(), lanes=FIN) is None


def test_route_picks_single_lane_when_cheaper_than_ladder():
    # Local does not qualify (fp 70): Sonnet ($1, fp 90) and Opus ($3) qualify. Cheapest single lane = Sonnet.
    rs = rates3("S", (60, 70.0, 0.0), (60, 90.0, 1.0), (60, 95.0, 3.0))
    out = f.route(_r(likely_lane="Claude Code Opus"), rs, lanes=FIN)
    assert (out["kind"], out["target"], out["saving"]) == ("lane", "sonnet", 2.0)


# ------------------------------------------------------------------ suggestions
def _open_rows():
    return [
        row(5, size="S", likely_lane="Claude Code Sonnet", routable=True, project="a", status="queued"),
        row(3, size="S", likely_lane="Claude Code Sonnet", routable=True, project="b", status="queued"),
        row(4, size="S", likely_lane="Claude Code Opus", routable=True, project="a", status="queued"),
        row(7, size="M", likely_lane="Claude Code Opus", routable=True, project="b", status="queued"),
        row(8, size="M", likely_lane="Claude Code Opus", routable=False, main_work=True, status="queued"),
        row(9, size="S", likely_lane="Local Qwen", routable=True, status="queued"),
    ]


def _all_rates():
    return {**_rs("S"), **_rs("M")}


def _done_rows():
    rows = [row(100 + i, size="S", cost=i + 1) for i in range(10)]  # costs 1..10, P90 = 9: only the $10 row is above
    rows += [
        row(200, title="Review a thing", result="VERDICT: APPROVE"),
        row(201, title="Review b", result="looks fine"),
        row(202, title="Review c"),
        row(203, title="Reviewer notes", result="x"),
    ]
    return rows


QUOTA = dict(windows=4, cap_windows=1, risk=30.0, headroom_usd=50.0, committed_usd=80.0)


def _sug(rows=None, **kw):
    return f.suggestions(
        rows if rows is not None else _open_rows(),
        _all_rates(),
        QUOTA,
        {"total_month": 200},
        done_rows=_done_rows(),
        **kw, lanes=FIN)


def test_suggestions_numbering_and_keys():
    s = _sug()
    assert [(x.number, x.key) for x in s] == [
        (1, "route-M-local"),
        (2, "route-S-local"),
        (3, "tier-5x"),
        (4, "order-projects"),
        (5, "review-verdict"),
        (6, "resize"),
    ]
    assert [x.kind for x in s] == ["route", "route", "tier", "order", "review", "resize"]


def test_suggestions_stable_across_calls_and_shuffles():
    base = _sug()
    assert _sug() == base
    rows = _open_rows()
    for seed in range(5):
        random.Random(seed).shuffle(rows)  # noqa: S311
        assert _sug(rows) == base


def test_suggestions_apply_payloads():
    s = {x.key: x for x in _sug()}
    # S: rows 3, 4, 5 (9 is already Local, 8 is main work and not routable); label lane:local. M: only row 7.
    assert s["route-S-local"].apply == {"action": "label", "rows": [3, 4, 5], "value": "lane:local"}
    assert s["route-S-local"].rows == (3, 4, 5)
    assert s["route-M-local"].apply == {"action": "label", "rows": [7], "value": "lane:local"}
    assert s["route-M-local"].confidence == "medium"  # M down-step
    assert s["route-S-local"].confidence == "high"
    # S savings: row 3, 5 (Sonnet) 1.0 - .13 each; row 4 (Opus) 3.0 - .13.
    assert s["route-S-local"].saving == pytest.approx(0.87 * 2 + 2.87)
    assert s["resize"].apply == {"action": "size", "rows": [109], "value": None}
    assert s["review-verdict"].apply["action"] is None and s["review-verdict"].rows == (201, 202)
    assert s["tier-5x"].apply["action"] is None and "Alex" in s["tier-5x"].text
    assert s["order-projects"].apply["action"] == "priority"
    # project costs: a = row 5 ($1) + row 4 ($3) = 4, b = row 3 ($1) + row 7 ($3) = 4 (tie: by name);
    # row 9 is project 'p' on Local = 0.
    assert s["order-projects"].apply["value"] == ["p", "a", "b"]


def test_suggestions_without_quota_or_done_rows():
    s = f.suggestions(_open_rows(), _all_rates(), lanes=FIN)
    assert [x.key for x in s] == ["route-M-local", "route-S-local"]
    assert [x.number for x in s] == [1, 2]


def test_suggestions_frozen():
    with pytest.raises(FrozenInstanceError):
        _sug()[0].number = 9


def test_review_reads_has_verdict_flag_from_the_view():
    # fin_task_facts carries has_verdict instead of the result text; the flag wins over a missing result
    done = [
        row(300, title="Review x", has_verdict=True),
        row(301, title="Review y", has_verdict=False, result="VERDICT: APPROVE"),
    ]
    s = f.suggestions([], {}, done_rows=done, lanes=FIN)
    rev = [x for x in s if x.kind == "review"]
    assert len(rev) == 1 and rev[0].rows == (301,)
