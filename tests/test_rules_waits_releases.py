"""064_rules_waits_releases.sql (task 3145): rule_violations sees waits, outcomes and releases."""
import pytest

from tests.conftest import SQL_DIR
from tests.test_more_rules import PR, aged, ids, pr, release
from tests.test_rule_violations import CLAUDE, OLD, hits, rv, task  # noqa: F401  (rv is a fixture)

MIGRATION = (SQL_DIR / "064_rules_waits_releases.sql").read_text()
V2 = "2026-12-05"
APP = "https://apps.apple.com/us/app/example/id1"
SENT = "Submitted to App Review ... manual release"


@pytest.fixture(autouse=True)
def current(db):
    db.execute(MIGRATION)  # tests of older migrations put their views back
    yield
    db.execute("DELETE FROM entity_settings WHERE key IN ('rules_since', 'rules_v2_since')")
    db.execute("TRUNCATE task_pull_requests")


def v2(db, value=V2):
    db.execute("INSERT INTO entity_settings (key, value) VALUES ('rules_v2_since', %s) "
               "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (value,))


def done_at(db, tid, at):
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 'owner', 'done', %s)", (tid, at))


def put(db, tid, assignment, *values):
    db.execute(f"UPDATE agent_tasks SET {assignment} WHERE id = %s", (*values, tid))  # noqa: S608


def wait(db, tid, ahead):
    put(db, tid, "waiting_for = 'store review', recheck_at = now() + %s::interval", ahead)


def test_applies_twice(db):
    db.execute(MIGRATION)


# --- finish time (R2, R8) --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("rule, url", [("R2", None), ("R8", PR)])
def test_counts_tasks_finished_since_rules_since(rv, rule, url):  # noqa: F811
    pr(rv, "OPEN")
    late = aged(rv, "25 hours", created=OLD, result_url=url)
    early = aged(rv, "25 hours", result_url=url)  # created after rules_since, finished before it
    done_at(rv, early, "2026-11-02")
    assert ids(rv, rule) == [str(late)]


def test_finish_time_is_the_last_done_event(rv):  # noqa: F811
    t = task(rv, result_url=None)
    put(rv, t, "updated_at = '2026-11-01'")
    done_at(rv, t, "2026-11-02")
    done_at(rv, t, "2026-12-03 12:00+00")
    assert [(r["subject_id"], r["since"].day) for r in hits(rv, "R2")] == [(str(t), 3)]


# --- R1 --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("reason", ["suggested model", " Suggested model. "])
def test_r1_suggested_model_is_no_reason(rv, reason):  # noqa: F811
    t = task(rv, worker=CLAUDE, progress={"lane_reason": reason})
    assert hits(rv, "R1") == []  # no rules_v2_since: as before
    v2(rv)
    assert ids(rv, "R1") == [str(t)]


def test_r1_more_than_suggested_model_is_a_reason_and_old_rows_stay(rv):  # noqa: F811
    v2(rv)
    task(rv, worker=CLAUDE, progress={"lane_reason": "suggested model, and the local queue is full"})
    old = task(rv, worker=CLAUDE, progress={"lane_reason": "suggested model"})
    done_at(rv, old, "2026-12-02")
    assert hits(rv, "R1") == []


# --- R2 check-only ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("labels, result, listed", [
    (["check-only"], "x" * 20, False), (["check-only"], "  " + "x" * 19 + "\n", True),
    (["check-only"], None, True), (["other"], "x" * 40, True),
])
def test_r2_check_only(rv, labels, result, listed):  # noqa: F811
    t = release(rv, labels=labels, result_url=None)
    put(rv, t, "result = %s", result)
    assert ids(rv, "R2") == ([str(t)] if listed else [])


# --- R8 --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("assignment, listed", [
    ("outcome = 'rejected'", False), ("outcome = 'replaced'", False), ("outcome = 'accepted'", True),
    ("waiting_for = 'release day', recheck_at = now() + interval '1 day'", False),
    ("waiting_for = 'release day', recheck_at = now() - interval '1 minute'", True),
])
def test_r8_outcome_and_wait(rv, assignment, listed):  # noqa: F811
    pr(rv, "OPEN")
    t = aged(rv, "25 hours", result_url=PR)
    put(rv, t, assignment)
    assert ids(rv, "R8") == ([str(t)] if listed else [])


@pytest.mark.parametrize("url", [
    "https://github.com/example/one/pull/", "https://github.com/example/pull/1", PR + "/commits", PR + " and more",
    "http://github.com/example/one/pull/1", "github.com/example/one/pull/1",
])
def test_r8_broken_link_is_listed_at_once(rv, url):  # noqa: F811
    t = task(rv, result_url=url)
    assert [(r["subject_id"], r["detail"]) for r in hits(rv, "R8")] == [(str(t), "pull request link is broken")]


