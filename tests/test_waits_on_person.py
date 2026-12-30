"""067_waits_on_person.sql (task 3181): what has waited on a person for more than 7 days."""
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "067_waits_on_person.sql").read_text()


@pytest.fixture
def wp(db):
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('p1', 'P1'), ('p2', 'P2')")
    db.execute("INSERT INTO agent_project_sponsors (project, person) VALUES ('p1', 'owner')")
    return db


def task(db, *, assignee="owner", status="queued", age="10 days", title="t", project="p1"):
    return db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, project, created_at)"
        " VALUES ('owner', %s, %s, 'b', %s, %s, now() - %s::interval) RETURNING id",
        (assignee, title, status, project, age)).fetchone()["id"]


def event(db, tid, kind, age, detail=None):
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, detail, at)"
               " VALUES (%s, 'owner', %s, %s, now() - %s::interval)", (tid, kind, detail, age))


def question(db, *, task_id=None, project="p1", age="10 days", body="b", asked="q?", state="question"):
    return db.execute(
        "INSERT INTO agent_notes (project, task_id, body, question, created_by, state, created_at)"
        " VALUES (%s, %s, %s, %s, 'alpha', %s, now() - %s::interval) RETURNING id",
        (project, task_id, body, asked, state, age)).fetchone()["id"]


def dep(db, tid, on):
    db.execute("INSERT INTO agent_task_deps (task_id, depends_on) VALUES (%s, %s)", (tid, on))


def rows(db, kind="task"):
    return {r["id"]: r for r in db.execute("SELECT * FROM waits_on_person WHERE kind = %s", (kind,)).fetchall()}


def test_applies_twice(wp):
    wp.execute(MIGRATION)
    wp.execute(MIGRATION)


def test_columns_and_a_task_row(wp):
    t = task(wp)
    wp.execute("UPDATE agent_tasks SET due_at = '2027-01-05 12:00+00' WHERE id = %s", (t,))
    r = rows(wp)[t]
    assert list(r) == ["kind", "id", "person", "project", "title", "since", "days", "due_at", "holds_up"]
    assert (r["person"], r["project"], r["title"], r["days"], r["holds_up"]) == ("owner", "p1", "t", 10, 0)
    assert r["due_at"].year == 2027


@pytest.mark.parametrize("kwargs", [{"age": "6 days 23 hours"}, {"status": "hold"}, {"status": "running"},
                                    {"status": "done"}, {"assignee": "alpha"}])
def test_task_not_listed(wp, kwargs):
    task(wp, **kwargs)
    assert rows(wp) == {}


@pytest.mark.parametrize("kind, detail", [("created", None), ("released", None), ("requeued", None),
                                          ("retried", None), ("reopened", "queued"), ("stopped", None),
                                          ("dep_removed", "#1; queued")])
def test_since_is_when_it_last_became_queued(wp, kind, detail):
    t = task(wp, age="30 days")
    event(wp, t, "released", "20 days")
    event(wp, t, kind, "9 days", detail)
    assert rows(wp)[t]["days"] == 9


@pytest.mark.parametrize("kind, detail", [("commented", "x"), ("edited", None), ("dep_removed", "#1")])
def test_other_events_do_not_restart_the_wait(wp, kind, detail):
    t = task(wp, age="30 days")
    event(wp, t, kind, "1 day", detail)
    assert rows(wp)[t]["days"] == 30


def test_recently_released_is_not_listed(wp):
    t = task(wp, age="30 days")
    event(wp, t, "released", "2 days")
    assert rows(wp) == {}


def test_question(wp):
    q = question(wp, asked="x" * 300)
    r = rows(wp, "question")[q]
    assert (r["person"], r["project"], r["title"], r["days"], r["holds_up"], r["due_at"]) == (
        "owner", "p1", "x" * 200, 10, 0, None)


def test_question_without_sponsor_or_question_text(wp):
    q = question(wp, project="p2", asked=None, body="the body")
    r = rows(wp, "question")[q]
    assert (r["person"], r["title"]) == (None, "the body")


def test_question_with_two_sponsors_is_one_row(wp):
    wp.execute("INSERT INTO entity_people (key, display, role) VALUES ('aaa', 'A', 'member') ON CONFLICT DO NOTHING")
    wp.execute("INSERT INTO agent_project_sponsors (project, person) VALUES ('p1', 'aaa')")
    question(wp)
    try:
        assert [r["person"] for r in rows(wp, "question").values()] == ["owner"]
    finally:
        wp.execute("DELETE FROM entity_people WHERE key = 'aaa'")


@pytest.mark.parametrize("kwargs", [{"age": "6 days"}, {"state": "open"}, {"state": "ingested"}])
def test_question_not_listed(wp, kwargs):
    question(wp, **kwargs)
    assert rows(wp, "question") == {}


def test_holds_up_counts_open_tasks_directly_and_through_others(wp):
    root = task(wp)
    a, b, c = (task(wp, assignee="alpha", status="hold") for _ in range(3))
    gone = task(wp, assignee="alpha", status="cancelled")
    dep(wp, a, root)
    dep(wp, b, root)
    dep(wp, c, a)
    dep(wp, c, b)  # two paths, counted once
    dep(wp, gone, root)
    q = question(wp, task_id=root, project=None)
    assert rows(wp)[root]["holds_up"] == 3
    r = rows(wp, "question")[q]
    assert (r["holds_up"], r["project"], r["person"]) == (3, "p1", "owner")


@pytest.mark.parametrize("between", ["done", "cancelled"])
def test_holds_up_stops_at_a_finished_task(wp, between):
    root = task(wp)
    middle = task(wp, assignee="alpha", status=between)
    last = task(wp, assignee="alpha", status="hold")
    dep(wp, middle, root)
    dep(wp, last, middle)
    assert rows(wp)[root]["holds_up"] == 0
    q = question(wp, task_id=middle, project=None)
    assert rows(wp, "question")[q]["holds_up"] == 0


def test_a_dependency_cycle_ends(wp):
    root = task(wp)
    a, b = (task(wp, assignee="alpha", status="hold") for _ in range(2))
    dep(wp, a, root)
    dep(wp, b, a)
    dep(wp, root, b)
    wp.execute("SET statement_timeout = '5s'")
    assert rows(wp)[root]["holds_up"] == 2


def test_readers_of_rule_violations_read_it(wp):
    grants = "SELECT grantee FROM information_schema.role_table_grants WHERE table_name = %s AND " \
             "table_schema = current_schema() AND privilege_type = 'SELECT'"
    mine = {r["grantee"] for r in wp.execute(grants, ("waits_on_person",)).fetchall()}
    theirs = {r["grantee"] for r in wp.execute(grants, ("rule_violations",)).fetchall()}
    assert mine == theirs
