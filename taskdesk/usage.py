"""Usage reader for the Finance > Usage view (task 1795).

Reads every metric in docs/USAGE.md through quota._get's cached _get
(60 s cache, settings prometheus_url).  Never raises: Prometheus down
= ok False.
"""
import math
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from taskdesk import quota
from taskdesk.config import get_settings

STALE_MINUTES = 15
STALE_DELTA = timedelta(minutes=STALE_MINUTES)
# The GitHub Actions collector runs every 3 h, so its reading is stale only after 4 h.
ACTIONS_STALE_DELTA = timedelta(hours=4)
# The Google Flow credits are read once a day (task 2910).
FLOW_STALE_DELTA = timedelta(days=2)
FLOW_MONTHLY = 1_000  # credits a month in the Google AI Pro plan; no metric carries the plan's figure
FLOW_NOT_EMPTY_PCT = 99.0  # the most that is shown as used while credits are left, so "Used up" means a real 0
# The ChatGPT exporter runs every 10 min and keeps the old numbers, with their old read time, when a reading fails.
CHATGPT_STALE_DELTA = timedelta(minutes=30)
API_CREDIT_STALE_DELTA = timedelta(hours=1)  # since the quota planner's last run

# Window label maps: metric label -> display label
_CLAUDE_WINDOW_LABELS = {"5h": "5 h", "7d": "Weekly"}
_AG_WINDOW_LABELS = {"five_hour": "5 h", "weekly": "Weekly"}


def _parse_metric(raw: dict) -> tuple[str, str, float, float]:
    """Return (provider, window, value, timestamp) from a raw metric row.

    For Claude Max series: provider="claude", window from label.
    For Antigravity series: provider from pool, window from label.
    Returns None values for provider/window when the metric doesn't match.
    """
    m = raw.get("metric", {})
    ts = float(raw["value"][0])
    val = float(raw["value"][1])
    name = m.get("__name__", "")

    if name.startswith("claude_max"):
        window = _CLAUDE_WINDOW_LABELS.get(m.get("window"))
        return ("claude", window, val, ts)

    if name.startswith("antigravity"):
        pool = m.get("pool", "")
        pool_map = {"gemini": "gemini", "claude_gpt": "claude_gpt"}
        provider = pool_map.get(pool) if pool else None
        window = _AG_WINDOW_LABELS.get(m.get("window")) if pool else None
        return (provider, window, val, ts)

    return (None, None, val, ts)


def _dedup(series: list[tuple[str, str, float, float]]) -> list[tuple[str, str, float, float]]:
    """Dedupe old label sets per (provider, window): keep the newest sample."""
    best: dict[tuple[str | None, str | None], tuple[str, str, float, float]] = {}
    for item in series:
        key = (item[0], item[1])
        if key in best:
            if item[3] > best[key][3]:
                best[key] = item
        else:
            best[key] = item
    return list(best.values())


def _get_raw(query: str, fetch=None) -> list[dict]:
    """Call _get for an instant query and return the raw result list."""
    body = quota._get("/api/v1/query", {"query": quota.no_test(query)}, fetch=fetch)
    return body["data"]["result"]


@dataclass(frozen=True)
class Window:
    label: str
    used_pct: float | None
    resets_at: datetime | None = None
    detail: str = ""
    left: str = ""  # the amount still free, where the allowance is counted in amounts; not in GET /api/usage


@dataclass(frozen=True)
class Allowance:
    key: str
    name: str
    windows: list[Window] = field(default_factory=list)
    read_at: datetime | None = None
    stale: bool = False
    note: str = ""
    account: str = ""  # GitHub account of an Actions card, when the exporter names it


@dataclass(frozen=True)
class Usage:
    ok: bool
    allowances: list[Allowance]
    today: dict[str, int]
    read: datetime


def _by_owner(raw: list[dict]) -> dict[str, float]:
    """{account: value} by the series' owner label. An exporter without the label gives {"": value}; once labelled
    series exist, a leftover series without the label is ignored."""
    out = {r["metric"].get("owner", ""): float(r["value"][1]) for r in raw}
    if len(out) > 1:
        out.pop("", None)
    return out


