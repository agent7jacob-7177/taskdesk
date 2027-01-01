"""The demo data set (db/seed/demo, task 1709): it loads, its anchors resolve and every screen has content.

It loads into its own throwaway schema (built like conftest's, same name pattern, so a leftover is cleared the same
way): the rows and registry changes would get in the way of the other tests in the shared one."""
import datetime as dt
import hashlib
import html
import re
import shutil
from zoneinfo import ZoneInfo

import pytest
from conftest import DB_DIR, SCHEMA, SQL_DIR, SQL_FILES, _connect, get_dsn
from fastapi.testclient import TestClient
from psycopg import sql

from taskdesk import deps, live, live_db
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

DEMO = DB_DIR / "seed" / "demo"
DEMO_SCHEMA = f"taskdesk_test_{SCHEMA.split('_')[2]}_{int(SCHEMA.split('_')[3]) + 1}"
ANCHORS = dict(re.findall(r"^anchor: (.+?) = (.+?)\s*$", (DEMO / "README.md").read_text(), re.M))

STATUSES = {"done": 98, "running": 9, "queued": 20, "hold": 24, "failed": 3, "blocked": 3, "cancelled": 4}
ROWS = {"agent_tasks": 161, "agent_task_events": 465, "agent_task_deps": 7, "agent_task_runs": 55,
        "agent_notes": 19, "agent_project_events": 8, "agent_projects": 7, "agent_task_attachments": 3,
        "agent_schedules": 14, "agent_schedule_hosts": 6, "fin_ledger": 7, "agent_heartbeats": 1, "resources": 5,
        "entity_services": 5, "entity_service_hosts": 8, "entity_service_deps": 3}

TODAY = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
SCREENS = ["/board", "/list", "/live", "/task/{task}", "/task/{question task}", "/projects", "/project/{project}",
           "/graph/now", "/graph/clock", "/graph/clock/wall", "/calendar",
           f"/calendar/week/{TODAY}", f"/calendar/day/{TODAY}", "/calendar/agenda", "/scheduled", "/scheduled/{job}",
           "/finance",
           "/finance/planned", "/task/{task}/attachments", "/notes/task/{task}",
           "/notes/project/{project}"]


@pytest.fixture(scope="module")
def demo(schema):
    """A connection into a schema holding the demo seed, loaded as db/apply.py --seed does: every file, in order."""
    ident = sql.Identifier(DEMO_SCHEMA)
    with _connect() as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
        try:
            conn.execute(sql.SQL("SET search_path TO {}").format(ident))
            for name in SQL_FILES:
                conn.execute((SQL_DIR / name).read_text())
            for path in sorted(DEMO.glob("*.sql")):
                conn.execute(path.read_text())
            yield conn
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


@pytest.fixture(scope="module")
def client(demo, tmp_path_factory):
    store = tmp_path_factory.mktemp("attachments")
    for source in (DEMO / "attachments").iterdir():
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        (store / digest[:2]).mkdir(exist_ok=True)
        shutil.copy(source, store / digest[:2] / digest)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path_factory.mktemp("config")))
        patch.setenv("TASKDESK_ATTACH_DIR", str(store))
        patch.setenv("TASKDESK_PROMETHEUS_URL", "http://127.0.0.1:9")  # nothing listens: no quota readings
        patch.setenv("TASKDESK_GRAFANA_FALLBACK_URL", "")
        database = Database(Settings(dsn=get_dsn(), schema=DEMO_SCHEMA, actor="owner"))
        app = create_app()
        app.state.db = database
        app.dependency_overrides[deps.require_login] = lambda: "owner"
        yield TestClient(app)
        database.close()


def page(client, template):
    url = template
    for name, value in ANCHORS.items():
        url = url.replace("{" + name + "}", value)
    response = client.get(url)
    assert response.status_code == 200, url
    return response.text


def plain(markup):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def empty_states(markup):
    """The text of every empty state: the empty_state macro, Finance's blocks and the short "No ..." lines."""
    blocks = re.findall(r'<div class="(?:empty|empty-st)">(.*?)</div>', markup, re.S)
    lines = [m for m in re.findall(r'<(?:p|em) class="(?:none|pl-r pl-empty)"[^>]*>(.*?)</(?:p|em)>', markup, re.S)
             if re.match(r"\s*(No |Nothing|There is no)", m)]
    return [plain(x) for x in blocks + lines]


def test_every_example_seed_file_is_linked():
    for source in (DB_DIR / "seed" / "example").glob("*.sql"):
        assert (DEMO / source.name).resolve() == source.resolve(), source.name


def test_row_counts(demo):
    found = {r["status"]: r["n"] for r in demo.execute(
        "SELECT status, count(*) AS n FROM agent_tasks GROUP BY status").fetchall()}
    assert found == STATUSES
    for table, expected in ROWS.items():
        n = demo.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(table))).fetchone()["n"]
        assert n == expected, table
    # Flow rows that would lie in the future are left out, so the number depends on the hour of the load.
    assert demo.execute("SELECT count(*) AS n FROM agent_flow_events").fetchone()["n"] > 300


