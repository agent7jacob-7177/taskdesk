"""Calendar month view and /api/calendar (task 1564). Throwaway schema; quota is patched (no network)."""
import json
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, quota
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views import calendar as cal
from taskdesk.views.flow import local_tz

NO_QUOTA = {"stale": False, "events": []}


@pytest.fixture
def data(db, schema, test_dsn):
    db.execute("TRUNCATE agent_schedules, agent_schedule_hosts")
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    yield database
    database.close()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: NO_QUOTA)
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    app.dependency_overrides[deps.csrf_protect] = lambda: None
    return TestClient(app)


def today() -> date:
    return datetime.now(local_tz()).date()


def at(day: date, hour=12, minute=0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=local_tz())


def ym(day: date) -> str:
    return f"{day:%Y-%m}"


def task(db, title="t", assignee="alpha", status="queued", project=None, start_after=None, due_at=None):
    if project:
        db.execute("INSERT INTO agent_projects (key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (project, project))
    return db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, start_after, due_at) "
        "VALUES ('tester', %s, %s, 'b', %s, %s, %s, %s) RETURNING id",
        (assignee, title, status, project, start_after, due_at)).fetchone()["id"]


def done(db, day: date, hour=12, **kw):
    tid = task(db, status="done", **kw)
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 'tester', 'done', %s)",
               (tid, at(day, hour)))
    return tid


def sync(db, jobs, host="alpha", source="hermes"):
    db.execute("SELECT schedule_sync(%s, %s, %s::jsonb, NULL)", (host, source, json.dumps(jobs)))


def job(key, **kw):
    return {"job_key": key, "name": f"job {key}", "schedule": "x", "kind": "script", "enabled": True, **kw}


def page(client, url):
    r = client.get(url)
    assert r.status_code == 200, r.text
    return r.text


def cell(html, day: date) -> str:
    pattern = (
        rf'<div class="mc [^"]*" data-date="{day.isoformat()}">(.*?)'
        rf'(?=<div class="mc |\s*</div>\s*<div class="leg")'
    )
    m = re.search(pattern, html, re.S)
    assert m, f"no cell for {day}"
    return m.group(0)


def past_day() -> date:
    return today() - timedelta(days=2)


def future_day(days=60) -> date:
    return today() + timedelta(days=days)


def test_api_shape(client, db):
    d = past_day()
    done(db, d, assignee="alpha-main", project="ops")
    done(db, d, 13, assignee="beta", project="books")
    done(db, d, 14, assignee="beta", project="books")
    tid = task(db, title="Plan me", status="hold", start_after=at(future_day(3), 9))
    due = task(db, title="Due me", due_at=at(future_day(3), 20))
    running = task(db, status="running")
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 'tester', 'claimed', %s)",
               (running, datetime.now(UTC) - timedelta(minutes=5)))
    occ = [at(future_day(2), 5, 30).isoformat()]
    sync(db, [job("w", name="weekly one", next_run_at=occ[0], detail={"freq": "weekly", "occurrences": occ}),
              job("h", name="busy", detail={"freq": "high", "runs_per_day": 1250}),
              job("d", name="nightly", detail={"freq": "daily", "occurrences": [at(future_day(1), 2).isoformat()]})])
    start, end = at(today() - timedelta(days=3), 0), at(today() + timedelta(days=4), 0)
    body = client.get("/api/calendar", params={"from": start.isoformat(), "to": end.isoformat(),
                                               "granularity": "hour"}).json()
    assert set(body) == {"now", "tz", "days", "runs", "events", "jobs", "quota", "live"}
    assert body["tz"] == "America/New_York" and body["quota"] == {"stale": False}
    day = next(x for x in body["days"] if x["day"] == d.isoformat())
    assert day["done"] == 3 and day["by_lane"] == {"beta": 2, "alpha-main": 1}
    assert day["top_projects"] == ["books", "ops"]
    kinds = {(e["kind"], e["task_id"], e["job_id"] is not None) for e in body["events"]}
    assert ("plan", tid, False) in kinds and ("due", due, False) in kinds
    assert {e["kind"] for e in body["events"]} >= {"plan", "due", "weekly", "daily"}
    assert {(j["freq"], j["runs_per_day"], j["ok"]) for j in body["jobs"]} == {("daily", 1, True), ("high", 1250, True)}
    assert [r["id"] for r in body["runs"]] == [running] and body["runs"][0]["running"] is True
    assert body["runs"][0]["end"] is None and body["live"]["running"] == 1
    # day granularity has no runs; the lane limits tasks
    window = {"from": start.isoformat(), "to": end.isoformat()}
    only = client.get("/api/calendar", params={**window, "lane": "beta"}).json()
    assert only["runs"] == [] and only["days"][0]["by_lane"] == {"beta": 2}