@pytest.mark.parametrize("tail", ["/files", "/", "#issuecomment-1", "\n"])
def test_r8_reads_the_links_the_collector_reads(rv, tail):  # noqa: F811
    t = aged(rv, "25 hours", result_url=PR + tail)
    assert [r["detail"] for r in hits(rv, "R8")] == ["pull request not found"]
    rv.execute("INSERT INTO task_pull_requests (url, state) VALUES (%s, 'MERGED')", (PR + tail,))
    assert hits(rv, "R8") == []
    rv.execute("UPDATE task_pull_requests SET state = 'OPEN'")
    assert ids(rv, "R8") == [str(t)]


def test_r8_pull_request_not_found_after_24_hours(rv):  # noqa: F811
    t = aged(rv, "25 hours", result_url=PR)
    aged(rv, "23 hours", result_url=PR + "2")
    aged(rv, "25 hours", result_url="https://github.com/example/one/issues/1")
    aged(rv, "25 hours", result_url="https://example.com/pull/1")
    assert [(r["subject_id"], r["detail"]) for r in hits(rv, "R8")] == [(str(t), "pull request not found")]


# --- R9 --------------------------------------------------------------------------------------------------------------

def shipped(db, *, result=None, labels=(), **kwargs):
    t = release(db, labels=labels, **kwargs)
    put(db, t, "result = %s", result)
    return t


@pytest.mark.parametrize("kwargs", [
    {"result": SENT}, {"result_url": APP}, {"result_url": "https://play.google.com/store/apps/details?id=a.b"},
    {"result_url": None, "progress": {"no_url": SENT}}, {"result": SENT, "kind": "admin"},
])
def test_r9_release_without_label(rv, kwargs):  # noqa: F811
    t = shipped(rv, **kwargs)
    assert hits(rv, "R9") == []  # no rules_v2_since: as before
    v2(rv)
    assert ids(rv, "R9") == [str(t)]


@pytest.mark.parametrize("kwargs", [
    {"result": SENT, "progress": {"not_release": "only a resubmission note"}},
    {"result": SENT, "labels": ("review",)}, {"result": SENT, "title": "Review: the release"},
    {"labels": ("app-release",), "progress": {"not_release": "a dry run"}},
    {"result": SENT, "progress": {"regression": "https://example.com/run/1"}},
    {"result": "wrote the release notes"}, {"result_url": "https://play.google.com/console/about"},
])
def test_r9_not_a_release(rv, kwargs):  # noqa: F811
    v2(rv)
    shipped(rv, **kwargs)
    assert hits(rv, "R9") == []


def test_r9_rows_finished_before_v2_behave_as_before(rv):  # noqa: F811
    v2(rv)
    plain = shipped(rv, result=SENT)
    labelled = shipped(rv, labels=("app-release",), progress={"not_release": "x"})
    for t in (plain, labelled):
        done_at(rv, t, "2026-12-02")
    assert ids(rv, "R9") == [str(labelled)]


@pytest.mark.parametrize("text", [
    "TestFlight 1.1.1 (12) IN_BETA_TESTING, Play internal 0.1.9 (109) committed", SENT,
    "1.0.1 (10001) is available to the closed test's testers", "Uploaded build 7 to TestFlight.",
    "Released to the App Store, not yet to Google Play", "The build is now on TestFlight",
])
def test_release_text_finds(db, text):
    assert db.execute("SELECT release_text(%s) AS r", (text,)).fetchone()["r"] is True


@pytest.mark.parametrize("text", [
    "wrote the release notes", "uploaded store screenshots", "read the App Review state: waiting",
    "changed the TestFlight workflow; did not run it", "Not submitted to App Review",
    "The build will be uploaded to TestFlight tomorrow", "uploaded screenshots to the App Store", "", None,
])
def test_release_text_ignores(db, text):
    assert db.execute("SELECT release_text(%s) AS r", (text,)).fetchone()["r"] is False


# --- R10 -------------------------------------------------------------------------------------------------------------

def test_r10_hidden_while_waiting(rv):  # noqa: F811
    t = aged(rv, "25 hours", status="running")
    wait(rv, t, "1 day")
    assert hits(rv, "R10") == []
    wait(rv, t, "-1 minute")
    assert ids(rv, "R10") == [str(t)]


def test_comment_names_the_opt_outs(db):
    text = db.execute("SELECT obj_description('rule_violations'::regclass, 'pg_class') AS c").fetchone()["c"]
    assert "check-only" in text and "progress.not_release" in text
