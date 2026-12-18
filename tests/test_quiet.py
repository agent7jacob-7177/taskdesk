"""Task 1016: the quiet badge and the "Quiet only" filter on the board."""
import re

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner", quiet_hours=2))
    yield database
    database.close()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def interactive(data, db, title, started_ago="5 hours", status="running"):
    tid = data.create({"title": title, "assignee": "alpha"})
    db.execute("UPDATE agent_tasks SET status = %s, lease_until = NULL, claimed_by = 'alpha',"
               " started_at = now() - %s::interval WHERE id = %s", (status, started_ago, tid))
    # create() logged a 'created' event just now; the task was started (and created) earlier.
    db.execute("UPDATE agent_task_events SET at = now() - %s::interval WHERE task_id = %s", (started_ago, tid))
    return tid


def event(db, tid, ago):
    db.execute("INSERT INTO agent_task_events (task_id, kind, actor, at) VALUES (%s, 'commented', 'alpha',"
               " now() - %s::interval)", (tid, ago))


def idle(data, tid, **kw):
    for rows in data.board(Filters(**kw)).values():
        for row in rows:
            if row["id"] == tid:
                return row["idle_hours"]
    raise AssertionError(f"{tid} not on the board")


def test_silent_interactive_task_is_quiet(data, db):
    tid = interactive(data, db, "silent")
    assert idle(data, tid) == 5


def test_recent_activity_is_not_quiet(data, db):
    tid = interactive(data, db, "chatty")
    event(db, tid, "10 minutes")
    assert idle(data, tid) is None


def test_old_event_counts_from_the_last_one(data, db):
    tid = interactive(data, db, "old events", started_ago="9 hours")
    event(db, tid, "7 hours")
    event(db, tid, "3 hours")
    assert idle(data, tid) == 3


def test_dispatcher_lease_is_never_quiet(data, db):
    tid = interactive(data, db, "lane")
    db.execute("UPDATE agent_tasks SET lease_until = now() + interval '5 minutes' WHERE id = %s", (tid,))
    assert idle(data, tid) is None


def test_threshold_edge(data, db):
    just_under = interactive(data, db, "under", started_ago="1 hour 59 minutes")
    just_over = interactive(data, db, "over", started_ago="2 hours 1 minute")
    assert idle(data, just_under) is None
    assert idle(data, just_over) == 2


def test_legacy_queued_with_started_at(data, db):
    tid = interactive(data, db, "legacy", status="queued")
    assert idle(data, tid) == 5


def test_plain_queued_task_is_not_quiet(data, db):
    tid = data.create({"title": "waiting", "assignee": "alpha"})
    assert idle(data, tid) is None


def test_badge_renders(client, data, db):
    tid = interactive(data, db, "silent", started_ago="3 hours 30 minutes")
    html = client.get("/board").text
    assert re.search(r'<span class="quiet" title="No activity for 3 h">quiet 3h</span>', html)
    assert f'data-id="{tid}"' in html


def test_no_badge_on_fresh_task(client, data, db):
    tid = interactive(data, db, "fresh")
    event(db, tid, "1 minute")
    assert 'class="quiet"' not in client.get("/board").text


def test_quiet_filter_shows_only_quiet(client, data, db):
    quiet = interactive(data, db, "silent")
    fresh = interactive(data, db, "fresh")
    event(db, fresh, "1 minute")
    other = data.create({"title": "todo", "assignee": "alpha"})
    everything = client.get("/board").text
    assert all(f'data-id="{t}"' in everything for t in (quiet, fresh, other))
    html = client.get("/board?quiet=1").text
    assert f'data-id="{quiet}"' in html
    assert f'data-id="{fresh}"' not in html and f'data-id="{other}"' not in html
    assert 'name="quiet" value="1" checked' in html
    partial = client.get("/board/columns?quiet=1").text
    assert f'data-id="{quiet}"' in partial and f'data-id="{fresh}"' not in partial
    assert "quiet=1" in partial  # the poll keeps the filter


def test_quiet_hours_from_env(monkeypatch):
    assert Settings().quiet_hours == 2
    monkeypatch.setenv("TASKDESK_QUIET_HOURS", "6")
    assert Settings().quiet_hours == 6
