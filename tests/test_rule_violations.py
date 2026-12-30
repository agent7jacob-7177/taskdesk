"""039_rule_violations.sql (task 2154): the rule_violations view, one failing and one passing case per rule R1 to R7."""
import json

import pytest

from tests.conftest import SQL_DIR

SINCE = "2026-12-01"
NEW = "2026-12-10"   # created on or after rules_since
OLD = "2026-11-01"   # before it
CLAUDE = "Claude Code Sonnet"
LOCAL = "local Qwen on alpha"


@pytest.fixture
def rv(db):
    db.execute((SQL_DIR / "066_rule_reviews.sql").read_text())  # older migrations' tests replace the view
    db.execute((SQL_DIR / "068_repeat_review_title.sql").read_text())
    db.execute("INSERT INTO entity_settings (key, value) VALUES ('rules_since', %s) "
               "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (SINCE,))
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('p1', 'P1')")
    db.execute("INSERT INTO agent_project_repos (project, repo) VALUES ('p1', 'example/one')")
    db.execute("INSERT INTO agent_project_sponsors (project, person) VALUES ('p1', 'owner')")
    return db


def task(db, *, status="done", kind="task", size="S", worker=LOCAL, assignee="alpha", created=NEW,
         progress=None, result_url="https://example.com/pr/1", parent=None, started=None, title="t"):
    return db.execute(
        "INSERT INTO agent_tasks (created_by, assignee, title, brief, status, kind, size, worker, created_at, project,"
        " progress, result_url, parent_id, started_at) VALUES ('owner', %s, %s, 'b', %s, %s, %s, %s, %s, 'p1',"
        " %s::jsonb, %s, %s, %s) RETURNING id",
        (assignee, title, status, kind, size, worker, created, json.dumps(progress or {}), result_url, parent,
         started)).fetchone()["id"]


def hits(db, rule, subject_id=None):
    rows = db.execute("SELECT * FROM rule_violations WHERE rule = %s ORDER BY subject_id", (rule,)).fetchall()
    return [r for r in rows if subject_id is None or r["subject_id"] == str(subject_id)]


def test_view_columns(rv):
    task(rv, worker=CLAUDE)
    cols = list(rv.execute("SELECT * FROM rule_violations").fetchone())
    assert cols == ["rule", "subject_type", "subject_id", "project", "title", "detail", "since"]


# --- R1 --------------------------------------------------------------------------------------------------------------

def test_r1_claude_without_reason_fails(rv):
    t = task(rv, worker=CLAUDE)
    assert [r["subject_id"] for r in hits(rv, "R1")] == [str(t)]


@pytest.mark.parametrize("progress", [{"lane_reason": "size M"}, {"lane_reason": "size L"},
                                      {"lane_reason": "quota available"}, {"escalated_from": 12}])
def test_r1_reason_passes(rv, progress):
    task(rv, worker=CLAUDE, progress=progress)
    assert hits(rv, "R1") == []


def test_r1_blank_reason_still_fails(rv):
    task(rv, worker=CLAUDE, progress={"lane_reason": "  "})
    assert len(hits(rv, "R1")) == 1


def test_r1_local_worker_passes_and_old_task_is_not_counted(rv):
    task(rv, worker=LOCAL)
    task(rv, worker=CLAUDE, created=OLD)
    assert hits(rv, "R1") == []


def test_r1_several_labels_one_claude_fails(rv):
    task(rv, worker=f"{LOCAL}, {CLAUDE}")
    assert len(hits(rv, "R1")) == 1


def test_r1_claude_is_decided_by_the_registry(rv):
    """A new label is Claude once its lane is in the claude pool: no name in the view."""
    rv.execute("INSERT INTO entity_workers (label, chart_group, fin_lane) VALUES ('zeta', 'Z', %s)", (CLAUDE,))
    task(rv, worker="zeta")
    assert len(hits(rv, "R1")) == 1
    rv.execute("UPDATE entity_workers SET fin_lane = 'Local Qwen' WHERE label = 'zeta'")
    assert hits(rv, "R1") == []


def test_r1_without_rules_since_reports_nothing(rv):
    task(rv, worker=CLAUDE)
    rv.execute("DELETE FROM entity_settings WHERE key = 'rules_since'")
    assert hits(rv, "R1") == []


def test_r1_ignores_other_kinds_and_open_rows(rv):
    task(rv, worker=CLAUDE, kind="admin")
    task(rv, worker=CLAUDE, status="running")
    assert hits(rv, "R1") == []


# --- R2 --------------------------------------------------------------------------------------------------------------

def test_r2_done_without_url_fails(rv):
    t = task(rv, result_url=None)
    assert [r["subject_id"] for r in hits(rv, "R2")] == [str(t)]


@pytest.mark.parametrize("kwargs", [{"result_url": "https://example.com/x"},
                                    {"result_url": None, "progress": {"no_url": "no code change"}},
                                    {"result_url": None, "progress": {"no_url": True}},
                                    ])
def test_r2_passes(rv, kwargs):
    task(rv, **kwargs)
    assert hits(rv, "R2") == []


def test_r2_no_url_false_or_empty_still_fails(rv):
    task(rv, result_url=None, progress={"no_url": False})
    task(rv, result_url="", progress={"no_url": ""})
    assert len(hits(rv, "R2")) == 2


# --- R3 --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["task", "admin"])
def test_r3_open_without_size_fails(rv, kind):
    t = task(rv, status="queued", kind=kind, size=None, worker=None)
    assert [r["subject_id"] for r in hits(rv, "R3")] == [str(t)]


@pytest.mark.parametrize("kwargs", [{"status": "queued", "size": "S"},
                                    {"status": "queued", "kind": "epic", "size": None},
                                    {"status": "queued", "kind": "gate", "size": None},
                                    {"status": "done", "size": None}, {"status": "cancelled", "size": None}])
def test_r3_passes(rv, kwargs):
    task(rv, worker=None, **kwargs)
    assert hits(rv, "R3") == []


# --- R4 / R5 ---------------------------------------------------------------------------------------------------------

def test_r4_active_project_without_repo_fails(rv):
    rv.execute("INSERT INTO agent_projects (key, name) VALUES ('p2', 'P2')")
    assert [r["subject_id"] for r in hits(rv, "R4")] == ["p2"]
    assert hits(rv, "R4")[0]["subject_type"] == "project"


def test_r4_passes_with_repo_or_when_not_active(rv):
    rv.execute("INSERT INTO agent_projects (key, name, status) VALUES ('p2', 'P2', 'paused')")
    rv.execute("INSERT INTO agent_projects (key, name, status) VALUES ('p3', 'P3', 'done')")
    assert hits(rv, "R4") == []


def test_r5_active_project_without_sponsor_fails(rv):
    rv.execute("INSERT INTO agent_projects (key, name) VALUES ('p2', 'P2')")
    assert [r["subject_id"] for r in hits(rv, "R5")] == ["p2"]


def test_r5_passes_with_sponsor_or_when_not_active(rv):
    rv.execute("INSERT INTO agent_projects (key, name, status) VALUES ('p2', 'P2', 'paused')")
    assert hits(rv, "R5") == []


# --- R6 --------------------------------------------------------------------------------------------------------------

def test_r6_unregistered_assignee_fails(rv):
    t = task(rv, status="queued", assignee="gate", worker=None)
    assert [r["subject_id"] for r in hits(rv, "R6")] == [str(t)]


@pytest.mark.parametrize("assignee", ["alpha", "alpha-main", "owner"])
def test_r6_registered_assignee_passes(rv, assignee):
    task(rv, status="queued", assignee=assignee, worker=None)
    assert hits(rv, "R6") == []


def test_r6_unregistered_worker_fails(rv):
    t = task(rv, worker="mystery bot")
    r = hits(rv, "R6")
    assert [x["subject_id"] for x in r] == [str(t)] and "mystery bot" in r[0]["detail"]


@pytest.mark.parametrize("worker", [LOCAL, "alpha", "owner", None, "", "  ", f"{LOCAL}; {CLAUDE}", f"{LOCAL}, "])
def test_r6_registered_or_empty_worker_passes(rv, worker):
    task(rv, worker=worker)
    assert hits(rv, "R6") == []


def test_r6_one_bad_label_among_several_fails(rv):
    task(rv, worker=f"{LOCAL}, mystery bot")
    assert len(hits(rv, "R6")) == 1


def test_r6_old_done_rows_and_cancelled_rows_are_not_counted(rv):
    task(rv, assignee="gate", created=OLD)
    task(rv, assignee="gate", status="cancelled")
    assert hits(rv, "R6") == []


def test_r6_old_open_rows_count(rv):
    task(rv, assignee="gate", status="queued", created=OLD, worker=None)
    assert len(hits(rv, "R6")) == 1


# --- R7 --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs", [{"status": "done"}, {"status": "running"}, {"status": "queued", "started": NEW},
                                    {"status": "queued"}])
