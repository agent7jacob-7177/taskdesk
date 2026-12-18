"""Tests for 032_rl_task_needs.sql: agent_tasks.needs and enqueue/plan validation (task 1441)."""
import psycopg
import pytest


def test_task_enqueue_without_needs(db):
    tid = db.execute(
        "SELECT task_enqueue('owner', 'alpha-main', 'plain', 'no needs') AS id"
    ).fetchone()["id"]
    row = db.execute("SELECT needs FROM agent_tasks WHERE id = %s", (tid,)).fetchone()
    assert row["needs"] is None

    tid9 = db.execute(
        "SELECT task_enqueue('owner', 'alpha-main', 'plain9', 'no needs', NULL, NULL, 0, 2, NULL::text[]) AS id"
    ).fetchone()["id"]
    assert db.execute("SELECT needs FROM agent_tasks WHERE id = %s", (tid9,)).fetchone()["needs"] is None


def test_task_enqueue_with_needs_normalises_and_sorts(db):
    tid = db.execute(
        "SELECT task_enqueue('owner', 'alpha-main', 'render', 'needs both', NULL, NULL, 0, 2, "
        "ARRAY['gpu:alpha', 'emulator:beta', 'gpu:alpha']) AS id"
    ).fetchone()["id"]
    row = db.execute("SELECT needs FROM agent_tasks WHERE id = %s", (tid,)).fetchone()
    assert row["needs"] == ["emulator:beta", "gpu:alpha"]


def test_task_enqueue_empty_needs_becomes_null(db):
    tid = db.execute(
        "SELECT task_enqueue('owner', 'alpha-main', 'empty', 'b', NULL, NULL, 0, 2, ARRAY[]::text[]) AS id"
    ).fetchone()["id"]
    row = db.execute("SELECT needs FROM agent_tasks WHERE id = %s", (tid,)).fetchone()
    assert row["needs"] is None


def test_task_enqueue_rejects_unknown_or_disabled_resource(db):
    with pytest.raises(psycopg.errors.RaiseException, match="unknown resource"):
        db.execute(
            "SELECT task_enqueue('owner', 'alpha-main', 'bad', 'b', NULL, NULL, 0, 2, ARRAY['gpu:missing'])"
        )
    db.execute(
        "INSERT INTO resources (key, kind, host, enabled) VALUES ('lab:omega', 'lab', 'omega', false) "
        "ON CONFLICT (key) DO UPDATE SET enabled = false"
    )
    try:
        with pytest.raises(psycopg.errors.RaiseException, match="disabled"):
            db.execute(
                "SELECT task_enqueue('owner', 'alpha-main', 'off', 'b', NULL, NULL, 0, 2, ARRAY['lab:omega'])"
            )
    finally:
        db.execute("DELETE FROM resources WHERE key = 'lab:omega'")
    assert db.execute("SELECT count(*) AS n FROM agent_tasks").fetchone()["n"] == 0


def test_task_plan_with_and_without_needs(db):
    plain = db.execute(
        "SELECT task_plan(p_created_by => 'owner', p_assignee => 'alpha-main', p_title => 'p1') AS id"
    ).fetchone()["id"]
    with_needs = db.execute(
        "SELECT task_plan('owner', 'alpha-main', 'p2', '', NULL, NULL, 'task', '{}'::text[], NULL, NULL, "
        "'{}'::bigint[], false, NULL, NULL, 0, 2, ARRAY['gpu:alpha']) AS id"
    ).fetchone()["id"]
    assert db.execute("SELECT needs FROM agent_tasks WHERE id = %s", (plain,)).fetchone()["needs"] is None
    assert db.execute("SELECT needs FROM agent_tasks WHERE id = %s", (with_needs,)).fetchone()["needs"] == ["gpu:alpha"]

    with pytest.raises(psycopg.errors.RaiseException, match="unknown resource"):
        db.execute(
            "SELECT task_plan('owner', 'alpha-main', 'p3', '', NULL, NULL, 'task', '{}'::text[], NULL, NULL, "
            "'{}'::bigint[], false, NULL, NULL, 0, 2, ARRAY['gpu:missing'])"
        )


def test_direct_insert_and_later_disable_behaviour(db):
    with pytest.raises(psycopg.errors.RaiseException, match="unknown resource"):
        db.execute(
            "INSERT INTO agent_tasks (created_by, assignee, title, brief, needs) "
            "VALUES ('owner', 'alpha-main', 'bad', 'b', ARRAY['gpu:missing'])"
        )
    tid = db.execute(
        "SELECT task_enqueue('owner', 'alpha-main', 'ok', 'b', NULL, NULL, 0, 2, ARRAY['gpu:alpha']) AS id"
    ).fetchone()["id"]
    # Disabling a resource later does not block status updates on existing tasks that already hold the need.
    db.execute("UPDATE resources SET enabled = false WHERE key = 'gpu:alpha'")
    try:
        db.execute("UPDATE agent_tasks SET status = 'cancelled' WHERE id = %s", (tid,))
    finally:
        db.execute("UPDATE resources SET enabled = true WHERE key = 'gpu:alpha'")
