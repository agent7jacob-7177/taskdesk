"""Subscription quota resets for the Calendar (task 1563; contract docs/CALENDAR.md, "Quota resets").

Reads Claude Max and Antigravity reset times and usage from Prometheus. Never raises: a provider whose data cannot
be read (Prometheus down, Claude scrape stale) gives no events and sets ``stale``.
"""
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from taskdesk.config import get_settings

TTL_S = 60
TIMEOUT_S = 2
WEEK = timedelta(days=7)
FIVE_H_AHEAD = timedelta(hours=24)  # later 5 h resets are not known yet

CLAUDE = "Claude Max"
PROVIDERS = {"gemini": "Gemini (Antigravity)", "claude_gpt": "Claude/GPT (Antigravity)"}
WINDOWS = {"5h": "5h", "five_hour": "5h", "7d": "weekly", "weekly": "weekly"}
NO_TEST = 'test=""'

_cache: dict[str, tuple[float, dict]] = {}
_down: dict[str, float] = {}  # Prometheus address: when it last did not answer


def no_test(selector: str) -> str:
    """Add test="" to a metric selector (bare name or metric{...}) so leftover alert-test series are excluded."""
    if selector.endswith("}"):
        return f"{selector[:-1]},{NO_TEST}}}"
    return f"{selector}{{{NO_TEST}}}"


def _read(url: str) -> dict:
    with urlopen(url, timeout=TIMEOUT_S) as resp:  # noqa: S310 - fixed LAN URL from settings
        return json.loads(resp.read())


def _ask(query: str, fetch) -> dict:
    """The answer of the first Prometheus that gives one: prometheus_url, then prometheus_fallback_url.

    An address that did not answer is asked last for TTL_S, so a page with many queries waits for it once. A refused
    query (4xx) is an answer: the second copy would refuse it too."""
    s = get_settings()
    bases = list(dict.fromkeys(u.rstrip("/") for u in (s.prometheus_url, s.prometheus_fallback_url) if u.strip()))
    now = time.monotonic()
    bases.sort(key=lambda b: b in _down and now - _down[b] < TTL_S)  # stable: the first stays first while it answers
    for i, base in enumerate(bases):
        try:
            body = (fetch or _read)(base + query)
        except OSError as e:  # refused, unreachable, timed out, or an HTTP error
            if isinstance(e, HTTPError) and e.code < 500:
                raise
            _down[base] = time.monotonic()
            if i == len(bases) - 1:
                raise
        else:
            _down.pop(base, None)
            return body
    raise ValueError("prometheus: no address set")


def _get(path: str, params: dict, fetch=None) -> dict:
    url = f"{path}?{urlencode(params)}"
    hit = _cache.get(url)
    if hit and time.monotonic() - hit[0] < TTL_S:
        return hit[1]
    body = _ask(url, fetch)
    if body.get("status") != "success":
        raise ValueError(f"prometheus: {body.get('error', 'bad response')}")
    now = time.monotonic()
    # A range query's address holds its times, so it is never asked again; kept, every page view would add to memory.
    for old in [u for u, (at, _) in list(_cache.items()) if now - at >= TTL_S]:
        _cache.pop(old, None)
    _cache[url] = (now, body)
    return body


def _series(name: str, fetch) -> list[tuple[str, str, float]]:
    """(provider, window, value) for every series of an instant metric."""
    out = []
    for r in _get("/api/v1/query", {"query": no_test(name)}, fetch)["data"]["result"]:
        m = r["metric"]
        provider = CLAUDE if name.startswith("claude_max") else PROVIDERS.get(m.get("pool", ""))
        window = WINDOWS.get(m.get("window", ""))
        if provider and window:
            out.append((provider, window, float(r["value"][1])))
    return out


