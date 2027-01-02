"""Data layer: reads, writes and pool behaviour against the throwaway schema."""
from datetime import datetime
from decimal import Decimal

import psycopg
import pytest

from taskdesk.config import Settings
from taskdesk.db import Database, Filters

ROW_KEYS = {"id", "title", "project", "project_name", "phase", "kind", "assignee", "state", "status", "hold_reason",
            "labels", "size", "priority", "worker", "cost_usd", "waiting_on", "updated_at", "started_at", "locked",
            "start_after", "due_at", "attachments", "attachments_review"}
COLUMNS = ("needs", "todo", "prog", "prob")


@pytest.fixture
def data(db, schema, test_dsn):
    """A Database on the throwaway schema; ``db`` has emptied the tables first."""
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name, repo) VALUES ('demo', 'Demo', 'o/demo'), "
               "('other', 'Other', NULL)")
    yield database
    database.close()


def make(data, title="t", assignee="worker", **fields):
    return data.create({"title": title, "assignee": assignee, **fields})


def row(db, task_id):
    return db.execute("SELECT * FROM agent_tasks WHERE id = %s", (task_id,)).fetchone()


def assert_event(db, task_id, kind):
    found = db.execute("SELECT actor FROM agent_task_events WHERE task_id = %s AND kind = %s",
                       (task_id, kind)).fetchall()
    assert [e["actor"] for e in found] == ["owner"]


def set_status(db, task_id, status):
    db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, task_id))


def ids(rows):
    return [r["id"] for r in rows]


def one_of_each(data, db):
    made = {
        "needs": make(data, "needs", assignee="owner"),
        "todo": make(data, "todo"),
        "prog": make(data, "prog", assignee="beta"),
        "hold": make(data, "hold", hold=True),
        "prob": make(data, "prob"),
        "done": make(data, "done"),
    }
    set_status(db, made["prog"], "claimed")
    set_status(db, made["prob"], "failed")
    data.done(made["done"], "ok", None, None)
    return made


def test_board_groups_each_state_and_marks_locked_rows(data, db):
    made = one_of_each(data, db)
    cancelled = make(data, "gone")
    data.cancel(cancelled)
    board = data.board(Filters())
    assert {key: ids(rows) for key, rows in board.items()} == {key: [made[key]] for key in COLUMNS}
    assert board.hold_counts == {"total": 1, "manual": 1, "deps": 0, "scheduled": 0}
    assert board.done_count == 1
    assert set(board["todo"][0]) == ROW_KEYS | {"idle_hours"}
    assert board["prog"][0]["locked"] is True
    assert board["todo"][0]["locked"] is False


def test_running_row_is_locked(data, db):
    task_id = make(data)
    set_status(db, task_id, "running")
    assert data.tasks(Filters())[0]["locked"] is True


def test_board_leaves_out_done_older_than_seven_days(data, db):
    old, recent = make(data, "old"), make(data, "recent")
    for task_id, age in ((old, "8 days"), (recent, "6 days")):
        data.done(task_id, "ok", None, None)
        db.execute("UPDATE agent_tasks SET updated_at = now() - %s::interval WHERE id = %s", (age, task_id))
    assert data.board(Filters()).done_count == 1


def test_counts_cover_all_rows_and_ignore_the_state_filter(data, db):
    made = one_of_each(data, db)
    db.execute("UPDATE agent_tasks SET updated_at = now() - interval '30 days' WHERE id = %s", (made["done"],))
    data.cancel(make(data, "gone"))
    expected = {key: 1 for key in (*COLUMNS, "hold", "done")} | {"cancelled": 1, "all": 7}
    assert data.counts(Filters()) == expected
    assert data.counts(Filters(state="todo")) == expected
    assert data.counts(Filters(assignee="owner"))["all"] == 1


