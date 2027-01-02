"""Quota resets from Prometheus (task 1563; docs/CALENDAR.md "Quota resets"). Recorded-shape responses, no network."""
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

import pytest

from taskdesk import quota

NOW = datetime(2026, 12, 17, 16, 20, tzinfo=UTC)          # 11:20 Eastern
C5 = NOW + timedelta(hours=2)                              # Claude 5 h reset
C7 = datetime(2026, 12, 23, 1, 0, tzinfo=UTC)              # Claude weekly reset (Tue 20:00 Eastern)
G5 = NOW + timedelta(hours=30)                             # beyond 24 h: not shown
GW = datetime(2026, 12, 21, 22, 38, tzinfo=UTC)
PAST_OLD = datetime(2026, 12, 17, 11, 20, tzinfo=UTC)      # the 5 h window that ended this morning


def vec(*series):
    return {"status": "success", "data": {"resultType": "vector",
            "result": [{"metric": m, "value": [NOW.timestamp(), str(v)]} for m, v in series]}}


def mat(*series):
    return {"status": "success", "data": {"resultType": "matrix",
            "result": [{"metric": m, "values": [[t, str(v)] for t, v in vals]} for m, vals in series]}}


def ts(d):
    return d.timestamp()


INSTANT = {
    "claude_max_scrape_ok": vec(({}, 1)),
    "claude_max_resets_at_seconds": vec(({"window": "5h"}, ts(C5)), ({"window": "7d"}, ts(C7))),
    "claude_max_utilization_percent": vec(({"window": "5h"}, 21.2), ({"window": "7d"}, 32.9)),
    "antigravity_allowance_resets_at_seconds": vec(
        ({"pool": "gemini", "window": "five_hour"}, ts(G5)), ({"pool": "gemini", "window": "weekly"}, ts(GW))),
    "antigravity_allowance_remaining_percent": vec(
        ({"pool": "gemini", "window": "five_hour"}, 100), ({"pool": "gemini", "window": "weekly"}, 69)),
}
RANGE = {
    "claude_max_resets_at_seconds": mat(({"window": "5h"}, [
        (ts(NOW - timedelta(hours=8)), ts(PAST_OLD)), (ts(NOW - timedelta(hours=4)), ts(C5))])),
    "antigravity_allowance_resets_at_seconds": mat(),
}


class Fetch:
    def __init__(self, instant=None, rng=None, fail=()):
        self.instant, self.rng, self.fail, self.calls = instant or INSTANT, rng or RANGE, fail, []

    def __call__(self, url):
        u = urlparse(url)
        q = parse_qs(u.query)["query"][0]
        assert 'test=""' in q, q
        self.calls.append(u.path + " " + q)
        if any(q.startswith(f) for f in self.fail):
            raise OSError("connection refused")
        table = self.rng if u.path.endswith("query_range") else self.instant
        return table.get(q.split("{", 1)[0], vec())


@pytest.fixture(autouse=True)
def clear_cache():
    quota._cache.clear()
    quota._down.clear()
    yield
    quota._cache.clear()
    quota._down.clear()


def evs(res, provider=None):
    return [(e["provider"], e["window"], e["at"], e["used_pct"]) for e in res["events"]
            if provider is None or e["provider"] == provider]


def test_next_resets_weekly_projection_and_percentages():
    res = quota.quota_events(NOW - timedelta(days=1), NOW + timedelta(days=14), now=NOW, fetch=Fetch())
    assert res["stale"] is False
    claude = evs(res, "Claude Max")
    assert ("Claude Max", "5h", C5, 21.2) in claude                       # percent, not a fraction
    assert ("Claude Max", "weekly", C7, 32.9) in claude
    assert ("Claude Max", "weekly", C7 + timedelta(days=7), None) in claude  # projected, no % on repeats
    gem = evs(res, "Gemini (Antigravity)")
    assert ("Gemini (Antigravity)", "weekly", GW, 31.0) in gem            # used = 100 - remaining
    assert all(w != "5h" for _, w, _, _ in gem)                            # 30 h ahead: not known yet


def test_past_reset_at_old_value_and_range_filter():
    res = quota.quota_events(NOW - timedelta(days=1), NOW + timedelta(days=2), now=NOW, fetch=Fetch())
    assert ("Claude Max", "5h", PAST_OLD, None) in evs(res)
    res = quota.quota_events(NOW + timedelta(days=30), NOW + timedelta(days=31), now=NOW, fetch=Fetch())
    assert [e for e in res["events"] if e["window"] == "5h"] == []


def test_prometheus_down_is_stale_not_an_error():
    res = quota.quota_events(NOW, NOW + timedelta(days=7), now=NOW, fetch=Fetch(fail=("claude", "antigravity")))
    assert res == {"stale": True, "events": []}


