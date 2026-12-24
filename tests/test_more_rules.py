"""046_more_rules.sql (task 2313): task_pull_requests and the rules R8 to R10 of rule_violations."""
import json

import pytest

from tests.conftest import SQL_DIR
from tests.test_rule_violations import NEW, OLD, hits, rv, task  # noqa: F401  (rv is a fixture)

MIGRATION = SQL_DIR / "046_more_rules.sql"
PR = "https://github.com/example/one/pull/1"


def pr(db, state, url=PR):
    db.execute("INSERT INTO task_pull_requests (url, state) VALUES (%s, %s) "
               "ON CONFLICT (url) DO UPDATE SET state = EXCLUDED.state", (url, state))


@pytest.fixture(autouse=True)
def _leave_no_rows(db):
    """The db fixture keeps entity_settings and task_pull_requests: later files expect the seed's state."""
    yield
    db.execute("DELETE FROM entity_settings WHERE key = 'rules_since'")
    db.execute("TRUNCATE task_pull_requests")


@pytest.fixture
def prs(rv):  # noqa: F811
    return rv


def aged(db, age, *, beat=None, **kwargs):
    """A task whose updated_at (and heartbeat_at) lie that long before now."""
    t = task(db, **kwargs)
    db.execute("UPDATE agent_tasks SET updated_at = now() - %s::interval, heartbeat_at = now() - %s::interval "
               "WHERE id = %s", (age, beat, t))
    return t


def ids(db, rule):
    return [r["subject_id"] for r in hits(db, rule)]


# --- R8 --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("state, detail", [("OPEN", "pull request is open"),
                                           ("CLOSED", "pull request was closed without merging")])
def test_r8_unmerged_pull_request_fails(prs, state, detail):
    pr(prs, state)
    t = aged(prs, "25 hours", result_url=f"  {PR} ")
    assert [(r["subject_id"], r["subject_type"], r["detail"]) for r in hits(prs, "R8")] == [(str(t), "task", detail)]


@pytest.mark.parametrize("state, age, kwargs", [
    ("MERGED", "25 hours", {}),
    ("OPEN", "23 hours 59 minutes", {}),
    ("OPEN", "25 hours", {"created": OLD}),
    ("OPEN", "25 hours", {"kind": "admin"}),
    ("OPEN", "25 hours", {"status": "running"}),
])
def test_r8_passes(prs, state, age, kwargs):
    pr(prs, state)
    aged(prs, age, result_url=PR, **kwargs)
    assert hits(prs, "R8") == []


@pytest.mark.parametrize("url", [PR + "0", None, ""])
def test_r8_unknown_url_passes(prs, url):
    pr(prs, "OPEN")
    aged(prs, "25 hours", result_url=url)
    assert hits(prs, "R8") == []


@pytest.mark.parametrize("reason, excused", [("waits for the release", True), (True, True), (None, False),
                                             (False, False), ("", False), ("  ", False)])
def test_r8_not_merged_reason(prs, reason, excused):
    pr(prs, "OPEN")
    t = aged(prs, "25 hours", result_url=PR, progress={"not_merged": reason})
    assert ids(prs, "R8") == ([] if excused else [str(t)])


def test_state_is_checked(prs):
    with pytest.raises(Exception, match="state_check"):
        pr(prs, "DRAFT")


# --- R9 --------------------------------------------------------------------------------------------------------------

def release(db, labels=("app-release",), **kwargs):
    t = task(db, **kwargs)
    db.execute("UPDATE agent_tasks SET labels = %s::text[] WHERE id = %s", (list(labels), t))
    return t


@pytest.mark.parametrize("kind", ["task", "admin"])
def test_r9_release_without_regression_fails(rv, kind):  # noqa: F811
    t = release(rv, labels=("x", "app-release"), kind=kind)
    assert ids(rv, "R9") == [str(t)]


@pytest.mark.parametrize("value, excused", [("https://example.com/actions/runs/1", True), (None, False),
                                            (False, False), ("", False)])
def test_r9_regression(rv, value, excused):  # noqa: F811
    t = release(rv, progress={"regression": value})
    assert ids(rv, "R9") == ([] if excused else [str(t)])


@pytest.mark.parametrize("kwargs", [{"labels": ()}, {"labels": ("app-release-notes",)}, {"kind": "epic"},
                                    {"status": "running"}, {"created": OLD}])
def test_r9_passes(rv, kwargs):  # noqa: F811
    release(rv, **kwargs)
    assert hits(rv, "R9") == []


# --- R10 -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status, age, beat, days", [
    ("running", "25 hours", None, 1), ("claimed", "49 hours", "25 hours", 1), ("running", "49 hours", "50 hours", 2),
    ("failed", "73 hours", None, 3), ("blocked", "97 hours", "1 hour", 4),
])
def test_r10_fails(rv, status, age, beat, days):  # noqa: F811
    t = aged(rv, age, beat=beat, status=status, created=OLD)  # open work: no rules_since
    rows = hits(rv, "R10")
    what = ("no update, heartbeat or comment" if status in ("running", "claimed")
            else "no update or comment")
    assert [(r["subject_id"], r["detail"]) for r in rows] == [(str(t), f"{status}, {what} for {days} day(s)")]