def test_api_rejects_bad_ranges(client):
    assert client.get("/api/calendar?from=nonsense").status_code == 400
    assert client.get("/api/calendar?granularity=minute").status_code == 400
    assert client.get("/api/calendar?from=2026-12-01&to=2026-11-01").status_code == 400
    assert client.get("/api/calendar?from=2026-12-01&to=2027-06-01&granularity=hour").status_code == 400
    assert client.get("/api/calendar").status_code == 200


def test_month_page_past_cell(client, db):
    d = past_day()
    for _ in range(3):
        done(db, d, assignee="alpha-main", project="ops")
    done(db, d, assignee="beta", project="books")
    html = page(client, f"/calendar/month/{ym(d)}")
    c = cell(html, d)
    assert re.search(
        rf'<a class="mc-cnt best" href="/list\?done_on={d.isoformat()}" title="[^"]*">4 done, a {d:%B} high</a>', c
    )
    assert f"done_on={d.isoformat()}&amp;assignee=alpha-main" in c and "flex:3;background:var(--g-0)" in c
    assert "flex:1;background:var(--g-1)" in c and "--h:20%" in c
    assert "ops, books" not in c  # top projects removed from past cell
    assert f'href="/calendar/day/{d.isoformat()}"' in c
    assert 'aria-current="page">Month' in html and 'aria-disabled' not in html and "coming next" not in html
    assert '<div class="mh wkh">Week</div>' not in html and 'class="wk' not in html


def test_today_cell_and_strip(client, db):
    t = today()
    done(db, t, 1, assignee="alpha", project="ops")
    future_today = datetime.now(local_tz()) + timedelta(minutes=20)
    if future_today.date() == t:
        start_tid = task(db, title="Start later today", status="hold", start_after=future_today)
    else:
        start_tid = None
    running_tid = task(db, title="Live running", assignee="beta", status="running")
    quiet_tid = task(db, title="Quiet running", assignee="gamma", status="running")
    db.execute("UPDATE agent_tasks SET updated_at = now() - interval '4 hours' WHERE id = %s", (quiet_tid,))
    # Owner's next 3 due dates from open tasks (excludes done, cancelled, past-due, and non-owner)
    due_ids = [task(db, title=f"Owner due {i}", assignee="owner", due_at=at(future_day(i + 1), 17)) for i in range(4)]
    task(db, title="Owner done", assignee="owner", status="done", due_at=at(future_day(1), 12))
    task(db, title="Owner overdue", assignee="owner", due_at=at(past_day(), 12))
    task(db, title="Agent due", assignee="beta", due_at=at(future_day(1), 10))
    occ = [at(t, 23, 55).isoformat()] if datetime.now(local_tz()).hour < 23 else []
    if occ:
        sync(db, [job("d", name="late daily", detail={"freq": "daily", "occurrences": occ})])
    html = page(client, "/calendar")
    c = cell(html, t)
    assert 'class="mc today' in c and " · Today" in c
    assert "done so far" not in c and "queued" not in c
    if occ:
        assert "1 job" in c
    if start_tid:
        assert "1 start" in c
    strip = html.split('class="ctoday"')[1].split("</section>")[0]
    assert f"{t:%a, %b} {t.day}" in strip
    assert f'<a href="/list?done_on={t.isoformat()}">1 done</a>' in strip
    assert f"#{running_tid}" in strip and "Live running" in strip
    assert f"#{quiet_tid}" not in strip and "Quiet running" not in strip
    if start_tid:
        assert "Start later today" in strip
    for tid in due_ids[:3]:
        assert f"/task/{tid}" in strip
    assert f"/task/{due_ids[3]}" not in strip
    assert "Owner done" not in strip and "Owner overdue" not in strip and "Agent due" not in strip
    assert f'aria-label="{t:%B %Y}"' in html


def test_today_strip_on_week_and_day_only_when_holding_today(client, db):
    t = today()
    running_tid = task(db, title="Active task", assignee="beta", status="running")
    for url in (f"/calendar/week/{t.isoformat()}", f"/calendar/day/{t.isoformat()}"):
        html = page(client, url)
        assert 'class="ctoday"' in html and f"#{running_tid}" in html
        assert "Nothing starts today" in html and "Nothing due soon" in html
    other_month = (t.replace(day=1) - timedelta(days=2))
    other_week = week_start() - timedelta(days=7)
    other_day = t - timedelta(days=2)
    for url in (f"/calendar/month/{ym(other_month)}", f"/calendar/week/{other_week.isoformat()}",
                f"/calendar/day/{other_day.isoformat()}"):
        assert 'class="ctoday"' not in page(client, url)


