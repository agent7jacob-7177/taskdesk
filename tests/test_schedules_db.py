"""Mirror of scheduled jobs (tasks 1510/1512, SQL 025; contract docs/SCHEDULED.md): schedule_sync() is the only
writer, the full list per host and source each time."""
import json
from datetime import UTC, datetime

import psycopg
import pytest


@pytest.fixture
def sdb(db):
    db.execute("TRUNCATE agent_schedules, agent_schedule_hosts")
    return db


def sync(db, jobs, host="alpha", source="hermes", error=None):
    payload = None if jobs is None else json.dumps(jobs)
    return db.execute("SELECT schedule_sync(%s, %s, %s::jsonb, %s) AS n",
                      (host, source, payload, error)).fetchone()["n"]


def job(key, **kw):
    base = {"job_key": key, "name": f"job {key}", "schedule": "every 5m", "kind": "script"}
    base.update(kw)
    return base


def rows(db, host="alpha"):
    return {r["job_key"]: r for r in db.execute(
        "SELECT * FROM agent_schedules WHERE host = %s ORDER BY job_key", (host,)).fetchall()}


def host_row(db, host="alpha", source="hermes"):
    return db.execute("SELECT * FROM agent_schedule_hosts WHERE host = %s AND source = %s",
                      (host, source)).fetchone()


def test_sync_inserts_every_field(sdb):
    n = sync(sdb, [job("a", one_shot=True, enabled=True, state="scheduled",
                       next_run_at="2026-12-23T10:00:00-05:00", last_run_at=None, last_status="ok",
                       failure_streak=0, prompt="release task 1112 [redacted]", skills=["elf-shorts"],
                       deliver="local", timezone="America/New_York", task_ids=[1112, 1113],
                       detail={"monitor_last_changed_at": "2026-12-16T20:42:57-05:00"}),
                   job("b", kind="agent-gated")])
    assert n == 2
    a = rows(sdb)["a"]
    assert a["one_shot"] is True and a["enabled"] is True and a["state"] == "scheduled"
    assert a["skills"] == ["elf-shorts"] and a["task_ids"] == [1112, 1113]
    assert a["prompt"] == "release task 1112 [redacted]" and a["timezone"] == "America/New_York"
    assert a["next_run_at"] == datetime(2026, 12, 23, 15, 0, tzinfo=UTC)
    assert a["detail"]["monitor_last_changed_at"].startswith("2026-12-16")
    assert rows(sdb)["b"]["skills"] == [] and rows(sdb)["b"]["task_ids"] == []
    h = host_row(sdb)
    assert h["ok"] is True and h["jobs"] == 2 and h["error"] is None and h["ok_at"] is not None


def test_a_job_missing_from_the_list_is_removed_and_comes_back(sdb):
    sync(sdb, [job("a"), job("b")])
    sync(sdb, [job("a")])
    assert rows(sdb)["b"]["removed_at"] is not None
    assert rows(sdb)["a"]["removed_at"] is None
    sync(sdb, [job("a"), job("b")])
    assert rows(sdb)["b"]["removed_at"] is None


def test_hosts_and_sources_are_separate(sdb):
    sync(sdb, [job("a")], host="alpha")
    sync(sdb, [job("a")], host="gamma")
    sync(sdb, [job("a")], host="alpha", source="systemd")
    sync(sdb, [], host="alpha")  # empty list for alpha/hermes removes only that one
    all_rows = sdb.execute("SELECT host, source, removed_at IS NOT NULL AS gone FROM agent_schedules "
                           "ORDER BY host, source").fetchall()
    assert [(r["host"], r["source"], r["gone"]) for r in all_rows] == [
        ("alpha", "hermes", True), ("alpha", "systemd", False), ("gamma", "hermes", False)]


def test_scopes_keep_same_key_apart(sdb):
    sync(sdb, [job("x"), job("x", scope="inbox", name="inbox x")])
    assert sdb.execute("SELECT count(*) AS n FROM agent_schedules").fetchone()["n"] == 2


def test_unreachable_host_keeps_rows_as_last_seen(sdb):
    sync(sdb, [job("a")], host="beta")
    before = rows(sdb, "beta")["a"]
    assert sync(sdb, None, host="beta", error="ssh: connect timed out") == 0
    after = rows(sdb, "beta")["a"]
    assert after["removed_at"] is None and after["seen_at"] == before["seen_at"]
    h = host_row(sdb, "beta")
    assert h["ok"] is False and h["error"] == "ssh: connect timed out" and h["ok_at"] is not None
    sync(sdb, None, host="agent9")  # never seen before: host row only
    assert host_row(sdb, "agent9")["error"] == "no answer" and host_row(sdb, "agent9")["ok_at"] is None


def test_changed_at_follows_the_definition_not_the_run_times(sdb):
    sync(sdb, [job("a", prompt="p1", next_run_at="2026-12-17T00:00:00Z")])
    sdb.execute("UPDATE agent_schedules SET changed_at = changed_at - interval '1 hour'")
    shifted = rows(sdb)["a"]["changed_at"]
    sync(sdb, [job("a", prompt="p1", next_run_at="2026-12-17T00:05:00Z", last_status="ok")])
    assert rows(sdb)["a"]["changed_at"] == shifted
    sync(sdb, [job("a", prompt="p2")])
    assert rows(sdb)["a"]["changed_at"] > shifted


def test_invalid_payloads_raise(sdb):
    with pytest.raises(psycopg.errors.RaiseException):
        sync(sdb, [{"name": "no key"}])
    with pytest.raises(psycopg.errors.RaiseException):
        sync(sdb, [job("a")], source="cron")
    with pytest.raises(psycopg.errors.RaiseException):
        sync(sdb, {"job_key": "a"})
    with pytest.raises(psycopg.errors.RaiseException):
        sync(sdb, [job("a")], host="")
    with pytest.raises(psycopg.errors.CheckViolation):
        sync(sdb, [job("a", kind="robot")])
