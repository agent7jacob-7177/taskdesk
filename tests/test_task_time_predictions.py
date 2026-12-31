"""050_task_time_predictions.sql (task 2500): run times, predictions, adjustments, results and efficiency. All rows
are made up; "alpha" is the main agent of the example seed."""
import psycopg
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "050_task_time_predictions.sql").read_text()
T0 = "2026-01-05 08:00+00"


def task(db, status="done", size="M", worker="Claude Code Sonnet", assignee="beta", title="t", **cols):
    cols = {"created_by": "o", "assignee": assignee, "title": title, "brief": "b", "status": status, "size": size,
            "worker": worker, **cols}
    return db.execute(f"INSERT INTO agent_tasks ({', '.join(cols)}) "  # noqa: S608 fixed names
                      f"VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id", list(cols.values())).fetchone()["id"]


def event(db, tid, kind, minute):
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) "
               "VALUES (%s, 'x', %s, %s::timestamptz + make_interval(mins => %s))", (tid, kind, T0, minute))


def run(db, tid, start=0, minutes=10, worker="Claude Code Sonnet", used_model=None, rework=False, result="done"):
    db.execute("INSERT INTO agent_task_runs (task_id, worker, used_model, rework, result, started_at, ended_at) "
               "VALUES (%s, %s, %s, %s, %s, %s::timestamptz + make_interval(mins => %s), "
               "%s::timestamptz + make_interval(mins => %s))",
               (tid, worker, used_model, rework, result, T0, start, T0, start + minutes))


def times(db, tid):
    return db.execute("SELECT * FROM task_run_times WHERE task_id = %s ORDER BY started_at, ended_at",
                      (tid,)).fetchall()


def efficiency(db, model="sonnet", size="M", review=False):
    return db.execute("SELECT * FROM worker_efficiency WHERE model = %s AND size = %s AND review = %s",
                      (model, size, review)).fetchone()


def predict(db, tid, model="sonnet", typical=20, limit=60):
    db.execute("INSERT INTO task_time_predictions (task_id, model, typical_minutes, limit_minutes, similar_tasks, "
               "basis, version) VALUES (%s, %s, %s, %s, 30, 'table', 'v1')", (tid, model, typical, limit))


def adjust(db, reason="because", **kw):
    args = ", ".join(f"p_{k} => %({k})s" for k in kw)
    return db.execute(f"SELECT time_adjust('owner', %(reason)s, {args}) AS id",  # noqa: S608 fixed names
                      {"reason": reason, **kw}).fetchone()["id"]


def result(db, tid):
    return db.execute("SELECT * FROM time_results WHERE task_id = %s", (tid,)).fetchone()


def test_applies_twice(db):
    with db.transaction(force_rollback=True):  # do not leave the old views in the shared schema
        db.execute(MIGRATION)
        db.execute(MIGRATION)


def test_every_column_has_a_comment(db):
    missing = db.execute(
        "SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
        "WHERE c.relnamespace = current_schema()::regnamespace AND a.attnum > 0 AND NOT a.attisdropped "
        "AND c.relname = ANY (ARRAY['task_run_times', 'task_time_predictions', 'time_adjustments', 'time_results', "
        "'worker_efficiency']) AND (col_description(c.oid, a.attnum) IS NULL "
        "OR obj_description(c.oid, 'pg_class') IS NULL)").fetchall()
    assert missing == []


def test_run_records_win_over_events_and_open_runs_are_not_rows(db):
    tid = task(db)
    event(db, tid, "claimed", 0)
    event(db, tid, "done", 500)
    run(db, tid, minutes=12, used_model="claude-opus-9")
    db.execute("INSERT INTO agent_task_runs (task_id, worker) VALUES (%s, 'Claude Code Sonnet')", (tid,))
    [r] = times(db, tid)
    assert (r["source"], float(r["minutes"]), r["model"], r["counts"]) == ("runs", 12.0, "opus", True)


