"""The project page (task 6.5), against the real data layer in the throwaway schema."""
import html
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.notes_db import NotesStore

HX = {"HX-Request": "true"}
CSS = Path(__file__).parent.parent / "taskdesk" / "static" / "css" / "project.css"


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name, repo) VALUES ('demo', 'Demo (the test one)', 'owner/demo')")
    yield database
    database.close()


@pytest.fixture
def store(data):
    return NotesStore(data, "owner")


@pytest.fixture
def app(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps.require_login] = lambda: "owner"
    return application


@pytest.fixture
def client(app):
    app.dependency_overrides[deps.csrf_protect] = lambda: None
    return TestClient(app)


def make(data, db, title="t", status=None, project="demo", **fields):
    task_id = data.create({"title": title, "assignee": fields.pop("assignee", "worker"), "project": project, **fields})
    if status:
        db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, task_id))
    return task_id


def page(client, key="demo"):
    response = client.get(f"/project/{key}")
    assert response.status_code == 200, response.text
    return response.text


def section(text, element_id):
    """The element with this id, up to its matching end tag (same-name tags are counted)."""
    start = re.search(rf'<(\w+)\b[^>]*\bid="{element_id}"[^>]*>', text)
    assert start, element_id
    tag, depth = start.group(1), 0
    for match in re.compile(rf"<(/?){tag}\b[^>]*>").finditer(text, start.start()):
        depth += -1 if match.group(1) else 1
        if depth == 0:
            return text[start.start():match.end()]
    raise AssertionError(f"{element_id} is not closed")


# -- page --------------------------------------------------------------------------------------

def test_header(client, db):
    db.execute("UPDATE agent_projects SET repo = 'https://example.org/r' WHERE key = 'demo'")
    text = page(client)
    assert text.startswith("<!doctype html>")
    head = section(text, "phead")
    assert re.search(r'<h1 id="ptitle"><i aria-hidden="true"></i>Demo \(the test one\)</h1>', head)
    assert '<span class="state s-prog"><i aria-hidden="true"></i>Active</span>' in head
    assert '<a href="https://example.org/r" rel="noopener noreferrer" target="_blank">' in head
    assert "/edit" not in text and "<form" not in head  # read-only since task 973
    assert "<title>Demo · Task Desk</title>" in text
    assert '<link rel="stylesheet" href="/static/css/project.css">' in text
    assert re.search(r'aria-current="page"[^>]*>.*?<span>Tasks</span>', text, re.S)


def test_repo_that_is_not_a_url_is_text_only(client):
    head = section(page(client), "phead")
    assert "owner/demo" in head and 'href="owner/demo"' not in head


@pytest.mark.parametrize(("status", "state", "label"), [("paused", "hold", "Paused"), ("done", "done", "Done")])
def test_status_pill(client, db, status, state, label):
    db.execute("UPDATE agent_projects SET status = %s WHERE key = 'demo'", (status,))
    assert f'<span class="state s-{state}"><i aria-hidden="true"></i>{label}</span>' in page(client)


def test_description_is_markdown_and_escaped(client, db):
    db.execute("UPDATE agent_projects SET description = %s WHERE key = 'demo'",
               ("Intro <script>alert(1)</script>\n\n- one\n- **two**\n",))
    desc = section(page(client), "pdesc")
    assert "<script>" not in desc and "&lt;script&gt;alert(1)&lt;/script&gt;" in desc
    assert "<li>one</li>" in desc and "<strong>two</strong>" in desc


def test_empty_description(client):
    assert '<em class="none" id="pdesc">No description</em>' in page(client)


def test_names_are_escaped(client, data, db):
    db.execute("UPDATE agent_projects SET name = '<img src=x onerror=y>' WHERE key = 'demo'")
    make(data, db, title="<b>bold</b>", phase='"><script>')
    text = page(client)
    assert "<img src=x" not in text and "<b>bold</b>" not in text and '"><script>' not in text
    assert "&lt;img src=x onerror=y&gt;" in text and "&lt;b&gt;bold&lt;/b&gt;" in text


