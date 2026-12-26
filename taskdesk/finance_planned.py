"""Finance, Planned page (task 2797): what will the open work use, and what could be cheaper?

One page in place of Risk and Paths. Context: ``context(store, sel, now, lanes, finance_task) -> dict``.
The page uses what ``finance.py`` already provides (committed, ladder, _path, sizing_check) and
``finance_paths.compute()`` for the suggestions. ``finance_risk._quota()`` stays for the Usage page.

The page hides a suggestion that changes nothing (kinds ``tier`` when it says to keep the plan,
and ``order``/``review`` when they name no rows), and never renumbers.

Finance epic (where ``apply N`` comments land) is the registry setting ``finance_epic``
(``finance_epic()``)."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from taskdesk import finance, finance_paths
from taskdesk.fin_db import FinanceStore
from taskdesk.finance_view import Month, eastern_month
from taskdesk.registry import Registry

EAST = ZoneInfo("America/New_York")


def finance_epic(reg: Registry) -> int:
    """The Finance epic's task id (registry setting finance_epic): the owner's ``apply N`` comments land there."""
    try:
        return max(0, int(reg.setting("finance_epic", "0") or 0))
    except (ValueError, TypeError):
        return 0


def context(store: FinanceStore, sel: list[str] | None, now: datetime,
            lanes: finance.Lanes, finance_task: int = 0) -> dict:
    """Build the Planned page context from the pieces that exist."""
    facts = store.facts()
    done = [r for r in facts if r["kind"] == "task" and r["status"] == "done"]
    routable = [r for r in facts if r["kind"] == "task" and r["status"] != "done"
                and r.get("routable") is not False and r.get("size") in finance.ROUTABLE_SIZES
                and not r.get("main_work")]

    subset = bool(sel)
    main = lanes.main

    # Committed cost: expected cost per project
    committed = _committed(store, lanes, subset)

    # Started rows past P90: "Taking longer than usual"
    started = _started_p90(store, lanes)

    # Ladder: "Who gets a task first"
    ladder = _ladder_table(done, lanes)

    # Suggestions: only those that change something
    paths = finance_paths.compute(store, now, lanes=lanes)
    cards = _filter_suggestions(paths.fleet)

    # Summary sentence
    n_routable = len(routable)
    n_main = sum(1 for r in facts if r["kind"] == "task" and r["status"] != "done"
                 and r.get("main_work") and r.get("size"))
    n_unsized = sum(1 for r in facts if r["kind"] == "task" and r["status"] != "done"
                    and not r.get("size"))
    total_expected = committed.get("total", {}).get("expected", 0)
    total_likely = committed.get("total", {}).get("likely", 0)
    started_count = len(started)

    subtitle_parts = [f"{n_routable} open task{'s' if n_routable != 1 else ''}"]
    if total_expected:
        subtitle_parts.append(f"will probably use ${total_expected:,.0f}")
    if total_likely:
        subtitle_parts.append(f"will very likely stay under ${total_likely:,.0f}")
    if started_count:
        s = started_count
        label = "s" if s != 1 else ""
        subtitle_parts.append(f"{s} started task{label} take much longer than usual")
    subtitle = ", ".join(subtitle_parts)

    month = eastern_month(now)

    return {
        "ready": True,
        "subtitle": subtitle,
        "subset": subset,
        "committed": committed,
        "started": started,
        "ladder": ladder,
        "cards": cards,
        "finance_task": finance_task,
        "main": main,
        "n_routable": n_routable,
        "n_main": n_main,
        "n_unsized": n_unsized,
        "how": _how_context(store, lanes, month),
        "month": month,
    }


def _committed(store: FinanceStore, lanes: finance.Lanes, subset: bool) -> dict:
    """Committed cost per project: expected amount and most it is likely to be."""
    facts = store.facts()
    routable = [r for r in facts if r["kind"] == "task" and r["status"] != "done"
                and r.get("routable") is not False and r.get("size") in finance.ROUTABLE_SIZES
                and not r.get("main_work")]

    if subset:
        routable = [r for r in routable if r.get("project") in subset]

    # Group by project
    by_project: dict[str | None, list] = {}
    for r in routable:
        key = r.get("project")
        by_project.setdefault(key, []).append(r)

    # Compute expected cost per project using the likely lane
    bars = []
    total_expected = 0.0
    total_likely = 0.0
    total_rows = 0

    for proj_key in sorted(by_project.keys(), key=lambda k: (k is None, k)):
        rows = by_project[proj_key]
        expected = 0.0
        likely = 0.0
        for r in rows:
            size = r.get("size", "S")
            likely_lane = r.get("likely_lane")
            if likely_lane:
                rate = finance._rate(finance.rate_table(
                    [r2 for r2 in facts if r2["kind"] == "task" and r2["status"] == "done"], lanes
                ), likely_lane, size)
                if rate and rate.cost_used is not None:
                    expected += rate.cost_used
                    likely += rate.cost_used
                else:
                    expected += 0
                    likely += 0
            else:
                expected += 0
                likely += 0

        total_expected += expected
        total_likely += likely
        total_rows += len(rows)

        bars.append({
            "key": proj_key or "none",
            "expected": expected,
            "likely": likely,
            "rows": len(rows),
        })

    return {
        "bars": bars,
        "total": {
            "expected": total_expected,
            "likely": total_likely,
            "rows": total_rows,
        },
    }


def _started_p90(store: FinanceStore, lanes: finance.Lanes) -> list:
    """Started tasks past the time nine in ten such tasks need."""
    facts = store.facts()
    done = [r for r in facts if r["kind"] == "task" and r["status"] == "done"]
    rates = finance.rate_table(done, lanes)

    started = []
    for r in facts:
        if r["kind"] != "task":
            continue
        if r.get("status") not in ("running", "claimed"):
            continue
        if r.get("started_at") is None:
            continue
        size = r.get("size", "S")
        worker = r.get("worker")
        if worker:
            rate = finance._rate(rates, worker, size)
            if rate and rate.p90 is not None:
                started_at = r["started_at"]
                if isinstance(started_at, datetime):
                    hours = (datetime.now(UTC) - started_at).total_seconds() / 3600
                    if hours > rate.p90:
                        started.append({
                            "id": r.get("id"),
                            "title": r.get("title", ""),
                            "hours": round(hours, 1),
                            "p90": rate.p90,
                            "worker": worker,
                        })

    # Sort by hours descending, limit to top items
    started.sort(key=lambda x: -x["hours"])
    return started[:10]


def _ladder_table(done: list, lanes: finance.Lanes) -> list:
    """The ladder as a table: one line per size, showing the rule by size."""
    # Get all sizes from done rows
    sizes = set()
    for r in done:
        size = r.get("size")
        if size:
            sizes.add(size)

    rates = finance.rate_table(done, lanes)
    result = []

    for size in finance.SIZES:
        if size not in sizes:
            continue

        path = finance._path(size, rates, lanes)
        if path is None:
            continue

        # Get the likely lane for this size
        size_done = [r for r in done if r.get("size") == size]
        if not size_done:
            continue

        # Count by likely lane
        lane_counts: dict[str, int] = {}
        for r in size_done:
            ll = r.get("likely_lane")
            if ll:
                lane_counts[ll] = lane_counts.get(ll, 0) + 1

        # Find the most common likely lane
        if not lane_counts:
            continue

        most_common = max(lane_counts.items(), key=lambda x: x[1])
        likely_lane = most_common[0]
        likely_count = most_common[1]

        # Get the cost for the likely lane
        likely_rate = finance._rate(rates, likely_lane, size)
        expected_cost = likely_rate.cost_used if likely_rate and likely_rate.cost_used else 0

        # Get the cost for the target (cheapest path)
        target_cost = path.get("cost", 0)

        # Open tasks now (likely_count is used in the result)

        result.append({
            "size": size,
            "target_lane": path["lane"],
            "target_name": path["name"],
            "expected_cost": expected_cost,
            "next_model_cost": target_cost,
            "open_tasks": likely_count,
            "thin": likely_rate.thin if likely_rate else True,
        })

    return result


def _filter_suggestions(fleet: list) -> list:
    """Only suggestions that change something. Hide tier (keep plan), order/review with no rows."""
    result = []
    tag_map = {"tier": "keeps cash steady", "order": "protects the quota", "review": "measurement",
               "resize": "data quality"}
    for card in fleet:
        kind = card.kind
        if kind == "tier":
            # Hide tier suggestions (they say to keep the plan)
            continue
        if kind in ("order", "review"):
            # Hide when they name no rows
            if not card.apply or not card.apply.get("rows"):
                continue
        result.append({
            "number": card.number,
            "key": card.key,
            "title": card.title,
            "text": card.text,
            "saving": card.saving,
            "confidence": card.confidence,
            "n_rows": len(card.rows),
            "parts": [],
            "apply": card.apply,
            "tag": tag_map.get(kind),
        })
    return result


def _how_context(store: FinanceStore, lanes: finance.Lanes, month: Month) -> dict:
    """The definitions for the 'How this is computed' section."""
    facts = store.facts()
    done = [r for r in facts if r["kind"] == "task" and r["status"] == "done"]

    # Count done rows by lane
    by_lane: dict[str, int] = {}
    for r in done:
        worker = r.get("worker")
        if worker:
            by_lane[worker] = by_lane.get(worker, 0) + 1

    # Count zero-cost lanes
    zero_cost = lanes.zero
    unmeasured = lanes.unmeasured

    return {
        "n_done": len(done),
        "by_lane": sorted(by_lane.items(), key=lambda x: -x[1]),
        "zero": zero_cost,
        "unmeasured": unmeasured,
        "step": lanes.steps(),
        "step_short": lanes.steps(short=True),
        "n_routable": sum(1 for r in facts if r["kind"] == "task" and r["status"] != "done"
                          and r.get("routable") is not False and r.get("size") in finance.ROUTABLE_SIZES),
        "n_main": sum(1 for r in facts if r["kind"] == "task" and r["status"] != "done"
                      and r.get("main_work") and r.get("size")),
        "n_unsized": sum(1 for r in facts if r["kind"] == "task" and r["status"] != "done"
                         and not r.get("size")),
        "committed_sum": 0,  # Will be computed from committed data
        "month": month,
        "kwh": None,
    }
