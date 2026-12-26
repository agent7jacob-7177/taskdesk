"""The app side of the entity registry (task 1655, docs/ENTITIES.md f): loading, the 60-second cache, the empty
registry, the owner's state before and after 031, and the settings the app takes from the registry."""
import threading
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from registry_example import EXAMPLE, FIN

from taskdesk import auth, deps, finance, registry
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.registry import EMPTY, OWNER_STATE, Person, Registry, RegistryCache

# ── loading ────────────────────────────────────────────────────────────────

def test_load_reads_the_example_seed_exactly(db):
    reg = registry.load(db)
    assert reg.people == EXAMPLE.people
    assert reg.agents == EXAMPLE.agents  # sort order
    assert reg.flow_lanes == EXAMPLE.flow_lanes
    assert reg.fin_lanes == EXAMPLE.fin_lanes
    assert set(reg.workers) == set(EXAMPLE.workers)
    assert reg.quota_providers == EXAMPLE.quota_providers
    assert reg.settings == EXAMPLE.settings


def test_example_invariants():
    reg = EXAMPLE
    assert reg.owner.key == "owner" and reg.owner_name == "Alex" and reg.login_user == "owner"
    assert reg.main.key == "alpha" and reg.main_name == "alpha · main"
    assert reg.upload_hosts == ("alpha", "beta", "gamma", "delta")
    assert reg.dispatchers == ("alpha", "beta", "gamma", "delta")
    assert [a.key for a in reg.calendar_lanes] == ["alpha-main", "beta", "gamma", "delta", "owner"]
    assert all(0 <= a.colour_slot <= 7 for a in reg.agents) and all(0 <= f.colour_slot <= 7 for f in reg.fin_lanes)
    assert sum(f.is_other for f in reg.fin_lanes) == 1 and not reg.empty


def test_finance_lanes_of_the_example():
    assert FIN.lanes[:3] == ("Claude Code Opus", "Claude Code Sonnet", "Local Qwen")
    assert FIN.other == "Other / unattributed" and FIN.all[-1] == FIN.other
    assert FIN.ladder == ("Local Qwen", "Claude Code Sonnet", "Claude Code Opus")
    assert FIN.pool == ("Claude Code Opus", "Claude Code Sonnet")
    assert FIN.zero == ("Local Qwen", "Gemini (Antigravity)")
    assert FIN.unmeasured == ("alpha main (Opus)", "alpha subagent (Opus)")
    assert FIN.quota == FIN.pool + FIN.unmeasured
    assert FIN.slug == {"Local Qwen": "local", "Claude Code Sonnet": "sonnet", "Claude Code Opus": "opus"}
    assert (FIN.owner, FIN.main) == ("Alex", "alpha · main")


def test_empty_registry_defaults():
    assert EMPTY.empty and EMPTY.owner is None and EMPTY.main is None
    assert EMPTY.owner_name == "the owner" and EMPTY.main_name == "Main agent"
    assert EMPTY.owner_states == (OWNER_STATE,) and EMPTY.upload_hosts == () and EMPTY.login_user is None
    lanes = finance.lanes_of(EMPTY)
    assert lanes.lanes == () and lanes.all == ("Other",) and lanes.ladder == () and lanes.rung(0) == ""


def test_main_name_is_the_interactive_lanes_label_else_the_main_agents_key():
    lane = next(a for a in EXAMPLE.agents if a.kind == "lane")
    renamed = replace(EXAMPLE, agents=tuple(replace(a, label="Headquarters") if a is lane else a
                                            for a in EXAMPLE.agents))
    assert renamed.main_name == "Headquarters"
    without = replace(EXAMPLE, agents=tuple(replace(a, label="Anvil") for a in EXAMPLE.agents if a is not lane))
    assert without.main_name == "alpha"


def test_label_of_an_assignee_a_lane_or_a_worker():
    reg = replace(EXAMPLE, agents=tuple(replace(a, label="Birch") if a.key == "beta" else a for a in EXAMPLE.agents),
                  fin_lanes=tuple(replace(f, label="Home model") if f.key == "Local Qwen" else f
                                  for f in EXAMPLE.fin_lanes))
    assert reg.label("beta") == "Birch" and reg.label("owner") == "Alex"
    assert reg.label("Local Qwen") == "Home model"
    assert reg.label("local Qwen on beta") == "local Qwen on Birch"  # a worker names its agent
    assert reg.label("beta-2 on xbeta") == "beta-2 on xbeta"  # only whole keys
    assert reg.label("somebody") == "somebody" and reg.label(None) == "" and reg.label("") == ""