def test_open_tasks_grouped_by_board_column(client, data, db):
    needs = make(data, db, title="for owner", assignee="owner")
    todo = make(data, db, title="to do")
    todo2 = make(data, db, title="to do too")
    prog = make(data, db, title="running", status="running", assignee="alpha")
    hold = make(data, db, title="held", hold=True)
    prob = make(data, db, title="broken", status="failed")
    done = make(data, db, title="finished", status="done")
    cancelled = make(data, db, title="dropped", status="cancelled")
    other = make(data, db, title="elsewhere", project=None)
    text = page(client)
    tasks = section(text, "pwork")
    pattern = r'<section class="pgroup s-(\w+)" id="pgroup-\w+".*?<b class="count"[^>]*>(\d+)</b>'
    groups = re.findall(pattern, tasks, re.S)
    assert groups == [("needs", "1"), ("todo", "2"), ("prog", "1"), ("hold", "1"), ("prob", "1")]
    assert re.search(r'<h2 id="ptasks-h">Open tasks <span class="count">6</span>', tasks)
    assert re.search(r'<span><b>6</b> open</span>', tasks)
    shown = {int(i) for i in re.findall(r'id="prow-(\d+)"', tasks)}
    assert shown == {needs, todo, todo2, prog, hold, prob}
    assert not shown & {done, cancelled, other}
    in_todo = {int(i) for i in re.findall(r'id="prow-(\d+)"', section(tasks, "pgroup-todo"))}
    assert in_todo == {todo, todo2}
    assert 'class="prow running"' in section(tasks, "pgroup-prog")


def test_open_number_matches_open_tasks_with_epics_and_running(client, data, db):
    make(data, db, title="finished", phase="1 Build", status="done")
    make(data, db, title="running", phase="1 Build", status="running", assignee="alpha")
    make(data, db, title="queued", phase="1 Build")
    make(data, db, title="held epic", phase="1 Build", kind="epic", hold=True)
    tasks = section(page(client), "pwork")
    assert re.search(
        r'<span><b>1</b> done</span>\s*<span><b>1</b> in progress</span>\s*<span><b>3</b> open</span>', tasks)
    assert re.search(r'<h2 id="ptasks-h">Open tasks <span class="count">3</span>', tasks)


def test_finished_phases_fold_only_when_two_or_more(client, data, db):
    # One finished phase + one unfinished: no fold line, both shown directly.
    make(data, db, phase="1 Done", status="done")
    make(data, db, phase="2 Open")
    work = section(page(client), "pwork")
    assert 'id="pphases-done"' not in work
    assert re.findall(r'class="phn" title="[^"]*">([^<]*)</span>', work) == ["1 Done", "2 Open"]

    # Two finished phases + one unfinished: finished ones fold into one closed line.
    make(data, db, phase="3 Also done", status="done")
    work = section(page(client), "pwork")
    before = work.split('<details class="pfold"')[0]
    assert re.findall(r'class="phn" title="[^"]*">([^<]*)</span>', before) == ["2 Open"]
    fold = section(work, "pphases-done")
    assert not re.match(r"<details\b[^>]*\bopen\b", fold)
    assert "<summary>2 finished phases</summary>" in fold
    assert re.findall(r'class="phn" title="[^"]*">([^<]*)</span>', fold) == ["1 Done", "3 Also done"]


def test_all_finished_phases_shows_fold_without_empty_list(client, data, db):
    make(data, db, phase="1 Done", status="done")
    make(data, db, phase="2 Done", status="done")
    work = section(page(client), "pwork")
    pphases = re.search(r'<section class="psec pphases".*?</section>', work, re.S).group(0)
    assert pphases.count('<ul class="phases">') == 1  # only inside <details>, no empty list above it
    fold = section(pphases, "pphases-done")
    assert "<summary>2 finished phases</summary>" in fold
    assert re.findall(r'class="phn" title="[^"]*">([^<]*)</span>', fold) == ["1 Done", "2 Done"]


def test_single_finished_phase_only_shows_no_fold(client, data, db):
    make(data, db, phase="1 Only", status="done")
    work = section(page(client), "pwork")
    assert 'id="pphases-done"' not in work
    assert re.findall(r'class="phn" title="[^"]*">([^<]*)</span>', work) == ["1 Only"]


