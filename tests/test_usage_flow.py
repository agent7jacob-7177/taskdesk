"""Google Flow credits on Finance > Usage (task 2910; docs/USAGE.md): reader, month window, page and API."""
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest

from taskdesk import fin_db, finance_usage, quota, usage
from tests.test_finance_usage import clear_cache, client, data  # noqa: F401 - fixtures
from tests.test_usage import Fetch

EAST = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
RESET = datetime(2027, 1, 14, 16, 46, tzinfo=EAST)
READ = NOW - timedelta(hours=5)
REAL = usage.usage


class FlowFetch(Fetch):
    """The recorded readings plus the three Flow gauges; None leaves a gauge out."""

    def __init__(self, left="106", reset=RESET, read=READ):
        super().__init__()
        self.flow = {"flow_credits_remaining": left,
                     "flow_credits_reset_timestamp_seconds": reset and str(reset.timestamp()),
                     "flow_credits_read_at_seconds": read and str(read.timestamp())}

    def __call__(self, url):
        query = parse_qs(urlparse(url).query)["query"][0]
        value = self.flow.get(query.split("{", 1)[0])
        if value is None:
            return super().__call__(url)
        assert query.endswith('{test=""}'), query
        return {"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": {"host": "host-a"}, "value": [NOW.timestamp(), value]}]}}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv("TASKDESK_FLOW_CREDITS", "1")


def card(now=NOW, **kw):
    quota._cache.clear()
    found = [a for a in usage.usage(now=now, fetch=FlowFetch(**kw)).allowances if a.key == "flow"]
    assert len(found) == 1
    return found[0]


def row(data, monkeypatch, now=NOW, **kw):  # noqa: F811
    """The summary's row for the card, or None when it is only in the table; and the whole context."""
    quota._cache.clear()
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch_=None: REAL(now, FlowFetch(**kw)))
    monkeypatch.setattr(usage, "history", lambda now=None, fetch_=None: {})
    ctx = finance_usage.context(fin_db.FinanceStore(data), None, now, lanes=())
    return next((r for r in ctx["rows"] if r["key"] == "flow"), None), ctx


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("TASKDESK_FLOW_CREDITS")
    fetch = FlowFetch()
    assert "flow" not in [a.key for a in usage.usage(now=NOW, fetch=fetch).allowances]
    assert not [q for q in fetch.calls if q.startswith("flow_")]


def test_normal_reading_comes_last():
    c = card()
    assert usage.usage(now=NOW, fetch=FlowFetch()).allowances[-1].key == "flow"
    assert (c.name, c.stale, c.read_at) == ("Google Flow", False, READ)
    w = c.windows[0]
    assert (w.label, w.used_pct, w.resets_at, w.detail) == ("Monthly", 89.4, RESET, "106 of 1,000 credits left")


def test_normal_row_has_a_verdict_and_the_reset(data, monkeypatch):  # noqa: F811
    r, _ = row(data, monkeypatch)
    assert r["name"] == "Google Flow (month)" and r["sub"] == "resets Thu 14 Jan"
    assert r["elapsed"] == pytest.approx(12.51 / 31, abs=0.001)  # since 14 December 16:46
    assert (r["verdict"], r["colour"]) == ("Runs out early", "amber")
    assert r["meaning"].endswith("% by reset at this rate · 106 of 1,000 credits left")
    r, _ = row(data, monkeypatch, left="700")
    assert (r["verdict"], r["colour"]) == ("On pace", "green")


def test_nothing_left_is_used_up(data, monkeypatch):  # noqa: F811
    r, ctx = row(data, monkeypatch, left="0")
    assert (r["used"], r["verdict"], r["colour"]) == (100, "Used up", "red")
    assert "Google Flow (month) is used up, back Thu 14 Jan." in ctx["sentence"]


def test_a_few_credits_left_are_not_used_up(data, monkeypatch):  # noqa: F811
    r, _ = row(data, monkeypatch, left="3")
    assert (r["pct_text"], r["verdict"]) == ("99%", "Runs out early")


def test_more_than_the_plan_is_nothing_used(data, monkeypatch):  # noqa: F811
    w = card(left="1200").windows[0]
    assert (w.used_pct, w.detail) == (0, "1,200 credits left")
    r, ctx = row(data, monkeypatch, left="1200")
    assert r is None
    assert [(q["used"], q["left"]) for q in ctx["quotas"] if q["key"] == "flow"] == [(0, "1,200 credits")]


@pytest.mark.parametrize("left", [None, "NaN"])
def test_no_metric_is_no_reading_not_used_up(data, monkeypatch, left):  # noqa: F811
    r, ctx = row(data, monkeypatch, left=left)
    assert (r["pct_text"], r["verdict"], r["meaning"]) == ("–", None, "no reading")
    assert "Google Flow" not in ctx["sentence"]


def test_old_after_two_days(data, monkeypatch):  # noqa: F811
    assert card(read=NOW - timedelta(days=2)).stale is False
    assert card(read=NOW - timedelta(days=2, minutes=1)).stale is True
    assert card(read=None).stale is True
    r, _ = row(data, monkeypatch, left="0", read=NOW - timedelta(days=3))
    assert (r["verdict"], r["meaning"]) == (None, "stale since Thu 05:00")


def test_reset_in_the_past_makes_the_reading_old(data, monkeypatch):  # noqa: F811
    r, ctx = row(data, monkeypatch, now=RESET + timedelta(hours=1), left="0", read=RESET - timedelta(hours=11))
    assert (r["verdict"], r["sub"]) == (None, "reset time not known")
    assert r["meaning"] == "stale since 05:46" and "Google Flow" not in ctx["sentence"]


def test_no_reset_time_is_not_a_level(data, monkeypatch):  # noqa: F811
    r, _ = row(data, monkeypatch, reset=None)
    assert (r["verdict"], r["sub"]) == (None, "reset time not known")


@pytest.mark.parametrize("reset, start", [
    (datetime(2027, 3, 31, 16, 46, tzinfo=EAST), datetime(2027, 2, 28, 16, 46, tzinfo=EAST)),
    (datetime(2028, 3, 30, 9, 0, tzinfo=EAST), datetime(2028, 2, 29, 9, 0, tzinfo=EAST)),
    (datetime(2027, 1, 14, 16, 46, tzinfo=EAST), datetime(2026, 12, 14, 16, 46, tzinfo=EAST)),
])
def test_month_before_the_reset(reset, start):
    at, period = finance_usage.window_span("flow", "Monthly", reset.astimezone(UTC), NOW, EAST)
    assert at == reset and finance_usage.month_before(at, EAST) == start
    assert finance_usage.window_elapsed(at, period, start.astimezone(UTC)) == 0  # also over a clock change
    assert finance_usage.window_elapsed(at, period, start.astimezone(UTC) + period / 2) == pytest.approx(0.5)


def test_api_has_the_card(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch=None: REAL(NOW, FlowFetch()))
    assert client.get("/api/usage").json()["allowances"][-1] == {
        "key": "flow", "name": "Google Flow", "stale": False, "read_at": "2026-12-27T00:00:00-05:00", "note": "",
        "windows": [{"label": "Monthly", "used_pct": 89.4, "resets_at": "2027-01-14T16:46:00-05:00",
                     "detail": "106 of 1,000 credits left"}]}