def test_a_machine_and_a_signer_are_not_named_after_a_lane():
    """An agent's key also names its machine, and it signs with that key whichever of its lanes worked."""
    reg = replace(EXAMPLE, hosts={"alpha": "alpha"},
                  agents=tuple(replace(a, label="alpha · local") if a.key == "alpha" else a for a in EXAMPLE.agents))
    assert reg.label("alpha") == "alpha · local" and reg.host_label("alpha") == "alpha"
    assert reg.label("local Qwen on alpha") == "local Qwen on alpha"  # a worker names the machine it runs on
    subagent = next(f for f in reg.fin_lanes if f.key.startswith("alpha subagent"))
    assert subagent.label == subagent.key and reg.label(subagent.key) == subagent.key  # a label that equals its key
    assert reg.host_label("alpha-main") == reg.label("alpha-main") and reg.host_label("owner") == "Alex"
    assert reg.host_label(None) == ""


def test_owner_states_cover_both_view_values():
    reg = Registry(people=(Person("zed", "Zed", "owner"),))
    assert reg.owner_states == ("needs owner", "needs zed")
    assert EXAMPLE.owner_states == ("needs owner",)  # the owner key is "owner": one value


# ── the cache ──────────────────────────────────────────────────────────────

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_cache_keeps_a_copy_for_the_ttl_and_reloads_after_it():
    clock, calls = Clock(), []
    cache = RegistryCache(lambda: calls.append(1) or EXAMPLE, ttl=60, clock=clock)
    assert cache.get() is EXAMPLE and cache.get() is EXAMPLE and len(calls) == 1
    clock.t += 59
    cache.get()
    assert len(calls) == 1
    clock.t += 2
    cache.get()
    assert len(calls) == 2


def test_failed_reload_keeps_the_last_good_copy(caplog):
    clock, answers = Clock(), [EXAMPLE, RuntimeError("db down")]

    def loader():
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    cache = RegistryCache(loader, ttl=60, clock=clock)
    assert cache.get() is EXAMPLE
    clock.t += 61
    assert cache.get() is EXAMPLE
    assert "keeping the last good copy" in caplog.text


def test_failed_first_load_starts_empty_and_retries_after_the_ttl(caplog):
    clock, answers = Clock(), [RuntimeError("no tables"), EXAMPLE]

    def loader():
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    cache = RegistryCache(loader, ttl=60, clock=clock)
    assert cache.get() is EMPTY and "starting empty" in caplog.text
    assert cache.get() is EMPTY  # no retry inside the TTL
    clock.t += 61
    assert cache.get() is EXAMPLE


def test_one_reload_at_a_time():
    clock, started, release, calls = Clock(), threading.Event(), threading.Event(), []
    cache = RegistryCache(lambda: calls.append(1) or EXAMPLE, ttl=60, clock=clock)
    cache.get()

    def slow():
        calls.append(1)
        started.set()
        release.wait(5)
        return replace(EXAMPLE, settings={"site_label": "new"})

    cache._loader = slow
    clock.t += 61
    worker = threading.Thread(target=cache.get)
    worker.start()
    assert started.wait(5)
    assert cache.get() is EXAMPLE  # another request meanwhile: the copy it had, no second reload
    release.set()
    worker.join(5)
    assert len(calls) == 2 and cache.get().setting("site_label") == "new"


# ── the app ────────────────────────────────────────────────────────────────

@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema))
    yield database
    database.close()


@pytest.fixture
def app(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps.require_login] = lambda: "owner"
    return application


def test_settings_fall_back_to_the_registry(data, monkeypatch):
    assert data.actor == "owner" and data.dispatchers == ("alpha", "beta", "gamma", "delta")
    monkeypatch.setattr(data, "settings", replace(data.settings, actor="someone", dispatchers=("x",)))
    assert data.actor == "someone" and data.dispatchers == ("x",)


def test_unset_environment_leaves_the_settings_empty(monkeypatch):
    monkeypatch.delenv("TASKDESK_ACTOR", raising=False)
    monkeypatch.delenv("TASKDESK_DISPATCHERS", raising=False)
    s = Settings()
    assert s.actor is None and s.dispatchers is None


def test_get_registry_and_page_context(app):
    with TestClient(app) as client:  # the lifespan loads the registry at start-up
        html = client.get("/graph/now").text
    assert "<title>alpha · main now · Graph · Task Desk</title>" in html
    assert 'id="registry-empty"' not in html


def test_login_user_and_site_label_come_from_the_registry(app, data):
    client = TestClient(app)
    html = client.get("/login").text
    assert "demo · home network" in html

    class Req:
        def __init__(self, application):
            self.app = application

    assert auth.login_user(Req(app)) == "owner"
    seeded = data.reg
    data.registry_cache = RegistryCache(lambda: replace(seeded, settings={}))
    assert auth.login_user(Req(app)) == "owner"  # no login_user: the owner's key
    data.registry_cache = RegistryCache(lambda: EMPTY)
    assert auth.login_user(Req(app)) == "owner"  # nothing at all: "owner"


