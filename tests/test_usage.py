"""Usage reader tests (task 1795). Recorded-shape responses, no network."""
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from taskdesk import quota, usage

NOW = datetime(2026, 12, 21, 13, 45, tzinfo=UTC)  # 10 min after fixture read time (13:35)
OLD_READ = NOW - timedelta(minutes=20)  # older than 15 min stale window


def _load_fixture(name: str) -> dict:
    """Load a JSON fixture file."""
    path = Path(__file__).parent / "fixtures" / "usage" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


INSTANT = _load_fixture("instant")


class Fetch:
    """Test fetch that returns fixture data and supports per-metric failure."""

    def __init__(self, fail_prefixes: tuple[str, ...] = ()):
        self.fail_prefixes = fail_prefixes
        self.calls: list[str] = []

    def __call__(self, url: str) -> dict:
        u = urlparse(url)
        q = parse_qs(u.query)
        query = q["query"][0] if "query" in q else ""
        assert 'test=""' in query, query
        name = query.split("{", 1)[0]
        self.calls.append(query)
        if any(name == f or name.startswith(f + "_") for f in self.fail_prefixes):
            raise OSError("connection refused")
        # Match query name to fixture
        for key in INSTANT:
            if name == key:
                return INSTANT[key]
        # Default empty response
        return {"status": "success", "data": {"resultType": "vector", "result": []}}


class PrometheusDownFetch:
    """Fetch that raises on any Prometheus query."""

    def __call__(self, url: str) -> dict:
        raise OSError("Prometheus unreachable")


@pytest.fixture(autouse=True)
def clear_cache():
    quota._cache.clear()
    yield
    quota._cache.clear()


# ---- Basic functionality ----

def test_usage_returns_ok_true():
    """When Prometheus responds, ok is True."""
    result = usage.usage(now=NOW, fetch=Fetch())
    assert result.ok is True


def test_claude_weekly_73_1():
    """Claude weekly used_pct is 73.1."""
    result = usage.usage(now=NOW, fetch=Fetch())
    claude = result.allowances[0]
    assert claude.key == "claude"
    assert claude.name == "Claude Max"
    weekly = [w for w in claude.windows if w.label == "Weekly"][0]
    assert weekly.used_pct == 73.1


def test_claude_5h():
    """Claude 5 h used_pct is 3.6."""
    result = usage.usage(now=NOW, fetch=Fetch())
    claude = result.allowances[0]
    fiv = [w for w in claude.windows if w.label == "5 h"][0]
    assert fiv.used_pct == 3.6


def test_antigravity_used_100_minus_remaining():
    """Antigravity used = 100 - remaining.  remaining=35 => used=65.0."""
    result = usage.usage(now=NOW, fetch=Fetch())
    gemini = result.allowances[1]
    assert gemini.key == "gemini"
    assert gemini.name == "Antigravity Gemini"
    weekly = [w for w in gemini.windows if w.label == "Weekly"][0]
    assert weekly.used_pct == 65.0  # 100 - 35

    claude_gpt = result.allowances[2]
    assert claude_gpt.key == "claude_gpt"
    assert claude_gpt.name == "Antigravity Claude/GPT"
    weekly_cg = [w for w in claude_gpt.windows if w.label == "Weekly"][0]
    assert weekly_cg.used_pct == 65.0  # 100 - 35


def test_antigravity_five_hour():
    """Antigravity 5 h windows show correct used %."""
    result = usage.usage(now=NOW, fetch=Fetch())
    gemini = result.allowances[1]
    fiv = [w for w in gemini.windows if w.label == "5 h"][0]
    assert fiv.used_pct == 50.0  # 100 - 50

    claude_gpt = result.allowances[2]
    fiv_cg = [w for w in claude_gpt.windows if w.label == "5 h"][0]
    assert fiv_cg.used_pct == 55.0  # 100 - 45


def test_today_sums():
    """Today sums aggregate all series across agents/kinds/statuses."""
    result = usage.usage(now=NOW, fetch=Fetch())
    # runs: 2 + 3 + 1 = 6
    assert result.today["runs"] == 6
    # fallbacks: 1 + 0 = 1
    assert result.today["fallbacks"] == 1
    # tokens: 50000 + 30000 + 20000 + 15000 = 115000
    assert result.today["tokens"] == 115000


