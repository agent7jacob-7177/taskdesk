"""059_api_credit.sql (task 2938): the shared API credit budget: reserve before a run, book after it."""
import datetime as dt
import json
import threading

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from tests.conftest import SQL_DIR


@pytest.fixture
def connect(db, test_dsn):
    """More sessions on the schema of `db`, like other hosts."""
    schema = db.execute("SELECT current_schema() AS s").fetchone()["s"]
    opened = []

    def factory():
        opened.append(psycopg.connect(test_dsn, autocommit=True, row_factory=dict_row))
        opened[-1].execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        return opened[-1]

    yield factory
    for conn in opened:
        conn.close()


@pytest.fixture
def credit(db):
    """The budget with its cycle configured and open to its end, and no runs. It starts on the day after
    tomorrow's day: most of the cycle has passed, and a run of an hour fits in at any time of the day."""
    db.execute("TRUNCATE api_credit_runs, api_credit_closed")
    day = (dt.datetime.now(dt.UTC) + dt.timedelta(days=2)).day
    db.execute(
        "UPDATE api_credit_config SET cycle_day = %s, limit_usd = 95, "
        "open_until = (SELECT cycle_end::timestamp AT TIME ZONE 'UTC' "
        "FROM api_credit_cycle(%s, (now() AT TIME ZONE 'UTC')::date))",
        (day, day),
    )
    return db


def status(db):
    return db.execute("SELECT api_credit_status() AS s").fetchone()["s"]


def reserve(db, amount=5, ttl=3600):
    sql = "SELECT api_credit_reserve('me', 'alpha', 7, %s::numeric, %s) AS r"
    return db.execute(sql, (amount, ttl)).fetchone()["r"]


def book(db, run, cost):
    return db.execute("SELECT api_credit_book(%s, %s::numeric) AS ok", (run, cost)).fetchone()["ok"]


def row(db, run):
    return db.execute("SELECT * FROM api_credit_runs WHERE id = %s", (run,)).fetchone()


def test_off_until_the_cycle_day_is_set(db):
    db.execute("TRUNCATE api_credit_runs, api_credit_closed")
    db.execute("UPDATE api_credit_config SET cycle_day = NULL")
    assert status(db) == {"configured": False}
    assert reserve(db) == {"id": None, "why": "the billing cycle start day is not set"}


def test_the_limit_defaults_to_95(db):
    col = db.execute("SELECT column_default FROM information_schema.columns WHERE table_schema = current_schema() "
                     "AND table_name = 'api_credit_config' AND column_name = 'limit_usd'").fetchone()
    assert col["column_default"] == "95"


@pytest.mark.parametrize("day,on,start,end", [
    (15, "2027-01-14", "2026-12-15", "2027-01-15"), (15, "2027-01-15", "2027-01-15", "2027-02-15"),
    (31, "2027-02-27", "2027-01-31", "2027-02-28"), (31, "2027-02-28", "2027-02-28", "2027-03-31"),
    (1, "2026-12-31", "2026-12-01", "2027-01-01")])
def test_cycle(db, day, on, start, end):
    got = db.execute("SELECT * FROM api_credit_cycle(%s, %s::date)", (day, on)).fetchone()
    assert (str(got["cycle_start"]), str(got["cycle_end"])) == (start, end)


def test_reservations_and_costs_count_and_the_limit_holds(credit):
    first = reserve(credit, 60)["id"]
    assert status(credit)["used_usd"] == 60
    refused = reserve(credit, 36)
    assert refused["id"] is None and refused["why"].startswith("budget: 60 of 95")
    assert book(credit, first, 1.5) is True
    assert status(credit)["used_usd"] == 1.5
    assert reserve(credit, 93.5)["id"]                     # exactly the limit is allowed
    assert reserve(credit, 0.01)["id"] is None


def test_an_unknown_cost_books_the_upper_limit_and_a_booking_is_final(credit):
    run = reserve(credit, 5)["id"]
    assert book(credit, run, None) is True
    assert (row(credit, run)["cost_usd"], row(credit, run)["booked_by"]) == (5, "unknown")
    assert book(credit, run, 1) is False and row(credit, run)["cost_usd"] == 5


def test_a_dead_reservation_is_booked_at_its_upper_limit(credit):
    run = reserve(credit, 5)["id"]
    credit.execute("UPDATE api_credit_runs SET expires_at = now() - interval '1 second' WHERE id = %s", (run,))
    assert status(credit)["used_usd"] == 5                 # it counts before anybody books it
    other = reserve(credit, 5)["id"]
    assert (row(credit, run)["cost_usd"], row(credit, run)["booked_by"]) == (5, "timeout")
    assert row(credit, other)["cost_usd"] is None
    assert book(credit, run, None) is False
    assert book(credit, run, 2) is True and row(credit, run)["cost_usd"] == 2     # the real cost, late


