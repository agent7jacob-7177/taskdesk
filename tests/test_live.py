"""Live flow read layer (task 2455, docs/LIVE.md): the pure rules, the reads and the two routes."""
import datetime as dt
from dataclasses import replace
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, live, live_db
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

NOW = dt.datetime(2030, 1, 10, 12, 0, tzinfo=dt.UTC)
LAN = ("10.0.0.34", 50000)  # privacy: allow (an example LAN address)
PUBLIC = ("8.8.8.8", 50000)


def ago(**kw):
    return NOW - dt.timedelta(**kw)


def agent(key, kind="agent", host_key=None, runs_on=None, dispatches=False, main=False):
    return {"key": key, "label": key, "kind": kind, "host_key": host_key, "runs_on": runs_on,
            "dispatches": dispatches, "is_main": main}


ENTITIES = live.Entities(
    agents=[agent("alpha", runs_on="box-a", dispatches=True, main=True),
            agent("alpha-main", kind="lane", host_key="alpha"), agent("beta", runs_on="box-b"),
            agent("gamma"), agent("owner", kind="human")],
    hosts=[{"key": k, "label": k, "role": "lane", "power": "always_on"} for k in ("box-a", "box-b", "box-c")],
    people=[{"key": "owner", "display": "Alex"}],
    workers=[{"label": "local Qwen on beta", "agent_key": "beta"}, {"label": "Claude Code Sonnet", "agent_key": None}],
    models=[{"key": "local", "label": "Local model"}, {"key": "sonnet", "label": "Claude Sonnet"}],
)


def row(id, assignee="alpha-main", status="queued", **kw):
    return {"id": id, "parent_id": None, "kind": "task", "assignee": assignee, "title": f"Job {id}",
            "project": "demo-app", "size": "S", "status": status, "hold_reason": None, "start_after": None,
            "started_at": None, "heartbeat_at": None, "updated_at": ago(minutes=5), "worker": None,
            "result_url": None, **kw}


def copy(id, parent, status="queued", assignee="beta", **kw):
    return row(id, assignee, status, parent_id=parent, **kw)


def event(id, task, kind, minutes=10):
    return {"id": id, "task_id": task, "kind": kind, "at": ago(minutes=minutes)}


def run(id, task, machine="box-c", ended=None, minutes=10, **kw):
    return {"id": id, "task_id": task, "worker": "Claude Code Sonnet", "machine": machine, "used_model": None,
            "started_at": ago(minutes=minutes), "ended_at": ended, **kw}


def build(*tasks, **kw):
    return live.build(live.Snapshot(now=NOW, tasks=list(tasks), entities=ENTITIES, **kw))


def cards(doc):
    return {c["id"]: c for c in doc["cards"]}


def strip(doc):
    return {s["kind"]: s["value"] for s in doc["strip"]}


def names(doc):
    return {s["kind"]: s["names"] for s in doc["strip"]}


def held(key, kind, host="box-c", agent="beta", **kw):
    return {"key": key, "kind": kind, "host": host, "agent": agent, "task_id": None, "granted_at": ago(minutes=2), **kw}


def broken(*ids):
    return [{"rule": r, "subject_type": "task", "subject_id": "1", "title": "t", "detail": "d"} for r in ids]


# -- folding ------------------------------------------------------------------------------------
def test_lane_copy_is_folded_into_its_main_task():
    doc = build(row(1, status="running"), copy(2, 1, "running"))
    assert list(cards(doc)) == [1]
    card = cards(doc)[1]
    assert (card["copy_id"], card["title"], card["lane"], card["main_lane"]) == (2, "Job 1", "beta", "alpha-main")


@pytest.mark.parametrize("parent,child", [
    (row(1, kind="epic"), copy(2, 1)),  # an epic groups work, it is not one piece of it
    (row(1, size="XL"), copy(2, 1)),  # an XL task is split into real tasks
    (row(1, "beta"), copy(2, 1)),  # same lane: a sub-task, not a copy
    (row(1), copy(2, 1, assignee="owner")),  # a person's row is not a lane copy
    (row(1, status="done"), copy(2, 1, "running")),  # work under a closed task stays visible
])
def test_rows_that_are_not_folded(parent, child):
    groups = live.fold([parent, child], live._Names(ENTITIES))
    assert sorted(groups) == [1, 2]