@pytest.mark.parametrize(("name", "value", "fields"), [
    ("project", "demo", {"project": "demo"}),
    ("phase", "1 Test", {"phase": "1 Test"}),
    ("assignee", "someone", {"assignee": "someone"}),
    ("kind", "admin", {"kind": "admin"}),
])
def test_filter_by_column(data, name, value, fields):
    wanted = data.create({"title": "wanted", "assignee": "worker", **fields})
    make(data, "unwanted", project="other", phase="2 Else")
    filters = Filters(**{name: value})
    assert ids(data.tasks(filters)) == [wanted]
    assert [r["id"] for rows in data.board(filters).values() for r in rows] == [wanted]


def test_filter_project_none_selects_rows_without_a_project(data):
    # project=none (task 1621): rows whose project is NULL; with other keys the conditions are ORed.
    loose = make(data, "loose")
    demo = make(data, "in demo", project="demo")
    make(data, "in other", project="other")
    assert ids(data.tasks(Filters(project="none"))) == [loose]
    assert sorted(ids(data.tasks(Filters(project="none,demo")))) == sorted([loose, demo])
    assert data.counts(Filters(project="demo,none"))["all"] == 2


def test_filter_by_state_takes_board_key_or_view_state(data, db):
    made = one_of_each(data, db)
    assert ids(data.tasks(Filters(state="needs"))) == [made["needs"]]
    assert ids(data.tasks(Filters(state="needs owner"))) == [made["needs"]]
    data.cancel(made["todo"])
    assert ids(data.tasks(Filters(state="cancelled"))) == [made["todo"]]


def test_q_matches_title_ignoring_case(data):
    wanted = make(data, "Nightly Backup")
    make(data, "other")
    assert ids(data.tasks(Filters(q="bAcKuP"))) == [wanted]


def test_q_matches_id_with_or_without_hash(data):
    wanted = make(data, "alpha")
    make(data, "beta")
    assert ids(data.tasks(Filters(q=f"#{wanted}"))) == [wanted]
    assert ids(data.tasks(Filters(q=str(wanted)))) == [wanted]


@pytest.mark.parametrize(("q", "title", "decoy"), [
    ("100%", "reach 100% coverage", "reach 1000 users"),
    ("a_b", "rename a_b", "rename axb"),
    ("c\\d", "path c\\d", "path cd"),
])
def test_q_wildcards_match_literally(data, q, title, decoy):
    wanted = make(data, title)
    make(data, decoy)
    assert ids(data.tasks(Filters(q=q))) == [wanted]


def test_injection_in_q_and_sort_does_no_harm(data, db):
    first, second = make(data, "a"), make(data, "b")
    assert data.tasks(Filters(q="'; DROP TABLE agent_tasks; --")) == []
    assert data.tasks(Filters(q="x' OR '1'='1")) == []
    assert ids(data.tasks(Filters(), sort="id; DROP TABLE agent_tasks; --")) == [second, first]
    assert db.execute("SELECT count(*) AS n FROM agent_tasks").fetchone()["n"] == 2


@pytest.mark.parametrize("key", ["id", "title", "project", "phase", "assignee", "state", "priority", "updated_at",
                                 "created_at"])
def test_sort_whitelist_in_both_directions(data, db, key):
    # Every key orders low before high; low is created second so id order cannot pass for the others.
    high = make(data, "b", assignee="zed", project="other", phase="2", priority=5)
    low = make(data, "a", assignee="amy", project="demo", phase="1", priority=1)
    set_status(db, high, "failed")  # state "problem" sorts before "todo"
    db.execute("UPDATE agent_tasks SET created_at = now() - interval '2 days', "
               "updated_at = now() - interval '2 days' WHERE id = %s", (low,))
    expected = {"id": [high, low], "state": [high, low]}.get(key, [low, high])
    assert ids(data.tasks(Filters(), sort=key)) == expected
    assert ids(data.tasks(Filters(), sort=f"-{key}")) == expected[::-1]


@pytest.mark.parametrize("sort", ["nonsense", "--id", "brief", ""])
def test_unknown_sort_falls_back_to_newest_update_first(data, db, sort):
    older, newer = make(data), make(data)
    db.execute("UPDATE agent_tasks SET updated_at = now() + interval '1 hour' WHERE id = %s", (older,))
    assert ids(data.tasks(Filters(), sort=sort)) == [older, newer]


