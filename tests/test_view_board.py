"""Board screen: GET /, /board and /board/columns against the real data layer in the throwaway schema."""
import datetime as dt
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views.board import lane_state, pause_end

COLUMNS = ["needs", "todo", "prog", "hold", "prob", "done"]
LABELS = ["Needs you", "To do", "In progress", "On hold", "Problem", "Done (7 days)"]
STATIC = Path(__file__).resolve().parents[1] / "taskdesk" / "static"


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner",
                                 dispatchers=("alpha", "beta", "gamma")))
    db.execute("INSERT INTO agent_projects (key, name, repo) VALUES ('demo', 'Demo', 'o/demo'), "
               "('other', 'Other', NULL)")
    yield database
    database.close()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def make(data, title="t", assignee="worker", **fields):
    return data.create({"title": title, "assignee": assignee, **fields})


def set_status(db, task_id, status):
    db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, task_id))


class Board(HTMLParser):
    """Columns in document order, each with its header label, count and cards (attribute dicts)."""

    def __init__(self, html):
        super().__init__()
        self.columns: list[dict] = []
        self._in_h2 = False
        self._in_count = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "section" and "col" in (a.get("class") or "").split():
            self.columns.append({"key": a["data-key"], "label": "", "count": None, "cards": [], "empty": False,
                                 "more": None})
        elif not self.columns:
            return
        elif tag == "h2":
            self._in_h2 = True
        elif tag == "b" and self._in_h2:
            self._in_count = True
        elif tag == "article":
            self.columns[-1]["cards"].append(a)
        elif tag == "div" and a.get("class") == "empty":
            self.columns[-1]["empty"] = True
        elif tag == "a" and a.get("class") == "more":
            self.columns[-1]["more"] = a["href"]

    def handle_endtag(self, tag):
        if tag == "h2":
            self._in_h2 = False
        elif tag == "b":
            self._in_count = False

    def handle_data(self, text):
        if self._in_count:
            self.columns[-1]["count"] = int(text)
        elif self._in_h2:
            self.columns[-1]["label"] += text.strip()

    def ids(self, key=None):
        cols = [c for c in self.columns if key is None or c["key"] == key]
        return [int(card["data-id"]) for c in cols for card in c["cards"]]

    def col(self, key):
        return next(c for c in self.columns if c["key"] == key)


def one_of_each(data, db):
    made = {
        "needs": make(data, "needs one", assignee="owner", project="demo", phase="1 Setup"),
        "todo": make(data, "todo one", project="demo", phase="1 Setup", kind="admin"),
        "prog": make(data, "prog one", assignee="beta", project="other"),
        "hold": make(data, "hold one", hold=True, project="other", phase="2 Build"),
        "prob": make(data, "prob one", assignee="opus"),
        "done": make(data, "done one", project="demo"),
    }
    set_status(db, made["prog"], "claimed")
    set_status(db, made["prob"], "failed")
    data.done(made["done"], "ok", None, None)
    return made


def get_board(client, url="/board"):
    response = client.get(url)
    assert response.status_code == 200, response.text
    return response.text, Board(response.text)


# -- routes ------------------------------------------------------------------------------------

