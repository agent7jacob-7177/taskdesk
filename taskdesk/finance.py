"""Finance rules, part 1 (task 1589): rate table, blending, ladder, routing, suggestions.

Pure functions over plain dict rows whose keys are the columns of the SQL view ``fin_task_facts`` (docs/FINANCE.md).
No database, no I/O, no randomness. The rules are ported from the private design archive (finance/build.py); where
docs/FINANCE.md differs, FINANCE.md wins. Lane, likely lane, main-agent work and the open/routable flags are read
from the rows and never recomputed here.

The lanes are the entity registry's Finance lanes (``entity_fin_lanes``, docs/ENTITIES.md b): every function that
needs them takes ``lanes`` (a ``Lanes``, built with ``lanes_of(registry)``).
"""

import math
import random
import re
import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Any

from taskdesk.registry import Registry

SIZES = ("XS", "S", "M", "L", "XL")
ROUTABLE_SIZES = ("XS", "S", "M", "L")  # XL is split into child tasks first, never routed
NO_OTHER = "Other"  # the catch-all lane's name when the registry has none (an empty registry)


@dataclass(frozen=True)
class Lanes:
    """The Finance lanes of the entity registry, sorted into the roles the rules use."""

    lanes: tuple[str, ...] = ()  # every lane but the catch-all, in sort order
    other: str = NO_OTHER  # the catch-all lane (is_other)
    zero: tuple[str, ...] = ()  # a row with no recorded cost counts as $0 (zero_cost)
    unmeasured: tuple[str, ...] = ()  # cost recorded on few rows (unmeasured)
    pool: tuple[str, ...] = ()  # the lanes whose cost blends thin cells: the pool of the ladder's top step
    ladder: tuple[str, ...] = ()  # the cheapest-first escalation ladder (ladder_step 1, 2, 3)
    slug: Mapping[str, str] = field(default_factory=dict)  # ladder lane -> its word in a lane:<word> label
    short: Mapping[str, str] = field(default_factory=dict)  # lane -> short label
    words: tuple[str, ...] = ()  # every lane's text words (a lane:<word> label names a lane)
    slot: Mapping[str, int] = field(default_factory=dict)  # lane -> colour slot 0..7
    owner: str = "The owner"  # who decides the plan (the owner's display name)
    main: str = "the main agent"  # who writes review prompts (Registry.main_name)
    names: Mapping[str, str] = field(default_factory=dict)  # lane -> its label
    quota_host: str | None = None  # the Prometheus host label the quota readings prefer (setting quota_host)

    @property
    def all(self) -> tuple[str, ...]:
        return (*self.lanes, self.other)

    def name(self, lane: str) -> str:
        """The lane's label, for text the reader sees; rows, filters and links keep the key."""
        return self.names.get(lane, lane)

    def rung(self, step: int) -> str:
        """The ladder's lane at *step* (0 = the cheapest, local; 1 = the middle, Sonnet; 2 = the top, Opus), or ''
        when the ladder is shorter."""
        return self.ladder[step] if step < len(self.ladder) else ""

    def steps(self, short: bool = False) -> tuple[str, str, str]:
        """What prose calls the ladder's local, middle and top steps: their labels, or their short labels."""
        words = ("Qwen", "Sonnet", "Opus") if short else ("Local Qwen", "Claude Code Sonnet", "Claude Code Opus")
        names = self.short if short else self.names
        return tuple(names.get(self.rung(i)) or word for i, word in enumerate(words))

    @property
    def quota(self) -> tuple[str, ...]:
        """The lanes that spend the subscription quota: the pool and the unmeasured (main-agent) lanes."""
        return (*self.pool, *self.unmeasured)


def lanes_of(reg: Registry) -> Lanes:
    """Lanes from ``Registry.fin_lanes`` (sort order kept), with the owner's and the main agent's names."""
    rows = sorted(reg.fin_lanes, key=lambda ln: (ln.sort, ln.key))
    other = next((ln.key for ln in rows if ln.is_other), NO_OTHER)
    steps = sorted((ln for ln in rows if ln.ladder_step is not None), key=lambda ln: ln.ladder_step)
    top_pool = steps[-1].pool if steps else None
    return Lanes(
        lanes=tuple(ln.key for ln in rows if not ln.is_other),
        other=other,
        zero=tuple(ln.key for ln in rows if ln.zero_cost),
        unmeasured=tuple(ln.key for ln in rows if ln.unmeasured),
        pool=tuple(ln.key for ln in rows if top_pool is not None and ln.pool == top_pool),
        ladder=tuple(ln.key for ln in steps),
        slug={ln.key: ln.text_words[-1] for ln in steps if ln.text_words},
        short={ln.key: ln.short for ln in rows},
        words=tuple(dict.fromkeys(w for ln in rows for w in ln.text_words)),
        slot={ln.key: ln.colour_slot for ln in rows},
        owner=reg.owner.display if reg.owner else "The owner",
        main=reg.main_name if reg.main else "the main agent",
        names={ln.key: ln.label for ln in rows},
        quota_host=reg.setting("quota_host"),
    )