def test_the_copy_that_is_running_speaks_for_the_card_and_a_cancelled_one_never_does():
    doc = build(row(1), copy(2, 1, "done"), copy(3, 1, "running", "gamma"), copy(4, 1, "cancelled"))
    assert (cards(doc)[1]["copy_id"], cards(doc)[1]["state"]) == (3, "running")


def test_a_newer_copy_outranks_an_old_failed_one_and_a_held_one_waits_its_turn():
    doc = build(row(1), copy(2, 1, "blocked"), copy(3, 1, "done"), copy(4, 1, "hold", "gamma"))
    assert (cards(doc)[1]["copy_id"], cards(doc)[1]["state"]) == (3, "review")


# -- states -------------------------------------------------------------------------------------
@pytest.mark.parametrize("tasks,state", [
    ([row(1)], "waiting"),
    ([row(1, status="claimed")], "running"),
    ([row(1, started_at=ago(minutes=1))], "running"),  # queued and marked in progress
    ([row(1, status="failed")], "blocked"),
    ([row(1, status="running"), copy(2, 1, "blocked")], "blocked"),
    ([row(1, status="blocked"), copy(2, 1, "done")], "blocked"),
    ([row(1, status="running"), copy(2, 1, "queued")], "waiting"),
    ([row(1, status="running"), copy(2, 1, "done")], "review"),
    ([row(1), copy(2, 1, "done")], "review"),
])
def test_each_state(tasks, state):
    assert cards(build(*tasks))[1]["state"] == state


def test_done_stays_for_an_hour_and_shows_its_evidence():
    url = "https://example.test/acme/demo-app/pull/7"
    tasks = [row(1, status="done", result_url=url), row(2, status="done"), row(3, status="cancelled")]
    doc = build(*tasks, events=[event(1, 1, "done", 10)])
    assert list(cards(doc)) == [1]
    card = cards(doc)[1]
    assert (card["state"], card["evidence"], card["done_at"]) == ("done", "demo-app PR #7", live.iso(ago(minutes=10)))
    assert strip(doc)["Evidence"] == 1


@pytest.mark.parametrize("dep_status,dep_copy,shown", [
    ("running", None, True),  # the dependency runs
    ("running", "done", True),  # it is in review
    ("queued", None, False),  # it only waits itself
    ("blocked", None, False),
    ("cancelled", None, False),
])
def test_held_rows_show_only_behind_running_or_reviewed_work(dep_status, dep_copy, shown):
    tasks = [row(1, status=dep_status), row(2, status="hold", hold_reason="deps")]
    if dep_copy:
        tasks.append(copy(3, 1, dep_copy))
    doc = build(*tasks, deps=[{"task_id": 2, "depends_on": 1, "status": dep_status}])
    assert (2 in cards(doc)) is shown
    if shown:
        assert cards(doc)[2]["state"] == "waiting"


def test_other_holds_are_left_out():
    deps = [{"task_id": i, "depends_on": 1, "status": "running"} for i in (2, 3, 4)]
    deps.append({"task_id": 4, "depends_on": 5, "status": "queued"})  # one open dependency does not run
    doc = build(row(1, status="running"), row(2, status="hold", hold_reason="manual"),
                row(3, status="hold", hold_reason="deps", start_after=NOW + dt.timedelta(days=1)),
                row(4, status="hold", hold_reason="deps"), row(5), deps=deps)
    assert sorted(cards(doc)) == [1, 5]


def test_a_persons_rows_are_listed_apart_and_gates_are_not_drawn():
    doc = build(row(1, "owner", kind="admin"), row(2, kind="gate"), row(3, kind="epic"))
    assert doc["cards"] == []
    assert [(p["id"], p["person"]) for p in doc["people"]] == [(1, "Alex")]
    assert strip(doc)["Person"] == 1


