"""040_suggested_model.sql (task 2177): suggested model and thinking level, defaults by size and kind of work."""
import psycopg
import pytest


def plan(db, kind="task", size="M", labels=(), assignee="alpha", model=None, thinking=None):
    return db.execute(
        "SELECT task_plan('owner', %s, 't', 'b', NULL, NULL, %s, %s::text[], %s, NULL, '{}'::bigint[], false,"
        " NULL, NULL, 0, 2, NULL, %s, %s) AS id",
        (assignee, kind, list(labels), size, model, thinking)).fetchone()["id"]


def row(db, tid):
    return db.execute("SELECT suggested_model AS m, suggested_thinking AS th, suggested_default AS d "
                      "FROM agent_tasks WHERE id = %s", (tid,)).fetchone()


@pytest.mark.parametrize("size,model,thinking", [
    ("XS", "local", "none"), ("S", "local", "low"), ("M", "sonnet", "medium"), ("L", "opus", "high"),
    ("XL", None, None)])
def test_defaults_per_size(db, size, model, thinking):
    assert row(db, plan(db, size=size)) == {"m": model, "th": thinking, "d": model is not None}


@pytest.mark.parametrize("label,thinking", [("plan", "high"), ("design", "high"), ("bug", "high"),
                                            ("docs", "low"), ("review", "low")])
def test_kind_of_work_moves_thinking_one_level(db, label, thinking):
    r = row(db, plan(db, size="M", labels=[label]))
    assert (r["m"], r["th"], r["d"]) == ("sonnet", thinking, True)


def test_levels_are_clamped_and_unknown_labels_ignored(db):
    assert row(db, plan(db, size="XS", labels=["docs"]))["th"] == "none"
    assert row(db, plan(db, size="L", labels=["plan"]))["th"] == "xhigh"
    assert row(db, plan(db, size="M", labels=["frontend"]))["th"] == "medium"
    assert row(db, plan(db, size="M", labels=["plan", "docs"]))["th"] == "medium"


def test_label_list_is_data(db):
    db.execute("INSERT INTO task_kind_labels VALUES ('spike', 1)")
    assert row(db, plan(db, size="M", labels=["spike"]))["th"] == "high"


def test_explicit_values_are_kept(db):
    tid = plan(db, size="XS", model="opus", thinking="xhigh")
    assert row(db, tid) == {"m": "opus", "th": "xhigh", "d": False}
    db.execute("UPDATE agent_tasks SET size = 'L', labels = '{docs}' WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": "opus", "th": "xhigh", "d": False}


def test_one_explicit_value_fills_the_other_but_is_not_default(db):
    assert row(db, plan(db, size="M", model="haiku")) == {"m": "haiku", "th": "medium", "d": False}
    assert row(db, plan(db, size="M", thinking="low")) == {"m": "sonnet", "th": "low", "d": False}


def test_defaults_follow_a_size_change_only_while_default(db):
    tid = plan(db, size="S")
    db.execute("UPDATE agent_tasks SET size = 'L' WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": "opus", "th": "high", "d": True}
    db.execute("UPDATE agent_tasks SET labels = '{plan}' WHERE id = %s", (tid,))
    assert row(db, tid)["th"] == "xhigh"
    assert db.execute("SELECT task_edit(%s, 'owner', '{\"suggested_model\": \"sonnet\"}'::jsonb, NULL) AS r",
                      (tid,)).fetchone()["r"] == "ok"
    assert row(db, tid) == {"m": "sonnet", "th": "xhigh", "d": False}
    db.execute("UPDATE agent_tasks SET size = 'XS' WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": "sonnet", "th": "xhigh", "d": False}


def test_edit_null_puts_defaults_back(db):
    tid = plan(db, size="M", model="opus", thinking="low")
    changes = '{"suggested_model": null, "suggested_thinking": null}'
    r = db.execute("SELECT task_edit(%s, 'owner', %s::jsonb, NULL) AS r", (tid, changes)).fetchone()["r"]
    assert r == "ok"
    assert row(db, tid) == {"m": "sonnet", "th": "medium", "d": True}