def test_tasks_limit_and_offset(data):
    first, second, third = make(data), make(data), make(data)
    assert ids(data.tasks(Filters(), sort="id", limit=1, offset=1)) == [second]
    assert ids(data.tasks(Filters(), sort="id")) == [first, second, third]


def test_task_returns_row_and_relations(data, db):
    parent = make(data, "parent", kind="epic")
    dep = make(data, "dep")
    task_id = make(data, "main", brief="the brief", parent_id=parent, depends_on=[dep], github_ref="o/r#1",
                   workdir="/w", labels=["x", "y"], size="M")
    child = make(data, "child", parent_id=task_id)
    blocked = make(data, "later", depends_on=[task_id])
    task = data.task(task_id)
    assert ROW_KEYS | {"brief", "result", "result_url", "error", "github_ref", "workdir", "created_at",
                       "parent_id"} <= set(task)
    assert (task["brief"], task["github_ref"], task["workdir"], task["labels"], task["size"]) == (
        "the brief", "o/r#1", "/w", ["x", "y"], "M")
    assert task["project"] is None
    assert datetime.fromisoformat(task["updated_at"]) == row(db, task_id)["updated_at"]
    assert task["waits_on"] == [{"id": dep, "title": "dep", "state": "todo"}]
    assert task["blocks"] == [{"id": blocked, "title": "later", "state": "waiting"}]
    assert task["parent"] == {"id": parent, "title": "parent", "kind": "epic"}
    assert task["children"] == [{"id": child, "title": "child", "state": "todo"}]
    assert [e["kind"] for e in task["events"]] == ["held", "created"]
    assert set(task["events"][0]) == {"at", "actor", "kind", "detail"}


def test_task_events_are_capped_at_the_newest_100(data, db):
    task_id = make(data)
    db.execute("INSERT INTO agent_task_events (task_id, at, actor, kind, detail) "
               "SELECT %s, now() + make_interval(secs => n), 'x', 'note', n::text FROM generate_series(1, 120) n",
               (task_id,))
    events = data.task(task_id)["events"]
    assert [e["detail"] for e in events] == [str(n) for n in range(120, 20, -1)]


def test_task_unknown_id_is_none(data):
    assert data.task(999999999) is None


def test_projects_with_phase_progress(data):
    data.done(make(data, project="demo", phase="1"), "ok", None, None)
    make(data, project="demo", phase="1")
    assert data.projects() == [
        {"key": "demo", "name": "Demo", "repo": "o/demo", "phases": [
            {"phase": "1", "total": 2, "done": 1, "in_progress": 0, "ready": 1, "on_hold": 0, "problem": 0}]},
        {"key": "other", "name": "Other", "repo": None, "phases": []},
    ]


def test_options(data):
    make(data, assignee="zed", project="demo", phase="2", labels=["b", "a"])
    make(data, assignee="zed", project="demo", phase="1", labels=["a"])
    assert data.options() == {
        "projects": [{"key": "demo", "name": "Demo"}, {"key": "other", "name": "Other"}],
        "phases": {"demo": ["1", "2"], "other": []},
        "assignees": ["alpha", "beta", "gamma", "owner", "zed"],
        "labels": ["a", "b"],
    }


def test_search_tasks_puts_the_exact_id_first_and_honours_limit(data):
    target = make(data, "target")
    mention = make(data, f"follow up on #{target}")
    found = data.search_tasks(f"#{target}")
    assert ids(found) == [target, mention]
    assert found[0] == {"id": target, "title": "target", "state": "todo", "project": "(none)"}
    assert ids(data.search_tasks(f"#{target}", limit=1)) == [target]
    assert ids(data.search_tasks("FOLLOW")) == [mention]


def test_search_tasks_by_words_open_first_and_empty_query(data, db):
    closed = make(data, "gamma alpha widget")
    data.done(closed, "ok", None, None)
    open_one = make(data, "alpha beta gamma")
    # Make closed newer so only "open first" puts open_one ahead.
    db.execute("UPDATE agent_tasks SET updated_at = now() + interval '1 minute' WHERE id = %s", (closed,))
    assert ids(data.search_tasks("gamma alpha")) == [open_one, closed]
    assert ids(data.search_tasks("")) == [closed, open_one]