def test_an_open_question_waits_for_the_owner_as_on_the_tasks_page():
    asked = [{"task_id": 2, "project": "demo", "question": "Which one?", "created_at": NOW - dt.timedelta(hours=2)},
             {"task_id": None, "project": "demo", "question": "Which name?", "created_at": NOW}]
    entities = replace(ENTITIES, people=[{"key": "owner", "display": "Alex", "role": "owner"}])
    doc = live.build(live.Snapshot(now=NOW, tasks=[row(1, "owner", kind="admin"), row(2)], questions=asked,
                                   entities=entities))
    assert [(p["id"], p["title"], p["person"]) for p in doc["people"][:2]] == [
        (2, "Which one?", "Alex"), (None, "Which name?", "Alex")]
    assert strip(doc)["Person"] == 3


# -- quiet --------------------------------------------------------------------------------------
def test_quiet_after_three_hours_without_a_sign_of_life():
    old = ago(hours=3, minutes=1)
    doc = build(row(1, status="running", updated_at=old), row(2, status="running", updated_at=ago(hours=2)))
    assert [cards(doc)[i]["quiet"] for i in (1, 2)] == [True, False]
    assert (doc["counts"]["running"], doc["counts"]["quiet"], strip(doc)["Task"]) == (1, 1, 1)
    assert cards(doc)[1]["state"] == "running"


@pytest.mark.parametrize("sign", ["updated_at", "heartbeat_at", "event", "comment", "copy"])
def test_any_sign_of_life_ends_quiet(sign):
    old, new = ago(hours=9), ago(minutes=1)
    main, extra = row(1, status="running", updated_at=old), {}
    tasks = [main]
    if sign in ("updated_at", "heartbeat_at"):
        main[sign] = new
    elif sign == "event":
        extra["last_event"] = {1: new}
    elif sign == "comment":
        extra["last_note"] = {1: new}
    else:
        tasks.append(copy(2, 1, "running", updated_at=new))
    assert cards(build(*tasks, **extra))[1]["quiet"] is False


def test_waiting_cards_never_go_quiet_but_a_forgotten_review_does():
    old = ago(days=4)
    assert cards(build(row(1, updated_at=old)))[1]["quiet"] is False
    doc = build(row(1, status="running", updated_at=old), copy(2, 1, "done", updated_at=old))
    assert (cards(doc)[1]["state"], cards(doc)[1]["quiet"]) == ("review", True)
    assert (doc["counts"]["review"], doc["counts"]["quiet"], doc["hosts"][1]["quiet"]) == (0, 1, 0)


# -- machine and model --------------------------------------------------------------------------
def test_machine_is_the_open_runs_then_the_workers_then_the_lanes():
    worker = "local Qwen on beta"
    with_run = build(row(1, "alpha", "running", worker=worker), runs=[run(1, 1)])
    assert (cards(with_run)[1]["machine"], cards(with_run)[1]["model"]) == ("box-c", "sonnet")
    ended = build(row(1, "alpha", "running", worker=worker), runs=[run(1, 1, ended=NOW)])
    assert (cards(ended)[1]["machine"], cards(ended)[1]["model"]) == ("box-b", "local")
    assert cards(build(row(1, "alpha", "running")))[1]["machine"] == "box-a"
    assert cards(build(row(1, status="running")))[1]["machine"] == "box-a"  # a second lane of an agent


def test_a_missing_machine_is_null_and_not_counted():
    doc = build(row(1, "gamma", "running"), runs=[run(1, 1, machine=None, worker=None)])
    card = cards(doc)[1]
    assert (card["machine"], card["worker"], card["model"]) == (None, None, None)
    assert (strip(doc)["Task"], strip(doc)["Host"]) == (1, 0)


# -- facts, hosts, strip ------------------------------------------------------------------------
def test_facts_tell_one_pick_up_once_and_the_hand_back():
    tasks = [row(1, status="running"), copy(2, 1, "done", worker="local Qwen on beta")]
    doc = build(*tasks, events=[event(1, 2, "claimed", 30), event(2, 2, "started", 29), event(3, 2, "done", 5)],
                runs=[run(1, 2, "box-b", ended=ago(minutes=5), minutes=30, worker="local Qwen on beta")],
                lease_events=[{"at": ago(minutes=20), "key": "gpu:box-b", "kind": "gpu", "host": "box-b",
                               "agent": "beta", "event": "grant"}])
    assert [(f["subject"], f["link"], f["object"]) for f in doc["facts"]] == [
        ("Task 1", "handed back to", "alpha-main"),
        ("gpu:box-b", "leased by", "beta"),
        ("Task 1", "picked up by", "Local model on box-b"),
    ]


