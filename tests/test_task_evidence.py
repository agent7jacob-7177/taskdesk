"""044_task_evidence.sql (task 2312): the task_evidence view."""
import json

import pytest

from tests.conftest import SQL_DIR

SINCE = "2026-12-01"
NEW = "2026-12-10"   # created on or after rules_since
OLD = "2026-11-01"   # before it
REPO = "https://github.com/example/one"


def set_since(db, value):
    db.execute("INSERT INTO entity_settings (key, value) VALUES ('rules_since', %s) "
               "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (value,))


@pytest.fixture
def ev(db):
    set_since(db, SINCE)
    yield db
    db.execute("DELETE FROM entity_settings WHERE key = 'rules_since'")


def task(db, result_url=None, progress=None, *, status="done", kind="task", created=NEW):
    return db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, kind, size, worker, created_at,"
        " updated_at, progress, result_url) VALUES ('owner', 'alpha', 't', 'b', %s, %s, 'S', 'alpha', %s,"
        " '2026-12-20 12:00+00', %s::jsonb, %s) RETURNING id",
        (status, kind, created, json.dumps(progress or {}), result_url)).fetchone()["id"]


def row(db, task_id):
    return db.execute("SELECT * FROM task_evidence WHERE id = %s", (task_id,)).fetchone()


def test_columns_and_values(ev):
    r = row(ev, task(ev, f"{REPO}/pull/7"))
    assert list(r) == ["id", "project", "title", "worker", "size", "finished", "evidence", "detail", "in_scope"]
    assert (r["title"], r["worker"], r["size"], r["project"]) == ("t", "alpha", "S", None)
    assert r["finished"].isoformat().startswith("2026-12-20")
    assert r["in_scope"] is True


def test_only_finished_tasks(ev):
    for kwargs in ({"status": "queued"}, {"status": "cancelled"}, {"kind": "admin"}, {"kind": "epic"}):
        task(ev, f"{REPO}/pull/1", **kwargs)
    assert ev.execute("SELECT * FROM task_evidence").fetchall() == []


@pytest.mark.parametrize(("url", "evidence"), [
    (f"{REPO}/pull/7", "pull request"),
    (f"{REPO}/pull/7/files", "pull request"),
    (f"{REPO}/pull/new/branch", "page"),
    ("https://example.com/pull/7", "page"),
    (f"{REPO}/commit/abc123", "commit"),
    (f"{REPO}/actions/runs/42", "test run"),
    (f"{REPO}/blob/main/README.md", "page"),
    ("http://example.com/x", "page"),
    ("/srv/out/report.md", "file"),
    ("docs/report.md", "file"),
])
def test_links(ev, url, evidence):
    r = row(ev, task(ev, url))
    assert (r["evidence"], r["detail"]) == (evidence, url)


@pytest.mark.parametrize(("progress", "detail"), [({"no_url": "no code change"}, "no code change"),
                                                  ({"no_url": True}, "true")])
def test_reason(ev, progress, detail):
    r = row(ev, task(ev, "  ", progress))
    assert (r["evidence"], r["detail"]) == ("none, with reason", detail)


@pytest.mark.parametrize("progress", [{}, {"no_url": None}, {"no_url": False}, {"no_url": ""}])
def test_nothing(ev, progress):
    for url in (None, "", "   "):
        r = row(ev, task(ev, url, progress))
        assert (r["evidence"], r["detail"]) == ("unknown", None)


def test_link_wins_over_reason(ev):
    r = row(ev, task(ev, f"{REPO}/pull/7", {"no_url": "no code change"}))
    assert (r["evidence"], r["detail"]) == ("pull request", f"{REPO}/pull/7")


def test_unknown_in_scope_equals_r2(ev):
    for url in (None, "", "  ", f"{REPO}/pull/1", "a/file"):
        for progress in ({}, {"no_url": None}, {"no_url": False}, {"no_url": ""}, {"no_url": "  "},
                         {"no_url": True}, {"no_url": 0}, {"no_url": "why"}):
            for created in (OLD, SINCE + " 12:00+00", NEW):
                task(ev, url, progress, created=created)
    task(ev, status="queued")
    task(ev, kind="admin")
    # in_scope goes by creation, R2 by the finish (064): the two agree when a task finished as it was created
    ev.execute("UPDATE agent_tasks SET updated_at = created_at")
    unknown = {str(r["id"]) for r in ev.execute(
        "SELECT id FROM task_evidence WHERE evidence = 'unknown' AND in_scope")}
    r2 = {r["subject_id"] for r in ev.execute("SELECT subject_id FROM rule_violations WHERE rule = 'R2'")}
    assert unknown == r2
    assert unknown


@pytest.mark.parametrize("value", [None, "", "soon", "2026-13-45"])
def test_missing_or_malformed_setting_does_not_raise(ev, value):
    if value is None:
        ev.execute("DELETE FROM entity_settings WHERE key = 'rules_since'")
    else:
        set_since(ev, value)
    assert row(ev, task(ev))["in_scope"] is False


def test_view_on_the_example_seed(db):
    """The example seed sets no rules_since: a finished task is listed, out of scope."""
    r = row(db, task(db))
    assert (r["evidence"], r["in_scope"]) == ("unknown", False)


def test_migration_applies_twice_and_grants_readers(ev, schema):
    # In CI the schema is built before the roles exist, so run the (repeatable) migration again, then check.
    task(ev)
    for _ in range(2):
        ev.execute((SQL_DIR / "044_task_evidence.sql").read_text())
    assert len(ev.execute("SELECT * FROM task_evidence").fetchall()) == 1
    for role in ("taskdesk_app", "grafana_ro", "agents", "agent_inbox", "agent_workers"):
        if ev.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchall():
            ok = ev.execute("SELECT has_table_privilege(%s, %s, 'SELECT') AS ok",
                            (role, f"{schema}.task_evidence")).fetchone()["ok"]
            assert ok, role