def _actions_cards(raws: dict[str, list[dict]], last_success_raw: list[dict], now: datetime) -> list[Allowance]:
    """One "GitHub Actions" card per account: every account has its own monthly quota."""
    by = {name: _by_owner(raw) for name, raw in raws.items()}
    read_at = datetime.fromtimestamp(float(last_success_raw[0]["value"][1]), UTC) if last_success_raw else None
    cards = []
    for owner in sorted(set(by["used"]) | set(by["gb"]), key=str.casefold) or [""]:
        v = {name: values.get(owner) for name, values in by.items()}
        windows = []
        if v["used"] is not None and v["quota"]:
            windows.append(Window(label="Minutes", used_pct=100 * v["used"] / v["quota"],
                                  detail=f"{int(v['used']):,} of {int(v['quota']):,} min",
                                  left=f"{max(0, int(v['quota']) - int(v['used'])):,} of {int(v['quota']):,} min"))
        if v["gb"] is not None and v["gb_quota"]:
            windows.append(Window(label="Storage", used_pct=100 * v["gb"] / v["gb_quota"],
                                  detail=f"{v['gb']:.2f} of {v['gb_quota']:.2f} GB",
                                  left=f"{max(0.0, v['gb_quota'] - v['gb']):.2f} of {v['gb_quota']:.2f} GB"))
        notes = []
        if v["elapsed"] is not None and v["total"]:
            notes.append(f"month: {round(100 * v['elapsed'] / v['total'])}% gone")
        notes.append(f"overage ${v['usd'] or 0:.2f}")
        cards.append(Allowance(
            key=f"actions:{owner}" if owner else "actions",
            name=f"GitHub Actions: {owner}" if owner else "GitHub Actions (private repos)",
            windows=windows, read_at=read_at,
            stale=not windows or (read_at is not None and now - read_at > ACTIONS_STALE_DELTA),
            note=" · ".join(notes), account=owner))
    return cards


def _single(raw: list[dict]) -> float | None:
    """The value of a metric that has one series; None when it is missing or not a number."""
    value = float(raw[0]["value"][1]) if raw else math.nan
    return value if math.isfinite(value) else None


def _flow_card(remaining_raw: list[dict], reset_raw: list[dict], read_raw: list[dict], now: datetime) -> Allowance:
    """Google Flow credits: one monthly window. Without a balance the card has no reading, which is not "used up".

    Old (stale) = read more than 2 days ago or at an unknown time, or the reset has passed since: the balance then
    belongs to the month before, and the next reset is not known until the exporter reads again.
    """
    remaining, reset, read = _single(remaining_raw), _single(reset_raw), _single(read_raw)
    reset_at = datetime.fromtimestamp(reset, UTC) if reset is not None else None
    over = reset_at is not None and reset_at <= now
    if over:
        reset_at = None
    if remaining is None:
        window, read_at = Window(label="Monthly", used_pct=None, resets_at=reset_at), None
    else:
        # Extra daily credits can lift the balance above the plan's figure: nothing is used then, never less.
        used_pct = round(100 * max(0.0, FLOW_MONTHLY - remaining) / FLOW_MONTHLY, 1)
        if remaining > 0:
            used_pct = min(used_pct, FLOW_NOT_EMPTY_PCT)
        left = f"{int(remaining):,}"
        amount = f"{left} credits" if remaining > FLOW_MONTHLY else f"{left} of {FLOW_MONTHLY:,} credits"
        window = Window(label="Monthly", used_pct=used_pct, resets_at=reset_at, detail=f"{amount} left", left=amount)
        read_at = datetime.fromtimestamp(read, UTC) if read is not None else None
    return Allowance(key="flow", name="Google Flow", windows=[window], read_at=read_at,
                     stale=over or read_at is None or now - read_at > FLOW_STALE_DELTA)


def _samples(name: str, fetch) -> list[tuple[dict, float, float]]:
    """(labels, value, timestamp) per series of an optional metric. A failing query or a bad sample is left out, so
    that it cannot take the other cards down."""
    try:
        raw = list(_get_raw(name, fetch))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in raw:
        try:
            sample = (dict(r["metric"]), float(r["value"][1]), float(r["value"][0]))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if math.isfinite(sample[1]):
            out.append(sample)
    return out


def _latest(samples: list[tuple[dict, float, float]]) -> float | None:
    """The value of the newest sample: old label sets can stay next to the current one."""
    return max(samples, key=lambda s: s[2])[1] if samples else None


