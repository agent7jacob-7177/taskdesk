"""Lanes and workers are shown by their label, never by their key (docs/PAGES.md "Names").

The demo data set loads into its own throwaway schema, every lane gets a label that holds no lane's key, and every
page is rendered. No visible text may still hold the key of a relabelled lane. A ``title`` may: it is where the key is
shown, next to its label or on its own."""
import datetime as dt
import hashlib
import re
import shutil
from html.parser import HTMLParser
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
OWN_SCHEMA = f"taskdesk_test_{SCHEMA.split('_')[2]}_{int(SCHEMA.split('_')[3]) + 2}"
AGENTS = {"alpha": "Anvil", "alpha-main": "Headquarters", "beta": "Birch", "gamma": "Cedar", "delta": "Dogwood",
          "omega": "Elm", "owner": "Alex"}
HOSTS = {"alpha": "Workshop", "beta": "Barn", "gamma": "Cellar", "delta": "Dairy", "omega": "Attic"}  # machines
FIN_LANES = {"Claude Code Opus": ("Deep desk", "Deep"), "Claude Code Sonnet": ("Steady desk", "Steady"),
             "Local Qwen": ("Home model", "Home"), "alpha main (Opus)": ("Lead desk", "Lead"),
             "alpha subagent (Opus)": ("Lead helpers", "Helpers"), "Gemini (Antigravity)": ("Twin desk", "Twin"),
             "Other / unattributed": ("Unsorted", "Unsorted")}
LABELS = {**AGENTS, **{key: label for key, (label, _short) in FIN_LANES.items()}}
# Invented prose of the demo set that uses a key as a word or names an agent: not a lane the app prints.
PROSE = (("agent_tasks", "title"), ("agent_tasks", "brief"), ("agent_tasks", "result"), ("agent_notes", "body"),
         ("agent_notes", "outcome"), ("agent_notes", "question"), ("agent_flow_events", "label"))
KEY = re.compile(r"(?<![\w-])(" + "|".join(re.escape(k) for k in sorted(LABELS, key=len, reverse=True))
                 + r")(?![\w-])")
TODAY = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
PAGES = ["/board", "/board/columns", "/board?assignee=beta", "/list", "/list?assignee=owner&state=all", "/projects",
         "/live", "/live/wall", "/graph", "/graph/now", "/graph/now/live", "/graph/clock", "/graph/clock/live",
         "/graph/clock?window=1h", "/graph/clock/wall", "/graph/clock/wall/live", "/calendar", "/calendar?lane=beta",
         "/calendar?lane=alpha", f"/calendar/week/{TODAY}", f"/calendar/week/{TODAY}?lane=alpha",
         f"/calendar/day/{TODAY}", "/calendar/agenda", "/calendar/agenda?lane=beta", "/scheduled", "/finance",
         "/finance/risk", "/finance/paths", "/finance/usage",
         "/finance/efficiency"]


@pytest.fixture(scope="module")
def renamed(schema):
    ident = sql.Identifier(OWN_SCHEMA)
    with _connect() as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
        try:
            conn.execute(sql.SQL("SET search_path TO {}").format(ident))
            for name in SQL_FILES:
                conn.execute((SQL_DIR / name).read_text())
            for path in sorted(DEMO.glob("*.sql")):
                conn.execute(path.read_text())
            for key, label in AGENTS.items():
                conn.execute("UPDATE entity_agents SET label = %s WHERE key = %s", (label, key))
                conn.execute("UPDATE entity_flow_lanes SET label = %s WHERE agent_key = %s", (label, key))
            for key, label in HOSTS.items():
                conn.execute("INSERT INTO entity_hosts (key, label, os, role) VALUES (%s, %s, 'linux', 'test')"
                             " ON CONFLICT (key) DO UPDATE SET label = excluded.label", (key, label))
            for key, (label, short) in FIN_LANES.items():
                conn.execute("UPDATE entity_fin_lanes SET label = %s, short = %s WHERE key = %s", (label, short, key))
            conn.execute("UPDATE entity_flow_lanes SET label = 'Home model' WHERE key = 'qwen'")
            conn.execute("UPDATE entity_flow_lanes SET label = 'Asks to Alex' WHERE key = 'ask'")
            conn.execute("UPDATE entity_worker_patterns SET chart_group = 'Lead' WHERE chart_group LIKE 'alpha%'")
            conn.execute("UPDATE entity_workers SET chart_group = 'Lead' WHERE chart_group LIKE 'alpha%'")
            for table, column in PROSE:
                for key, label in AGENTS.items():
                    conn.execute(sql.SQL("UPDATE {t} SET {c} = regexp_replace({c}, %s, %s, 'g') WHERE {c} ~ %s").format(
                        t=sql.Identifier(table), c=sql.Identifier(column)),
                        (rf"\y{key}\y", label if key != "beta" else "preview", rf"\y{key}\y"))
            yield conn
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