def test_events_run_from_the_first_start_to_done(db):
    tid = task(db, worker="local Qwen on beta")
    for kind, minute in (("claimed", 0), ("running", 2), ("done", 30)):
        event(db, tid, kind, minute)
    [r] = times(db, tid)
    assert (r["source"], float(r["minutes"]), r["model"]) == ("events", 30.0, "local")


@pytest.mark.parametrize("used_model,worker", [
    ("gpt-6.2-sol", "Worker on beta"),
    ("gpt", "Worker on beta"),
    (None, "GPT (ChatGPT) on beta"),
])
def test_gpt_run_family_and_efficiency(db, used_model, worker):
    tid = task(db, worker=worker)
    run(db, tid, worker=worker, used_model=used_model)
    [row] = times(db, tid)
    assert (row["model"], row["counts"]) == ("gpt", True)
    summary = efficiency(db, model="gpt")
    assert summary is not None
    assert (summary["tasks"], summary["accepted_first_time"], summary["typical_minutes"]) == (1, 1, 10)


def test_gpt_keeps_existing_families_separate(db):
    for model, used_model, worker in (
        ("opus", "claude-opus-9", "Claude Code Opus"),
        ("sonnet", "claude-sonnet-9", "Claude Code Sonnet (antigravity_claude_gpt)"),
        ("haiku", "claude-haiku-9", "Claude Code Haiku"),
        ("gemini", "gemini-9", "Gemini in Antigravity"),
        ("local", "qwen-9", "local Qwen on beta"),
    ):
        for recorded in (used_model, None):
            tid = task(db, worker=worker)
            run(db, tid, worker=worker if recorded is None else "Worker on beta", used_model=recorded)
            [row] = times(db, tid)
            assert row["model"] == model
        assert efficiency(db, model=model)["tasks"] == 2

    run(db, task(db), worker="GPT (ChatGPT) on beta", used_model="gpt-6.2-sol")
    summary = efficiency(db, model="gpt")
    assert summary is not None and summary["tasks"] == 1


@pytest.mark.parametrize("restart", ["requeued", "retried", "reopened", "stopped"])
def test_the_clock_starts_again_after_a_requeue(db, restart):
    tid = task(db)
    for kind, minute in (("claimed", 0), (restart, 100), ("claimed", 200), ("running", 201), ("done", 215)):
        event(db, tid, kind, minute)
    [r] = times(db, tid)
    assert float(r["minutes"]) == 15.0


def test_no_start_is_marked(db):
    tid = task(db)
    for kind, minute in (("claimed", 0), ("requeued", 1), ("done", 9)):
        event(db, tid, kind, minute)
    [r] = times(db, tid)
    assert (r["counts"], r["excluded"], r["minutes"]) == (False, "no start", None)
    assert efficiency(db) is None and result(db, tid) is None


@pytest.mark.parametrize("recorded", [True, False])
def test_retro_rows_are_marked_and_left_out(db, recorded):
    tid = task(db, progress='{"retro": true}')
    if recorded:
        run(db, tid)
    else:
        event(db, tid, "started", 0)
        event(db, tid, "done", 5)
    [r] = times(db, tid)
    assert (r["counts"], r["excluded"]) == (False, "retro")
    assert efficiency(db) is None and result(db, tid) is None


@pytest.mark.parametrize("minutes,result_,why", [
    (0, "done", "too short"), (1, "done", None), (12, "crashed", "not finished"), (12, "cancelled", "not finished"),
    (600, "done", None)])
def test_unfinished_and_trial_runs_are_marked(db, minutes, result_, why):
    tid = task(db)
    run(db, tid, minutes=minutes, result=result_)
    assert [r["excluded"] for r in times(db, tid)] == [why]


@pytest.mark.parametrize("minutes,why", [(480, None), (481, "too long")])
def test_event_times_of_a_task_left_open_are_marked(db, minutes, why):
    tid = task(db)
    event(db, tid, "started", 0)
    event(db, tid, "done", minutes)
    assert [r["excluded"] for r in times(db, tid)] == [why]


