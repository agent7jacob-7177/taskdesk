"""049_ontology_comments.sql (task 2437): ontology table and column comments, idempotent on re-load."""
import re

from tests.conftest import SCHEMA, SQL_DIR

MIGRATION = SQL_DIR / "049_ontology_comments.sql"

ONTOLOGY_TABLES = (
    "agent_tasks",
    "agent_projects",
    "agent_task_deps",
    "agent_task_events",
    "agent_task_attachments",
    "resources",
    "resource_requests",
    "chat_messages",
    "resource_events",
    "entity_people",
    "entity_agents",
    "entity_workers",
    "entity_hosts",
    "agent_models",
    "agent_model_access",
    "task_model_defaults",
    "task_kind_labels",
    "agent_project_repos",
    "agent_project_sponsors",
    "agent_task_runs",
    "task_suggestions",
    "suggestion_models",
    "agent_skills",
    "agent_toolsets",
    "task_pull_requests",
    "agent_lane_pause",
)

ONTOLOGY_COLUMNS = (
    ("agent_tasks", "assignee"),
    ("agent_tasks", "worker"),
    ("agent_tasks", "parent_id"),
    ("agent_tasks", "size"),
    ("agent_tasks", "status"),
    ("agent_tasks", "hold_reason"),
    ("agent_tasks", "needs"),
    ("agent_tasks", "result"),
    ("agent_tasks", "result_url"),
    ("agent_tasks", "suggested_model"),
    ("agent_tasks", "suggested_thinking"),
    ("agent_tasks", "created_by"),
    ("agent_tasks", "project"),
    ("agent_tasks", "kind"),
    ("agent_tasks", "progress"),
    ("agent_task_deps", "task_id"),
    ("agent_task_deps", "depends_on"),
    ("agent_projects", "key"),
    ("agent_projects", "status"),
    ("agent_task_events", "task_id"),
    ("agent_task_attachments", "task_id"),
    ("resources", "key"),
    ("resources", "host"),
    ("resource_requests", "resource"),
    ("resource_requests", "status"),
    ("entity_agents", "runs_on"),
    ("entity_agents", "host_key"),
    ("entity_agents", "person_key"),
    ("entity_workers", "agent_key"),
)


def test_migration_only_contains_comments():
    sql_text = MIGRATION.read_text()
    # Strip single-line SQL comments and string literals before splitting on ';'
    lines = [line for line in sql_text.splitlines() if not line.lstrip().startswith("--")]
    stripped = re.sub(r"'(?:''|[^'])*'", "''", "\n".join(lines))
    statements = [s.strip() for s in stripped.split(";") if s.strip()]
    assert statements
    for stmt in statements:
        assert re.match(r"^COMMENT\s+ON\s+(?:TABLE|COLUMN)\s+", stmt, re.IGNORECASE), stmt


def test_ontology_comments_load_twice_and_populate_catalog(db):
    sql_text = MIGRATION.read_text()
    db.execute(sql_text)
    db.execute(sql_text)

    table_comments = {
        r["relname"]: r["comment"]
        for r in db.execute(
            "SELECT c.relname, obj_description(c.oid, 'pg_class') AS comment "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = ANY(%s)",
            (SCHEMA, list(ONTOLOGY_TABLES)),
        ).fetchall()
    }
    for table in ONTOLOGY_TABLES:
        assert table_comments.get(table), f"missing table comment on {table}"

    col_comments = {
        (r["relname"], r["attname"]): r["comment"]
        for r in db.execute(
            "SELECT c.relname, a.attname, col_description(a.attrelid, a.attnum) AS comment "
            "FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = c.oid "
            "WHERE n.nspname = %s AND a.attnum > 0 AND NOT a.attisdropped",
            (SCHEMA,),
        ).fetchall()
    }
    for table, col in ONTOLOGY_COLUMNS:
        assert col_comments.get((table, col)), f"missing column comment on {table}.{col}"
