"""Calendar Agenda and Scheduled jobs (tasks 1517, 2721): /calendar/agenda, recurring table, job page, task block."""
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, quota
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views.flow import local_tz

HX = {"HX-Request": "true"}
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


def now():
    return datetime.now(local_tz())


def at(days=0, hour=10, minute=0):
    """Eastern wall-clock time `days` from today, as ISO text."""
    base = now().replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days)
    return base.isoformat()


def sync(db, jobs, host="alpha", source="hermes", error=None):
    payload = None if jobs is None else json.dumps(jobs)
    db.execute("SELECT schedule_sync(%s, %s, %s::jsonb, %s)", (host, source, payload, error))


def job(key, **kw):
    base = {"job_key": key, "name": f"job {key}", "schedule": "every 5m", "kind": "script", "enabled": True}
    base.update(kw)
    return base


def new_task(data, title, assignee="worker", **dates):
    task_id = data.create({"title": title, "assignee": assignee})
    if dates:
        data._all("SELECT task_schedule(%s, 'tester', %s::jsonb) AS r", (task_id, json.dumps(dates)))
    return task_id


def page(client, url="/scheduled"):
    response = client.get(url)
    assert response.status_code == 200, response.text
    return response.text


def test_empty_state(client):
    sched = page(client, "/scheduled")
    assert "No recurring jobs" in sched and 'href="/calendar/agenda"' in sched
    ag = page(client, "/calendar/agenda")
    assert "Nothing in the next 14 days" in ag


def test_agenda_day_groups_in_order_overdue_and_empty_days_omitted(client, data, db):
    a = new_task(data, "start soon", start_after=at(1, 10))
    b = new_task(data, "due later", due_at=at(3, 9))
    c = new_task(data, "was due", due_at=at(-1, 9))
    d = new_task(data, "done already", due_at=at(-1, 8))
    data._all("UPDATE agent_tasks SET status = 'done' WHERE id = %s RETURNING id", (d,))
    sync(db, [job("os", name="one shot", one_shot=True, next_run_at=at(0, 23, 59), task_ids=[a])])
    html = page(client, "/calendar/agenda")
    labels = re.findall(r'<h2 class="ag-h">(?:<a[^>]*>)?([^<]+)(?:</a>)?</h2>', html)
    assert labels == ["Overdue", "Today", "Tomorrow",
                      f"{now() + timedelta(days=3):%a %b} {(now() + timedelta(days=3)).day}"]
    assert f'href="/task/{c}"' in html and "was due" in html and f'href="/task/{d}"' not in html
    assert "Starts 10:00" in html and f'href="/task/{a}"' in html and f'href="/task/{b}"' in html
    assert f'href="/task/{a}" title' in html  # chip of the one-shot job's linked task
    assert re.search(r'Hermes job 23:59.*?one shot', html, re.S)


def test_agenda_merges_same_day_start_and_due(client, data):
    tid = new_task(data, "same day task", start_after=at(2, 9, 20), due_at=at(2, 23, 59))
    other = new_task(data, "split days", start_after=at(3, 8, 15), due_at=at(4, 17, 0))
    html = page(client, "/calendar/agenda")
    assert html.count(f'href="/task/{tid}"') == 1
    assert "09:20, due 23:59" in html
    assert html.count(f'href="/task/{other}"') == 2
    assert "Starts 08:15" in html and "Due 17:00" in html


