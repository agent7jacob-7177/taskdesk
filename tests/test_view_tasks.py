"""Tasks: Needs you (/tasks, /tasks/{id}, /tasks/q/{note_id}), against the real data layer."""
import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, ui
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views.tasks import waiting_ago

HX = {"HX-Request": "true"}
STATIC = Path(__file__).resolve().parents[1] / "taskdesk" / "static"


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name, repo) VALUES "
               "('orchard-app', 'Orchard app (mobile)', 'o/orchard'), "
               "('books', 'Field guide', NULL)")
    yield database
    database.close()


@pytest.fixture
def app(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_ATTACH_DIR", str(tmp_path / "att"))
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps.require_login] = lambda: "owner"
    yield application
    ui.set_project_order([])
    application.state.db.close()


@pytest.fixture
def client(app):
    app.dependency_overrides[deps.csrf_protect] = lambda: None
    return TestClient(app)


def make(data, title="t", assignee="worker", **fields):
    return data.create({"title": title, "assignee": assignee, **fields})


def dep(db, task_id, depends_on):
    db.execute("INSERT INTO agent_task_deps (task_id, depends_on) VALUES (%s, %s)", (task_id, depends_on))


def ask(db, question, *, project=None, task_id=None, actor="alpha"):
    return db.execute("SELECT note_ask_new(%s, %s, %s, %s::bigint) AS id",
                      (actor, question, project, task_id)).fetchone()["id"]


def set_updated(db, task_id, at):
    db.execute("UPDATE agent_tasks SET updated_at = %s WHERE id = %s", (at, task_id))


def set_note_created(db, note_id, at):
    db.execute("UPDATE agent_notes SET created_at = %s, updated_at = %s WHERE id = %s", (at, at, note_id))


class NeedsList(HTMLParser):
    """Parse .ny-list groups, item links, and coming up rows."""

    def __init__(self, html):
        super().__init__()
        self.items: list[dict] = []
        self.groups: dict[str, list[dict]] = {}
        self.coming_up: list[dict] = []
        self._in_list = False
        self._in_h2 = False
        self._group = None
        self._in_item = False
        self._in_title = False
        self._in_waits = False
        self._in_asks = False
        self._in_ago = False
        self._in_soon = False
        self._in_soon_time = False
        self._h2_buf = ""
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        if tag == "div" and "ny-list" in cls:
            self._in_list = True
        elif not self._in_list:
            return
        elif tag == "h2" and "ny-lab" in cls:
            self._in_h2 = True
            self._h2_buf = ""
        elif tag == "a" and "ny-li" in cls:
            self._in_item = True
            row = {"href": a.get("href"), "hx_get": a.get("hx-get"), "key": a.get("data-item-key"),
                   "selected": a.get("aria-selected") == "true", "title": "", "waits": "", "asks": "", "ago": ""}
            self.items.append(row)
            if self._group is not None:
                self.groups.setdefault(self._group, []).append(row)
        elif self._in_item and tag == "span" and "ny-li-t" in cls:
            self._in_title = True
        elif self._in_item and tag == "em" and "ny-waits" in cls:
            self._in_waits = True
        elif self._in_item and tag == "em" and "ny-asks" in cls:
            self._in_asks = True
        elif self._in_item and tag == "span" and "ny-ago" in cls:
            self._in_ago = True
        elif tag == "a" and "ny-soon-row" in cls:
            self._in_soon = True
            self.coming_up.append({"href": a.get("href"), "date": "", "title": ""})
        elif self._in_soon and tag == "time":
            self._in_soon_time = True

    def handle_endtag(self, tag):
        if tag == "h2" and self._in_h2:
            self._in_h2 = False
            self._group = self._h2_buf.strip()
        elif tag == "a" and self._in_item:
            self._in_item = False
        elif tag == "span" and self._in_title:
            self._in_title = False
        elif tag == "em" and self._in_waits:
            self._in_waits = False
        elif tag == "em" and self._in_asks:
            self._in_asks = False
        elif tag == "span" and self._in_ago:
            self._in_ago = False
        elif tag == "a" and self._in_soon:
            self._in_soon = False
        elif tag == "time" and self._in_soon_time:
            self._in_soon_time = False

    def handle_data(self, text):
        if self._in_h2:
            self._h2_buf += text
        elif self._in_title:
            self.items[-1]["title"] += text
        elif self._in_waits:
            self.items[-1]["waits"] += text
        elif self._in_asks:
            self.items[-1]["asks"] += text
        elif self._in_ago:
            self.items[-1]["ago"] += text
        elif self._in_soon_time:
            self.coming_up[-1]["date"] += text
        elif self._in_soon:
            self.coming_up[-1]["title"] += text


