"""Tests for 033_rl_claim_needs.sql: claim/finish/reap/cancel/hold resource leases (task 1442)."""
import threading
import time

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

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
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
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


def task_reqs(db, task_id):
    return db.execute(
        "SELECT * FROM resource_requests WHERE task_id = %s ORDER BY resource, id", (task_id,)
    ).fetchall()


def beat(db, agent=AGENT, minutes_ago=0):
    db.execute(
        "INSERT INTO agent_heartbeats (agent, component, at) "
        "VALUES (%s, 'dispatcher', now() - %s * interval '1 minute') "
        "ON CONFLICT (agent, component) DO UPDATE SET at = EXCLUDED.at",
        (agent, minutes_ago),
    )


# --- Regression: tasks without needs behave identically -----------------------------------------------------------


def test_tasks_without_needs_unchanged(rdb, connect):
    high = enqueue(rdb, "high", priority=5)
    low = enqueue(rdb, "low", priority=0)
    c1, c2 = connect(), connect()

    with c1.transaction():
        got = claim(c1, AGENT, "alpha:1")
        assert got["id"] == high and got["status"] == "claimed"
        assert task_reqs(rdb, high) == []
        # Concurrent claim skips the locked task and claims the next one.
        got2 = claim(c2, AGENT, "alpha:2")
        assert got2["id"] == low and got2["status"] == "claimed"

    assert rdb.execute(
        "SELECT task_heartbeat(%s, 'alpha:1', %s) AS ok", (high, Jsonb({"state": "working"}))
    ).fetchone()["ok"]
    assert rdb.execute("SELECT task_finish(%s, 'alpha', 'done', 'ok', NULL, NULL) AS ok", (high,)).fetchone()["ok"]
    assert task_row(rdb, high)["status"] == "done"

    rdb.execute("UPDATE agent_tasks SET lease_until = now() - interval '5 seconds' WHERE id = %s", (low,))
    assert rdb.execute("SELECT task_reap() AS n").fetchone()["n"] == 1
    assert task_row(rdb, low)["status"] == "queued"
    assert rdb.execute("SELECT task_cancel(%s, 'owner') AS ok", (low,)).fetchone()["ok"]
    assert task_row(rdb, low)["status"] == "cancelled"
    assert rdb.execute("SELECT count(*) AS n FROM resource_requests").fetchone()["n"] == 0


# --- Claim + grant in same transaction, heartbeat renewal, lost grant detection -----------------------------------


def test_claim_grants_needs_and_heartbeat_renews_them(rdb):
    tid = enqueue(rdb, "gpu job", needs=["gpu:alpha"], lease_s=120)
    got = claim(rdb)
    assert got["id"] == tid and got["status"] == "claimed"

    reqs = task_reqs(rdb, tid)
    assert len(reqs) == 1
    assert reqs[0]["resource"] == "gpu:alpha"
    assert reqs[0]["status"] == "granted"
    assert reqs[0]["ttl_s"] == 120

    # Push renewed_at back, then verify task_heartbeat extends it.
    req_id = reqs[0]["id"]
    rdb.execute("UPDATE resource_requests SET renewed_at = now() - interval '1 minute' WHERE id = %s", (req_id,))
    old_renewed = rdb.execute("SELECT renewed_at FROM resource_requests WHERE id = %s", (req_id,)).fetchone()[
        "renewed_at"
    ]
    assert rdb.execute(
        "SELECT task_heartbeat(%s, %s, %s) AS ok", (tid, CLAIMER, Jsonb({"state": "working"}))
    ).fetchone()["ok"]
    new_renewed = rdb.execute("SELECT renewed_at FROM resource_requests WHERE id = %s", (req_id,)).fetchone()[
        "renewed_at"
    ]
    assert new_renewed > old_renewed

    # Taking the resource away causes task_heartbeat to return false so the dispatcher stops.
    rdb.execute("SELECT * FROM res_take('gpu:alpha', 'owner', 'urgent', 'owner', 'steal')")
    assert (
        rdb.execute("SELECT task_heartbeat(%s, %s, %s) AS ok", (tid, CLAIMER, Jsonb({"state": "working"}))).fetchone()[
            "ok"
        ]
        is False
    )