def test_a_lease_is_held_by_the_machine_not_by_its_lane():
    """The key "alpha" is a machine and a lane: a hand-over names the lane, a lease the machine."""
    entities = replace(ENTITIES, agents=[{**agent("alpha", runs_on="alpha"), "label": "alpha · local"}],
                       hosts=[{"key": "alpha", "label": "alpha", "role": "lane", "power": "always_on"}])
    doc = live.build(live.Snapshot(
        now=NOW, tasks=[row(1, "alpha")], entities=entities, events=[event(1, 1, "released", 5)],
        lease_events=[{"at": ago(minutes=20), "key": "gpu:alpha", "kind": "gpu", "host": "alpha", "agent": "alpha",
                       "event": "grant"}]))
    assert [(f["link"], f["object"]) for f in doc["facts"]] == [("queued on", "alpha · local"), ("leased by", "alpha")]


@pytest.mark.parametrize("kind,why,label", [
    ("build", '{"repo":"demo-app-android","ref":"main","kind":"ci"}', "Building Demo App"),
    ("build", '{"repo":"owner/word_list","kind":"xcode"}', "Building Word List"),
    ("build", "by hand", "Building"), ("build", None, "Building"), ("build", '{"repo":5}', "Building"),
    ("build", "[1]", "Building"), ("sim", "a test", "Simulator in use"), ("printer", None, "Printer in use"),
    ("model", "local model", None),
])
def test_a_lease_says_what_the_machine_does(kind, why, label):
    lease = {"key": f"{kind}:box-c", "kind": kind, "host": "box-c", "agent": "beta", "task_id": None,
             "granted_at": ago(minutes=2), "why": why}
    doc = build(leases=[lease])
    host = {h["key"]: h for h in doc["hosts"]}["box-c"]
    assert (host["leased"][0]["work"], host["running"], strip(doc)["Task"]) == (label, 0, 0)


def test_hosts_carry_their_leases_and_the_rules_are_counted():
    leases = [{"key": "gpu:box-c", "kind": "gpu", "host": "box-c", "agent": "beta", "task_id": 1,
               "granted_at": ago(minutes=2)}]
    rules = [{"rule": r, "subject_type": "task", "subject_id": "1", "title": "t", "detail": "d"}
             for r in ("R10", "R8", "R8")]
    doc = build(row(1, "beta", "running"), leases=leases, rules=rules)
    hosts = {h["key"]: h for h in doc["hosts"]}
    assert (hosts["box-b"]["running"], hosts["box-b"]["agents"]) == (1, ["beta"])
    assert hosts["box-c"]["leased"][0]["resource"] == "gpu:box-c"
    assert doc["strip"][-1] == {"kind": "Rule", "value": 3, "names": ["R8", "R10"]}
    assert {s["kind"]: s for s in doc["strip"]}["Host"] == {"kind": "Host", "value": 2, "names": ["box-b", "box-c"],
                                                            "of": 3}


def test_handing_out_is_one_pick_up_on_the_copys_machine():
    tasks = [row(1, status="running"), copy(2, 1, "running")]
    runs = [run(1, 1, "box-a", minutes=30), run(2, 2, "box-b", minutes=29)]
    assert [f["machine"] for f in build(*tasks, runs=runs)["facts"]] == ["box-b"]
    runs[0] = run(1, 1, "box-a", minutes=50)  # work on the main task itself, long before the copy
    assert [f["machine"] for f in build(*tasks, runs=runs)["facts"]] == ["box-b", "box-a"]


def test_an_epics_run_is_no_fact():
    assert build(row(1, kind="epic", status="running"), runs=[run(1, 1)])["facts"] == []


