"""GitHub Actions quota per account (task 2143) and multi-account Usage rows (task 2717)."""
import copy
from datetime import UTC, datetime, timedelta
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
    return lambda url: inst.get(parse_qs(urlparse(url).query)["query"][0].split("{", 1)[0], empty)


@pytest.mark.parametrize("leftover", [False, True])
def test_one_card_per_account(leftover):
    cards = [a for a in usage.usage(NOW, fetcher(two_accounts(leftover))).allowances if a.key.startswith("actions")]
    assert [(a.key, a.name) for a in cards] == [("actions:org-b", "GitHub Actions: org-b"),
                                                ("actions:user-a", "GitHub Actions: user-a")]
    assert [w.detail for w in cards[0].windows] == ["10 of 2,000 min", "0.45 of 0.50 GB"]
    assert [w.detail for w in cards[1].windows] == ["1,381 of 2,000 min", "0.51 of 0.50 GB"]
    assert "overage $1.25" in cards[0].note and "overage $0.00" in cards[1].note
    assert not any(a.stale for a in cards)


def test_multi_account_rows_and_disambiguated_sentence(monkeypatch):
    real = usage.usage
    monkeypatch.setattr(usage, "usage", lambda now=None: real(NOW, fetcher(two_accounts())))
    monkeypatch.setattr(usage, "history", lambda now=None: {})

    class Store:
        def ledger(self):
            return []

        def metered_daily(self, since):
            return []

    ctx = finance_usage.context(Store(), None, NOW, lanes=())
    storages = [r for r in ctx["rows"] if r["name"] == "GitHub storage"]
    assert {r["acc"] for r in storages} == {"org-b", "user-a"}
    assert {r["acc"]: r["verdict"] for r in storages} == {"org-b": "Nearly full", "user-a": "Full"}
    assert "GitHub storage (user-a) is full. Watch" in ctx["sentence"] and "GitHub storage (org-b)" in ctx["sentence"]
    assert ("GitHub minutes", "org-b") not in [(r["name"], r["acc"]) for r in ctx["rows"]]  # 10/2000 = 0.5% < 5%
    assert [r["pct_text"] for r in ctx["quotas"] if (r["name"], r["acc"]) == ("GitHub minutes", "org-b")] == ["<1%"]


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
    assert usage.history(NOW, fetch) == {
        "Actions, org-b": [(at, 0.5)],
        "Actions, user-a": [(at, 69.0)],
        "Actions storage, org-b": [(at, 0.5)],
        "Actions storage, user-a": [(at, 69.0)],
    }


def test_sparkline_starts_where_shorter_series_starts():
    pts = [(NOW - timedelta(days=2), 20.0), (NOW, 80.0)]
    sp = finance_usage.sparkline(pts, NOW, "sp-test")
    assert sp is not None
    # x starts ~5/7 across the 146 px plot width, not at x=2
    x0 = float(sp["line"].lstrip("M").split("L")[0].split()[0])
    assert x0 > 95
    assert float(sp["cx"]) == pytest.approx(148.0)
    assert float(sp["cy"]) == pytest.approx(3.0 + 32.0 * 0.2)
