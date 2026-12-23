"""038_agent_task_runs.sql (task 2171): run_begin / run_end, NULL for unknown, shared quota, rework, grants."""
import json

import psycopg
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "038_agent_task_runs.sql").read_text()


def task(db, **cols):
    cols = {"created_by": "o", "assignee": "a", "title": "t", "brief": "b", **cols}
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    return db.execute(f"INSERT INTO agent_tasks ({names}) VALUES ({marks}) RETURNING id",  # noqa: S608 fixed names
                      [json.dumps(v) if isinstance(v, dict) else v for v in cols.values()]).fetchone()["id"]


def begin(db, tid, worker="Claude Code Sonnet", machine="alpha", facts=None):
    return db.execute("SELECT run_begin(%s, 'me', %s, %s, %s::jsonb) AS id",
                      (tid, worker, machine, json.dumps(facts or {}))).fetchone()["id"]


def end(db, run, result="done", facts=None):
    return db.execute("SELECT run_end(%s, 'me', %s, %s::jsonb) AS ok",
                      (run, result, json.dumps(facts or {}))).fetchone()["ok"]


def row(db, run):
    return db.execute("SELECT * FROM agent_task_runs WHERE id = %s", (run,)).fetchone()


def test_bare_run_leaves_everything_unknown_null(db):
    run = begin(db, task(db))
    r = row(db, run)
    assert r["worker"] == "Claude Code Sonnet" and r["machine"] == "alpha" and r["ended_at"] is None
    for col in ("worker_reason", "load_cpu_pct", "load_mem_pct", "load_gpu_pct", "other_work", "suggested_model",
                "suggested_thinking", "used_model", "used_thinking", "tokens_input", "quota_pool", "quota_before",
                "quota_after", "quota_shared", "rework", "rework_kind", "result"):
        assert r[col] is None, col
    assert end(db, run) is True
    r = row(db, run)
    assert r["ended_at"] is not None and r["result"] == "done"
    assert r["tokens_input"] is None and r["quota_after"] is None and r["rework"] is False


def test_full_row(db):
    tid = task(db, progress={"lane_reason": "size M"})
    run = begin(db, tid, facts={"load_cpu_pct": 12.5, "load_mem_pct": 40, "load_gpu_pct": 3,
                                "other_work": ["emulator", "gradle"], "used_model": "sonnet", "used_thinking": "medium",
                                "quota_pool": "claude_max", "quota_before": {"claude_max": 41.0}})
    end(db, run, "done", {"tokens_input": 10, "tokens_output": 20, "tokens_cache_read": 30, "tokens_cache_write": 40,
                          "quota_after": {"claude_max": 43.0}})
    r = row(db, run)
    assert r["worker_reason"] == "size M" and float(r["load_cpu_pct"]) == 12.5
    assert r["other_work"] == ["emulator", "gradle"]
    assert (r["tokens_input"], r["tokens_output"], r["tokens_cache_read"], r["tokens_cache_write"]) == (10, 20, 30, 40)
    assert r["quota_before"] == {"claude_max": 41.0} and r["quota_after"] == {"claude_max": 43.0}
    assert r["quota_shared"] is False


def test_explicit_reason_beats_lane_reason(db):
    run = begin(db, task(db, progress={"lane_reason": "old"}), facts={"worker_reason": "quota available"})
    assert row(db, run)["worker_reason"] == "quota available"


def test_run_end_twice_is_a_noop(db):
    run = begin(db, task(db))
    assert end(db, run, "done") is True
    assert end(db, run, "failed") is False
    assert row(db, run)["result"] == "done"


def test_unknown_task_is_refused(db):
    with pytest.raises(Exception, match="does not exist"):
        begin(db, 999999)


def test_suggested_columns_are_read_when_the_task_row_has_them(db):
    db.execute("ALTER TABLE agent_tasks ADD COLUMN suggested_model text, ADD COLUMN suggested_thinking text")
    tid = task(db, suggested_model="sonnet", suggested_thinking="medium")
    r = row(db, begin(db, tid))
    assert (r["suggested_model"], r["suggested_thinking"]) == ("sonnet", "medium")


def test_overlap_on_one_pool_marks_both_shared_and_keeps_tokens(db):
    pool = {"quota_pool": "claude_max"}
    a, b = begin(db, task(db), facts=pool), begin(db, task(db), facts=pool)
    end(db, a, "done", {"tokens_input": 5})
    end(db, b, "done", {"tokens_input": 7})
    ra, rb = row(db, a), row(db, b)
    assert ra["quota_shared"] is True and rb["quota_shared"] is True
    assert (ra["tokens_input"], rb["tokens_input"]) == (5, 7)


def test_overlap_marks_the_run_that_ended_first(db):
    pool = {"quota_pool": "claude_max"}
    a = begin(db, task(db), facts=pool)
    end(db, a)
    assert row(db, a)["quota_shared"] is False
    b, c = begin(db, task(db), facts=pool), begin(db, task(db), facts=pool)
    end(db, b)           # c is still open: shared
    assert row(db, b)["quota_shared"] is True and row(db, c)["quota_shared"] is not False
    end(db, c)
    assert row(db, c)["quota_shared"] is True


def test_other_pool_or_no_pool_is_not_shared(db):
    a = begin(db, task(db), facts={"quota_pool": "claude_max"})
    b = begin(db, task(db), facts={"quota_pool": "gemini_beta"})
    c = begin(db, task(db))
    for run in (a, b, c):
        end(db, run)
    assert [row(db, x)["quota_shared"] for x in (a, b, c)] == [False, False, None]


