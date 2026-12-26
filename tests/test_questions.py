"""Agent questions in Task Desk (tasks 974 and 975, SQL 014): the thread's answer box, POST /note/{id}/answer,
question cards in Needs you, the Board nav badge and the project page's question count."""
import re

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.notes_db import NotesStore

HX = {"HX-Request": "true"}


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('demo', 'Demo'), ('other', 'Other')")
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


def task(data, title="A task", project="demo", assignee="worker"):
    return data.create({"title": title, "assignee": assignee, "project": project})


def ask(db, question, *, project=None, task_id=None, actor="alpha"):
    return db.execute("SELECT note_ask_new(%s, %s, %s, %s::bigint) AS id",
                      (actor, question, project, task_id)).fetchone()["id"]


def item(page, note_id):
    match = re.search(rf'<li class="nitem[^"]*" id="note-{note_id}".*?</li>', page, re.S)
    assert match, note_id
    return match.group(0)


def needs_column(html):
    match = re.search(r'<section class="col s-needs".*?</section>', html, re.S)
    assert match
    return match.group(0)


def needs_count(html):
    return int(re.search(r'id="colh-needs">.*?<b class="n"[^>]*>(\d+)</b>', html, re.S).group(1))


# -- data layer --------------------------------------------------------------------------------

def test_thread_puts_open_questions_first(store, db):
    store.add("my note", project="demo")
    q = ask(db, "Which colour?", project="demo")
    found = store.thread(project="demo")
    assert [n["id"] for n in found["open"]][0] == q
    assert found["open"][0]["kind"] == "ask" and found["open"][0]["state"] == "question"
    assert store.open_questions("demo") == 1


def test_answer_adds_an_open_note_and_closes_the_question(store, db):
    q = ask(db, "Which colour?", project="demo")
    answer = store.answer(q, "Blue.")
    note = store.note(answer)
    assert (note["state"], note["reply_to"], note["created_by"], note["question"]) == (
        "open", q, "owner", "Which colour?")
    assert store.note(q)["state"] == "ingested"
    assert store.note(q)["outcome"] == f"Answered in N{answer}"
    found = store.thread(project="demo")
    assert [n["id"] for n in found["open"]] == [answer]
    assert found["open"][0]["asker"] == "alpha"
    assert found["tray"][0]["id"] == q and found["tray"][0]["answer_body"] == "Blue."
    assert store.open_questions("demo") == 0


def test_answer_refusals(store, db):
    q = ask(db, "Which colour?", project="demo")
    with pytest.raises(ValueError, match="invalid:body"):
        store.answer(q, "  ")
    store.answer(q, "Blue.")
    with pytest.raises(ValueError, match="not_question"):
        store.answer(q, "Red.")
    with pytest.raises(ValueError, match="not_found"):
        store.answer(999999, "Red.")


def test_questions_follow_the_project_filter(data, db):
    t = task(data, project="other")
    ask(db, "Project question?", project="demo")
    ask(db, "Task question?", task_id=t)
    assert [q["question"] for q in data.questions()] == ["Project question?", "Task question?"]
    assert [q["question"] for q in data.questions("other")] == ["Task question?"]
    row = data.questions("other")[0]
    assert (row["task_id"], row["task_title"], row["project"]) == (t, "A task", "other")


def test_needs_count_adds_tasks_and_questions(data, db):
    assert data.needs_count() == 0
    task(data, assignee="owner")
    ask(db, "Q?", project="demo")
    assert data.needs_count() == 2


# -- thread ------------------------------------------------------------------------------------

def test_open_question_shows_an_answer_box_at_the_top(client, store, data, db):
    t = task(data)
    store.add("earlier comment", task_id=t)
    q = ask(db, "Use <b>bold</b>?", task_id=t, actor="beta")
    page = client.get(f"/notes/task/{t}", headers=HX).text
    assert page.index(f'id="note-{q}"') < page.index("earlier comment")
    li = item(page, q)
    assert "beta asks" in li and "Use &lt;b&gt;bold&lt;/b&gt;?" in li
    assert f'hx-post="/note/{q}/answer"' in li and 'hx-swap="outerHTML"' in li
    assert 'name="body"' in li and ">Answer</button>" in li
    assert "Edit" not in li and "/delete" not in li


def test_answer_route_rerenders_the_thread(client, store, db):
    q = ask(db, "Which colour?", project="demo")
    response = client.post(f"/note/{q}/answer", data={"body": "Blue,\r\nlight."}, headers=HX)
    assert response.status_code == 200
    assert "notes-changed" in response.headers["HX-Trigger"]
    page = response.text
    assert page.lstrip().startswith('<div class="nthread"')
    answer = store.note(q)["outcome"].removeprefix("Answered in N")
    assert store.note(int(answer))["body"] == "Blue,\nlight."
    open_li = item(page, answer)
    assert "Answer to alpha" in open_li and "Which colour?" in open_li
    assert "/delete" not in open_li  # deleting would leave the closed question without its answer
    tray_li = item(page, q)
    assert "alpha asked" in tray_li and "Your answer" in tray_li and "Blue," in tray_li
    assert "/restore" not in tray_li
    # the project page's count is sent out of band and is now hidden
    assert re.search(r'<span id="pnotes-qn" class="nqn" hx-swap-oob="true" hidden>', page)