# --- Plan section 4: racing claims, {A,B} vs {B,A}, busy skip -----------------------------------------------------


def test_two_connections_racing_claim_same_resource_exactly_one_wins(rdb, connect):
    t1 = enqueue(rdb, "t1", agent="alpha", needs=["gpu:alpha"])
    t2 = enqueue(rdb, "t2", agent="beta", needs=["gpu:alpha"])
    barrier = threading.Barrier(2)
    results = {}

    def worker(agent_name):
        conn = connect()
        barrier.wait()
        results[agent_name] = claim(conn, agent_name, f"{agent_name}:1")

    threads = [threading.Thread(target=worker, args=(a,)) for a in ("alpha", "beta")]
    [th.start() for th in threads]
    [th.join() for th in threads]

    claimed = [r for r in results.values() if r["id"] is not None]
    assert len(claimed) == 1
    winner = claimed[0]["id"]
    loser = t2 if winner == t1 else t1
    assert task_reqs(rdb, winner)[0]["status"] == "granted"
    assert task_row(rdb, loser)["status"] == "queued"
    loser_reqs = task_reqs(rdb, loser)
    assert len(loser_reqs) == 1 and loser_reqs[0]["status"] == "waiting"


def test_two_tasks_needing_ab_and_ba_no_deadlock_all_or_nothing(rdb, connect):
    for _ in range(5):
        rdb.execute(
            "TRUNCATE resource_events, resource_requests, agent_task_events, agent_tasks RESTART IDENTITY CASCADE"
        )
        t1 = enqueue(rdb, "ab", agent="alpha", needs=["gpu:alpha", "emulator:beta"])
        t2 = enqueue(rdb, "ba", agent="beta", needs=["emulator:beta", "gpu:alpha"])
        barrier = threading.Barrier(2)
        results = {}
        errors = []

        def worker(agent_name, b=barrier, res=results, errs=errors):
            conn = connect()
            b.wait()
            try:
                res[agent_name] = claim(conn, agent_name, f"{agent_name}:1")
            except Exception as exc:  # pragma: no cover
                errs.append(exc)

        threads = [threading.Thread(target=worker, args=(a,)) for a in ("alpha", "beta")]
        [th.start() for th in threads]
        [th.join() for th in threads]
        assert errors == []

        claimed = [r for r in results.values() if r["id"] is not None]
        assert len(claimed) == 1
        winner = claimed[0]["id"]
        loser = t2 if winner == t1 else t1
        assert [r["status"] for r in task_reqs(rdb, winner)] == ["granted", "granted"]
        loser_reqs = task_reqs(rdb, loser)
        # Loser holds zero grants (all-or-nothing), and stays queued with waiting rows.
        assert all(r["status"] == "waiting" for r in loser_reqs)
        assert len(loser_reqs) == 2


def test_busy_resource_creates_idempotent_waiter_and_skips_to_next_task(rdb):
    # Hold gpu:alpha via a running task on beta.
    holder = enqueue(rdb, "holder", agent="beta", needs=["gpu:alpha"])
    assert claim(rdb, "beta", "beta:1")["id"] == holder

    busy1 = enqueue(rdb, "busy1", priority=10, needs=["gpu:alpha"])
    busy2 = enqueue(rdb, "busy2", priority=5, needs=["gpu:alpha"])
    other_res = enqueue(rdb, "other", priority=2, needs=["emulator:beta"])
    plain = enqueue(rdb, "plain", priority=0, needs=None)

    # First claim skips busy1 and busy2 (giving each 1 waiting row) and claims other_res.
    assert claim(rdb)["id"] == other_res
    assert [(r["resource"], r["status"]) for r in task_reqs(rdb, busy1)] == [("gpu:alpha", "waiting")]
    assert [(r["resource"], r["status"]) for r in task_reqs(rdb, busy2)] == [("gpu:alpha", "waiting")]

    # Second claim skips busy1 and busy2 without duplicating waiting rows and claims plain.
    assert claim(rdb)["id"] == plain
    assert len(task_reqs(rdb, busy1)) == 1
    assert len(task_reqs(rdb, busy2)) == 1

    # Third claim sees nothing claimable and still leaves exactly 1 waiting row per task.
    assert claim(rdb)["id"] is None
    assert len(task_reqs(rdb, busy1)) == 1
    assert len(task_reqs(rdb, busy2)) == 1