def test_actions_minutes_window():
    """Actions minutes window shows detail text."""
    result = usage.usage(now=NOW, fetch=Fetch())
    actions = result.allowances[3]
    assert actions.key == "actions"
    assert actions.name == "GitHub Actions (private repos)"
    min_win = [w for w in actions.windows if w.label == "Minutes"][0]
    assert min_win.used_pct == pytest.approx(69.05)
    assert min_win.detail == "1,381 of 2,000 min"


def test_actions_storage_window():
    """Actions storage window shows detail text."""
    result = usage.usage(now=NOW, fetch=Fetch())
    actions = result.allowances[3]
    stor = [w for w in actions.windows if w.label == "Storage"][0]
    assert stor.used_pct == pytest.approx(102.0)
    assert stor.detail == "0.51 of 0.50 GB"


def test_actions_note():
    """Actions note includes month % gone and overage."""
    result = usage.usage(now=NOW, fetch=Fetch())
    actions = result.allowances[3]
    assert "month: 57% gone" in actions.note  # 17/30 = 56.67 -> 57
    assert "overage $0.00" in actions.note


def test_allowance_order():
    """Allowances are in order: Claude, Gemini, Claude/GPT, Actions."""
    result = usage.usage(now=NOW, fetch=Fetch())
    assert [a.key for a in result.allowances] == ["claude", "gemini", "claude_gpt", "actions"]


def test_read_at_time():
    """read is the now parameter."""
    result = usage.usage(now=NOW, fetch=Fetch())
    assert result.read == NOW


def test_claude_read_at():
    """Claude Max read_at is the scrape timestamp."""
    result = usage.usage(now=NOW, fetch=Fetch())
    claude = result.allowances[0]
    assert claude.read_at is not None
    assert claude.read_at.timestamp() == pytest.approx(1797860100)


def test_antigravity_read_at():
    """Antigravity read_at is the allowance read timestamp."""
    result = usage.usage(now=NOW, fetch=Fetch())
    gemini = result.allowances[1]
    assert gemini.read_at is not None
    assert gemini.read_at.timestamp() == pytest.approx(1797860100)


def test_claude_no_stale():
    """Claude is not stale when scrape_ok=1 and read is recent."""
    result = usage.usage(now=NOW, fetch=Fetch())
    claude = result.allowances[0]
    assert claude.stale is False


def test_antigravity_no_stale():
    """Antigravity is not stale when signed_in=1 and read is recent."""
    result = usage.usage(now=NOW, fetch=Fetch())
    for a in result.allowances:
        if a.key in ("gemini", "claude_gpt"):
            assert a.stale is False
            assert a.note == ""


def test_actions_no_stale():
    """Actions is not stale when read is recent."""
    result = usage.usage(now=NOW, fetch=Fetch())
    actions = result.allowances[3]
    assert actions.stale is False


# ---- Stale: read older than 15 min ----

def test_stale_old_read():
    """Stale when read is older than 15 minutes."""
    # Fixture read_at is 13:35; pass now=13:55 (20 min after read)
    old_now = datetime(2026, 12, 21, 13, 55, tzinfo=UTC)
    result = usage.usage(now=old_now, fetch=Fetch())
    # Claude: read_at was 20 min ago
    claude = result.allowances[0]
    assert claude.stale is True
    # Antigravity cards
    for a in result.allowances:
        if a.key in ("gemini", "claude_gpt"):
            assert a.stale is True
    # Actions: its collector runs every 3 h, so 20 min old is still fresh
    actions = result.allowances[3]
    assert actions.stale is False


# ---- Stale: scrape_ok == 0 ----

def test_stale_scrape_ok_zero():
    """Claude is stale when scrape_ok == 0."""
    inst = dict(INSTANT)
    inst["claude_max_scrape_ok"] = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": {"__name__": "claude_max_scrape_ok", "host": "host-a"},
                        "value": [NOW.timestamp(), "0"]}]
        }
    }

    class ScrapeOkZeroFetch:
        def __init__(self):
            self.calls = []

        def __call__(self, url: str) -> dict:
            u = urlparse(url)
            q = parse_qs(u.query)
            query = q["query"][0] if "query" in q else ""
            assert 'test=""' in query, query
            name = query.split("{", 1)[0]
            self.calls.append(query)
            if name == "claude_max_scrape_ok":
                return inst["claude_max_scrape_ok"]
            for key in INSTANT:
                if name == key:
                    return INSTANT[key]
            return {"status": "success", "data": {"resultType": "vector", "result": []}}

    result = usage.usage(now=NOW, fetch=ScrapeOkZeroFetch())
    claude = result.allowances[0]
    assert claude.stale is True