def _when(value: float | None) -> datetime | None:
    try:
        return None if value is None else datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _ahead(value: float | None, now: datetime) -> datetime | None:
    """A reset time. One that has passed says nothing about the next one."""
    at = _when(value)
    return at if at is not None and at > now else None


def _chatgpt_card(now: datetime, fetch) -> Allowance | None:
    """ChatGPT plan: 5 h and weekly windows. None where there is no used series (an install without the plan)."""
    def by_window(name: str) -> dict[str, tuple[dict, float, float]]:
        return {s[0].get("window"): s for s in sorted(_samples(name, fetch), key=lambda s: s[2])}

    used = {w: s for w, s in by_window("chatgpt_used_percent").items() if w in _CLAUDE_WINDOW_LABELS}
    if not used:
        return None
    resets = by_window("chatgpt_resets_at_seconds")
    reads = _samples("chatgpt_read_at_seconds", fetch)
    read_at = _when(max((s[1] for s in reads), default=None))
    plan = max(used.values(), key=lambda s: s[2])[0].get("plan", "")
    windows = [Window(label=label, used_pct=used[w][1] if w in used else None,
                      resets_at=_ahead(resets[w][1], now) if w in resets else None)
               for w, label in _CLAUDE_WINDOW_LABELS.items()]
    return Allowance(key="chatgpt", name=f"ChatGPT {plan}".strip(), windows=windows, read_at=read_at,
                     stale=read_at is None or now - read_at > CHATGPT_STALE_DELTA)


def _api_credit_card(now: datetime, fetch) -> Allowance | None:
    """The Claude API credit of the month, as the quota planner reports it. "Closed" (agents may not spend it now) is
    a state, not a fault: it is said in the detail and gives no colour."""
    def latest(name: str) -> float | None:
        return _latest(_samples(f"quota_planner_api_credit_{name}", fetch))

    used, limit = latest("used_usd"), latest("limit_usd")
    if used is None or limit is None or limit <= 0:
        return None
    closed = " · closed for agents" if latest("closed") == 1 else ""
    runs = _samples("quota_planner_last_run_timestamp_seconds", fetch)
    read_at = _when(max((s[1] for s in runs), default=None))
    window = Window(label="Monthly", used_pct=100 * used / limit,
                    resets_at=_ahead(latest("cycle_end_seconds"), now),
                    detail=f"${used:,.2f} of ${limit:,.2f}{closed}",
                    left=f"${max(0.0, limit - used):,.2f} of ${limit:,.2f}{closed}")
    return Allowance(key="claude_api", name="Claude API credit", windows=[window], read_at=read_at,
                     stale=read_at is None or now - read_at > API_CREDIT_STALE_DELTA)


