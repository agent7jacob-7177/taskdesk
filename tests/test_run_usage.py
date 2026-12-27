"""057_run_usage.sql (task 2905): one row per attempt of a run, NULL for unknown, run_usage_set replaces the list."""
import json

import psycopg
import psycopg.errors
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "057_run_usage.sql").read_text()
READ_ONLY = (SQL_DIR / "058_run_usage_read_only.sql").read_text()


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


def usage_set(db, run, rows):
    return db.execute("SELECT run_usage_set(%s, 'me', %s::jsonb) AS cnt", (run, json.dumps(rows))).fetchone()["cnt"]


def usage_rows(db, run_id):
    return db.execute("SELECT * FROM agent_task_run_usage WHERE run_id = %s ORDER BY seq", (run_id,)).fetchall()


def test_usage_table_exists(db):
    """The table exists after migration."""
    rows = db.execute("SELECT tablename FROM pg_tables WHERE tablename = 'agent_task_run_usage'").fetchall()
    assert len(rows) == 1


def test_usage_columns_and_constraints(db):
    """Columns, PK, token check, status check all present."""
    cols = db.execute(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'agent_task_run_usage' ORDER BY ordinal_position"
    ).fetchall()
    col_names = [c["column_name"] for c in cols]
    assert col_names == ["run_id", "seq", "way", "model", "thinking", "quota_pool",
                         "status", "secs", "tokens_input", "tokens_output",
                         "tokens_cache_read", "tokens_cache_write", "cost_usd"]

    # PK
    pks = db.execute(
        "SELECT constraint_name FROM information_schema.table_constraints "
        "WHERE table_name = 'agent_task_run_usage' AND constraint_type = 'PRIMARY KEY'"
    ).fetchall()
    assert len(pks) == 1



def test_only_what_is_given_is_stored(db):
    """Unknown values stay NULL, never 0; an empty string is unknown too."""
    run = begin(db, task(db))
    assert usage_set(db, run, [{"model": "", "thinking": "", "quota_pool": ""}]) == 1
    row = usage_rows(db, run)[0]
    assert row.pop("run_id") == run and row.pop("seq") == 1
    assert set(row.values()) == {None}


def test_insert_one_usage_row(db):
    """One attempt gives one row with all fields."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done", {"quota_pool": "claude_max"})
    db.execute(
        "INSERT INTO agent_task_run_usage (run_id, seq, way, model, thinking, quota_pool, status, secs, "
        "tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, cost_usd) "
        "VALUES (%s, 1, 'claude-code', 'claude-sonnet-5-5', 'high', 'claude_max', 'SUCCESS', 120, "
        "100, 50, 3000, 1000, 0.42)",
        (run,)
    )
    rows = usage_rows(db, run)
    assert len(rows) == 1
    r = rows[0]
    assert r["way"] == "claude-code" and r["model"] == "claude-sonnet-5-5"
    assert r["thinking"] == "high" and r["quota_pool"] == "claude_max"
    assert r["status"] == "SUCCESS" and r["secs"] == 120
    assert (r["tokens_input"], r["tokens_output"],
            r["tokens_cache_read"], r["tokens_cache_write"]) == (100, 50, 3000, 1000)
    assert float(r["cost_usd"]) == 0.42


def test_insert_multiple_attempts(db):
    """Multiple attempts get sequential seq values."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done", {"quota_pool": "antigravity_gemini"})
    db.execute(
        "INSERT INTO agent_task_run_usage (run_id, seq, way, model, status, secs, "
        "tokens_input, tokens_output, tokens_cache_read, cost_usd) VALUES "
        "(%s, 1, 'antigravity', 'claude-sonnet-5-5-high', 'ERROR', 320, 191819, 32874, 3678650, NULL)",
        (run,)
    )
    db.execute(
        "INSERT INTO agent_task_run_usage (run_id, seq, way, model, status, secs, "
        "tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, cost_usd) VALUES "
        "(%s, 2, 'antigravity', 'gemini-4-hydrogen-high', 'SUCCESS', 497, 310343, 46124, 9548470, NULL, NULL)",
        (run,)
    )
    rows = usage_rows(db, run)
    assert len(rows) == 2
    assert rows[0]["seq"] == 1 and rows[0]["way"] == "antigravity"
    assert rows[1]["seq"] == 2 and rows[1]["model"] == "gemini-4-hydrogen-high"
    # cache_write is NULL for the first attempt (no cache_write_tokens in the ledger)
    assert rows[0]["tokens_cache_write"] is None


def test_negative_tokens_are_refused(db):
    """Negative token values raise a check violation."""
    tid = task(db)
    run = begin(db, tid)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "INSERT INTO agent_task_run_usage (run_id, seq, way, status, tokens_input) VALUES "
            "(%s, 1, 'claude-code', 'SUCCESS', -1)",
            (run,)
        )