def test_antigravity_failure_keeps_claude():
    res = quota.quota_events(NOW, NOW + timedelta(days=7), now=NOW, fetch=Fetch(fail=("antigravity",)))
    assert res["stale"] is True
    assert {p for p, *_ in evs(res)} == {"Claude Max"}


def test_claude_scrape_stale_drops_claude_only():
    inst = dict(INSTANT, claude_max_scrape_ok=vec(({}, 0)))
    res = quota.quota_events(NOW, NOW + timedelta(days=7), now=NOW, fetch=Fetch(instant=inst))
    assert res["stale"] is True
    assert {p for p, *_ in evs(res)} == {"Gemini (Antigravity)"}


def test_cache_reuses_answers_within_ttl():
    f = Fetch()
    quota.quota_events(NOW, NOW + timedelta(days=7), now=NOW, fetch=f)
    n = len(f.calls)
    quota.quota_events(NOW, NOW + timedelta(days=7), now=NOW, fetch=f)
    assert len(f.calls) == n


def test_events_sorted_by_time():
    res = quota.quota_events(NOW - timedelta(days=1), NOW + timedelta(days=21), now=NOW, fetch=Fetch())
    ats = [e["at"] for e in res["events"]]
    assert ats == sorted(ats)


def test_idle_window_slide_is_not_a_reset_and_duplicates_collapse():
    slide = [(ts(NOW - timedelta(minutes=m)), ts(NOW - timedelta(minutes=m)) + 5 * 3600) for m in (20, 15, 10)]
    rng = dict(RANGE, antigravity_allowance_resets_at_seconds=mat(
        ({"pool": "gemini", "window": "five_hour"}, slide)))
    inst = dict(INSTANT, claude_max_resets_at_seconds=vec(
        ({"window": "7d", "instance": "a"}, ts(C7)), ({"window": "7d", "instance": "b"}, ts(C7)),
        ({"window": "5h"}, ts(C5))))
    res = quota.quota_events(NOW - timedelta(days=1), NOW + timedelta(days=7), now=NOW,
                             fetch=Fetch(instant=inst, rng=rng))
    assert not [e for e in res["events"] if e["provider"].startswith("Gemini") and e["at"] < NOW]
    assert len([e for e in res["events"] if e["window"] == "weekly" and e["at"] == C7]) == 1


# ---- finance readings (task 1591) ----
H0 = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)


class FinFetch:
    def __init__(self, fail=(), error=False, series=None):
        self.fail, self.error, self.series = fail, error, series

    def __call__(self, url):
        u = urlparse(url)
        q = parse_qs(u.query)["query"][0]
        assert 'test=""' in q, q
        if self.error:
            return {"status": "error", "error": "boom"}
        if any(q.startswith(f) for f in self.fail):
            raise OSError("down")
        if u.path.endswith("query_range"):
            return self.series or mat(({"window": "7d", "host": "other"}, [(ts(H0), 1)]),
                                      ({"window": "7d", "host": "alpha"},
                                       [(ts(H0), 10), (ts(H0 + timedelta(hours=1)), 12.5)]))
        if q.startswith("claude_max_resets_at"):
            return vec(({"window": "7d"}, ts(C7)))
        if q.startswith("claude_max_utilization"):
            return vec(({"window": "7d", "host": "alpha"}, 12.5))
        if q.startswith("claude_max_scrape_ok"):
            return vec(({}, 1))
        if q.startswith("avg_over_time(ups_load_percent"):
            assert "[86400s]" in q
            return vec(({"ups": "a"}, 50), ({"ups": "b"}, 10))
        if q.startswith("ups_realpower_nominal_watts"):
            return vec(({"ups": "b"}, 1000), ({"ups": "a"}, 600))
        if q.startswith("sum by (host) (avg_over_time(nvidia"):
            return vec(({"host": "alpha"}, 180.5))
        return vec()


def test_quota_history_ok_picks_host():
    h = quota.quota_history(H0, H0 + timedelta(hours=1), fetch=FinFetch(), host="alpha")  # the setting quota_host
    assert h.stale is False
    assert h.series == [(H0, 10.0), (H0 + timedelta(hours=1), 12.5)]
    assert (h.resets_at, h.now_pct, h.scrape_ok) == (C7, 12.5, True)


def test_quota_history_first_series_without_host():
    f = FinFetch(series=mat(({"window": "7d"}, [(ts(H0), 3)])))
    assert quota.quota_history(H0, H0 + timedelta(hours=1), fetch=f).series == [(H0, 3.0)]


def test_quota_history_skips_test_series():
    real_pts = [(ts(H0), 10), (ts(H0 + timedelta(hours=1)), 25), (ts(H0 + timedelta(hours=2)), 42.5)]
    f = FinFetch(series=mat(
        ({"window": "7d", "host": "alpha", "test": "fire-1"}, [(ts(H0), 99)]),
        ({"window": "7d", "host": "alpha"}, real_pts),
    ))
    h = quota.quota_history(H0, H0 + timedelta(hours=2), fetch=f, host="alpha")
    assert len(h.series) == 3
    assert h.series[-1][1] == 42.5