@pytest.fixture(scope="module")
def client(renamed, tmp_path_factory):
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
        database = Database(Settings(dsn=get_dsn(), schema=OWN_SCHEMA, actor="owner"))
        app = create_app()
        app.state.db = database
        app.dependency_overrides[deps.require_login] = lambda: "owner"
        yield TestClient(app)
        database.close()


class Shown(HTMLParser):
    """What a reader sees or hears: text (SVG tooltips too), labels for screen readers, and, apart, ``title``."""

    def __init__(self, markup: str):
        super().__init__()
        self.texts, self.titles, self.skip = [], [], 0
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("script", "style")
        for name, value in attrs:
            if name in ("aria-label", "alt", "placeholder", "data-th", "data-label", "hx-confirm") and value:
                self.texts.append(value)
            elif name == "title" and value:
                self.titles.append(value)

    def handle_endtag(self, tag):
        self.skip -= tag in ("script", "style")

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.texts.append(" ".join(data.split()))


def keys_shown(markup: str, workers: set[str]) -> list[str]:
    """Keys in the visible text, and titles that name a key without its label. A worker's own name is its key, so it
    may be a title. "the owner" is English, not the lane ``owner``."""
    shown = Shown(markup)
    found = [f"text: {text!r}" for text in shown.texts if KEY.search(text.replace("the owner", ""))]
    for title in shown.titles:
        if title in LABELS or title in workers:
            continue
        for match in KEY.finditer(title.replace("the owner", "")):
            if LABELS[match[1]] not in title and HOSTS.get(match[1], LABELS[match[1]]) not in title:
                found.append(f"title: {title!r}")
    return found


def every_page(db) -> list[str]:
    def column(query):
        return [next(iter(row.values())) for row in db.execute(query).fetchall()]

    tasks = column("SELECT id FROM agent_tasks ORDER BY id")
    jobs = column("SELECT id FROM agent_schedules ORDER BY id")
    projects = column("SELECT key FROM agent_projects ORDER BY key")
    return (PAGES + [f"/task/{t}" for t in tasks] + [f"/notes/task/{t}" for t in tasks]
            + [f"/task/{t}/attachments" for t in tasks] + [f"/scheduled/{j}" for j in jobs]
            + [f"/project/{p}" for p in projects] + [f"/notes/project/{p}" for p in projects])


def test_no_page_shows_a_lane_by_its_key(client, renamed):
    workers = {row["label"] for row in renamed.execute("SELECT label FROM entity_workers").fetchall()}
    leaks = {}
    for url in every_page(renamed):
        response = client.get(url, headers={"HX-Request": "true"} if url.startswith(("/task/", "/notes/")) else {})
        assert response.status_code == 200, url
        for leak in keys_shown(response.text, workers):
            leaks.setdefault(leak, url)
    assert not leaks, "\n".join(f"{url}  {leak}" for leak, url in sorted(leaks.items(), key=lambda x: x[1]))


def test_the_live_data_names_lanes_by_label(client, renamed):
    renamed.execute("INSERT INTO agent_task_events (task_id, actor, kind) SELECT id, 'alpha', 'requeued'"
                    " FROM agent_tasks WHERE assignee = 'beta' AND kind = 'task' LIMIT 1")
    facts = client.get("/live/data").json()["facts"]
    assert facts
    assert [f for f in facts if KEY.search(f"{f['link']} {f['object']}")] == []


@pytest.mark.parametrize("url", ["/board", "/list", "/calendar", "/graph/clock", "/graph/clock/wall",
                                 "/finance/paths"])
def test_the_pages_do_show_the_new_labels(client, url):
    """The check above means nothing on a page that shows no lane at all."""
    text = " ".join(Shown(client.get(url).text).texts)
    assert any(label in text for label in LABELS.values() if label != "Alex")


def test_machines_and_signers_show_the_machines_name(client, renamed):
    """A job table is about a machine, and a history line is signed with the machine's key: not the lane's label."""
    shown = Shown(client.get("/scheduled").text).texts
    assert any(text in HOSTS.values() for text in shown)
    task = renamed.execute("SELECT id FROM agent_tasks WHERE assignee = 'beta' AND kind = 'task' LIMIT 1").fetchone()
    renamed.execute("INSERT INTO agent_task_events (task_id, actor, kind) VALUES (%s, 'alpha', 'requeued')",
                    (task["id"],))
    texts = Shown(client.get(f"/task/{task['id']}", headers={"HX-Request": "true"}).text).texts
    history = texts[texts.index("History"):]
    assert "Workshop" in history and "Anvil" not in history
    assert "Birch" in texts  # the assignee is a lane and keeps the lane's label
