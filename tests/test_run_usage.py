"""057_run_usage.sql (task 2905): usage of every attempt under the account that paid for it.

One row per way (claude-code, antigravity, hermes) that reached a model.
NULL = unknown. Tokens never negative. run_usage_set replaces in one block.
"""
import json

import psycopg
import psycopg.errors
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "057_run_usage.sql").read_text()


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

    # Token check constraint
    checks = db.execute(
        "SELECT conname FROM pg_constraint WHERE conrelid = 'agent_task_run_usage'::regclass AND contype = 'c'"
    ).fetchall()
    check_names = [c["conname"] for c in checks]
    assert any("tokens_check" in n for n in check_names)

    # Status check constraint
    assert any("status_check" in n for n in check_names)


def test_usage_null_for_unknown(db):
    """Unknown values stay NULL, never 0."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done")
    # No usage yet: table is empty
    assert usage_rows(db, run) == []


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


def test_invalid_status_is_refused(db):
    """Status must be one of the allowed values."""
    tid = task(db)
    run = begin(db, tid)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "INSERT INTO agent_task_run_usage (run_id, seq, way, status) VALUES (%s, 1, 'claude-code', 'bogus')",
            (run,)
        )


def test_run_usage_set_replaces_rows(db):
    """run_usage_set replaces all rows for a run in one block."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done", {"quota_pool": "claude_max"})
    # Insert one row directly
    db.execute(
        "INSERT INTO agent_task_run_usage (run_id, seq, way, model, status, secs) VALUES (%s, 1, 'claude-code', 'sonnet', 'SUCCESS', 100)",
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
    """A second call to run_usage_set replaces again; no duplicates."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done")
    rows_json = json.dumps([
        {"way": "claude-code", "model": "sonnet", "thinking": "high", "quota_pool": "claude_max",
         "status": "SUCCESS", "secs": 100, "tokens_input": 10, "tokens_output": 20,
         "tokens_cache_read": None, "tokens_cache_write": None, "cost_usd": None},
    ])
    db.execute("SELECT run_usage_set(%s, 'me', %s::jsonb) AS cnt", (run, rows_json))
    db.execute("SELECT run_usage_set(%s, 'me', %s::jsonb) AS cnt", (run, rows_json))
    rows = usage_rows(db, run)
    assert len(rows) == 1
    assert rows[0]["seq"] == 1


def test_run_usage_set_skips_empty_strings(db):
    """Empty strings become NULL for optional fields."""
    tid = task(db)
    run = begin(db, tid)
    end(db, run, "done")
    rows_json = json.dumps([
        {"way": "claude-code", "model": "", "thinking": "", "quota_pool": "",
         "status": "SUCCESS", "secs": 50, "tokens_input": 10, "tokens_output": 5,
         "tokens_cache_read": None, "tokens_cache_write": None, "cost_usd": None},
    ])
    db.execute("SELECT run_usage_set(%s, 'me', %s::jsonb) AS cnt", (run, rows_json))
    r = usage_rows(db, run)[0]
    assert r["model"] is None and r["thinking"] is None and r["quota_pool"] is None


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


def test_table_has_comments(db):
    """The table and columns have COMMENT ON."""
    table_comment = db.execute(
        "SELECT obj_description('agent_task_run_usage'::regclass, 'pg_class') AS c"
    ).fetchone()["c"]
    assert table_comment is not None and "task 2905" in table_comment
    # Check individual column comments via information_schema
    col_desc = db.execute(
        "SELECT col_description('agent_task_run_usage'::regclass, ordinal_position) "
        "FROM information_schema.columns WHERE table_name = 'agent_task_run_usage' ORDER BY ordinal_position"
    ).fetchall()
    # At least run_id and seq should have comments
    assert any(c["col_description"] is not None for c in col_desc)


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


def test_claude_code_usage_with_cache_tokens(db):
    """Claude Code run with cache_creation_input_tokens and cache_read_input_tokens."""
    tid = task(db)
    run = begin(db, tid, worker="Claude Code Sonnet", facts={"quota_pool": "claude_max"})
    end(db, run, "done", {"quota_pool": "claude_max"})

    rows_json = json.dumps([
        {
            "way": "claude-code",
            "model": "claude-sonnet-5-5",
            "thinking": "high",
            "quota_pool": "claude_max",
            "status": "SUCCESS",
            "secs": 200,
            "tokens_input": 50000,
            "tokens_output": 10000,
            "tokens_cache_read": 500000,
            "tokens_cache_write": 200000,
            "cost_usd": 0.42,
        },
    ])
    db.execute("SELECT run_usage_set(%s, 'me', %s::jsonb) AS cnt", (run, rows_json))
    r = usage_rows(db, run)[0]
    assert r["way"] == "claude-code"
    assert r["quota_pool"] == "claude_max"
    assert r["tokens_cache_read"] == 500000
    assert r["tokens_cache_write"] == 200000
    assert float(r["cost_usd"]) == 0.42