K = 5  # thin below this many rows; blend weight Z = n / (n + K)
TARGET_MIN_N = 20
FIRST_PASS_FLOOR = 85
HIGH_N = 50
MEASURED_SHARE = 0.70
SEED = 1584  # every simulation builds random.Random(SEED), so the same inputs give the same numbers
CAP_PCT = 99.5  # a quota reading at or above this counts as capped
RESET_DROP = 20  # a drop of more than this many points between two readings ends a quota window

Row = Mapping[str, Any]
RateKey = tuple[str, str]

_CONF_RANK = {"high": 2, "medium": 1}
_KIND_RANK = {"route": 0, "tier": 1, "order": 2, "review": 3, "resize": 4}
_VERDICT = re.compile(r"^\s*VERDICT\s*:", re.IGNORECASE | re.MULTILINE)


# ------------------------------------------------------------------ types
@dataclass(frozen=True)
class Cell:
    """Lane x size over done rows. first_pass is a percentage; None when n = 0."""

    lane: str
    size: str
    n: int
    nc: int  # rows with a known cost
    nh: int  # rows with hours to done
    first_pass: float | None
    cost_mean: float | None
    cost_p90: float | None
    hours_med: float | None
    hours_p90: float | None
    costs: tuple[float, ...] = ()
    hours: tuple[float, ...] = ()


@dataclass(frozen=True)
class SizeStats:
    """One size over all done rows. cost_* is over the two Claude Code lanes, cost_*_all over every lane."""

    size: str
    n: int
    first_pass: float | None
    cost_mean: float | None
    hours_med: float | None
    hours_p90: float | None
    nc_all: int
    cost_mean_all: float | None
    cost_p90_all: float | None
    costs: tuple[float, ...] = ()
    hours: tuple[float, ...] = ()


@dataclass(frozen=True)
class Rate:
    """Blended rates of a cell. first_pass and cost are None when n = 0 (shown as "–"), and cost is None for a
    not-measured lane. first_pass_used / cost_used are what the ladder and routing compute with: the same values,
    except that n = 0 falls back to the size mean (Z = 0)."""

    lane: str
    size: str
    n: int
    nc: int
    thin: bool
    first_pass: float | None
    rework: float | None  # 100 - first_pass
    cost: float | None
    cost_thin: bool
    cost_p90: float | None
    hours_med: float | None
    hours_p90: float | None
    measured: bool
    measured_share: float | None
    first_pass_used: float | None = None
    cost_used: float | None = None


@dataclass(frozen=True)
class Rung:
    lane: str
    n: int
    first_pass: float | None
    cost: float | None
    thin: bool
    cost_thin: bool
    reached_by: float  # share of rows that get this far: product of (1 - first_pass) over earlier rungs
    done_here: float  # reached_by * first_pass: share finishing on this rung
    target_ok: bool  # n >= 20 and blended first-pass >= 85
    cost_used: float | None = None
    first_pass_used: float | None = None


@dataclass(frozen=True)
class Ladder:
    size: str
    rungs: tuple[Rung, ...]
    expected: float | None  # sum of reached_by * cost; None when a rung's cost is unknown


@dataclass(frozen=True)
class Suggestion:
    number: int
    key: str
    kind: str
    title: str
    text: str
    saving: float
    confidence: str
    rows: tuple[int, ...]
    apply: dict


# ------------------------------------------------------------------ helpers
def lane_of(row: Row, lanes: Lanes) -> str:
    """The row's lane, or the catch-all lane when the registry does not know it."""
    lane = row.get("lane")
    return lane if lane in lanes.lanes else lanes.other


def _num(x: Any) -> float | None:
    return None if x is None else float(x)


def row_cost(row: Row, lanes: Lanes) -> Decimal | None:
    """Recorded cost; $0 for a row with none on a zero_cost lane (local and Gemini); None (unknown) otherwise.

    Whether a not-measured lane shows a mean is a property of the cell (see rate_table), not of one row."""
    cost = row.get("cost_usd")
    if cost is not None:
        return Decimal(str(cost)) if not isinstance(cost, Decimal) else cost
    return Decimal(0) if row.get("lane") in lanes.zero else None


def _is_done(row: Row) -> bool:
    return row.get("kind", "task") == "task" and row.get("status", "done") == "done"


def _hours(row: Row) -> float | None:
    start, done = row.get("first_start_at"), row.get("done_at")
    if start is None or done is None or done <= start:
        return None
    return (done - start).total_seconds() / 3600


def _first_pass(rows: Sequence[Row]) -> float | None:
    if not rows:
        return None
    return 100 * sum(1 for r in rows if not r.get("trouble_events")) / len(rows)


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _median(xs: Sequence[float]) -> float | None:
    return statistics.median(xs) if xs else None


def _p90(xs: Sequence[float]) -> float | None:
    """Nearest rank."""
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(0.9 * len(s)) - 1))]


def _costs(rows: Iterable[Row], lanes: Lanes) -> list[float]:
    out = []
    for r in rows:
        c = row_cost(r, lanes)
        if c is not None:
            out.append(float(c))
    return out


