"""The entity registry (task 1673, docs/ENTITIES.md): invariants of the example seed, worker_group() and fin_lane()
reading it, and the owner state of agent_task_dash. Runs in the throwaway schema, which holds db/migrations plus
db/seed/example/. The one-time guard of the cut-over file 031_entity_switch.sql moved with the site history (task 1656):
000_baseline.sql holds the switched objects."""
import psycopg
import pytest

from tests.conftest import SEED_FILES, SQL_DIR

BASELINE = (SQL_DIR / "000_baseline.sql").read_text()
GRANTS = BASELINE[BASELINE.index("-- Grants (task 1656)"):]  # the grant blocks at the end of the baseline
# 037 (task 2161) replaced the 8-argument task_enqueue; grant the one that exists now.
GRANTS = GRANTS.replace("task_enqueue(text,text,text,text,text,text,integer,integer)",
                        "task_enqueue(text,text,text,text,text,text,integer,integer,text[],text,text,text)")
# 040 (task 2177) replaced the 16-argument task_plan the same way.
_PLAN = "task_plan(text,text,text,text,text,text,text,text[],text,bigint,bigint[],boolean,text,text,integer,integer"
GRANTS = GRANTS.replace(_PLAN + ")", _PLAN + ",text[],text,text)")
# 056 (task 1634) added p_pid_start to res_request and res_take.
_REQ = "res_request(text,text,text,text,bigint,integer,boolean,integer,text,integer"
GRANTS = GRANTS.replace(_REQ + ")", _REQ + ",text)")
_TAKE = "res_take(text,text,text,text,text,bigint,integer,text,integer"
GRANTS = GRANTS.replace(_TAKE + ")", _TAKE + ",text)")


def one(db, query, *params):
    return db.execute(query, params).fetchone()


def new_task(db, assignee="alpha", worker=None, status="queued", kind="task"):
    return db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, worker, kind) "
        "VALUES (%s, %s, 't', 'b', %s, %s, %s) RETURNING id",
        (assignee, assignee, status, worker, kind)).fetchone()["id"]


# ── invariants of section f ─────────────────────────────────────────────────

def test_one_owner_and_the_owner_has_a_human_lane(db):
    owners = db.execute("SELECT key, display FROM entity_people WHERE role = 'owner'").fetchall()
    assert owners == [{"key": "owner", "display": "Alex"}]
    lane = one(db, "SELECT kind, person_key FROM entity_agents WHERE key = 'owner'")
    assert lane == {"kind": "human", "person_key": "owner"}


def test_second_owner_and_second_main_agent_are_refused(db):
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO entity_people (key, display, role) VALUES ('other', 'Other', 'owner')")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO entity_agents (key, label, kind, is_main) VALUES ('x', 'x', 'agent', true)")


def test_one_main_agent_with_a_lane(db):
    assert [r["key"] for r in db.execute("SELECT key FROM entity_agents WHERE is_main")] == ["alpha"]
    assert one(db, "SELECT host_key FROM entity_agents WHERE key = 'alpha-main'")["host_key"] == "alpha"


def test_dispatchers_peers_and_host(db):
    rows = db.execute("SELECT key FROM entity_agents WHERE dispatches ORDER BY key").fetchall()
    assert [r["key"] for r in rows] == ["alpha", "beta", "delta", "gamma"]
    assert [r["key"] for r in db.execute("SELECT key FROM entity_agents WHERE peer ORDER BY key")] == [
        "beta", "delta", "gamma"]
    assert one(db, "SELECT kind, schedule_host FROM entity_agents WHERE key = 'omega'") == {
        "kind": "host", "schedule_host": True}


def test_exactly_one_other_finance_lane(db):
    assert [r["key"] for r in db.execute("SELECT key FROM entity_fin_lanes WHERE is_other")] == ["Other / unattributed"]
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO entity_fin_lanes (key, label, short, sort, colour_slot, is_other) "
                   "VALUES ('x', 'x', 'x', 1, 1, true)")


