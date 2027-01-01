"""Usage view (task 2717; contract docs/PAGES.md): verdicts, elapsed/even/recent math, ordering, sentences,
sparkline geometry, missing/stale/empty readings, 'Where the week went' /list links, and Spend subscriptions."""
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, fin_db, finance_usage, quota, usage
from taskdesk.app import create_app
from taskdesk.auth import set_password
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from tests.test_usage import NOW, Fetch, PrometheusDownFetch

EAST = ZoneInfo("America/New_York")
LAN = ("10.0.0.34", 50000)  # privacy: allow (an example LAN address)
PUBLIC = ("8.8.8.8", 50000)
CSS = Path(__file__).resolve().parent.parent / "taskdesk" / "static" / "css" / "finance_usage.css"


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


def make_client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    return app


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    app = make_client(data, tmp_path, monkeypatch)
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def ledger(db, vendor, item, amount, cadence="month", category="subscription", starts=date(2026, 1, 1), ends=None):
    db.execute(
        "INSERT INTO fin_ledger (kind, category, vendor, item, amount_usd, cadence, starts_on, ends_on, source,"
        " created_by) VALUES ('cost', %s, %s, %s, %s, %s, %s, %s, 'test', 'owner')",
        (category, vendor, item, amount, cadence, starts, ends))


def add_done_task(db, project, cost, done_at, title="t", kind="task"):
    if project:
        db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                   (project, project.title()))
    tid = db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, cost_usd, worker, size, kind)"
        " VALUES ('t', 'alpha', %s, 'b', 'done', %s, %s, 'Claude Code Sonnet', 'M', %s) RETURNING id",
        (title, project, cost, kind)).fetchone()["id"]
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 't', 'done', %s)",
               (tid, done_at))
    return tid


def use(monkeypatch, fetch, hist=None):
    real = usage.usage
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch_=None: real(NOW, fetch))
    if hist is not None:
        monkeypatch.setattr(usage, "history", lambda now=None, fetch_=None: hist)
    else:
        monkeypatch.setattr(usage, "history", lambda now=None, fetch_=None: {})


# ── Pure functions: elapsed, even, recent ─────────────────────────────

def test_window_span_and_elapsed():
    now = datetime(2026, 12, 21, 12, 0, tzinfo=EAST)
    # 5 h: 2 h left => 60% gone
    r5, p5 = finance_usage.window_span("claude", "5 h", now + timedelta(hours=2), now, EAST)
    assert p5 == timedelta(hours=5)
    assert finance_usage.window_elapsed(r5, p5, now) == pytest.approx(0.6)
    # 7 days: 3.5 d left => 50% gone
    r7, p7 = finance_usage.window_span("claude", "Weekly", now + timedelta(days=3, hours=12), now, EAST)
    assert p7 == timedelta(days=7)
    assert finance_usage.window_elapsed(r7, p7, now) == pytest.approx(0.5)
    # Calendar month: Dec 21 12:00 out of 31 days => 20.5 / 31
    rm, pm = finance_usage.window_span("actions", "Minutes", None, now, EAST)
    assert rm == datetime(2027, 1, 1, 0, 0, tzinfo=EAST)
    assert pm == timedelta(days=31)
    assert finance_usage.window_elapsed(rm, pm, now) == pytest.approx(20.5 / 31)
    # Storage level: no reset
    rs, ps = finance_usage.window_span("actions", "Storage", None, now, EAST)
    assert (rs, ps) == (None, None)
    assert finance_usage.window_elapsed(rs, ps, now) is None


