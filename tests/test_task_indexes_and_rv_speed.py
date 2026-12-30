"""053_task_indexes.sql and 054_rule_violations_speed.sql (task 2693): indexes and rule_violations speed."""

from conftest import SQL_DIR
from test_rule_violations import CLAUDE, LOCAL, hits, rv, task  # noqa: F401  (rv is a fixture)

MIGRATION_047 = SQL_DIR / "047_rule_r10_comments.sql"
MIGRATION_053 = SQL_DIR / "053_task_indexes.sql"
MIGRATION_054 = SQL_DIR / "054_rule_violations_speed.sql"


def _indexes(db):
    rows = db.execute(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema()"
    ).fetchall()
    return {r["indexname"]: r["indexdef"] for r in rows}


def test_task_indexes_present_and_schedule_indexes_dropped(db):
    idx = _indexes(db)
    assert "agent_task_events_task_kind_at" in idx
    assert "agent_tasks_parent_idx" in idx
    assert "agent_schedules_next_idx" not in idx
    assert "agent_schedules_task_ids_idx" not in idx


def test_both_migrations_are_rerunnable(rv):  # noqa: F811
    task(rv, worker=CLAUDE)
    rv.execute(MIGRATION_054.read_text())  # rv holds the newest view: compare 054 with itself
    before_idx = _indexes(rv)
    before_rows = rv.execute("SELECT * FROM rule_violations ORDER BY rule, subject_id, detail").fetchall()
    before_comment = rv.execute(
        "SELECT obj_description('rule_violations'::regclass, 'pg_class') AS c"
    ).fetchone()["c"]

    rv.execute(MIGRATION_053.read_text())
    rv.execute(MIGRATION_054.read_text())

    assert _indexes(rv) == before_idx
    assert rv.execute("SELECT * FROM rule_violations ORDER BY rule, subject_id, detail").fetchall() == before_rows
    assert rv.execute(
        "SELECT obj_description('rule_violations'::regclass, 'pg_class') AS c"
    ).fetchone()["c"] == before_comment


def test_old_and_new_rule_violations_match(rv):  # noqa: F811
    with rv.transaction(force_rollback=True):
        rv.execute(
            "INSERT INTO entity_worker_patterns (priority, pattern, chart_group, fin_lane) "
            "VALUES (5, 'pattern-claude-%', 'Claude Sonnet', 'Claude Code Sonnet')"
        )
        # 1. Done task by a Claude worker with no lane_reason (R1 hit)
        t_claude = task(rv, worker=CLAUDE)
        # 2. Done task by a Claude worker with a lane_reason (R1 pass)
        task(rv, worker=CLAUDE, progress={"lane_reason": "size M"})
        # 3. Worker field naming two labels, one local and one Claude (R1 hit)
        t_two = task(rv, worker=f"{LOCAL}, Claude Code Opus")
        # 4. Label that matches only a worker pattern (R1 hit + R6 hit)
        t_pattern = task(rv, worker="pattern-claude-run")
        # 5. Unregistered label (falls back to is_other, no R1 hit, R6 hit)
        t_unregistered = task(rv, worker="unregistered-worker")

        r1_ids = {r["subject_id"] for r in hits(rv, "R1")}
        assert r1_ids == {str(t_claude), str(t_two), str(t_pattern)}
        assert str(t_unregistered) not in r1_ids

        rv.execute(MIGRATION_047.read_text())
        rv.execute("CREATE TEMP TABLE old_rv ON COMMIT DROP AS SELECT * FROM rule_violations")
        rv.execute(MIGRATION_054.read_text())

        diff = rv.execute(
            "(SELECT * FROM old_rv EXCEPT ALL SELECT * FROM rule_violations) "
            "UNION ALL "
            "(SELECT * FROM rule_violations EXCEPT ALL SELECT * FROM old_rv)"
        ).fetchall()
        assert diff == []