def test_only_the_newest_lease_of_a_resource_is_a_fact_and_models_are_none():
    def lease(key, kind, minutes):
        return {"at": ago(minutes=minutes), "key": key, "kind": kind, "host": "box-b",
                "agent": "beta", "event": "grant"}
    doc = build(lease_events=[lease("build:box-b.1", "build", 9), lease("build:box-b.1", "build", 3),
                              lease("model:box-b", "model", 1)])
    assert [(f["subject"], f["at"]) for f in doc["facts"]] == [("build:box-b.1", live.iso(ago(minutes=3)))]


def test_a_loaded_model_does_not_make_a_machine_busy():
    doc = build(leases=[{"key": "model:box-c", "kind": "model", "host": "box-c", "agent": "beta", "task_id": None,
                         "granted_at": ago(hours=9)}])
    assert (strip(doc)["Host"], strip(doc)["Resource"]) == (0, 1)


def test_no_rows_at_all():
    doc = live.build(live.Snapshot(now=NOW))
    assert [s["kind"] for s in doc["strip"]] == list(live.STRIP_KINDS)
    assert {s["value"] for s in doc["strip"]} == {0}
    assert doc["cards"] == doc["facts"] == doc["hosts"] == doc["people"] == []


def test_facts_name_the_machine_of_the_run_and_a_taken_lease():
    doc = build(row(1, status="running"), copy(2, 1, "blocked"), events=[event(1, 2, "blocked", 5)],
                runs=[run(1, 2, "box-c", ended=ago(minutes=5), minutes=90)],
                lease_events=[{"at": ago(minutes=1), "key": "gpu:box-b", "kind": "gpu", "host": "box-b",
                               "agent": "beta", "event": "take"}])
    assert [(f["link"], f["machine"]) for f in doc["facts"]] == [("taken over by", "box-b"), ("blocked on", "box-c")]


# -- database -----------------------------------------------------------------------------------
@pytest.fixture
def database(db, schema, test_dsn):
    db.execute("TRUNCATE agent_task_runs, resource_events CASCADE")
    db.execute("DELETE FROM resource_requests")
    d = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield d
    d.close()


def insert(db, id, assignee, status="queued", parent=None):
    db.execute("INSERT INTO agent_tasks (id, created_by, assignee, title, brief, status, parent_id, updated_at)"
               " VALUES (%s, 'alpha', %s, %s, '', %s, %s, now())", (id, assignee, f"Job {id}", status, parent))


def test_an_empty_database(database):
    doc = live_db.LiveStore(database).data()
    assert doc["cards"] == doc["facts"] == doc["people"] == []
    assert strip(doc)["Task"] == 0
    assert doc["version"].startswith("0.0.0.")


def test_reads_fold_run_and_lease_and_the_version_moves(database, db):
    insert(db, 1, "alpha-main", "running")
    insert(db, 2, "beta", "running", parent=1)
    now = [0.0]
    store = live_db.LiveStore(database, clock=lambda: now[0])
    first = store.data()
    db.execute("SELECT run_begin(2, 'beta', 'local Qwen on beta', 'box-b', '{}'::jsonb)")
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, detail) VALUES (2, 'beta', 'claimed', '')")
    db.execute("SELECT * FROM res_request('gpu:alpha', 'beta', 'job-2')")
    assert store.data() is first  # within the version's second: no second read
    now[0] = live_db.VERSION_TTL_S
    second = store.data()
    assert second["version"] != first["version"]
    card = cards(second)[1]
    assert (card["copy_id"], card["state"], card["machine"], card["model"]) == (2, "running", "box-b", "local")
    assert strip(second)["Resource"] == 1
    assert sorted(f["link"] for f in second["facts"]) == ["leased by", "picked up by"]
    now[0] += live_db.DATA_TTL_S
    assert store.data() is not second  # the clock alone refreshes an old copy


def test_a_comment_on_the_queued_main_row_ends_quiet(database, db):
    insert(db, 1, "alpha-main")
    insert(db, 2, "beta", "running", parent=1)
    db.execute("UPDATE agent_tasks SET updated_at = now() - interval '9 hours'")
    assert cards(live_db.LiveStore(database).data())[1]["quiet"] is True
    db.execute("SELECT note_add('owner', 'still going?', NULL, 1)")
    db.execute("DELETE FROM agent_task_events")  # the comment alone must count
    assert cards(live_db.LiveStore(database).data())[1]["quiet"] is False


