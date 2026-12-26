"""The notes thread (task 6.4), against the real data layer in the throwaway schema."""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.notes_db import NotesStore

HX = {"HX-Request": "true"}
STATIC = Path(__file__).parent.parent / "taskdesk" / "static"
HINT = "alpha · main reads new notes about 10 minutes after you stop writing."


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('demo', 'Demo'), ('a&b c', 'Odd key')")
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


def task(data, title="A task", project="demo"):
    return data.create({"title": title, "assignee": "worker", "project": project})


def ingest(db, note_id, outcome="did it", task_ids=()):
    db.execute("SELECT note_ingest(%s, 'alpha', %s, %s::bigint[])", (note_id, outcome, list(task_ids)))


def ask(db, note_id, question):
    db.execute("SELECT note_question(%s, 'alpha', %s)", (note_id, question))


def thread(client, url="/notes/project/demo"):
    response = client.get(url, headers=HX)
    assert response.status_code == 200, response.text
    return response.text


def item(page, note_id):
    pattern = rf'<li class="nitem[^"]*" id="note-{note_id}".*?</li>(?=\s*(?:<li class="nitem|</ol>))'
    match = re.search(pattern, page, re.S)
    assert match, note_id
    return match.group(0)


def tray(page):
    match = re.search(r'<details class="tray">.*?</details>', page, re.S)
    return match.group(0) if match else None


# -- rendering ---------------------------------------------------------------------------------

def test_empty_thread_is_the_write_box_alone(client):
    page = thread(client)
    assert "<html" not in page
    assert 'class="nthread"' in page and 'data-src="/notes/project/demo"' in page
    assert 'hx-post="/notes/project/demo"' in page and 'name="body"' in page
    assert ">Add note</button>" in page and HINT in page
    assert 'class="nlist"' not in page and tray(page) is None
    assert 'href="/static/css/notes.css"' in page and 'src="/static/js/notes.js"' in page


def test_task_thread_says_comment(client, data):
    task_id = task(data)
    page = thread(client, f"/notes/task/{task_id}")
    assert ">Add comment</button>" in page and f'hx-post="/notes/task/{task_id}"' in page
    assert HINT in page


def test_open_items_show_author_time_and_plain_text_body(client, store, db):
    mine = store.add("First line\nsecond **line**", project="demo")
    theirs = NotesStore(store._db, "alpha").add("from the agent", project="demo")
    page = thread(client)
    first = item(page, mine)
    assert "First line\nsecond **line**</p>" in first  # line breaks kept, no markdown
    assert "<strong>" not in first and 'class="nbody pre"' in first
    assert "<b class=\"nwho\" title=\"owner\">Alex</b>" in first and "<time datetime=" in first
    assert "data-note-edit" in first and f'hx-post="/note/{mine}/delete"' in first
    assert f'hx-post="/note/{mine}/edit"' in first
    other = item(page, theirs)
    assert "alpha" in other and "data-note-edit" not in other and "/delete" not in other
    assert page.index(f'id="note-{mine}"') < page.index(f'id="note-{theirs}"')  # oldest first


def test_question_is_shown_with_edit_to_answer(client, store, db):
    note_id = store.add("Do the thing", project="demo")
    ask(db, note_id, "Which <thing>?")
    block = item(thread(client), note_id)
    assert 'class="nitem asked"' in block and 'data-state="question"' in block
    assert 'class="nq open"' in block and "alpha · main asks" in block
    assert "Which &lt;thing&gt;?" in block
    assert "Edit to answer" in block
    # answering (editing) sends it back to open; the question stays visible, quieter
    assert store.edit(note_id, "The blue one") == "ok"
    block = item(thread(client), note_id)
    assert 'class="nq answered"' in block and "alpha · main asked" in block and "Edit to answer" not in block


def test_tray_is_closed_and_counts_ingested_notes(client, store, data, db):
    made = task(data, "Made <b>by</b> note")
    first = store.add("old idea", project="demo")
    second = store.add("new idea", project="demo")
    store.add("still open", project="demo")
    ingest(db, first, "Nothing to do")
    ingest(db, second, "Created a task", [made, 999999])
    page = thread(client)
    box = tray(page)
    assert box is not None and "<details class=\"tray\">" in box  # closed: no open attribute
    assert "<summary>Ingested (2)</summary>" in box
    newest = item(box, second)
    assert "Created a task" in newest and 'Ingested by <b title="alpha">alpha</b>' in newest
    assert f'hx-post="/note/{second}/restore"' in newest and "Read again" in newest
    assert "data-note-edit" not in newest and "/delete" not in newest
    chips = re.findall(r'<a class="nchip s-(\w+)" href="/task/(\d+)" hx-get="/task/(\d+)" hx-target="#panel" '
                       r'hx-swap="innerHTML"', newest)
    assert chips == [("todo", str(made), str(made))]  # the missing id is dropped
    assert "Made &lt;b&gt;by&lt;/b&gt; note" in newest
    assert box.index(f'id="note-{second}"') < box.index(f'id="note-{first}"')  # newest first
    assert 'aria-label="Open notes"' in page and "still open" not in box


