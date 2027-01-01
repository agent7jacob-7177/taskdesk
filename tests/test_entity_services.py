"""071_entity_services.sql (task 3432): services, their hosts and dependencies, and host_impact()."""
import psycopg
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "071_entity_services.sql").read_text()
TABLES = ("entity_services", "entity_service_hosts", "entity_service_deps")
A, B, C = "demo-gpu-01", "demo-nfs-01", "demo-compute-01"
ROLES = {"agents", "agent_workers", "taskdesk_app", "grafana_ro", "agent_inbox"}


@pytest.fixture
def sv(db):
    db.execute("TRUNCATE entity_services CASCADE")  # the db fixture clears the task tables only
    db.execute("SET statement_timeout = '5s'")
    yield db
    db.execute("TRUNCATE entity_services CASCADE")


def service(db, key, *hosts, needs=1):
    """The first host is the primary, the others are standbys."""
    db.execute("INSERT INTO entity_services (key, label, kind, needs_hosts) VALUES (%s, %s, 'test', %s)",
               (key, key, needs))
    for i, host in enumerate(hosts):
        db.execute("INSERT INTO entity_service_hosts VALUES (%s, %s, %s)",
                   (key, host, "standby" if i else "primary"))


def dep(db, name, on, strength="hard"):
    db.execute("INSERT INTO entity_service_deps (service, depends_on, strength) VALUES (%s, %s, %s)",
               (name, on, strength))


def impact(db, *hosts):
    rows = db.execute("SELECT * FROM host_impact(%s::text[])", (list(hosts),)).fetchall()
    assert len({r["service"] for r in rows}) == len(rows)  # one row per service
    return {r["service"]: (r["effect"], r["because"]) for r in rows}


def test_applies_twice(sv):
    sv.execute(MIGRATION)
    sv.execute(MIGRATION)


def test_one_host_without_standby(sv):
    service(sv, "db", A)
    service(sv, "other", B)
    assert impact(sv, A) == {"db": ("down", f"0 of 1 hosts left, needs 1 (lost: {A})")}
    assert impact(sv, C) == {}
    assert impact(sv) == {}


def test_primary_lost_with_a_standby(sv):
    service(sv, "db", A, B)
    assert impact(sv, A) == {"db": ("failover", f"primary lost: {A}")}
    assert impact(sv, B) == {}  # a standby alone
    assert impact(sv, A, B) == {"db": ("down", f"0 of 2 hosts left, needs 1 (lost: {A}, {B})")}


def test_quorum_of_three(sv):
    service(sv, "q", A, B, C, needs=2)
    assert impact(sv, A) == {"q": ("failover", f"primary lost: {A}")}
    assert impact(sv, B) == {}
    assert impact(sv, B, C) == {"q": ("down", f"1 of 3 hosts left, needs 2 (lost: {C}, {B})")}
    assert impact(sv, A, A) == impact(sv, A)  # a host named twice is one host


def test_a_hard_chain_of_three_steps(sv):
    service(sv, "s0", A)
    for i in (1, 2, 3):
        service(sv, f"s{i}", B)
        dep(sv, f"s{i}", f"s{i - 1}")
    found = impact(sv, A)
    assert {k: v[0] for k, v in found.items()} == {"s0": "down", "s1": "down", "s2": "down", "s3": "down"}
    assert found["s3"][1] == "hard dependency down: s2"


def test_a_soft_dependency(sv):
    service(sv, "cache", A)
    service(sv, "web", B)
    service(sv, "front", C)
    dep(sv, "web", "cache", "soft")
    dep(sv, "front", "web")
    assert impact(sv, A) == {"cache": ("down", f"0 of 1 hosts left, needs 1 (lost: {A})"),
                             "web": ("degraded", "soft dependency down: cache")}  # degraded is not passed on


def test_degraded_is_worse_than_failover(sv):
    service(sv, "cache", A)
    service(sv, "web", A, B)
    dep(sv, "web", "cache", "soft")
    assert impact(sv, A)["web"] == ("degraded", "soft dependency down: cache")


def test_a_hard_and_a_soft_path_give_the_worst_effect_once(sv):
    service(sv, "base", A)
    service(sv, "hard-way", B)
    service(sv, "soft-way", B)
    service(sv, "top", C)
    dep(sv, "hard-way", "base")
    dep(sv, "soft-way", "base", "soft")
    dep(sv, "top", "soft-way", "soft")
    dep(sv, "top", "hard-way")
    dep(sv, "top", "base", "soft")
    found = impact(sv, A)
    assert found["top"] == ("down", "hard dependency down: hard-way")
    assert list(found) == ["base", "hard-way", "top", "soft-way"]  # down first, then degraded