def test_root_redirects_to_live_flow(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/live"


def test_board_requires_login(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    with TestClient(app) as anonymous:
        for path in ("/", "/board", "/board/columns"):
            response = anonymous.get(path, follow_redirects=False)
            assert response.status_code == 303 and response.headers["location"].startswith("/login?next="), path


def test_six_columns_in_order_with_counts(client, data, db):
    made = one_of_each(data, db)
    extra_todo = make(data, "todo two")
    cancelled = make(data, "gone")
    data.cancel(cancelled)
    old_done = make(data, "old done")
    data.done(old_done, "ok", None, None)
    db.execute("UPDATE agent_tasks SET updated_at = now() - interval '9 days' WHERE id = %s", (old_done,))

    html, board = get_board(client)
    assert [c["key"] for c in board.columns] == COLUMNS
    assert [c["label"] for c in board.columns] == LABELS
    assert [c["count"] for c in board.columns] == [1, 2, 1, 1, 1, 1]
    assert sorted(board.ids("todo")) == sorted([made["todo"], extra_todo])
    for key in ("needs", "prog", "hold", "prob", "done"):
        assert board.ids(key) == [made[key]]
    assert cancelled not in board.ids() and old_done not in board.ids()
    # Every column carries its state dot and state class.
    for key in COLUMNS:
        assert re.search(rf'<section class="col s-{key}" id="col-{key}"', html)


def test_cards_carry_id_state_and_panel_link(client, data, db):
    made = one_of_each(data, db)
    _, board = get_board(client)
    for key in COLUMNS:
        card = board.col(key)["cards"][0]
        assert card["data-id"] == str(made[key])
        assert card["data-state"] == key
        assert "data-updated-at" not in card and "data-draggable" not in card
        assert card["hx-get"] == f"/task/{made[key]}"
        assert card["hx-target"] == "#panel"
        assert card["hx-push-url"] == "true"


def test_locked_row_shows_running_strip(client, data, db):
    one_of_each(data, db)
    html, board = get_board(client)
    locked = board.col("prog")["cards"][0]
    assert locked["data-locked"] == "1"
    assert "running" in locked["class"].split()
    assert "data-locked" not in board.col("todo")["cards"][0]
    assert re.search(r'<div class="note run">.*?claimed.*?class="lk"', html, re.S)


def test_waiting_and_manual_hold_notes(client, data, db):
    first = make(data, "first")
    second = make(data, "second")
    waiting = make(data, "waiting", depends_on=[first, second])
    manual = make(data, "by hand", hold=True)
    html, board = get_board(client)
    assert set(board.ids("hold")) == {waiting, manual}
    assert f"waits on #{first}, #{second}" in html
    assert html.count("held by hand") == 1


def test_project_filter_narrows_cards(client, data, db):
    made = one_of_each(data, db)
    _, board = get_board(client, "/board?project=demo")
    assert sorted(board.ids()) == sorted([made["needs"], made["todo"], made["done"]])
    assert board.col("todo")["count"] == 1 and board.col("prog")["count"] == 0


def test_phase_assignee_and_kind_filters_narrow_cards(client, data, db):
    made = one_of_each(data, db)
    assert sorted(get_board(client, "/board?phase=1+Setup")[1].ids()) == sorted([made["needs"], made["todo"]])
    assert get_board(client, "/board?assignee=opus")[1].ids() == [made["prob"]]
    assert get_board(client, "/board?kind=admin")[1].ids() == [made["todo"]]
    # Empty values from the no-JS form mean no filter.
    assert len(get_board(client, "/board?project=&phase=&assignee=&kind=&q=")[1].ids()) == 6


def test_search_by_text_and_by_id(client, data, db):
    made = one_of_each(data, db)
    assert get_board(client, "/board?q=PROB")[1].ids() == [made["prob"]]
    assert get_board(client, f"/board?q=%23{made['hold']}")[1].ids() == [made["hold"]]
    html, _ = get_board(client, "/board?q=prob")
    assert re.search(r'<input type="search" id="q" name="q" form="filters" value="prob"', html)


def test_filter_controls_reflect_the_current_filters(client, data, db):
    one_of_each(data, db)
    html, _ = get_board(client, "/board?project=demo&assignee=opus")
    chips = re.findall(r'<a class="chip( on)?" href="([^"]*)" data-project="([^"]*)"', html)
    assert [(c[2], bool(c[0])) for c in chips] == [("", False), ("demo", True), ("other", False)]
    assert dict((c[2], c[1]) for c in chips)["other"] == "/board?project=other&amp;assignee=opus"
    assert '<option value="opus" selected title="opus">opus</option>' in html
    assert re.search(r'<select name="kind"[^>]*>\s*<option value="">Kind</option>', html)
    assert re.search(r'<form id="filters"[^>]*method="get" action="/board"', html)


def test_title_is_escaped(client, data):
    make(data, '<script>alert("x")</script> & co')
    html, _ = get_board(client)
    assert "<script>alert" not in html
    assert "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &amp; co" in html


def test_columns_partial_is_only_the_columns(client, data, db):
    made = one_of_each(data, db)
    response = client.get("/board/columns?project=demo")
    assert response.status_code == 200
    html = response.text
    assert "<html" not in html and "<body" not in html and 'class="sidebar"' not in html
    assert html.lstrip().startswith('<div id="columns"')
    assert 'hx-get="/board/columns?project=demo"' in html
    assert 'hx-trigger="every 10s, task-changed from:body"' in html
    assert sorted(Board(html).ids()) == sorted([made["needs"], made["todo"], made["done"]])
    assert "HX-Push-Url" not in response.headers


def test_filter_form_request_pushes_the_board_url(client, data):
    response = client.get("/board/columns?project=demo&phase=&q=x", headers={"HX-Trigger": "filters"})
    assert response.headers["HX-Push-Url"] == "/board?project=demo&q=x"
    response = client.get("/board/columns", headers={"HX-Trigger": "columns"})
    assert "HX-Push-Url" not in response.headers


def test_column_shows_at_most_50_cards_and_links_to_the_list(client, data):
    for i in range(53):
        make(data, f"bulk {i}", project="demo")
    make(data, "needs", assignee="owner")
    _, board = get_board(client, "/board?project=demo&q=bulk")
    todo = board.col("todo")
    assert todo["count"] == 53
    assert len(todo["cards"]) == 50
    assert todo["more"] == "/list?state=todo&project=demo&q=bulk"
    assert board.col("needs")["more"] is None
    _, board = get_board(client)
    assert board.col("needs")["more"] is None and board.col("todo")["more"] is not None


def test_exactly_50_cards_has_no_show_all_link(client, data):
    for i in range(50):
        make(data, f"bulk {i}")
    _, board = get_board(client)
    assert len(board.col("todo")["cards"]) == 50 and board.col("todo")["more"] is None


def test_empty_board_shows_empty_states(client, data):
    html, board = get_board(client)
    assert [c["count"] for c in board.columns] == [0] * 6
    assert all(c["empty"] for c in board.columns)
    assert board.ids() == []


def test_column_with_cards_has_no_empty_state(client, data, db):
    one_of_each(data, db)
    _, board = get_board(client)
    assert not any(c["empty"] for c in board.columns)


def test_phone_tabs_list_each_column_with_its_count(client, data, db):
    one_of_each(data, db)
    make(data, "todo two")
    html, _ = get_board(client)
    tabs = re.findall(r'data-show="(\w+)" aria-controls="col-\1"\s*aria-selected="(true|false)">'
                      r'<i aria-hidden="true"></i>([^<]+) <b>(\d+)</b>', html)
    assert [(t[0], t[2], int(t[3])) for t in tabs] == list(zip(COLUMNS, LABELS, [1, 2, 1, 1, 1, 1], strict=True))
    assert [t[0] for t in tabs if t[1] == "true"] == ["needs"]


def test_page_shell_assets_and_no_external_urls(client, data, db):
    one_of_each(data, db)
    html, _ = get_board(client)
    assert '<link rel="stylesheet" href="/static/css/board.css?v=2">' in html
    assert '<script src="/static/js/board.js?v=2" defer></script>' in html
    assert "/new" not in html and "Sortable" not in html
    assert re.search(r'<a class="navlink" href="/board" aria-current="page">', html)
    # The only absolute URL allowed in the shell is the Grafana link from settings.
    grafana = client.app.state.settings.grafana_url
    urls = [u for u in re.findall(r'(?:src|href|action|hx-get)="((?:https?:)?//[^"]*)"', html) if u != grafana]
    assert urls == []
    for tag in re.findall(r"<script\b[^>]*>", html):
        assert "src=" in tag
    assert not re.search(r"\son[a-z]+=", html)


def test_board_assets_are_served_and_self_contained(client):
    for path in ("/static/css/board.css", "/static/js/board.js"):
        response = client.get(path)
        assert response.status_code == 200
        assert not re.search(r"https?://", response.text), path
    css = (STATIC / "css" / "board.css").read_text()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css), "screen CSS must use tokens, not hex colours"
    js = (STATIC / "js" / "board.js").read_text()
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|eval\(", js)


def test_board_js_has_no_drag_and_drop_or_writes():
    js = (STATIC / "js" / "board.js").read_text()
    for gone in ("Sortable", "MOVES", "/action/", "/done-preview", "fetch(", '"POST"'):
        assert gone not in js, gone


def test_cards_do_not_inherit_the_columns_outer_swap(client, data):
    """#columns refreshes itself with hx-swap="outerHTML"; htmx attributes are inherited, so a card that
    loads the panel must set its own swap or it would replace the #panel container itself."""
    data.create({"title": "t", "assignee": "worker"})
    html = client.get("/board").text
    start = html.index('hx-target="#panel"')
    card = html[html.rindex("<", 0, start):html.index(">", start)]
    assert 'hx-target="#panel"' in card and 'hx-swap="innerHTML"' in card


# -- lane pause banner (task 1469) ---------------------------------------------------------------

@pytest.fixture
def pause(db):
    """Pause a lane; *ends* is a Postgres interval from now, None = until resumed."""
    def add(agent, ends, reason="maintenance"):
        db.execute("INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) "
                   "VALUES (%s, now() + %s::interval, %s, 'owner')", (agent, ends, reason))
    db.execute("DELETE FROM agent_lane_pause")
    yield add
    db.execute("DELETE FROM agent_lane_pause")


def banners(client, path="/board"):
    html = client.get(path).text
    assert html.index('id="columns"') < html.index('class="ptabs"')
    return re.findall(r'<div class="lane-pause" role="status"[^>]*>(.*?)</div>', html, re.S)


def test_no_pause_and_expired_pause_show_no_banner(client, pause):
    assert banners(client) == []
    pause("alpha", "-1 minute")
    assert banners(client) == []


def test_pause_banner_on_the_page_and_in_the_poll(client, data, pause):
    pause("alpha", None, "hardware fault")
    label = data.reg.agent("alpha").label
    assert banners(client) == [f"Paused: {label} until resumed (hardware fault)"]
    assert banners(client, "/board/columns") == banners(client)


def test_timed_pauses_of_two_lanes(client, pause):
    pause("beta", "10 days", "second")
    pause("alpha", "1 minute", "first")
    first, second = banners(client)
    assert first.endswith("(first)") and second.endswith("(second)")
    assert re.search(r" until \d{1,2} [A-Z][a-z]{2} \d\d:\d\d \(", second)


def test_pause_reason_is_escaped(client, pause):
    pause("alpha", None, "<script>x</script>")
    assert "&lt;script&gt;x&lt;/script&gt;" in banners(client)[0]


@pytest.mark.parametrize("until, text", [
    (None, "resumed"),
    ((2030, 1, 2, 19, 30), "14:30"),       # the same day in New York
    ((2030, 1, 3, 4, 59), "23:59"),        # already the next day in UTC
    ((2030, 1, 3, 19, 30), "Thu 14:30"),
    ((2030, 1, 8, 19, 30), "Tue 14:30"),   # 6 days
    ((2030, 1, 9, 19, 30), "9 Jan 14:30"),  # 7 days: the weekday would read as today
])
def test_pause_end(monkeypatch, until, text):
    monkeypatch.setenv("TASKDESK_TZ", "America/New_York")
    now = dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC)
    assert pause_end(until and dt.datetime(*until, tzinfo=dt.UTC), now) == text


# -- lanes strip (task 1470) ----------------------------------------------------------------------

LANES = ["alpha", "beta", "gamma", "delta"]  # the demo registry's agents of kind agent, in its sort order
MIN = dt.timedelta(minutes=1)
NOW = dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC)


