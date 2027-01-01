"""ChatGPT, the Claude API credit and the "All quotas" table (task 3418; docs/USAGE.md, docs/PAGES.md "Usage")."""
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from taskdesk import fin_db, finance_usage, quota, usage
from tests.test_finance_usage import CSS, EAST, clear_cache, client, data  # noqa: F401 - fixtures
from tests.test_usage import NOW, Fetch, PrometheusDownFetch

REAL = usage.usage
T = NOW.timestamp()


def series(value, ts=T, **labels):
    return {"metric": {"host": "host-a", **labels}, "value": [ts, str(value)]}


def chatgpt(five="35", week="22", plan="Plus", read_ago=timedelta(minutes=1), reset_in=timedelta(hours=3)):
    extra = {"plan": plan} if plan else {}
    out = {"chatgpt_used_percent": [series(v, window=w, **extra) for w, v in (("5h", five), ("7d", week))
                                    if v is not None],
           "chatgpt_resets_at_seconds": [series((NOW + reset_in).timestamp(), window=w, **extra) for w in ("5h", "7d")],
           "chatgpt_scrape_ok": [series(1)]}
    if read_ago is not None:
        out["chatgpt_read_at_seconds"] = [series((NOW - read_ago).timestamp())]
    return out


def credit(used="0", limit="95", closed="1", end=timedelta(days=30), run_ago=timedelta(minutes=1)):
    values = {"quota_planner_api_credit_used_usd": used, "quota_planner_api_credit_limit_usd": limit,
              "quota_planner_api_credit_closed": closed,
              "quota_planner_api_credit_cycle_end_seconds": (NOW + end).timestamp(),
              "quota_planner_last_run_timestamp_seconds": (NOW - run_ago).timestamp()}
    return {name: [series(v)] for name, v in values.items() if v is not None}


class More(Fetch):
    """The recorded readings plus the given series; a metric in *broken* fails."""

    def __init__(self, *groups, broken=()):
        super().__init__()
        self.more = {k: v for g in groups for k, v in g.items()}
        self.broken = broken

    def __call__(self, url):
        name = parse_qs(urlparse(url).query)["query"][0].split("{", 1)[0]
        if name in self.broken:
            raise OSError("broken")
        if name in self.more:
            return {"status": "success", "data": {"resultType": "vector", "result": self.more[name]}}
        return super().__call__(url)


def cards(*groups, **kw):
    quota._cache.clear()
    return {a.key: a for a in usage.usage(now=NOW, fetch=More(*groups, **kw)).allowances}


def use(monkeypatch, fetch):
    quota._cache.clear()
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch_=None: REAL(NOW, fetch))
    monkeypatch.setattr(usage, "history", lambda now=None, fetch_=None: {})


def context(data, monkeypatch, fetch):  # noqa: F811
    use(monkeypatch, fetch)
    return finance_usage.context(fin_db.FinanceStore(data), None, NOW, lanes=())


def test_chatgpt_card():
    c = cards(chatgpt())["chatgpt"]
    assert (c.name, c.stale, c.read_at) == ("ChatGPT Plus", False, NOW - timedelta(minutes=1))
    assert [(w.label, w.used_pct, w.resets_at) for w in c.windows] == [
        ("5 h", 35, NOW + timedelta(hours=3)), ("Weekly", 22, NOW + timedelta(hours=3))]
    assert list(cards(chatgpt(), credit()))[:4] == ["claude", "chatgpt", "claude_api", "gemini"]


def test_chatgpt_absent_and_without_plan():
    assert "chatgpt" not in cards()
    assert "chatgpt" not in cards(chatgpt(five=None, week=None))  # read time alone is no plan
    assert cards(chatgpt(plan=""))["chatgpt"].name == "ChatGPT"


@pytest.mark.parametrize(("ago", "stale"), [(timedelta(minutes=29), False), (timedelta(minutes=31), True),
                                            (None, True)])
def test_chatgpt_is_stale_after_30_minutes(ago, stale):
    assert cards(chatgpt(read_ago=ago))["chatgpt"].stale is stale