def test_future_chips_cap_and_more(client, db):
    d = future_day()
    for i in range(5):
        task(db, title=f"Due {i}", due_at=at(d, 8 + i))
    task(db, title="Start", status="hold", start_after=at(d, 7))
    html = page(client, f"/calendar/month/{ym(d)}")
    c = cell(html, d)
    assert len(re.findall(r'class="cchip ', c)) == 3 and "+3 more" in c
    assert c.index("Start") < c.index("Due 0")  # sorted by time
    # "Due" off: only the planned start is left
    c2 = cell(page(client, f"/calendar/month/{ym(d)}?show=done,plan"), d)
    assert "Start" in c2 and "Due 0" not in c2 and "more" not in c2
    # past days never show chips
    assert 'class="cchip' not in cell(page(client, f"/calendar/month/{ym(past_day())}"), past_day())


def test_same_day_start_and_due_is_one_entry(client, db):
    d = future_day(4)
    task(db, title="Same day task", status="hold", start_after=at(d, 9, 20), due_at=at(d, 23, 59))
    html = page(client, f"/calendar/month/{ym(d)}")
    c = cell(html, d)
    assert len(re.findall(r'class="cchip ', c)) == 1
    assert "09:20 (due 23:59)" in c and "Same day task" in c


def test_jobs_chips_and_high_frequency_are_not_chips(client, db):
    d = future_day()
    weekly = [at(d, 5, 30).isoformat()]
    sync(db, [job("w", name="weekly housekeeping", next_run_at=weekly[0],
                  detail={"freq": "weekly", "occurrences": weekly}),
              job("once", name="one off", one_shot=True, next_run_at=at(d, 10).isoformat(),
                  detail={"freq": "once", "occurrences": [at(d, 10).isoformat()]}),
              job("n", name="nightly job", detail={"freq": "daily", "occurrences": [at(d, 2).isoformat()]}),
              job("hi", name="every minute", detail={"freq": "high", "runs_per_day": 1250}),
              job("hr", name="hourly thing", detail={"freq": "hourly", "occurrences": [at(d, 3).isoformat()]})])
    url = f"/calendar/month/{ym(d)}"
    html = page(client, url)
    c = cell(html, d)
    assert "2 jobs" in c
    assert "one off" in c and 'class="cchip once"' in c
    assert "weekly housekeeping" not in c
    for hidden in ("nightly job", "every minute", "hourly thing"):
        assert hidden not in html, hidden
    every = page(client, url + "?show=every")
    ec = cell(every, d)
    assert "↻ 1 daily · ~1.3k timer runs" in ec and 'class="cchip' not in ec
    assert "nightly job" not in every


def test_quota_chip_and_stale_path(client, db, monkeypatch):
    d = future_day()
    ev = {"at": at(d, 20).astimezone(UTC), "provider": "Claude Max", "window": "weekly", "used_pct": 33.0}
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: {"stale": False, "events": [ev]})
    html = page(client, f"/calendar/month/{ym(d)}")
    assert "Claude Max weekly reset · 33 % used" in cell(html, d) and "quota data unavailable" not in html
    assert "Claude Max weekly" not in page(client, f"/calendar/month/{ym(d)}?show=done")
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: {"stale": True, "events": []})
    stale = page(client, f"/calendar/month/{ym(d)}")
    assert "quota data unavailable" in stale and "Claude Max" not in stale


def test_filters_lane_and_navigation(client, db):
    d = past_day()
    done(db, d, assignee="alpha-main")
    done(db, d, assignee="beta")
    default_html = page(client, f"/calendar/month/{ym(d)}")
    assert re.search(r'<summary class="btn sm"[^>]*>Show</summary>', default_html)
    html = page(client, f"/calendar/month/{ym(d)}?lane=beta")
    c = cell(html, d)
    assert "1 done" in c and "assignee=beta" in c and "alpha-main" not in c
    assert "Show · 1" in html and 'title="Lane: beta (beta)"' in html
    two = page(client, f"/calendar/month/{ym(d)}?show=done,running,plan,due,notable,every,quota&lane=beta")
    assert "Show · 2" in two
    # Show menu contains links that work without JS and keep the lane
    pop = html.split('class="menu-pop showpop"')[1].split("</details>")[0]
    assert "<a " in pop and "lane=beta" in pop
    assert "Planned starts and due dates" in pop and "Weekly quota resets" in pop
    assert "Routine jobs, every run" in pop and "5-hour quota resets" in pop
    first = date(d.year, d.month, 1)
    prev = (first - timedelta(days=1))
    assert f"/calendar/month/{ym(prev)}?lane=beta" in html
    assert page(client, "/calendar/month/2026-12?show=none")
    assert client.get("/calendar/month/2026-13").status_code == 404
    assert client.get("/calendar/month/abc").status_code == 404