# ---- Stale: signed_in == 0 ----

def test_stale_signed_out():
    """Antigravity is stale and notes 'signed out' when signed_in == 0."""
    inst = dict(INSTANT)
    inst["antigravity_signed_in"] = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": {"__name__": "antigravity_signed_in", "host": "host-a"},
                        "value": [NOW.timestamp(), "0"]}]
        }
    }

    class SignedOutFetch:
        def __init__(self):
            self.calls = []

        def __call__(self, url: str) -> dict:
            u = urlparse(url)
            q = parse_qs(u.query)
            query = q["query"][0] if "query" in q else ""
            assert 'test=""' in query, query
            name = query.split("{", 1)[0]
            self.calls.append(query)
            if name == "antigravity_signed_in":
                return inst["antigravity_signed_in"]
            for key in INSTANT:
                if name == key:
                    return INSTANT[key]
            return {"status": "success", "data": {"resultType": "vector", "result": []}}

    result = usage.usage(now=NOW, fetch=SignedOutFetch())
    for a in result.allowances:
        if a.key in ("gemini", "claude_gpt"):
            assert a.stale is True
            assert a.note == "signed out"


# ---- Dedupe: old duplicate label sets ----

def test_dedupe_keeps_newest_sample():
    """Old duplicate label sets per (provider, window): newest wins."""
    ts_new = NOW.timestamp()
    ts_old = NOW - timedelta(hours=1)

    inst = dict(INSTANT)
    # Two series for the same metric with different timestamps
    inst["claude_max_utilization_percent"] = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"__name__": "claude_max_utilization_percent", "host": "old-host", "window": "7d"},
                 "value": [ts_old.timestamp(), "50.0"]},
                {"metric": {"__name__": "claude_max_utilization_percent", "host": "host-a", "window": "7d"},
                 "value": [ts_new, "73.1"]},
            ]
        }
    }

    class DedupeFetch:
        def __init__(self):
            self.calls = []

        def __call__(self, url: str) -> dict:
            u = urlparse(url)
            q = parse_qs(u.query)
            query = q["query"][0] if "query" in q else ""
            assert 'test=""' in query, query
            name = query.split("{", 1)[0]
            self.calls.append(query)
            for key in inst:
                if name == key:
                    return inst[key]
            return {"status": "success", "data": {"resultType": "vector", "result": []}}

    result = usage.usage(now=NOW, fetch=DedupeFetch())
    claude = result.allowances[0]
    weekly = [w for w in claude.windows if w.label == "Weekly"][0]
    # Newest sample (host-a, ts_new) should win
    assert weekly.used_pct == 73.1


def test_dedupe_antigravity():
    """Antigravity dedupes per (pool, window): newest wins."""
    ts_new = NOW.timestamp()
    ts_old = NOW - timedelta(hours=1)

    inst = dict(INSTANT)
    inst["antigravity_allowance_remaining_percent"] = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"__name__": "antigravity_allowance_remaining_percent",
                            "host": "old-host", "pool": "gemini", "window": "weekly"},
                 "value": [ts_old.timestamp(), "80"]},
                {"metric": {"__name__": "antigravity_allowance_remaining_percent",
                            "host": "host-a", "pool": "gemini", "window": "weekly"},
                 "value": [ts_new, "35"]},
            ]
        }
    }

    class DedupeAgFetch:
        def __init__(self):
            self.calls = []

        def __call__(self, url: str) -> dict:
            u = urlparse(url)
            q = parse_qs(u.query)
            query = q["query"][0] if "query" in q else ""
            assert 'test=""' in query, query
            name = query.split("{", 1)[0]
            self.calls.append(query)
            for key in inst:
                if name == key:
                    return inst[key]
            return {"status": "success", "data": {"resultType": "vector", "result": []}}

    result = usage.usage(now=NOW, fetch=DedupeAgFetch())
    gemini = result.allowances[1]
    weekly = [w for w in gemini.windows if w.label == "Weekly"][0]
    assert weekly.used_pct == 65.0  # 100 - 35 (newest wins)


