"""055_rl_dead_pid.sql (task 1634): pid_start, res_host_requests, res_release_dead, resource_events index."""

from conftest import SQL_DIR

MIGRATION_055 = SQL_DIR / "055_rl_dead_pid.sql"


def test_schema_and_rerunnable(db):
    idx = {
        r["indexname"]
        for r in db.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()"
        ).fetchall()
    }
    assert "resource_events_request_id_idx" in idx

    col = db.execute(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'resource_requests' AND column_name = 'pid_start'"
    ).fetchone()
    assert col and col["data_type"] == "text"

    # Safe to re-run
    db.execute(MIGRATION_055.read_text())


def test_res_release_dead_and_settle(db):
    db.execute("INSERT INTO resources (key, kind) VALUES ('chrome:t1', 'chrome') ON CONFLICT DO NOTHING")
    g = db.execute(
        "SELECT * FROM res_request('chrome:t1', 'agent-a', 'alice', 'work', NULL, 0, false, 900, 'host-a', 1234, '999')"
    ).fetchone()
    assert g["status"] == "granted"

    w = db.execute(
        "SELECT * FROM res_request('chrome:t1', 'agent-b', 'bob', 'next', NULL, 0, false, 900, 'host-b', 5678, '888')"
    ).fetchone()
    assert w["status"] == "waiting"

    rows_a = db.execute("SELECT * FROM res_host_requests('host-a')").fetchall()
    assert len(rows_a) == 1
    assert rows_a[0]["id"] == g["id"]
    assert rows_a[0]["pid"] == 1234
    assert rows_a[0]["pid_start"] == "999"

    # Mismatched host or pid does not end the request
    assert db.execute("SELECT res_release_dead(%s, 'host-b', 1234) AS ok", (g["id"],)).fetchone()["ok"] is False
    assert db.execute("SELECT res_release_dead(%s, 'host-a', 9999) AS ok", (g["id"],)).fetchone()["ok"] is False
    st = db.execute("SELECT status FROM resource_requests WHERE id = %s", (g["id"],)).fetchone()["status"]
    assert st == "granted"

    # Matching host and pid expires it and settles the next waiter
    assert db.execute("SELECT res_release_dead(%s, 'host-a', 1234) AS ok", (g["id"],)).fetchone()["ok"] is True
    old = db.execute("SELECT status, end_reason FROM resource_requests WHERE id = %s", (g["id"],)).fetchone()
    assert old["status"] == "expired"
    assert old["end_reason"] == "holder pid gone"

    nxt = db.execute("SELECT status FROM resource_requests WHERE id = %s", (w["id"],)).fetchone()
    assert nxt["status"] == "granted"

    ev = db.execute(
        "SELECT event, detail FROM resource_events WHERE request_id = %s AND event = 'expire'", (g["id"],)
    ).fetchone()
    assert ev and ev["detail"]["reason"] == "holder pid gone"

    # Subsequent call on already-ended request returns false
    assert db.execute("SELECT res_release_dead(%s, 'host-a', 1234) AS ok", (g["id"],)).fetchone()["ok"] is False
