"""066_rule_reviews.sql (task 3179) and 068: rule R11 of rule_violations and task_set_review."""
import pytest

from tests.conftest import SQL_DIR
from tests.test_more_rules import aged, pr
from tests.test_rule_violations import OLD, hits, rv, task  # noqa: F401  (rv is a fixture)

MIGRATION = (SQL_DIR / "066_rule_reviews.sql").read_text()
PR = "https://github.com/example/one/pull/7"
NONE = "no review by another agent"
SELF = "reviewed only by the agent that built it"


@pytest.fixture
def r11(rv):  # noqa: F811
    setting(rv, "2026-12-01")
    pr(rv, "MERGED", PR)
    yield rv
    rv.execute("DELETE FROM entity_settings WHERE key IN ('rules_since', 'rules_v3_since')")
    rv.execute("TRUNCATE task_pull_requests")


def setting(db, value):
    db.execute("INSERT INTO entity_settings (key, value) VALUES ('rules_v3_since', %s) "
               "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (value,))


def built(db, *, age="25 hours", assignee="beta", url=PR, **kwargs):
    return aged(db, age, assignee=assignee, result_url=url, **kwargs)


def review(db, *, by="gamma", title="Review one #7: the change", ref="example/one", url=None, **kwargs):
    t = task(db, assignee=by, title=title, result_url=url, **kwargs)
    db.execute("UPDATE agent_tasks SET github_ref = %s WHERE id = %s", (ref, t))
    return t


def listed(db):
    return [(int(r["subject_id"]), r["detail"]) for r in hits(db, "R11")]


def set_review(db, tid, by=None, no=None, actor="alpha-main"):
    return db.execute("SELECT task_set_review(%s, %s, %s, %s) AS r", (tid, actor, by, no)).fetchone()["r"]


def test_applies_twice(r11):
    r11.execute(MIGRATION)


def test_no_review_at_all(r11):
    t = built(r11)
    assert listed(r11) == [(t, NONE)]
    row = hits(r11, "R11")[0]
    assert (row["subject_type"], row["project"], row["title"]) == ("task", "p1", "t")


@pytest.mark.parametrize("kwargs", [{}, {"ref": None}, {"ref": "Example/One"}, {"title": "review One#7: x"},
                                    {"url": PR}, {"by": "alpha-main"}])
def test_reviewed_by_another_agent(r11, kwargs):
    built(r11)
    review(r11, **kwargs)
    assert listed(r11) == []


@pytest.mark.parametrize("assignee, by", [("beta", "beta"), ("alpha", "alpha-main"), ("alpha-main", "alpha")])
def test_reviewed_by_the_builder_only(r11, assignee, by):
    t = built(r11, assignee=assignee)
    review(r11, by=by)
    assert listed(r11) == [(t, SELF)]


@pytest.mark.parametrize("kwargs", [
    {"status": "running"}, {"ref": "other/one"}, {"title": "Review two #7: x"}, {"title": "Review one #8: x"},
    {"title": "Review one #70: x"}, {"by": "owner"}, {"by": "nobody"},
])
def test_does_not_count_as_a_review(r11, kwargs):
    t = built(r11)
    review(r11, **kwargs)
    assert listed(r11) == [(t, NONE)]


def test_same_number_in_another_repository(r11):
    other = "https://github.com/example/two/pull/7"
    pr(r11, "MERGED", other)
    built(r11)
    second = built(r11, url=other)
    review(r11)
    assert listed(r11) == [(second, NONE)]


def test_tracked_task_and_lane_copy_give_one_row(r11):
    tracked = task(r11, assignee="alpha-main", result_url=PR + "/files")
    r11.execute("UPDATE agent_tasks SET updated_at = now() - interval '25 hours' WHERE id = %s", (tracked,))
    built(r11, parent=tracked)
    assert listed(r11) == [(tracked, NONE)]
    mine = review(r11, by="beta")  # the lane copy says who built it
    assert listed(r11) == [(tracked, SELF)]
    r11.execute("UPDATE agent_tasks SET assignee = 'alpha' WHERE id = %s", (mine,))
    assert listed(r11) == []


def test_lane_copy_listed_first_still_gives_the_parent(r11):
    copy = built(r11)
    tracked = built(r11, assignee="alpha-main")
    r11.execute("UPDATE agent_tasks SET parent_id = %s WHERE id = %s", (tracked, copy))
    assert listed(r11) == [(tracked, NONE)]


@pytest.mark.parametrize("key, value, result", [
    ("reviewed_by", "gamma", []), ("reviewed_by", "beta", SELF), ("reviewed_by", "nobody", NONE),
    ("reviewed_by", "", NONE), ("no_review", "a one-line typo", []), ("no_review", "  ", NONE),
    ("no_review", False, NONE), ("no_review", None, NONE),
])
def test_progress_keys(r11, key, value, result):
    t = built(r11, progress={key: value})
    assert listed(r11) == ([(t, result)] if result else [])


@pytest.mark.parametrize("kwargs", [
    {"age": "23 hours"}, {"kind": "admin"}, {"status": "running"}, {"url": "https://example.com/pull/7"},
    {"url": PR + "/commits"}, {"title": "Review one #7: x"},
])
def test_not_looked_at(r11, kwargs):
    built(r11, **kwargs)
    assert listed(r11) == []


@pytest.mark.parametrize("outcome, count", [("rejected", 0), ("replaced", 0), ("accepted", 1)])
def test_outcome(r11, outcome, count):
    t = built(r11)
    r11.execute("UPDATE agent_tasks SET outcome = %s WHERE id = %s", (outcome, t))
    assert len(listed(r11)) == count


@pytest.mark.parametrize("state", ["OPEN", "CLOSED", None])
def test_unmerged_is_left_to_r8(r11, state):
    r11.execute("TRUNCATE task_pull_requests")
    if state:
        pr(r11, state, PR)
    built(r11)
    assert listed(r11) == []


def test_key_missing_or_broken(r11):
    built(r11)
    r11.execute("DELETE FROM entity_settings WHERE key = 'rules_v3_since'")
    assert listed(r11) == []
    setting(r11, "soon")
    assert listed(r11) == []


def test_finished_before_the_keys_date(r11):
    t = built(r11, created=OLD)
    r11.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) VALUES (%s, 'owner', 'done', "
                "'2026-12-02 12:00+00')", (t,))
    setting(r11, "2026-12-03")
    assert listed(r11) == []
    setting(r11, "2026-12-02")
    assert listed(r11) == [(t, NONE)]