# ---- Prometheus down ----

def test_prometheus_down_ok_false():
    """When Prometheus raises, ok=False and no exception propagates."""
    result = usage.usage(now=NOW, fetch=PrometheusDownFetch())
    assert result.ok is False
    assert result.allowances == []
    assert result.today == {"runs": 0, "fallbacks": 0, "tokens": 0}
    assert result.read == NOW


# ---- Edge cases ----

def test_empty_response():
    """Empty Prometheus response returns None values for windows."""
    class EmptyFetch:
        def __init__(self):
            self.calls = []

        def __call__(self, url: str) -> dict:
            self.calls.append(urlparse(url).query)
            return {"status": "success", "data": {"resultType": "vector", "result": []}}

    result = usage.usage(now=NOW, fetch=EmptyFetch())
    assert result.ok is True
    # Claude should have windows with None used_pct
    claude = result.allowances[0]
    assert all(w.used_pct is None for w in claude.windows)
    # Actions should have no windows
    actions = result.allowances[3]
    assert actions.windows == []


def test_actions_stale_only_after_four_hours():
    """The Actions collector runs every 3 h: a 3 h old reading is fresh, a 5 h old one is stale."""
    base = INSTANT["github_actions_usage_last_success_timestamp_seconds"]["data"]["result"][0]["value"]
    read = datetime.fromtimestamp(float(base[1]), UTC)
    fresh = usage.usage(now=read + timedelta(hours=3), fetch=Fetch())
    quota._cache.clear()
    old = usage.usage(now=read + timedelta(hours=5), fetch=Fetch())
    assert [a.stale for a in fresh.allowances if a.key == "actions"] == [False]
    assert [a.stale for a in old.allowances if a.key == "actions"] == [True]


# ---- History (task 1797) ----

RANGE_CLAUDE = _load_fixture("range_claude")
# Responses per HISTORY_SERIES query. The computed series come back without a metric name, as from Prometheus.
RANGE_BY_QUERY = dict(zip([q for _, q in usage.HISTORY_SERIES],
                          ["range_claude5h", "range_claude7d", "range_gemini_used", "range_claudegpt_used",
                           "range_actions_pct", "range_actions_storage_pct", "range_claude5h", "range_claude7d"],
                          strict=True))


