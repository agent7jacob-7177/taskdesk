"""Global search box (piece A3): GET /find?q=, auth, wiki cache, 3000-task speed, and find.js behaviour."""
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, qmd
from taskdesk.app import create_app
from taskdesk.auth import set_password
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views import find as find_view

ROOT = Path(__file__).resolve().parent.parent
PUBLIC = ("8.8.8.8", 50000)


@pytest.fixture
def env(db, schema, test_dsn, tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "index.md").write_text("# Home\n", encoding="utf-8")
    (wiki / "guides").mkdir()
    (wiki / "guides" / "backups.md").write_text("# Backup Guide\n\nKeep copies.\n", encoding="utf-8")
    (wiki / "_Archive").mkdir()
    (wiki / "_Archive" / "secret.md").write_text("# Archived Secret\n", encoding="utf-8")
    (wiki / ".hidden.md").write_text("# Dotfile Secret\n", encoding="utf-8")

    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("TASKDESK_WIKI_DIR", str(wiki))
    set_password(cfg, "correct-horse-battery")
    find_view._wiki_cache.clear()

    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    app = create_app()
    app.state.db = database
    yield app, database, db, wiki
    database.close()


def _login_client(app) -> TestClient:
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def test_public_address_without_login_gets_no_data(env, monkeypatch):
    app, database, _db, _wiki = env
    database.create({"title": "Secret private task", "assignee": "owner"})
    monkeypatch.setenv("TASKDESK_OPEN_LAN", "1")
    pub_app = create_app()
    pub_app.state.db = database

    with TestClient(pub_app, client=PUBLIC, follow_redirects=False) as client:
        resp = client.get("/find?q=Secret")
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/login")
        assert "Secret private task" not in resp.text

    with TestClient(pub_app, client=PUBLIC, follow_redirects=True) as client:
        resp = client.get("/find?q=Secret")
        assert resp.status_code == 200
        assert "Secret private task" not in resp.text
        assert 'action="/login"' in resp.text


def test_empty_query_returns_pages_and_five_most_recent_tasks(env):
    app, database, db, _wiki = env
    db.execute("INSERT INTO agent_projects (key, name, repo) VALUES ('alpha', 'Alpha (main)', 'o/alpha')")
    ids = []
    for i in range(7):
        tid = database.create({"title": f"Task item {i}", "assignee": "worker", "project": "alpha"})
        ids.append(tid)
    database.done(ids[-1], "ok", None, None)
    for i, tid in enumerate(ids):
        db.execute("UPDATE agent_tasks SET updated_at = now() + make_interval(mins => %s) WHERE id = %s", (i, tid))

    with _login_client(app) as client:
        data = client.get("/find?q=").json()

    assert [p["text"] for p in data["pages"]] == ["Live", "Planned", "Calendar", "Tasks", "Wiki"]
    assert [p["href"] for p in data["pages"]] == ["/live", "/finance/planned", "/calendar", "/tasks", "/wiki"]
    assert len(data["tasks"]) == 5
    assert [t["href"] for t in data["tasks"]] == [f"/task/{i}" for i in reversed(ids[2:])]
    assert data["tasks"][0]["sub"] == "Done · Alpha"
    assert data["tasks"][1]["sub"] == "To do · Alpha"
    assert data["projects"] == []
    assert data["wiki"] == []


