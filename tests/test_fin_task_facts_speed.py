"""055_fin_task_facts_speed.sql (task 2814): precomputed lane lookups in fin_task_facts."""

import os

from conftest import DB_DIR, SQL_DIR, SQL_FILES, _connect
from psycopg import sql

MIGRATION_000 = SQL_DIR / "000_baseline.sql"
MIGRATION_055 = SQL_DIR / "055_fin_task_facts_speed.sql"
DEMO_DIR = DB_DIR / "seed" / "demo"


def _baseline_fin_task_facts_sql() -> str:
    text = MIGRATION_000.read_text()
    marker = "-- view: fin_task_facts\nCREATE VIEW fin_task_facts AS"
    start = text.index(marker) + len("-- view: fin_task_facts\n")
    end = text.index(";\n", start) + 1
    return text[start:end].replace("CREATE VIEW fin_task_facts", "CREATE OR REPLACE VIEW fin_task_facts", 1)


def _view_columns(db) -> list[tuple[str, str]]:
    rows = db.execute(
        "SELECT attname, format_type(atttypid, atttypmod) AS typ "
        "FROM pg_attribute "
        "WHERE attrelid = 'fin_task_facts'::regclass AND attnum > 0 AND NOT attisdropped "
        "ORDER BY attnum"
    ).fetchall()
    return [(r["attname"], r["typ"]) for r in rows]


def _assert_old_matches_new(db) -> None:
    baseline_sql = _baseline_fin_task_facts_sql()
    new_sql = MIGRATION_055.read_text()

    db.execute(baseline_sql)
    old_cols = _view_columns(db)
    db.execute("CREATE TEMP TABLE old_fin_task_facts ON COMMIT DROP AS SELECT * FROM fin_task_facts")

    db.execute(new_sql)
    new_cols = _view_columns(db)
    assert new_cols == old_cols

    diff = db.execute(
        "(SELECT * FROM old_fin_task_facts EXCEPT ALL SELECT * FROM fin_task_facts) "
        "UNION ALL "
        "(SELECT * FROM fin_task_facts EXCEPT ALL SELECT * FROM old_fin_task_facts)"
    ).fetchall()
    assert diff == []


def test_migration_055_is_rerunnable_and_keeps_grants(db):
    before_cols = _view_columns(db)
    before_acl = db.execute(
        "SELECT relacl::text AS acl FROM pg_class WHERE oid = 'fin_task_facts'::regclass"
    ).fetchone()["acl"]
    before_rows = db.execute("SELECT * FROM fin_task_facts ORDER BY id").fetchall()

    db.execute(MIGRATION_055.read_text())

    assert _view_columns(db) == before_cols
    assert db.execute(
        "SELECT relacl::text AS acl FROM pg_class WHERE oid = 'fin_task_facts'::regclass"
    ).fetchone()["acl"] == before_acl
    assert db.execute("SELECT * FROM fin_task_facts ORDER BY id").fetchall() == before_rows


def test_old_and_new_fin_task_facts_match_on_demo_seed(schema):
    demo_schema = f"fin_facts_demo_{os.getpid()}"
    ident = sql.Identifier(demo_schema)
    with _connect() as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
        try:
            conn.execute(sql.SQL("SET search_path TO {}").format(ident))
            for name in SQL_FILES:
                conn.execute((SQL_DIR / name).read_text())
            for path in sorted(DEMO_DIR.glob("*.sql")):
                conn.execute(path.read_text())
            assert conn.execute("SELECT count(*) AS n FROM agent_tasks").fetchone()["n"] > 100
            with conn.transaction(force_rollback=True):
                _assert_old_matches_new(conn)
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


def test_old_and_new_fin_task_facts_match_on_edge_cases(db):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO agent_projects (key, name) VALUES ('p1', 'Project 1')")
        cases = [
            # NULL worker, empty labels, NULL size, no hint, owner assignee
            ("Normal task", "queued", "owner", None, None, [], "", None, "{}"),
            # Empty worker, empty labels, hint in brief, VERDICT in result
            ("Review PR", "done", "worker", "", "M", ["plan"], "lane: claude\nmore",
             "VERDICT: pass", '{"cost_source":"api","escalated_from":"42"}'),
            # Pattern-matched worker, local-agent label, XS size
            ("Build thing", "running", "worker", "local-worker-1", "XS", ["local-agent"],
             "no hint here", None, "{}"),
            # Unregistered worker, lane: label, XL size
            ("Deploy app", "failed", "worker", "unknown-worker", "XL", ["lane:opus"],
             "", "VERDICT: fail", '{"escalated_from":"not-a-num"}'),
            # Registered worker, blocked status
            ("Fix bug", "blocked", "worker", "Claude Code Sonnet", "L", ["bug", "urgent"], "Lane: qwen;", None, "{}"),
        ]
        ids = []
        for title, status, assignee, worker, size, labels, brief, result, progress in cases:
            row = db.execute(
                "INSERT INTO agent_tasks "
                "(project, kind, title, brief, assignee, worker, status, size, labels, result, progress, created_by) "
                "VALUES ('p1', 'task', %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, 'owner') RETURNING id",
                (title, brief, assignee, worker, status, size, labels, result, progress),
            ).fetchone()
            ids.append(row["id"])

        db.execute(
            "INSERT INTO agent_task_events (task_id, actor, kind) VALUES "
            "(%s, 'worker', 'claimed'), (%s, 'worker', 'done'), (%s, 'worker', 'failed')",
            (ids[1], ids[1], ids[3]),
        )
        _assert_old_matches_new(db)