# --- Finish / reap / crashed / cancel / hold release --------------------------------------------------------------


def test_finish_reap_cancel_and_hold_release_requests(rdb):
    # 1. task_finish('done') releases and lets next waiter claim.
    t1 = enqueue(rdb, "t1", priority=5, needs=["gpu:alpha"])
    t2 = enqueue(rdb, "t2", priority=1, needs=["gpu:alpha"])
    assert claim(rdb)["id"] == t1
    assert claim(rdb)["id"] is None
    assert rdb.execute("SELECT task_finish(%s, 'alpha', 'done', 'ok', NULL, NULL) AS ok", (t1,)).fetchone()["ok"]
    assert task_reqs(rdb, t1)[0]["status"] == "released"
    assert claim(rdb)["id"] == t2

    # 2. task_reap() releases expired tasks (including multiple tasks with overlapping needs).
    assert rdb.execute("SELECT task_finish(%s, 'alpha', 'done', 'ok', NULL, NULL) AS ok", (t2,)).fetchone()["ok"]
    t2b = enqueue(rdb, "t2b", max_attempts=1, needs=["gpu:alpha"])
    t3 = enqueue(rdb, "t3", agent="beta", max_attempts=1, needs=["emulator:beta"])
    assert claim(rdb)["id"] == t2b
    assert claim(rdb, "beta", "beta:1")["id"] == t3
    rdb.execute("UPDATE agent_tasks SET lease_until = now() - interval '5 seconds' WHERE id IN (%s, %s)", (t2b, t3))
    assert rdb.execute("SELECT task_reap() AS n").fetchone()["n"] == 2
    assert task_reqs(rdb, t2b)[0]["status"] == "released"
    assert task_reqs(rdb, t3)[0]["status"] == "released"
    assert task_row(rdb, t2b)["status"] == "failed"
    assert task_row(rdb, t3)["status"] == "failed"

    # 3. task_cancel on queued task cancels waiting request.
    holder = enqueue(rdb, "holder", agent="beta", needs=["gpu:alpha"])
    assert claim(rdb, "beta", "beta:1")["id"] == holder
    queued_waiter = enqueue(rdb, "qw", needs=["gpu:alpha"])
    assert claim(rdb)["id"] is None
    assert task_reqs(rdb, queued_waiter)[0]["status"] == "waiting"
    assert rdb.execute("SELECT task_cancel(%s, 'owner') AS ok", (queued_waiter,)).fetchone()["ok"]
    assert task_reqs(rdb, queued_waiter)[0]["status"] == "cancelled"

    # 4. task_hold on queued task cancels waiting request; task_release + claim re-requests it.
    held_waiter = enqueue(rdb, "hw", needs=["gpu:alpha"])
    assert claim(rdb)["id"] is None
    assert task_reqs(rdb, held_waiter)[0]["status"] == "waiting"
    assert rdb.execute("SELECT task_hold(%s, 'owner') AS ok", (held_waiter,)).fetchone()["ok"]
    assert task_reqs(rdb, held_waiter)[0]["status"] == "cancelled"
    assert rdb.execute("SELECT task_release(%s, 'owner') AS ok", (held_waiter,)).fetchone()["ok"]
    assert claim(rdb)["id"] is None
    reqs = task_reqs(rdb, held_waiter)
    assert [r["status"] for r in reqs] == ["cancelled", "waiting"]


# --- Lab finding (a): running cancel / block keeps grants until res_release_stopped -----------------------------