def test_colour_slots_are_0_to_7_and_cash_slot_is_unused(db):
    agents = one(db, "SELECT min(colour_slot) AS lo, max(colour_slot) AS hi FROM entity_agents")
    lanes = one(db, "SELECT min(colour_slot) AS lo, max(colour_slot) AS hi FROM entity_fin_lanes")
    for r in (agents, lanes):
        assert 0 <= r["lo"] and r["hi"] <= 7
    assert not db.execute("SELECT 1 FROM entity_fin_lanes WHERE colour_slot = 3").fetchall()
    for bad in (-1, 8):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute("INSERT INTO entity_agents (key, label, kind, colour_slot) VALUES ('y', 'y', 'host', %s)",
                       (bad,))


def test_every_flow_lane_is_accepted_and_an_unknown_one_is_not(db):
    lanes = [r["key"] for r in db.execute("SELECT key FROM entity_flow_lanes")]
    assert len(lanes) == 15
    for lane in lanes:
        dir_ = one(db, "SELECT dir FROM entity_flow_lanes WHERE key = %s", lane)["dir"]
        db.execute("INSERT INTO agent_flow_events (src_key, at, dir, lane, item) VALUES (%s, now(), %s, %s, %s)",
                   (f"k-{lane}", dir_, lane, f"i-{lane}" if dir_ == "out" else None))
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute("INSERT INTO agent_flow_events (src_key, at, dir, lane) VALUES ('k-x', now(), 'in', 'nowhere')")
    db.execute("TRUNCATE agent_flow_events")


def test_references_between_registry_tables_hold(db):
    assert not db.execute("SELECT 1 FROM entity_flow_lanes l LEFT JOIN entity_agents a ON a.key = l.agent_key "
                          "WHERE l.agent_key IS NOT NULL AND a.key IS NULL").fetchall()
    assert not db.execute("SELECT 1 FROM entity_workers w LEFT JOIN entity_fin_lanes f ON f.key = w.fin_lane "
                          "WHERE f.key IS NULL").fetchall()
    assert not db.execute("SELECT 1 FROM entity_worker_patterns w LEFT JOIN entity_fin_lanes f ON f.key = w.fin_lane "
                          "WHERE f.key IS NULL").fetchall()


def test_example_seed_is_idempotent(db):
    before = one(db, "SELECT (SELECT count(*) FROM entity_workers) w, (SELECT count(*) FROM entity_agents) a")
    for path in SEED_FILES:
        db.execute(path.read_text())
    assert one(db, "SELECT (SELECT count(*) FROM entity_workers) w, (SELECT count(*) FROM entity_agents) a") == before


def test_entity_hosts_grants(db, schema):
    # As below: in CI the schema is older than the roles, so run the (repeatable) migration again, then check.
    db.execute((SQL_DIR / "042_entity_hosts.sql").read_text())
    for role in ("taskdesk_app", "grafana_ro", "agents", "agent_inbox", "agent_workers"):
        if one(db, "SELECT 1 AS ok FROM pg_roles WHERE rolname = %s", role):
            row = one(db, "SELECT has_table_privilege(%s, %s, 'SELECT') AS ok", role, f"{schema}.entity_hosts")
            assert row["ok"], role


def test_registry_is_readable_by_the_view_readers(db, schema):
    # The baseline grants to the roles that exist when it runs. In CI the session schema is built before an earlier
    # test creates the roles (the fresh build in test_db_apply), so run its grant blocks again (idempotent), then check.
    db.execute(GRANTS)
    for role in ("taskdesk_app", "grafana_ro", "agents", "agent_inbox", "agent_workers"):
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchall():
            continue
        for table in ("entity_workers", "entity_worker_patterns", "entity_fin_lanes", "entity_settings",
                      "entity_people", "entity_agents", "entity_flow_lanes", "entity_quota_providers"):
            ok = one(db, "SELECT has_table_privilege(%s, %s, 'SELECT') AS ok", role, f"{schema}.{table}")["ok"]
            assert ok, (role, table)
            assert not one(db, "SELECT has_table_privilege(%s, %s, 'INSERT') AS ok", role, f"{schema}.{table}")["ok"]


# ── worker_group() and fin_lane() ──────────────────────────────────────────