def test_edit_is_logged(db):
    tid = plan(db, size="M")
    db.execute("SELECT task_edit(%s, 'owner', '{\"suggested_thinking\": \"high\"}'::jsonb, NULL)", (tid,))
    detail = db.execute("SELECT detail FROM agent_task_events WHERE task_id = %s AND kind = 'edited'",
                        (tid,)).fetchone()
    assert "suggested_thinking: medium -> high" in detail["detail"]


@pytest.mark.parametrize("model,thinking", [
    ("unknown-model", None), (None, "extreme"), ("Sonnet", "low"), ("opus", "HIGH"),
])
def test_unknown_values_are_refused(db, model, thinking):
    with pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.ForeignKeyViolation)):
        plan(db, model=model, thinking=thinking)
    assert db.execute("SELECT count(*) AS n FROM agent_tasks").fetchone()["n"] == 0


def test_unknown_values_are_refused_by_edit(db):
    tid = plan(db)
    for changes, code in [('{"suggested_model": "unknown-model"}', "invalid:suggested_model"),
                          ('{"suggested_thinking": "max"}', "invalid:suggested_thinking"),
                          ('{"suggested_model": 3}', "invalid:suggested_model")]:
        assert db.execute("SELECT task_edit(%s, 'owner', %s::jsonb, NULL) AS r", (tid, changes)).fetchone()["r"] == code
    assert row(db, tid)["m"] == "sonnet"


def test_raw_update_with_unknown_value_is_refused(db):
    tid = plan(db)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute("UPDATE agent_tasks SET suggested_model = 'unknown-model' WHERE id = %s", (tid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE agent_tasks SET suggested_thinking = 'max' WHERE id = %s", (tid,))


def test_a_new_model_is_a_row(db):
    db.execute("INSERT INTO agent_models (key, label) VALUES ('qwen', 'Qwen')")
    assert row(db, plan(db, model="qwen", thinking="low"))["m"] == "qwen"


def test_person_and_gate_rows_have_none(db):
    assert row(db, plan(db, assignee="owner")) == {"m": None, "th": None, "d": False}
    assert row(db, plan(db, kind="gate", size=None)) == {"m": None, "th": None, "d": False}
    assert row(db, plan(db, kind="gate", size="M")) == {"m": None, "th": None, "d": False}
    with pytest.raises(psycopg.errors.CheckViolation, match="person or a gate"):
        plan(db, assignee="owner", model="opus", thinking="high")
    with pytest.raises(psycopg.errors.CheckViolation, match="person or a gate"):
        plan(db, kind="gate", thinking="low")


def test_person_by_registry_not_by_name(db):
    db.execute("INSERT INTO entity_people (key, display, role) VALUES ('kim', 'Kim', 'member')")
    assert row(db, plan(db, assignee="kim"))["m"] is None
    assert row(db, plan(db, assignee="owner-bot"))["m"] == "sonnet"  # looks like the owner, is not registered as one


def test_handing_a_row_to_a_person_and_back(db):
    tid = plan(db, size="M")
    db.execute("UPDATE agent_tasks SET assignee = 'owner' WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": None, "th": None, "d": False}
    db.execute("UPDATE agent_tasks SET assignee = 'beta' WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": "sonnet", "th": "medium", "d": True}
    with pytest.raises(psycopg.errors.CheckViolation, match="person or a gate"):
        db.execute("UPDATE agent_tasks SET assignee = 'owner', suggested_model = 'opus' WHERE id = %s", (tid,))


def test_old_rows_stay_empty_and_epics_get_nothing(db):
    db.execute("ALTER TABLE agent_tasks DISABLE TRIGGER agent_tasks_suggested")
    tid = db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief, size) "
                     "VALUES ('o', 'a', 'old', 'b', 'M') RETURNING id").fetchone()["id"]
    db.execute("ALTER TABLE agent_tasks ENABLE TRIGGER agent_tasks_suggested")
    db.execute("UPDATE agent_tasks SET title = 'renamed', priority = 3 WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": None, "th": None, "d": False}
    assert row(db, plan(db, kind="epic", size=None)) == {"m": None, "th": None, "d": False}