# ------------------------------------------------------------------ cells, size stats, blending
def cells(done_rows: Iterable[Row], lanes: Lanes) -> dict[RateKey, Cell]:
    """Every (lane, size) cell, empty ones included, over done task rows."""
    groups: dict[RateKey, list[Row]] = defaultdict(list)
    for r in done_rows:
        if _is_done(r) and r.get("size") in SIZES:
            groups[lane_of(r, lanes), r["size"]].append(r)
    out = {}
    for lane in lanes.all:
        for size in SIZES:
            rs = groups.get((lane, size), [])
            cs = _costs(rs, lanes)
            hs = [h for h in map(_hours, rs) if h is not None]
            out[lane, size] = Cell(
                lane=lane,
                size=size,
                n=len(rs),
                nc=len(cs),
                nh=len(hs),
                first_pass=_first_pass(rs),
                cost_mean=_mean(cs),
                cost_p90=_p90(cs),
                hours_med=_median(hs),
                hours_p90=_p90(hs),
                costs=tuple(cs),
                hours=tuple(hs),
            )
    return out


def size_stats(done_rows: Iterable[Row], lanes: Lanes) -> dict[str, SizeStats]:
    rows = [r for r in done_rows if _is_done(r)]
    out = {}
    for size in SIZES:
        rs = [r for r in rows if r.get("size") == size]
        pool = _costs((r for r in rs if lane_of(r, lanes) in lanes.pool), lanes)
        every = _costs(rs, lanes)
        hs = [h for h in map(_hours, rs) if h is not None]
        out[size] = SizeStats(
            size=size,
            n=len(rs),
            first_pass=_first_pass(rs),
            cost_mean=_mean(pool),
            hours_med=_median(hs),
            hours_p90=_p90(hs),
            nc_all=len(every),
            cost_mean_all=_mean(every),
            cost_p90_all=_p90(every),
            costs=tuple(pool),
            hours=tuple(hs),
        )
    return out


def _shrink(own: float | None, n: int, prior: float | None) -> float | None:
    """Z * own + (1 - Z) * prior with Z = n / (n + K)."""
    if n == 0 or own is None:
        return prior
    if prior is None:
        return own
    z = n / (n + K)
    return z * own + (1 - z) * prior


def blend(cell: Cell, stats: SizeStats, lane: str | None = None, *, lanes: Lanes) -> Rate:
    """Rates of one cell, shrunk towards the size mean when thin. n = 0 shows None (the "–" cell)."""
    lane = lane or cell.lane
    n = cell.n
    fp = _shrink(cell.first_pass, n, stats.first_pass)
    hours = _shrink(cell.hours_med, cell.nh, stats.hours_med)
    if lane in lanes.zero:
        cost: float | None = cell.cost_mean or 0.0
        cost_thin = False
    else:
        cost = _shrink(cell.cost_mean, cell.nc, stats.cost_mean)
        cost_thin = cell.nc < K
    share = cell.nc / n if n else None
    measured = True
    cost_p90 = cell.cost_p90
    if lane in lanes.unmeasured:
        measured = share is not None and share >= MEASURED_SHARE
        if not measured:
            cost, cost_p90 = None, None
    used_cost = cost
    if lane in lanes.zero:
        used_cost = 0.0
    shown = n > 0
    return Rate(
        lane=lane,
        size=cell.size,
        n=n,
        nc=cell.nc,
        thin=n < K,
        first_pass=fp if shown else None,
        rework=(100 - fp) if shown and fp is not None else None,
        cost=cost if shown else None,
        cost_thin=cost_thin,
        cost_p90=cost_p90,
        hours_med=hours if shown else None,
        hours_p90=cell.hours_p90,
        measured=measured,
        measured_share=share,
        first_pass_used=fp,
        cost_used=used_cost,
    )


def rate_table(done_rows: Iterable[Row], lanes: Lanes) -> dict[RateKey, Rate]:
    rows = [r for r in done_rows if _is_done(r)]
    stats = size_stats(rows, lanes)
    return {key: blend(c, stats[key[1]], key[0], lanes=lanes) for key, c in cells(rows, lanes).items()}


# ------------------------------------------------------------------ ladder
def _rate(rates: Mapping[RateKey, Rate], lane: str, size: str) -> Rate | None:
    return rates.get((lane, size))


def target_ok(rate: Rate | None) -> bool:
    return bool(rate and rate.n >= TARGET_MIN_N and rate.first_pass is not None and rate.first_pass >= FIRST_PASS_FLOOR)


def ladder(size: str, rates: Mapping[RateKey, Rate], lanes: Lanes) -> Ladder:
    """The ladder's lanes cheapest first (local, then Sonnet, then Opus). Expected = sum of reached_by * cost."""
    rungs, reach, total, known = [], 1.0, 0.0, True
    for lane in lanes.ladder:
        rt = _rate(rates, lane, size)
        fp_used = rt.first_pass_used if rt else None
        cost_used = rt.cost_used if rt else None
        p = (fp_used or 0.0) / 100
        rungs.append(
            Rung(
                lane=lane,
                n=rt.n if rt else 0,
                first_pass=rt.first_pass if rt else None,
                cost=rt.cost if rt else None,
                thin=rt.thin if rt else True,
                cost_thin=rt.cost_thin if rt else True,
                reached_by=reach,
                done_here=reach * p,
                target_ok=target_ok(rt),
                cost_used=cost_used,
                first_pass_used=fp_used,
            )
        )
        if cost_used is None:
            known = False
        else:
            total += reach * cost_used
        reach *= 1 - p
    return Ladder(size=size, rungs=tuple(rungs), expected=total if known else None)