def test_a_crashed_run_is_no_time_but_not_accepted_first_time(db):
    tid = task(db)
    run(db, tid, minutes=2, result="crashed")
    run(db, tid, start=10, minutes=20)
    e = efficiency(db)
    assert (e["tasks"], e["accepted_first_time"], float(e["typical_minutes"])) == (1, 0, 20.0)


@pytest.mark.parametrize("worker,assignee,main", [
    ("alpha main (Opus)", "beta", True), ("alpha", "beta", True), ("Claude Code Opus, alpha main (Opus)", "beta", True),
    (None, "alpha", True), (None, "alpha-main", True),
    ("alpha subagent (Opus)", "alpha", False), ("Claude Code Opus", "alpha", False), (None, "beta", False)])
def test_rows_of_the_main_agent_are_marked(db, worker, assignee, main):
    tid = task(db, worker=worker, assignee=assignee)
    event(db, tid, "started", 0)
    event(db, tid, "done", 5)
    [r] = times(db, tid)
    assert r["excluded"] == ("main agent" if main else None)


@pytest.mark.parametrize("child_recorded", [True, False])
def test_a_lane_copy_and_its_parent_count_once(db, child_recorded):
    parent = task(db)
    event(db, parent, "started", 0)
    event(db, parent, "done", 90)
    child = task(db, parent_id=parent, title="copy")
    if child_recorded:
        run(db, child, minutes=20)
    else:
        event(db, child, "claimed", 0)
        event(db, child, "done", 20)
    assert [r["excluded"] for r in times(db, parent)] == ["lane copy"]
    assert [r["counts"] for r in times(db, child)] == [True]
    e = efficiency(db)
    assert e["tasks"] == 1 and float(e["typical_minutes"]) == 20.0


def test_a_review_child_or_an_uncountable_child_leaves_the_parent_in(db):
    parent = task(db)
    run_parent = task(db)
    for tid in (parent, run_parent):
        event(db, tid, "started", 0)
    event(db, parent, "done", 30)
    run(db, run_parent, minutes=30)
    run(db, task(db, parent_id=parent, title="Review pull request 1"))
    run(db, task(db, parent_id=parent, progress='{"retro": true}'))
    run(db, task(db, parent_id=run_parent))  # the parent has its own record: its run is separate work
    assert [r["counts"] for r in times(db, parent)] == [True]
    assert [r["counts"] for r in times(db, run_parent)] == [True]


def test_efficiency_groups_by_size_and_review_and_marks_thin(db):
    for i in range(20):
        run(db, task(db), minutes=i + 1)
    run(db, task(db, size="S"), minutes=100)
    run(db, task(db, title="Review pull request 2"), minutes=200)
    run(db, task(db, labels=["review"]), minutes=300)
    m = efficiency(db)
    assert (m["tasks"], m["thin"], float(m["typical_minutes"]), float(m["limit_minutes"])) == (20, False, 10.5, 18.1)
    assert (efficiency(db, size="S")["tasks"], efficiency(db, size="S")["thin"]) == (1, True)
    assert (efficiency(db, review=True)["tasks"], float(efficiency(db, review=True)["typical_minutes"])) == (2, 250.0)


def test_nineteen_tasks_are_thin(db):
    for _ in range(19):
        run(db, task(db))
    assert efficiency(db)["thin"] is True


def test_accepted_first_time_and_time_to_an_accepted_result(db):
    run(db, task(db), minutes=10)
    reworked = task(db)
    run(db, reworked, minutes=10, rework=True)
    run(db, reworked, start=60, minutes=40, worker="Claude Code Opus")  # counted once, in the first run's group
    run(db, task(db, status="failed"), minutes=10, result="failed")
    sent_back = task(db)
    run(db, sent_back, minutes=10)
    task(db, parent_id=sent_back, title="Review it", status="queued", result="VERDICT: CHANGES")
    run(db, task(db, status="running"), minutes=10)  # not finished: not judged
    e = efficiency(db)
    assert (e["tasks"], e["accepted_first_time"]) == (4, 1)
    assert float(e["accepted_minutes"]) == 40.0  # 10 + 3/4 x 40
    assert efficiency(db, model="opus") is None


