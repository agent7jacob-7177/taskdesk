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

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

DEMO = DB_DIR / "seed" / "demo"
DEMO_SCHEMA = f"taskdesk_test_{SCHEMA.split('_')[2]}_{int(SCHEMA.split('_')[3]) + 1}"
ANCHORS = dict(re.findall(r"^anchor: (.+?) = (.+?)\s*$", (DEMO / "README.md").read_text(), re.M))

STATUSES = {"done": 95, "running": 6, "queued": 14, "hold": 12, "failed": 3, "blocked": 3, "cancelled": 4}
ROWS = {"agent_tasks": 137, "agent_task_events": 405, "agent_task_deps": 5, "agent_task_runs": 53,
        "agent_notes": 18, "agent_project_events": 8, "agent_projects": 7, "agent_task_attachments": 2,
        "agent_schedules": 14, "agent_schedule_hosts": 6, "fin_ledger": 7, "agent_heartbeats": 1}

TODAY = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
SCREENS = ["/board", "/list", "/live", "/task/{task}", "/task/{question task}", "/projects", "/project/{project}",
           "/graph",
           "/graph/now", "/graph/lanes", "/graph/clock", "/graph/clock/wall", "/graph/inout", "/calendar",
           f"/calendar/week/{TODAY}", f"/calendar/day/{TODAY}", "/scheduled", "/scheduled/{job}", "/finance",
           "/finance/risk", "/finance/paths", "/task/{task}/attachments", "/notes/task/{task}",
           "/notes/project/{project}"]
# What only Prometheus can give (README.md "What SQL cannot give").
NEEDS_PROMETHEUS = {"/finance/risk": ["No quota reading"], "/finance/paths": ["No quota reading"]}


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
    lines = [m for m in re.findall(r'<(?:p|em) class="none"[^>]*>(.*?)</(?:p|em)>', markup, re.S)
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
    expected = NEEDS_PROMETHEUS.get(template, [])
    assert [text for text in found if not any(text.startswith(e) for e in expected)] == []


@pytest.mark.parametrize("template, texts", [
    ("/board", ["alpha asks", "overdue", "waits on", "held by hand"]),
    ("/task/{task}", ["Design the sync format", "Offline sync: conflict screen", "Nightly task digest"]),
    ("/task/{task}/attachments", ["Offline sync plan", "Sync test run", "Download"]),
    ("/notes/project/{project}", ["Testers asked for a way to print"]),
    ("/scheduled", ["the host is asleep", "Overdue", "2 failed in a row"]),
    ("/finance/risk", ["Before Dec 14", "After Dec 14"]),
    ("/finance/paths", ["route-S-local", "apply sets label"]),
])
def test_screen_shows(client, template, texts):
    shown = plain(page(client, template))
    for text in texts:
        assert text in shown, text