# ------------------------------------------------------------------ routing
def _lower(conf: str | None) -> str | None:
    return {"high": "medium", "medium": None}.get(conf or "")


def _path(size: str, rates: Mapping[RateKey, Rate], lanes: Lanes) -> dict | None:
    """The cheapest qualifying path for a size: the ladder's first lane first (with the ladder above it), or one
    lane."""
    lad = ladder(size, rates, lanes)
    first = lanes.ladder[0] if lanes.ladder else None
    qualifying = {r.lane: r for r in lad.rungs if r.target_ok and r.cost_used is not None}
    singles = sorted((r.cost_used, lane) for lane, r in qualifying.items() if lane != first)
    if first in qualifying and lad.expected is not None and (not singles or lad.expected <= singles[0][0]):
        return {"lane": first, "kind": "ladder", "name": f"{lanes.name(first)} first", "cost": lad.expected}
    if singles:
        cost, lane = singles[0]
        return {"lane": lane, "kind": "lane", "name": lanes.name(lane), "cost": cost}
    return None


def route(row: Row, rates: Mapping[RateKey, Rate], lanes: Lanes) -> dict | None:
    """Suggestion-ready dict for one routable row, or None.

    Keys: id, size, likely_lane, target (slug), target_lane, target_name, kind ('ladder' | 'lane'), cost,
    expected_likely, saving, confidence, likely_n, target_n, likely_first_pass, target_first_pass."""
    size, likely = row.get("size"), row.get("likely_lane")
    if size not in ROUTABLE_SIZES or row.get("main_work") or row.get("routable") is False:
        return None
    lrate = _rate(rates, likely, size)
    if lrate is None or lrate.cost_used is None or not lrate.measured and likely in lanes.unmeasured:
        return None
    path = _path(size, rates, lanes)
    if path is None:
        return None
    saving = lrate.cost_used - path["cost"]
    if saving <= 0:
        return None
    trate = rates[path["lane"], size]
    least = min(lrate.n, trate.n)
    conf = "high" if least >= HIGH_N else "medium" if least >= TARGET_MIN_N else None
    li = lanes.ladder.index(likely) if likely in lanes.ladder else None
    if conf and size in ("M", "L") and li is not None and lanes.ladder.index(path["lane"]) < li:
        conf = _lower(conf)  # selection bias: local lanes got the small, well-specified rows
    if conf is None:
        return None
    return {
        "id": row.get("id"),
        "size": size,
        "likely_lane": likely,
        "target": lanes.slug.get(path["lane"], path["lane"]),
        "target_lane": path["lane"],
        "target_name": path["name"],
        "kind": path["kind"],
        "cost": path["cost"],
        "expected_likely": lrate.cost_used,
        "saving": saving,
        "confidence": conf,
        "likely_n": lrate.n,
        "target_n": trate.n,
        "likely_first_pass": lrate.first_pass,
        "target_first_pass": trate.first_pass,
    }


# ------------------------------------------------------------------ suggestions
def _money(x: float) -> str:
    return f"${x:,.2f}"


def _ids(ids: Iterable[int]) -> str:
    return ", ".join(f"#{i}" for i in ids)


def _route_suggestions(routable: Sequence[Row], rates: Mapping[RateKey, Rate], lanes: Lanes) -> list[dict]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in sorted(routable, key=lambda r: r.get("id") or 0):
        r = route(row, rates, lanes)
        if r:
            groups[r["size"], r["target"]].append(r)
    out = []
    for (size, target), rs in groups.items():
        ids = tuple(r["id"] for r in rs)
        saving = sum(r["saving"] for r in rs)
        conf = min((r["confidence"] for r in rs), key=_CONF_RANK.__getitem__)
        first = rs[0]
        froms = [lanes.name(ln) for ln in sorted({r["likely_lane"] for r in rs})]
        name = first["target_name"]
        text = (
            f"{size} rows on {name} finish first time {first['target_first_pass']:.0f}% of the time "
            f"({first['target_n']} done rows). Expected cost per row {_money(first['cost'])} against "
            f"{_money(first['expected_likely'])} on {froms[0]}. Total expected saving {_money(saving)}. "
            "First-pass rates are not like for like: the lanes got different work."
        )
        out.append(
            dict(
                key=f"route-{size}-{target}",
                kind="route",
                title=f"Move {len(ids)} open {size} {'row' if len(ids) == 1 else 'rows'} from {' / '.join(froms)} to {name}",  # noqa: E501
                text=text,
                saving=saving,
                confidence=conf,
                rows=ids,
                apply={"action": "label", "rows": list(ids), "value": f"lane:{first['target']}"},
            )
        )
    return out


