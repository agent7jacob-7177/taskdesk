"""Usage reader for the Finance > Usage view (task 1795).

Reads every metric in docs/USAGE.md through quota._get's cached _get
(60 s cache, settings prometheus_url).  Never raises: Prometheus down
= ok False.
"""
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from taskdesk import quota

STALE_MINUTES = 15
STALE_DELTA = timedelta(minutes=STALE_MINUTES)
# The GitHub Actions collector runs every 3 h, so its reading is stale only after 4 h.
ACTIONS_STALE_DELTA = timedelta(hours=4)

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
    body = quota._get("/api/v1/query", {"query": query}, fetch=fetch)
    return body["data"]["result"]


@dataclass(frozen=True)
class Window:
    label: str
    used_pct: float | None
    resets_at: datetime | None = None
    detail: str = ""


@dataclass(frozen=True)
class Allowance:
    key: str
    name: str
    windows: list[Window] = field(default_factory=list)
    read_at: datetime | None = None
    stale: bool = False
    note: str = ""


@dataclass(frozen=True)
class Usage:
    ok: bool
    allowances: list[Allowance]
    today: dict[str, int]
    read: datetime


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

    # --- Parse Actions ---
    minutes_used = float(actions_minutes_used_raw[0]["value"][1]) if actions_minutes_used_raw else None
    minutes_quota = float(actions_minutes_raw[0]["value"][1]) if actions_minutes_raw else None
    storage_used = float(actions_storage_raw[0]["value"][1]) if actions_storage_raw else None
    storage_quota = float(actions_storage_quota_raw[0]["value"][1]) if actions_storage_quota_raw else None
    hours_elapsed = float(actions_hours_elapsed_raw[0]["value"][1]) if actions_hours_elapsed_raw else None
    hours_total = float(actions_hours_total_raw[0]["value"][1]) if actions_hours_total_raw else None
    net_usd = float(actions_net_usd_raw[0]["value"][1]) if actions_net_usd_raw else 0.0
    actions_last_success = float(actions_last_success_raw[0]["value"][1]) if actions_last_success_raw else None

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

    # 3. GitHub Actions
    actions_windows = []
    if minutes_used is not None and minutes_quota is not None:
        pct_min = (minutes_used / minutes_quota) * 100
        detail_min = f"{int(minutes_used):,} of {int(minutes_quota):,} min"
        actions_windows.append(
            Window(label="Minutes", used_pct=pct_min, detail=detail_min)
        )
    if storage_used is not None and storage_quota is not None:
        pct_stor = (storage_used / storage_quota) * 100
        detail_stor = f"{storage_used:.2f} of {storage_quota:.2f} GB"
        actions_windows.append(
            Window(label="Storage", used_pct=pct_stor, detail=detail_stor)
        )

    # Actions note: month % gone and overage
    note_parts = []
    if hours_elapsed is not None and hours_total is not None and hours_total > 0:
        month_pct = round((hours_elapsed / hours_total) * 100)
        note_parts.append(f"month: {month_pct}% gone")
    if net_usd is not None:
        note_parts.append(f"overage ${net_usd:.2f}")
    actions_note = " · ".join(note_parts) if note_parts else ""

    # Actions read_at from last_success or scrape_ts
    actions_read_at = None
    if actions_last_success:
        actions_read_at = datetime.fromtimestamp(actions_last_success, UTC)
    elif scrape_ts:
        actions_read_at = datetime.fromtimestamp(scrape_ts, UTC)

    # Actions stale: no data or read older than ACTIONS_STALE_DELTA (4 h)
    actions_stale = False
    if minutes_used is None and storage_used is None:
        actions_stale = True
    elif actions_read_at and (now - actions_read_at) > ACTIONS_STALE_DELTA:
        actions_stale = True

    allowances.append(
        Allowance(
            key="actions",
            name="GitHub Actions (private repos)",
            windows=actions_windows,
            read_at=actions_read_at,
            stale=actions_stale,
            note=actions_note,
        )
    )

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


def history(now: datetime | None = None, fetch=None) -> dict[str, list[tuple[datetime, float]]]:
    """Return 7-day history: % used over the last 7 days per window.

    Returns dict keyed by series name, each value is list of (datetime, pct).
    Never raises: a failing series is left out; all failing -> {}.
    """
    now = now or datetime.now(UTC)
    start = int((now - timedelta(days=7)).timestamp())
    end = int(now.timestamp())

    _series: dict[str, list[tuple[datetime, float]]] = {}

    def _add(name: str, raw: list) -> None:
        """Parse a range response and add _series[name] only if non-empty."""
        pts: list[tuple[datetime, float]] = []
        for item in raw:
            if isinstance(item, dict):
                for ts_str in item.get("values", []):
                    ts = datetime.fromtimestamp(float(ts_str[0]), UTC)
                    pts.append((ts, float(ts_str[1])))
            elif isinstance(item, tuple):
                # Pre-computed: could be (float_ts, val) or (datetime, val)
                if isinstance(item[0], (int, float)):
                    pts.append((datetime.fromtimestamp(item[0], UTC), item[1]))
                else:
                    pts.append((item[0], item[1]))
        if pts:
            _series[name] = pts

    def _range(query: str, fetch=None) -> list[dict]:
        body = quota._get("/api/v1/query_range", {"query": query, "start": start, "end": end, "step": 900}, fetch=fetch)
        return body["data"]["result"]

    try:
        # Claude 5 h
        _add("Claude 5 h", _range('claude_max_utilization_percent{window="5h"}', fetch))
        # Claude weekly
        _add("Claude weekly", _range('claude_max_utilization_percent{window="7d"}', fetch))
        # Gemini weekly: remaining -> used = 100 - remaining
        raw_gem = _range('antigravity_allowance_remaining_percent{pool="gemini",window="weekly"}', fetch)
        _add("Gemini weekly", [(ts, 100.0 - val) for ts, val in _flatten(raw_gem)])
        # Claude/GPT weekly
        raw_cg = _range('antigravity_allowance_remaining_percent{pool="claude_gpt",window="weekly"}', fetch)
        _add("Claude/GPT weekly", [(ts, 100.0 - val) for ts, val in _flatten(raw_cg)])
        # Actions minutes %
        raw_used = _range("github_actions_private_quota_minutes_used", fetch)
        raw_quota = _range("github_actions_private_quota_minutes", fetch)
        used_map = {int(ts): float(val) for ts, val in _flatten(raw_used)}
        quota_val = float(_flatten(raw_quota)[0][1]) if _flatten(raw_quota) else None
        if quota_val and quota_val > 0:
            pts: list[tuple[datetime, float]] = []
            for ts in used_map:
                pts.append((datetime.fromtimestamp(ts, UTC), 100.0 * used_map[ts] / quota_val))
            _add("Actions minutes", pts)
    except Exception:  # noqa: BLE001, S110
        pass

    return _series


def _flatten(result: list[dict]) -> list[tuple[float, float]]:
    """Extract (timestamp, value) pairs from a range result."""
    out: list[tuple[float, float]] = []
    for item in result:
        for ts_str in item.get("values", []):
            out.append((float(ts_str[0]), float(ts_str[1])))
    return out