def test_a_lane_copy_is_not_accepted_when_the_tracked_task_was_sent_back(db):
    parent = task(db, status="queued")
    run(db, task(db, parent_id=parent))
    task(db, parent_id=parent, title="Review it", status="queued", result="VERDICT: CHANGES")
    assert efficiency(db)["accepted_first_time"] == 0


def test_results_show_raw_adjusted_and_real(db):
    tid = task(db, status="queued")
    predict(db, tid)
    predict(db, tid, model="opus", typical=5, limit=9)
    adjust(db, task=tid, typical=45, **{"from": T0})
    run(db, tid, minutes=30, rework=True)
    run(db, tid, start=40, minutes=5)
    db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = %s", (tid,))
    r = result(db, tid)
    assert (r["typical_minutes"], r["limit_minutes"]) == (20, 60)
    assert (r["adjusted_typical_minutes"], r["adjusted_limit_minutes"]) == (45, 60)
    assert (float(r["first_run_minutes"]), float(r["real_minutes"]), r["runs"]) == (30.0, 35.0, 2)


def test_group_factor_and_an_ended_adjustment(db):
    group = {"model": "sonnet", "size": "M", "review": False}
    ended = adjust(db, factor=10, until="2026-01-05 07:00+00", **group, **{"from": "2026-01-01 00:00+00"})
    live = adjust(db, factor=2, **group, **{"from": "2026-01-01 00:00+00"})
    tid = task(db, status="queued")
    predict(db, tid)
    run(db, tid)
    db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = %s", (tid,))
    r = result(db, tid)
    assert (r["adjustment_id"], r["adjusted_typical_minutes"], r["adjusted_limit_minutes"]) == (live, 40, 120)
    assert r["adjustment_id"] != ended
    # ending it today does not rewrite a task that started while it was in force
    adjust(db, "wrong", end=live)
    assert result(db, tid)["adjustment_id"] == live


def test_a_task_adjustment_ended_before_the_finish_is_not_applied(db):
    tid = task(db, status="queued")
    predict(db, tid)
    aid = adjust(db, task=tid, typical=90, **{"from": "2026-01-01 00:00+00"})
    adjust(db, "no longer true", end=aid, until="2026-01-02 00:00+00")
    run(db, tid)
    db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = %s", (tid,))
    r = result(db, tid)
    assert (r["adjustment_id"], r["adjusted_typical_minutes"], r["adjusted_limit_minutes"]) == (None, 20, 60)


def test_adjustment_of_the_tracked_task_reaches_its_lane_copy(db):
    parent = task(db, status="queued")
    aid = adjust(db, task=parent, limit=200, **{"from": T0})
    child = task(db, parent_id=parent)
    run(db, child)
    r = result(db, child)
    assert (r["adjustment_id"], r["adjusted_limit_minutes"], r["adjusted_typical_minutes"]) == (aid, 200, None)


def test_time_adjust_writes_events_and_records_the_end(db):
    tid = task(db, status="queued")
    aid = adjust(db, "large diff", task=tid, typical=45)
    assert adjust(db, "done with it", end=aid) == aid
    kinds = db.execute("SELECT kind, actor, detail FROM agent_task_events WHERE task_id = %s ORDER BY id",
                       (tid,)).fetchall()
    assert [k["kind"] for k in kinds] == ["time_adjusted", "time_adjust_ended"]
    assert "typical 45 min" in kinds[0]["detail"] and "large diff" in kinds[0]["detail"]
    row = db.execute("SELECT * FROM time_adjustments WHERE id = %s", (aid,)).fetchone()
    assert (row["made_by"], row["ended_by"], row["end_reason"]) == ("owner", "owner", "done with it")
    assert row["until_at"] is not None
    with pytest.raises(psycopg.errors.CheckViolation, match="already ended"):
        adjust(db, end=aid)