def _tier(quota: Mapping[str, Any], cash: Mapping[str, Any] | None, lanes: Lanes) -> dict:
    """quota keys read: windows, cap_windows (windows that ended / hit the cap), risk (% of paths reaching 100),
    extra_per_month (default 100). cash key read: total_month."""
    extra = quota.get("extra_per_month", 100)
    windows, capped, risk = quota.get("windows"), quota.get("cap_windows"), quota.get("risk")
    bits = []
    if windows:
        bits.append(f"The cap was hit in {capped or 0} of {windows} windows that ended.")
    if risk is not None:
        bits.append(f"The current window reaches 100% in {risk:.0f}% of simulations.")
    total = (cash or {}).get("total_month")
    on_top = f", {100 * extra / total:.0f}% on top of cash" if total else ""
    bits.append(f"Max 20x adds {_money(extra)} a month{on_top}.")
    hit = bool(windows and capped and capped / windows >= 0.5) or (risk is not None and risk >= 50)
    title = "Consider Max 20x: the cap is hit often" if hit else "Keep the plan: stay on Max 5x for now"
    bits.append(f"{lanes.owner} decides the plan; there is nothing to apply automatically.")
    return dict(
        key="tier-5x",
        kind="tier",
        title=title,
        text=" ".join(bits),
        saving=0.0,
        confidence="medium",
        rows=(),
        apply={"action": None, "rows": [], "value": None},
    )


def _expected_of(row: Row, rates: Mapping[RateKey, Rate]) -> float:
    rt = _rate(rates, row.get("likely_lane"), row.get("size"))
    return (rt.cost_used or 0.0) if rt else 0.0


def _order(routable: Sequence[Row], rates: Mapping[RateKey, Rate], quota: Mapping[str, Any]) -> dict | None:
    """quota keys read: headroom_usd (work that fits before the reset), committed_usd (average committed)."""
    if quota.get("headroom_usd") is None or quota.get("committed_usd") is None:
        return None
    per_project: dict[str, float] = defaultdict(float)
    ids: dict[str, list[int]] = defaultdict(list)
    for r in sorted(routable, key=lambda r: r.get("id") or 0):
        p = r.get("project") or "(none)"
        per_project[p] += _expected_of(r, rates)
        ids[p].append(r["id"])
    order = sorted(
        per_project, key=lambda p: (per_project[p], p)
    )  # cheapest project first: most finish before the reset
    rows = tuple(i for p in order for i in ids[p])
    head, committed = quota["headroom_usd"], quota["committed_usd"]
    fits = "fits" if committed <= head else "does not fit"
    text = (
        f"About {_money(head)} of work fits before the reset (estimate, main-agent use not metered) and "
        f"{_money(committed)} (average) is committed, so the committed work {fits}. Run the cheaper projects first: "
        + ", ".join(order)
        + "."
    )
    return dict(
        key="order-projects",
        kind="order",
        title="Order the projects against the quota left",
        text=text,
        saving=0.0,
        confidence="low",
        rows=rows,
        apply={"action": "priority", "rows": list(rows), "value": order},
    )


def _has_verdict(row: Row) -> bool:
    """fin_task_facts.has_verdict when the row carries it (the view never exposes result text), else the result."""
    if "has_verdict" in row:
        return bool(row["has_verdict"])
    return bool(_VERDICT.search(row.get("result") or ""))


def _review(done: Sequence[Row], lanes: Lanes) -> dict | None:
    miss = sorted(
        r["id"]
        for r in done
        if str(r.get("title") or "").startswith("Review ") and not _has_verdict(r)
    )
    if not miss:
        return None
    return dict(
        key="review-verdict",
        kind="review",
        title="Add a VERDICT line to every review",
        text=(
            f"{len(miss)} review {'row carries' if len(miss) == 1 else 'rows carry'} no VERDICT line, so "
            f"{'it' if len(miss) == 1 else 'they'} cannot be counted: {_ids(miss[:6])}. Nothing to apply "
            f"automatically: {lanes.main} writes the verdict line in the review prompt."
        ),
        saving=0.0,
        confidence="medium",
        rows=tuple(miss),
        apply={"action": None, "rows": [], "value": None},
    )


def _resize(done: Sequence[Row], lanes: Lanes) -> dict | None:
    stats = size_stats(done, lanes)
    far = []
    for r in done:
        p90 = stats[r["size"]].cost_p90_all if r.get("size") in SIZES else None
        c = row_cost(r, lanes)
        if p90 is not None and c is not None and float(c) > p90:
            far.append(r["id"])
    far.sort()
    if not far:
        return None
    return dict(
        key="resize",
        kind="resize",
        title="Re-size the rows that cost more than their size's P90",
        text=(
            f"{len(far)} done {'row' if len(far) == 1 else 'rows'} cost more than the P90 of their size: "
            f"{_ids(far[:6])}. Re-sizing keeps the rate table honest."
        ),
        saving=0.0,
        confidence="medium",
        rows=tuple(far),
        apply={"action": "size", "rows": far, "value": None},
    )


def suggestions(
    routable_rows: Iterable[Row],
    rates: Mapping[RateKey, Rate],
    quota: Mapping[str, Any] | None = None,
    cash: Mapping[str, Any] | None = None,
    done_rows: Iterable[Row] = (),
    *,
    lanes: Lanes,
) -> list[Suggestion]:
    """All suggestions, numbered by a fixed order (kind rank, then key). `done_rows` feeds the review and resize kinds
    (done rows are not routable, so they cannot come from `routable_rows`)."""
    routable = list(routable_rows)
    done = [r for r in done_rows if _is_done(r)]
    found = _route_suggestions(routable, rates, lanes)
    if quota:
        found.append(_tier(quota, cash, lanes))
        order = _order(routable, rates, quota)
        if order:
            found.append(order)
    for extra in (_review(done, lanes), _resize(done, lanes)):
        if extra:
            found.append(extra)
    found.sort(key=lambda d: (_KIND_RANK[d["kind"]], d["key"]))
    return [Suggestion(number=i, **d) for i, d in enumerate(found, 1)]