def test_nothing_is_dated_in_the_future(demo):
    for table, column in (("agent_task_events", "at"), ("agent_tasks", "created_at"), ("agent_tasks", "updated_at"),
                          ("agent_notes", "created_at"), ("agent_project_events", "at"), ("agent_flow_events", "at"),
                          ("agent_task_attachments", "added_at"), ("agent_task_runs", "ended_at")):
        late = demo.execute(sql.SQL("SELECT count(*) AS n FROM {} WHERE {} > now()").format(
            sql.Identifier(table), sql.Identifier(column))).fetchone()["n"]
        assert late == 0, f"{table}.{column}"


def test_no_task_sits_unnoticed(demo):
    assert demo.execute("SELECT subject_id, detail FROM rule_violations WHERE rule = 'R10'").fetchall() == []


def test_the_owner_has_items_and_some_hold_up_work(demo):
    """Tasks: at least 4 items for the owner, 2 or more of them with other open tasks waiting, one open question."""
    open_after = ("EXISTS (SELECT 1 FROM agent_task_deps d JOIN agent_tasks w ON w.id = d.task_id"
                  " WHERE d.depends_on = t.id AND w.status NOT IN ('done', 'cancelled'))")
    tasks = demo.execute(f"SELECT {open_after} AS holds FROM agent_tasks t"  # noqa: S608 - fixed text
                         " WHERE t.assignee = 'owner' AND t.status = 'queued'").fetchall()
    questions = demo.execute(f"SELECT {open_after} AS holds FROM agent_notes n JOIN agent_tasks t"  # noqa: S608
                             " ON t.id = n.task_id WHERE n.kind = 'ask' AND n.state = 'question'").fetchall()
    assert len(questions) == 1
    items = tasks + questions
    assert len(items) >= 4
    assert sum(r["holds"] for r in items) >= 2
    coming = demo.execute("SELECT count(*) AS n FROM agent_tasks WHERE assignee = 'owner' AND status = 'hold'"
                          " AND start_after > now() AND due_at IS NOT NULL").fetchone()["n"]
    assert coming >= 3


def test_live_has_every_state_on_three_machines(demo):
    database = Database(Settings(dsn=get_dsn(), schema=DEMO_SCHEMA, actor="owner"))
    try:
        found = live.build(live_db.LiveStore(database).snapshot(dt.datetime.now(dt.UTC)))
    finally:
        database.close()
    machines = {"demo-gpu-01", "demo-nfs-01", "demo-compute-01"}

    def on(state, quiet=False):
        return {c["machine"] for c in found["cards"] if c["state"] == state and c["quiet"] is quiet}

    assert on("running") == on("running", quiet=True) == on("waiting") == on("review") == machines
    strip = {s["kind"]: s["value"] for s in found["strip"]}
    assert all(strip.values()), strip  # every tile has something to count
    assert [(r["rule"], r["subject_type"]) for r in found["rules"]] == [("R2", "task")]


def test_the_next_14_days_have_starts_and_due_dates(demo):
    for column in ("start_after", "due_at"):
        days = demo.execute(sql.SQL(
            "SELECT count(DISTINCT ({c} AT TIME ZONE 'America/New_York')::date) AS n FROM agent_tasks"
            " WHERE status NOT IN ('done', 'cancelled') AND {c} > now() AND {c} < now() + interval '14 days'"
        ).format(c=sql.Identifier(column))).fetchone()["n"]
        assert days >= 5, column
    today = demo.execute("SELECT count(*) AS n FROM agent_tasks WHERE start_after > now() AND (start_after AT TIME ZONE"
                         " 'America/New_York')::date = (now() AT TIME ZONE 'America/New_York')::date").fetchone()["n"]
    assert today >= 1
    one_day = demo.execute("SELECT count(*) AS n FROM agent_tasks WHERE (start_after AT TIME ZONE 'America/New_York')"
                           "::date = (due_at AT TIME ZONE 'America/New_York')::date").fetchone()["n"]
    assert one_day >= 1


def test_wiki_pins_are_pages_of_the_wiki(demo):
    pins = demo.execute("SELECT value FROM entity_settings WHERE key = 'wiki_pins'").fetchone()["value"].split("\n")
    assert pins
    for path in pins:
        assert (DEMO / "wiki" / path).is_file(), path


