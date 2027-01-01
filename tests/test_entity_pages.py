"""070_entity_pages.sql (task 3429): wiki pages, what they are about, and the tasks that name them."""
import json

import psycopg
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "070_entity_pages.sql").read_text()
TABLES = ("entity_pages", "entity_page_links", "task_page_links", "entity_about")
FUNCTIONS = ("entity_pages_replace(jsonb)", "task_pages_replace(jsonb)")


@pytest.fixture
def ep(db):
    db.execute("TRUNCATE entity_pages CASCADE")  # the db fixture clears the task tables only
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('p1', 'P1')")
    yield db
    db.execute("TRUNCATE entity_pages CASCADE")


def load(db, pages):
    return db.execute("SELECT entity_pages_replace(%s::jsonb) AS r", (json.dumps(pages),)).fetchone()["r"]


def load_tasks(db, links):
    return db.execute("SELECT task_pages_replace(%s::jsonb) AS r", (json.dumps(links),)).fetchone()["r"]


def links(db):
    return [(r["path"], r["kind"], r["key"]) for r in db.execute(
        "SELECT path, kind, key FROM entity_page_links ORDER BY path, kind, key").fetchall()]


def task_links(db):
    return [(r["task_id"], r["path"], r["source"]) for r in db.execute(
        "SELECT * FROM task_page_links ORDER BY task_id, path, source").fetchall()]


def task(db):
    return db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief)"
                      " VALUES ('owner', 'alpha', 't', 'b') RETURNING id").fetchone()["id"]


def test_applies_twice(ep):
    ep.execute(MIGRATION)
    ep.execute(MIGRATION)


def test_pages_links_and_the_view(ep):
    result = load(ep, [
        {"path": "a.md", "title": "A", "goal": "g", "status": "current", "created": "2026-01-02",
         "updated": "2026-02-03", "keywords": ["x", "y"], "projects": ["p1"],
         "about": ["host:demo-nfs-01", "agent:alpha", " host:demo-nfs-01 "]},
        {"path": "b.md", "keywords": None, "about": None},
    ])
    assert result == {"pages": 2, "links": 3, "removed": 0, "unknown": []}
    assert links(ep) == [("a.md", "agent", "alpha"), ("a.md", "host", "demo-nfs-01"), ("a.md", "project", "p1")]
    a = ep.execute("SELECT * FROM entity_pages WHERE path = 'a.md'").fetchone()
    assert (a["title"], a["goal"], a["status"], str(a["created"]), str(a["updated"]), a["keywords"]) == (
        "A", "g", "current", "2026-01-02", "2026-02-03", ["x", "y"])
    about = ep.execute("SELECT * FROM entity_about WHERE kind = 'host' AND key = 'demo-nfs-01'").fetchall()
    assert [list(r) for r in about] == [["kind", "key", "path", "title", "status", "updated"]]
    assert (about[0]["path"], about[0]["title"]) == ("a.md", "A")


def test_a_second_load_replaces_everything(ep):
    load(ep, [{"path": "a.md", "title": "A", "projects": ["p1"]}, {"path": "b.md", "projects": ["p1"]}])
    result = load(ep, [{"path": "a.md", "title": "A2", "about": ["agent:alpha"]}, {"path": "c.md"}])
    assert result == {"pages": 2, "links": 1, "removed": 1, "unknown": []}
    assert links(ep) == [("a.md", "agent", "alpha")]
    assert [(r["path"], r["title"]) for r in ep.execute("SELECT * FROM entity_pages ORDER BY path").fetchall()] == [
        ("a.md", "A2"), ("c.md", None)]


def test_unknown_pairs_are_returned_and_not_stored(ep):
    # omega is an entity_agents key of kind host, so it is not an agent
    pairs = ["host:nope", "agent:omega", "thing:x", "alpha", "host:nope"]
    result = load(ep, [{"path": "a.md", "projects": ["gone"], "about": pairs}, {"path": "b.md", "about": pairs}])
    assert result["unknown"] == ["agent:omega", "alpha", "host:nope", "project:gone", "thing:x"]
    assert result["links"] == 0 and links(ep) == []


def test_without_entity_services_every_service_is_unknown(ep):
    with ep.transaction(force_rollback=True):
        ep.execute("DROP TABLE IF EXISTS entity_services CASCADE")
        result = load(ep, [{"path": "a.md", "about": ["service:database"]}])
        assert (result["unknown"], result["links"]) == (["service:database"], 0)


def test_a_registered_service_is_stored(ep):
    with ep.transaction(force_rollback=True):
        ep.execute("DROP TABLE IF EXISTS entity_services CASCADE")
        ep.execute("CREATE TABLE entity_services (key text PRIMARY KEY)")
        ep.execute("INSERT INTO entity_services VALUES ('database')")
        result = load(ep, [{"path": "a.md", "about": ["service:database", "service:other"]}])
        assert (result["unknown"], result["links"]) == (["service:other"], 1)
        assert links(ep) == [("a.md", "service", "database")]


@pytest.mark.parametrize("bad", ["[]", "null", "{}", None])
def test_an_empty_or_broken_read_empties_nothing(ep, bad):
    t = task(ep)
    load(ep, [{"path": "a.md", "projects": ["p1"]}])
    load_tasks(ep, [{"task_id": t, "path": "a.md", "source": "brief"}])
    for function in ("entity_pages_replace", "task_pages_replace"):
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            ep.execute(f"SELECT {function}(%s::jsonb)", (bad,))
    assert links(ep) == [("a.md", "project", "p1")]
    assert task_links(ep) == [(t, "a.md", "brief")]