# ================================================================== part 2 (task 1590)
def _q(xs: Sequence[float], q: float) -> float | None:
    """Nearest rank at quantile q (0.5, 0.9, ...)."""
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


@dataclass(frozen=True)
class Commit:
    """Committed cost of a set of routable rows. average is the sum of expected costs; p50/p90 are over joint draws."""

    rows: int
    average: float
    p50: float | None
    p90: float | None


@dataclass(frozen=True)
class Committed:
    projects: dict[str, Commit]
    total: Commit  # all projects simulated together
    total_avg: float  # the plain sum of the project averages
    note: str = "percentiles of a total are not sums of percentiles"


def committed(
    routable_rows: Iterable[Row], rates: Mapping[RateKey, Rate], done_rows: Iterable[Row], draws: int = 1000, *,
    lanes: Lanes,
) -> Committed:
    """Per-project average = sum of rates[likely_lane, size].cost_used (0 for local, Gemini and not-measured lanes).

    P50/P90 come from `draws` joint draws (one Random(SEED), every row drawn in each draw, so projects and total share
    the draws). A row draws from its cell's known costs when nc >= 5 (and the lane is measured), else from the size's
    Claude Code costs; a row with no cost source adds its average. Local and Gemini rows draw $0."""
    rows = sorted(routable_rows, key=lambda r: (str(r.get("project")), r["id"]))
    done = [r for r in done_rows if _is_done(r)]
    cell_map, stats = cells(done, lanes), size_stats(done, lanes)
    plan = []  # per row: (project, average, samples or None)
    for r in rows:
        lane, size = r.get("likely_lane"), r.get("size")
        rate = rates.get((lane, size))
        avg = (rate.cost_used or 0.0) if rate else 0.0
        if lane in lanes.zero:
            samples: tuple[float, ...] = (0.0,)
        else:
            cell = cell_map.get((lane, size))
            if cell and cell.nc >= K and rate and rate.cost_used is not None:
                samples = cell.costs
            else:
                samples = stats[size].costs if size in stats else ()
        plan.append((r.get("project"), avg, samples or None))
    rng = random.Random(SEED)  # noqa: S311 (a seeded simulation, not security)
    per_proj: dict[str, list[float]] = defaultdict(list)
    totals: list[float] = []
    for _ in range(draws):
        sums: dict[str, float] = defaultdict(float)
        for proj, avg, samples in plan:
            sums[proj] += rng.choice(samples) if samples else avg
        for proj in {p for p, _a, _s in plan}:
            per_proj[proj].append(sums[proj])
        totals.append(sum(sums.values()))
    avgs: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for proj, avg, _s in plan:
        avgs[proj] += avg
        counts[proj] += 1
    projects = {
        p: Commit(rows=counts[p], average=avgs[p], p50=_q(per_proj[p], 0.5), p90=_q(per_proj[p], 0.9))
        for p in sorted(avgs, key=lambda k: -avgs[k])
    }
    total_avg = sum(avgs.values())
    total = Commit(rows=len(plan), average=total_avg, p50=_q(totals, 0.5), p90=_q(totals, 0.9))
    return Committed(projects=projects, total=total, total_avg=total_avg)


# ------------------------------------------------------------------ survival
@dataclass(frozen=True)
class Curve:
    """Kaplan-Meier share of rows still open after N hours. points start at (0, 1.0)."""

    lane: str
    points: tuple[tuple[float, float], ...]
    median: float | None  # hours where the share first drops to <= 50%
    p90: float | None  # hours where the share first drops to <= 10%
    n_done: int
    n_censored: int


@dataclass(frozen=True)
class AtRisk:
    id: int
    lane: str
    open_hours: float
    lane_p90: float


_EPS = 1e-9  # float slack when a share lands exactly on 50% or 10%
_STARTED_STATUS = ("running", "claimed", "queued")


def _open_age(row: Row, now: datetime) -> float | None:
    """Hours since the row started, for an open row that has (running, claimed, or queued with first_start_at)."""
    start = row.get("first_start_at")
    if start is None or row.get("status") not in _STARTED_STATUS:
        return None
    age = (now - start).total_seconds() / 3600
    return age if age >= 0 else None