def test_anchors_resolve(demo):
    assert set(ANCHORS) == {"task", "question task", "project", "job", "attachment"}

    def one(query, value):
        row = demo.execute(query, (value,)).fetchone()
        assert row, f"{query} {value}"
        return row

    task = int(ANCHORS["task"])
    one("SELECT 1 FROM agent_tasks WHERE id = %s AND status = 'running'", task)
    assert one("SELECT count(*) AS n FROM agent_notes WHERE task_id = %s", task)["n"] >= 3
    assert one("SELECT count(*) AS n FROM agent_task_deps WHERE %s IN (task_id, depends_on)", task)["n"] >= 3
    one("SELECT 1 FROM agent_notes WHERE task_id = %s AND kind = 'ask' AND state = 'question'",
        int(ANCHORS["question task"]))
    one("SELECT 1 FROM agent_notes WHERE project = %s AND task_id IS NULL AND state = 'open'", ANCHORS["project"])
    one("SELECT 1 FROM agent_schedules WHERE id = %s", int(ANCHORS["job"]))
    attached = one("SELECT task_id FROM agent_task_attachments WHERE id = %s", int(ANCHORS["attachment"]))
    assert attached["task_id"] == task


def test_attachment_rows_match_the_files(demo):
    files = {p.name: p.read_bytes() for p in (DEMO / "attachments").iterdir()}
    rows = demo.execute("SELECT name, sha256, size_bytes FROM agent_task_attachments").fetchall()
    assert {r["name"] for r in rows} == set(files)
    for r in rows:
        assert (r["sha256"], r["size_bytes"]) == (hashlib.sha256(files[r["name"]]).hexdigest(), len(files[r["name"]]))


@pytest.mark.parametrize("template", SCREENS)
def test_screen_has_no_empty_state(client, template):
    found = empty_states(page(client, template))
    assert found == []


@pytest.mark.parametrize("template, texts", [
    ("/board", ["alpha asks", "overdue", "Held by hand", "Waiting for another task", "Waiting for a date"]),
    ("/task/{task}", ["Design the sync format", "Offline sync: conflict screen", "Nightly task digest"]),
    ("/task/{task}/attachments", ["Offline sync plan", "Sync test run", "Download"]),
    ("/notes/project/{project}", ["Testers asked for a way to print"]),
    ("/calendar/agenda", ["Overdue", "Release status report"]),
    ("/scheduled", ["the host is asleep", "2 failed in a row", "Agenda"]),
    ("/finance/planned", ["Local Qwen, then Sonnet", "open S tasks from Claude Code Sonnet to Local Qwen first",
                          "usually under"]),
])
def test_screen_shows(client, template, texts):
    shown = plain(page(client, template))
    for text in texts:
        assert text in shown, text


def test_the_walk_seed_adds_what_the_walks_need(demo):
    """tests/e2e/seed.sql (task 887) loads on top of the demo data and holds the states the walks use."""
    seed = (DB_DIR.parent / "tests" / "e2e" / "seed.sql").read_text()

    def count(query):
        return demo.execute(query).fetchone()["n"]

    waits = ("SELECT count(*) AS n FROM agent_task_dash d JOIN agent_task_deps x ON x.depends_on = d.id"
             " WHERE d.state = 'todo' AND d.project IS NOT NULL")
    last_month = ("SELECT count(DISTINCT day) AS n FROM calendar_done_daily("
                  "(date_trunc('month', now() AT TIME ZONE 'America/New_York') - interval '1 month')::date,"
                  " date_trunc('month', now() AT TIME ZONE 'America/New_York')::date)")
    with demo.transaction(force_rollback=True):  # the other tests count the demo rows
        assert count(waits) == 0  # when the demo data gets one, the seed no longer needs its own
        demo.execute(seed)
        assert count(waits) == 1
        assert count(last_month) >= 4
        assert count("SELECT count(*) AS n FROM agent_tasks WHERE project = 'taskdesk' AND status = 'queued'") == 1
        assert count("SELECT count(*) AS n FROM agent_task_events WHERE at > now()") == 0
    assert count("SELECT count(*) AS n FROM agent_projects WHERE key = 'taskdesk'") == 0


def test_three_wiki_pages_with_links(demo):
    pages = demo.execute("SELECT p.path, count(l.key) AS n FROM entity_pages p"
                         " LEFT JOIN entity_page_links l USING (path) GROUP BY p.path").fetchall()
    assert len(pages) == 3 and all(r["n"] >= 1 for r in pages)
    assert sum(r["n"] for r in pages) == 7  # no key of the seed is unknown
    for r in pages:
        assert (DEMO / "wiki" / r["path"]).is_file(), r["path"]


def test_host_impact_on_the_demo_services(demo):
    found = demo.execute("SELECT service, effect FROM host_impact(ARRAY['demo-nfs-01'])").fetchall()
    assert [(r["service"], r["effect"]) for r in found] == [
        ("file-share", "down"), ("nightly-copy", "down"), ("database", "failover")]
    gpu = demo.execute("SELECT service, effect FROM host_impact(ARRAY['demo-gpu-01'])").fetchall()
    assert [(r["service"], r["effect"]) for r in gpu] == [("model-server", "down"), ("task-board", "degraded")]