@pytest.mark.parametrize("paused, inbox, run, power, state", [
    (True, 0, 0, "always_on", "paused"),
    (False, 2, None, "always_on", "up"),
    (False, 40, 2, "always_on", "up"),        # silent inbox, but the running task beats
    (False, None, 2, None, "up"),
    (False, 3, None, "always_on", "stale"),
    (False, 15, None, "on_demand", "stale"),
    (False, None, 10, "always_on", "stale"),  # no inbox row: the task's heartbeat
    (False, 16, None, "on_demand", "off"),
    (False, 16, None, "always_on", "down"),
    (False, 16, None, None, "down"),          # a host that is not recorded
    (False, 20, 10, "always_on", "down"),     # the inbox row counts, not an older task heartbeat
    (False, None, None, "on_demand", "unknown"),
])
def test_lane_state(paused, inbox, run, power, state):
    assert lane_state(NOW, paused=paused, inbox_at=None if inbox is None else NOW - inbox * MIN,
                      run_heartbeat_at=None if run is None else NOW - run * MIN, power=power) == state


@pytest.fixture
def lanes(db, pause):
    """A clean strip: no heartbeats, pauses or host rows of the lanes. Returns ``beat(agent, minutes_ago)``."""
    def clean():
        db.execute("DELETE FROM agent_heartbeats")
        db.execute("DELETE FROM entity_hosts WHERE key = ANY(%s)", (LANES,))

    def beat(agent, minutes_ago):
        db.execute("INSERT INTO agent_heartbeats (agent, component, at) "
                   "VALUES (%s, 'inbox', now() - make_interval(mins => %s))", (agent, minutes_ago))
    clean()
    yield beat
    clean()


