"""GitHub Actions quota per account (task 2143): the exporter labels its series with owner."""
import copy
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from taskdesk import finance_usage, quota, usage
from tests.test_usage import INSTANT, NOW

ORG = {"private_quota_minutes_used": "10", "private_quota_minutes": "2000", "private_storage_gb": "0.45",
       "private_storage_quota_gb": "0.5", "month_hours_elapsed": "17", "month_hours_total": "30", "net_usd": "1.25"}


@pytest.fixture(autouse=True)
def clear_cache():
    quota._cache.clear()
    yield
    quota._cache.clear()


def two_accounts(leftover=False):
    """The recorded readings as account "user-a", plus "org-b"; *leftover* keeps the old unlabelled series too."""
    inst = copy.deepcopy(INSTANT)
    for name, value in ORG.items():
        rows = inst[f"github_actions_{name}"]["data"]["result"]
        old = copy.deepcopy(rows[0])
        rows[0]["metric"]["owner"] = "user-a"
        rows.append({"metric": {**old["metric"], "owner": "org-b"}, "value": [old["value"][0], value]})
        if leftover:
            rows.insert(0, old)
    return inst


def fetcher(inst):
    empty = {"status": "success", "data": {"resultType": "vector", "result": []}}
    return lambda url: inst.get(parse_qs(urlparse(url).query)["query"][0], empty)


@pytest.mark.parametrize("leftover", [False, True])
def test_one_card_per_account(leftover):
    cards = [a for a in usage.usage(NOW, fetcher(two_accounts(leftover))).allowances if a.key.startswith("actions")]
    assert [(a.key, a.name) for a in cards] == [("actions:org-b", "GitHub Actions: org-b"),
                                                ("actions:user-a", "GitHub Actions: user-a")]
    assert [w.detail for w in cards[0].windows] == ["10 of 2,000 min", "0.45 of 0.50 GB"]
    assert [w.detail for w in cards[1].windows] == ["1,381 of 2,000 min", "0.51 of 0.50 GB"]
    assert "overage $1.25" in cards[0].note and "overage $0.00" in cards[1].note
    assert not any(a.stale for a in cards)


def test_tiles_show_the_account_closest_to_its_limit(monkeypatch):
    real = usage.usage
    monkeypatch.setattr(usage, "usage", lambda now=None: real(NOW, fetcher(two_accounts())))
    monkeypatch.setattr(usage, "history", lambda now=None: {})

    class Store:
        def ledger(self):
            return []

        def metered_daily(self, since):
            return []

    ctx = finance_usage.context(Store(), None, NOW, lanes=())
    tiles = {t["label"]: t for t in ctx["tiles"]}
    assert tiles["Actions minutes"]["text"] == "69%" and tiles["Actions minutes"]["sub"].endswith(" · user-a")
    assert tiles["Actions storage"]["sub"] == "0.51 of 0.50 GB · user-a"
    cards = [c for c in ctx["allowances"] if c["key"].startswith("actions")]
    assert all(c["bars"][0]["reset"].startswith("resets ") and c["bars"][1]["reset"] == "" for c in cards)


def test_history_has_a_line_per_account_and_drops_the_unlabelled_leftover():
    t = NOW.timestamp()

    def fetch(url):
        query = parse_qs(urlparse(url).query)["query"][0]
        rows = [] if "github" not in query else [
            {"metric": {}, "values": [[t - 1800, "60"], [t - 900, "61"], [t, "62"]]},
            {"metric": {"owner": "user-a"}, "values": [[t, "69"]]},
            {"metric": {"owner": "org-b"}, "values": [[t, "0.5"]]}]
        return {"status": "success", "data": {"resultType": "matrix", "result": rows}}

    at = datetime.fromtimestamp(t, UTC)
    assert usage.history(NOW, fetch) == {"Actions, org-b": [(at, 0.5)], "Actions, user-a": [(at, 69.0)]}


def test_chart_labels_near_zero_stay_inside_the_chart():
    series = {f"s{i}": [(NOW, float(i % 3))] for i in range(6)}
    ys = sorted(ln["label_y"] for ln in finance_usage.history_chart(series, NOW, UTC)["lines"])
    assert ys[-1] <= finance_usage.CHART_H - 4
    assert all(b - a >= finance_usage.LABEL_GAP - 1e-6 for a, b in zip(ys, ys[1:], strict=False))