def test_on_hold_folds_after_eight_keeping_order(client, data, db):
    ids = []
    for i in range(10):
        ids.append(make(data, db, title=f"hold {i}", hold=True, priority=i))
    hold = section(section(page(client), "pwork"), "pgroup-hold")
    assert '<b class="count" title="10 tasks">10</b>' in hold
    # Highest priority first: ids[9] .. ids[2] visible, ids[1], ids[0] inside <details>.
    top_ids = [int(i) for i in re.findall(r'id="prow-(\d+)"', hold.split("<details")[0])]
    assert top_ids == list(reversed(ids[2:]))
    more = section(hold, "pgroup-hold-more")
    assert not re.match(r"<details\b[^>]*\bopen\b", more)
    assert "<summary>show 2 more</summary>" in more
    more_ids = [int(i) for i in re.findall(r'id="prow-(\d+)"', more)]
    assert more_ids == [ids[1], ids[0]]

    # Exactly eight rows on hold: no fold.
    db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = ANY(%s)", (ids[:2],))
    hold8 = section(section(page(client), "pwork"), "pgroup-hold")
    assert 'id="pgroup-hold-more"' not in hold8
    assert len(re.findall(r'id="prow-(\d+)"', hold8)) == 8


def test_rows_open_the_panel_like_the_board(client, data, db):
    task_id = make(data, db)
    row = re.search(rf'<a class="prow" id="prow-{task_id}"[^>]*>', page(client)).group(0)
    assert f'href="/task/{task_id}"' in row and f'hx-get="/task/{task_id}"' in row
    assert 'hx-target="#panel"' in row and 'hx-swap="innerHTML"' in row
    text = page(client)
    assert '<div id="panel" class="overlay"' in text  # the panel host from base.html
    refresh = re.search(r'<div hidden id="pwork-refresh"[^>]*>', text).group(0)
    assert 'hx-trigger="task-changed from:body"' in refresh and 'hx-select="#pwork"' in refresh


def test_no_open_tasks(client, data, db):
    make(data, db, status="done")
    tasks = section(page(client), "pwork")
    assert "No open tasks" in tasks and 'class="pgroup' not in tasks


def test_done_tasks_link(client, db):
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('a&b c', 'Odd')")
    href = re.search(r'<a class="pdone" href="([^"]*)"', page(client, "a%26b%20c")).group(1)
    parts = urlsplit(html.unescape(href))
    assert parts.path == "/list"
    assert {k: v[0] for k, v in parse_qs(parts.query).items()} == {"project": "a&b c", "state": "done"}
    assert 'hx-get="/notes/project/a%26b%20c"' in page(client, "a%26b%20c")


def test_phase_progress_reuses_the_projects_card(client, data, db):
    for status in ("done", "running", None):
        make(data, db, phase="1 Build", status=status, assignee="alpha")
    make(data, db, phase="2 Ship")
    phases = section(page(client), "pwork")
    assert re.findall(r'class="phn" title="[^"]*">([^<]*)</span>', phases) == ["1 Build", "2 Ship"]
    assert "<b>1/3</b>" in phases and "<b>0/1</b>" in phases
    assert "<span>25%</span>" in phases and 'href="/board?project=demo&amp;phase=1+Build"' in phases


def test_no_tasks_yet(client):
    assert "No tasks yet." in section(page(client), "pwork")


def test_notes_thread_is_loaded_on_load(client, store):
    store.add("a note on the project", project="demo")
    text = page(client)
    host = re.search(r'<div id="pnotes"[^>]*>', text).group(0)
    assert host == '<div id="pnotes" hx-get="/notes/project/demo" hx-trigger="load" hx-swap="innerHTML">'
    assert "a note on the project" not in text  # it comes with the partial
    assert "a note on the project" in client.get("/notes/project/demo", headers=HX).text


def test_unknown_project_is_a_404_page(client):
    response = client.get("/project/nope")
    assert response.status_code == 404
    assert response.text.startswith("<!doctype html>")
    assert 'class="empty"' in response.text and "There is no such project" in response.text


def test_page_has_the_phone_and_narrow_layout():
    text = CSS.read_text()
    assert ".pcols { grid-template-columns: minmax(0, 1fr); }" in text.split("@media (max-width: 1099.98px)")[1]
    assert "@media (max-width: 719.98px)" in text
    assert re.findall(r"#[0-9a-fA-F]{3,8}\b", text) == [] and "rgb(" not in text


def test_login_is_required(app, store):
    app.dependency_overrides.clear()
    client = TestClient(app)
    assert client.get("/project/demo", follow_redirects=False).status_code == 303
