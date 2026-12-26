"""Finance > Usage view (task 1796): the page, the empty state, subscriptions, thresholds, access."""
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, fin_db, finance_usage, quota, usage
from taskdesk.app import create_app
from taskdesk.auth import set_password
from taskdesk.config import Settings
from taskdesk.db import Database
from tests.test_usage import NOW, Fetch, PrometheusDownFetch

LAN = ("10.0.0.34", 50000)  # privacy: allow (an example LAN address)
PUBLIC = ("8.8.8.8", 50000)


@pytest.fixture(autouse=True)
def clear_cache():
    quota._cache.clear()
    yield
    quota._cache.clear()


@pytest.fixture
def data(db, schema, test_dsn):
    fin_db._CACHES.clear()
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()
    fin_db._CACHES.clear()


def make_client(data, tmp_path, monkeypatch, **kw):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    return app, kw


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    app, _ = make_client(data, tmp_path, monkeypatch)
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def ledger(db, vendor, item, amount, cadence="month", category="subscription", starts=date(2026, 1, 1), ends=None):
    db.execute(
        "INSERT INTO fin_ledger (kind, category, vendor, item, amount_usd, cadence, starts_on, ends_on, source,"
        " created_by) VALUES ('cost', %s, %s, %s, %s, %s, %s, %s, 'test', 'owner')",
        (category, vendor, item, amount, cadence, starts, ends))


def use(monkeypatch, fetch):
    real = usage.usage
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch_=None: real(NOW, fetch))


def fixed_history():
    """Two series over the last 7 days, the second ending close to the first (labels must be pushed apart)."""
    pts = [(NOW - timedelta(hours=h), 70.0 + h / 100) for h in range(168, -1, -1)]
    near = [(t, v + 1) for t, v in pts]
    return {"Claude weekly": pts, "Gemini weekly": near}


def use_history(monkeypatch, fetch, hist):
    """Monkeypatch usage() with *fetch* and history() with a fixed result."""
    real_usage = usage.usage
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch_=None: real_usage(NOW, fetch))
    monkeypatch.setattr(usage, "history", lambda now=None, fetch_=None: hist)


def test_page_renders_with_readings(client, db, monkeypatch):
    use(monkeypatch, Fetch())
    ledger(db, "Vendor A", "Plan A", 100)
    page = client.get("/finance/usage")
    assert page.status_code == 200, page.text
    html = page.text
    assert "finance_usage.css" in html
    assert "Fleet-wide: the project selection does not change this view." in html
    assert html.count('<article class="u-card') == 4
    assert "73%" in html and "No reading" not in html
    assert "{# history" not in html
    assert "<form" not in html.split('class="fin-main fin-usage"')[1]


def test_prometheus_down_shows_empty_state_and_subscriptions(client, db, monkeypatch):
    use(monkeypatch, PrometheusDownFetch())
    ledger(db, "Vendor A", "Plan A", 100)
    html = client.get("/finance/usage").text
    assert html.count("No reading: Prometheus did not answer") == 2
    assert "Plan A" in html and "$100.00" in html
    assert '<article class="u-card' not in html


def test_usage_title_and_nav_without_switcher(client, monkeypatch):
    use(monkeypatch, Fetch())
    html = client.get("/finance/usage").text
    assert "<h1>Usage</h1>" in html and "<title>Usage · Task Desk</title>" in html
    assert 'class="gviews fviews"' not in html
    assert html.count('href="/finance/usage" aria-current="page"') == 2
    assert not re.search(r'<summary class="navlink" aria-current="page">', html)


def test_subscriptions_total_and_unknown_row(client, db, monkeypatch):
    use(monkeypatch, Fetch())
    ledger(db, "Vendor A", "Plan A", 100)
    ledger(db, "Vendor B", "Yearly", 120, cadence="year", category="account")
    ledger(db, "Vendor C", "Ended", 50, ends=date(2026, 1, 31))
    ledger(db, "Vendor D", "Domain", 12, category="domain")
    html = client.get("/finance/usage").text
    assert "Plan A" in html and "Yearly" in html
    assert "Ended" not in html and "Domain" not in html
    assert finance_usage.AI_PRO in html and "price unknown" in html
    assert "$110.00" in html and "+ 1 price unknown" in html


def test_google_row_in_ledger_suppresses_placeholder(client, db, monkeypatch):
    use(monkeypatch, Fetch())
    ledger(db, "Google", "Google AI Pro", 20)
    html = client.get("/finance/usage").text
    assert finance_usage.AI_PRO not in html and "price unknown" not in html


def test_threshold_classes():
    assert finance_usage.tone(73) == "needs"
    assert finance_usage.tone(102) == "prob"
    assert finance_usage.tone(4) == "done"
    assert finance_usage.tone(69.9) == "done" and finance_usage.tone(90) == "prob"
    assert finance_usage.tone(4, stale=True) == "stale" and finance_usage.tone(None) == "stale"