def test_legend_shows_only_lanes_in_month(client, db):
    d = past_day()
    done(db, d, assignee="beta")
    html = page(client, f"/calendar/month/{ym(d)}")
    leg = html.split('class="leg"')[1].split("</div>")[0]
    assert "beta" in leg
    assert "alpha-main" not in leg and "gamma" not in leg
    assert "Stronger colour = more finished" in leg
    assert "starts" in leg and "due" in leg and "quota resets" in leg


def test_done_filter_matches_cell_count(client, data, db):
    d = past_day()
    for lane in ("alpha-main", "alpha-main", "beta"):
        done(db, d, assignee=lane)
    other = done(db, d - timedelta(days=1), assignee="beta")  # another day
    reopened = done(db, d, assignee="beta")
    db.execute("UPDATE agent_tasks SET status = 'queued' WHERE id = %s", (reopened,))  # no longer done: not counted
    html = page(client, f"/calendar/month/{ym(d)}")
    c = cell(html, d)
    n = int(re.search(r'<a class="mc-cnt[^"]*" href="/list\?[^"]*" title="[^"]*">(\d+) done', c).group(1))
    assert n == 3
    link = re.search(r'<a class="mc-cnt[^"]*" href="(/list\?done_on=[^"]*)" title', c).group(1).replace("&amp;", "&")
    listing = page(client, link)
    assert re.search(rf'id="tab-all"[^>]*>All <span class="n">{n}</span>', listing)
    assert f"#{other}" not in listing and "Finished on" in listing
    for lane, count in (("alpha-main", 2), ("beta", 1)):
        seg = re.search(rf'<a href="(/list\?done_on=[^"]*assignee={lane}[^"]*)"', c).group(1).replace("&amp;", "&")
        assert re.search(rf'id="tab-all"[^>]*>All <span class="n">{count}</span>', page(client, seg))
    from taskdesk.db import Filters
    assert data.counts(Filters(done_on=d))["all"] == n
    assert page(client, "/list?done_on=garbage")  # ignored, no error


def test_page_has_no_forms_or_write_links(client, db):
    done(db, past_day())
    for url in ("/calendar", f"/calendar/month/{ym(future_day())}?show=every"):
        html = page(client, url)
        assert [f for f in re.findall(r"<form\b[^>]*>", html) if 'action="/logout"' not in f] == []
        assert "<button" not in html.split('class="cal"')[1].split("</main>")[0]
    assert client.post("/calendar").status_code == 405
    assert client.post("/api/calendar").status_code == 405


def test_nav_has_calendar_between_planned_and_tasks(client):
    html = page(client, "/calendar")
    nav = re.findall(r'class="navlink" href="(/[\w/]+)"', html)
    assert nav == ["/live", "/finance/planned", "/calendar", "/tasks", "/wiki"] * 2
    assert 'href="/calendar" aria-current="page"' in html
    assert nav.count("/calendar") == 2  # sidebar and phone nav


def test_parse_show():
    assert cal.parse_show(None) == cal.DEFAULT_SHOW and cal.parse_show("none") == frozenset()
    assert cal.parse_show("done,every,bogus") == {"done", "every"}
    assert cal.show_param(cal.DEFAULT_SHOW) is None and cal.show_param(frozenset()) == "none"


def test_five_hour_quota_resets_require_5h_flag(client, db, monkeypatch):
    now = datetime.now(UTC)
    past = {"at": now - timedelta(minutes=1), "provider": "Claude Max", "window": "5h", "used_pct": None}
    soon = {"at": now + timedelta(minutes=5), "provider": "Gemini (Antigravity)", "window": "5h", "used_pct": 4.0}
    future = {"at": now + timedelta(days=1, hours=2), "provider": "Gemini (Antigravity)",
              "window": "5h", "used_pct": 4.0}
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: {"stale": False, "events": [past, soon, future]})
    default = page(client, "/calendar")
    assert "5h reset" not in default
    enabled = page(client, "/calendar?show=done,running,plan,due,notable,quota,5h")
    assert "Claude Max 5h reset" not in enabled  # past 5h reset is not shown on month
    assert "Gemini (Antigravity) 5h reset" in enabled


# ---- Week and Day (tasks 1565, 1566) ----------------------------------------------------------------------------