def test_even_and_recent_projections():
    now = datetime(2026, 12, 21, 12, 0, tzinfo=EAST)
    resets = now + timedelta(days=4)
    period = timedelta(days=7)
    assert finance_usage.even_projection(60.0, 0.5) == pytest.approx(120.0)
    assert finance_usage.even_projection(60.0, None) is None
    assert finance_usage.even_projection(None, 0.5) is None
    # 3% per day over last 48h -> 55 + 3*4 = 67%
    pts = [(now - timedelta(hours=48), 49.0), (now - timedelta(hours=24), 52.0), (now, 55.0)]
    assert finance_usage.recent_projection(55.0, resets, period, pts, now) == pytest.approx(67.0)
    # Windows under 48 h get no recent projection
    assert finance_usage.recent_projection(70.0, now + timedelta(hours=2), timedelta(hours=5), pts, now) is None
    # Samples before the current window reset are ignored
    resets_new = now + timedelta(days=6)  # started 24h ago
    pts_reset = [(now - timedelta(hours=48), 90.0), (now - timedelta(hours=24), 0.0), (now, 20.0)]
    assert finance_usage.recent_projection(20.0, resets_new, period, pts_reset, now) == pytest.approx(140.0)
    # The first sample after the reset can still show the old window's 82.6 %: it must not flatten the rate to 0
    pts_lag = [(now - timedelta(hours=24), 82.6), (now - timedelta(hours=23, minutes=45), 0.2), (now, 20.0)]
    assert finance_usage.recent_projection(20.0, resets_new, period, pts_lag, now) == pytest.approx(140.0, abs=1)
    # Empty history -> None
    assert finance_usage.recent_projection(55.0, resets, period, [], now) is None


# ── Verdict table: one test per row + missing / stale / empty ─────────

@pytest.mark.parametrize(("used", "elapsed", "even", "recent", "expected"), [
    (62.0, 0.43, 144.0, 118.0, ("Runs out early", "amber", 118.0)),
    (92.0, 0.60, 153.0, None, ("Runs out early", "red", 153.0)),
    (90.0, 0.50, 180.0, 140.0, ("Runs out early", "red", 140.0)),
    (55.0, 0.43, 128.0, 67.0, ("Slowing down", "green", 67.0)),
    (40.0, 0.50, 80.0, 85.0, ("On pace", "green", 80.0)),
    (12.0, 0.06, 200.0, None, ("Just reset", "grey", None)),
    (80.0, None, None, None, ("Nearly full", "amber", None)),
    (95.0, None, None, None, ("Nearly full", "red", None)),
    (40.0, None, None, None, ("Fine", "green", None)),
    (100.0, 0.43, 235.0, 235.0, ("Used up", "red", None)),
    (99.5, 0.99, 100.5, 99.9, ("Used up", "red", None)),  # shown as 100%
    (99.4, 0.60, 165.0, None, ("Runs out early", "red", 165.0)),
    (100.0, None, None, None, ("Full", "red", None)),
])
def test_verdict_table(used, elapsed, even, recent, expected):
    assert finance_usage.window_verdict(used, elapsed, even, recent) == expected


def test_stale_and_missing_give_no_verdict():
    assert finance_usage.window_verdict(95.0, 0.5, 190.0, 180.0, stale=True) == (None, "stale", None)
    assert finance_usage.window_verdict(None, 0.5, None, None, stale=False) == (None, "stale", None)


# ── Ordering and headline sentence ────────────────────────────────────

def test_row_order():
    rows = [
        {"name": "Fine level", "colour": "green", "verdict": "Fine", "even": None, "used": 40.0},
        {"name": "Just reset", "colour": "grey", "verdict": "Just reset", "even": 200.0, "used": 12.0},
        {"name": "Amber", "colour": "amber", "verdict": "Runs out early", "even": 115.0, "used": 61.0},
        {"name": "Slowing", "colour": "green", "verdict": "Slowing down", "even": 128.0, "used": 55.0},
        {"name": "Red", "colour": "red", "verdict": "Runs out early", "even": 153.0, "used": 92.0},
        {"name": "Gone", "colour": "red", "verdict": "Used up", "even": 101.0, "used": 100.0},
        {"name": "On pace", "colour": "green", "verdict": "On pace", "even": 80.0, "used": 40.0},
        {"name": "Stale", "colour": "stale", "verdict": None, "even": None, "used": 70.0},
    ]
    ordered = [r["name"] for r in sorted(rows, key=finance_usage.row_order_key)]
    assert ordered == ["Gone", "Red", "Amber", "Slowing", "On pace", "Fine level", "Just reset", "Stale"]