def test_old_callers_still_work(db):
    # task_plan with 17 positional arguments and task_enqueue with 10, as before the migration
    tid = db.execute("SELECT task_plan('owner', 'alpha', 't', 'b', NULL, NULL, 'task', '{}', 'L', NULL, '{}', false,"
                     " NULL, NULL, 0, 2, NULL) AS id").fetchone()["id"]
    assert row(db, tid)["m"] == "opus"
    tid = db.execute("SELECT task_enqueue('owner', 'alpha', 't', 'b', NULL, NULL, 0, 2, NULL, 'S') AS id"
                     ).fetchone()["id"]
    assert row(db, tid) == {"m": "local", "th": "low", "d": True}
    tid = db.execute("SELECT task_enqueue('owner', 'alpha', 't', 'b', p_size => 'M', p_model => 'haiku') AS id"
                     ).fetchone()["id"]
    assert row(db, tid)["m"] == "haiku"


def test_claim_returns_the_values_and_run_begin_records_them(db):
    tid = plan(db, size="M")
    t = db.execute("SELECT * FROM task_claim('alpha', 'c')").fetchone()
    assert t["suggested_model"] == "sonnet" and t["suggested_thinking"] == "medium"
    run = db.execute("SELECT run_begin(%s, 'me', 'w', 'alpha') AS id", (tid,)).fetchone()["id"]
    r = db.execute("SELECT suggested_model, suggested_thinking FROM agent_task_runs WHERE id = %s", (run,)).fetchone()
    assert r == {"suggested_model": "sonnet", "suggested_thinking": "medium"}


@pytest.mark.parametrize("size,want", [("S", ("local", "low")), ("L", ("opus", "high"))])
def test_xl_cut_down_to_a_smaller_size_gets_the_defaults(db, size, want):
    tid = plan(db, size="XL")
    db.execute("UPDATE agent_tasks SET size = %s WHERE id = %s", (size, tid))
    assert row(db, tid) == {"m": want[0], "th": want[1], "d": True}


def test_a_sized_epic_gets_nothing_until_it_becomes_a_task(db):
    tid = plan(db, kind="epic", size="M")
    assert row(db, tid) == {"m": None, "th": None, "d": False}
    db.execute("UPDATE agent_tasks SET kind = 'task' WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": "sonnet", "th": "medium", "d": True}


def test_old_rows_stay_empty_when_the_size_changes(db):
    db.execute("ALTER TABLE agent_tasks DISABLE TRIGGER agent_tasks_suggested")
    tid = plan(db, size="M")
    db.execute("ALTER TABLE agent_tasks ENABLE TRIGGER agent_tasks_suggested")
    db.execute("UPDATE agent_tasks SET size = 'S' WHERE id = %s", (tid,))
    assert row(db, tid) == {"m": None, "th": None, "d": False}


def test_putting_the_defaults_back_is_logged_as_such(db):
    tid = plan(db, size="S", model="opus", thinking="high")
    db.execute("SELECT task_edit(%s, 'owner', '{\"suggested_model\": null, \"suggested_thinking\": null}'::jsonb)",
               (tid,))
    assert row(db, tid) == {"m": "local", "th": "low", "d": True}
    d = db.execute("SELECT detail FROM agent_task_events WHERE task_id = %s AND kind = 'edited'",
                   (tid,)).fetchone()["detail"]
    assert "suggested_model: opus -> default" in d and "null" not in d