def week_start() -> date:
    """The Sunday that starts this week (weeks run Sunday to Saturday, task 1622)."""
    return today() - timedelta(days=(today().weekday() + 1) % 7)


def run(db, start: datetime, end: datetime | None, lane="beta", title="run", cost=None):
    """A task run: a claimed event at *start*, a done event at *end* (None = still running)."""
    tid = task(db, title=title, assignee=lane, status="done" if end else "running")
    event = "INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 'tester', %s, %s)"
    db.execute(event, (tid, "claimed", start))
    if end:
        db.execute(event, (tid, "done", end))
    if cost is not None:
        db.execute("UPDATE agent_tasks SET cost_usd = %s WHERE id = %s", (cost, tid))
    return tid


def lane_block(html: str, key: str) -> str:
    stop = r'(?=<div class="tl-row |<div class="tl-nowbox|</div>\s*</div>\s*<div class="leg)'
    m = re.search(rf'<div class="tl-row tl-lane" data-lane="{key}">(.*?){stop}', html, re.S)
    assert m, f"no lane {key}"
    return m.group(0)


def test_week_start_is_sunday():
    assert cal.week_start(date(2026, 12, 13)) == date(2026, 12, 13)  # a Sunday is its own week start
    assert cal.week_start(date(2026, 12, 14)) == date(2026, 12, 13)
    assert cal.week_start(date(2026, 12, 19)) == date(2026, 12, 13)  # Saturday closes the week
    assert cal.week_start(date(2026, 12, 20)) == date(2026, 12, 20)


def test_week_route_normalises_to_sunday(client):
    wed = week_start() + timedelta(days=3)
    html = page(client, f"/calendar/week/{wed.isoformat()}")
    assert f'href="/calendar/week/{(week_start() - timedelta(days=7)).isoformat()}" aria-label="Previous week"' in html
    assert f'href="/calendar/week/{(week_start() + timedelta(days=7)).isoformat()}" aria-label="Next week"' in html
    assert 'aria-current="page">Week' in html
    ticks = re.findall(r'class="tl-tk" style="left:[\d.]+%">(\w{3}) ', html)
    assert ticks == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    assert "Dec 13 – 19, 2026" in page(client, "/calendar/week/2026-12-19")
    assert "Nov 29 – Dec 5, 2026" in page(client, "/calendar/week/2026-12-01")
    assert client.get("/calendar/week/nonsense").status_code == 404
    assert client.get("/calendar/day/2026-13-01").status_code == 404


def test_week_run_lands_in_its_lane(client, db):
    m = week_start()
    tid = run(db, at(m, 1), at(m, 3), lane="beta")
    run(db, at(m, 1), at(m, 3), lane="owner")
    html = page(client, f"/calendar/week/{m.isoformat()}")
    mine = lane_block(html, "beta")
    found = re.findall(r'class="tl-bar([^"]*)" href="/task/(\d+)" style="left:([\d.]+)%;width:([\d.]+)%', mine)
    assert [int(f[1]) for f in found] == [tid]
    left, width = float(found[0][2]), float(found[0][3])
    assert 0 <= left < 100 and 0 < width <= 100 - left
    assert abs(left - 100 / 7 / 24) < 0.01 and abs(width - 100 / 7 / 12) < 0.01  # 01:00, two hours of seven days
    assert 'href="/list?assignee=beta"' in mine and "1 run<" in mine
    assert f"/task/{tid}" not in lane_block(html, "owner")


def test_week_running_bar_is_striped_and_ends_at_now(client, db):
    tid = run(db, datetime.now(local_tz()) - timedelta(minutes=5), None)
    html = page(client, f"/calendar/week/{week_start().isoformat()}")
    assert re.search(rf'class="tl-bar run[^"]*" href="/task/{tid}"', html)
    assert 'class="tl-now"' in html and "now " in html


def test_week_packing_caps_tracks_and_counts_stacked(client, db):
    m = week_start()
    ids = [run(db, at(m, 1), at(m, 3), title=f"overlap {i}") for i in range(9)]
    html = page(client, f"/calendar/week/{m.isoformat()}")
    block = lane_block(html, "beta")
    assert len(re.findall(r'class="tl-bar', block)) == 7 and "+2 stacked" in block
    assert len(ids) == 9 and "height:7" not in block and "top:46px" in block and "top:53px" not in block
    # the day view allows 6 tracks of 17 px
    d = page(client, f"/calendar/day/{m.isoformat()}")
    if m != today():
        assert len(re.findall(r'class="tl-bar', lane_block(d, "beta"))) == 6 and "+3 stacked" in d