def strip(client, path="/board"):
    """Lane key -> the markup of its item."""
    html = client.get(path).text
    return dict(re.findall(r'<li class="lane is-\w+" data-lane="([^"]+)">(.*?)</li>', html, re.S))


def text(item):
    return " ".join(re.sub(r"<[^>]*>", " ", item).split())


def test_strip_of_lanes_without_any_data(client, lanes):
    found = strip(client)
    assert list(found) == LANES
    assert [text(found[k]) for k in LANES] == [f"unknown {k}" for k in LANES]
    assert "<a " not in "".join(found.values())


def test_strip_on_the_page_and_in_the_poll_above_the_tabs(client, lanes):
    for path in ("/board", "/board/columns", "/board?assignee=alpha&q=nothing"):
        html = client.get(path).text
        assert html.index('id="columns"') < html.index('class="lanes" aria-label="Lanes"') < html.index('class="ptabs"')
        assert list(strip(client, path)) == LANES


def test_strip_states_from_heartbeats_and_host_power(client, db, lanes):
    db.execute("INSERT INTO entity_hosts (key, label, os, role, power) "
               "VALUES ('delta', 'd', 'linux', 'x', 'on_demand')")
    lanes("alpha", 0)
    lanes("beta", 8)
    lanes("gamma", 60)
    lanes("delta", 60)
    assert [text(v).split(" ")[0] for v in strip(client).values()] == ["up", "stale", "down", "off"]
    assert text(strip(client)["delta"]) == "off (part-time) delta"