def survival(done_rows: Iterable[Row], open_rows: Iterable[Row], now: datetime, lanes: Lanes) -> dict[str, Curve]:
    """Kaplan-Meier hours-to-done per lane. Done rows with a start are events; started open rows are censored at
    their age. At a tie an event counts before a censoring. Every lane has a curve (empty ones are just (0, 1.0))."""
    events: dict[str, list[float]] = defaultdict(list)
    censored: dict[str, list[float]] = defaultdict(list)
    for r in done_rows:
        h = _hours(r) if _is_done(r) else None
        if h is not None:
            events[lane_of(r, lanes)].append(h)
    for r in open_rows:
        if r.get("kind", "task") != "task":
            continue
        age = _open_age(r, now)
        if age is not None:
            censored[lane_of(r, lanes)].append(age)
    out = {}
    for lane in lanes.all:
        ev, ce = sorted(events[lane]), sorted(censored[lane])
        share, pts = 1.0, [(0.0, 1.0)]
        for t in sorted(set(ev)):
            at_risk_n = sum(1 for x in ev if x >= t) + sum(1 for x in ce if x >= t)
            share *= 1 - sum(1 for x in ev if x == t) / at_risk_n
            pts.append((t, share))
        out[lane] = Curve(
            lane=lane,
            points=tuple(pts),
            median=next((t for t, s in pts if s <= 0.5 + _EPS), None),
            p90=next((t for t, s in pts if s <= 0.1 + _EPS), None),
            n_done=len(ev),
            n_censored=len(ce),
        )
    return out


def at_risk(open_rows: Iterable[Row], curves: Mapping[str, Curve], now: datetime, lanes: Lanes) -> list[AtRisk]:
    """Started open rows older than their lane's P90, longest open first. Lanes with fewer than K timed done rows
    (or no P90 yet) are skipped, as in the reference."""
    out = []
    for r in open_rows:
        if r.get("kind", "task") != "task":
            continue
        age = _open_age(r, now)
        curve = curves.get(lane_of(r, lanes))
        if age is None or curve is None or curve.p90 is None or curve.n_done < K:
            continue
        if age > curve.p90:
            out.append(AtRisk(id=r["id"], lane=curve.lane, open_hours=age, lane_p90=curve.p90))
    out.sort(key=lambda a: (-a.open_hours, a.id))
    return out


# ------------------------------------------------------------------ quota
@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    peak: float
    cap_hours: int  # readings >= 99.5
    cap_from: datetime | None
    cap_to: datetime | None
    ended: bool


def quota_windows(series: Sequence[tuple[datetime, float]], current_start: datetime | None = None) -> list[Window]:
    """Split hourly (time, pct) readings into windows. A window ends at the first reading after a drop of more than
    20 points. The last window is the current one (ended=False); its start is `current_start` (reset_at - 7 days)
    when given, else its first reading, and its end is start + 7 days. Ended windows end at their drop reading."""
    if not series:
        return []
    spans, i0 = [], 0
    for i in range(1, len(series)):
        if series[i][1] < series[i - 1][1] - RESET_DROP:
            spans.append((i0, i))
            i0 = i
    spans.append((i0, len(series)))
    out = []
    for n, (a, b) in enumerate(spans):
        last = n == len(spans) - 1
        vs = series[a:b]
        capped = [t for t, v in vs if v >= CAP_PCT]
        start = current_start if last and current_start is not None else vs[0][0]
        end = start + timedelta(days=7) if last else series[b][0]
        out.append(
            Window(
                start=start,
                end=end,
                peak=max(v for _t, v in vs),
                cap_hours=len(capped),
                cap_from=capped[0] if capped else None,
                cap_to=capped[-1] if capped else None,
                ended=not last,
            )
        )
    return out


def daily_increments(
    series: Sequence[tuple[datetime, float]], windows: Sequence[Window], since: datetime | None = None
) -> list[float]:
    """Positive day-over-day changes in points, oldest first. Each day is its last reading (in the readings' own
    time zone, so pass Eastern times); a change counts only between two days inside the same window, so a reset
    drop never counts. `since` drops days before it (the caller passes now - 14 days)."""
    last_of_day: dict[tuple[int, date], float] = {}
    for t, v in series:
        if since is not None and t < since:
            continue
        w = next((i for i, win in enumerate(windows) if win.start <= t < win.end), None)
        if w is not None:
            last_of_day[w, t.date()] = v  # series is in time order, so the last write wins
    out, prev = [], None
    for w, day in sorted(last_of_day):
        v = last_of_day[w, day]
        if prev is not None and prev[0] == w and v - prev[1] > 0:
            out.append(v - prev[1])
        prev = (w, v)
    return out


def burn_since(series: Sequence[tuple[datetime, float]], start: datetime) -> float | None:
    """Points per day from the first reading at or after `start` to the last reading."""
    pts = [(t, v) for t, v in series if t >= start]
    if len(pts) < 2 or pts[-1][0] <= pts[0][0]:
        return None
    return (pts[-1][1] - pts[0][1]) / ((pts[-1][0] - pts[0][0]).total_seconds() / 86400)


@dataclass(frozen=True)
class QuotaRisk:
    p_cap: float  # % of paths reaching 100 before reset_at
    median_cross_at: datetime | None  # when the median path reaches 100
    p10: float  # use at the reset
    p50: float
    p90: float
    burn_window: float | None  # points a day since the window start (passed in, see burn_since)
    burn_7d: float | None  # mean of the last 7 positive daily increments (computed from `increments`)
    sims: int
    # (time, p10, p50, p90) of the paths' use at now, each day boundary and the reset (task 1594; additive)
    fan: tuple[tuple[datetime, float, float, float], ...] = ()