def test_week_run_from_before_the_window_is_clipped(client, db):
    m = week_start()
    tid = run(db, at(m - timedelta(days=1), 22), at(m, 2))
    html = page(client, f"/calendar/week/{m.isoformat()}")
    assert re.search(rf'class="tl-bar clip" href="/task/{tid}" style="left:0(\.0+)?%', html)


def test_week_job_rows_high_band_ticks_and_chips(client, db):
    d = today() + timedelta(days=1)
    occ = [at(d, 2).isoformat()]
    sync(db, [job("hi", name="every minute", detail={"freq": "high", "runs_per_day": 1250}),
              job("hi2", name="every 5", detail={"freq": "high", "runs_per_day": 100}),
              job("n", name="nightly job", detail={"freq": "daily", "occurrences": occ}),
              job("w", name="weekly housekeeping", next_run_at=occ[0], detail={"freq": "weekly", "occurrences": occ})])
    html = page(client, f"/calendar/week/{d.isoformat()}")
    band = re.search(r'<div class="tl-row tl-job" data-row="band">(.*?)</div>\s*</div>', html, re.S).group(1)
    assert "≈ 1,350 runs/day · all ok" in band and "tl-jt" not in band
    ticks = re.search(r'data-row="ticks">(.*?)</div>\s*</div>', html, re.S).group(1)
    assert "tl-jt fut" in ticks and "nightly job" in ticks and "tl-band" not in ticks
    chips = re.search(r'data-row="chips">(.*?)</div>\s*</div>', html, re.S).group(1)
    assert "weekly housekeeping" in chips and "tl-jc weekly" in chips
    assert "weekly housekeeping" not in ticks


def test_week_markers_plan_and_due(client, db):
    d = week_start() + timedelta(days=6)
    task(db, title="Planned", assignee="beta", status="hold", start_after=at(d, 9))
    task(db, title="Due late", assignee="beta", due_at=at(d, 22))
    html = page(client, f"/calendar/week/{d.isoformat()}")
    block = lane_block(html, "beta")
    plan = re.search(r'class="tl-mk plan([^"]*)" href="/task/\d+" style="left:([\d.]+)%;top:(\d+)px"', block)
    due = re.search(r'class="tl-mk due([^"]*)" href="/task/\d+" style="left:([\d.]+)%;top:(\d+)px"', block)
    assert plan and due and int(due.group(3)) > int(plan.group(3))  # due markers on the second track
    assert "flip" in due.group(1)  # 22:00 on Saturday is within 20 % of the right edge
    assert "flip" not in plan.group(1) or float(plan.group(2)) > 80


def test_week_subscriptions_row_with_past_event_and_stale(client, db, monkeypatch):
    now = datetime.now(UTC)
    past = {"at": now - timedelta(minutes=30), "provider": "Claude Max", "window": "5h", "used_pct": None}
    soon = {"at": now + timedelta(minutes=30), "provider": "Gemini (Antigravity)", "window": "5h", "used_pct": 4.0}
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: {"stale": False, "events": [past, soon]})
    day = (now.astimezone(local_tz())).date()
    html = page(client, f"/calendar/week/{day.isoformat()}")
    subs = re.search(r'data-row="subs">(.*?)</div>\s*</div>', html, re.S).group(1)
    assert "Claude Max 5h reset" in subs and re.search(r'class="tl-qm[^"]*\bpast\b', subs)
    # a past reset right before now gets its label on the left, so it never crosses the now line
    assert re.search(r'class="tl-qm flip past"', subs)
    assert "Gemini (Antigravity) 5h reset · 4 % used" in subs and "quota data unavailable" not in subs
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: {"stale": True, "events": []})
    stale = page(client, f"/calendar/week/{day.isoformat()}")
    assert stale.count("quota data unavailable") == 1 and "tl-qm" not in stale.split('data-row="subs"')[1]
    assert 'data-row="subs"' not in page(client, f"/calendar/week/{day.isoformat()}?show=done")


def test_week_summary_cards(client, db):
    m = week_start()
    run(db, at(m, 1), at(m, 1, 10), cost=0.5)
    run(db, at(m, 2), at(m, 2, 30), cost=1.25, lane="owner")
    run(db, datetime.now(local_tz()) - timedelta(minutes=3), None)
    task(db, title="soon", due_at=datetime.now(local_tz()) + timedelta(minutes=20))
    html = page(client, f"/calendar/week/{m.isoformat()}")
    cards = dict((t, b) for b, t in re.findall(r"<div><b>([^<]*)</b><small>([^<]*)</small></div>", html))
    assert cards == {"finished this week": "2", "median run": "20 min", "running now": "1", "dated items ahead": "1",
                     "API cost recorded": "$1.75"}