@pytest.mark.parametrize("label,group,lane", [
    # exact rows
    ("Claude Code Opus", "Claude Opus", "Claude Code Opus"),
    ("alpha main (Opus)", "alpha (main agent)", "alpha main (Opus)"),
    ("alpha subagent (Opus)", "alpha (main agent)", "alpha subagent (Opus)"),
    ("local Qwen on beta", "Local Qwen", "Local Qwen"),
    ("Gemini (Antigravity) on gamma", "Gemini", "Gemini (Antigravity)"),
    ("Claude Code Haiku", "Claude Haiku", "Other / unattributed"),
    ("owner", "Alex", "Other / unattributed"),
    ("script", "Other", "Other / unattributed"),
    # patterns (first match by priority), case-insensitive
    ("Claude Code Opus 5", "Claude Opus", "Other / unattributed"),
    ("some SONNET run", "Claude Sonnet", "Other / unattributed"),
    ("Gemini 3 Pro", "Gemini", "Gemini (Antigravity)"),
    ("local Qwen on epsilon", "Local Qwen", "Local Qwen"),
    ("local agent on delta", "Local Qwen", "Other / unattributed"),
    ("alpha-main", "alpha (main agent)", "Other / unattributed"),
    ("alpha main (Opus) x", "alpha (main agent)", "Other / unattributed"),
    ("owner's laptop", "Alex", "Other / unattributed"),
    ("alpha opus run", "Claude Opus", "Other / unattributed"),   # %opus% comes before alpha%
    # fallback
    ("something else", "Other", "Other / unattributed"),
    ("delta", "Other", "Other / unattributed"),
])
def test_worker_group_and_fin_lane(db, label, group, lane):
    r = one(db, "SELECT worker_group(%s) AS g, fin_lane(%s) AS l", label, label)
    assert (r["g"], r["l"]) == (group, lane)


def test_null_worker(db):
    r = one(db, "SELECT worker_group(NULL) AS g, fin_lane(NULL) AS l")
    assert r == {"g": None, "l": "Other / unattributed"}


def test_the_fallback_is_a_setting(db):
    with db.transaction():
        db.execute("UPDATE entity_settings SET value = 'Misc' WHERE key = 'worker_group_other'")
        assert one(db, "SELECT worker_group('zzz') AS g")["g"] == "Misc"
        raise psycopg.Rollback()
    assert one(db, "SELECT worker_group('zzz') AS g")["g"] == "Other"


def test_functions_are_stable(db):
    rows = db.execute("SELECT proname, provolatile FROM pg_proc "
                      "WHERE pronamespace = current_schema()::regnamespace::oid "
                      "AND proname IN ('worker_group', 'fin_lane', 'fin_lane_from_text', 'fin_label_lane')").fetchall()
    assert len(rows) == 4 and all(r["provolatile"] == "s" for r in rows)


def test_text_words_pick_the_lane(db):
    assert one(db, "SELECT fin_lane_from_text('alpha main first') AS l")["l"] == "alpha main (Opus)"
    assert one(db, "SELECT fin_lane_from_text('qwen, then opus') AS l")["l"] == "Local Qwen"
    assert one(db, "SELECT fin_label_lane(ARRAY['x-local-agent']) AS l")["l"] == "Local Qwen"
    assert one(db, "SELECT fin_label_lane(ARRAY['local-agent', 'lane:sonnet']) AS l")["l"] == "Claude Code Sonnet"


# ── the owner state ─────────────────────────────────────────────────────────

def test_owner_state_is_needs_owner(db):
    mine = new_task(db, assignee="owner")
    agent = new_task(db, assignee="alpha")
    gate = new_task(db, assignee="owner", kind="gate")
    states = {r["id"]: r["state"] for r in db.execute("SELECT id, state FROM agent_task_dash")}
    assert states[mine] == "needs owner" and states[agent] == "todo" and states[gate] == "needs owner"
    assert not any(s.startswith("needs ") and s != "needs owner" for s in states.values())


def test_owner_state_follows_the_registry(db):
    t = new_task(db, assignee="alpha")
    with db.transaction():
        db.execute("UPDATE entity_people SET role = 'member' WHERE role = 'owner'")
        db.execute("INSERT INTO entity_people (key, display, role) VALUES ('alpha', 'A', 'owner')")
        assert one(db, "SELECT state FROM agent_task_dash WHERE id = %s", t)["state"] == "needs owner"
        assert not one(db, "SELECT fin_task_facts.is_open AS o FROM fin_task_facts WHERE id = %s", t)["o"]
        raise psycopg.Rollback()
    assert one(db, "SELECT state FROM agent_task_dash WHERE id = %s", t)["state"] == "todo"