def test_agenda_show_menu_lane_filter_and_quota(client, data, db, monkeypatch):
    a = new_task(data, "alpha plan", assignee="alpha", start_after=at(1, 9, 0))
    b = new_task(data, "beta due", assignee="beta", due_at=at(2, 16, 0))
    sync(db, [job("daily", name="daily job", schedule="0 7 * * *", next_run_at=at(1, 7), last_run_at=at(0, 7))])
    weekly = {"at": datetime.fromisoformat(at(2, 20, 0)).astimezone(UTC),
              "provider": "Claude Max", "window": "weekly", "used_pct": 41.0}
    five_h = {"at": (datetime.now(UTC) + timedelta(minutes=30)),
              "provider": "Gemini (Antigravity)", "window": "5h", "used_pct": 12.0}
    monkeypatch.setattr(quota, "quota_events", lambda *a, **k: {"stale": False, "events": [weekly, five_h]})

    default_html = page(client, "/calendar/agenda")
    assert f"/task/{a}" in default_html and f"/task/{b}" in default_html
    assert "Claude Max weekly reset · 41 % used" in default_html
    assert "5h reset" not in default_html and "daily job" not in default_html

    beta_only = page(client, "/calendar/agenda?lane=beta")
    assert f"/task/{b}" in beta_only and f"/task/{a}" not in beta_only
    assert "Show · 1" in beta_only and 'title="Lane: beta (beta)"' in beta_only

    no_pd = page(client, "/calendar/agenda?show=quota")
    assert f"/task/{a}" not in no_pd and f"/task/{b}" not in no_pd
    assert "Claude Max weekly reset" in no_pd

    every_5h = page(client, "/calendar/agenda?show=done,running,plan,due,notable,every,quota,5h")
    assert "daily job" in every_5h and "Gemini (Antigravity) 5h reset · 12 % used" in every_5h
    assert "Show · 2" in every_5h


def test_only_jobs_rarer_than_daily_are_in_agenda(client, db):
    """Task 1550: nightly timers stay in /scheduled; weekly ones show in Agenda, also when not run since boot."""
    sync(db, [job("fast", name="fast job", next_run_at=at(0, 23, 50), last_run_at=at(0, 23, 45)),
              job("daily", name="daily job", schedule="0 7 * * *", next_run_at=at(1, 7), last_run_at=at(0, 7)),
              job("weekly", name="weekly job", schedule="0 7 * * 1", next_run_at=at(3, 7), last_run_at=at(-4, 7))])
    soon = (now() + timedelta(hours=5)).isoformat()
    sync(db, [job("nightly.timer", name="nightly timer", schedule="daily 02:30", next_run_at=soon),
              job("sunday.timer", name="sunday timer", schedule="Sun 05:30", next_run_at=at(3, 5, 30))],
         source="systemd-user")
    agenda = page(client, "/calendar/agenda")
    sched = page(client, "/scheduled")
    assert "weekly job" in agenda and "sunday timer" in agenda and "Timer 05:30" in agenda
    for name in ("fast job", "daily job", "nightly timer"):
        assert name not in agenda, name
    for name in ("fast job", "daily job", "weekly job", "nightly timer", "sunday timer"):
        assert name in sched, name


def test_scheduled_keeps_recurring_and_links_to_agenda(client, data, db):
    new_task(data, "start soon", start_after=at(1, 10))
    sync(db, [job("daily", name="daily job", schedule="0 7 * * *", next_run_at=at(1, 7), last_run_at=at(0, 7))])
    html = page(client, "/scheduled")
    assert 'href="/calendar/agenda"' in html
    assert "daily job" in html
    assert "start soon" not in html and 'id="next-h"' not in html


def test_agent_gated_label_and_failure_streak(client, db):
    sync(db, [job("g", name="gated", kind="agent-gated", last_status="error", failure_streak=3),
              job("p", name="paused one", enabled=False)])
    html = page(client)
    assert "3 failed in a row" in html and "paused</span>" in html
    assert "agent, wakes on change" not in html and "Hermes" not in html
    jid = db.execute("SELECT id FROM agent_schedules WHERE job_key = 'g'").fetchone()["id"]
    detail = page(client, f"/scheduled/{jid}")
    assert "<span>Source</span>" in detail and "Hermes" in detail
    assert "<span>Kind</span>" in detail and "agent, wakes on change" in detail