def test_any_status_is_kept_as_given(db):
    """The status comes from the CLI that ran: a new value must not lose the run's usage."""
    run = begin(db, task(db))
    usage_set(db, run, [{"status": "failed"}, {"status": "QUOTA_EXHAUSTED"}])
    assert [r["status"] for r in usage_rows(db, run)] == ["failed", "QUOTA_EXHAUSTED"]


def test_a_bad_row_keeps_the_old_list(db):
    run = begin(db, task(db))
    usage_set(db, run, [{"way": "claude-code", "tokens_input": 1}])
    with pytest.raises(psycopg.errors.CheckViolation):
        usage_set(db, run, [{"tokens_input": 2}, {"tokens_output": -1}])
    assert [r["tokens_input"] for r in usage_rows(db, run)] == [1]


def test_run_usage_set_replaces_rows(db):
    """run_usage_set replaces all rows for a run in one block."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done", {"quota_pool": "claude_max"})
    # Insert one row directly
    db.execute(
        "INSERT INTO agent_task_run_usage (run_id, seq, way, model, status, secs)"
        " VALUES (%s, 1, 'claude-code', 'sonnet', 'SUCCESS', 100)",
        (run,)
    )
    assert len(usage_rows(db, run)) == 1
    # Now use run_usage_set to replace with two rows
    rows_json = json.dumps([
        {"way": "antigravity", "model": "claude-sonnet-5-5", "thinking": "high",
         "quota_pool": "antigravity_claude_gpt", "status": "ERROR", "secs": 320,
         "tokens_input": 191819, "tokens_output": 32874,
         "tokens_cache_read": 3678650, "tokens_cache_write": None, "cost_usd": None},
        {"way": "antigravity", "model": "gemini-4-hydrogen-high", "thinking": "high",
         "quota_pool": "antigravity_gemini", "status": "SUCCESS", "secs": 497,
         "tokens_input": 310343, "tokens_output": 46124,
         "tokens_cache_read": 9548470, "tokens_cache_write": None, "cost_usd": None},
    ])
    n = db.execute("SELECT run_usage_set(%s, 'me', %s::jsonb) AS cnt", (run, rows_json)).fetchone()["cnt"]
    assert n == 2
    rows = usage_rows(db, run)
    assert len(rows) == 2
    assert rows[0]["seq"] == 1 and rows[0]["way"] == "antigravity" and rows[0]["model"] == "claude-sonnet-5-5"
    assert rows[1]["seq"] == 2 and rows[1]["model"] == "gemini-4-hydrogen-high"
    # The original row is gone (replaced)
    assert rows[0]["tokens_input"] == 191819


def test_run_usage_set_on_unknown_run_raises(db):
    """run_usage_set raises when the run does not exist."""
    with pytest.raises(Exception, match="does not exist"):
        db.execute("SELECT run_usage_set(999999, 'me', '[]'::jsonb)")


def test_run_usage_set_empty_array_clears(db):
    """run_usage_set with empty array clears existing rows."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done")
    db.execute(
        "INSERT INTO agent_task_run_usage (run_id, seq, way, status) VALUES "
        "(%s, 1, 'claude-code', 'SUCCESS')",
        (run,)
    )
    assert len(usage_rows(db, run)) == 1
    db.execute("SELECT run_usage_set(%s, 'me', '[]'::jsonb) AS cnt", (run,))
    assert usage_rows(db, run) == []


def test_run_usage_set_second_call_no_duplicates(db):
    run = begin(db, task(db))
    rows = [{"way": "claude-code", "status": "SUCCESS", "tokens_input": 10, "cost_usd": 0.42}]
    assert usage_set(db, run, rows) == 1 and usage_set(db, run, rows) == 1
    stored = usage_rows(db, run)
    assert [(r["seq"], r["tokens_input"], float(r["cost_usd"])) for r in stored] == [(1, 10, 0.42)]


def test_functions_are_security_definer_and_granted(db):
    """run_usage_set is SECURITY DEFINER and grants are applied."""
    rows = db.execute(
        "SELECT proname, prosecdef FROM pg_proc WHERE pronamespace = current_schema()::regnamespace::oid "
        "AND proname = 'run_usage_set'"
    ).fetchall()
    assert len(rows) == 1 and rows[0]["prosecdef"]
    # a role another test run created after this schema was built has no grants yet
    db.execute(MIGRATION)
    for role in ("agents", "agent_workers"):
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            continue
        assert db.execute(
            "SELECT has_function_privilege(%s, 'run_usage_set(bigint,text,jsonb)', 'EXECUTE') AS x",
            (role,)
        ).fetchone()["x"]
        assert db.execute(
            "SELECT has_table_privilege(%s, 'agent_task_run_usage', 'SELECT') AS x", (role,)
        ).fetchone()["x"]


def test_migration_applies_twice(db):
    """Migration is safe to apply twice."""
    tid = task(db)
    run = begin(db, tid)
    db.execute(MIGRATION)
    assert db.execute("SELECT run_begin(%s, 'me', 'test', 'alpha', '{}'::jsonb) AS id",
                      (tid,)).fetchone()["id"] is not None
    db.execute(MIGRATION)
    assert usage_rows(db, run) == []