def test_registry_reads_in_the_finance_facts(db):
    xs = new_task(db)
    db.execute("UPDATE agent_tasks SET size = 'XS' WHERE id = %s", (xs,))
    assert one(db, "SELECT likely_lane FROM fin_task_facts WHERE id = %s", xs)["likely_lane"] == "Local Qwen"
    mine = new_task(db, assignee="owner")
    assert not one(db, "SELECT is_open FROM fin_task_facts WHERE id = %s", mine)["is_open"]


# ── entity_hosts and entity_agents.runs_on / program (task 2307) ─────────────


def test_entity_hosts_table_exists(db):
    """The entity_hosts table exists with the expected columns."""
    cols = [r["attname"] for r in db.execute(
        "SELECT attname FROM pg_catalog.pg_attribute "
        "WHERE attrelid = 'entity_hosts'::regclass "
        "AND attnum > 0 AND NOT attisdropped "
        "ORDER BY attnum"
    ).fetchall()]
    assert cols == ["key", "label", "os", "role", "power", "sort"]


def test_entity_hosts_example_seed(db):
    """The example seed inserts three demo hosts."""
    rows = db.execute("SELECT key FROM entity_hosts ORDER BY key").fetchall()
    assert [r["key"] for r in rows] == ["demo-compute-01", "demo-gpu-01", "demo-nfs-01"]


def test_host_without_agent(db):
    """A host can exist without any agent running on it."""
    db.execute(
        "INSERT INTO entity_hosts (key, label, os, role) VALUES ('standalone', 'standalone', 'linux', 'web server')"
    )
    row = one(db, "SELECT key FROM entity_hosts WHERE key = 'standalone'")
    assert row["key"] == "standalone"
    # No agent references it (runs_on is nullable, FK only goes one way)
    assert one(db, "SELECT count(*) AS c FROM entity_agents WHERE runs_on = 'standalone'")["c"] == 0
    # Clean up
    db.execute("DELETE FROM entity_hosts WHERE key = 'standalone'")


def test_agent_on_a_host(db):
    """An agent can reference a host via runs_on."""
    db.execute(
        "INSERT INTO entity_agents "
        "(key, label, kind, runs_on, program) VALUES ('test-agent', 'test-agent', 'agent', 'demo-gpu-01', 'hermes')"
    )
    row = one(db, "SELECT runs_on, program FROM entity_agents WHERE key = 'test-agent'")
    assert row == {"runs_on": "demo-gpu-01", "program": "hermes"}
    # Clean up
    db.execute("DELETE FROM entity_agents WHERE key = 'test-agent'")


def test_two_agents_on_one_host(db):
    """Two agents can share the same host."""
    db.execute(
        "INSERT INTO entity_agents (key, label, kind, runs_on) VALUES ('agent-a', 'agent-a', 'agent', 'demo-gpu-01')"
    )
    db.execute(
        "INSERT INTO entity_agents (key, label, kind, runs_on) VALUES ('agent-b', 'agent-b', 'agent', 'demo-gpu-01')"
    )
    count = one(db, "SELECT count(*) AS c FROM entity_agents WHERE runs_on = 'demo-gpu-01'")["c"]
    assert count == 2
    # Clean up
    db.execute("DELETE FROM entity_agents WHERE key IN ('agent-a', 'agent-b')")


def test_unknown_host_refused(db):
    """Inserting an agent with a runs_on that references a non-existent host is refused."""
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute(
            "INSERT INTO entity_agents (key, label, kind, runs_on) VALUES ('bad', 'bad', 'agent', 'nowhere')"
        )


def test_bad_power_value_refused(db):
    """A power value not in ('always_on', 'on_demand') is refused."""
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "INSERT INTO entity_hosts (key, label, os, role, power) "
            "VALUES ('bad-power', 'bad', 'linux', 'web server', 'always_off')"
        )


def test_hosts_migration_applies_twice(db):
    before = one(db, "SELECT count(*) AS c FROM entity_hosts")["c"]
    db.execute((SQL_DIR / "042_entity_hosts.sql").read_text())
    assert one(db, "SELECT count(*) AS c FROM entity_hosts")["c"] == before


def test_entity_hosts_seed_is_idempotent(db):
    """Re-running the seed does not change row counts."""
    before = one(db, "SELECT count(*) AS c FROM entity_hosts")["c"]
    for path in SEED_FILES:
        db.execute(path.read_text())
    assert one(db, "SELECT count(*) AS c FROM entity_hosts")["c"] == before