def test_summary_sentence_and_failed_section(client, db):
    sync(db, [job("ok1", name="healthy job", next_run_at=at(0, 23, 50))], host="alpha")
    sync(db, [job("ok2", name="other ok", next_run_at=at(1, 7, 0))], host="beta")
    all_ok = page(client)
    assert "<b>2 jobs</b> on 2 machines." in all_ok
    assert "All of the last runs worked." in all_ok
    assert 'id="fail-h"' not in all_ok

    sync(db, [job("ok1", name="healthy job", next_run_at=at(0, 23, 50)),
              job("bad1", name="broken job", schedule="30 */6 * * *", last_run_at=at(0, 6, 30),
                  last_status="error", failure_streak=2, next_run_at=at(0, 12, 30)),
              job("paused-bad", name="paused broken", enabled=False, last_status="error", failure_streak=4)],
         host="alpha")
    with_fail = page(client)
    assert "<b>4 jobs</b> on 2 machines." in with_fail
    assert '<b class="sfail">1 failed</b> in the last run.' in with_fail
    assert 'id="fail-h"' in with_fail
    fail_sec = with_fail.split('id="fail-h"')[1].split('id="mach-h"')[0]
    assert "broken job" in fail_sec and "2 failed in a row" in fail_sec
    assert "paused broken" not in fail_sec
    assert "healthy job" not in fail_sec


def test_paused_and_removed_jobs_are_never_failed(client, db):
    sync(db, [job("p", name="paused fail", enabled=False, last_status="error", failure_streak=3),
              job("r", name="removed fail", last_status="error", failure_streak=5)], host="alpha")
    sync(db, [job("p", name="paused fail", enabled=False, last_status="error", failure_streak=3)], host="alpha")
    html = page(client, "/scheduled?removed=1")
    assert "All of the last runs worked." in html
    assert 'id="fail-h"' not in html
    assert "1 paused" in html
    assert "1 failed" not in html


def test_machines_details_open_only_when_single_and_show_counts(client, db):
    sync(db, [job("a1", name="alpha ok", next_run_at=at(0, 23, 50)),
              job("a2", name="alpha fail", last_status="error", failure_streak=2),
              job("a3", name="alpha paused", enabled=False)], host="alpha")
    one = page(client)
    assert '<details class="smach" open>' in one
    assert "3 jobs" in one and "1 failed" in one and "1 paused" in one

    sync(db, [job("b1", name="beta ok", next_run_at=at(1, 7, 0))], host="beta")
    two = page(client)
    assert '<details class="smach">' in two
    assert '<details class="smach" open>' not in two


def test_cron_words_and_schedule_titles(client, db):
    from taskdesk.views.scheduled import cron_words

    assert cron_words("* * * * *") == "every minute"
    assert cron_words("*/15 * * * *") == "every 15 minutes"
    assert cron_words("0 * * * *") == "hourly"
    assert cron_words("15 * * * *") == "hourly at :15"
    assert cron_words("30 */6 * * *") == "every 6 hours at :30"
    assert cron_words("40 3 * * *") == "every day at 03:40"
    assert cron_words("30 9 * * 1") == "Mon at 09:30"
    assert cron_words("0 9 * * 1-5") == "Mon–Fri at 09:00"
    assert cron_words("0 9,13,17,21 * * *") == "every day at 09:00, 13:00, 17:00, 21:00"
    assert cron_words("8 9-21/2 * * *") == "every 2 hours from 09:00 to 21:00 at :08"
    assert cron_words("50 8-12/2 26 12 *") == "Dec 26, every 2 hours from 08:00 to 12:00 at :50"
    assert cron_words("every 5 min") is None
    assert cron_words("daily 02:30") is None

    sync(db, [job("c", name="cron job", schedule="30 */6 * * *"),
              job("w", name="word job", schedule="every 5 min")])
    html = page(client)
    assert 'title="every 6 hours at :30">30 */6 * * *</span>' in html
    assert '>every 5 min</span>' in html
    assert 'title="every 5 min"' not in html
    jid = db.execute("SELECT id FROM agent_schedules WHERE job_key = 'c'").fetchone()["id"]
    assert 'title="every 6 hours at :30">30 */6 * * *</span>' in page(client, f"/scheduled/{jid}")