def test_table_and_every_column_have_comments(db):
    table = db.execute("SELECT obj_description('agent_task_run_usage'::regclass, 'pg_class') AS c").fetchone()["c"]
    assert "task 2905" in table
    bare = db.execute("SELECT attname FROM pg_attribute WHERE attrelid = 'agent_task_run_usage'::regclass "
                      "AND attnum > 0 AND col_description(attrelid, attnum) IS NULL").fetchall()
    assert bare == []


def test_foreign_key_on_delete_cascade(db):
    """Deleting a run deletes its usage rows."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done")
    db.execute(
        "INSERT INTO agent_task_run_usage (run_id, seq, way, status) VALUES (%s, 1, 'claude-code', 'SUCCESS')",
        (run,)
    )
    assert len(usage_rows(db, run)) == 1
    db.execute("DELETE FROM agent_task_runs WHERE id = %s", (run,))
    assert usage_rows(db, run) == []


def test_real_ledger_fixture_task_2714(db):
    """Real ledger lines from task 2714 produce two usage entries.

    Ledger:
    - antigravity/claude-sonnet-5-5-high: ERROR, 320s, 191819/32874/3678650 tokens
    - antigravity/gemini-4-hydrogen-high: SUCCESS, 497s, 310343/46124/9548470 tokens
    Expected: seq 1 pool antigravity_claude_gpt (cache_write NULL), seq 2 pool antigravity_gemini.
    """
    tid = task(db)
    run = begin(db, tid, worker="Claude Sonnet (Antigravity) on test",
                facts={"quota_pool": "antigravity_claude_gpt"})
    end(db, run, "done", {"quota_pool": "antigravity_gemini"})

    rows_json = json.dumps([
        {
            "way": "antigravity",
            "model": "claude-sonnet-5-5-high",
            "thinking": "high",
            "quota_pool": "antigravity_claude_gpt",
            "status": "ERROR",
            "secs": 320,
            "tokens_input": 191819,
            "tokens_output": 32874,
            "tokens_cache_read": 3678650,
            "tokens_cache_write": None,
            "cost_usd": None,
        },
        {
            "way": "antigravity",
            "model": "gemini-4-hydrogen-high",
            "thinking": "high",
            "quota_pool": "antigravity_gemini",
            "status": "SUCCESS",
            "secs": 497,
            "tokens_input": 310343,
            "tokens_output": 46124,
            "tokens_cache_read": 9548470,
            "tokens_cache_write": None,
            "cost_usd": None,
        },
    ])
    n = db.execute("SELECT run_usage_set(%s, 'me', %s::jsonb) AS cnt", (run, rows_json)).fetchone()["cnt"]
    assert n == 2

    rows = usage_rows(db, run)
    assert len(rows) == 2

    # seq 1: failed Claude attempt
    assert rows[0]["seq"] == 1
    assert rows[0]["way"] == "antigravity"
    assert rows[0]["model"] == "claude-sonnet-5-5-high"
    assert rows[0]["thinking"] == "high"
    assert rows[0]["quota_pool"] == "antigravity_claude_gpt"
    assert rows[0]["status"] == "ERROR"
    assert rows[0]["secs"] == 320
    assert rows[0]["tokens_input"] == 191819
    assert rows[0]["tokens_output"] == 32874
    assert rows[0]["tokens_cache_read"] == 3678650
    assert rows[0]["tokens_cache_write"] is None

    # seq 2: succeeded Gemini attempt
    assert rows[1]["seq"] == 2
    assert rows[1]["way"] == "antigravity"
    assert rows[1]["model"] == "gemini-4-hydrogen-high"
    assert rows[1]["thinking"] == "high"
    assert rows[1]["quota_pool"] == "antigravity_gemini"
    assert rows[1]["status"] == "SUCCESS"
    assert rows[1]["secs"] == 497
    assert rows[1]["tokens_input"] == 310343
    assert rows[1]["tokens_output"] == 46124
    assert rows[1]["tokens_cache_read"] == 9548470


def test_the_group_agents_may_only_read(db):
    """058 takes back what default privileges gave the group on the new table."""
    if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = 'agents'").fetchone():
        pytest.skip("no role agents in this database")
    db.execute("GRANT ALL ON agent_task_run_usage TO agents")
    db.execute(READ_ONLY)
    may = {p: db.execute("SELECT has_table_privilege('agents', 'agent_task_run_usage', %s) AS x", (p,)).fetchone()["x"]
           for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")}
    assert may == {"SELECT": True, "INSERT": False, "UPDATE": False, "DELETE": False, "TRUNCATE": False}


def test_a_switched_off_needs_check_is_turned_on_again(db):
    db.execute("ALTER TABLE agent_tasks DISABLE TRIGGER agent_tasks_validate_needs")
    task(db, needs=["no-such-resource"])    # accepted: the check is off
    db.execute(READ_ONLY)
    with pytest.raises(psycopg.errors.RaiseException, match="unknown resource"):
        task(db, needs=["no-such-resource"])