def test_verdict_sentences():
    tz = EAST
    now = datetime(2026, 12, 21, 14, 30, tzinfo=tz)
    main_ok = {"name": "Claude Max (week)", "colour": "green", "stale": False, "used": 40.0, "read_at": now}
    watch_a = {"name": "Claude/GPT (week)", "colour": "amber", "stale": False, "used": 61.0, "read_at": now, "acc": ""}
    watch_b = {"name": "GitHub storage", "colour": "amber", "stale": False, "used": 85.0, "read_at": now, "acc": "org"}
    # Main fine, watch A and B
    assert finance_usage.verdict_sentence(
        [main_ok, watch_a, watch_b], ok=True, main_row=main_ok, main_name="Claude Max", now=now, tz=tz
    ) == "Claude Max is fine. Watch Claude/GPT (week) and GitHub storage."
    # All fine
    assert finance_usage.verdict_sentence(
        [main_ok], ok=True, main_row=main_ok, main_name="Claude Max", now=now, tz=tz
    ) == "All fine."
    # Main itself in watch
    main_bad = {"name": "Claude Max (week)", "colour": "red", "stale": False, "used": 92.0, "read_at": now, "acc": ""}
    assert finance_usage.verdict_sentence(
        [main_bad, watch_b], ok=True, main_row=main_bad, main_name="Claude Max", now=now, tz=tz
    ) == "Watch Claude Max (week) and GitHub storage."
    # Old reading
    old_t = datetime(2026, 12, 21, 14, 5, tzinfo=tz)
    stale_row = {"name": "Claude Max (week)", "colour": "stale", "stale": True, "used": 40.0, "read_at": old_t}
    assert finance_usage.verdict_sentence(
        [stale_row], ok=True, main_row=stale_row, main_name="Claude Max", now=now, tz=tz, read_at=old_t
    ) == "No reading since 14:05"
    # Prometheus down
    assert finance_usage.verdict_sentence([], ok=False, main_row=None, main_name="Claude Max", now=now, tz=tz) == \
        "No reading"


def test_sentence_tells_what_is_used_up_apart_from_what_to_watch():
    now = datetime(2026, 12, 21, 14, 30, tzinfo=EAST)

    def row(name, colour, used, verdict, back=None):
        return {"name": name, "colour": colour, "stale": False, "used": used, "verdict": verdict, "back": back,
                "read_at": now, "acc": ""}

    def say(*rows):
        return finance_usage.verdict_sentence(rows, ok=True, main_row=rows[0], main_name="Claude Max", now=now, tz=EAST)

    main = row("Claude Max (week)", "green", 40.0, "On pace")
    gone = row("Claude/GPT (week)", "red", 100.0, "Used up", "Tue 08:09")
    full = row("GitHub storage", "red", 100.0, "Full")
    near = row("GitHub minutes", "amber", 85.0, "Runs out early", "Fri 00:00")
    assert say(main, gone, near) == ("Claude Max is fine. Claude/GPT (week) is used up, back Tue 08:09."
                                     " Watch GitHub minutes.")
    assert say(main, full) == "Claude Max is fine. GitHub storage is full."
    main_gone = row("Claude Max (week)", "red", 100.0, "Used up", "in 2 h")
    assert say(main_gone) == "Claude Max (week) is used up, back in 2 h."


# ── Sparkline geometry ────────────────────────────────────────────────

def test_sparkline_geometry():
    pts = [(NOW - timedelta(days=7), 0.0), (NOW - timedelta(days=3.5), 50.0), (NOW, 100.0)]
    sp = finance_usage.sparkline(pts, NOW, "sp-1")
    assert sp is not None
    assert sp["line"] == "M2.0 35.0L75.0 19.0L148.0 3.0"
    assert sp["cx"] == "148.0" and sp["cy"] == "3.0"
    assert finance_usage.sparkline([], NOW, "sp-2") is None