def test_project_thread_leaves_out_task_comments(client, store, data):
    task_id = task(data)
    store.add("on the task", task_id=task_id)
    store.add("on the project", project="demo")
    assert "on the task" not in thread(client) and "on the project" in thread(client)
    page = thread(client, f"/notes/task/{task_id}")
    assert "on the task" in page and "on the project" not in page


def test_body_html_is_escaped(client, store):
    note_id = store.add('<script>alert(1)</script><img src=x onerror="y">', project="demo")
    page = thread(client)
    assert "<script>alert" not in page and "<img src=x" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in item(page, note_id)
    # and inside the edit textarea
    assert re.search(r"<textarea[^>]*>&lt;script&gt;alert\(1\)", item(page, note_id))


def test_every_hx_element_sets_its_swap(client, store, data, db):
    first = store.add("a", project="demo")
    store.add("b", project="demo")
    ingest(db, first, "done", [task(data)])
    page = thread(client)
    tags = re.findall(r"<[a-z]+\b[^>]*\bhx-(?:get|post)=[^>]*>", page)
    assert len(tags) >= 5
    for tag in tags:
        assert "hx-swap=" in tag and "hx-target=" in tag, tag


def test_unknown_owner_is_404(client):
    assert client.get("/notes/project/nope", headers=HX).status_code == 404
    assert client.get("/notes/task/999999", headers=HX).status_code == 404
    assert client.get("/notes/task/0", headers=HX).status_code == 404


def test_odd_project_key_is_encoded(client, store):
    store.add("x", project="a&b c")
    page = thread(client, "/notes/project/a%26b%20c")
    assert 'hx-post="/notes/project/a%26b%20c"' in page and 'data-src="/notes/project/a%26b%20c"' in page
    assert ">x</p>" in page


# -- POST add ----------------------------------------------------------------------------------

def test_add_project_note(client, store):
    response = client.post("/notes/project/demo", data={"body": "Hello\r\nthere"}, headers=HX)
    assert response.status_code == 200, response.text
    assert json.loads(response.headers["HX-Trigger"]) == {"notes-changed": {"project": "demo"}}
    assert "notes.css" not in response.text  # the answer replaces only .nthread
    assert response.text.lstrip().startswith('<div class="nthread"')
    notes = store.thread(project="demo")["open"]
    assert [n["body"] for n in notes] == ["Hello\nthere"]
    assert "Hello\nthere</p>" in response.text


def test_add_task_comment(client, store, data):
    task_id = task(data)
    response = client.post(f"/notes/task/{task_id}", data={"body": "c1"}, headers=HX)
    assert response.status_code == 200
    assert json.loads(response.headers["HX-Trigger"]) == {"notes-changed": {"task": task_id}}
    assert [n["body"] for n in store.thread(task_id=task_id)["open"]] == ["c1"]


@pytest.mark.parametrize("form", [{}, {"body": ""}, {"body": "  \n "}, {"body": "a\x00b"}])
def test_add_empty_is_422(client, store, form):
    response = client.post("/notes/project/demo", data=form, headers=HX)
    assert response.status_code == 422
    assert "empty" in response.text
    assert store.thread(project="demo")["open"] == []


def test_add_to_unknown_owner_is_404(client):
    assert client.post("/notes/project/nope", data={"body": "x"}).status_code == 404
    assert client.post("/notes/task/999999", data={"body": "x"}).status_code == 404


# -- POST edit / delete / restore --------------------------------------------------------------

def test_edit_own_note(client, store):
    note_id = store.add("before", project="demo")
    response = client.post(f"/note/{note_id}/edit", data={"body": "after"}, headers=HX)
    assert response.status_code == 200
    assert "notes-changed" in response.headers["HX-Trigger"]
    assert store.note(note_id)["body"] == "after" and "after</p>" in response.text


def test_edit_answers_a_question(client, store, db):
    note_id = store.add("before", project="demo")
    ask(db, note_id, "why?")
    assert client.post(f"/note/{note_id}/edit", data={"body": "because"}).status_code == 200
    note = store.note(note_id)
    assert note["state"] == "open" and note["question"] == "why?"