def test_costs_of_an_earlier_cycle_do_not_count(credit):
    run = reserve(credit, 90)["id"]
    credit.execute("UPDATE api_credit_runs SET cycle_start = cycle_start - 40 WHERE id = %s", (run,))
    assert status(credit)["used_usd"] == 0 and reserve(credit, 90)["id"]


def test_close_lasts_for_its_cycle_only(credit):
    run = reserve(credit)["id"]
    assert credit.execute("SELECT api_credit_close(%s, 'used up') AS ok", (run,)).fetchone()["ok"] is True
    assert status(credit)["closed"] is True
    assert reserve(credit) == {"id": None, "why": "the credit is used up for this cycle"}
    credit.execute("UPDATE api_credit_closed SET cycle_start = cycle_start - 40")
    assert status(credit)["closed"] is False and reserve(credit)["id"]


def test_behind_means_less_used_than_an_even_pace(credit):
    assert status(credit)["behind"] is True                # nearly the whole cycle gone, nothing used
    credit.execute("UPDATE api_credit_config SET cycle_day = %s", (dt.datetime.now(dt.UTC).day,))
    reserve(credit, 50)                                    # first day of the cycle, more than half used
    assert status(credit)["behind"] is False


@pytest.mark.parametrize("amount,cost", [(0, None), (-1, None), ("NaN", None), ("Infinity", None), (5, -1),
                                         (5, "NaN"), (5, "Infinity")])
def test_only_real_amounts(credit, amount, cost):
    with pytest.raises(psycopg.errors.RaiseException):
        if cost is None:
            reserve(credit, amount)
        else:
            book(credit, reserve(credit, amount)["id"], cost)