@pytest.mark.parametrize("status, age, beat, kind", [
    ("running", "23 hours 59 minutes", None, "task"), ("claimed", "49 hours", "23 hours 59 minutes", "task"),
    ("running", "1 hour", "49 hours", "task"), ("failed", "71 hours 59 minutes", None, "task"),
    ("blocked", "71 hours 59 minutes", None, "task"), ("queued", "30 days", None, "task"),
    ("hold", "30 days", None, "task"), ("done", "30 days", None, "task"), ("cancelled", "30 days", None, "task"),
    ("running", "30 days", None, "admin"), ("blocked", "30 days", None, "epic"),
])
def test_r10_passes(rv, status, age, beat, kind):  # noqa: F811
    aged(rv, age, beat=beat, status=status, kind=kind)
    assert hits(rv, "R10") == []


@pytest.mark.parametrize("status, age, comments, listed", [
    ("running", "9 days", ["8 days", "23 hours"], False), ("running", "9 days", ["25 hours"], True),
    ("failed", "9 days", ["71 hours"], False), ("blocked", "9 days", ["73 hours"], True),
])
def test_r10_counts_a_comment_as_a_change(rv, status, age, comments, listed):  # noqa: F811
    t = aged(rv, age, status=status)
    other = aged(rv, "1 hour", status="running")
    for c in comments:
        rv.execute("INSERT INTO agent_notes (task_id, body, created_by, created_at) "
                   "VALUES (%s, 'still going', 'alpha', now() - %s::interval)", (t, c))
    rv.execute("INSERT INTO agent_notes (task_id, body, created_by) VALUES (%s, 'another task', 'alpha')", (other,))
    assert ids(rv, "R10") == ([str(t)] if listed else [])


def test_r10_needs_no_rules_since(rv):  # noqa: F811
    aged(rv, "25 hours", status="running")
    rv.execute("DELETE FROM entity_settings WHERE key = 'rules_since'")
    assert len(hits(rv, "R10")) == 1


# --- NULLs, applying twice, grants -----------------------------------------------------------------------------------

def test_null_labels_and_progress(prs):
    """Both columns are NOT NULL here; a database where they are not must get the same answers."""
    pr(prs, "OPEN")
    with prs.transaction(force_rollback=True):
        prs.execute("ALTER TABLE agent_tasks ALTER labels DROP NOT NULL, ALTER progress DROP NOT NULL")
        unlabelled = aged(prs, "25 hours", result_url=PR)
        labelled = release(prs, result_url=None)
        prs.execute("UPDATE agent_tasks SET progress = NULL")
        prs.execute("UPDATE agent_tasks SET labels = NULL WHERE id = %s", (unlabelled,))
        assert ids(prs, "R8") == [str(unlabelled)]
        assert ids(prs, "R9") == [str(labelled)]


def test_progress_json_null(rv):  # noqa: F811
    t = release(rv)
    rv.execute("UPDATE agent_tasks SET progress = %s::jsonb WHERE id = %s", (json.dumps(None), t))
    assert ids(rv, "R9") == [str(t)]


def test_apply_twice(prs):
    pr(prs, "OPEN")
    aged(prs, "25 hours", result_url=PR)
    before = prs.execute("SELECT * FROM rule_violations ORDER BY rule, subject_id").fetchall()
    for _ in range(2):
        prs.execute(MIGRATION.read_text())
    assert prs.execute("SELECT * FROM rule_violations ORDER BY rule, subject_id").fetchall() == before
    assert len(hits(prs, "R8")) == 1


def test_applies_without_the_roles(db):
    """Role names that do not exist are skipped: run the migration with every name replaced by an unknown one."""
    text = MIGRATION.read_text()
    for role in ("agents", "agent_workers", "taskdesk_app", "grafana_ro", "agent_inbox"):
        text = text.replace(f"'{role}'", f"'no_such_{role}'")
    text = text.replace("TO agents;", "TO no_such_agents;")
    db.execute(text)


def test_grants(db, schema):
    # In CI the schema is built before the roles exist, so run the (repeatable) migration again, then check.
    db.execute(MIGRATION.read_text())

    def may(role, table, privilege):
        return db.execute("SELECT has_table_privilege(%s, %s, %s) AS ok",
                          (role, f"{schema}.{table}", privilege)).fetchone()["ok"]

    for role in ("taskdesk_app", "grafana_ro", "agents", "agent_inbox", "agent_workers"):
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchall():
            continue
        assert may(role, "task_pull_requests", "SELECT"), role
        assert may(role, "rule_violations", "SELECT"), role
        for privilege in ("INSERT", "UPDATE", "DELETE"):
            assert may(role, "task_pull_requests", privilege) == (role == "agents"), (role, privilege)
