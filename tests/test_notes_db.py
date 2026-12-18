"""Notes data layer: NotesStore tests."""
from datetime import datetime, timedelta

import pytest

from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.notes_db import NotesStore


@pytest.fixture
def store(db, schema, test_dsn):
    """A NotesStore on the throwaway schema."""
    database = Database(
        Settings(dsn=test_dsn, schema=schema, actor="owner",
                 dispatchers=("alpha", "beta", "gamma"))
    )
    # Insert projects for tests.
    db.execute(
        "INSERT INTO agent_projects (key, name, repo) VALUES "
        "('demo', 'Demo', 'o/demo'), ('other', 'Other', NULL)"
    )
    # Create a task in the demo project.
    db.execute(
        "INSERT INTO agent_tasks (id, title, assignee, project, status, kind, created_by, brief) VALUES "
        "(100, 'Test task', 'worker', 'demo', 'queued', 'task', 'owner', '')"
    )
    yield NotesStore(database, "owner")
    database.close()


# -- project() ---------------------------------------------------------------


def test_project_found(store):
    p = store.project("demo")
    assert p is not None
    assert p["key"] == "demo"
    assert p["description"] == ""
    assert isinstance(p["updated_at"], datetime)


def test_project_unknown(store):
    assert store.project("nope") is None


# -- project_edit() ----------------------------------------------------------


def test_project_edit_ok(store):
    result = store.project_edit("demo", {"name": "Renamed", "description": "desc"}, None)
    assert result == "ok"
    p = store.project("demo")
    assert p["name"] == "Renamed"
    assert p["description"] == "desc"


def test_project_edit_stale(store):
    p = store.project("demo")
    old_ts = p["updated_at"]
    stale = old_ts - timedelta(hours=1)
    result = store.project_edit("demo", {"name": "X"}, stale.isoformat())
    assert result == "stale"


def test_project_edit_invalid_status(store):
    result = store.project_edit("demo", {"status": "bad"}, None)
    assert result == "invalid:status"


# -- add() / thread() open ---------------------------------------------------


def test_add_project_note(store):
    nid = store.add("hello project", project="demo")
    assert isinstance(nid, int)
    t = store.thread(project="demo")
    assert len(t["open"]) == 1
    assert t["open"][0]["body"] == "hello project"
    assert t["open"][0]["task_id"] is None


def test_add_task_comment(store):
    nid = store.add("hello task", task_id=100)
    assert isinstance(nid, int)
    t = store.thread(project="demo")
    assert len(t["open"]) == 0  # project thread does NOT include task comments
    t2 = store.thread(task_id=100)
    assert len(t2["open"]) == 1
    assert t2["open"][0]["body"] == "hello task"


def test_add_blank_body(store):
    with pytest.raises(ValueError) as exc_info:
        store.add("   ", project="demo")
    assert "invalid:body" in str(exc_info.value)


def test_add_unknown_project(store):
    with pytest.raises(ValueError) as exc_info:
        store.add("hi", project="nope")
    assert "invalid:project" in str(exc_info.value)


# -- ingest / tray / question -----------------------------------------------


def test_ingest_and_tray(store, db):
    nid = store.add("to ingest", project="demo")
    # Ingest the note via raw SQL (simulating alpha).
    db.execute(
        "SELECT note_ingest(%s, 'alpha', 'did stuff', ARRAY[100])",
        (nid,),
    )
    t = store.thread(project="demo")
    assert len(t["open"]) == 0
    assert len(t["tray"]) == 1
    assert t["tray"][0]["outcome"] == "did stuff"
    assert t["tray"][0]["tasks"] == [{"id": 100, "title": "Test task", "state": "todo"}]


def test_ingest_unknown_task_id_dropped(store, db):
    nid = store.add("with unknown task", project="demo")
    db.execute(
        "SELECT note_ingest(%s, 'alpha', 'ok', ARRAY[999, 100])",
        (nid,),
    )
    t = store.thread(project="demo")
    assert len(t["tray"]) == 1
    # task 999 doesn't exist, so it's dropped; 100 remains.
    assert t["tray"][0]["tasks"] == [{"id": 100, "title": "Test task", "state": "todo"}]


def test_question(store, db):
    nid = store.add("question me", project="demo")
    db.execute(
        "SELECT note_question(%s, 'alpha', 'clarify?')",
        (nid,),
    )
    t = store.thread(project="demo")
    assert len(t["open"]) == 1
    assert t["open"][0]["state"] == "question"
    assert t["open"][0]["question"] == "clarify?"


# -- edit() ------------------------------------------------------------------


def test_edit_ok(store):
    nid = store.add("original", project="demo")
    result = store.edit(nid, "edited")
    assert result == "ok"
    n = store.note(nid)
    assert n["body"] == "edited"


def test_edit_not_author(store, db):
    # Create a note with a different actor by direct insert.
    row = db.execute(
        "INSERT INTO agent_notes (project, task_id, body, created_by, state) VALUES "
        "('demo', NULL, 'other note', 'alice', 'open') "
        "RETURNING id"
    ).fetchone()
    nid = row["id"]
    result = store.edit(nid, "hacked")
    assert result == "not_author"


def test_edit_not_open(store, db):
    nid = store.add("ingest me", project="demo")
    db.execute("SELECT note_ingest(%s, 'alpha', 'ok')", (nid,))
    result = store.edit(nid, "too late")
    assert result == "not_open"


# -- delete() ----------------------------------------------------------------


def test_delete(store):
    nid = store.add("delete me", project="demo")
    result = store.delete(nid)
    assert result == "ok"
    assert store.note(nid) is None


# -- restore() ---------------------------------------------------------------


def test_restore(store, db):
    nid = store.add("restore me", project="demo")
    db.execute("SELECT note_ingest(%s, 'alpha', 'done')", (nid,))
    t = store.thread(project="demo")
    assert len(t["tray"]) == 1
    result = store.restore(nid)
    assert result == "ok"
    t2 = store.thread(project="demo")
    assert len(t2["open"]) == 1
    assert len(t2["tray"]) == 0


# -- thread() validation -----------------------------------------------------


def test_thread_neither_arg(store):
    with pytest.raises(ValueError):
        store.thread()


def test_thread_both_args(store):
    with pytest.raises(ValueError):
        store.thread(project="demo", task_id=100)


# -- tray order --------------------------------------------------------------


def test_tray_newest_first(store, db):
    # Create two notes and ingest them.
    n1 = store.add("older", project="demo")
    n2 = store.add("newer", project="demo")
    db.execute("SELECT note_ingest(%s, 'alpha', 'first')", (n1,))
    # Use a tiny delay so ingested_at differs.
    db.execute("SELECT pg_sleep(0.01)")
    db.execute("SELECT note_ingest(%s, 'alpha', 'second')", (n2,))
    t = store.thread(project="demo")
    assert len(t["tray"]) == 2
    assert t["tray"][0]["body"] == "newer"  # newest ingested first