def test_empty_registry_banner_and_behaviour(app, data, db):
    data.registry_cache = RegistryCache(lambda: EMPTY)
    db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief) VALUES ('x', 'alpha', 't', 'b')")
    client = TestClient(app)
    for path in ("/board", "/list", "/graph/now", "/graph/clock", "/calendar", "/calendar/agenda",
                 "/finance", "/finance/risk", "/finance/paths", "/scheduled", "/projects"):
        page = client.get(path)
        assert page.status_code == 200, path
        assert 'id="registry-empty"' in page.text and "db/apply.py --seed db/seed/example" in page.text, path
    assert "<title>Main agent now · Graph" in client.get("/graph/now").text
    assert data.actor == "owner"  # TASKDESK_ACTOR unset, no owner: "owner"
    # no upload hosts: every token is refused
    upload = client.post("/api/tasks/1/attachments", headers={"Authorization": "Bearer x"})
    assert upload.status_code == 401


def test_unreadable_registry_starts_empty(app, data):
    def broken():
        raise RuntimeError("relation entity_people does not exist")

    data.registry_cache = RegistryCache(broken)
    assert TestClient(app).get("/board").status_code == 200
    assert data.reg is EMPTY


# ── the owner's state before and after 031 ─────────────────────────────────

@pytest.fixture
def before_031(db):
    """agent_task_dash as it was before 031: the owner's state is 'needs <owner key>'. The owner is 'zed' here, so
    the old value ('needs zed') differs from the new one."""
    old = db.execute("SELECT pg_get_viewdef('agent_task_dash'::regclass) AS d").fetchone()["d"]
    pre = old.replace("'needs owner'::text", "('needs '::text || t.assignee)")
    assert pre != old
    db.execute(f"CREATE OR REPLACE VIEW agent_task_dash AS {pre}")  # noqa: S608 the view's own definition
    db.execute("UPDATE entity_people SET role = 'member' WHERE key = 'owner'")
    db.execute("INSERT INTO entity_people (key, display, role) VALUES ('zed', 'Zed', 'owner')")
    try:
        yield
    finally:
        db.execute(f"CREATE OR REPLACE VIEW agent_task_dash AS {old}")  # noqa: S608
        db.execute("DELETE FROM entity_people WHERE key = 'zed'")
        db.execute("UPDATE entity_people SET role = 'owner' WHERE key = 'owner'")


def _owner_zed(data):
    seeded = data.reg
    zed = replace(seeded, people=(Person("zed", "Zed", "owner"),))
    data.registry_cache = RegistryCache(lambda: zed)


@pytest.mark.parametrize("old_value", [False, True])
def test_both_state_values_render_the_same(app, data, db, request, old_value):
    if old_value:
        request.getfixturevalue("before_031")
        _owner_zed(data)
        owner = "zed"
    else:
        owner = "owner"
    for i in range(2):
        data.create({"title": f"for the owner {i}", "assignee": owner})
    data.create({"title": "for an agent", "assignee": "alpha"})
    state = db.execute("SELECT DISTINCT state FROM agent_task_dash WHERE assignee = %s", (owner,)).fetchone()["state"]
    assert state == ("needs zed" if old_value else "needs owner")
    assert data.needs_count() == 2
    assert data.counts(Filters())["needs"] == 2
    assert [r["state"] for r in data.tasks(Filters(state="needs"))] == [OWNER_STATE, OWNER_STATE]
    assert len(data.board(Filters())["needs"]) == 2
    client = TestClient(app)
    html = client.get("/list?state=needs").text
    assert "for the owner 0" in html and "for the owner 1" in html and "for an agent" not in html
    assert 'class="tab" aria-current="page"' in html or "Needs you" in html
    from taskdesk.flow_db import FlowStore
    assert FlowStore(data).strip()["needs"] == 2


def test_registry_names_render_on_every_page(app, data, db):
    """No template leaves a registry name unrendered ({{ ... }} inside a macro's string argument stays literal)."""
    db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief) VALUES ('x', 'alpha', 't', 'b')")
    client = TestClient(app)
    for path in ("/board", "/list", "/graph", "/graph/now", "/graph/clock",
                 "/graph/clock/wall", "/calendar", "/calendar/agenda", "/finance", "/finance/risk", "/finance/paths",
                 "/scheduled", "/login"):
        page = client.get(path)
        assert page.status_code == 200 and "{{" not in page.text and "reg." not in page.text, path