def test_host_in_use_cannot_be_deleted(db):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO entity_agents (key, label, kind, runs_on) "
                   "VALUES ('tenant', 't', 'agent', 'demo-gpu-01')")
        with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
            db.execute("DELETE FROM entity_hosts WHERE key = 'demo-gpu-01'")


# ── agent_model_access (task 2308) ──────────────────────────────────────────


def test_agent_model_access_table_exists(db):
    """The agent_model_access table has the expected columns."""
    cols = [r["attname"] for r in db.execute(
        "SELECT attname FROM pg_catalog.pg_attribute "
        "WHERE attrelid = 'agent_model_access'::regclass "
        "AND attnum > 0 AND NOT attisdropped "
        "ORDER BY attnum"
    ).fetchall()]
    assert cols == ["agent", "model", "via", "model_name", "is_default"]


def test_agent_with_local_and_cloud_model(db):
    """An agent can have a local model and a cloud model via different via values."""
    db.execute(
        "INSERT INTO agent_model_access (agent, model, via, model_name, is_default) "
        "VALUES ('delta', 'opus', 'Claude Code', 'claude-opus-4-20250514', false)"
    )
    db.execute(
        "INSERT INTO agent_model_access (agent, model, via, model_name, is_default) "
        "VALUES ('delta', 'gemini', 'Antigravity', 'gemini-2.0-flash', true)"
    )
    rows = db.execute(
        "SELECT model, via, is_default FROM agent_model_access "
        "WHERE agent = 'delta' ORDER BY via"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0] == {"model": "gemini", "via": "Antigravity", "is_default": True}
    assert rows[1] == {"model": "opus", "via": "Claude Code", "is_default": False}
    db.execute("DELETE FROM agent_model_access WHERE agent = 'delta'")


def test_second_default_refused(db):
    """Only one default is allowed per agent; a second default is refused."""
    db.execute(
        "INSERT INTO agent_model_access (agent, model, via, model_name, is_default) "
        "VALUES ('delta', 'opus', 'Claude Code', 'claude-opus-4', true)"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(
            "INSERT INTO agent_model_access (agent, model, via, model_name, is_default) "
            "VALUES ('delta', 'gemini', 'Antigravity', 'gemini-2.0-flash', true)"
        )
    db.execute("DELETE FROM agent_model_access WHERE agent = 'delta'")


def test_unknown_agent_refused(db):
    """Inserting a row with an unknown agent is refused by FK."""
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute(
            "INSERT INTO agent_model_access (agent, model, via) "
            "VALUES ('nowhere', 'opus', 'Claude Code')"
        )


def test_unknown_model_refused(db):
    """Inserting a row with an unknown model is refused by FK."""
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute(
            "INSERT INTO agent_model_access (agent, model, via) "
            "VALUES ('beta', 'unknown-model', 'local')"
        )


def test_model_access_seed_is_idempotent(db):
    """Re-running the seed does not change row counts."""
    before = db.execute("SELECT count(*) AS c FROM agent_model_access").fetchone()["c"]
    assert before == 4
    for path in SEED_FILES:
        db.execute(path.read_text())
    after = db.execute("SELECT count(*) AS c FROM agent_model_access").fetchone()["c"]
    assert after == before


def test_model_access_migration_applies_twice(db):
    """The migration is safe to apply twice."""
    before = db.execute("SELECT count(*) AS c FROM agent_model_access").fetchone()["c"]
    db.execute((SQL_DIR / "043_model_access.sql").read_text())
    assert db.execute("SELECT count(*) AS c FROM agent_model_access").fetchone()["c"] == before


def test_model_access_grants(db, schema):
    # As with entity_hosts_grants: in CI the schema is built before roles exist,
    # so re-run the migration's grants, then check.
    db.execute((SQL_DIR / "043_model_access.sql").read_text())
    for role in ("taskdesk_app", "grafana_ro", "agents", "agent_inbox", "agent_workers"):
        if one(db, "SELECT 1 AS ok FROM pg_roles WHERE rolname = %s", role):
            ok = one(db, "SELECT has_table_privilege(%s, %s, 'SELECT') AS ok",
                     role, f"{schema}.agent_model_access")["ok"]
            assert ok, role