def test_strip_running_task_and_last_claim(client, data, db, lanes):
    old = make(data, "older", "alpha")
    new = make(data, 'say "<script>x</script>"', "alpha")
    for task, ago in ((old, "2 hours"), (new, "12 minutes")):
        db.execute("UPDATE agent_tasks SET status = 'running', started_at = now() - %s::interval, "
                   "heartbeat_at = now() - interval '1 hour' WHERE id = %s", (ago, task))
        db.execute("INSERT INTO agent_task_events (task_id, at, kind, actor) "
                   "VALUES (%s, now() - %s::interval, 'claimed', 'alpha')", (task, ago))
    db.execute("UPDATE agent_tasks SET heartbeat_at = now() WHERE id = %s", (old,))  # any of them beating: up
    item = strip(client)["alpha"]
    assert text(item) == f"up alpha #{new} last claim 12 min ago"
    assert f'href="/task/{new}"' in item and f'hx-get="/task/{new}"' in item
    assert 'hx-target="#panel"' in item and 'hx-swap="innerHTML"' in item
    assert "<script>" not in item and 'title="say &#34;&lt;script&gt;x&lt;/script&gt;&#34;"' in item


def test_strip_queued_count_equals_the_linked_list(client, data, db, lanes):
    make(data, "one", "alpha")
    requeued = make(data, "requeued", "alpha")  # shows as in progress, still queued
    db.execute("UPDATE agent_tasks SET started_at = now() WHERE id = %s", (requeued,))
    make(data, "gate", "alpha", kind="gate")
    make(data, "other lane", "beta")
    set_status(db, make(data, "finished", "alpha"), "done")
    item = strip(client)["alpha"]
    assert "2 queued" in text(item)
    href = re.search(r'<a class="queued" href="([^"]+)"', item).group(1).replace("&amp;", "&")
    page = client.get(href).text
    assert len(re.findall(r'<tr id="row-\d+"', page)) == 2
    assert f'id="row-{requeued}"' in page and "Queued ×" in page
    assert '<input type="hidden" form="list-search" name="queued" value="1">' in page


def test_strip_pauses_and_model_down(client, db, lanes, pause):
    lanes("alpha", 0)
    pause("alpha", None, "model unavailable: no answer")  # by a person: says nothing about the model
    db.execute("INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) VALUES "
               "('beta', now() + interval '1 hour', 'model unavailable: no answer', 'dispatcher:beta'), "
               "('gamma', now() - interval '1 minute', 'model unavailable', 'dispatcher:gamma')")
    found = strip(client)
    assert text(found["alpha"]) == "paused alpha"
    assert text(found["beta"]) == "paused beta model down"
    assert text(found["gamma"]) == "unknown gamma"
