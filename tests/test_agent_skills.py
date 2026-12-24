"""045_agent_skills.sql (task 2315): agent_skills, agent_toolsets and the view agent_skill_spread."""
import psycopg
import pytest

from tests.conftest import SEED_FILES, SQL_DIR

MIGRATION = SQL_DIR / "045_agent_skills.sql"
TABLES = ("agent_skills", "agent_toolsets")


def columns(db, table):
    return [r["attname"] for r in db.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped "
        "ORDER BY attnum", (table,)).fetchall()]


def counts(db):
    return db.execute("SELECT (SELECT count(*) FROM agent_skills) AS skills,"
                      " (SELECT count(*) FROM agent_toolsets) AS toolsets").fetchone()


def add(db, agent, skill="s", fingerprint="000000000000", program="hermes", category=""):
    db.execute("INSERT INTO agent_skills (agent, program, skill, category, fingerprint) VALUES (%s, %s, %s, %s, %s)",
               (agent, program, skill, category, fingerprint))


def test_columns(db):
    assert columns(db, "agent_skills") == ["agent", "program", "skill", "category", "version", "fingerprint",
                                           "first_seen", "last_seen"]
    assert columns(db, "agent_toolsets") == ["agent", "program", "toolset", "enabled", "last_seen"]
    assert columns(db, "agent_skill_spread") == ["program", "skill", "agents", "agent_count", "versions", "equal"]


def test_spread_on_the_example_seed(db):
    rows = db.execute("SELECT * FROM agent_skill_spread ORDER BY skill").fetchall()
    assert rows == [
        {"program": "claude", "skill": "code-review", "agents": ["alpha", "beta"], "agent_count": 2,
         "versions": 2, "equal": False},
        {"program": "hermes", "skill": "note-taking", "agents": ["alpha", "beta"], "agent_count": 2,
         "versions": 1, "equal": True},
        {"program": "antigravity", "skill": "web-search", "agents": ["gamma"], "agent_count": 1,
         "versions": 1, "equal": True},
    ]


def test_spread_is_one_row_per_program_and_skill(db):
    """An agent with the skill in two categories counts once; agents are sorted; programs stay apart."""
    with db.transaction(force_rollback=True):
        add(db, "gamma")
        add(db, "alpha", category="one")
        add(db, "alpha", category="two")
        add(db, "alpha", program="claude")
        rows = db.execute("SELECT program, agents, agent_count FROM agent_skill_spread WHERE skill = 's' "
                          "ORDER BY program").fetchall()
        assert rows == [{"program": "claude", "agents": ["alpha"], "agent_count": 1},
                        {"program": "hermes", "agents": ["alpha", "gamma"], "agent_count": 2}]


def test_unknown_agent_refused(db):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add(db, "nowhere")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute("INSERT INTO agent_toolsets (agent, program, toolset, enabled) "
                   "VALUES ('nowhere', 'hermes', 't', true)")


def test_migration_and_seed_apply_twice(db):
    before = counts(db)
    assert before == {"skills": 5, "toolsets": 3}
    for _ in range(2):
        db.execute(MIGRATION.read_text())
        for path in SEED_FILES:
            db.execute(path.read_text())
    assert counts(db) == before


def test_grants(db, schema):
    # In CI the schema is built before the roles exist, so run the (repeatable) migration again, then check.
    db.execute(MIGRATION.read_text())

    def may(role, table, privilege):
        return db.execute("SELECT has_table_privilege(%s, %s, %s) AS ok",
                          (role, f"{schema}.{table}", privilege)).fetchone()["ok"]

    for role in ("taskdesk_app", "grafana_ro", "agents", "agent_inbox", "agent_workers"):
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchall():
            continue
        for table in (*TABLES, "agent_skill_spread"):
            assert may(role, table, "SELECT"), (role, table)
        for table in TABLES:
            for privilege in ("INSERT", "UPDATE", "DELETE"):
                assert may(role, table, privilege) == (role == "agents"), (role, table, privilege)