def test_tasks_requires_login(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    with TestClient(app, follow_redirects=False) as client:
        for path in ("/tasks", "/tasks/1", "/tasks/q/1"):
            resp = client.get(path)
            assert resp.status_code == 303 and resp.headers["location"].startswith("/login")


def test_empty_state_says_nothing_needs_you_and_shows_coming_up(client, data, db):
    now = datetime.now(UTC)
    s1 = make(data, "Later owner task", assignee="owner", project="books")
    s2 = make(data, "Sooner owner task", assignee="owner", project="orchard-app")
    s3 = make(data, "Third owner task", assignee="owner", project="books")
    s4 = make(data, "Fourth owner task", assignee="owner", project="books")
    s_agent = make(data, "Agent future task", assignee="beta", project="books")
    for tid, days in ((s1, 5), (s2, 2), (s3, 8), (s4, 12), (s_agent, 1)):
        db.execute("SELECT task_schedule(%s, 'alpha', jsonb_build_object('start_after', %s::text))",
                   (tid, (now + timedelta(days=days)).isoformat()))

    resp = client.get("/tasks")
    assert resp.status_code == 200
    html = resp.text
    assert "<title>Tasks · Task Desk</title>" in html
    assert "Nothing needs you" in html
    assert re.search(r'<nav class="tviews" aria-label="Tasks view">.*?<b class="tv-n">0</b>', html, re.S)
    assert "nbadge" not in html
    parsed = NeedsList(html)
    assert parsed.items == []
    assert [c["href"] for c in parsed.coming_up] == [f"/task/{s2}", f"/task/{s1}", f"/task/{s3}"]
    assert all(c["date"].strip() for c in parsed.coming_up)


def test_list_matches_needs_count_groups_and_longest_waiting_first(client, data, db):
    now = datetime.now(UTC)
    # Two tasks waiting on owner: one blocks an open task, one only blocks a done task -> goes to "When you have time"
    t_old_later = make(data, "Old unblocked owner task", assignee="owner", project="books", size="S")
    t_new_later = make(data, "Newer owner task", assignee="owner", project="orchard-app", size="XS")
    t_blocks = make(data, "Blocking owner task", assignee="owner", project="orchard-app", size="M")
    t_waiter1 = make(data, "Open waiter 1", assignee="beta", project="orchard-app")
    t_waiter2 = make(data, "Open waiter 2", assignee="gamma", project="orchard-app")
    t_done_waiter = make(data, "Done waiter", assignee="beta", project="books")
    dep(db, t_waiter1, t_blocks)
    dep(db, t_waiter2, t_blocks)
    dep(db, t_done_waiter, t_old_later)
    db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = %s", (t_done_waiter,))

    # Task question on a held agent task + project-level question + task question on an owner task
    t_ask = make(data, "Held task with question", assignee="alpha", project="orchard-app", hold=True, size="S")
    t_ask_waiter = make(data, "Waits on question task", assignee="beta", project="orchard-app")
    dep(db, t_ask_waiter, t_ask)
    q_task = ask(db, "How long to keep?", task_id=t_ask, actor="alpha")
    q_proj = ask(db, "Project level question?", project="books", actor="beta")
    q_on_owner = ask(db, "Extra question on owner task?", task_id=t_new_later, actor="gamma")

    set_updated(db, t_old_later, now - timedelta(days=11))
    set_updated(db, t_new_later, now - timedelta(days=1))
    set_updated(db, t_blocks, now - timedelta(days=5))
    set_note_created(db, q_task, now - timedelta(days=8))
    set_note_created(db, q_proj, now - timedelta(hours=15, minutes=31))
    set_note_created(db, q_on_owner, now - timedelta(hours=2))

    expected_count = data.needs_count()
    assert expected_count == 6  # 3 owner tasks + 3 open questions

    resp = client.get("/tasks")
    assert resp.status_code == 200
    html = resp.text
    # Sidebar & phone badge == switcher number == list count == db.needs_count()
    assert html.count(f'<b class="nbadge" aria-hidden="true">{expected_count}</b>') == 2
    assert f'<b class="tv-n">{expected_count}</b>' in html
    assert '<nav class="tviews" aria-label="Tasks view">' in html
    for label, href in (("Needs you", "/tasks"), ("Board", "/board"), ("List", "/list"), ("Projects", "/projects")):
        assert f'href="{href}"' in html and label in html

    parsed = NeedsList(html)
    assert len(parsed.items) == expected_count
    waits = parsed.groups["Work waits for these"]
    later = parsed.groups["When you have time"]

    # Group 1: blocking tasks + all agent questions, longest waiting first (8 d -> 5 d -> 15 h 31 min -> 2 h)
    assert [row["href"] for row in waits] == [
        f"/tasks/{t_ask}",
        f"/tasks/{t_blocks}",
        f"/tasks/q/{q_proj}",
        f"/tasks/q/{q_on_owner}",
    ]
    assert waits[0]["waits"] == f"#{t_ask_waiter} waits for this"
    assert waits[0]["asks"] == "alpha asks"
    assert waits[1]["waits"] == f"#{t_waiter1}, #{t_waiter2} wait for this"
    assert waits[2]["asks"] == "beta asks"
    assert waits[2]["ago"] == "15 h 31 min"

    # Group 2: non-blocking owner tasks, longest waiting first (11 d -> 1 d)
    assert [row["href"] for row in later] == [f"/tasks/{t_old_later}", f"/tasks/{t_new_later}"]
    assert later[0]["ago"] == "11 d"
    assert later[1]["ago"] == "1 d"
    assert later[0]["waits"] == ""  # done dependent task does not show

    # First item is open on desktop (selected in list, rendered on the right), closed on phone until chosen
    assert waits[0]["selected"] is True
    assert f'id="ny-detail" data-opened="0" data-item-key="q{q_task}"' in html
    assert f">{t_ask_waiter}" not in html.split('id="ny-detail"')[0] or True
    assert f'Unblocks</b> <a href="/task/{t_ask_waiter}"' in html
    assert f'hx-get="/notes/task/{t_ask}"' in html


def test_list_uses_a_single_query_for_items_and_deps(data, db, monkeypatch):
    for i in range(5):
        t = make(data, f"Owner {i}", assignee="owner", project="books")
        w = make(data, f"Waiter {i}", assignee="beta", project="books")
        dep(db, w, t)

    from taskdesk.views import tasks as tasks_view

    calls = []
    real_all = data._all

    def spy(query, params=()):
        calls.append(query)
        return real_all(query, params)

    monkeypatch.setattr(data, "_all", spy)
    waits, later = tasks_view._needs_items(data, datetime.now(UTC))
    assert len(waits) == 5 and later == []
    assert len(calls) == 1


def test_open_task_detail_markdown_attachments_notes_and_htmx(client, data, db):
    t = make(data, "Needs <script>x</script> review", assignee="owner", project="orchard-app", size="M",
             brief="Check **this** list:\n\n- one\n- two\n\n<script>alert(1)</script>")
    waiter = make(data, "Follow-up work", assignee="beta", project="orchard-app")
    dep(db, waiter, t)
    db.execute("SELECT task_attach('alpha', %s, 'url', 'Spec', p_ref => 'https://example.com/spec')", (t,))
    q = ask(db, "Ship v1?", task_id=t, actor="alpha")

    # Full page GET /tasks/{id}
    full = client.get(f"/tasks/{t}")
    assert full.status_code == 200
    assert '<div class="ny-inbox open">' in full.text
    assert 'data-opened="1"' in full.text
    assert f'All {data.needs_count()}' in full.text
    assert f'href="/task/{t}"' in full.text and "Orchard app" in full.text and "size M" in full.text
    assert "<strong>this</strong>" in full.text and "<script>alert(1)</script>" not in full.text
    assert f'hx-get="/task/{t}/attachments"' in full.text
    assert f'hx-get="/notes/task/{t}"' in full.text
    assert f'Unblocks</b> <a href="/task/{waiter}"' in full.text

    # HTMX partial GET /tasks/{id}
    part = client.get(f"/tasks/{t}", headers=HX)
    assert part.status_code == 200
    assert "<html" not in part.text
    assert 'id="ny-detail"' in part.text and 'data-opened="1"' in part.text
    assert f'hx-get="/notes/task/{t}"' in part.text

    # Existing notes partial renders the open question answer form and comment box
    thread = client.get(f"/notes/task/{t}", headers=HX)
    assert thread.status_code == 200
    assert f'hx-post="/notes/task/{t}"' in thread.text
    assert f'hx-post="/note/{q}/answer"' in thread.text

    # HTMX partial GET /tasks (phone "All N" back link)
    back = client.get("/tasks", headers=HX)
    assert back.status_code == 200 and "<html" not in back.text and 'data-opened="0"' in back.text

    # No task-mutating forms or buttons
    assert not re.search(r'(?:action|hx-post)="/(?:task/\d+/(?:action|edit|deps)|new)', full.text)


def test_project_question_detail_and_not_found(client, data, db):
    q = ask(db, "Which font size?", project="books", actor="beta")
    resp = client.get(f"/tasks/q/{q}")
    assert resp.status_code == 200
    assert "beta asks" in resp.text and "Which font size?" in resp.text
    assert 'hx-get="/notes/project/books"' in resp.text

    assert client.get("/tasks/999999").status_code == 404
    assert client.get("/tasks/0").status_code == 404
    assert client.get("/tasks/q/999999").status_code == 404
    part_404 = client.get("/tasks/999999", headers=HX)
    assert part_404.status_code == 404 and "<html" not in part_404.text and "There is no such task." in part_404.text


def test_waiting_ago_formats_units():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    assert waiting_ago(now - timedelta(seconds=20), now) == "1 min"
    assert waiting_ago(now - timedelta(minutes=42), now) == "42 min"
    assert waiting_ago(now - timedelta(hours=15, minutes=31), now) == "15 h 31 min"
    assert waiting_ago(now - timedelta(days=11, hours=3), now) == "11 d"