def test_chatgpt_newest_sample_wins_and_a_passed_reset_is_not_known():
    group = chatgpt(reset_in=-timedelta(minutes=1))
    group["chatgpt_used_percent"] = [series(35, window="5h", plan="Plus"),
                                     series(90, ts=T - 60, window="5h", plan="Old")]
    c = cards(group)["chatgpt"]
    assert (c.name, [w.used_pct for w in c.windows]) == ("ChatGPT Plus", [35, None])
    assert [w.resets_at for w in c.windows] == [None, None]


def test_credit_open_and_closed(data, monkeypatch):  # noqa: F811
    c = cards(credit(used="19", closed="0"))["claude_api"]
    assert (c.name, c.stale) == ("Claude API credit", False)
    w = c.windows[0]
    assert (w.label, w.used_pct, w.detail, w.resets_at) == ("Monthly", 20, "$19.00 of $95.00", NOW + timedelta(days=30))
    assert cards(credit())["claude_api"].windows[0].detail == "$0.00 of $95.00 · closed for agents"
    closed = context(data, monkeypatch, More(credit(used="19")))
    open_ = context(data, monkeypatch, More(credit(used="19", closed="0")))
    colour = [next(r["colour"] for r in c["quotas"] if r["key"] == "claude_api") for c in (closed, open_)]
    assert colour[0] == colour[1] and colour[0] not in ("amber", "red")


@pytest.mark.parametrize("group", [credit(limit="0"), credit(used=None), credit(limit=None), {}])
def test_credit_without_numbers_has_no_card(group):
    assert "claude_api" in cards(credit())
    quota._cache.clear()
    assert "claude_api" not in cards(group)


def test_credit_cycle_end_passed_and_old_planner_run():
    assert cards(credit(end=-timedelta(hours=1)))["claude_api"].windows[0].resets_at is None
    assert cards(credit(run_ago=timedelta(minutes=59)))["claude_api"].stale is False
    assert cards(credit(run_ago=timedelta(minutes=61)))["claude_api"].stale is True


@pytest.mark.parametrize(("broken", "garbage", "left"), [
    (("chatgpt_used_percent",), {}, "claude_api"),
    (("quota_planner_api_credit_used_usd",), {}, "chatgpt"),
    ((), {"chatgpt_used_percent": [{"metric": {}}, series("x", window="5h")],
          "chatgpt_read_at_seconds": [series("1e300")]}, "claude_api"),
    ((), {"quota_planner_api_credit_used_usd": [None],
          "quota_planner_api_credit_limit_usd": [series("NaN")]}, "chatgpt"),
])
def test_a_broken_metric_leaves_the_other_cards(broken, garbage, left):
    found = cards(chatgpt(), credit(), garbage, broken=broken)
    assert [w.used_pct for w in found["claude"].windows] == [3.6, 73.1]
    assert {"gemini", "claude_gpt", "actions"} <= found.keys()
    assert {"chatgpt", "claude_api"} & found.keys() == {left}


def test_history_has_chatgpt():
    def fetch(url):
        query = parse_qs(urlparse(url).query)["query"][0]
        rows = [{"metric": {}, "values": [[T, "22"]]}] if query.startswith("max(chatgpt_") else []
        return {"status": "success", "data": {"result": rows}}

    assert list(usage.history(NOW, fetch)) == ["ChatGPT 5 h", "ChatGPT weekly"]
    assert finance_usage._history_key("chatgpt", "Weekly", "") == "ChatGPT weekly"
    assert finance_usage._history_key("chatgpt", "5 h", "") == "ChatGPT 5 h"


# ── The "All quotas" table ──

