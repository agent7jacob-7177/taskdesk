"""db/apply.py and the db/ layout against throwaway schemas (tasks 1453, 1656, 1682). Each test builds into its own
schema dbapply_<pid>_<n> and drops it. Roles are cluster-wide: bootstrap_roles.sql runs only when the connected
user may CREATE ROLE (CI's postgres superuser). --fresh builds as the role taskdesk_owner, so a test that runs it
skips unless the connected role may create roles, or the cluster already has taskdesk_owner and the role may
SET ROLE to it (no test changes roles on a cluster where it cannot)."""
import itertools
import os
import re
import shutil
from pathlib import Path

import conftest
import psycopg
import pytest
from psycopg import sql

from taskdesk.pg import inline_service

DB = Path(__file__).resolve().parent.parent / "db"
APPLY = DB / "apply.py"
BASELINE = DB / "migrations" / "000_baseline.sql"
GROUP_ROLES = {"agents", "agent_workers", "lease_users", "taskdesk_app", "grafana_ro", "agent_inbox"}
_counter = itertools.count()


def _load_apply():
    import importlib.util
    spec = importlib.util.spec_from_file_location("db_apply", APPLY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


apply_mod = _load_apply()


def _can_create_roles():
    with psycopg.connect(inline_service(conftest.get_dsn()), autocommit=True) as conn:
        return conn.execute("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user").fetchone()[0]


def _can_build_fresh():
    with psycopg.connect(inline_service(conftest.get_dsn()), autocommit=True) as conn:
        return conn.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_owner') "
                            "AND pg_has_role(current_user, 'taskdesk_owner', 'SET')").fetchone()[0]


def _is_superuser():
    with psycopg.connect(inline_service(conftest.get_dsn()), autocommit=True) as conn:
        return conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]


ROLES = _can_create_roles()
SUPER = _is_superuser()
FRESH_OK = ROLES or _can_build_fresh()
ROLE_FLAGS = [] if ROLES else ["--skip-roles"]
needs_roles = pytest.mark.skipif(not ROLES, reason="needs CREATEROLE to make taskdesk_owner")
needs_super = pytest.mark.skipif(not SUPER, reason="needs a superuser to act as other roles")
ORDER = apply_mod.read_order(DB)


@pytest.fixture
def scratch():
    name = f"dbapply_{os.getpid()}_{next(_counter)}"
    conn = psycopg.connect(inline_service(conftest.get_dsn()), autocommit=True)
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    yield name, conn
    conn.execute("SET client_min_messages = warning")
    conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
    conn.close()


def run(schema, *flags, db_dir=None, dsn=None):
    if "--fresh" in flags and not FRESH_OK:
        pytest.skip("--fresh builds as taskdesk_owner: needs CREATEROLE, or that role and SET on it")
    argv = ["--dsn", dsn or conftest.get_dsn(), "--schema", schema, *flags]
    if db_dir:
        argv += ["--db-dir", str(db_dir)]
    return apply_mod.main(argv)