def test_quota_history_scrape_not_ok_is_stale():
    f = FinFetch()
    inner = f.__call__
    f.__call__ = None
    h = quota.quota_history(H0, H0 + timedelta(hours=1),
                            fetch=lambda url: vec(({}, 0)) if "scrape_ok" in url else inner(url))
    assert h.stale is True and h.scrape_ok is False and h.series


@pytest.mark.parametrize("fetch", [FinFetch(error=True), FinFetch(fail=("claude",))])
def test_quota_history_failure_is_stale_and_empty(fetch):
    h = quota.quota_history(H0, H0 + timedelta(hours=1), fetch=fetch)
    assert h.stale is True and h.series == [] and h.resets_at is None and h.now_pct is None


def test_power_kwh_matches_ups_by_label():
    p = quota.power_kwh(H0, H0 + timedelta(days=1), fetch=FinFetch())
    assert p.stale is False
    assert p.watts_avg == {"a": 300.0, "b": 100.0}
    assert p.kwh == pytest.approx(400 * 24 / 1000)
    assert p.gpu_watts == {"alpha": 180.5}


@pytest.mark.parametrize("fetch", [FinFetch(error=True), FinFetch(fail=("avg", "ups", "sum"))])
def test_power_kwh_failure_is_stale_and_empty(fetch):
    p = quota.power_kwh(H0, H0 + timedelta(days=1), fetch=fetch)
    assert p.stale is True and p.kwh is None and p.watts_avg == {} and p.gpu_watts == {}


def test_power_kwh_gpu_failure_keeps_ups():
    p = quota.power_kwh(H0, H0 + timedelta(days=1), fetch=FinFetch(fail=("sum by (host) (avg_over_time(nvidia",)))
    assert p.stale is True and p.kwh == pytest.approx(9.6) and p.gpu_watts == {}


def test_answers_past_their_time_leave_the_cache(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(quota.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(quota, "_cache", {})
    for i in range(3):
        quota._get("/api/v1/query_range", {"query": "up", "end": i}, lambda url: {"status": "success"})
        clock[0] += quota.TTL_S
    assert len(quota._cache) == 1


# ---- a second Prometheus (task 3468) ----
class TwoCopies:
    """Two addresses; *down* maps an address to the error it raises."""

    def __init__(self, down=None):
        self.down, self.asked = down or {}, []

    def __call__(self, url):
        host = urlparse(url).netloc
        self.asked.append(host)
        if host in self.down:
            raise self.down[host]
        return {"status": "success", "from": host}


@pytest.fixture
def two(monkeypatch):
    monkeypatch.setenv("TASKDESK_PROMETHEUS_URL", "http://first:9090/")
    monkeypatch.setenv("TASKDESK_PROMETHEUS_FALLBACK_URL", "http://second:9090")
    clock = [1000.0]
    monkeypatch.setattr(quota.time, "monotonic", lambda: clock[0])
    return clock


def ask(fetch, n):
    return quota._get("/api/v1/query", {"query": f"m{n}"}, fetch)["from"]


def http_error(code):
    return HTTPError("http://x", code, "no", None, None)


def test_the_second_copy_is_not_asked_while_the_first_answers(two):
    f = TwoCopies()
    assert [ask(f, 1), ask(f, 2)] == ["first:9090"] * 2
    assert f.asked == ["first:9090"] * 2


@pytest.mark.parametrize("error", [ConnectionRefusedError(), TimeoutError(), URLError("no route"), http_error(503)])
def test_the_second_copy_answers_while_the_first_does_not(two, error):
    f = TwoCopies({"first:9090": error})
    assert [ask(f, n) for n in range(5)] == ["second:9090"] * 5
    assert f.asked.count("first:9090") == 1  # one wait, not one per query
    two[0] += quota.TTL_S
    f.down.clear()
    assert ask(f, 9) == "first:9090"  # back to the first once it answers


def test_a_refused_query_is_not_sent_to_the_second_copy(two):
    f = TwoCopies({"first:9090": http_error(400)})
    with pytest.raises(HTTPError):
        ask(f, 1)
    assert f.asked == ["first:9090"]


def test_both_copies_down_raises_and_either_may_come_back(two):
    f = TwoCopies({"first:9090": OSError("down"), "second:9090": OSError("down")})
    with pytest.raises(OSError, match="down"):
        ask(f, 1)
    del f.down["second:9090"]
    assert ask(f, 1) == "second:9090"


def test_without_a_second_address_the_error_reaches_the_caller(two, monkeypatch):
    monkeypatch.delenv("TASKDESK_PROMETHEUS_FALLBACK_URL")
    f = TwoCopies({"first:9090": OSError("down")})
    with pytest.raises(OSError, match="down"):
        ask(f, 1)
    assert f.asked == ["first:9090"]