def test_ending_one_that_has_not_begun_leaves_an_empty_window(db):
    aid = adjust(db, model="opus", size="L", review=True, factor=2, **{"from": "2099-01-01 00:00+00"})
    adjust(db, end=aid)
    row = db.execute("SELECT * FROM time_adjustments WHERE id = %s", (aid,)).fetchone()
    assert row["until_at"] == row["from_at"]


@pytest.mark.parametrize("kw", [
    {"factor": 2}, {"model": "sonnet", "factor": 2}, {"task": "T", "model": "sonnet", "factor": 2},
    {"task": "T"}, {"task": "T", "factor": 2, "typical": 5}, {"task": "T", "typical": 0},
    {"task": "T", "typical": 10, "limit": 5}, {"task": "T", "factor": 2, "reason": " "}])
def test_time_adjust_refuses(db, kw):
    tid = task(db)
    kw = {k: tid if v == "T" else v for k, v in kw.items()}
    with pytest.raises(psycopg.errors.CheckViolation):
        adjust(db, **kw)


def test_adjustments_are_never_deleted_or_rewritten(db):
    tid = task(db)
    aid = adjust(db, task=tid, factor=2)
    for stmt in ("DELETE FROM time_adjustments WHERE id = %s",
                 "UPDATE time_adjustments SET factor = 3 WHERE id = %s"):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(stmt, (aid,))


@pytest.mark.parametrize("start", ["status", "event", "run"])
def test_a_prediction_is_kept_once_the_task_has_started(db, start):
    tid = task(db, status="queued")
    predict(db, tid)
    db.execute("UPDATE task_time_predictions SET typical_minutes = 25 WHERE task_id = %s", (tid,))
    if start == "status":
        db.execute("UPDATE agent_tasks SET status = 'running' WHERE id = %s", (tid,))
    elif start == "event":
        event(db, tid, "claimed", 0)
    else:
        run(db, tid)
    for stmt in ("UPDATE task_time_predictions SET typical_minutes = 30 WHERE task_id = %s",
                 "DELETE FROM task_time_predictions WHERE task_id = %s"):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(stmt, (tid,))


def test_deleting_a_task_takes_its_predictions_and_adjustments(db):
    tid = task(db)
    predict(db, tid)
    adjust(db, task=tid, factor=2)
    db.execute("DELETE FROM agent_task_events WHERE task_id = %s", (tid,))
    db.execute("DELETE FROM agent_tasks WHERE id = %s", (tid,))
    for table in ("task_time_predictions", "time_adjustments"):
        assert db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 0  # noqa: S608 fixed names


@pytest.fixture
def grants_db(db):
    with db.transaction(force_rollback=True):
        db.execute(MIGRATION)  # repeats the grants for a role made after the schema was built
        yield db


def test_rights(grants_db):
    db = grants_db
    assert db.execute("SELECT count(*) AS n FROM pg_proc p WHERE p.pronamespace = current_schema()::regnamespace "
                      "AND p.proname LIKE '%%time\\_%%adjust%%' AND EXISTS (SELECT 1 FROM aclexplode(coalesce("
                      "p.proacl, acldefault('f', p.proowner))) a WHERE a.grantee = 0)").fetchone()["n"] == 0

    def can(role, table, right):
        return db.execute("SELECT has_table_privilege(%s, %s, %s) AS x", (role, table, right)).fetchone()["x"]

    for role in ("task_advisor", "taskdesk_app"):  # roles may be absent on this cluster (tests never create roles)
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            continue
        for name in ("task_run_times", "task_time_predictions", "time_adjustments", "time_results",
                     "worker_efficiency"):
            assert can(role, name, "SELECT"), (role, name)
        assert not can(role, "time_adjustments", "INSERT")
        assert can(role, "task_time_predictions", "INSERT") is (role == "task_advisor")
