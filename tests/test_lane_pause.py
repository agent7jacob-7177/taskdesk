"""Tests for 035_lane_pause.sql: lane pause and task_requeue_infra (task 1462)."""
import psycopg
import pytest
from psycopg.rows import dict_row

CREATOR = "owner"
AGENT = "alpha"
CLAIMER = "alpha:1"


@pytest.fixture
def rdb(db):
    """Clean task and resource tables with the two example resources enabled."""
    db.execute("TRUNCATE resource_events, resource_requests, agent_heartbeats RESTART IDENTITY CASCADE")
    db.execute("UPDATE resources SET enabled = true")
    return db


@pytest.fixture
def connect(schema, test_dsn):
    opened = []

    def factory():
        conn = psycopg.connect(test_dsn, autocommit=True, row_factory=dict_row, connect_timeout=10)
        conn.execute("SET lock_timeout = '5s'")
        conn.execute("SET statement_timeout = '30s'")
        conn.execute(psycopg.sql.SQL("SET search_path TO {}").format(psycopg.sql.Identifier(schema)))
        opened.append(conn)
        return conn

    yield factory
    for conn in opened:
        conn.close()


def enqueue(db, title="t", *, agent=AGENT, priority=0, max_attempts=2, needs=None, lease_s=600):
    tid = db.execute(
        "SELECT task_enqueue(%s, %s, %s, 'brief', NULL, NULL, %s, %s, %s) AS id",
        (CREATOR, agent, title, priority, max_attempts, needs),
    ).fetchone()["id"]
    if lease_s != 600:
        db.execute("UPDATE agent_tasks SET lease_s = %s WHERE id = %s", (lease_s, tid))
    return tid


def claim(db, agent=AGENT, claimer=CLAIMER):
    return db.execute("SELECT * FROM task_claim(%s, %s)", (agent, claimer)).fetchone()


def task_row(db, task_id):
    return db.execute("SELECT * FROM agent_tasks WHERE id = %s", (task_id,)).fetchone()


def beat(db, agent=AGENT, minutes_ago=0):
    db.execute(
        "INSERT INTO agent_heartbeats (agent, component, at) "
        "VALUES (%s, 'dispatcher', now() - %s * interval '1 minute') "
        "ON CONFLICT (agent, component) DO UPDATE SET at = EXCLUDED.at",
        (agent, minutes_ago),
    )


# --- Lane pause: claims blocked when paused ------------------------------------------------------------------------


def test_paused_lane_claims_nothing(rdb):
    """A paused lane prevents task_claim from returning any task."""
    tid = enqueue(rdb, "p1", priority=10)
    # Pause the lane.
    rdb.execute(
        "INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) VALUES (%s, %s, %s, %s)",
        (AGENT, "2099-01-01T00:00:00Z", "testing", "owner"),
    )
    got = claim(rdb)
    assert got["id"] is None
    # Task stays queued.
    assert task_row(rdb, tid)["status"] == "queued"


def test_unpaused_lane_claims_again(rdb):
    """Once paused_until is in the past or NULL, claims proceed normally."""
    tid = enqueue(rdb, "unp", priority=10)
    # Pause for 1 hour.
    rdb.execute(
        "INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) VALUES (%s, %s, %s, %s)",
        (AGENT, "2099-01-01T00:00:00Z", "testing", "owner"),
    )
    assert claim(rdb)["id"] is None
    # Expire the pause.
    rdb.execute(
        "UPDATE agent_lane_pause SET paused_until = now() - interval '1 hour' WHERE agent = %s",
        (AGENT,),
    )
    got = claim(rdb)
    assert got["id"] == tid
    assert got["status"] == "claimed"


def test_expired_pause_claims_again(rdb):
    """A pause whose paused_until is in the past behaves like not paused."""
    tid = enqueue(rdb, "exp", priority=10)
    # Pause that already expired.
    rdb.execute(
        "INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) VALUES (%s, %s, %s, %s)",
        (AGENT, "2020-01-01T00:00:00Z", "old", "owner"),
    )
    got = claim(rdb)
    assert got["id"] == tid
    assert got["status"] == "claimed"


# --- task_requeue_infra: keeps attempt, releases resources --------------------------------------------------------


def test_requeue_infra_keeps_attempt(rdb):
    """task_requeue_infra returns a claimed task to queued without incrementing attempt."""
    tid = enqueue(rdb, "rq", priority=5, max_attempts=3)
    assert claim(rdb, AGENT, CLAIMER)["id"] == tid
    row = task_row(rdb, tid)
    assert row["status"] == "claimed"
    old_attempt = row["attempt"]

    # Requeue via infra helper.
    assert rdb.execute(
        "SELECT task_requeue_infra(%s, %s, %s) AS ok", (tid, CLAIMER, "infra test")
    ).fetchone()["ok"]

    row = task_row(rdb, tid)
    assert row["status"] == "queued"
    assert row["attempt"] == old_attempt  # attempt unchanged
    assert row["claimed_by"] is None
    # Task is claimable again.
    assert claim(rdb, AGENT, CLAIMER)["id"] == tid


def test_requeue_infra_clears_resources(rdb):
    """task_requeue_infra releases resource requests so the lane becomes claimable."""
    # Enqueue a task with needs, claim it.
    tid = enqueue(rdb, "rq_res", needs=["gpu:alpha"], priority=5)
    assert claim(rdb, AGENT, CLAIMER)["id"] == tid
    # Verify resource is granted.
    reqs = rdb.execute(
        "SELECT * FROM resource_requests WHERE task_id = %s", (tid,)
    ).fetchall()
    assert len(reqs) == 1
    assert reqs[0]["status"] == "granted"

    # Requeue.
    assert rdb.execute(
        "SELECT task_requeue_infra(%s, %s, %s) AS ok", (tid, CLAIMER, "test")
    ).fetchone()["ok"]

    # Resource should be released.
    reqs = rdb.execute(
        "SELECT * FROM resource_requests WHERE task_id = %s", (tid,)
    ).fetchall()
    assert len(reqs) == 1
    assert reqs[0]["status"] == "released"

    # Re-enqueue and re-claim should work (the requeued tid is still queued, so it claims first).
    # Enqueue a task WITHOUT needs so it can be claimed regardless.
    tid2 = enqueue(rdb, "rq_res2", needs=None, priority=5)
    got = claim(rdb, AGENT, CLAIMER)
    # tid is still queued and has the same priority; it claims before tid2 (lower id).
    assert got["id"] == tid
    # After claiming tid, tid2 (no needs) should also be claimable.
    assert claim(rdb, AGENT, CLAIMER)["id"] == tid2


def test_requeue_infra_wrong_actor_fails(rdb):
    """task_requeue_infra fails if the actor doesn't match claimed_by."""
    tid = enqueue(rdb, "rq_wrong", priority=5)
    assert claim(rdb, AGENT, CLAIMER)["id"] == tid
    assert rdb.execute(
        "SELECT task_requeue_infra(%s, %s, %s) AS ok", (tid, "other", "fail")
    ).fetchone()["ok"] is False
    assert task_row(rdb, tid)["status"] == "claimed"


def test_requeue_infra_nonclaimed_fails(rdb):
    """task_requeue_infra fails if the task is not claimed."""
    tid = enqueue(rdb, "rq_notclaimed", priority=5)
    assert rdb.execute(
        "SELECT task_requeue_infra(%s, %s, %s) AS ok", (tid, CLAIMER, "fail")
    ).fetchone()["ok"] is False
    assert task_row(rdb, tid)["status"] == "queued"
