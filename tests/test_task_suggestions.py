"""041_task_suggestions.sql (task 2237): constraints, the single in_use row, cascade, agree and trouble columns."""
import psycopg
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "041_task_suggestions.sql").read_text()


@pytest.fixture(autouse=True)
def clean(db):
    db.execute("DELETE FROM suggestion_models")


def task(db, status="done", size="M"):
    return db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief, status, size) "
                      "VALUES ('o', 'a', 't', 'b', %s, %s) RETURNING id", (status, size)).fetchone()["id"]


def suggest(db, tid, size="M", model="sonnet", **cols):
    cols = {"task_id": tid, "size": size, "model": model, **cols}
    db.execute(f"INSERT INTO task_suggestions ({', '.join(cols)}) "  # noqa: S608 fixed names
               f"VALUES ({', '.join(['%s'] * len(cols))})", list(cols.values()))


def run(db, tid, worker, rework=None):
    db.execute("INSERT INTO agent_task_runs (task_id, worker, rework) VALUES (%s, %s, %s)", (tid, worker, rework))


def result(db, tid):
    return db.execute("SELECT * FROM suggestion_results WHERE task_id = %s", (tid,)).fetchone()


def test_applies_twice(db):
    with db.transaction(force_rollback=True):  # do not leave the old view in the shared schema
        db.execute(MIGRATION)
        db.execute(MIGRATION)


@pytest.mark.parametrize("col,val", [("size", "XL"), ("size", "xs"), ("size_confidence", 1.1),
                                     ("size_confidence", -0.1), ("trouble_rate", 2), ("model", "nope")])
def test_task_suggestion_constraints(db, col, val):
    with pytest.raises(psycopg.errors.Error):
        suggest(db, task(db), **{col: val})


def test_task_suggestion_accepts_edges(db):
    for size, conf in (("XS", 0), ("L", 1)):
        suggest(db, task(db), size=size, size_confidence=conf, trouble_rate=1)


@pytest.mark.parametrize("col", ["accuracy", "accuracy_sure", "within_one", "baseline_accuracy"])
def test_model_rates_are_between_0_and_1(db, col):
    db.execute(f"INSERT INTO suggestion_models (version, {col}) VALUES ('ok', 1)")  # noqa: S608 fixed names
    for bad in (1.01, -0.01):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(f"INSERT INTO suggestion_models (version, {col}) VALUES ('bad', %s)", (bad,))  # noqa: S608


def test_at_most_one_model_in_use(db):
    db.execute("INSERT INTO suggestion_models (version, in_use) VALUES ('a', true), ('b', false), ('c', false)")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO suggestion_models (version, in_use) VALUES ('d', true)")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("UPDATE suggestion_models SET in_use = true WHERE version = 'b'")
    db.execute("UPDATE suggestion_models SET in_use = false WHERE version = 'a'")
    db.execute("UPDATE suggestion_models SET in_use = true WHERE version = 'b'")
    assert db.execute("SELECT count(*) AS n FROM suggestion_models WHERE in_use").fetchone()["n"] == 1


def test_one_suggestion_per_task_and_delete_cascades(db):
    tid = task(db)
    suggest(db, tid)
    with pytest.raises(psycopg.errors.UniqueViolation):
        suggest(db, tid)
    db.execute("DELETE FROM agent_tasks WHERE id = %s", (tid,))
    assert db.execute("SELECT count(*) AS n FROM task_suggestions").fetchone()["n"] == 0


def test_view_has_named_columns_and_no_run_means_unknown(db):
    tid = task(db, size="S")
    suggest(db, tid, size="S")
    r = result(db, tid)
    assert r["status"] == "done" and r["final_size"] == "S" and r["size_agrees"] is True
    assert r["first_run_worker"] is None and r["worker_agrees"] is None and r["had_trouble"] is False
    suggest(db, task(db, size="L"), size="S")
    assert db.execute("SELECT count(*) AS n FROM suggestion_results WHERE NOT size_agrees").fetchone()["n"] == 1


@pytest.mark.parametrize("worker,model,agrees", [
    ("Claude Code Sonnet", "sonnet", True), ("Claude Code Sonnet", "opus", False),
    ("Claude Opus 5", "opus", True), ("local Qwen on alpha", "local", True), ("local Qwen on alpha", "sonnet", False),
    ("Gemini in Antigravity", "gemini", True), ("Some Human", "sonnet", None)])
def test_worker_agrees(db, worker, model, agrees):
    tid = task(db)
    suggest(db, tid, model=model)
    run(db, tid, worker)
    assert result(db, tid)["worker_agrees"] is agrees


def test_gpt_worker_agrees_without_confusing_the_usage_pool(db):
    tid = task(db)
    suggest(db, tid, model="sonnet")
    run(db, tid, "Claude Code Sonnet (antigravity_claude_gpt)")
    assert result(db, tid)["worker_agrees"] is True

    tid = task(db)
    suggest(db, tid, model="sonnet")
    run(db, tid, "GPT (ChatGPT) on beta")
    assert result(db, tid)["worker_agrees"] is False  # known family, not NULL
    db.execute("UPDATE task_suggestions SET model = 'gpt' WHERE task_id = %s", (tid,))
    assert result(db, tid)["worker_agrees"] is True

    db.execute((SQL_DIR / "069_gpt_model_family.sql").read_text())
    assert result(db, tid)["worker_agrees"] is True


def test_first_real_run_decides(db):
    tid = task(db)
    suggest(db, tid, model="sonnet")
    run(db, tid, None)
    run(db, tid, "Claude Code Sonnet")
    run(db, tid, "Claude Opus 5")
    r = result(db, tid)
    assert r["first_run_worker"] == "Claude Code Sonnet" and r["worker_agrees"] is True


@pytest.mark.parametrize("status,event,rework,trouble", [
    ("done", None, None, False), ("done", None, False, False),
    ("failed", None, None, True), ("blocked", None, None, True),
    ("done", "failed", None, True), ("done", "blocked", None, True), ("done", "retried", None, True),
    ("done", "created", None, False), ("done", None, True, True)])
def test_had_trouble(db, status, event, rework, trouble):
    tid = task(db, status=status)
    suggest(db, tid)
    if event:
        db.execute("INSERT INTO agent_task_events (task_id, actor, kind) VALUES (%s, 'x', %s)", (tid, event))
    if rework is not None:
        run(db, tid, "Claude Code Sonnet", rework)
    assert result(db, tid)["had_trouble"] is trouble