def test_failed_host_line(client, db):
    sync(db, [job("a")])
    sync(db, None, error="ssh timeout")
    html = page(client)
    assert re.search(r"alpha</b> · Hermes: ssh timeout; showing what it had at \d\d:\d\d", html)
    assert "as of " in html


def test_one_warning_per_silent_host(client, db):
    """Task 1550: a part-time host that is off fails for every source: one line naming them, not one per source."""
    for source in ("hermes", "systemd", "systemd-user"):
        sync(db, None, host="gamma", source=source, error="no answer")
    html = page(client)
    assert html.count("shostwarn") == 1
    assert "gamma</b> · Hermes, systemd, systemd (user): no answer; nothing was read yet" in html


def test_removed_jobs_hidden_unless_asked(client, db):
    sync(db, [job("a", name="stays"), job("b", name="goes")])
    sync(db, [job("a", name="stays")])
    html = page(client)
    assert "goes" not in html and 'href="/scheduled?removed=1"' in html
    shown = page(client, "/scheduled?removed=1")
    assert re.search(r"<b>1 job</b> on 1 machine\.", " ".join(shown.split()))  # the removed one is listed, not counted
    assert "goes" in shown and re.search(r"removed [A-Z][a-z]{2} \d+", shown)


def test_job_page_escapes_the_prompt(client, db):
    t = 77
    sync(db, [job("a", name="the job", prompt="<script>alert(1)</script>\nline two", skills=["x"], task_ids=[t],
                  next_run_at=at(1), timezone="America/New_York")])
    jid = db.execute("SELECT id FROM agent_schedules").fetchone()["id"]
    html = page(client, f"/scheduled/{jid}")
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert '<pre class="sprompt">' in html and "the job" in html


def test_job_page_links_tasks_and_404(client, data, db):
    t = new_task(data, "linked task")
    sync(db, [job("a", task_ids=[t])])
    jid = db.execute("SELECT id FROM agent_schedules").fetchone()["id"]
    assert f'href="/task/{t}"' in page(client, f"/scheduled/{jid}")
    assert client.get("/scheduled/999999").status_code == 404
    assert client.get("/scheduled/99999999999999999999").status_code == 404


def test_task_page_shows_dates_and_jobs(client, data, db):
    t = new_task(data, "dated", start_after=at(2, 10), due_at=at(3, 9))
    late = new_task(data, "late", due_at=at(-1, 9))
    sync(db, [job("a", name="linked job", next_run_at=at(1), task_ids=[t])])
    jid = db.execute("SELECT id FROM agent_schedules").fetchone()["id"]
    html = client.get(f"/task/{t}", headers=HX).text
    assert "Planned start" in html and ", 10:00" in html and "Due" in html and ", 09:00" in html
    assert "overdue" not in html
    assert f'href="/scheduled/{jid}"' in html and "linked job" in html
    assert "overdue" in client.get(f"/task/{late}", headers=HX).text
    plain = client.get(f"/task/{new_task(data, 'plain')}", headers=HX).text
    assert "Planned start" not in plain and "Scheduled jobs" not in plain