# ── Where the week went + /list done_since ────────────────────────────

def test_where_the_week_went_and_list_links(client, db, data, monkeypatch):
    use(monkeypatch, Fetch())
    # Weekly reset in INSTANT is 1797997200 UTC = 2026-12-23T04:00:00Z -> last reset = 2026-12-16T04:00:00Z
    last_reset = datetime.fromtimestamp(1797997200, UTC) - timedelta(days=7)
    # Before reset (same calendar day, 1 h earlier): must NOT count!
    add_done_task(db, "p1", 50.0, last_reset - timedelta(hours=1), title="too early")
    # 7 projects + no-project after reset -> top 6 + "2 others"
    for idx, cost in enumerate([40, 30, 20, 15, 10, 8, 5]):
        add_done_task(db, f"p{idx}", float(cost), last_reset + timedelta(hours=idx + 1), title=f"done {idx}")
    add_done_task(db, "p0", 10.0, last_reset + timedelta(hours=20), title="done p0 second")
    add_done_task(db, None, 2.0, last_reset + timedelta(hours=10), title="done no proj")
    # Non-task row must not count
    add_done_task(db, "p0", 99.0, last_reset + timedelta(hours=5), title="admin", kind="admin")

    ctx = finance_usage.context(fin_db.FinanceStore(data), None, NOW, lanes=())
    week = ctx["week"]
    assert week["total"] == pytest.approx(50 + 30 + 20 + 15 + 10 + 8 + 5 + 2)
    assert [p["label"] for p in week["parts"]] == ["P0", "P1", "P2", "P3", "P4", "P5", "2 others"]
    assert week["parts"][0]["usd"] == pytest.approx(50.0) and week["parts"][0]["rows"] == 2
    assert week["parts"][-1]["usd"] == pytest.approx(7.0) and week["parts"][-1]["rows"] == 2

    # Every part links to /list with the exact same count and sum
    for part in week["parts"]:
        q = {k: v[0] for k, v in parse_qs(urlparse(part["href"]).query).items()}
        f = Filters(
            project=q.get("project"),
            kind=q.get("kind"),
            state=q.get("state"),
            costed=q.get("costed") == "1",
            done_since=datetime.fromisoformat(q["done_since"]),
        )
        rows = data.tasks(f, limit=100)
        assert len(rows) == part["rows"]
        assert sum(float(r["cost_usd"]) for r in rows) == pytest.approx(part["usd"])
        resp = client.get(part["href"])
        assert resp.status_code == 200
        assert "Done since" in resp.text

    # Bad done_since value is dropped on /list
    assert "Done since" not in client.get("/list?done_since=not-a-date").text


# ── Page rendering & removed sections ─────────────────────────────────

def test_page_renders_reimagined_usage(client, db, monkeypatch):
    hist = {"Claude weekly": [(NOW - timedelta(days=3), 20.0), (NOW, 73.1)]}
    use(monkeypatch, Fetch(), hist)
    page = client.get("/finance/usage")
    assert page.status_code == 200, page.text
    html = page.text
    assert "finance_usage.css" in html
    assert 'href="/finance">Spend</a>' in html
    assert 'class="u-sentence"' in html
    assert 'class="u-key"' in html
    assert 'class="u-spark"' in html
    assert 'id="finance-projects"' not in html
    for removed in ("At a glance", "<h2>Last 7 days</h2>", "u-hist-svg", "Subscriptions", "Activity",
                    "Antigravity runs", "Fleet-wide: the project selection"):
        assert removed not in html
    assert "<form" not in html.split('class="fin-main fin-usage"')[1]