def test_query_searches_pages_tasks_projects_and_wiki_capped_at_six(env, monkeypatch):
    app, database, db, _wiki = env
    monkeypatch.setattr(qmd, "search", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no qmd call")))

    for i in range(8):
        db.execute("INSERT INTO agent_projects (key, name, repo) VALUES (%s, %s, %s)",
                   (f"proj-{i}", f"Match Project {i}", f"org/match-{i}"))

    # One closed task updated later, and 7 open tasks matching "match word".
    closed_id = database.create({"title": "word match closed", "assignee": "worker", "project": "proj-0"})
    database.done(closed_id, "done", None, None)
    db.execute("UPDATE agent_tasks SET updated_at = now() + interval '1 hour' WHERE id = %s", (closed_id,))

    open_ids = [
        database.create({"title": f"open {i} match word", "assignee": "owner" if i == 0 else "worker"})
        for i in range(7)
    ]

    with _login_client(app) as client:
        res = client.get("/find?q=word%20match").json()
        assert len(res["tasks"]) == 6
        assert all(f"/task/{closed_id}" != t["href"] for t in res["tasks"])
        assert res["tasks"][-1]["href"] in [f"/task/{i}" for i in open_ids]

        # Searching by id puts exact id first even if closed.
        by_id = client.get(f"/find?q={closed_id}").json()
        assert by_id["tasks"][0]["href"] == f"/task/{closed_id}"

        proj_res = client.get("/find?q=Match").json()
        assert len(proj_res["projects"]) == 6
        assert proj_res["projects"][0]["sub"].startswith("org/match-")

        page_res = client.get("/find?q=Spend").json()
        assert page_res["pages"] == [{"text": "Spend", "sub": "Money", "href": "/finance"}]

        wiki_res = client.get("/find?q=Backup").json()
        assert wiki_res["wiki"] == [{"text": "Backup Guide", "sub": "guides", "href": "/wiki/guides/backups.md"}]
        assert client.get("/find?q=Secret").json()["wiki"] == []


def test_wiki_titles_cached_for_60_seconds(env, monkeypatch):
    app, _database, _db, wiki = env
    clock = [100.0]
    monkeypatch.setattr(find_view.time, "monotonic", lambda: clock[0])

    with _login_client(app) as client:
        assert len(client.get("/find?q=Backup").json()["wiki"]) == 1
        (wiki / "guides" / "new_guide.md").write_text("# New Backup Note\n", encoding="utf-8")
        # Still within 60 s: cached list only.
        clock[0] = 159.0
        assert len(client.get("/find?q=New%20Backup").json()["wiki"]) == 0
        # After 60 s: cache refreshes.
        clock[0] = 161.0
        hits = client.get("/find?q=New%20Backup").json()["wiki"]
        assert hits == [{"text": "New Backup Note", "sub": "guides", "href": "/wiki/guides/new_guide.md"}]


def test_missing_wiki_dir_returns_empty_wiki_list(env, monkeypatch):
    app, _database, _db, _wiki = env
    app.state.settings = Settings(
        dsn=app.state.settings.dsn,
        schema=app.state.settings.schema,
        actor="owner",
        wiki_dir=None,
    )
    with _login_client(app) as client:
        res = client.get("/find?q=Backup").json()
    assert res["wiki"] == []


def test_find_under_100ms_on_3000_tasks(env):
    app, _database, db, _wiki = env
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('demo', 'Demo')")
    db.execute(
        "INSERT INTO agent_tasks (created_by, title, brief, assignee, project, status, updated_at)"
        " SELECT 'owner', CASE WHEN g % 50 = 0 THEN 'needle widget ' || g ELSE 'routine work ' || g END, '',"
        " 'worker', 'demo', CASE WHEN g % 3 = 0 THEN 'done' ELSE 'queued' END,"
        " now() - make_interval(mins => g)"
        " FROM generate_series(1, 3000) AS g"
    )
    with _login_client(app) as client:
        # Warm connection + wiki cache.
        client.get("/find?q=needle")
        t0 = time.perf_counter()
        res = client.get("/find?q=needle%20widget").json()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 100.0, f"search took {elapsed_ms:.1f} ms"
        assert len(res["tasks"]) == 6

        t1 = time.perf_counter()
        empty_res = client.get("/find?q=").json()
        empty_ms = (time.perf_counter() - t1) * 1000
        assert empty_ms < 100.0, f"empty search took {empty_ms:.1f} ms"
        assert len(empty_res["tasks"]) == 5


def test_find_js_behaviour_in_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    find_js = (ROOT / "taskdesk" / "static" / "js" / "find.js").read_text(encoding="utf-8")
    harness = r"""
const assert = require("assert");
const vm = require("vm");

function makeEl(tag, attrs = {}) {
  const el = {
    tagName: tag.toUpperCase(),
    attributes: { ...attrs },
    children: [],
    parentNode: null,
    listeners: {},
    classList: {
      _set: new Set((attrs.class || "").split(/\s+/).filter(Boolean)),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      toggle(c, on) { if (on === undefined) on = !this._set.has(c); on ? this._set.add(c) : this._set.delete(c); },
      contains(c) { return this._set.has(c); },
    },
    hidden: "hidden" in attrs,
    value: "",
    offsetParent: {},
    _text: "",
    get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
    set textContent(v) { this._text = String(v); this.children = []; },
    get id() { return this.attributes.id || ""; },
    set id(v) { this.attributes.id = v; },
    get className() { return [...this.classList._set].join(" "); },
    set className(v) { this.classList._set = new Set(String(v).split(/\s+/).filter(Boolean)); },
    setAttribute(k, v) {
      this.attributes[k] = String(v);
      if (k === "hidden") this.hidden = true;
    },
    getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; },
    removeAttribute(k) {
      delete this.attributes[k];
      if (k === "hidden") this.hidden = false;
    },
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
    replaceChildren(...nodes) {
      this.children = [];
      nodes.forEach(n => this.appendChild(n));
    },
    addEventListener(type, fn, capture) {
      (this.listeners[type] ||= []).push({ fn, capture: !!capture });
    },
    dispatchEvent(ev) {
      ev.target = ev.target || this;
      ev.preventDefault = ev.preventDefault || (() => { ev.defaultPrevented = true; });
      ev.stopPropagation = ev.stopPropagation || (() => { ev.stopped = true; });
      for (const h of (this.listeners[ev.type] || [])) h.fn(ev);
    },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (sel === "[data-find]" && "data-find" in cur.attributes) return cur;
        if (sel === "[data-find-close]" && "data-find-close" in cur.attributes) return cur;
        if (sel === "#find .find-item" && cur.classList.contains("find-item")) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    contains(other) {
      let cur = other;
      while (cur) { if (cur === this) return true; cur = cur.parentNode; }
      return false;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children) {
        if (sel.includes("a[href]") && (c.tagName === "INPUT" || c.tagName === "BUTTON" ||
            (c.tagName === "A" && "href" in c.attributes))) out.push(c);
        if (sel === ".sidebar .nav a.navlink[href]" && c.tagName === "A" &&
            c.classList.contains("navlink") && "href" in c.attributes) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) {
      if (sel === "#find .find-box") return box;
      return null;
    },
    focus() { document.activeElement = this; },
    select() {},
    scrollIntoView() {},
    click() { this.clicked = true; this.dispatchEvent({ type: "click" }); },
  };
  return el;
}

const body = makeEl("body");
const ov = makeEl("div", { id: "find", hidden: "" });
ov.hidden = true;
const box = makeEl("div", { class: "find-box", role: "dialog", "aria-label": "Search" });
const input = makeEl("input", { id: "find-in", type: "search" });
const closeBtn = makeEl("button", { "data-find-close": "" });
closeBtn.offsetParent = null; // desktop: hidden
const list = makeEl("div", { id: "find-list", role: "listbox" });
box.appendChild(input);
box.appendChild(closeBtn);
box.appendChild(list);
ov.appendChild(box);
body.appendChild(ov);

const triggerBtn = makeEl("button", { id: "opener" });
body.appendChild(triggerBtn);
const textField = makeEl("input", { type: "text" });
body.appendChild(textField);
const textArea = makeEl("textarea");
body.appendChild(textArea);
const navHrefs = ["/live", "/finance/planned", "/calendar", "/tasks", "/wiki"];

let navigated = [];
let timers = [];
let nextTimerId = 1;
let fetchQueue = [];

const document = {
  readyState: "complete",
  body,
  activeElement: triggerBtn,
  listeners: {},
  getElementById(id) { return id === "find" ? ov : id === "find-in" ? input : id === "find-list" ? list : null; },
  querySelector(sel) {
    if (sel === "#find .find-box") return box;
    return null;
  },
  querySelectorAll(sel) {
    if (sel === ".sidebar .nav a.navlink[href]") return navHrefs.map(h => makeEl("a", { class: "navlink", href: h }));
    return [];
  },
  createElement(tag) { return makeEl(tag); },
  contains(n) { return body.contains(n); },
  addEventListener(type, fn, capture) { (this.listeners[type] ||= []).push({ fn, capture: !!capture }); },
  dispatchKey(ev) {
    const e = { ...ev, defaultPrevented: false, stopped: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this.stopped = true; } };
    for (const h of (this.listeners.keydown || [])) h.fn(e);
    return e;
  },
};

const window = {
  document,
  location: { assign(url) { navigated.push(url); } },
  setTimeout(fn, ms) { const id = nextTimerId++; timers.push({ id, fn, ms }); return id; },
  clearTimeout(id) { timers = timers.filter(t => t.id !== id); },
  fetch(url) {
    return new Promise((resolve) => { fetchQueue.push({ url, resolve }); });
  },
};

const ctx = { window, document, setTimeout: window.setTimeout, clearTimeout: window.clearTimeout };
vm.runInNewContext(FIND_JS, ctx);

async function flush() { await new Promise(r => setImmediate(r)); }

(async () => {
  // 1. Keys 1-5 do nothing in a text field or with modifiers, and work outside fields.
  let e = document.dispatchKey({ key: "2", target: textField });
  assert.strictEqual(navigated.length, 0);
  e = document.dispatchKey({ key: "2", target: textArea });
  assert.strictEqual(navigated.length, 0);
  e = document.dispatchKey({ key: "/", target: textField });
  assert.strictEqual(ov.hidden, true);
  e = document.dispatchKey({ key: "2", target: triggerBtn, ctrlKey: true });
  assert.strictEqual(navigated.length, 0);

  e = document.dispatchKey({ key: "2", target: triggerBtn });
  assert.deepStrictEqual(navigated, ["/finance/planned"]);
  navigated = [];

  // 2. Cmd+K opens dialog, focuses input, saves return focus.
  triggerBtn.focus();
  e = document.dispatchKey({ key: "k", metaKey: true, target: triggerBtn });
  assert.strictEqual(ov.hidden, false);
  assert.strictEqual(document.activeElement, input);
  // Empty query fetch started immediately.
  assert.strictEqual(fetchQueue.length, 1);
  fetchQueue.shift().resolve({
    ok: true,
    json: async () => ({ pages: [{ text: "Live", sub: "", href: "/live" }], tasks: [], projects: [], wiki: [] }),
  });
  await flush();
  assert.strictEqual(list.children.length, 2); // Live + Search the wiki for ...

  // 3. Keys 1-5 do nothing while dialog is open (even if focus is on an item link).
  list.children[0].focus();
  document.dispatchKey({ key: "3", target: list.children[0] });
  assert.deepStrictEqual(navigated, []);
  input.focus();

  // 4. Typing waits 120 ms and drops out-of-order responses.
  input.value = "first";
  input.dispatchEvent({ type: "input" });
  assert.strictEqual(timers.length, 1);
  assert.strictEqual(timers[0].ms, 120);
  timers.shift().fn(); // fires "first"

  input.value = "second";
  input.dispatchEvent({ type: "input" });
  timers.shift().fn(); // fires "second"
  assert.strictEqual(fetchQueue.length, 2);
  const reqFirst = fetchQueue[0];
  const reqSecond = fetchQueue[1];
  fetchQueue = [];

  // Resolve "second" first with hostile title.
  reqSecond.resolve({
    ok: true,
    json: async () => ({
      pages: [],
      tasks: [{ text: "#1 <script>alert(1)</script>", sub: "Needs you", href: "/task/1" }],
      projects: [],
      wiki: [],
    }),
  });
  await flush();
  assert(list.children[0].textContent.includes("<script>alert(1)</script>"));
  // Ensure no <script> child element was created inside .find-txt.
  const txtNode = list.children[0].children[1].children[0];
  assert.strictEqual(txtNode.children.length, 0);

  // Now resolve stale "first" - MUST be dropped!
  reqFirst.resolve({
    ok: true,
    json: async () => ({
      pages: [],
      tasks: [{ text: "#99 STALE", sub: "To do", href: "/task/99" }],
      projects: [],
      wiki: [],
    }),
  });
  await flush();
  assert(list.children[0].textContent.includes("<script>alert(1)</script>"));
  assert(!list.children[0].textContent.includes("STALE"));

  // Last line offers "Search the wiki for ..." pointing to /wiki/search?q=second.
  const last = list.children[list.children.length - 1];
  assert.strictEqual(last.getAttribute("href"), "/wiki/search?q=second");
  assert(last.textContent.includes("Search the wiki for"));

  // Enter before the rows of the typed words are there waits for them and opens their first row, not an old one.
  const oldFirst = list.children[0];
  input.value = "third";
  input.dispatchEvent({ type: "input" });
  document.dispatchKey({ key: "Enter", target: input });
  assert.strictEqual(oldFirst.clicked, undefined);
  assert.strictEqual(timers.length, 0);
  assert.strictEqual(fetchQueue.length, 1);
  fetchQueue.shift().resolve({
    ok: true,
    json: async () => ({ pages: [], tasks: [{ text: "#3 third", sub: "", href: "/task/3" }], projects: [], wiki: [] }),
  });
  await flush();
  assert.strictEqual(list.children[0].clicked, true);
  assert.strictEqual(ov.hidden, true);
  triggerBtn.focus();
  document.dispatchKey({ key: "k", metaKey: true, target: triggerBtn });
  fetchQueue.shift().resolve({
    ok: true,
    json: async () => ({ pages: [{ text: "Live", sub: "", href: "/live" }], tasks: [], projects: [], wiki: [] }),
  });
  await flush();

  // 5. ArrowDown moves selection to last line, Tab wraps inside dialog, Escape closes and returns focus.
  const lastRow = list.children[list.children.length - 1];
  document.dispatchKey({ key: "ArrowDown", target: input });
  assert.strictEqual(lastRow.getAttribute("aria-selected"), "true");
  lastRow.focus();
  const tabEv = document.dispatchKey({ key: "Tab", target: lastRow });
  assert.strictEqual(tabEv.defaultPrevented, true);
  assert.strictEqual(document.activeElement, input);

  document.dispatchKey({ key: "Escape", target: input });
  assert.strictEqual(ov.hidden, true);
  assert.strictEqual(document.activeElement, triggerBtn);
})();
"""
    script = f"const FIND_JS = {json.dumps(find_js)};\n{harness}"
    res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)  # noqa: S603
    assert res.returncode == 0, res.stdout + res.stderr


def test_find_css_uses_tokens_only():
    css = re.sub(r"/\*.*?\*/", "", (ROOT / "taskdesk" / "static" / "css" / "find.css").read_text(), flags=re.S)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", css)