def test_hosts_that_ask_at_the_same_moment_cannot_pass_the_limit(credit, connect):
    hosts = [connect() for _ in range(8)]
    start = threading.Barrier(len(hosts))
    got = []

    def ask(conn):
        start.wait()
        got.append(reserve(conn, 20)["id"])

    threads = [threading.Thread(target=ask, args=(c,)) for c in hosts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len([x for x in got if x]) == 4 and status(credit)["used_usd"] == 80


def test_a_second_reserve_waits_for_the_first_to_commit(credit, connect):
    first, second = connect(), connect()
    second.execute("SET lock_timeout = '300ms'")
    with first.transaction():
        assert reserve(first, 90)["id"]
        with pytest.raises(psycopg.errors.LockNotAvailable):
            reserve(second, 90)
    assert reserve(second, 90)["id"] is None


def test_applying_twice_keeps_the_settings(credit):
    credit.execute("UPDATE api_credit_config SET limit_usd = 12")
    credit.execute((SQL_DIR / "059_api_credit.sql").read_text())
    credit.execute((SQL_DIR / "061_api_credit_open_until.sql").read_text())
    assert status(credit)["limit_usd"] == 12
    assert json.dumps(status(credit))


def test_the_group_agents_may_only_read_the_tables(credit):
    """Also where default privileges gave every right on a new table (as 058 found)."""
    if not credit.execute("SELECT 1 FROM pg_roles WHERE rolname = 'agents'").fetchone():
        pytest.skip("no role agents in this database")
    tables = ("api_credit_config", "api_credit_runs", "api_credit_closed")
    credit.execute("GRANT ALL ON api_credit_config, api_credit_runs, api_credit_closed TO agents")
    credit.execute((SQL_DIR / "059_api_credit.sql").read_text())
    credit.execute((SQL_DIR / "061_api_credit_open_until.sql").read_text())
    for table in tables:
        may = {p: credit.execute("SELECT has_table_privilege('agents', %s, %s) AS ok", (table, p)).fetchone()["ok"]
               for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")}
        assert may == {"SELECT": True, "INSERT": False, "UPDATE": False, "DELETE": False, "TRUNCATE": False}


def test_closed_while_open_until_is_null(credit):
    credit.execute("UPDATE api_credit_config SET open_until = NULL")
    s = status(credit)
    assert s["closed"] is True
    assert s["open_until"] is None
    assert reserve(credit) == {"id": None, "why": "the credit is not open"}


def test_run_before_open_until_allowed_and_past_refused(credit):
    credit.execute("UPDATE api_credit_config SET open_until = now() + interval '10 minutes'")
    assert reserve(credit, ttl=60)["id"]
    refused = reserve(credit, ttl=3600)
    assert refused["id"] is None
    assert refused["why"].startswith("the run could go on after the credit closes at ")
    assert refused["why"].endswith(" UTC")


def test_closed_after_open_until(credit):
    credit.execute("UPDATE api_credit_config SET open_until = now() - interval '1 second'")
    assert status(credit)["closed"] is True
    refused = reserve(credit, ttl=60)
    assert refused["id"] is None
    assert refused["why"].startswith("the run could go on after the credit closes at ")


def test_api_credit_set_validation(credit):
    with pytest.raises(psycopg.errors.RaiseException):
        credit.execute("SELECT api_credit_set('me', %s::jsonb)", (json.dumps({"limit_usd": 96}),))
    with pytest.raises(psycopg.errors.RaiseException):
        credit.execute("SELECT api_credit_set('me', %s::jsonb)", (json.dumps({"unknown_key": 1}),))
    past_end = credit.execute(
        "SELECT (cycle_end::timestamp AT TIME ZONE 'UTC') + interval '1 second' AS ts "
        "FROM api_credit_cycle((SELECT cycle_day FROM api_credit_config), (now() AT TIME ZONE 'UTC')::date)"
    ).fetchone()["ts"]
    with pytest.raises(psycopg.errors.RaiseException):
        credit.execute("SELECT api_credit_set('me', %s::jsonb)", (json.dumps({"open_until": past_end.isoformat()}),))


def test_api_credit_set_partial_keeps_the_rest(credit):
    before = status(credit)
    after = credit.execute(
        "SELECT api_credit_set('tester', %s::jsonb) AS s",
        (json.dumps({"limit_usd": 42}),),
    ).fetchone()["s"]
    assert after["limit_usd"] == 42
    assert after["open_until"] == before["open_until"]
    assert after["cycle_start"] == before["cycle_start"]
    row_cfg = credit.execute("SELECT updated_at, updated_by FROM api_credit_config").fetchone()
    assert row_cfg["updated_at"] is not None
    assert row_cfg["updated_by"] == "tester"


def test_applying_061_twice_keeps_values(credit):
    credit.execute("SELECT api_credit_set('tester', %s::jsonb)", (json.dumps({"limit_usd": 12}),))
    before = status(credit)
    credit.execute((SQL_DIR / "061_api_credit_open_until.sql").read_text())
    assert status(credit) == before


def credit_set(db, **values):
    return db.execute("SELECT api_credit_set('tester', %s::jsonb) AS s", (json.dumps(values),)).fetchone()["s"]


def test_api_credit_set_null_closes_and_switches_off(credit):
    assert credit_set(credit, open_until=None)["closed"] is True
    assert reserve(credit) == {"id": None, "why": "the credit is not open"}
    assert credit_set(credit, cycle_day=None) == {"configured": False}


def test_api_credit_set_opens_up_to_the_end_of_the_cycle(credit):
    credit_set(credit, open_until=None)
    end = dt.datetime.fromtimestamp(status(credit)["cycle_end"], dt.UTC)
    s = credit_set(credit, open_until=end.isoformat())
    assert s["closed"] is False and s["open_until"] == s["cycle_end"]
    assert reserve(credit)["id"]


def test_a_new_cycle_day_must_fit_the_stored_open_until(credit):
    """With tomorrow as the start day the cycle ends before the stored time: refused, and nothing changes."""
    before = status(credit)
    tomorrow = (dt.datetime.now(dt.UTC) + dt.timedelta(days=1)).day
    with pytest.raises(psycopg.errors.RaiseException, match="past the end of the current cycle"):
        credit_set(credit, cycle_day=tomorrow)
    assert status(credit)["cycle_end"] == before["cycle_end"]
    assert credit_set(credit, cycle_day=tomorrow, open_until=None)["cycle_end"] < before["cycle_end"]


def test_used_up_is_said_only_for_a_used_up_cycle(credit):
    run = reserve(credit)["id"]
    credit.execute("SELECT api_credit_close(%s, 'used up')", (run,))
    credit_set(credit, open_until=None)
    assert reserve(credit)["why"] == "the credit is used up for this cycle"
    credit.execute("TRUNCATE api_credit_closed")
    assert reserve(credit)["why"] == "the credit is not open"


def test_only_the_group_agents_may_change_the_settings(credit):
    roles = {r["rolname"] for r in credit.execute(
        "SELECT rolname FROM pg_roles WHERE rolname IN ('agents', 'agent_workers')")}
    if len(roles) < 2:
        pytest.skip("no roles agents and agent_workers in this database")
    # the roles may be newer than this schema, and default privileges may have given the right away
    credit.execute("GRANT EXECUTE ON FUNCTION api_credit_set(text, jsonb) TO agent_workers, PUBLIC")
    credit.execute((SQL_DIR / "061_api_credit_open_until.sql").read_text())
    may = {r: credit.execute("SELECT has_function_privilege(%s, 'api_credit_set(text, jsonb)', 'EXECUTE') AS ok",
                             (r,)).fetchone()["ok"] for r in roles}
    assert may == {"agents": True, "agent_workers": False}