def test_one_store_per_database(database):
    assert live_db.store(database) is live_db.store(database)


def test_card_since_for_every_state_and_edge_case():
    t0 = NOW - dt.timedelta(hours=4)
    t_rel = NOW - dt.timedelta(hours=3)
    t_claim1 = NOW - dt.timedelta(hours=2, minutes=30)
    t_requeue = NOW - dt.timedelta(hours=2)
    t_claim2 = NOW - dt.timedelta(hours=1, minutes=30)
    t_run = NOW - dt.timedelta(minutes=45)
    t_block = NOW - dt.timedelta(minutes=20)
    t_review = NOW - dt.timedelta(minutes=15)
    t_done = NOW - dt.timedelta(minutes=10)

    snap = live.Snapshot(
        now=NOW,
        entities=ENTITIES,
        tasks=[
            row(1, "alpha-main", "queued"),  # waiting: last released
            row(2, "beta", "running"),  # running with open run
            row(3, "beta", "running"),  # running without run, second attempt after requeue
            row(4, "alpha-main", "blocked"),  # blocked
            row(5, "alpha-main", "queued"),  # main for review
            copy(6, 5, "done", "beta"),  # folded lane copy -> review
            row(7, "alpha-main", "done"),  # done
            row(8, "alpha-main", "queued"),  # waiting with no events -> null
        ],
        runs=[run(10, 2, started_at=t_run)],
        events=[{"id": 99, "task_id": 7, "at": t_done, "kind": "done"}],
        state_events=[
            {"id": 1, "task_id": 1, "at": t0, "kind": "created"},
            {"id": 2, "task_id": 1, "at": t_rel, "kind": "released"},
            {"id": 3, "task_id": 3, "at": t0, "kind": "created"},
            {"id": 4, "task_id": 3, "at": t_claim1, "kind": "claimed"},
            {"id": 5, "task_id": 3, "at": t_requeue, "kind": "requeued"},
            {"id": 6, "task_id": 3, "at": t_claim2, "kind": "started"},
            {"id": 7, "task_id": 3, "at": t_run, "kind": "running"},
            {"id": 8, "task_id": 4, "at": t_block, "kind": "failed"},
            {"id": 9, "task_id": 6, "at": t_review, "kind": "done"},
            {"id": 10, "task_id": 7, "at": t_done, "kind": "done"},
        ],
    )
    by_id = cards(live.build(snap))
    assert by_id[1]["since"] == live.iso(t_rel)
    assert by_id[2]["since"] == live.iso(t_run)
    assert by_id[3]["since"] == live.iso(t_claim2)
    assert by_id[4]["since"] == live.iso(t_block)
    assert by_id[5]["since"] == live.iso(t_review)
    assert by_id[7]["since"] == by_id[7]["done_at"] == live.iso(t_done)
    assert by_id[8]["since"] is None


# -- routes -------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/live/data", "/live/version"])
def test_login_redirect_for_a_public_peer_and_200_at_home(database, tmp_path, monkeypatch, path):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_OPEN_LAN", "1")
    app = create_app()
    app.state.db = database
    public = TestClient(app, client=PUBLIC).get(path, follow_redirects=False)
    assert public.status_code == 303 and public.headers["location"].startswith("/login")
    home = TestClient(app, client=LAN).get(path, follow_redirects=False)
    assert home.status_code == 200
    assert home.json()["version"]
    assert home.headers["cache-control"] == "no-store"


def test_the_router_reuses_the_pool(database):
    app = create_app()
    app.state.db = database
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    client = TestClient(app)
    assert client.get("/live/data").json()["version"] == client.get("/live/version").json()["version"]


# -- the names on the tiles (docs/PAGES.md "Name line per tile") ----------------------------------
def test_every_tile_has_a_list_of_names_and_none_is_empty_text():
    doc = live.build(live.Snapshot(now=NOW))
    assert all(s["names"] == [] for s in doc["strip"])
    assert not any("broken" in s for s in doc["strip"])