# --- words between the number and the colon (068) --------------------------------------------------------------------

REPEAT = (SQL_DIR / "068_repeat_review_title.sql").read_text()


def test_repeat_migration_applies_twice(r11):
    r11.execute(REPEAT)
    r11.execute(REPEAT)


@pytest.mark.parametrize("words", [" again", " second pass", " (" + "x" * 37 + ")"])
def test_repeated_review_counts(r11, words):
    built(r11)
    review(r11, title=f"Review one #7{words}: the change")
    assert listed(r11) == []


def test_repeated_review_with_the_link_is_not_listed(r11):
    built(r11, title="Review one #7 again: x")
    assert listed(r11) == []


def test_repeated_review_is_not_a_builder(r11):
    t = built(r11, assignee="alpha-main")
    built(r11, assignee="gamma", title="Review one #7 again: x")
    assert set_review(r11, t, by="gamma") == "ok"


@pytest.mark.parametrize("title", ["Review one #7 " + "x" * 40 + ": y", "Review one #7 and #8: y",
                                   "Review of the notes for #7: y"])
def test_still_not_a_review(r11, title):
    t = built(r11)
    review(r11, title=title)
    assert listed(r11) == [(t, NONE)]


# --- task_set_review -------------------------------------------------------------------------------------------------

def row(db, tid):
    return db.execute("SELECT progress, updated_at FROM agent_tasks WHERE id = %s", (tid,)).fetchone()


def test_set_and_clear(r11):
    t = built(r11, progress={"keep": 1})
    before = row(r11, t)["updated_at"]
    assert set_review(r11, t, by=" gamma ") == "ok"
    assert row(r11, t)["progress"] == {"keep": 1, "reviewed_by": "gamma"}
    assert listed(r11) == []
    assert set_review(r11, t, no="a typo") == "ok"
    assert row(r11, t)["progress"] == {"keep": 1, "no_review": "a typo"}
    assert set_review(r11, t) == "ok"
    assert row(r11, t) == {"progress": {"keep": 1}, "updated_at": before}
    events = r11.execute("SELECT actor, detail FROM agent_task_events WHERE task_id = %s AND kind = 'review' "
                         "ORDER BY id", (t,)).fetchall()
    assert [(e["actor"], e["detail"]) for e in events] == [
        ("alpha-main", "reviewed by gamma"), ("alpha-main", "no review needed: a typo"), ("alpha-main", "cleared")]


@pytest.mark.parametrize("args, answer", [
    ({"actor": " "}, "invalid:actor"), ({"by": ""}, "invalid:reviewed_by"), ({"no": " "}, "invalid:no_review"),
    ({"by": "gamma", "no": "x"}, "invalid:no_review"), ({"by": "nobody"}, "invalid:reviewed_by"),
    ({"by": "owner"}, "invalid:reviewed_by"), ({"by": "beta"}, "invalid:reviewed_by"),
])
def test_refused(r11, args, answer):
    t = built(r11)
    assert set_review(r11, t, **args) == answer
    assert row(r11, t)["progress"] == {}


def test_not_found_and_not_done(r11):
    assert set_review(r11, -1, by="gamma") == "not_found"
    assert set_review(r11, built(r11, status="running"), by="gamma") == "not_done"


def test_builder_is_the_lane_copys_machine(r11):
    tracked = built(r11, assignee="alpha-main")
    built(r11, parent=tracked)
    assert set_review(r11, tracked, by="beta") == "invalid:reviewed_by"
    assert set_review(r11, tracked, by="alpha-main") == "ok"


@pytest.mark.parametrize("assignee, by", [("alpha-main", "alpha"), ("alpha", "alpha-main")])
def test_builder_without_a_lane_copy(r11, assignee, by):
    t = built(r11, assignee=assignee)
    assert set_review(r11, t, by=by) == "invalid:reviewed_by"
    assert set_review(r11, t, by="gamma") == "ok"


def test_who_may_call(db):
    can = "SELECT has_function_privilege(%s, 'task_set_review(bigint, text, text, text)', 'EXECUTE') AS c"
    roles = {r["rolname"] for r in db.execute("SELECT rolname FROM pg_roles")}
    for role, allowed in (("agents", True), ("taskdesk_app", True), ("agent_workers", False)):
        if role in roles:
            assert db.execute(can, (role,)).fetchone()["c"] is allowed


def test_comment_describes_the_keys(r11):
    text = r11.execute("SELECT obj_description('rule_violations'::regclass, 'pg_class') AS c").fetchone()["c"]
    assert all(key in text for key in ("reviewed_by", "no_review", "rules_v3_since"))