def _past(name: str, start: datetime, now: datetime, fetch) -> list[tuple[str, str, datetime]]:
    """Resets in [start, now): where a series' resets_at value moved on, the reset was at the old value."""
    out = []
    params = {"query": no_test(name), "start": int(start.timestamp()), "end": int(now.timestamp()), "step": "300"}
    for r in _get("/api/v1/query_range", params, fetch)["data"]["result"]:
        m = r["metric"]
        provider = CLAUDE if name.startswith("claude_max") else PROVIDERS.get(m.get("pool", ""))
        window = WINDOWS.get(m.get("window", ""))
        if not (provider and window):
            continue
        prev = None
        for t, v in r["values"]:
            v = float(v)
            # a real reset: the old reset time had come by this sample. An idle window's reset time slides forward
            # ("now + 5 h") on every scrape, which is a change but not a reset.
            if prev is not None and v > prev and prev <= float(t):
                at = datetime.fromtimestamp(prev, UTC)
                if start <= at < now:
                    out.append((provider, window, at))
            prev = v
    return out


def _provider_events(resets, used, past, start, end, now):
    events = []
    for provider, window, at in past:
        events.append({"at": at, "provider": provider, "window": window, "used_pct": None})
    for provider, window, ts in resets:
        at = datetime.fromtimestamp(ts, UTC)
        pct = used.get((provider, window))
        if window == "5h":
            if now <= at <= now + FIVE_H_AHEAD and start <= at < end:
                events.append({"at": at, "provider": provider, "window": window, "used_pct": pct})
            continue
        first = True
        while at < end:  # weekly: the next reset as read, then every 7 days through the range
            if at >= start and at >= now:
                events.append({"at": at, "provider": provider, "window": window, "used_pct": pct if first else None})
            first = False
            at += WEEK
    return events


def quota_events(start: datetime, end: datetime, now: datetime | None = None, fetch=None) -> dict:
    """Quota resets in [start, end): ``{"stale": bool, "events": [{at, provider, window, used_pct}]}``."""
    now = now or datetime.now(UTC)
    events, stale = [], False

    try:  # Claude Max
        ok = [v for *_, v in _series_plain("claude_max_scrape_ok", fetch)]
        if ok and ok[0] == 0:
            raise ValueError("claude_max scrape stale")
        resets = _series("claude_max_resets_at_seconds", fetch)
        used = {(p, w): v for p, w, v in _series("claude_max_utilization_percent", fetch)}
        past = _past("claude_max_resets_at_seconds", start, now, fetch) if start < now else []
        events += _provider_events(resets, used, past, start, end, now)
    except Exception:  # noqa: BLE001 - any failure means "no data for this provider"
        stale = True

    try:  # Antigravity (both pools)
        resets = _series("antigravity_allowance_resets_at_seconds", fetch)
        used = {(p, w): round(100 - v, 1) for p, w, v in _series("antigravity_allowance_remaining_percent", fetch)}
        past = _past("antigravity_allowance_resets_at_seconds", start, now, fetch) if start < now else []
        events += _provider_events(resets, used, past, start, end, now)
    except Exception:  # noqa: BLE001
        stale = True

    # Prometheus keeps several series per metric (old label sets): keep one event per provider, window and minute
    seen, unique = set(), []
    for e in sorted(events, key=lambda e: (e["at"], e["provider"], e["window"], e["used_pct"] is None)):
        key = (e["provider"], e["window"], e["at"].replace(second=0, microsecond=0))
        if key not in seen:
            seen.add(key)
            unique.append(e)
    return {"stale": stale, "events": unique}


def _series_plain(name: str, fetch) -> list[tuple[dict, float]]:
    result = _get("/api/v1/query", {"query": no_test(name)}, fetch)["data"]["result"]
    return [(r["metric"], float(r["value"][1])) for r in result]


# ---- Finance readings (task 1591; docs/FINANCE.md "Quota windows", "Cash per month"). Additive: never raise. ----
@dataclass(frozen=True)
class QuotaHistory:
    series: list[tuple[datetime, float]] = field(default_factory=list)  # hourly 7d utilization, UTC
    resets_at: datetime | None = None
    now_pct: float | None = None
    scrape_ok: bool | None = None
    stale: bool = True