def test_a_dependency_cycle_ends(sv):
    for key, host in (("x", A), ("y", B), ("z", C)):
        service(sv, key, host)
    dep(sv, "x", "y")
    dep(sv, "y", "z")
    dep(sv, "z", "x")
    assert {k: v[0] for k, v in impact(sv, A).items()} == {"x": "down", "y": "down", "z": "down"}
    assert impact(sv) == {}  # a cycle alone takes nothing down


@pytest.mark.parametrize("hosts, named", [(["nope"], "nope"), ([A, "nope"], "nope"), ([None], "NULL"),
                                          (None, "not NULL")])
def test_an_unknown_host_is_an_error(sv, hosts, named):
    with pytest.raises(psycopg.errors.InvalidParameterValue, match=f"host_impact.*{named}"):
        sv.execute("SELECT * FROM host_impact(%s::text[])", (hosts,))


def test_a_service_cannot_depend_on_itself(sv):
    service(sv, "x", A)
    with pytest.raises(psycopg.errors.CheckViolation, match="not_itself"):
        dep(sv, "x", "x")


@pytest.mark.parametrize("statement", [
    "INSERT INTO entity_services (key, label, kind) VALUES ('Bad key', 'l', 'k')",
    "INSERT INTO entity_services (key, label, kind, needs_hosts) VALUES ('y', 'l', 'k', 0)",
    "INSERT INTO entity_service_hosts VALUES ('x', 'demo-nfs-01', 'spare')",
    "INSERT INTO entity_service_deps (service, depends_on, strength) VALUES ('x', 'w', 'weak')",
])
def test_bad_rows_are_refused(sv, statement):
    service(sv, "x", A)
    service(sv, "w", A)
    with pytest.raises(psycopg.errors.CheckViolation):
        sv.execute(statement)


@pytest.mark.parametrize("statement", [
    "INSERT INTO entity_service_hosts VALUES ('x', 'nope', 'primary')",
    "INSERT INTO entity_service_hosts VALUES ('nope', 'demo-gpu-01', 'primary')",
    "INSERT INTO entity_service_deps (service, depends_on, strength) VALUES ('x', 'nope', 'hard')",
])
def test_rows_must_name_known_things(sv, statement):
    service(sv, "x", A)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        sv.execute(statement)


def test_who_may_read(sv, schema):
    roles = {r["rolname"] for r in sv.execute("SELECT rolname FROM pg_roles").fetchall()}
    may_run = "SELECT has_function_privilege(%s, 'host_impact(text[])', 'EXECUTE') AS ok"
    assert not sv.execute(may_run, ("public",)).fetchone()["ok"]
    for role in ROLES & roles:
        assert sv.execute(may_run, (role,)).fetchone()["ok"], role
        for table in TABLES:
            ok = sv.execute("SELECT has_table_privilege(%s, %s, 'SELECT') AS ok", (role, f"{schema}.{table}"))
            assert ok.fetchone()["ok"], (role, table)


def test_write_rights_from_default_privileges_are_taken_back(sv, schema):
    if not sv.execute("SELECT 1 FROM pg_roles WHERE rolname = 'agents'").fetchone():
        pytest.skip("no role agents here")
    with sv.transaction(force_rollback=True):
        sv.execute(f"GRANT ALL ON TABLE {', '.join(TABLES)} TO agents")  # what default privileges do on a real site
        sv.execute(MIGRATION)
        for table in TABLES:
            for right, expected in (("SELECT", True), ("INSERT", False), ("UPDATE", False), ("DELETE", False)):
                ok = sv.execute("SELECT has_table_privilege('agents', %s, %s) AS ok", (f"{schema}.{table}", right))
                assert ok.fetchone()["ok"] == expected, (table, right)


def test_everything_has_a_comment(sv):
    bare = sv.execute(
        "SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
        " WHERE c.relnamespace = current_schema()::regnamespace AND c.relname = ANY(%s) AND a.attnum > 0"
        " AND NOT a.attisdropped AND (col_description(c.oid, a.attnum) IS NULL"
        " OR obj_description(c.oid, 'pg_class') IS NULL)", (list(TABLES),)).fetchall()
    assert bare == []
    assert sv.execute("SELECT obj_description('host_impact(text[])'::regprocedure, 'pg_proc') AS c").fetchone()["c"]