def test_nav_and_no_forms(client, db):
    sync(db, [job("a", prompt="p")])
    jid = db.execute("SELECT id FROM agent_schedules").fetchone()["id"]
    for url in ("/scheduled", f"/scheduled/{jid}"):
        html = page(client, url)
        nav = re.findall(r'class="navlink" href="(/[\w/]+)"', html)
        assert nav == ["/live", "/finance/usage", "/calendar", "/tasks", "/wiki"] * 2
        assert re.search(r'<summary class="navlink" aria-current="page">.*?<span>More</span>', html, re.S)
        if url == "/scheduled":
            assert '<a href="/scheduled" aria-current="page">Scheduled jobs</a>' in html
        for form in re.findall(r"<form\b[^>]*>", html):
            assert 'action="/logout"' in form, form
    ag = page(client, "/calendar/agenda")
    assert 'href="/calendar" aria-current="page"' in ag
    assert 'aria-current="page">Agenda' in ag
    for form in re.findall(r"<form\b[^>]*>", ag):
        assert 'action="/logout"' in form, form


def test_only_removed_jobs_still_offers_the_link(client, db):
    """Review 1532: with nothing current, the empty state must still link to the removed jobs."""
    sync(db, [job("gone1", name="goes away")])
    sync(db, [])
    html = page(client)
    assert "No recurring jobs" in html and 'href="/scheduled?removed=1"' in html
    assert "goes away" in page(client, "/scheduled?removed=1")


def test_timer_and_launchd_job_pages(client, db):
    """Task 1550: systemd and launchd pages show unit / user / domain and the command, no Hermes-only fields."""
    sync(db, [job("backup.timer", name="Nightly backup", schedule="daily 02:30", scope="alpha",
                  script="/home/user/.local/bin/db-backup", next_run_at=at(1, 2, 30), last_status="success")],
         source="systemd-user")
    sync(db, [job("com.delta.yt-stats", name="com.delta.yt-stats", schedule="Mon 08:00", scope="gui",
                  script="/usr/bin/python3 snapshot.py", last_status="exit 0")], host="delta", source="launchd")
    ids = {r["source"]: r["id"] for r in db.execute("SELECT id, source FROM agent_schedules").fetchall()}
    timer = page(client, f"/scheduled/{ids['systemd-user']}")
    assert "<span>Unit</span>" in timer and "backup.timer" in timer and "<span>User</span>" in timer
    assert "<span>Command</span>" in timer and "/home/user/.local/bin/db-backup" in timer
    assert "not since boot" in timer
    for hermes_only in ("Profile", "Timezone", "Failure streak", "Skills", "Deliver", "Script"):
        assert f"<span>{hermes_only}</span>" not in timer, hermes_only
    assert ">Prompt</h2>" not in timer
    mac = page(client, f"/scheduled/{ids['launchd']}")
    assert "<span>Domain</span>" in mac and "<span>Unit</span>" not in mac and "/usr/bin/python3 snapshot.py" in mac
    assert mac.count("not recorded") == 2  # next and last run
    assert "not recorded · exit 0" in page(client)


def test_next_run_a_few_minutes_old_is_now(client, db):
    """Task 1550: rows are read every 5 minutes, so an every-minute timer's next run is often just past: "now"."""
    just = (now() - timedelta(minutes=4)).isoformat()
    long_ago = (now() - timedelta(hours=3)).isoformat()
    sync(db, [job("m.timer", name="minutely timer", next_run_at=just, last_run_at=just),
              job("s.timer", name="stuck timer", next_run_at=long_ago, last_run_at=long_ago)], source="systemd")
    section = page(client).split('id="mach-h"')[1]
    minutely = re.search(r"minutely timer.*?<span class=\"srow-next\">[^<]+</span>", section, re.S).group(0)
    stuck = re.search(r"stuck timer.*?<span class=\"srow-next\">[^<]+</span>", section, re.S).group(0)
    assert '<span class="srow-next">now</span>' in minutely
    assert re.search(r'<span class="srow-next">3h \d\dm ago</span>', stuck), "a long-missed run still shows"
    assert '<span class="smach-next">next now</span>' in section
    jid = db.execute("SELECT id FROM agent_schedules WHERE job_key = 'm.timer'").fetchone()["id"]
    assert "(now)" in page(client, f"/scheduled/{jid}")