NAMED = live.Entities(
    agents=[agent("alpha", runs_on="box-a", dispatches=True, main=True),
            agent("alpha-main", kind="lane", host_key="alpha"),
            {**agent("beta", runs_on="box-b"), "label": "Beta Bot"}, agent("gamma", runs_on="box-c"),
            agent("owner", kind="human")],
    hosts=[{"key": "box-b", "label": "Studio", "role": "lane", "power": "always_on"},
           {"key": "box-c", "label": "Attic", "role": "lane", "power": "always_on"}],
    people=ENTITIES.people,
    workers=[{"label": "local Qwen on beta", "agent_key": "beta"}, {"label": "Claude Code Sonnet", "agent_key": None}],
    models=ENTITIES.models,
)


def named(*tasks, **kw):
    kw.setdefault("runs", [run(1, 1, "box-b", worker="local Qwen on beta"), run(2, 2, "box-c")])
    return live.build(live.Snapshot(now=NOW, tasks=list(tasks), entities=NAMED, **kw))


def test_worker_shows_the_label_of_its_finance_lane():
    """A worker of the main lane is a Finance lane with a label of its own; other workers keep their wording."""
    entities = replace(ENTITIES, fin_lanes=[{"key": "alpha main (Opus)", "label": "Headquarters (Opus)"}])
    doc = live.build(live.Snapshot(now=NOW, entities=entities, tasks=[
        row(1, status="running", worker="alpha main (Opus)", started_at=ago(minutes=5)),
        row(2, "beta", "running", worker="local Qwen on beta", started_at=ago(minutes=5))]))
    assert names(doc)["Worker"] == ["Headquarters (Opus)", "local Qwen on beta"]


def test_person_names_how_long_the_oldest_item_has_waited():
    def waiting(id, **kw):
        return row(id, "owner", updated_at=NOW - dt.timedelta(**kw))

    assert names(build(waiting(1, days=11, hours=3), waiting(2, hours=2)))["Person"] == ["oldest 11 d"]
    assert names(build(waiting(1, hours=5)))["Person"] == ["oldest 5 h"]
    assert names(build(waiting(1, minutes=20)))["Person"] == ["oldest 20 min"]
    assert names(build(waiting(1, seconds=5)))["Person"] == ["oldest 1 min"]
    assert names(build(row(1, status="running")))["Person"] == []


def test_project_task_lane_worker_and_model_name_what_is_busy_by_their_labels():
    doc = named(row(1, "beta", "running", project="zeta-app", worker="local Qwen on beta"),
                row(2, "gamma", "running", project="Alpha-app"), row(3, "gamma", "waiting", project="idle-app"))
    assert strip(doc)["Task"] == 2
    got = names(doc)
    assert (got["Project"], got["Task"]) == (["Alpha-app", "zeta-app"], ["#1", "#2"])
    assert got["Lane"] == ["Beta Bot", "gamma"]
    assert (got["Worker"], got["Model"]) == (["Claude Code Sonnet", "local Qwen on Beta Bot"],
                                             ["Claude Sonnet", "Local model"])


def test_a_name_appears_once_when_the_value_counts_it_once():
    doc = named(row(1, "beta", "running"), row(2, "beta", "running"))
    got = names(doc)
    assert (strip(doc)["Lane"], got["Lane"], strip(doc)["Task"], got["Task"]) == (1, ["Beta Bot"], 2, ["#1", "#2"])


def test_one_name_and_none():
    one = named(row(1, "beta", "running", project="demo-app"))
    assert (strip(one)["Project"], names(one)["Project"], names(one)["Task"]) == (1, ["demo-app"], ["#1"])
    none = named(row(1, "beta", "waiting"))
    assert all(names(none)[k] == [] for k in ("Project", "Task", "Lane", "Worker", "Model", "Host"))


def test_agent_says_how_many_are_at_work_and_nothing_when_none_is():
    assert names(named(row(1, "beta", "running"), row(2, "alpha-main", "running"), row(3, "beta", "running"))
                 )["Agent"] == ["2 at work"]
    assert names(named(row(1, "beta", "running")))["Agent"] == ["1 at work"]
    assert names(named(row(1, "beta", "waiting")))["Agent"] == []
    assert strip(named())["Agent"] == 3  # registered agents, not those at work