def names(conn, schema, kinds):
    return {r[0] for r in conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relkind = ANY(%s)", (schema, list(kinds))).fetchall()}


def funcs(conn, schema):
    return {r[0] for r in conn.execute(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = %s",
        (schema,)).fetchall()}


def ledger(conn, schema):
    return dict(conn.execute(sql.SQL("SELECT file, sha256 FROM {}.schema_migrations").format(sql.Identifier(schema)))
                .fetchall())


def count(conn, schema, table):
    return conn.execute(sql.SQL("SELECT count(*) FROM {}.{}").format(sql.Identifier(schema), sql.Identifier(table))
                        ).fetchone()[0]


def fake_history(conn, schema, files):
    """Turn a --fresh build into what a database grown from the numbered history looks like: the history rows in
    the ledger, no baseline row."""
    conn.execute(sql.SQL("DELETE FROM {}.schema_migrations").format(sql.Identifier(schema)))
    for f in files:
        conn.execute(sql.SQL("INSERT INTO {}.schema_migrations (file, sha256) VALUES (%s, 'x')")
                     .format(sql.Identifier(schema)), (f,))


# --- layout -------------------------------------------------------------------------------------------------------

def test_order_is_consistent():
    on_disk = {p.name for p in (DB / "migrations").glob("*.sql")}
    assert len(ORDER) == len(set(ORDER)), "a file is listed twice in db/ORDER"
    assert set(ORDER) == on_disk, "db/migrations and db/ORDER disagree"
    assert ORDER[0] == "000_baseline.sql"
    assert all(apply_mod.number(n) >= 32 for n in ORDER[1:]), "later public files are numbered from 032 on"
    assert apply_mod.covers(DB / "migrations") == 31


def test_layout_holds_no_site_history():
    assert not list((DB / "migrations").glob("*_role_*")), "grant files that name hosts belong to the site layer"
    assert not (DB / "rollback").exists()
    assert not list((DB / "seed").glob("0*.sql")), "real seeds belong to the site layer"
    assert sorted(p.name for p in DB.iterdir() if p.is_file()) == [
        "ORDER", "apply.py", "bootstrap_extensions.sql", "bootstrap_roles.sql"]


def test_baseline_names_only_group_roles_and_holds_no_data():
    text = BASELINE.read_text()
    granted = set(re.findall(r"\bTO ([a-z_][a-z0-9_]*);", text)) | set(re.findall(r"rolname = '([a-z_0-9]+)'", text))
    assert granted == GROUP_ROLES
    assert "OWNER TO" not in text and "ALTER DEFAULT PRIVILEGES" not in text
    outside = re.sub(r"\$(\w*)\$.*?\$\1\$", "", text, flags=re.S)  # without function bodies and DO blocks
    assert not re.search(r"^\s*(INSERT INTO|COPY |UPDATE )", outside, re.M), "the baseline holds no data rows"
    assert "public." not in text, "names are schema-relative"
    assert "SET search_path TO" not in text, "pinned functions use SET search_path FROM CURRENT"
    assert not re.search(r"^\\", outside, re.M), "no psql meta-commands"


def test_bootstrap_roles_creates_only_group_roles():
    text = (DB / "bootstrap_roles.sql").read_text()
    created = set(re.findall(r"'([a-z_]+)'", text.split("LOOP")[0]))
    assert created == GROUP_ROLES | {"taskdesk_owner"}
    assert "CREATE ROLE %I NOLOGIN" in text and not re.search(r"ALTER ROLE taskdesk_owner", text), "no attributes"
    assert re.search(r"^--\s+taskdesk_owner\s", text, re.M), "the header lists the owner role"
    assert not re.search(r"CREATE ROLE \S+ LOGIN|LOGIN PASSWORD|ALTER ROLE \S+ LOGIN", text), "logins are made by setup"


def _worker_set(text):
    """{(kind, object)} a block grants to agent_workers, in a normalised form."""
    out = set()
    grant = r"GRANT ([A-Z, ]+) ON (FUNCTION|TABLE|SEQUENCE)?\s*([^;]*?)\s*TO agent_workers;"
    for privs, kind, objs in re.findall(grant, text, re.S):
        if kind == "FUNCTION":
            for f in re.findall(r"([a-z_]+)\(", objs):
                out.add(("EXECUTE", f))
            continue
        for o in re.split(r"[,\s]+", objs.strip()):
            for p in privs.replace(",", " ").split():
                out.add((p, o))
    return out


def test_bootstrap_worker_grants_equal_the_baseline():
    """bootstrap_roles.sql repeats the baseline's agent_workers set (for a group created after the build)."""
    base = BASELINE.read_text()
    block = base[base.index("rolname = 'agent_workers'"):]
    block = block[:block.index("END $$;")]
    from_base = _worker_set(block)
    from_bootstrap = _worker_set((DB / "bootstrap_roles.sql").read_text())
    assert from_bootstrap == from_base
    registry = {o for p, o in from_bootstrap if o.startswith("entity_")}
    assert len(registry) == 8 and all(("SELECT", o) in from_bootstrap for o in registry), "agent_task_dash needs them"
    assert "to_regclass('entity_settings')" in (DB / "bootstrap_roles.sql").read_text(), "guarded"
    assert {("EXECUTE", f) for f in ("task_claim", "task_finish", "note_add", "note_ingest", "task_cost",
                                     "task_attach", "note_ask_new")} <= from_bootstrap


# --- apply.py -----------------------------------------------------------------------------------------------------

def test_fresh_build_creates_everything(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert all(f"applied  {n}" in out for n in ORDER)
    tables = names(conn, schema, "r")
    for t in ("chat_messages", "agent_tasks", "agent_task_events", "agent_task_deps", "agent_projects", "agent_notes",
              "agent_project_events", "agent_heartbeats", "agent_flow_events", "agent_task_attachments",
              "resources", "resource_requests", "resource_events", "schema_migrations", "agent_schedules",
              "fin_ledger", "entity_people", "entity_agents", "entity_workers", "entity_settings"):
        assert t in tables, t
    assert not tables & {"agents", "wiki_pages", "knowledge_base"}, "legacy tables are not Task Desk's"
    views = names(conn, schema, "v")
    for v in ("agent_task_board", "agent_task_dash", "agent_project_progress", "agent_liveness", "agent_comms_daily",
              "agent_flow_items", "resource_board", "resource_queue", "fin_task_facts"):
        assert v in views, v
    fns = funcs(conn, schema)
    for f in ("task_plan", "task_claim", "worker_group", "note_add", "task_attach", "res_request", "fin_lane",
              "chat_messages_notify", "chat_messages_fill_reply_fields", "agent_flow_prune"):
        assert f in fns, f
    assert "write_file_content" not in fns
    trig = {r[0] for r in conn.execute(
        "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND NOT t.tgisinternal", (schema,)).fetchall()}
    assert {"chat_messages_notify", "chat_messages_reply_fields"} <= trig
    # the example seed ran
    assert "seeded   010_people_agents.sql" in out
    assert count(conn, schema, "resources") == 2 and count(conn, schema, "agent_projects") == 3
    assert conn.execute(sql.SQL("SELECT key FROM {}.entity_people WHERE role = 'owner'")
                        .format(sql.Identifier(schema))).fetchone()[0] == "owner"
    assert set(ledger(conn, schema)) == set(ORDER)
    # functions pin the schema they were built in
    cfg = conn.execute("SELECT proconfig FROM pg_proc WHERE proname = 'task_claim' AND pronamespace = %s::regnamespace",
                       (schema,)).fetchone()[0]
    assert cfg == [f"search_path={schema}"]
    # the dashboard state reads the registry
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    conn.execute("INSERT INTO agent_tasks (title, brief, assignee, created_by, status, size) "
                 "VALUES ('t', 'b', 'owner', 'owner', 'queued', 'S')")
    assert conn.execute("SELECT state FROM agent_task_dash").fetchone()[0] == "needs owner"


def test_fresh_no_seed_and_seed_on_a_plain_run(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", "--no-seed", *ROLE_FLAGS) == 0
    assert "seeded" not in capsys.readouterr().out
    assert count(conn, schema, "entity_people") == 0
    assert run(schema, "--seed", str(DB / "seed" / "example"), *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert "seeded   060_settings.sql" in out and "applied" not in out
    assert count(conn, schema, "entity_people") == 1


def test_fresh_with_a_site_seed(scratch, tmp_path, capsys):
    schema, conn = scratch
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "010_site.sql").write_text(
        "INSERT INTO agent_projects (key, name, status) VALUES ('site-a', 'A', 'active');")
    assert run(schema, "--fresh", "--seed", str(seed), *ROLE_FLAGS) == 0
    assert "seeded   010_site.sql" in capsys.readouterr().out
    assert count(conn, schema, "agent_projects") == 1 and count(conn, schema, "entity_people") == 0


def test_site_dir_runs_later_site_files_and_roles_never_covered_history(scratch, tmp_path, capsys):
    schema, conn = scratch
    site = tmp_path / "site"
    (site / "history").mkdir(parents=True)
    (site / "history" / "005_old.sql").write_text("SELECT 1/0;  -- covered by the baseline: must never run")
    (site / "history" / "040_site_extra.sql").write_text("CREATE TABLE site_extra (a int);")
    (site / "ORDER").write_text("# site order\n005_old.sql\n040_site_extra.sql\n")
    (site / "roles.sql").write_text("CREATE TABLE site_roles_ran (a int);")
    (site / "owners.sql").write_text("CREATE TABLE site_owners_ran (a int);")
    assert run(schema, "--fresh", "--no-seed", "--site-dir", str(site), *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert "applied  040_site_extra.sql" in out and "005_old.sql" not in out
    tables = names(conn, schema, "r")
    assert "site_extra" in tables and "site_owners_ran" not in tables
    assert ("site_roles_ran" in tables) == bool(ROLES)
    assert set(ledger(conn, schema)) == set(ORDER) | {"040_site_extra.sql"}
    assert run(schema, "--dry-run", "--site-dir", str(site), *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert "0 pending" in out and "covered 005_old.sql" in out


def test_site_owners_needs_fresh_and_site_dir(scratch, capsys):
    schema, _ = scratch
    assert run(schema, "--site-owners", *ROLE_FLAGS) == 1
    assert "--site-owners needs" in capsys.readouterr().err


HISTORY = ["000_baseline_live_objects.sql", "001_tasks.sql", "029_role_x.sql", "030_entity_registry.sql",
           "031_entity_switch.sql"]


def test_history_database_must_adopt_the_baseline(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", "--no-seed", *ROLE_FLAGS) == 0
    fake_history(conn, schema, HISTORY)
    capsys.readouterr()
    # a plain run refuses: it would otherwise run the baseline over the existing schema
    assert run(schema, *ROLE_FLAGS) == 2
    assert "--adopt-baseline" in capsys.readouterr().err
    assert run(schema, "--dry-run", *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert "adopt   000_baseline.sql" in out and "pending 000_baseline.sql" not in out
    assert "history 031_entity_switch.sql" in out and "history: 5 ledger rows" in out
    assert run(schema, "--adopt-baseline", *ROLE_FLAGS) == 0
    assert "adopted  000_baseline.sql" in capsys.readouterr().out
    rows = ledger(conn, schema)
    assert rows["000_baseline.sql"] == apply_mod.sha256(BASELINE) and set(HISTORY) <= set(rows)
    assert run(schema, *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    # the baseline is never re-run; files after it (032 on) are pending on a history database and run once
    assert "applied  000_baseline.sql" not in out and "skip     000_baseline.sql" in out
    assert all(f"applied  {n}" in out for n in ORDER if n != "000_baseline.sql") and "history: 5 ledger rows" in out
    assert run(schema, "--adopt-baseline", *ROLE_FLAGS) == 0
    assert "kept     000_baseline.sql" in capsys.readouterr().out


def test_adopt_baseline_refuses_without_the_history(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", "--no-seed", *ROLE_FLAGS) == 0
    fake_history(conn, schema, HISTORY[:3])  # stops before 031
    capsys.readouterr()
    assert run(schema, "--adopt-baseline", *ROLE_FLAGS) == 2
    assert "no 031_* file" in capsys.readouterr().err
    assert "000_baseline.sql" not in ledger(conn, schema)


def test_rerun_applies_nothing_and_fresh_is_refused(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", *ROLE_FLAGS) == 0
    capsys.readouterr()
    assert run(schema, *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert "applied" not in out and "seeded" not in out and out.count("skip ") == len(ORDER)
    assert run(schema, "--fresh", *ROLE_FLAGS) == 2
    assert "agent_tasks" in capsys.readouterr().err


def test_changed_sha_is_refused(scratch, tmp_path, capsys):
    schema, conn = scratch
    work = tmp_path / "db"
    shutil.copytree(DB, work)
    (work / "migrations" / "032_extra.sql").write_text("CREATE TABLE IF NOT EXISTS extra_t (a int);\n")
    with (work / "ORDER").open("a") as fh:
        fh.write("032_extra.sql\n")
    assert run(schema, *ROLE_FLAGS, db_dir=work) == 0
    capsys.readouterr()
    with (work / "migrations" / "032_extra.sql").open("a") as fh:
        fh.write("-- edited after it was applied\nALTER TABLE extra_t ADD COLUMN IF NOT EXISTS b int;\n")
    assert run(schema, *ROLE_FLAGS, db_dir=work) == 2
    err = capsys.readouterr().err
    assert "CHANGED 032_extra.sql" in err and "--allow-changed" in err
    old = ledger(conn, schema)["032_extra.sql"]
    assert run(schema, "--allow-changed", "032_extra.sql", *ROLE_FLAGS, db_dir=work) == 0
    assert "applied  032_extra.sql" in capsys.readouterr().out
    assert ledger(conn, schema)["032_extra.sql"] != old


def test_baseline_records_without_running(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--baseline", *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert "baseline 000_baseline.sql" in out
    assert names(conn, schema, "r") == {"schema_migrations"}  # nothing else was executed
    assert ledger(conn, schema)["000_baseline.sql"] == apply_mod.sha256(BASELINE)
    assert run(schema, "--dry-run", *ROLE_FLAGS) == 0
    assert "0 pending" in capsys.readouterr().out


def test_baseline_skip_then_dry_run_shows_it_pending(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--baseline", "--baseline-skip", "000_baseline.sql", *ROLE_FLAGS) == 0
    assert "left     000_baseline.sql" in capsys.readouterr().out
    assert run(schema, "--dry-run", *ROLE_FLAGS) == 0
    assert "pending 000_baseline.sql" in capsys.readouterr().out


def test_dry_run_lists_pending_and_changes_nothing(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--dry-run", *ROLE_FLAGS) == 0
    out = capsys.readouterr().out
    assert "pending 000_baseline.sql" in out and f"{len(ORDER)} pending, 0 applied" in out
    assert names(conn, schema, "rvS") == set()


def test_failed_file_rolls_back_and_exits_1(scratch, tmp_path, capsys):
    schema, conn = scratch
    work = tmp_path / "db"
    (work / "migrations").mkdir(parents=True)
    (work / "migrations" / "001_ok.sql").write_text("CREATE TABLE ok_t (a int);")
    (work / "migrations" / "002_bad.sql").write_text("CREATE TABLE bad_t (a int); SELECT 1/0;")
    (work / "ORDER").write_text("001_ok.sql\n002_bad.sql\n")
    assert run(schema, "--skip-roles", db_dir=work) == 1
    assert "FAILED   002_bad.sql" in capsys.readouterr().err
    assert names(conn, schema, "r") == {"ok_t", "schema_migrations"}
    assert set(ledger(conn, schema)) == {"001_ok.sql"}


# --- the owner role and the build as taskdesk_owner (task 1682) ---------------------------------------------------

def test_baseline_maintain_waits_for_postgresql_17():
    text = BASELINE.read_text()
    guard = "IF current_setting('server_version_num')::int >= 170000 THEN"
    start = text.index(guard)
    end = text.index("END IF;", start)
    assert [m.start() for m in re.finditer("MAINTAIN", text)] and all(
        start < m.start() < text.index("ELSE", start) < end for m in re.finditer("MAINTAIN", text)), \
        "MAINTAIN (PostgreSQL 17 and later) only inside the version guard"
    assert text.count("MAINTAIN") == 2


def test_baseline_grants_schema_usage_to_all_six_roles():
    text = BASELINE.read_text()
    assert set(re.findall(r"GRANT USAGE ON SCHEMA %I TO (\w+)'", text)) == GROUP_ROLES


def owned_by_other(conn, schema):
    """Relations and functions of the schema (extension members left out) not owned by taskdesk_owner."""
    rels = conn.execute(
        "SELECT c.relname FROM pg_class c WHERE c.relnamespace = %s::regnamespace AND c.relkind <> 'c' "
        "AND pg_get_userbyid(c.relowner) <> 'taskdesk_owner' AND NOT EXISTS (SELECT 1 FROM pg_depend d "
        "WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')", (schema,)).fetchall()
    fns = conn.execute(
        "SELECT p.proname FROM pg_proc p WHERE p.pronamespace = %s::regnamespace "
        "AND pg_get_userbyid(p.proowner) <> 'taskdesk_owner' AND NOT EXISTS (SELECT 1 FROM pg_depend d "
        "WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')", (schema,)).fetchall()
    return [r[0] for r in rels + fns]


@needs_roles
def test_fresh_build_is_owned_by_taskdesk_owner_not_a_superuser(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh") == 0
    out = capsys.readouterr().out
    assert "building as taskdesk_owner" in out
    assert owned_by_other(conn, schema) == []
    secdef = conn.execute(
        "SELECT p.proname, r.rolname, r.rolsuper FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner "
        "WHERE p.pronamespace = %s::regnamespace AND p.prosecdef", (schema,)).fetchall()
    assert len(secdef) > 10 and {(r[1], r[2]) for r in secdef} == {("taskdesk_owner", False)}
    attrs = conn.execute("SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, "
                         "rolinherit FROM pg_roles WHERE rolname = 'taskdesk_owner'").fetchone()
    assert attrs[:6] == (False,) * 6
    assert conn.execute(sql.SQL("SELECT applied_by FROM {}.schema_migrations WHERE file = '000_baseline.sql'")
                        .format(sql.Identifier(schema))).fetchone()[0] == "taskdesk_owner"
    # the six roles reach the schema, also when it is not public
    for role in GROUP_ROLES:
        assert conn.execute("SELECT has_schema_privilege(%s, %s, 'USAGE')", (role, schema)).fetchone()[0], role
    assert conn.execute("SELECT has_schema_privilege('taskdesk_owner', %s, 'CREATE')", (schema,)).fetchone()[0]
    # the registry reads of agent_task_dash work for a worker host
    assert conn.execute(
        "SELECT bool_and(has_table_privilege('agent_workers', format('%%I.%%I', %s::text, t), 'SELECT')) FROM "
        "unnest(ARRAY['agent_task_dash', 'entity_agents', 'entity_fin_lanes', 'entity_workers']) t", (schema,)
    ).fetchone()[0]


@needs_roles
def test_fresh_creates_a_missing_schema_for_the_owner(capsys):
    name = f"dbapply_{os.getpid()}_{next(_counter)}"
    conn = psycopg.connect(inline_service(conftest.get_dsn()), autocommit=True)
    try:
        assert run(name, "--fresh", "--no-seed") == 0
        assert f"created  schema {name} (owner taskdesk_owner)" in capsys.readouterr().out
        assert conn.execute("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = %s",
                            (name,)).fetchone()[0] == "taskdesk_owner"
        assert owned_by_other(conn, name) == []
    finally:
        conn.execute("SET client_min_messages = warning")
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))
        conn.close()


def test_a_plain_run_still_needs_the_schema_to_exist(capsys):
    assert run(f"dbapply_none_{os.getpid()}", "--skip-roles") == 1
    assert "does not exist" in capsys.readouterr().err


@needs_roles
def test_failed_fresh_build_exits_1_and_the_connection_does_not_keep_the_role(scratch, tmp_path, capsys):
    schema, conn = scratch
    work = tmp_path / "db"
    shutil.copytree(DB, work)
    (work / "migrations" / "032_bad.sql").write_text("SELECT 1/0;\n")
    (work / "ORDER").write_text((work / "ORDER").read_text() + "032_bad.sql\n")
    assert run(schema, "--fresh", "--no-seed", db_dir=work) == 1
    assert "FAILED   032_bad.sql" in capsys.readouterr().err
    assert owned_by_other(conn, schema) == []  # the baseline before it is the owner's


def _as_role(role):
    from psycopg.conninfo import make_conninfo
    return make_conninfo(inline_service(conftest.get_dsn()), options=f"-c role={role}")


@needs_super
def test_fresh_skip_roles_needs_the_owner_role_or_set_on_it(scratch, capsys):
    schema, conn = scratch
    me = f"dbapply_member_{os.getpid()}"
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(me)))
    try:
        if not conn.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_owner')").fetchone()[0]:
            assert run(schema, "--fresh", "--skip-roles", dsn=_as_role(me)) == 2
            assert "taskdesk_owner does not exist" in capsys.readouterr().err
            pytest.skip("no taskdesk_owner on this cluster; the refusal for a missing grant needs it")
        assert run(schema, "--fresh", "--skip-roles", dsn=_as_role(me)) == 2
        err = capsys.readouterr().err
        assert f"GRANT taskdesk_owner TO {me} WITH SET TRUE" in err
        assert count_tables(conn, schema) == 0
        conn.execute(sql.SQL("GRANT taskdesk_owner TO {} WITH SET TRUE").format(sql.Identifier(me)))
        conn.execute(sql.SQL("GRANT CREATE, USAGE ON SCHEMA {} TO taskdesk_owner").format(sql.Identifier(schema)))
        assert run(schema, "--fresh", "--skip-roles", "--no-seed", dsn=_as_role(me)) == 0
        assert owned_by_other(conn, schema) == []
    finally:
        conn.execute("SET client_min_messages = warning")
        conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(me)))
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(me)))


def count_tables(conn, schema):
    return len(names(conn, schema, "r"))


def test_a_plain_run_builds_as_the_connecting_role(scratch):
    """Only --fresh changes roles: a plain run (and --adopt-baseline, --baseline) leaves ownership as it is."""
    schema, conn = scratch
    assert run(schema, "--skip-roles", "--no-seed") == 0
    me = conn.execute("SELECT current_user").fetchone()[0]
    assert conn.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = %s::regclass",
                        (f"{schema}.agent_tasks",)).fetchone()[0] == me


# --- a plain run on a database built by --fresh keeps the owner (task 1682) ---------------------------------------

def _with_probe(tmp_path, fail=False):
    work = tmp_path / "db"
    shutil.copytree(DB, work)
    body = "SELECT 1/0;\n" if fail else (
        "CREATE TABLE probe_t (a int);\n"
        "CREATE FUNCTION probe_f() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1';\n")
    (work / "migrations" / "032_probe.sql").write_text(body)
    (work / "ORDER").write_text((work / "ORDER").read_text() + "032_probe.sql\n")
    return work


@needs_roles
def test_plain_run_on_a_fresh_database_builds_as_the_owner(scratch, tmp_path, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", "--no-seed") == 0
    capsys.readouterr()
    assert run(schema, "--skip-roles", db_dir=_with_probe(tmp_path)) == 0
    assert "building as taskdesk_owner" in capsys.readouterr().out
    assert conn.execute(sql.SQL("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = '{}.probe_t'::regclass")
                        .format(sql.SQL(schema))).fetchone()[0] == "taskdesk_owner"
    assert conn.execute("SELECT pg_get_userbyid(p.proowner) FROM pg_proc p JOIN pg_namespace n "
                        "ON n.oid = p.pronamespace WHERE n.nspname = %s AND p.proname = 'probe_f'",
                        (schema,)).fetchone()[0] == "taskdesk_owner"
    assert owned_by_other(conn, schema) == []
    assert "032_probe.sql" in ledger(conn, schema)


@needs_roles
def test_failed_plain_run_resets_the_role(scratch, tmp_path, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", "--no-seed") == 0
    seen = []
    real = apply_mod.psycopg.connect

    def spy(*a, **kw):
        c = real(*a, **kw)
        seen.append(c)
        return c
    apply_mod.psycopg.connect = spy
    try:
        assert run(schema, "--skip-roles", db_dir=_with_probe(tmp_path, fail=True)) == 1
    finally:
        apply_mod.psycopg.connect = real
    assert "FAILED   032_probe.sql" in capsys.readouterr().err
    assert seen[0].execute("SELECT current_user = session_user").fetchone()[0]
    assert owned_by_other(conn, schema) == []


@needs_roles
def test_dry_run_and_baseline_modes_need_no_owner_role(scratch, capsys):
    schema, conn = scratch
    assert run(schema, "--fresh", "--no-seed") == 0
    capsys.readouterr()
    assert run(schema, "--dry-run") == 0
    assert "building as" not in capsys.readouterr().out


@needs_super
def test_plain_run_refuses_without_set_on_the_owner(scratch, tmp_path, capsys):
    schema, conn = scratch
    me = f"dbapply_plain_{os.getpid()}"
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(me)))
    try:
        assert run(schema, "--fresh", "--no-seed", *([] if ROLES else ROLE_FLAGS)) == 0
        conn.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(sql.Identifier(schema),
                                                                              sql.Identifier(me)))
        conn.execute(sql.SQL("GRANT SELECT ON {}.schema_migrations TO {}").format(sql.Identifier(schema),
                                                                                  sql.Identifier(me)))
        capsys.readouterr()
        assert run(schema, "--skip-roles", dsn=_as_role(me), db_dir=_with_probe(tmp_path)) == 2
        err = capsys.readouterr().err
        assert f"GRANT taskdesk_owner TO {me} WITH SET TRUE" in err
        assert "probe_t" not in names(conn, schema, "r")
    finally:
        conn.execute("SET client_min_messages = warning")
        conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(me)))
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(me)))