def test_release_preview(data):
    first, other = make(data, "first"), make(data, "other")
    releasing = make(data, "releasing", depends_on=[first])
    waiting = make(data, "waiting", assignee="beta", depends_on=[first, other])
    dispatched = make(data, "dispatched", assignee="beta", depends_on=[first])
    admin = make(data, "admin", assignee="beta", kind="admin", depends_on=[first])
    make(data, "held by hand", depends_on=[first], hold=True)
    preview = {r["id"]: r for r in data.release_preview(first)}
    assert set(preview) == {releasing, waiting, dispatched, admin}
    assert preview[releasing] == {"id": releasing, "title": "releasing", "assignee": "worker", "kind": "task",
                                  "will_release": True, "still_waiting_on": [], "dispatcher_starts": False}
    assert (preview[waiting]["will_release"], preview[waiting]["still_waiting_on"],
            preview[waiting]["dispatcher_starts"]) == (False, [other], False)
    assert preview[dispatched]["dispatcher_starts"] is True
    assert (preview[admin]["will_release"], preview[admin]["dispatcher_starts"]) == (True, False)


def test_release_dependents_keeps_epic_on_hold(data, db):
    """When a dependency is done, tasks are queued but epics stay on hold (task 1777)."""
    dep = make(data, "dep")
    epic = make(data, "epic", kind="epic", depends_on=[dep])
    task = make(data, "task", assignee="beta", depends_on=[dep])
    # Mark the dependency as done — triggers the AFTER UPDATE trigger
    data.done(dep, "ok", None, None)
    # Epic stays on hold with manual reason
    assert (row(db, epic)["status"], row(db, epic)["hold_reason"]) == ("hold", "manual")
    # The trigger fires with actor 'deps'
    evt = db.execute(
        "SELECT actor, detail FROM agent_task_events WHERE task_id = %s AND kind = 'released'",
        (epic,)).fetchone()
    assert evt["actor"] == "deps"
    assert "epic stays on hold" in evt["detail"]
    # Task is queued normally — trigger fires with actor 'deps'
    assert row(db, task)["status"] == "queued"
    assert row(db, task)["hold_reason"] is None
    evt = db.execute(
        "SELECT actor FROM agent_task_events WHERE task_id = %s AND kind = 'released'",
        (task,)).fetchone()
    assert evt["actor"] == "deps"


def test_create_passes_every_field_and_records_the_actor(data, db):
    parent, dep = make(data), make(data)
    task_id = data.create({
        "assignee": "a", "title": "full", "brief": "b", "project": "demo", "phase": "p", "kind": "admin",
        "labels": ["l"], "size": "S", "parent_id": parent, "depends_on": [dep], "hold": True, "workdir": "/w",
        "github_ref": "o/r#2", "priority": 3, "max_attempts": 5})
    made = row(db, task_id)
    expected = {"created_by": "owner", "assignee": "a", "title": "full", "brief": "b", "project": "demo",
                "phase": "p", "kind": "admin", "labels": ["l"], "size": "S", "parent_id": parent, "status": "hold",
                "hold_reason": "manual", "workdir": "/w", "github_ref": "o/r#2", "priority": 3, "max_attempts": 5}
    assert {k: made[k] for k in expected} == expected
    assert ids(data.task(task_id)["waits_on"]) == [dep]
    assert_event(db, task_id, "created")


def test_create_treats_none_as_default_and_rejects_unknown_fields(data, db):
    task_id = data.create({"title": "t", "assignee": "a", "kind": None, "priority": None, "labels": []})
    assert (row(db, task_id)["kind"], row(db, task_id)["priority"]) == ("task", 0)
    with pytest.raises(ValueError, match="created_by"):
        data.create({"title": "t", "assignee": "a", "created_by": "mallory"})


def test_edit(data, db):
    task_id = make(data)
    stamp = data.task(task_id)["updated_at"]
    assert data.edit(task_id, {"title": "new", "labels": ["z"]}, stamp) == "ok"
    assert (row(db, task_id)["title"], row(db, task_id)["labels"]) == ("new", ["z"])
    assert_event(db, task_id, "edited")