def quota_risk(
    now_pct: float,
    now: datetime,
    reset_at: datetime,
    increments: Sequence[float],
    sims: int = 4000,
    burn_window: float | None = None,
) -> QuotaRisk:
    """`sims` paths from now_pct to reset_at. Each remaining day adds an increment resampled from `increments`
    (points a day, last 14 days, oldest first); the last partial day is prorated. burn_window is passed in (use
    burn_since); burn_7d is computed from `increments`. The median path is the median of the paths' use at each day
    boundary, joined by straight lines. With no increments nothing is added."""
    pool = list(increments) or [0.0]
    days_left = max(0.0, (reset_at - now).total_seconds() / 86400)
    steps = [min(1.0, days_left - d) for d in range(math.ceil(days_left))]
    rng = random.Random(SEED)  # noqa: S311 (a seeded simulation, not security)
    paths = []
    for _ in range(sims):
        u, path = now_pct, [now_pct]
        for frac in steps:
            u += rng.choice(pool) * frac
            path.append(u)
        paths.append(path)
    ends = [p[-1] for p in paths]
    cross = None
    for k in range(1, len(steps) + 1):
        lo, hi = statistics.median(p[k - 1] for p in paths), statistics.median(p[k] for p in paths)
        if lo >= 100 and k == 1:
            cross = now
            break
        if hi >= 100 and lo < 100:
            span = sum(steps[: k - 1]) + steps[k - 1] * (100 - lo) / (hi - lo)
            cross = now + timedelta(days=span)
            break
    if cross is None and now_pct >= 100:
        cross = now
    fan, elapsed = [], 0.0
    for k in range(len(steps) + 1):
        col = [p[k] for p in paths]
        fan.append((now + timedelta(days=elapsed), _q(col, 0.1), _q(col, 0.5), _q(col, 0.9)))
        if k < len(steps):
            elapsed += steps[k]
    pos = [x for x in increments if x > 0]
    last7 = pos[-7:]
    return QuotaRisk(
        p_cap=100 * sum(1 for e in ends if e >= 100) / sims,
        median_cross_at=cross,
        p10=_q(ends, 0.1),
        p50=_q(ends, 0.5),
        p90=_q(ends, 0.9),
        burn_window=burn_window,
        burn_7d=sum(last7) / len(last7) if last7 else None,
        sims=sims,
        fan=tuple(fan),
    )


# ------------------------------------------------------------------ sizing check, practice change
@dataclass(frozen=True)
class Sizing:
    size: str
    n: int
    n_costed: int
    cost_avg: float | None
    cost_p90: float | None
    hours_med: float | None
    hours_p90: float | None
    far_off: tuple[int, ...]  # ids of done rows above the size's cost P90, newest first, at most 8
    n_far: int = 0  # how many done rows are above the cost P90 (far_off only lists the newest 8); task 1595 review


def sizing_check(done_rows: Iterable[Row], lanes: Lanes) -> dict[str, Sizing]:
    """Per size, over the rate table's row set (done task rows with a size), cost via row_cost."""
    rows = [r for r in done_rows if _is_done(r) and r.get("size") in SIZES]
    epoch = datetime.min.replace(tzinfo=UTC)
    out = {}
    for size in SIZES:
        rs = [r for r in rows if r["size"] == size]
        costed = [(r, float(c)) for r in rs if (c := row_cost(r, lanes)) is not None]
        cs = [c for _r, c in costed]
        hs = [h for h in map(_hours, rs) if h is not None]
        p90 = _p90(cs)
        far = [r for r, c in costed if p90 is not None and c > p90]
        far.sort(key=lambda r: (r.get("done_at") or epoch, r["id"]), reverse=True)
        out[size] = Sizing(
            size=size,
            n=len(rs),
            n_costed=len(cs),
            cost_avg=_mean(cs),
            cost_p90=p90,
            hours_med=_median(hs),
            hours_p90=_p90(hs),
            far_off=tuple(r["id"] for r in far[:8]),
            n_far=len(far),
        )
    return out


@dataclass(frozen=True)
class Side:
    rows: int
    n_cost: int  # rows with a recorded cost: the one denominator
    dollars: float
    per_row: float | None  # dollars per row with a cost
    first_pass: float | None  # % of all the side's rows without trouble


@dataclass(frozen=True)
class Change:
    project: str
    on: date
    before: Side
    after: Side
    drop_pct: float | None  # 100 * (1 - after / before) of per_row


def practice_change(done_rows: Iterable[Row], project: str, on: date, tz: tzinfo) -> Change:
    """Done rows of `project`, split by done_at at midnight of `on` in `tz` (before it / on or after it)."""
    cut = datetime(on.year, on.month, on.day, tzinfo=tz)
    rows = [r for r in done_rows if _is_done(r) and r.get("project") == project and r.get("done_at") is not None]

    def side(rs: list[Row]) -> Side:
        cs = [float(r["cost_usd"]) for r in rs if r.get("cost_usd") is not None]
        return Side(
            rows=len(rs),
            n_cost=len(cs),
            dollars=sum(cs),
            per_row=_mean(cs),
            first_pass=_first_pass(rs),
        )

    before = side([r for r in rows if r["done_at"] < cut])
    after = side([r for r in rows if r["done_at"] >= cut])
    drop = 100 * (1 - after.per_row / before.per_row) if before.per_row and after.per_row is not None else None
    return Change(project=project, on=on, before=before, after=after, drop_pct=drop)