def test_lab_a_running_cancel_and_blocked_keep_grants_until_stopped_or_reaped(rdb):
    # Case 1: cancel of running task keeps grant until res_release_stopped(task_id, claimer).
    t1 = enqueue(rdb, "running-cancel", needs=["gpu:alpha"])
    waiter = enqueue(rdb, "waiter", needs=["gpu:alpha"])
    assert claim(rdb, AGENT, "host:1")["id"] == t1
    assert rdb.execute("SELECT task_start(%s, 'host:1') AS ok", (t1,)).fetchone()["ok"]
    assert claim(rdb, AGENT, "host:2")["id"] is None  # waiter queued

    assert rdb.execute("SELECT task_cancel(%s, 'owner') AS ok", (t1,)).fetchone()["ok"]
    assert task_row(rdb, t1)["status"] == "cancelled"
    # Grant must NOT be released while old process may still run!
    assert task_reqs(rdb, t1)[0]["status"] == "granted"
    assert claim(rdb, AGENT, "host:2")["id"] is None

    # Wrong claimer cannot release it.
    assert rdb.execute("SELECT res_release_stopped(%s, 'host:other') AS n", (t1,)).fetchone()["n"] == 0
    assert task_reqs(rdb, t1)[0]["status"] == "granted"

    # Correct claimer confirms worker stopped -> grant released -> waiter can now be claimed.
    assert rdb.execute("SELECT res_release_stopped(%s, 'host:1') AS n", (t1,)).fetchone()["n"] == 1
    assert task_reqs(rdb, t1)[0]["status"] == "released"
    assert claim(rdb, AGENT, "host:2")["id"] == waiter

    # Finish waiter so gpu:alpha is free for Case 2.
    assert rdb.execute("SELECT task_finish(%s, 'alpha', 'done', 'ok', NULL, NULL) AS ok", (waiter,)).fetchone()["ok"]

    # Case 2: task_finish(..., 'blocked', ...) keeps grant until res_release_stopped.
    t2 = enqueue(rdb, "running-block", needs=["gpu:alpha"])
    waiter2 = enqueue(rdb, "waiter2", needs=["gpu:alpha"])
    assert claim(rdb, AGENT, "host:1")["id"] == t2
    assert rdb.execute("SELECT task_start(%s, 'host:1') AS ok", (t2,)).fetchone()["ok"]
    assert rdb.execute(
        "SELECT task_finish(%s, 'alpha', 'blocked', NULL, NULL, 'need input') AS ok", (t2,)
    ).fetchone()["ok"]
    assert task_row(rdb, t2)["status"] == "blocked"
    assert task_reqs(rdb, t2)[0]["status"] == "granted"
    assert claim(rdb, AGENT, "host:2")["id"] is None
    assert rdb.execute("SELECT res_release_stopped(%s, 'host:1') AS n", (t2,)).fetchone()["n"] == 1
    assert task_reqs(rdb, t2)[0]["status"] == "released"
    assert claim(rdb, AGENT, "host:2")["id"] == waiter2

    # Case 3: dead dispatcher after cancel -> lease expires -> res_reap releases grant.
    assert rdb.execute("SELECT task_cancel(%s, 'owner') AS ok", (waiter2,)).fetchone()["ok"]
    assert task_reqs(rdb, waiter2)[0]["status"] == "granted"
    # Active task cannot have res_release_stopped called while queued/running.
    rdb.execute(
        "UPDATE resource_requests SET renewed_at = now() - interval '20 minutes' WHERE task_id = %s", (waiter2,)
    )
    assert rdb.execute("SELECT res_reap() AS n").fetchone()["n"] == 1
    assert task_reqs(rdb, waiter2)[0]["status"] == "expired"

    # Case 4: res_release_stopped refuses while task is still running.
    t3 = enqueue(rdb, "still-running", needs=["gpu:alpha"])
    assert claim(rdb, AGENT, "host:1")["id"] == t3
    assert rdb.execute("SELECT res_release_stopped(%s, 'host:1') AS n", (t3,)).fetchone()["n"] == 0
    assert task_reqs(rdb, t3)[0]["status"] == "granted"


# --- Lab finding (b): res_reap locks only changed rows; SKIP LOCKED behavior -------------------------------------