def test_edit_with_a_wrong_timestamp_is_stale(data, db):
    task_id = make(data)
    assert data.edit(task_id, {"title": "new"}, "2000-01-01T00:00:00+00:00") == "stale"
    assert row(db, task_id)["title"] == "t"


def test_start_and_stop(data, db):
    task_id = make(data)
    assert data.start(task_id) is True
    assert row(db, task_id)["started_at"] is not None
    assert_event(db, task_id, "started")
    assert data.stop(task_id) is True
    assert row(db, task_id)["started_at"] is None
    assert_event(db, task_id, "stopped")


def test_hold_and_release(data, db):
    task_id = make(data)
    assert data.hold(task_id) is True
    assert (row(db, task_id)["status"], row(db, task_id)["hold_reason"]) == ("hold", "manual")
    assert_event(db, task_id, "held")
    assert data.release(task_id) is True
    assert row(db, task_id)["status"] == "queued"
    assert_event(db, task_id, "released")


def test_release_needs_force_with_open_dependencies(data, db):
    task_id = make(data, depends_on=[make(data)])
    assert data.release(task_id) is False
    assert row(db, task_id)["status"] == "hold"
    assert data.release(task_id, force=True) is True
    assert row(db, task_id)["status"] == "queued"
    assert_event(db, task_id, "released")


def test_done_records_result_url_and_cost(data, db):
    task_id = make(data)
    assert data.done(task_id, "finished", "https://example.invalid/r", 1.25) is True
    made = row(db, task_id)
    assert (made["status"], made["result"], made["result_url"], made["cost_usd"]) == (
        "done", "finished", "https://example.invalid/r", Decimal("1.25"))
    assert_event(db, task_id, "done")


def test_refused_done_does_not_keep_the_cost(data, db):
    task_id = make(data)
    set_status(db, task_id, "running")
    assert data.done(task_id, "finished", None, 9.5) is False
    assert (row(db, task_id)["status"], row(db, task_id)["cost_usd"]) == ("running", None)


def test_cancel(data, db):
    task_id = make(data)
    assert data.cancel(task_id) is True
    assert row(db, task_id)["status"] == "cancelled"
    assert_event(db, task_id, "cancelled")


def test_cancel_failed(data, db):
    task_id = make(data)
    set_status(db, task_id, "failed")
    assert data.cancel(task_id) is True
    assert row(db, task_id)["status"] == "cancelled"
    assert_event(db, task_id, "cancelled")


def test_cancel_blocked(data, db):
    task_id = make(data)
    set_status(db, task_id, "blocked")
    assert data.cancel(task_id) is True
    assert row(db, task_id)["status"] == "cancelled"
    assert_event(db, task_id, "cancelled")


def test_cancel_done_is_false(data, db):
    task_id = make(data)
    data.done(task_id, "done", None, None)
    assert data.cancel(task_id) is False


def test_cancel_cancelled_is_false(data, db):
    task_id = make(data)
    data.cancel(task_id)
    assert data.cancel(task_id) is False


def test_retry(data, db):
    task_id = make(data)
    set_status(db, task_id, "failed")
    assert data.retry(task_id, "try again") is True
    assert row(db, task_id)["status"] == "queued"
    assert "try again" in row(db, task_id)["brief"]
    assert_event(db, task_id, "retried")


@pytest.mark.parametrize(("hold", "status"), [(False, "queued"), (True, "hold")])
def test_reopen(data, db, hold, status):
    task_id = make(data)
    data.cancel(task_id)
    assert data.reopen(task_id, hold=hold) is True
    assert row(db, task_id)["status"] == status
    assert_event(db, task_id, "reopened")


def test_dep_add_and_remove(data, db):
    task_id, dep = make(data), make(data)
    assert data.dep_add(task_id, dep) == "ok"
    assert row(db, task_id)["status"] == "hold"
    assert ids(data.task(task_id)["waits_on"]) == [dep]
    assert_event(db, task_id, "dep_added")
    assert data.dep_remove(task_id, dep) is True
    assert row(db, task_id)["status"] == "queued"
    assert data.task(task_id)["waits_on"] == []
    assert_event(db, task_id, "dep_removed")