@dataclass(frozen=True)
class Power:
    kwh: float | None = None
    watts_avg: dict[str, float] = field(default_factory=dict)  # per UPS
    gpu_watts: dict[str, float] = field(default_factory=dict)  # per host, 7-day average
    stale: bool = True


def _pick(results: list[dict], host: str | None = None) -> dict | None:
    """The series labelled with *host* (the registry setting quota_host), else the first, skipping test series."""
    clean = [r for r in results if not r.get("metric", {}).get("test")]
    for r in clean:
        if host and r["metric"].get("host") == host:
            return r
    return clean[0] if clean else None


def quota_history(start: datetime, end: datetime, fetch=None, host: str | None = None) -> QuotaHistory:
    """Hourly 7-day Claude Max utilization over [start, end]; ``stale`` and empty data when Prometheus fails.
    *host*: the Prometheus host label to prefer when several hosts report (the registry setting quota_host)."""
    series, resets_at, now_pct, ok, stale = [], None, None, None, False
    try:
        params = {"query": no_test('claude_max_utilization_percent{window="7d"}'),
                  "start": int(start.timestamp()), "end": int(end.timestamp()), "step": "3600"}
        r = _pick(_get("/api/v1/query_range", params, fetch)["data"]["result"], host)
        if r:
            series = [(datetime.fromtimestamp(float(t), UTC), float(v)) for t, v in r["values"]]
    except Exception:  # noqa: BLE001
        stale = True
    for name, key in ((no_test('claude_max_resets_at_seconds{window="7d"}'), "resets"),
                      (no_test('claude_max_utilization_percent{window="7d"}'), "pct"),
                      (no_test("claude_max_scrape_ok"), "ok")):
        try:
            r = _pick(_get("/api/v1/query", {"query": name}, fetch)["data"]["result"], host)
            if r is None:
                continue
            v = float(r["value"][1])
            if key == "resets":
                resets_at = datetime.fromtimestamp(v, UTC)
            elif key == "pct":
                now_pct = v
            else:
                ok = v != 0
        except Exception:  # noqa: BLE001
            stale = True
    if ok is False:
        stale = True
    return QuotaHistory(series, resets_at, now_pct, ok, stale)


def power_kwh(start: datetime, end: datetime, fetch=None) -> Power:
    """kWh over [start, end): Σ UPS avg load % / 100 × nominal watts × hours. GPU draw is a 7-day average per host."""
    secs = max(int((end - start).total_seconds()), 1)
    hours = secs / 3600
    kwh, watts, gpu, stale = None, {}, {}, False
    try:
        at = int(end.timestamp())
        load_q = {"query": f"avg_over_time({no_test('ups_load_percent')}[{secs}s])", "time": at}
        load = {r["metric"].get("ups", ""): float(r["value"][1])
                for r in _get("/api/v1/query", load_q, fetch)["data"]["result"]}
        nominal = {r["metric"].get("ups", ""): float(r["value"][1]) for r in _get(
            "/api/v1/query", {"query": no_test("ups_realpower_nominal_watts"), "time": at}, fetch)["data"]["result"]}
        watts = {u: load[u] / 100 * nominal[u] for u in load if u in nominal}
        if watts:
            kwh = sum(watts.values()) * hours / 1000
        else:
            stale = True
    except Exception:  # noqa: BLE001
        stale = True
    try:
        # sum, not avg: a host with two GPUs draws both
        res = _get("/api/v1/query",
                   {"query": f"sum by (host) (avg_over_time({no_test('nvidia_smi_power_draw_watts')}[7d]))"},
                   fetch)["data"]["result"]
        gpu = {r["metric"].get("host", ""): float(r["value"][1]) for r in res}
    except Exception:  # noqa: BLE001
        stale = True
    return Power(kwh, watts, gpu, stale)