def test_prometheus_down_and_empty_reading(client, db, monkeypatch):
    use(monkeypatch, PrometheusDownFetch())
    html = client.get("/finance/usage").text
    assert "No reading: Prometheus did not answer" in html
    assert "No reading" in html

    class EmptyFetch:
        def __call__(self, url: str) -> dict:
            return {"status": "success", "data": {"resultType": "vector", "result": []}}

    use(monkeypatch, EmptyFetch())
    empty_html = client.get("/finance/usage").text
    assert "No reading" in empty_html


def test_timed_window_without_reset_time_is_not_a_level(data, monkeypatch):
    card = usage.Allowance(key="claude_gpt", name="Antigravity Claude/GPT", read_at=NOW, windows=[
        usage.Window("5 h", None), usage.Window("Weekly", 96.0)])
    monkeypatch.setattr(usage, "usage", lambda now=None: usage.Usage(True, [card], {}, NOW))
    monkeypatch.setattr(usage, "history", lambda now=None: {})
    rows = {r["label"]: r for r in finance_usage.context(fin_db.FinanceStore(data), None, NOW, lanes=())["rows"]}
    assert [r["sub"] for r in rows.values()] == ["reset time not known"] * 2
    assert [r["verdict"] for r in rows.values()] == [None, None]
    assert rows["5 h"]["meaning"] == "no reading" and rows["Weekly"]["meaning"] == ""


def test_stale_reading_shows_no_verdict_and_no_reading_since(client, db, monkeypatch):
    real = usage.usage
    real_context = finance_usage.context
    late = NOW.replace(day=28)  # so late in the month the fresh GitHub minutes (69 %) are on pace
    monkeypatch.setattr(finance_usage, "context", lambda store, sel, **kw: real_context(store, sel, late, **kw))
    monkeypatch.setattr(usage, "history", lambda now=None, fetch_=None: {})
    # 30 min old: Claude & Antigravity stale (>15 min), Actions still fresh (<4 h)
    old_30m = NOW + timedelta(minutes=30)
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch_=None: real(old_30m, Fetch()))
    quota._cache.clear()
    html_30m = client.get("/finance/usage").text
    assert "No reading for Claude Max since" in html_30m
    assert "Runs out early" not in html_30m
    # 5 h old: every allowance is stale
    old_5h = NOW + timedelta(hours=5)
    monkeypatch.setattr(usage, "usage", lambda now=None, fetch_=None: real(old_5h, Fetch()))
    quota._cache.clear()
    html_5h = client.get("/finance/usage").text
    assert "No reading since" in html_5h
    assert "Nearly full" not in html_5h and "On pace" not in html_5h


def test_usage_css_has_no_hex_or_rgb():
    text = CSS.read_text()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", text)
    assert not re.search(r"\brgba?\(", text)


def test_lan_open_and_public_redirects(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_OPEN_LAN", "1")
    set_password(tmp_path, "correct-horse-battery")
    app = make_client(data, tmp_path, monkeypatch)
    use(monkeypatch, Fetch())
    assert TestClient(app, client=LAN).get("/finance/usage", follow_redirects=False).status_code == 200
    resp = TestClient(app, client=PUBLIC).get("/finance/usage", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/login")


def test_subscriptions_helper_and_spend_page(client, db, data, monkeypatch):
    """Subscriptions helper feeds both /api/usage and Spend (templates/finance/spend.html)."""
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
    assert subs["unknown"] == 1
    api = client.get("/api/usage").json()
    assert api["subscriptions_month_usd"] == pytest.approx(111)
    assert api["subscriptions_unknown"] == 1

    spend_html = client.get("/finance").text
    assert "What I pay a month" in spend_html
    assert "Subscriptions and accounts" in spend_html and "Hardware" in spend_html
    assert "Monthly plan" in spend_html and "Yearly plan" in spend_html and "One-off fee" in spend_html
    assert "Ended plan" not in spend_html and "Removed plan" not in spend_html
    assert spend_html.index("What I pay a month") < spend_html.index("How this is computed")