def test_r7_xl_fails(rv, kwargs):
    t = task(rv, size="XL", worker=None, **kwargs)
    assert [r["subject_id"] for r in hits(rv, "R7")] == [str(t)]


def test_r7_open_xl_with_children_passes(rv):
    t = task(rv, size="XL", status="queued", worker=None)
    task(rv, size="S", status="queued", parent=t, worker=None)
    assert hits(rv, "R7") == []


def test_r7_split_xl_closed_after_its_parts_passes(rv):
    t = task(rv, size="XL", status="done", started=NEW, worker=None)
    task(rv, size="S", status="done", parent=t, worker=None)
    assert hits(rv, "R7") == []


def test_r7_started_xl_fails_even_with_children(rv):
    t = task(rv, size="XL", status="running", worker=None)
    task(rv, size="S", status="queued", parent=t, worker=None)
    assert len(hits(rv, "R7")) == 1


@pytest.mark.parametrize("kwargs", [{"size": "L", "status": "running"},
                                    {"size": "XL", "kind": "epic", "status": "queued"},
                                    {"size": "XL", "status": "cancelled"}])
def test_r7_passes(rv, kwargs):
    task(rv, worker=None, **kwargs)
    assert hits(rv, "R7") == []


def test_clean_data_has_no_violations(rv):
    task(rv, worker=LOCAL)
    task(rv, status="queued", worker=None)
    assert rv.execute("SELECT count(*) AS n FROM rule_violations").fetchone()["n"] == 0


def test_the_view_does_not_block_dropping_unrelated_columns(rv):
    rows = rv.execute("SELECT DISTINCT a.attname FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid "
                      "JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid "
                      "WHERE r.ev_class = 'rule_violations'::regclass "
                      "AND d.refobjid = 'agent_tasks'::regclass").fetchall()
    assert not {r["attname"] for r in rows} & {"needs", "brief", "labels", "workdir"}
