"""Proves the throwaway schema loads and the existing task functions work in it."""


def test_task_plan_creates_a_row_and_an_event(db):
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('demo', 'Demo')")
    task_id = db.execute(
        "SELECT task_plan(p_created_by => 'owner', p_assignee => 'alpha-main', p_title => 'first', "
        "p_project => 'demo', p_phase => '1 Test') AS id").fetchone()["id"]
    row = db.execute("SELECT status, project, kind FROM agent_tasks WHERE id = %s", (task_id,)).fetchone()
    assert row == {"status": "queued", "project": "demo", "kind": "task"}
    kinds = [r["kind"] for r in db.execute(
        "SELECT kind FROM agent_task_events WHERE task_id = %s ORDER BY id", (task_id,))]
    assert kinds == ["created"]


def test_dependency_holds_then_releases(db):
    first = db.execute("SELECT task_plan('owner', 'alpha-main', 'a') AS id").fetchone()["id"]
    second = db.execute(
        "SELECT task_plan(p_created_by => 'owner', p_assignee => 'alpha-main', p_title => 'b', "
        "p_depends_on => ARRAY[%s]::bigint[]) AS id", (first,)).fetchone()["id"]
    state = db.execute("SELECT state, waiting_on FROM agent_task_dash WHERE id = %s", (second,)).fetchone()
    assert state == {"state": "waiting", "waiting_on": [first]}
    assert db.execute("SELECT task_close(%s, 'owner', 'done', NULL) AS ok", (first,)).fetchone()["ok"]
    assert db.execute("SELECT status FROM agent_tasks WHERE id = %s", (second,)).fetchone()["status"] == "queued"