def usage(now: datetime | None = None, fetch=None) -> Usage:
    """Read all usage metrics and return a Usage dataclass.

    *now*: override the current time (for testing).
    *fetch*: test hook that returns a JSON body for any URL.

    Never raises.  Prometheus down -> ok=False, empty allowances.
    """
    now = now or datetime.now(UTC)

    # --- Read all metrics (never raises) ---
    try:
        claude_pct_raw = _get_raw("claude_max_utilization_percent", fetch)
        claude_resets_raw = _get_raw("claude_max_resets_at_seconds", fetch)
        scrape_ok_raw = _get_raw("claude_max_scrape_ok", fetch)
        scrape_ts_raw = _get_raw("claude_max_scrape_timestamp_seconds", fetch)
        ag_remaining_raw = _get_raw("antigravity_allowance_remaining_percent", fetch)
        ag_resets_raw = _get_raw("antigravity_allowance_resets_at_seconds", fetch)
        ag_read_raw = _get_raw("antigravity_allowance_read_at_seconds", fetch)
        signed_in_raw = _get_raw("antigravity_signed_in", fetch)
        runs_raw = _get_raw("antigravity_runs_today", fetch)
        fallbacks_raw = _get_raw("antigravity_fallbacks_today", fetch)
        tokens_raw = _get_raw("antigravity_tokens_today", fetch)
        actions_minutes_used_raw = _get_raw("github_actions_private_quota_minutes_used", fetch)
        actions_minutes_raw = _get_raw("github_actions_private_quota_minutes", fetch)
        actions_storage_raw = _get_raw("github_actions_private_storage_gb", fetch)
        actions_storage_quota_raw = _get_raw("github_actions_private_storage_quota_gb", fetch)
        actions_hours_elapsed_raw = _get_raw("github_actions_month_hours_elapsed", fetch)
        actions_hours_total_raw = _get_raw("github_actions_month_hours_total", fetch)
        actions_net_usd_raw = _get_raw("github_actions_net_usd", fetch)
        actions_last_success_raw = _get_raw("github_actions_usage_last_success_timestamp_seconds", fetch)
        flow_raw = [_get_raw(name, fetch) for name in (
            "flow_credits_remaining", "flow_credits_reset_timestamp_seconds", "flow_credits_read_at_seconds",
        )] if get_settings().flow_credits else None
    except Exception:  # noqa: BLE001 - Prometheus down
        return Usage(ok=False, allowances=[], today={"runs": 0, "fallbacks": 0, "tokens": 0}, read=now)

    # --- Parse Claude Max ---
    claude_pct = _dedup([_parse_metric(r) for r in claude_pct_raw])
    claude_resets = _dedup([_parse_metric(r) for r in claude_resets_raw])

    # Build lookup: (provider, window) -> (value, ts)
    pct_lookup: dict[tuple[str, str], tuple[float, float]] = {
        (item[0], item[1]): (item[2], item[3]) for item in claude_pct
    }
    reset_lookup: dict[str, tuple[float, float]] = {}
    for item in claude_resets:
        if item[1] is not None:  # has a window
            reset_lookup[item[1]] = (item[2], item[3])

    # scrape_ok and scrape_timestamp (single series)
    scrape_ok = False
    scrape_ts = 0.0
    for r in scrape_ok_raw:
        v = float(r["value"][1])
        if v == 1:
            scrape_ok = True
    for r in scrape_ts_raw:
        scrape_ts = float(r["value"][1])

    # --- Parse Antigravity ---
    ag_remaining = _dedup([_parse_metric(r) for r in ag_remaining_raw])
    ag_resets = _dedup([_parse_metric(r) for r in ag_resets_raw])

    # remaining -> used = 100 - remaining
    ag_used_lookup: dict[tuple[str, str], tuple[float, float]] = {
        (item[0], item[1]): (100 - item[2], item[3]) for item in ag_remaining
    }
    ag_reset_lookup: dict[tuple[str, str], tuple[float, float]] = {
        (item[0], item[1]): (item[2], item[3]) for item in ag_resets
    }

    # signed_in: all series must be 1
    signed_in = all(float(r["value"][1]) == 1 for r in signed_in_raw) if signed_in_raw else False

    # --- Parse today sums ---
    today_runs = sum(float(r["value"][1]) for r in runs_raw)
    today_fallbacks = sum(float(r["value"][1]) for r in fallbacks_raw)
    today_tokens = sum(float(r["value"][1]) for r in tokens_raw)

    # --- Build Allowances ---
    allowances = []

    # 1. Claude Max
    windows = []
    for w_label in ["5h", "7d"]:
        display = _CLAUDE_WINDOW_LABELS[w_label]
        pct_data = pct_lookup.get(("claude", display))
        reset_data = reset_lookup.get(display)
        used_pct = pct_data[0] if pct_data else None
        resets_at = datetime.fromtimestamp(reset_data[0], UTC) if reset_data else None
        windows.append(
            Window(label=display, used_pct=used_pct, resets_at=resets_at)
        )
    allowances.append(
        Allowance(
            key="claude",
            name="Claude Max",
            windows=windows,
            read_at=datetime.fromtimestamp(scrape_ts, UTC) if scrape_ts else None,
            stale=not scrape_ok,
        )
    )

    # ChatGPT and the Claude API credit, where this install has them
    allowances.extend(c for c in (_chatgpt_card(now, fetch), _api_credit_card(now, fetch)) if c is not None)

    # 2. Antigravity pools
    for pool_key, pool_name in [("gemini", "Antigravity Gemini"), ("claude_gpt", "Antigravity Claude/GPT")]:
        windows = []
        for w_label in ["five_hour", "weekly"]:
            display = _AG_WINDOW_LABELS[w_label]
            used_data = ag_used_lookup.get((pool_key, display))
            reset_data = ag_reset_lookup.get((pool_key, display))
            used_pct = used_data[0] if used_data else None
            resets_at = datetime.fromtimestamp(reset_data[0], UTC) if reset_data else None
            windows.append(
                Window(label=display, used_pct=used_pct, resets_at=resets_at)
            )
        allowances.append(
            Allowance(
                key=pool_key,
                name=pool_name,
                windows=windows,
                read_at=datetime.fromtimestamp(
                    float(ag_read_raw[0]["value"][1]), UTC
                ) if ag_read_raw else None,
                stale=not signed_in,
                note="signed out" if not signed_in else "",
            )
        )

    # 3. GitHub Actions, one card per account
    allowances.extend(_actions_cards({
        "used": actions_minutes_used_raw, "quota": actions_minutes_raw,
        "gb": actions_storage_raw, "gb_quota": actions_storage_quota_raw,
        "elapsed": actions_hours_elapsed_raw, "total": actions_hours_total_raw,
        "usd": actions_net_usd_raw,
    }, actions_last_success_raw, now))

    # 4. Google Flow credits, where the site switched them on
    if flow_raw is not None:
        allowances.append(_flow_card(*flow_raw, now))

    # --- Stale for Claude and Antigravity cards (read older than 15 min) ---
    for i, allowance in enumerate(allowances):
        if allowance.key in ("claude", "gemini", "claude_gpt"):
            if allowance.read_at is not None and (now - allowance.read_at) > STALE_DELTA:
                allowances[i] = replace(allowance, stale=True)

    return Usage(
        ok=True,
        allowances=allowances,
        today={"runs": int(today_runs), "fallbacks": int(today_fallbacks), "tokens": int(today_tokens)},
        read=now,
    )