def test_every_window_has_one_row(data, monkeypatch, client):  # noqa: F811
    fetch = More(chatgpt(five="0", week="0.4"), credit())
    fetch.more["claude_max_utilization_percent"] = [series(73.1, window="7d")]  # the 5 h window has no reading
    ctx = context(data, monkeypatch, fetch)
    windows = [(a.key, w.label, a.account) for a in REAL(NOW, fetch).allowances for w in a.windows]
    assert [(r["key"], r["label"], r["acc"]) for r in ctx["quotas"]] == windows
    rows = {(r["key"], r["label"]): (r["pct_text"], r["left"]) for r in ctx["quotas"]}
    assert rows["claude", "5 h"] == ("–", "no reading")
    assert rows["chatgpt", "5 h"] == ("0%", "100 %")
    assert rows["chatgpt", "Weekly"] == ("<1%", ">99 %")
    assert rows["claude_api", "Monthly"] == ("0%", "$95.00 of $95.00 · closed for agents")
    assert rows["actions", "Minutes"] == ("69%", "619 of 2,000 min")

    html = client.get("/finance/usage").text
    table = html[html.index('<table class="u-table">'):html.index("</table>")]
    assert len(re.findall(r'<tr class="u-q ', table)) == len(windows)
    assert f"All quotas, {len(windows)} windows" in html
    assert table.count('<th scope="col">') == 5
    assert html.index('aria-label="Allowances"') < html.index("All quotas")
    assert "Hardly used" not in html


def test_table_order_does_not_follow_usage(data, monkeypatch):  # noqa: F811
    def order(five, week):
        ctx = context(data, monkeypatch, More(chatgpt(five=five, week=week)))
        return [r["name"] for r in ctx["quotas"]], [r["name"] for r in ctx["rows"] if r["key"] == "chatgpt"]

    low, high = order("10", "99"), order("99", "10")
    assert low[0] == high[0]
    assert low[0][:4] == ["Claude Max (5 hours)", "Claude Max (week)", "ChatGPT Plus (5 hours)", "ChatGPT Plus (week)"]
    assert low[1] != high[1]  # the summary stays riskiest first


def test_read_and_reset_columns(data, monkeypatch):  # noqa: F811
    ctx = context(data, monkeypatch, More(chatgpt(read_ago=timedelta(minutes=31)), credit(run_ago=timedelta(minutes=4),
                                                                                          end=-timedelta(days=1))))
    rows = {(r["key"], r["label"]): r for r in ctx["quotas"]}
    since = finance_usage.fmt_since(NOW - timedelta(minutes=31), NOW.astimezone(EAST), EAST)
    assert rows["chatgpt", "5 h"]["read"] == f"stale since {since}"
    assert (rows["claude_api", "Monthly"]["read"], rows["claude_api", "Monthly"]["resets"]) == ("4 min ago",
                                                                                                "not known")
    assert rows["actions", "Storage"]["resets"] == "does not reset"


def test_no_window_at_5_percent_says_so(data, monkeypatch, client):  # noqa: F811
    card = usage.Allowance(key="claude", name="Claude Max", read_at=NOW, windows=[usage.Window("5 h", 1.0)])
    monkeypatch.setattr(usage, "usage", lambda now=None: usage.Usage(True, [card], {}, NOW))
    monkeypatch.setattr(usage, "history", lambda now=None: {})
    ctx = finance_usage.context(fin_db.FinanceStore(data), None, NOW, lanes=())
    assert (ctx["rows"], ctx["sentence"]) == ([], "All fine.")
    html = client.get("/finance/usage").text
    assert "No window has reached 5 %." in html and "All quotas, 1 window<" in html


def test_prometheus_down_leaves_the_table_out(client, monkeypatch):  # noqa: F811
    use(monkeypatch, More())
    assert "u-table" in client.get("/finance/usage").text
    use(monkeypatch, PrometheusDownFetch())
    html = client.get("/finance/usage").text
    assert "u-table" not in html and "No reading: Prometheus did not answer" in html


def test_api_has_both(client, monkeypatch):  # noqa: F811
    quota._cache.clear()
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch=None: REAL(NOW, More(chatgpt(), credit())))
    found = {a["key"]: a for a in client.get("/api/usage").json()["allowances"]}
    for key in ("chatgpt", "claude_api"):
        assert set(found[key]) == {"key", "name", "stale", "read_at", "note", "windows"}
        assert found[key]["note"] == ""
        for w in found[key]["windows"]:
            assert set(w) == {"label", "used_pct", "resets_at", "detail"}
            assert isinstance(w["detail"], str)
    assert found["chatgpt"]["name"] == "ChatGPT Plus"


def test_phone_layout_is_blocks_not_a_wide_table():
    phone = CSS.read_text().split("@media (max-width: 719.98px)")[1]
    assert ".u-table tbody tr { display: grid;" in phone
