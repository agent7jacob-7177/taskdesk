"""048_lane_pause.sql (task 2415): lane_pause, lane_resume, task_claim on a paused lane and task_requeue_infra."""
import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.conftest import SQL_DIR

MIGRATION = SQL_DIR / "048_lane_pause.sql"


@pytest.fixture
def q(db):
    """Empty queue, pause and resource tables, the example resources enabled."""
    db.execute("TRUNCATE agent_lane_pause, resource_events, resource_requests RESTART IDENTITY CASCADE")
    db.execute("UPDATE resources SET enabled = true")
    return db


def enqueue(db, agent="alpha", needs=None, max_attempts=2, size="S"):
    return db.execute("SELECT task_enqueue('owner', %s, 't', 'b', NULL, NULL, 0, %s, %s, %s) AS id",
                      (agent, max_attempts, needs, size)).fetchone()["id"]


def claim(db, agent="alpha", claimer="alpha:1"):
    return db.execute("SELECT id FROM task_claim(%s, %s)", (agent, claimer)).fetchone()["id"]


def row(db, tid):
    return db.execute("SELECT * FROM agent_tasks WHERE id = %s", (tid,)).fetchone()


def pause(db, agent="alpha", until=None, reason="maintenance"):
    """until: an interval from now, or None for a pause without an end."""
    db.execute("SELECT lane_pause(%s, 'owner', now() + %s::interval, %s)", (agent, until, reason))


def resume(db, agent="alpha"):
    return db.execute("SELECT lane_resume(%s, 'owner') AS ok", (agent,)).fetchone()["ok"]


def requeue(db, tid, actor="alpha:1"):
    return db.execute("SELECT task_requeue_infra(%s, %s, 'disk full') AS ok", (tid, actor)).fetchone()["ok"]


def test_paused_lane_claims_nothing_and_another_lane_still_claims(q):
    mine, other = enqueue(q), enqueue(q, "beta")
    pause(q, until="1 hour")
    assert claim(q) is None
    assert row(q, mine)["status"] == "queued"
    assert claim(q, "beta", "beta:1") == other


def test_expired_pause_claims_again(q):
    tid = enqueue(q)
    pause(q, until="-1 second")
    assert claim(q) == tid


def test_pause_without_an_end_lasts_until_resumed(q):
    tid = enqueue(q)
    pause(q)
    assert q.execute("SELECT paused_until FROM agent_lane_pause").fetchone()["paused_until"] is None
    assert claim(q) is None
    assert resume(q) is True
    assert claim(q) == tid


def test_a_new_pause_replaces_the_old_one(q):
    pause(q, reason="first")
    pause(q, until="1 hour", reason="second")
    rows = q.execute("SELECT reason, actor, paused_until IS NOT NULL AS ends FROM agent_lane_pause").fetchall()
    assert rows == [{"reason": "second", "actor": "owner", "ends": True}]


def test_resume_of_a_lane_that_is_not_paused(q):
    assert resume(q) is False
    pause(q, until="-1 second")
    assert resume(q) is False


@pytest.mark.parametrize("call", [pause, resume])
def test_unknown_agent_is_an_error(q, call):
    with pytest.raises(psycopg.errors.RaiseException, match="unknown agent nobody"):
        call(q, "nobody")


def test_running_task_keeps_going_on_a_paused_lane(q):
    tid = enqueue(q)
    assert claim(q) == tid
    pause(q)
    assert q.execute("SELECT task_heartbeat(%s, 'alpha:1', NULL) AS ok", (tid,)).fetchone()["ok"] is True


def test_xl_row_is_still_never_claimed(q):
    xl = enqueue(q, size="XL")
    assert claim(q) is None
    assert row(q, xl)["status"] == "queued"


@pytest.mark.parametrize("running", [False, True])
def test_requeue_gives_the_attempt_back_and_keeps_progress(q, running):
    tid = enqueue(q, max_attempts=1)
    assert claim(q) == tid
    progress = {"lane_reason": "why", "note": "half done"}
    q.execute("SELECT task_heartbeat(%s, 'alpha:1', %s)", (tid, Jsonb(progress)))
    if running:
        q.execute("UPDATE agent_tasks SET status = 'running' WHERE id = %s", (tid,))
    assert requeue(q, tid) is True
    t = row(q, tid)
    assert (t["status"], t["attempt"], t["progress"]) == ("queued", 0, progress)
    assert (t["claimed_by"], t["lease_until"], t["started_at"], t["heartbeat_at"]) == (None, None, None, None)
    event = q.execute("SELECT actor, detail FROM agent_task_events WHERE task_id = %s AND kind = 'requeued'",
                      (tid,)).fetchone()
    assert event == {"actor": "alpha:1", "detail": "infrastructure fault: disk full"}
    assert claim(q) == tid
    assert row(q, tid)["attempt"] == 1


def test_requeue_releases_resources_and_notifies_the_lane(q):
    tid = enqueue(q, needs=["gpu:alpha"])
    assert claim(q) == tid
    q.execute("LISTEN agent_tasks_alpha")
    assert requeue(q, tid) is True
    notes = list(q.notifies(timeout=5, stop_after=1))
    assert [n.payload for n in notes] == [str(tid)]
    states = q.execute("SELECT status FROM resource_requests WHERE task_id = %s", (tid,)).fetchall()
    assert [r["status"] for r in states] == ["released"]


def test_requeue_is_refused_for_a_non_claimer_and_an_unclaimed_row(q):
    tid = enqueue(q)
    assert requeue(q, tid) is False
    assert claim(q) == tid
    assert requeue(q, tid, "alpha:2") is False
    t = row(q, tid)
    assert (t["status"], t["attempt"], t["claimed_by"]) == ("claimed", 1, "alpha:1")


def test_migration_applies_twice(q):
    pause(q)
    q.execute(MIGRATION.read_text())
    q.execute(MIGRATION.read_text())
    assert q.execute("SELECT count(*) AS n FROM agent_lane_pause").fetchone()["n"] == 1
    assert claim(q) is None
    resume(q)


def test_public_may_not_execute(q):
    rows = q.execute(
        "SELECT p.proname FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a "
        "WHERE p.pronamespace = current_schema()::regnamespace AND a.grantee = 0 "
        "AND p.proname IN ('lane_pause', 'lane_resume', 'task_claim', 'task_requeue_infra')").fetchall()
    assert rows == []


def test_both_dispatcher_groups_may_pause_and_requeue(q):
    for role in ("agents", "agent_workers"):  # roles may be absent on this cluster (tests never create roles)
        if not q.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            continue
        for fn in ("lane_pause(text, text, timestamptz, text)", "lane_resume(text, text)",
                   "task_requeue_infra(bigint, text, text)"):
            assert q.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE') AS ok", (role, fn)).fetchone()["ok"], fn