def test_lab_b_reap_only_locks_changed_rows_and_claim_does_not_block(rdb, connect):
    # Hold gpu:alpha, queue stale on gamma, then release holder without heartbeat on gamma.
    active = enqueue(rdb, "active", agent="beta", needs=["emulator:beta"])
    assert claim(rdb, "beta", "beta:1")["id"] == active
    h_gpu = enqueue(rdb, "h_gpu", agent="beta", needs=["gpu:alpha"])
    assert claim(rdb, "beta", "beta:2")["id"] == h_gpu
    enqueue(rdb, "stale", agent="gamma", needs=["gpu:alpha"])
    assert claim(rdb, "gamma", "gamma:1")["id"] is None
    assert rdb.execute("SELECT task_finish(%s, 'beta', 'done', 'ok', NULL, NULL) AS ok", (h_gpu,)).fetchone()["ok"]
    # Now gpu:alpha is free with only a stale (no-heartbeat) waiter; emulator:beta is held & healthy.
    ready = enqueue(rdb, "ready", agent="alpha", priority=5, needs=["gpu:alpha"])

    c1, c2 = connect(), connect()
    with c1.transaction():
        # res_reap sees nothing to change -> locks neither gpu:alpha nor emulator:beta.
        assert c1.execute("SELECT res_reap() AS n").fetchone()["n"] == 0
        # Live res_renew on active grant also does not lock emulator:beta.
        active_req = rdb.execute(
            "SELECT id, token FROM resource_requests WHERE task_id = %s AND status = 'granted'", (active,)
        ).fetchone()
        renewed = c1.execute("SELECT * FROM res_renew(%s, %s)", (active_req["id"], active_req["token"])).fetchone()
        assert renewed["status"] == "granted"
        # Concurrent task_claim on c2 succeeds immediately without waiting or skipping ready!
        t0 = time.monotonic()
        got = claim(c2, "alpha", "alpha:1")
        assert time.monotonic() - t0 < 1.0
        assert got["id"] == ready

    # Also: if another transaction DOES hold a lock on gpu:alpha, task_claim uses SKIP LOCKED so it
    # never blocks on lock_timeout; it moves on to the next task, and claims gpu_task once unlocked.
    rdb.execute(
        "TRUNCATE resource_events, resource_requests, agent_task_events, agent_tasks RESTART IDENTITY CASCADE"
    )
    gpu_task = enqueue(rdb, "gpu", priority=10, needs=["gpu:alpha"])
    emu_task = enqueue(rdb, "emu", priority=1, needs=["emulator:beta"])
    with c1.transaction():
        c1.execute("SELECT 1 FROM resources WHERE key = 'gpu:alpha' FOR NO KEY UPDATE")
        t0 = time.monotonic()
        got = claim(c2, "alpha", "alpha:1")
        assert time.monotonic() - t0 < 1.0
        assert got["id"] == emu_task
    # Lock released without granting gpu:alpha -> next claim picks up gpu_task.
    assert claim(c2, "alpha", "alpha:1")["id"] == gpu_task


# --- Lab finding (c): multi-resource waiter stays visible while single-resource task runs ------------------------


def test_lab_c_multi_resource_waiter_stays_visible_while_single_resource_runs(rdb):
    h_gpu = enqueue(rdb, "hold-gpu", agent="beta", needs=["gpu:alpha"])
    assert claim(rdb, "beta", "beta:1")["id"] == h_gpu

    both = enqueue(rdb, "needs-both", priority=5, needs=["gpu:alpha", "emulator:beta"])
    emu_only = enqueue(rdb, "emu-only", priority=0, needs=["emulator:beta"])

    # Needs-both cannot get gpu:alpha, so it gets waiting rows on BOTH and is skipped; emu_only claims emulator:beta.
    assert claim(rdb)["id"] == emu_only
    reqs = task_reqs(rdb, both)
    assert [(r["resource"], r["status"]) for r in reqs] == [("emulator:beta", "waiting"), ("gpu:alpha", "waiting")]
    assert all(r["requested_at"] is not None for r in reqs)
    q_rows = rdb.execute(
        "SELECT resource, task_id FROM resource_queue WHERE task_id = %s ORDER BY resource", (both,)
    ).fetchall()
    assert [(r["resource"], r["task_id"]) for r in q_rows] == [("emulator:beta", both), ("gpu:alpha", both)]


# --- Better waiter & Phase-1 open questions -----------------------------------------------------------------------