def test_ping(data):
    assert data.ping() is True


def test_connections_are_configured(data, schema):
    with data.pool.connection() as conn:
        assert conn.execute("SHOW search_path").fetchone()["search_path"].strip('"') == schema
        assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "10s"
        assert conn.autocommit is True
    assert (data.pool.min_size, data.pool.max_size) == (1, 4)


def test_pool_replaces_a_dead_connection_before_a_write(data, db):
    # Writes are never retried, so only the pool's check can save this one.
    task_id = make(data)
    data.pool.wait()
    # Hold every pooled connection at once to learn all their backends, then kill them all.
    held = [data.pool.getconn()]
    while data.pool.get_stats()["pool_available"]:
        held.append(data.pool.getconn())
    pids = [conn.info.backend_pid for conn in held]
    for conn in held:
        data.pool.putconn(conn)
    for pid in pids:
        assert db.execute("SELECT pg_terminate_backend(%s, 5000) AS ok", (pid,)).fetchone()["ok"]
    assert data.hold(task_id) is True


def test_read_is_retried_once_when_the_connection_dies(data):
    calls = []

    def work(conn, failures):
        calls.append(1)
        if len(calls) <= failures:
            conn.execute("SELECT pg_terminate_backend(pg_backend_pid())")
        return conn.execute("SELECT 1 AS ok").fetchone()["ok"]

    assert data._read(lambda conn: work(conn, 1)) == 1
    assert len(calls) == 2
    calls.clear()
    with pytest.raises(psycopg.OperationalError):
        data._read(lambda conn: work(conn, 2))
    assert len(calls) == 2


def test_create_passes_model_and_thinking(data, db):
    tid = data.create({"title": "t", "assignee": "worker", "size": "S", "model": "haiku", "thinking": "high"})
    row = db.execute("SELECT suggested_model, suggested_thinking, suggested_default FROM agent_tasks WHERE id = %s",
                     (tid,)).fetchone()
    assert row == {"suggested_model": "haiku", "suggested_thinking": "high", "suggested_default": False}
    assert data.edit(tid, {"suggested_thinking": "low"}, None) == "ok"
    assert data.edit(tid, {"suggested_model": "nope"}, None) == "invalid:suggested_model"


def test_pool_disables_jit(data):
    assert data._read(lambda conn: conn.execute("SHOW jit").fetchone()["jit"]) == "off"


def test_done_count_matches_board(data, db):
    recent = make(data, "recent done")
    old = make(data, "old done")
    data.done(recent, "ok", None, None)
    data.done(old, "ok", None, None)
    db.execute("UPDATE agent_tasks SET updated_at = now() - interval '8 days' WHERE id = %s", (old,))
    assert data.done_count() == data.board(Filters()).done_count
    assert data.done_count() == 1
    assert ids(data.tasks(Filters(state="done", done_days=7))) == [recent]


def test_filter_hold_reasons_and_board_counts_match(data, db):
    dep = make(data, "dep")
    manual = make(data, "manual", hold=True, project="demo")
    by_deps = make(data, "deps", depends_on=[dep], project="demo")
    sched = make(data, "sched", project="other")
    db.execute("SELECT task_schedule(%s, 'tester', '{\"start_after\": \"2035-01-01T00:00:00Z\"}'::jsonb)", (sched,))

    assert ids(data.tasks(Filters(hold="manual"))) == [manual]
    assert ids(data.tasks(Filters(hold="deps"))) == [by_deps]
    assert ids(data.tasks(Filters(hold="scheduled"))) == [sched]

    board = data.board(Filters())
    assert board.hold_counts == {"total": 3, "manual": 1, "deps": 1, "scheduled": 1}
    demo_board = data.board(Filters(project="demo"))
    assert demo_board.hold_counts == {"total": 2, "manual": 1, "deps": 1, "scheduled": 0}