def test_stale_open_run_is_not_overlap(db):
    pool = {"quota_pool": "claude_max"}
    old = begin(db, task(db), facts=pool)
    db.execute("UPDATE agent_task_runs SET started_at = now() - interval '3 days' WHERE id = %s", (old,))
    new = begin(db, task(db), facts=pool)
    end(db, new)
    assert row(db, new)["quota_shared"] is False
    # a real overlap marks the two live runs, not the stale one
    b, c = begin(db, task(db), facts=pool), begin(db, task(db), facts=pool)
    end(db, b)
    assert row(db, c)["quota_shared"] is True and row(db, old)["quota_shared"] is None


def test_rework_attempt_over_one_is_retry(db):
    tid = task(db, attempt=2)
    run = begin(db, tid)
    end(db, run)
    r = row(db, run)
    assert r["rework"] is True and r["rework_kind"] == "retry"


def test_rework_escalated_from(db):
    run = begin(db, task(db, progress={"escalated_from": 7}))
    end(db, run)
    assert row(db, run)["rework_kind"] == "escalated"


def test_rework_from_a_review_asking_for_changes_arrives_later(db):
    tid = task(db, attempt=1)
    run = begin(db, tid)
    end(db, run)
    assert row(db, run)["rework"] is False
    task(db, parent_id=tid, result="Looks off.\nVERDICT: CHANGES\nfix x")
    assert db.execute("SELECT run_rework_refresh(%s) AS n", (tid,)).fetchone()["n"] == 1
    r = row(db, run)
    assert r["rework"] is True and r["rework_kind"] == "changes_requested"


def test_approve_or_unrelated_review_is_no_rework(db):
    tid = task(db)
    run = begin(db, tid)
    task(db, parent_id=tid, result="VERDICT: APPROVE")
    task(db, result="VERDICT: CHANGES")  # not a child
    end(db, run)
    assert row(db, run)["rework"] is False


def test_next_run_refreshes_earlier_runs(db):
    tid = task(db)
    first = begin(db, tid)
    end(db, first)
    task(db, parent_id=tid, result="VERDICT: CHANGES")
    begin(db, tid)
    assert row(db, first)["rework_kind"] == "changes_requested"


def test_negative_tokens_and_bad_percent_are_refused(db):
    run = begin(db, task(db))
    with pytest.raises(psycopg.errors.CheckViolation):
        end(db, run, facts={"tokens_input": -1})
    with pytest.raises(psycopg.errors.CheckViolation):
        begin(db, task(db), facts={"load_cpu_pct": 140})


def test_functions_are_security_definer_and_granted(db):
    rows = db.execute("SELECT proname, prosecdef FROM pg_proc WHERE pronamespace = current_schema()::regnamespace::oid "
                      "AND proname IN ('run_begin', 'run_end', 'run_rework_refresh', 'run_rework_kind')").fetchall()
    assert {r["proname"] for r in rows} == {"run_begin", "run_end", "run_rework_refresh", "run_rework_kind"}
    assert all(r["prosecdef"] for r in rows)
    # a role another test run created after this schema was built has no grants yet: the migration repeats them
    db.execute(MIGRATION)
    for role in ("agents", "agent_workers"):  # roles may be absent on this cluster (tests never create roles)
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            continue
        assert db.execute("SELECT has_function_privilege(%s, 'run_begin(bigint,text,text,text,jsonb)', 'EXECUTE') AS x",
                          (role,)).fetchone()["x"]
        assert db.execute("SELECT has_function_privilege(%s, 'run_end(bigint,text,text,jsonb)', 'EXECUTE') AS x",
                          (role,)).fetchone()["x"]
        assert db.execute("SELECT has_table_privilege(%s, 'agent_task_runs', 'SELECT') AS x", (role,)).fetchone()["x"]


def test_migration_applies_twice(db):
    run = begin(db, task(db))
    db.execute(MIGRATION)
    assert row(db, run) is not None


def test_run_end_can_correct_worker_and_pool(db):
    run = begin(db, task(db), worker="Gemini (Antigravity) on beta", facts={"quota_pool": "gemini_beta"})
    end(db, run, "done", {"worker": "local Qwen on beta", "quota_pool": None})
    r = row(db, run)
    assert r["worker"] == "local Qwen on beta" and r["quota_pool"] is None and r["quota_shared"] is None


def test_the_end_of_a_review_run_marks_the_parents_runs(db):
    tid = task(db)
    run = begin(db, tid)
    end(db, run)
    review = task(db, parent_id=tid)
    rrun = begin(db, review)
    db.execute("UPDATE agent_tasks SET result = 'Reviewed PR 1: VERDICT CHANGES. Two issues.' WHERE id = %s", (review,))
    end(db, rrun)
    assert row(db, run)["rework_kind"] == "changes_requested" and row(db, rrun)["rework"] is False


def test_the_functions_are_closed_to_public(db):
    rows = db.execute("SELECT proname FROM pg_proc p WHERE pronamespace = current_schema()::regnamespace::oid "
                      "AND proname LIKE 'run\\_%%' AND EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, "
                      "acldefault('f', p.proowner))) a WHERE a.grantee = 0)").fetchall()
    assert rows == []
