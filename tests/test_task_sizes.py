"""037_task_sizes.sql (task 2161): size check, trigger for new work rows, task_enqueue size, XL never claimed."""
import psycopg
import pytest


def plan(db, kind="task", size=None, title="t"):
    return db.execute("SELECT task_plan('owner', 'alpha', %s, 'b', p_kind => %s, p_size => %s) AS id",
                      (title, kind, size)).fetchone()["id"]


@pytest.mark.parametrize("kind", ["task", "admin"])
def test_work_row_without_a_size_is_refused(size_guard, kind):
    with pytest.raises(psycopg.errors.CheckViolation, match="needs a size"):
        plan(size_guard, kind)
    assert size_guard.execute("SELECT count(*) AS n FROM agent_tasks").fetchone()["n"] == 0


def test_raw_insert_without_a_size_is_refused(size_guard):
    with pytest.raises(psycopg.errors.CheckViolation):
        size_guard.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief) VALUES ('o', 'a', 't', 'b')")


@pytest.mark.parametrize("kind", ["epic", "gate"])
def test_epic_and_gate_need_no_size(size_guard, kind):
    assert plan(size_guard, kind)


@pytest.mark.parametrize("kind", ["task", "admin"])
@pytest.mark.parametrize("size", ["XS", "S", "M", "L", "XL"])
def test_every_size_is_accepted(size_guard, kind, size):
    tid = plan(size_guard, kind, size)
    assert size_guard.execute("SELECT size FROM agent_tasks WHERE id = %s", (tid,)).fetchone()["size"] == size


@pytest.mark.parametrize("size", ["XXL", "xs", "", "medium"])
def test_bad_size_is_refused(size_guard, size):
    with pytest.raises(psycopg.errors.CheckViolation, match="agent_tasks_size_check"):
        plan(size_guard, "task", size)
    with pytest.raises(psycopg.errors.CheckViolation, match="agent_tasks_size_check"):
        plan(size_guard, "epic", size)


def test_bad_size_is_refused_on_update(size_guard):
    tid = plan(size_guard, "task", "S")
    with pytest.raises(psycopg.errors.CheckViolation, match="agent_tasks_size_check"):
        size_guard.execute("UPDATE agent_tasks SET size = 'HUGE' WHERE id = %s", (tid,))


def test_a_size_cannot_be_cleared(size_guard):
    tid = plan(size_guard, "task", "M")
    with pytest.raises(psycopg.errors.CheckViolation, match="cannot be cleared"):
        size_guard.execute("UPDATE agent_tasks SET size = NULL WHERE id = %s", (tid,))
    with pytest.raises(psycopg.errors.CheckViolation, match="cannot be cleared"):
        size_guard.execute("SELECT task_edit(%s, 'owner', '{\"size\": null}'::jsonb, NULL)", (tid,))
    assert size_guard.execute("SELECT size FROM agent_tasks WHERE id = %s", (tid,)).fetchone()["size"] == "M"


def test_size_can_change(size_guard):
    tid = plan(size_guard, "task", "M")
    size_guard.execute("UPDATE agent_tasks SET size = 'XL' WHERE id = %s", (tid,))
    assert size_guard.execute("SELECT size FROM agent_tasks WHERE id = %s", (tid,)).fetchone()["size"] == "XL"


def test_old_closed_row_without_a_size_stays_editable(size_guard):
    # An old row: made before the trigger, closed, no size.
    size_guard.execute("ALTER TABLE agent_tasks DISABLE TRIGGER agent_tasks_size_guard")
    tid = size_guard.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status) "
        "VALUES ('o', 'a', 'old', 'b', 'done') RETURNING id").fetchone()["id"]
    size_guard.execute("ALTER TABLE agent_tasks ENABLE TRIGGER agent_tasks_size_guard")
    size_guard.execute("UPDATE agent_tasks SET result = 'edited', size = NULL WHERE id = %s", (tid,))
    size_guard.execute("UPDATE agent_tasks SET title = 'renamed' WHERE id = %s", (tid,))
    res = size_guard.execute("SELECT task_edit(%s, 'owner', '{\"title\": \"edited again\"}'::jsonb, NULL) AS r",
                             (tid,)).fetchone()["r"]
    assert res == "ok"
    row = size_guard.execute("SELECT title, size FROM agent_tasks WHERE id = %s", (tid,)).fetchone()
    assert row == {"title": "edited again", "size": None}
    # and it can be sized later
    size_guard.execute("UPDATE agent_tasks SET size = 'S' WHERE id = %s", (tid,))


def test_task_enqueue_takes_a_size_and_has_one_signature(size_guard):
    n = size_guard.execute("SELECT count(*) AS n FROM pg_proc WHERE proname = 'task_enqueue' "
                           "AND pronamespace = current_schema()::regnamespace").fetchone()["n"]
    assert n == 1
    tid = size_guard.execute("SELECT task_enqueue('o', 'alpha', 't', 'b', p_size => 'L') AS id").fetchone()["id"]
    assert size_guard.execute("SELECT size FROM agent_tasks WHERE id = %s", (tid,)).fetchone()["size"] == "L"
    tid = size_guard.execute("SELECT task_enqueue('o', 'alpha', 't', 'b', NULL, NULL, 0, 2, NULL, 'XS') AS id"
                             ).fetchone()["id"]
    assert size_guard.execute("SELECT size FROM agent_tasks WHERE id = %s", (tid,)).fetchone()["size"] == "XS"
    with pytest.raises(psycopg.errors.CheckViolation, match="needs a size"):
        size_guard.execute("SELECT task_enqueue('o', 'alpha', 't', 'b')")


def test_xl_row_is_never_claimed(size_guard):
    xl = plan(size_guard, "task", "XL", "big")
    assert size_guard.execute("SELECT id FROM task_claim('alpha', 'c1')").fetchone()["id"] is None
    ok = plan(size_guard, "task", "S", "small")
    assert size_guard.execute("SELECT id FROM task_claim('alpha', 'c1')").fetchone()["id"] == ok
    assert size_guard.execute("SELECT status FROM agent_tasks WHERE id = %s", (xl,)).fetchone()["status"] == "queued"


def test_an_epic_cannot_become_an_unsized_task(size_guard):
    tid = plan(size_guard, "epic", None, "group")
    with pytest.raises(psycopg.errors.CheckViolation, match="needs a size"):
        size_guard.execute("UPDATE agent_tasks SET kind = 'task' WHERE id = %s", (tid,))
    size_guard.execute("UPDATE agent_tasks SET kind = 'task', size = 'S' WHERE id = %s", (tid,))