def test_host_names_the_busy_machines_with_their_labels():
    doc = named(row(1, "beta", "running"), leases=[held("sim:box-c", "sim", "box-c"),
                                                    held("model:box-a", "model", "box-a")])
    assert (strip(doc)["Host"], names(doc)["Host"]) == (2, ["Attic", "Studio"])  # the loaded model alone: not busy


@pytest.mark.parametrize("kinds,words", [
    ([], []),
    (["sim"], ["1 sim"]),
    (["model", "model", "sim"], ["2 models", "1 sim"]),
    (["gpu", "sim", "emulator", "emulator", "chrome", "chrome"], ["2 chrome", "2 emulators", "1 gpu", "1 sim"]),
])
def test_resource_counts_each_kind_held(kinds, words):
    doc = build(leases=[held(f"{k}:{i}", k) for i, k in enumerate(kinds)])
    assert (strip(doc)["Resource"], names(doc)["Resource"]) == (len(kinds), words)


def test_evidence_names_each_pull_request_once_newest_first():
    def pull(n):
        return f"https://example.test/acme/demo-app/pull/{n}"

    tasks = [row(1, status="done", result_url=pull(7)), row(2, status="done", result_url=pull(8)),
             row(3, status="done", result_url=pull(8)), row(4, status="done", result_url="https://example.test/x")]
    events = [event(1, 1, "done", 30), event(2, 2, "done", 10), event(3, 3, "done", 20), event(4, 4, "done", 5)]
    doc = build(*tasks, events=events)
    assert (strip(doc)["Evidence"], names(doc)["Evidence"]) == (2, ["demo-app PR #8", "demo-app PR #7"])
    assert names(build(tasks[0], events=events[:1]))["Evidence"] == ["demo-app PR #7"]


def test_rule_names_the_broken_rules_once_in_order():
    doc = build(rules=broken("R10", "R8", "R8", "R2"))
    assert (strip(doc)["Rule"], names(doc)["Rule"]) == (4, ["R2", "R8", "R10"])
    assert (strip(build(rules=broken("R3")))["Rule"], names(build(rules=broken("R3")))["Rule"]) == (1, ["R3"])
    assert names(build())["Rule"] == []


def test_a_running_card_carries_the_expected_time_of_its_working_row():
    expected = {2: {"adjusted_typical_minutes": Decimal("12.04"), "adjusted_limit_minutes": Decimal("45")},
                3: {"adjusted_typical_minutes": Decimal("90"), "adjusted_limit_minutes": None}}
    found = cards(build(row(1, status="running"), copy(2, 1, "running"), row(3, "beta", "running"),
                        row(4, "beta", "running"), row(5, "beta", "blocked"),
                        predictions={**expected, 1: expected[3], 5: expected[2]}))
    times = {i: (c["typical_minutes"], c["limit_minutes"]) for i, c in found.items()}
    assert times == {1: (12.0, 45.0),      # the lane copy does the work, so the main row's own does not count
                     3: (90.0, None),      # an adjustment can set the typical time alone
                     4: (None, None),      # no prediction
                     5: (None, None)}      # not running


def predicted_card(database, db):
    insert(db, 1, "alpha-main", "running")
    insert(db, 2, "beta", "running", parent=1)
    db.execute("INSERT INTO task_time_predictions (task_id, model, typical_minutes, limit_minutes, similar_tasks,"
               " basis, version) VALUES (2, 'sonnet', 20, 50, 30, 'table', 'v1')")
    card = cards(live_db.LiveStore(database).data())[1]
    return card["typical_minutes"], card["limit_minutes"]


def test_the_expected_time_is_read_with_its_adjustment(database, db):
    assert predicted_card(database, db) == (20.0, 50.0)
    db.execute("SELECT time_adjust('owner', 'slower than usual', p_task => 1, p_factor => 2)")  # on the main task
    card = cards(live_db.LiveStore(database).data())[1]
    assert (card["typical_minutes"], card["limit_minutes"]) == (40.0, 100.0)


def test_a_failed_read_of_the_predictions_leaves_the_page_as_it_was(database, db, monkeypatch):
    monkeypatch.setattr(live_db, "PREDICTION_QUERY", "SELECT t.id AS task_id FROM no_such_table t")
    assert predicted_card(database, db) == (None, None)