class HistoryFetch:
    """Fetch that returns range fixture data for history queries."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, url: str) -> dict:
        u = urlparse(url)
        q = parse_qs(u.query)
        query = q["query"][0] if "query" in q else ""
        self.calls.append(query)
        if query in RANGE_BY_QUERY:
            return _load_fixture(RANGE_BY_QUERY[query])
        return {"status": "success", "data": {"resultType": "matrix", "result": []}}


class HistoryPrometheusDown:
    """Fetch that raises on any query."""

    def __init__(self):
        pass

    def __call__(self, url: str) -> dict:
        raise OSError("Prometheus unreachable")


def test_history_returns_series():
    """history() returns a dict with expected series keys including storage."""
    result = usage.history(now=NOW, fetch=HistoryFetch())
    assert "Claude 5 h" in result
    assert "Claude weekly" in result
    assert "Gemini weekly" in result
    assert "Claude/GPT weekly" in result
    assert "Actions minutes" in result
    assert "Actions storage" in result


def test_history_storage_series():
    """Actions storage % is returned in history()."""
    def storage_fetch(url: str) -> dict:
        query = parse_qs(urlparse(url).query)["query"][0]
        if "storage" in query:
            return {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {}, "values": [[NOW.timestamp() - 3600, "84.0"], [NOW.timestamp(), "86.0"]]}
            ]}}
        return {"status": "success", "data": {"resultType": "matrix", "result": []}}

    result = usage.history(now=NOW, fetch=storage_fetch)
    assert [v for _, v in result["Actions storage"]] == [84.0, 86.0]


def test_history_malformed_series_isolated():
    """A malformed or NaN series fails inside its own try without hiding other series."""
    def broken_fetch(url: str) -> dict:
        query = parse_qs(urlparse(url).query)["query"][0]
        if 'window="5h"' in query:
            return {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {}, "values": [[NOW.timestamp(), "not-a-number"]]}
            ]}}
        if "storage" in query:
            return {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {}, "values": [[NOW.timestamp(), "NaN"], [NOW.timestamp(), "42.0"]]}
            ]}}
        if query in RANGE_BY_QUERY:
            return _load_fixture(RANGE_BY_QUERY[query])
        return {"status": "success", "data": {"resultType": "matrix", "result": []}}

    result = usage.history(now=NOW, fetch=broken_fetch)
    assert "Claude 5 h" not in result
    assert "Claude weekly" in result
    assert [v for _, v in result["Actions storage"]] == [42.0]


def test_history_claude_values():
    """Claude series values come directly from the range response."""
    result = usage.history(now=NOW, fetch=HistoryFetch())
    pts = result["Claude 5 h"]
    assert len(pts) == 5
    assert pts[0][1] == 10.2
    assert pts[-1][1] == 15.6
    weekly = result["Claude weekly"]
    assert weekly[0][1] == 74.8
    assert weekly[-1][1] == 75.4


def test_history_gemini_computed():
    """Gemini weekly: used = 100 - remaining."""
    result = usage.history(now=NOW, fetch=HistoryFetch())
    pts = result["Gemini weekly"]
    assert pts[0][1] == 65.0   # 100 - 35
    assert pts[-1][1] == 58.0  # 100 - 42


def test_history_claudegpt_computed():
    """Claude/GPT weekly: used = 100 - remaining."""
    result = usage.history(now=NOW, fetch=HistoryFetch())
    pts = result["Claude/GPT weekly"]
    assert pts[0][1] == 45.0   # 100 - 55
    assert pts[-1][1] == 35.0  # 100 - 65


def test_history_actions_computed():
    """Actions minutes %: 100 * used / quota."""
    result = usage.history(now=NOW, fetch=HistoryFetch())
    pts = result["Actions minutes"]
    assert len(pts) == 5
    # 100 * 1381 / 2000 = 69.05
    assert pts[0][1] == pytest.approx(69.05)
    assert pts[-1][1] == pytest.approx(71.0)  # 100 * 1420 / 2000


def test_history_timestamps():
    """History points have correct datetime values from the fixture."""
    result = usage.history(now=NOW, fetch=HistoryFetch())
    pts = result["Claude 5 h"]
    # Fixture timestamps: 1797869534 and 1797873134 (5 points, 1h apart)
    assert pts[0][0] == datetime(2026, 12, 21, 16, 12, 14, tzinfo=UTC)
    assert pts[-1][0] == datetime(2026, 12, 21, 17, 12, 14, tzinfo=UTC)


def test_history_empty_on_failure():
    """When Prometheus fails, history returns {}."""
    result = usage.history(now=NOW, fetch=HistoryPrometheusDown())
    assert result == {}


def test_history_partial_failure():
    """When some series fail, they are left out but others remain."""
    class PartialFetch:
        def __init__(self):
            self.calls = []

        def __call__(self, url: str) -> dict:
            u = urlparse(url)
            q = parse_qs(u.query)
            query = q["query"][0] if "query" in q else ""
            self.calls.append(query)
            if query.startswith('claude_max_utilization_percent'):
                return RANGE_CLAUDE
            if "antigravity_allowance_remaining_percent" in query:
                raise OSError("partial failure")
            return {"status": "success", "data": {"resultType": "matrix", "result": []}}

    result = usage.history(now=NOW, fetch=PartialFetch())
    assert "Claude 5 h" in result
    assert "Claude weekly" in result
    assert "Gemini weekly" not in result
    assert "Claude/GPT weekly" not in result


def test_history_empty_response():
    """Empty Prometheus response returns {}."""
    class EmptyFetch:
        def __init__(self):
            self.calls = []

        def __call__(self, url: str) -> dict:
            self.calls.append(urlparse(url).query)
            return {"status": "success", "data": {"resultType": "matrix", "result": []}}

    result = usage.history(now=NOW, fetch=EmptyFetch())
    assert result == {}