def test_day_today_window_is_12h_back_24h_ahead(client, db):
    now = datetime.now(local_tz())
    start, end = cal.day_window(now.date(), now)
    assert end - start == timedelta(hours=36) and (now - start) == timedelta(hours=12)
    other = today() + timedelta(days=3)
    s2, e2 = cal.day_window(other, now)
    assert (s2.hour, s2.minute, e2 - s2) == (0, 0, timedelta(hours=24)) and s2.date() == other
    html = page(client, f"/calendar/day/{today().isoformat()}")
    assert 'aria-current="page">Day' in html and "Coming up" in html and "tl-day" in html
    assert re.search(r'class="tl-now" style="left:33\.3\d*%"', html)  # 12 h of 36 h
    assert 'tl-tkend' in html  # window end label flush right


def test_day_bar_labels_and_other_date_window(client, db):
    d = today() - timedelta(days=2)
    tid = run(db, at(d, 1), at(d, 9), title="Long one")
    short = run(db, at(d, 12), at(d, 12, 5), title="Tiny")
    html = page(client, f"/calendar/day/{d.isoformat()}")
    assert f"<span>#{tid} Long one</span>" in html and f"#{short} Tiny</span>" not in html
    assert 'class="tl-now"' not in html and "tl-fut" not in html  # a past date has no now line and no hatching
    assert "00:00" in html and "03:00" in html and "21:00" in html


def test_day_agenda_groups_by_day_and_has_hint(client, db, monkeypatch):
    d3 = today() + timedelta(days=3)
    due = task(db, title="Due in three days", due_at=at(d3, 20))
    task(db, title="Planned tomorrow", status="hold", start_after=at(today() + timedelta(days=1), 9))
    task(db, title="Beyond eight", due_at=at(today() + timedelta(days=9), 9))
    sync(db, [job("w", name="weekly thing", next_run_at=at(d3, 5).isoformat(),
                  detail={"freq": "weekly", "occurrences": [at(d3, 5).isoformat()]}),
              job("n", name="nightly", detail={"freq": "daily", "occurrences": [at(d3, 2).isoformat()]})])
    html = page(client, f"/calendar/day/{today().isoformat()}")
    agenda = html.split('<aside class="card agenda"')[1]
    assert agenda.count("<h4>") >= 2 and "Tomorrow" in agenda and f"{d3:%a %b} {d3.day}" in agenda
    assert f'href="/task/{due}"' in agenda and "Planned tomorrow" in agenda and "weekly thing" in agenda
    assert "Beyond eight" not in agenda and "nightly" not in agenda
    day_block = agenda.split(f"{d3:%a %b} {d3.day}")[1]
    assert day_block.index("weekly thing") < day_block.index("Due in three days")  # sorted by time within the day
    assert "Comment on a task “do this Fri 9am” to put it here" in agenda
    # a past date's agenda still starts from now
    past = page(client, f"/calendar/day/{(today() - timedelta(days=3)).isoformat()}")
    assert "Due in three days" in past.split('<aside class="card agenda"')[1]


def test_switcher_is_the_same_link_set_on_all_views(client, db):
    t = today()
    urls = {"month": "/calendar", "week": f"/calendar/week/{t.isoformat()}",
            "day": f"/calendar/day/{t.isoformat()}", "agenda": "/calendar/agenda"}
    navs, tops = {}, {}
    for key, url in urls.items():
        html = page(client, url)
        nav = re.search(r'<nav class="cviews".*?</nav>', html, re.S).group(0)
        assert nav.count("<a ") == 4 and "<span" not in nav and "aria-disabled" not in nav
        navs[key] = re.sub(r'href="[^"]*"', 'href=""', re.sub(r' aria-current="page"', "", nav))
        top = re.search(r'<header class="topbar">.*?</header>', html, re.S).group(0)
        tops[key] = re.findall(r'<(\w+)[^>]*class="([^"]*)"', re.sub(r'<b class="range">.*?</b>', "", top))
        assert re.search(rf'aria-current="page">{key.title()}<', html)
    assert navs["month"] == navs["week"] == navs["day"] == navs["agenda"]
    assert tops["month"] == tops["week"] == tops["day"]


def test_week_and_day_have_no_forms_or_posts(client, db):
    t = today().isoformat()
    for url in (f"/calendar/week/{t}", f"/calendar/day/{t}", f"/calendar/week/{t}?lane=beta&show=none"):
        html = page(client, url)
        assert [f for f in re.findall(r"<form\b[^>]*>", html) if 'action="/logout"' not in f] == []
        assert "<button" not in html.split('class="cal ')[1].split("</main>")[0]
    assert client.post(f"/calendar/week/{t}").status_code == 405
    assert client.post(f"/calendar/day/{t}").status_code == 405