def test_answer_route_refusals(client, store, db):
    q = ask(db, "Which colour?", project="demo")
    assert client.post(f"/note/{q}/answer", data={"body": " "}, headers=HX).status_code == 422
    assert store.note(q)["state"] == "question"
    assert client.post(f"/note/{q}/answer", data={"body": "Blue."}, headers=HX).status_code == 200
    second = client.post(f"/note/{q}/answer", data={"body": "Red."}, headers=HX)
    assert second.status_code == 409 and "not open" in second.text
    plain = store.add("a note", project="demo")
    assert client.post(f"/note/{plain}/answer", data={"body": "x"}, headers=HX).status_code == 409
    assert client.post("/note/999999/answer", data={"body": "x"}, headers=HX).status_code == 404
    assert client.post("/note/0/answer", data={"body": "x"}, headers=HX).status_code == 404


def test_answer_requires_csrf(app, store, db):
    q = ask(db, "Which colour?", project="demo")
    assert TestClient(app).post(f"/note/{q}/answer", data={"body": "Blue."}).status_code == 403
    assert store.note(q)["state"] == "question"


def test_old_flow_question_on_owners_note_still_edits_to_answer(client, store, db):
    n = store.add("my idea", project="demo")
    db.execute("SELECT note_question(%s, 'alpha', 'Which idea?')", (n,))
    li = item(client.get("/notes/project/demo", headers=HX).text, n)
    assert "alpha · main asks" in li and "Edit to answer" in li and "/answer" not in li


# -- board -------------------------------------------------------------------------------------

def test_needs_you_lists_question_cards_and_counts_them(client, data, db):
    t = task(data, "Pick a name", project="other")
    waiting = task(data, "Alex task", assignee="owner")
    long_q = "x" * 200
    pq = ask(db, long_q, project="demo")
    tq = ask(db, "Task question?", task_id=t)
    html = client.get("/board").text
    col = needs_column(html)
    assert needs_count(html) == 3
    assert col.index(f'data-question="{pq}"') < col.index(f'data-id="{waiting}"')
    project_card = re.search(rf'<article class="card qcard[^>]*data-question="{pq}".*?</article>', col, re.S).group(0)
    assert 'href="/project/demo#notes"' in project_card and "hx-get" not in project_card
    assert '<b title="alpha">alpha</b> asks' in project_card
    assert "x" * 119 + "…" in project_card and "x" * 120 not in project_card
    task_card = re.search(rf'<article class="card qcard[^>]*data-question="{tq}".*?</article>', col, re.S).group(0)
    assert f'hx-get="/task/{t}"' in task_card and 'hx-target="#panel"' in task_card
    assert 'hx-swap="innerHTML"' in task_card and f"#{t}</span> Pick a name" in task_card
    assert 'data-shown="needs"' in html


def test_question_cards_follow_the_project_filter(client, data, db):
    t = task(data, project="other")
    ask(db, "Demo question?", project="demo")
    ask(db, "Other question?", task_id=t)
    col = needs_column(client.get("/board/columns?project=other").text)
    assert "Other question?" in col and "Demo question?" not in col
    assert needs_count(client.get("/board/columns?project=demo").text) == 1


def test_a_question_alone_starts_the_phone_on_needs_you(client, db):
    ask(db, "Q?", project="demo")
    html = client.get("/board/columns").text
    assert 'data-shown="needs"' in html and "Nothing here" not in needs_column(html)


# -- nav badge and project page ----------------------------------------------------------------

def test_board_nav_badge_counts_everything_in_needs_you(client, data, db):
    assert "nbadge" not in client.get("/projects").text
    task(data, assignee="owner")
    ask(db, "Q?", project="demo")
    html = client.get("/projects").text
    assert html.count('<b class="nbadge" aria-hidden="true">2</b>') == 2  # sidebar and phone bottom nav
    assert html.count('<span class="sr-only">, 2 need you</span>') == 2


def test_project_page_shows_its_open_question_count(client, data, db):
    ask(db, "Q1?", project="demo")
    ask(db, "Q2?", project="demo")
    ask(db, "Task Q?", task_id=task(data))  # a task question is counted on the board, not here
    html = client.get("/project/demo").text
    assert '<section class="psec" id="notes">' in html
    assert re.search(r'<span id="pnotes-qn" class="nqn">.*?2 questions for you</span>', html, re.S)
    html = client.get("/project/other").text
    assert re.search(r'<span id="pnotes-qn" class="nqn" hidden></span>', html)