def test_better_waiter_not_jumped_and_open_questions(rdb):
    # Open question (3): bare re-request resets ttl_s to 900.
    r1 = rdb.execute(
        "SELECT * FROM res_request('gpu:alpha', 'alpha', 'manual', 'why', NULL, 0, false, 120)"
    ).fetchone()
    r1_again = rdb.execute("SELECT * FROM res_request('gpu:alpha', 'alpha', 'manual')").fetchone()
    assert r1_again["id"] == r1["id"]
    assert rdb.execute("SELECT ttl_s FROM resource_requests WHERE id = %s", (r1["id"],)).fetchone()["ttl_s"] == 900

    # Open question (4): res_release on a lapsed-but-unreaped grant returns 'released', not 'expired'.
    rdb.execute("UPDATE resource_requests SET renewed_at = now() - interval '1 hour' WHERE id = %s", (r1["id"],))
    assert rdb.execute("SELECT res_release(%s, %s, 'done') AS s", (r1["id"], r1["token"])).fetchone()["s"] == "released"

    # Better waiter: an awake higher-priority waiter on beta is not jumped by a lower-priority task on alpha.
    beat(rdb, "beta")
    h = enqueue(rdb, "h", agent="gamma", needs=["gpu:alpha"])
    assert claim(rdb, "gamma", "gamma:1")["id"] == h
    hi_beta = enqueue(rdb, "hi-beta", agent="beta", priority=8, needs=["gpu:alpha"])
    assert claim(rdb, "beta", "beta:1")["id"] is None  # creates waiting row for hi_beta
    # Simulate holder freed without settling (e.g. direct end or stale->awake transition)
    # so the resource is free while hi_beta is awake; alpha p0 must not steal it.
    rdb.execute("UPDATE resource_requests SET status = 'released', ended_at = now() WHERE task_id = %s", (h,))
    lo_alpha = enqueue(rdb, "lo-alpha", agent="alpha", priority=0, needs=["gpu:alpha"])
    assert claim(rdb, "alpha", "alpha:1")["id"] is None
    assert claim(rdb, "beta", "beta:1")["id"] == hi_beta
    assert task_row(rdb, lo_alpha)["status"] == "queued"


def test_res_renew_task_renews_grants_reports_yield_and_checks_actor(rdb):
    with pytest.raises(psycopg.errors.RaiseException):
        rdb.execute("SELECT * FROM res_renew_task(1, '')")

    t1 = enqueue(rdb, "multi", agent=AGENT, needs=["gpu:alpha", "emulator:beta"], lease_s=120)
    assert claim(rdb)["id"] == t1
    assert rdb.execute("SELECT task_start(%s, %s) AS ok", (t1, CLAIMER)).fetchone()["ok"]

    # Wrong claimer gets nothing and does not renew.
    rdb.execute("UPDATE resource_requests SET renewed_at = now() - interval '1 minute' WHERE task_id = %s", (t1,))
    old_times = [r["renewed_at"] for r in task_reqs(rdb, t1)]
    assert rdb.execute("SELECT * FROM res_renew_task(%s, 'other:1')", (t1,)).fetchall() == []
    assert [r["renewed_at"] for r in task_reqs(rdb, t1)] == old_times

    # Right claimer renews all granted requests and sees yield_requested = false.
    rows = rdb.execute("SELECT * FROM res_renew_task(%s, %s)", (t1, CLAIMER)).fetchall()
    assert [(r["resource"], r["status"], r["yield_requested"]) for r in rows] == [
        ("emulator:beta", "granted", False),
        ("gpu:alpha", "granted", False),
    ]
    assert all(r["renewed_at"] > old for r, old in zip(task_reqs(rdb, t1), old_times, strict=True))

    # A yield request on one resource is returned by res_renew_task without preempting.
    rdb.execute(
        "UPDATE resource_requests SET yield_requested_at = now() WHERE task_id = %s AND resource = 'gpu:alpha'",
        (t1,),
    )
    rows = rdb.execute("SELECT * FROM res_renew_task(%s, %s)", (t1, CLAIMER)).fetchall()
    assert [(r["resource"], r["status"], r["yield_requested"]) for r in rows] == [
        ("emulator:beta", "granted", False),
        ("gpu:alpha", "granted", True),
    ]

    # agent_workers role has EXECUTE on res_renew_task.
    if rdb.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') AS ok").fetchone()["ok"]:
        assert rdb.execute(
            "SELECT has_function_privilege('agent_workers', 'res_renew_task(bigint, text)', 'EXECUTE') AS ok"
        ).fetchone()["ok"]