HISTORY_SERIES = (  # (series name, PromQL giving % used)
    ("Claude 5 h", quota.no_test('claude_max_utilization_percent{window="5h"}')),
    ("Claude weekly", quota.no_test('claude_max_utilization_percent{window="7d"}')),
    ("Gemini weekly",
     f'100 - {quota.no_test("""antigravity_allowance_remaining_percent{pool="gemini",window="weekly"}""")}'),
    ("Claude/GPT weekly",
     f'100 - {quota.no_test("""antigravity_allowance_remaining_percent{pool="claude_gpt",window="weekly"}""")}'),
    ("Actions minutes",
     f"100 * {quota.no_test('github_actions_private_quota_minutes_used')}"
     f" / {quota.no_test('github_actions_private_quota_minutes')}"),
    ("Actions storage",
     f"100 * {quota.no_test('github_actions_private_storage_gb')}"
     f" / {quota.no_test('github_actions_private_storage_quota_gb')}"),
    # max(): one line across a change of plan, which starts a new series (label "plan")
    ("ChatGPT 5 h", f"max({quota.no_test('chatgpt_used_percent{window="5h"}')})"),
    ("ChatGPT weekly", f"max({quota.no_test('chatgpt_used_percent{window="7d"}')})"),
)


def history(now: datetime | None = None, fetch=None) -> dict[str, list[tuple[datetime, float]]]:
    """% used over the last 7 days per window, every 15 min (task 1797), in HISTORY_SERIES order.

    One range query per series. Never raises: a failing, malformed, or empty series is left out; all failing gives {}.
    When Prometheus still holds an old label set, the series with the most points wins.
    A series with an owner label (GitHub Actions) gives one line per account.
    """
    now = now or datetime.now(UTC)
    params = {"start": int((now - timedelta(days=7)).timestamp()), "end": int(now.timestamp()), "step": 900}
    out: dict[str, list[tuple[datetime, float]]] = {}
    for name, query in HISTORY_SERIES:
        try:
            result = quota._get("/api/v1/query_range", {"query": query, **params}, fetch)["data"]["result"]
            owners = {r.get("metric", {}).get("owner", "") for r in result}
            if len(owners) > 1:
                owners.discard("")  # left over from before the exporter named the account
            for owner in sorted(owners, key=str.casefold):
                same = [r for r in result if r.get("metric", {}).get("owner", "") == owner]
                best = max(same, key=lambda r: len(r.get("values", [])))
                pts = []
                for ts, v in best.get("values", []):
                    val = float(v)
                    if math.isfinite(val):
                        pts.append((datetime.fromtimestamp(float(ts), UTC), val))
                if pts:
                    label = name if not owner else (
                        f"Actions, {owner}" if name == "Actions minutes" else f"{name}, {owner}"
                    )
                    out[label] = pts
        except Exception:  # noqa: BLE001, S112 - one missing or broken series must not hide the others
            continue
    return out