def test_lane_filter_limits_week_rows(client, db):
    m = week_start()
    run(db, at(m, 1), at(m, 2), lane="beta")
    run(db, at(m, 1), at(m, 2), lane="owner")
    html = page(client, f"/calendar/week/{m.isoformat()}?lane=beta")
    assert 'data-lane="beta"' in html and 'data-lane="owner"' not in html
    assert f"week/{(m + timedelta(days=7)).isoformat()}?lane=beta" in html
    assert f'href="/calendar/day/{m.isoformat()}?lane=beta"' in html


def test_subscriptions_keep_every_marker_when_labels_do_not_fit(client, db, monkeypatch):
    now = datetime.now(UTC)
    evs = [{"at": now - timedelta(hours=h), "provider": "Claude Max", "window": "5h", "used_pct": None}
           for h in range(1, 40, 5)]
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: {"stale": False, "events": evs})
    day = (now.astimezone(local_tz())).date()
    html = page(client, f"/calendar/week/{day.isoformat()}")
    subs = re.search(r'data-row="subs">(.*?)</div>\s*</div>', html, re.S).group(1)
    in_week = [e for e in evs if e["at"].astimezone(local_tz()).date() >= cal.week_start(day)]
    assert subs.count('class="tl-qm') == len(in_week)


def test_month_grid_runs_sunday_to_saturday(client):
    # The owner (task 1622): weeks run Sunday to Saturday. Nov 2026 starts on a Sunday, Oct 2026 ends on a Saturday.
    for month, first, last in (("2026-10", "2026-09-27", "2026-10-31"), ("2026-11", "2026-11-01", "2026-12-05"),
                               ("2026-12", "2026-11-29", "2027-01-02")):
        html = page(client, f"/calendar/month/{month}")
        assert re.findall(r'<div class="mh">(\w+)</div>', html) == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        dates = re.findall(r'<div class="mc [^"]*" data-date="([\d-]+)">', html)
        assert (dates[0], dates[-1]) == (first, last) and len(dates) % 7 == 0
        assert all(date.fromisoformat(d).weekday() == 6 for d in dates[::7])  # every row starts on a Sunday


def test_phone_next_seven_days_and_no_calendar_js(client, db):
    d1 = today() + timedelta(days=1)
    task(db, title="Tomorrow due", due_at=at(d1, 16))
    html = page(client, "/calendar")
    assert "calendar.js" not in html
    assert client.get("/static/js/calendar.js").status_code == 404
    assert html.index('class="ctoday"') < html.index('class="cal-next7"') < html.index('class="mwrap"')
    cards = re.findall(r'<section class="cal-daycard">(.*?)</section>', html, re.S)
    assert len(cards) == 7
    assert f"{d1:%a %b} {d1.day}" in cards[0] and "Tomorrow due" in cards[0]
    assert "Nothing planned" in cards[1]


def test_a_task_and_its_lane_copy_on_one_day_are_one_entry(client, db):
    due = at(today() + timedelta(days=1), 17)
    main = task(db, title="Tidy the shed", assignee="alpha-main", due_at=due)
    copy = task(db, title="Tidy the shed (build)", assignee="beta", due_at=due)
    later = task(db, title="Paint the shed (build)", assignee="beta", due_at=due + timedelta(days=1))
    db.execute("UPDATE agent_tasks SET parent_id = %s WHERE id IN (%s, %s)", (main, copy, later))

    def shown(url):
        return {e["task_id"] for e in client.get(url).json()["events"] if e["kind"] == "due"}

    span = f"/api/calendar?from={today()}&to={today() + timedelta(days=5)}"
    assert shown(span) == {main, later}
    assert shown(span + "&lane=beta") == {copy, later}  # the main task is filtered out: the copy stands for it
    html = page(client, "/calendar/agenda")
    assert f'/task/{main}"' in html and f'/task/{later}"' in html and f'/task/{copy}"' not in html


def test_the_week_card_counts_what_the_today_strip_lists(client, db):
    task(db, title="At work", assignee="beta", status="running")
    quiet = task(db, title="Quiet since long", assignee="gamma", status="running")
    db.execute("UPDATE agent_tasks SET updated_at = now() - interval '4 hours' WHERE id = %s", (quiet,))
    html = page(client, f"/calendar/week/{today()}")
    listed = html.split("Running now", 1)[1].split("Starts today", 1)[0].count('class="ct-row"')
    assert f"<b>{listed}</b><small>running now</small>" in html