def test_edit_comment_answers_with_the_task_thread(client, store, data):
    task_id = task(data)
    note_id = store.add("c", task_id=task_id)
    response = client.post(f"/note/{note_id}/edit", data={"body": "c2"})
    assert response.status_code == 200
    assert f'data-src="/notes/task/{task_id}"' in response.text
    assert json.loads(response.headers["HX-Trigger"]) == {"notes-changed": {"task": task_id}}


def test_edit_refusals(client, store, db):
    theirs = NotesStore(store._db, "alpha").add("theirs", project="demo")
    assert client.post(f"/note/{theirs}/edit", data={"body": "x"}).status_code == 403
    done = store.add("read already", project="demo")
    ingest(db, done)
    response = client.post(f"/note/{done}/edit", data={"body": "x"})
    assert response.status_code == 409 and "already read" in response.text
    mine = store.add("mine", project="demo")
    assert client.post(f"/note/{mine}/edit", data={"body": "  "}).status_code == 422
    assert client.post(f"/note/{mine}/edit", data={}).status_code == 422
    assert store.note(mine)["body"] == "mine"
    assert client.post("/note/999999/edit", data={"body": "x"}).status_code == 404
    assert client.post("/note/0/edit", data={"body": "x"}).status_code == 404


def test_delete_own_note(client, store):
    note_id = store.add("bye", project="demo")
    response = client.post(f"/note/{note_id}/delete", headers=HX)
    assert response.status_code == 200 and "notes-changed" in response.headers["HX-Trigger"]
    assert store.note(note_id) is None and "bye" not in response.text
    assert 'data-src="/notes/project/demo"' in response.text


def test_delete_refusals(client, store, db):
    theirs = NotesStore(store._db, "alpha").add("theirs", project="demo")
    assert client.post(f"/note/{theirs}/delete").status_code == 403
    done = store.add("read already", project="demo")
    ingest(db, done)
    assert client.post(f"/note/{done}/delete").status_code == 409
    assert store.note(done) is not None
    assert client.post("/note/999999/delete").status_code == 404


def test_restore_moves_a_note_back_from_the_tray(client, store, db):
    note_id = store.add("again", project="demo")
    ingest(db, note_id, "first pass")
    response = client.post(f"/note/{note_id}/restore", headers=HX)
    assert response.status_code == 200 and "notes-changed" in response.headers["HX-Trigger"]
    assert store.note(note_id)["state"] == "open"
    assert tray(response.text) is None and f'id="note-{note_id}"' in response.text


def test_restore_refusals(client, store):
    note_id = store.add("open", project="demo")
    response = client.post(f"/note/{note_id}/restore")
    assert response.status_code == 409 and "not in the Ingested tray" in response.text
    assert client.post("/note/999999/restore").status_code == 404


# -- login and CSRF ----------------------------------------------------------------------------

def test_posts_require_csrf(app, store, data):
    note_id = store.add("x", project="demo")
    task_id = task(data)
    client = TestClient(app)  # no CSRF override: the session has no token
    for url in ("/notes/project/demo", f"/notes/task/{task_id}", f"/note/{note_id}/edit",
                f"/note/{note_id}/delete", f"/note/{note_id}/restore"):
        assert client.post(url, data={"body": "y"}).status_code == 403, url
    assert store.note(note_id)["body"] == "x"
    assert len(store.thread(project="demo")["open"]) == 1


def test_login_is_required(app, data, store):
    note_id = store.add("x", project="demo")
    app.dependency_overrides.clear()
    client = TestClient(app)
    assert client.get("/notes/project/demo", headers=HX).status_code == 401
    assert client.get("/notes/project/demo", follow_redirects=False).status_code == 303
    assert client.post(f"/note/{note_id}/delete", headers=HX).status_code == 401
    assert store.note(note_id) is not None


# -- front-end files ---------------------------------------------------------------------------

def test_notes_js_is_safe_and_wires_the_keys():
    text = (STATIC / "js" / "notes.js").read_text()
    assert "innerHTML" not in text and "outerHTML" not in text and "eval(" not in text
    assert "insertAdjacentHTML" not in text and "new Function" not in text
    assert "ctrlKey" in text and "metaKey" in text and '"Enter"' in text
    assert "details.tray" in text and "htmx:load" in text


def test_notes_css_uses_tokens_only():
    text = (STATIC / "css" / "notes.css").read_text()
    assert re.findall(r"#[0-9a-fA-F]{3,8}\b", text) == []
    assert "rgb(" not in text and "hsl(" not in text