def test_a_failed_load_changes_nothing(ep):
    load(ep, [{"path": "a.md", "projects": ["p1"]}])
    with pytest.raises(psycopg.errors.InvalidDatetimeFormat):
        load(ep, [{"path": "b.md", "updated": "soon"}])
    assert links(ep) == [("a.md", "project", "p1")]


def test_task_links_are_replaced(ep):
    t, u = task(ep), task(ep)
    first = [{"task_id": t, "path": "a.md", "source": s} for s in ("brief", "result", "result_url", "attachment")]
    assert load_tasks(ep, first) == {"links": 4, "removed": 0, "unknown": []}
    gone = u + 1000
    second = [first[0], first[0], {"task_id": u, "path": "not-a-page.md", "source": "brief"},
              {"task_id": gone, "path": "a.md", "source": "brief"}]
    assert load_tasks(ep, second) == {"links": 2, "removed": 3, "unknown": [gone]}
    assert task_links(ep) == [(t, "a.md", "brief"), (u, "not-a-page.md", "brief")]
    ep.execute("DELETE FROM agent_tasks WHERE id = %s", (u,))
    assert task_links(ep) == [(t, "a.md", "brief")]


@pytest.mark.parametrize("bad", [{"source": "comment"}, {"source": None}, {"path": ""}, {"task_id": None}])
def test_a_bad_task_link_fails_the_whole_call(ep, bad):
    link = {"task_id": task(ep), "path": "a.md", "source": "brief"}
    load_tasks(ep, [link])
    with pytest.raises(psycopg.errors.IntegrityError):
        load_tasks(ep, [{**link, **bad}])
    assert task_links(ep) == [(link["task_id"], "a.md", "brief")]


@pytest.mark.parametrize("bad", [{"source": "comment"}, {"source": None}, {"path": ""}, {"path": None}])
def test_a_bad_link_of_an_unknown_task_fails_the_call_too(ep, bad):
    link = {"task_id": task(ep), "path": "a.md", "source": "brief"}
    load_tasks(ep, [link])
    with pytest.raises(psycopg.errors.CheckViolation):
        load_tasks(ep, [{**link, "task_id": link["task_id"] + 1000, **bad}])
    assert task_links(ep) == [(link["task_id"], "a.md", "brief")]


def test_two_loads_do_not_overlap(ep, schema, test_dsn):
    t = task(ep)
    with psycopg.connect(test_dsn, autocommit=True) as other:
        other.execute(f"SET search_path TO {schema}")
        other.execute("SET lock_timeout = '300ms'")
        with ep.transaction(force_rollback=True):
            load(ep, [{"path": "a.md"}])
            with pytest.raises(psycopg.errors.LockNotAvailable):
                other.execute("""SELECT entity_pages_replace('[{"path": "b.md"}]')""")
            assert other.execute("SELECT count(*) FROM entity_pages").fetchone() == (0,)  # readers are not held up
        with ep.transaction(force_rollback=True):
            load_tasks(ep, [{"task_id": t, "path": "a.md", "source": "brief"}])
            with pytest.raises(psycopg.errors.LockNotAvailable):
                other.execute("SELECT task_pages_replace(%s::jsonb)",
                              (json.dumps([{"task_id": t, "path": "b.md", "source": "brief"}]),))


def test_who_may_load_and_read(ep, schema):
    roles = {r["rolname"] for r in ep.execute("SELECT rolname FROM pg_roles").fetchall()}
    for function in FUNCTIONS:
        may = "SELECT has_function_privilege(%s, %s, 'EXECUTE') AS ok"
        assert not ep.execute(may, ("public", function)).fetchone()["ok"], function
        for role in {"agents", "agent_workers", "taskdesk_app", "grafana_ro"} & roles:
            assert ep.execute(may, (role, function)).fetchone()["ok"] == (role == "agents"), (role, function)
    for table in TABLES:
        for role in {"agents", "agent_workers", "taskdesk_app", "grafana_ro", "agent_inbox"} & roles:
            ok = ep.execute("SELECT has_table_privilege(%s, %s, 'SELECT') AS ok", (role, f"{schema}.{table}"))
            assert ok.fetchone()["ok"], (role, table)


def test_write_rights_from_default_privileges_are_taken_back(ep, schema):
    roles = {r["rolname"] for r in ep.execute("SELECT rolname FROM pg_roles").fetchall()}
    if "agents" not in roles:
        pytest.skip("no role agents here")
    with ep.transaction(force_rollback=True):
        ep.execute(f"GRANT ALL ON TABLE {', '.join(TABLES)} TO agents")  # what default privileges do on a real site
        ep.execute(MIGRATION)
        for table in TABLES:
            for right, expected in (("SELECT", True), ("INSERT", False), ("UPDATE", False), ("DELETE", False)):
                ok = ep.execute("SELECT has_table_privilege('agents', %s, %s) AS ok", (f"{schema}.{table}", right))
                assert ok.fetchone()["ok"] == expected, (table, right)


def test_every_table_and_column_has_a_comment(ep):
    bare = ep.execute(
        "SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
        " WHERE c.relnamespace = current_schema()::regnamespace AND c.relname = ANY(%s) AND a.attnum > 0"
        " AND NOT a.attisdropped AND (col_description(c.oid, a.attnum) IS NULL"
        " OR obj_description(c.oid, 'pg_class') IS NULL)", (list(TABLES),)).fetchall()
    assert bare == []


def test_lookup_indexes(ep):
    found = " ".join(r["indexdef"] for r in ep.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = current_schema() AND tablename = ANY(%s)",
        (list(TABLES),)).fetchall())
    for columns in ("entity_page_links USING btree (kind, key)", "entity_page_links USING btree (path, kind, key)",
                    "task_page_links USING btree (path)", "entity_pages USING btree (path)"):
        assert columns in found
