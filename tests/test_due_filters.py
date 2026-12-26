"""Planned start and due date on the board, list and task panel, and the list's date filters (task 1518)."""
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def make(data, db, title, due=None, start=None, status=None):
    tid = data.create({"title": title, "assignee": "worker"})
    if start is not None:
        changes = json.dumps({"start_after": (datetime.now(UTC) + start).isoformat()})
        db.execute("SELECT task_schedule(%s, 'tester', %s::jsonb)", (tid, changes))
    if due is not None:
        db.execute("UPDATE agent_tasks SET due_at = now() + %s WHERE id = %s", (due, tid))
    if status:
        db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, tid))
    return tid


@pytest.fixture
def rows(data, db):
    return {
        "late": make(data, db, "late", due=timedelta(days=-3)),
        "late_done": make(data, db, "late done", due=timedelta(days=-3), status="done"),
        "soon": make(data, db, "soon", due=timedelta(days=4)),
        "far": make(data, db, "far", due=timedelta(days=20)),
        "sched": make(data, db, "sched", start=timedelta(days=3), due=timedelta(days=10)),
        "plain": make(data, db, "plain"),
    }


def ids(page):
    return {int(i) for i in re.findall(r'<tr id="row-(\d+)"', page)}


def chip_count(page, label):
    return int(re.search(rf"{label} \((\d+)\)", page).group(1))


def row(page, tid):
    return re.search(rf'<tr id="row-{tid}".*?</tr>', page, re.S).group(0)


def card(page, tid):
    return re.search(rf'<article class="card[^>]*data-id="{tid}".*?</article>', page, re.S).group(0)


def test_db_filters_return_matching_rows(data, rows):
    got = lambda **f: {r["id"] for r in data.tasks(Filters(**f))}  # noqa: E731
    assert got(due="overdue") == {rows["late"]}
    assert got(due="7d") == {rows["soon"]}
    assert got(scheduled=True) == {rows["sched"]}
    counts = data.date_counts(Filters())
    assert counts == {"overdue": 1, "7d": 1, "scheduled": 1}


def test_list_filters_and_chip_counts_match(client, rows):
    for query, key, label in (("due=overdue", "late", "Overdue"), ("due=7d", "soon", "Due in 7 days"),
                              ("scheduled=1", "sched", "Scheduled")):
        page = client.get(f"/list?{query}").text
        assert ids(page) == {rows[key]}
        assert chip_count(page, label) == 1
    assert len(ids(client.get("/list").text)) == len(rows)


def test_list_shows_starts_pill_and_due_column(client, rows):
    page = client.get("/list").text
    assert "<th scope=\"col\">Due</th>" in page
    assert re.search(r"Starts \w{3} \d\d:\d\d", row(page, rows["sched"]))
    assert 'class="late"' in row(page, rows["late"]) and ">Overdue<" in row(page, rows["late"])
    assert "Overdue" not in row(page, rows["late_done"])
    assert 'class="du"' in row(page, rows["plain"])


def test_board_card_note_and_due_chip(client, rows):
    page = client.get("/board").text
    assert re.search(r'data-hold="scheduled"[^>]*>.*?<b class="hn">1</b>', page, re.S)
    late = card(page, rows["late"])
    assert 'class="due late"' in late and ">overdue<" in late
    assert re.search(r">due \w{3}<", card(page, rows["soon"]))
    assert re.search(r">due \w{3} \d+<", card(page, rows["far"]))
    assert 'class="due' not in card(page, rows["plain"])
    done = client.get(f"/task/{rows['late_done']}").text
    assert "overdue" not in done


def test_far_start_shows_a_date(client, data, db):
    tid = make(data, db, "far start", start=timedelta(days=30))
    assert re.search(r'data-hold="scheduled"[^>]*>.*?<b class="hn">1</b>', client.get("/board").text, re.S)
    assert re.search(r"Starts [A-Z][a-z]{2} \d+<", client.get("/list").text)
    assert f"#{tid}" in client.get("/list?state=hold&hold=scheduled").text


def test_panel_pill_and_scheduled_overdue_link(client, data, db, rows):
    panel = client.get(f"/task/{rows['sched']}").text
    assert re.search(r"Starts \w{3} \d\d:\d\d", panel) and "Planned start" in panel
    page = client.get("/calendar/agenda").text
    assert 'href="/list?due=overdue"' in page


def test_date_chips_hide_at_zero_unless_switched_on(client, data, db):
    """No "Overdue (0)" clutter in the filter bar; a chip that is on stays, so it can be switched off."""
    make(data, db, "soon only", due=timedelta(days=4))
    page = client.get("/list").text
    assert "Due in 7 days (1)" in page
    assert "Overdue (" not in page and "Scheduled (" not in page
    on = client.get("/list?due=overdue").text
    assert "Overdue (0)" in on
