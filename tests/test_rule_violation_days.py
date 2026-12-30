"""065_rule_violation_days.sql (task 3148): the daily record of rule violations."""
# ruff: noqa: S608  (the only text put into the SQL is the constant TODAY)
import pytest

from tests.conftest import SQL_DIR
from tests.test_rule_violations import CLAUDE, rv, task  # noqa: F401  (rv is a fixture)

MIGRATION = SQL_DIR / "065_rule_violation_days.sql"
TODAY = "(now() AT TIME ZONE 'America/New_York')::date"
READERS = ("agents", "agent_workers", "taskdesk_app", "grafana_ro", "agent_inbox")


@pytest.fixture
def days(rv):  # noqa: F811
    rv.execute(MIGRATION.read_text())
    rv.execute("TRUNCATE rule_violation_days, rule_violation_runs")
    return rv


def snapshot(db):
    return db.execute("SELECT rule_violations_snapshot() AS n").fetchone()["n"]


def recorded(db):
    return db.execute(f"SELECT rule, subject_id, project, detail FROM rule_violation_days WHERE day = {TODAY} "
                      "ORDER BY rule, subject_id").fetchall()


def history(db, ago, rule):
    r = db.execute(f"SELECT open, new, gone FROM rule_violation_history WHERE day = {TODAY} - %s AND rule = %s",
                   (ago, rule)).fetchone()
    return r and (r["open"], r["new"], r["gone"])


def past(db, ago, *subjects, rule="R3"):
    db.execute(f"INSERT INTO rule_violation_runs (day) VALUES ({TODAY} - %s) ON CONFLICT DO NOTHING", (ago,))
    for s in subjects:
        db.execute(f"INSERT INTO rule_violation_days VALUES ({TODAY} - %s, %s, 'task', %s, 'p1', 'd')",
                   (ago, rule, str(s)))


def test_snapshot_writes_todays_rows(days):
    t = task(days, worker=CLAUDE)
    assert snapshot(days) == 1
    [row] = recorded(days)
    assert (row["rule"], row["subject_id"], row["project"]) == ("R1", str(t), "p1")
    assert "Claude worker" in row["detail"]


def test_second_run_adds_and_removes_nothing(days):
    first = task(days, status="queued", size=None)
    assert snapshot(days) == 1
    days.execute("UPDATE agent_tasks SET size = 'S' WHERE id = %s", (first,))
    second = task(days, status="queued", size=None)
    assert snapshot(days) == 1
    assert snapshot(days) == 0
    assert [r["subject_id"] for r in recorded(days)] == sorted([str(first), str(second)])


def test_one_row_per_subject_and_rule(days):
    task(days, status="queued", assignee="nobody", worker="ghost")
    assert snapshot(days) == 1
    [row] = recorded(days)
    assert row["detail"] == "assignee nobody is not registered; worker ghost is not registered"


def test_day_is_the_new_york_date(days):
    # one of these two zones always has another date than New York
    for zone in ("Pacific/Kiritimati", "Etc/GMT+12"):
        if days.execute(f"SELECT (now() AT TIME ZONE %s)::date <> {TODAY} AS x", (zone,)).fetchone()["x"]:
            break
    days.execute("SELECT set_config('TimeZone', %s, false)", (zone,))
    task(days, status="queued", size=None)
    snapshot(days)
    assert len(recorded(days)) == 1


def test_clean_run_is_recorded(days):
    assert snapshot(days) == 0
    assert history(days, 0, "R3") == (0, None, None)
    assert history(days, 1, "R3") is None
    n = days.execute("SELECT count(*) AS n FROM rule_violation_history").fetchone()["n"]
    assert n == 10


def test_history_compares_with_the_recorded_day_before(days):
    past(days, 9, 1, 2)
    past(days, 4, 2, 3, 4)  # days 8 to 5 had no run
    past(days, 1)           # a clean run
    assert history(days, 9, "R3") == (2, None, None)
    assert history(days, 4, "R3") == (3, 2, 1)
    assert history(days, 1, "R3") == (0, 0, 3)
    assert history(days, 5, "R3") is None


def test_history_counts_each_rule_alone(days):
    past(days, 2, 1)
    past(days, 1, 1, rule="R2")
    assert history(days, 1, "R2") == (1, 1, 0)
    assert history(days, 1, "R3") == (0, 0, 1)


def test_apply_twice(days):
    past(days, 1, 1)
    days.execute(MIGRATION.read_text())
    assert history(days, 1, "R3") == (1, None, None)


def test_grants(days, schema):
    days.execute(f"GRANT ALL ON rule_violation_days TO {READERS[0]}")  # as default privileges might
    days.execute(MIGRATION.read_text())

    def may(role, name, privilege):
        return days.execute("SELECT has_table_privilege(%s, %s, %s) AS ok",
                            (role, f"{schema}.{name}", privilege)).fetchone()["ok"]

    for role in READERS:
        for name in ("rule_violation_days", "rule_violation_runs", "rule_violation_history"):
            assert may(role, name, "SELECT"), (role, name)
        for privilege in ("INSERT", "UPDATE", "DELETE"):
            assert not may(role, "rule_violation_days", privilege), (role, privilege)
        ok = days.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE') AS ok",
                          (role, f"{schema}.rule_violations_snapshot()")).fetchone()["ok"]
        assert ok == (role == "agents"), role


def test_agents_can_run_it_without_write_rights(days, schema):
    days.execute(f"GRANT USAGE ON SCHEMA {schema} TO agents")
    task(days, status="queued", size=None)
    days.execute("SET ROLE agents")
    try:
        assert snapshot(days) == 1
    finally:
        days.execute("RESET ROLE")