def test_threshold_classes_in_page(client, monkeypatch):
    use(monkeypatch, Fetch())
    html = client.get("/finance/usage").text
    assert re.search(r'class="u-pct u-needs">73%', html)
    assert re.search(r'class="u-pct u-done">4%', html)


def test_reset_format():
    tz = finance_usage.local_tz()
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    assert finance_usage.fmt_reset(datetime(2026, 12, 21, 14, 29, tzinfo=UTC), now, tz) == "in 2 h 29 min"
    assert finance_usage.fmt_reset(datetime(2026, 12, 24, 19, 0, tzinfo=UTC), now, tz) == "Thu 14:00"
    assert finance_usage.fmt_reset(None, now, tz) is None


def test_lan_open_and_public_redirects(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_OPEN_LAN", "1")
    set_password(tmp_path, "correct-horse-battery")
    app, _ = make_client(data, tmp_path, monkeypatch)
    use(monkeypatch, Fetch())
    assert TestClient(app, client=LAN).get("/finance/usage", follow_redirects=False).status_code == 200
    resp = TestClient(app, client=PUBLIC).get("/finance/usage", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/login")


def _load_fixture(name: str) -> dict:
    path = Path(__file__).parent / "fixtures" / "usage" / f"{name}.json"
    import json
    return json.loads(path.read_text(encoding="utf-8"))


def test_history_section_renders(client, db, monkeypatch):
    """History section renders with SVG and phone bars when history data is available."""
    use_history(monkeypatch, Fetch(), fixed_history())
    html = client.get("/finance/usage").text
    assert "Last 7 days" in html
    assert "% used per window, every 15 minutes." in html
    assert 'class="chart desk-only u-hist-svg"' in html
    assert '<polyline' in html
    assert '<ul class="u-hist-bars phone-only">' in html


def test_history_hidden_on_prometheus_down(client, db, monkeypatch):
    """History section is hidden when Prometheus is down."""
    use(monkeypatch, PrometheusDownFetch())
    html = client.get("/finance/usage").text
    assert "Last 7 days" not in html
    assert 'class="chart desk-only u-hist-svg"' not in html


def test_history_chart_geometry():
    """x follows time over the 7 days, y is 0-100 %, day ticks are Eastern midnights, end labels >= 14 px apart."""
    from taskdesk.views.flow import local_tz
    chart = finance_usage.history_chart(fixed_history(), NOW, local_tz())
    first = chart["lines"][0]["points"].split()
    assert float(first[0].split(",")[0]) == pytest.approx(chart["left"])
    assert float(first[-1].split(",")[0]) == pytest.approx(chart["right"])
    assert 6 <= len(chart["ticks"]) <= 7
    ys = sorted(ln["label_y"] for ln in chart["lines"])
    assert ys[1] - ys[0] >= finance_usage.LABEL_GAP
    assert [ln["colour"] for ln in chart["lines"]] == ["var(--pcs-0)", "var(--pcs-1)"]


def test_history_chart_none_without_series():
    from taskdesk.views.flow import local_tz
    assert finance_usage.history_chart({}, NOW, local_tz()) is None


def test_subscriptions_helper_filters_and_totals(client, db, data, monkeypatch):
    """One helper for the view and /api/usage: removed, ended and other-category rows are left out; month, year/12 and
    once spread over its months add up; both report the same total (task 1800)."""
    use(monkeypatch, PrometheusDownFetch())
    today = datetime.now(UTC).date()
    ledger(db, "Vendor A", "Monthly plan", 100)
    ledger(db, "Vendor B", "Yearly plan", 120, cadence="year")
    db.execute(
        "INSERT INTO fin_ledger (kind, category, vendor, item, amount_usd, cadence, starts_on, spread_months, source,"
        " created_by) VALUES ('cost', 'account', 'Vendor C', 'One-off fee', 36, 'once', %s, 36, 'test', 'owner')",
        (today.replace(day=1),))
    ledger(db, "Vendor D", "Ended plan", 50, ends=date(2026, 1, 31))
    ledger(db, "Vendor E", "Hardware", 999, category="hardware")
    ledger(db, "Vendor F", "Removed plan", 70)
    db.execute("UPDATE fin_ledger SET removed_at = now() WHERE vendor = 'Vendor F'")
    subs = finance_usage.subscriptions(fin_db.FinanceStore(data), today)
    assert sorted(r["vendor"] for r in subs["rows"]) == ["Google", "Vendor A", "Vendor B", "Vendor C"]
    assert subs["total"] == pytest.approx(100 + 10 + 1)
    assert subs["unknown"] == 1  # the Google AI Pro placeholder
    api = client.get("/api/usage").json()
    assert api["subscriptions_month_usd"] == pytest.approx(111)
    assert api["subscriptions_unknown"] == 1
