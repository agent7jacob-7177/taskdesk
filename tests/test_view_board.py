"""Board screen: GET /, /board and /board/columns against the real data layer in the throwaway schema."""
import datetime as dt
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views.board import _pause_reason, lane_state, pause_end

COLUMNS = ["needs", "todo", "prog", "hold", "prob", "done"]
LABELS = ["Needs you", "To do", "In progress", "On hold", "Problem", "Done, 7 days"]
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
    """Columns in document order, each with its header label, count, cards, quiet lines, hold rows, rail state."""

    def __init__(self, html):
        super().__init__()
        self.columns: list[dict] = []
        self._in_h2 = False
        self._in_count = False
        self._in_rail_lbl = False
        self._in_rail_n = False
        self._in_hold_row = False
        self._in_hold_t = False
        self._in_hold_n = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        if tag == "section" and "col" in cls:
            self.columns.append({
                "key": a["data-key"], "label": "", "count": None, "count_text": "",
                "cards": [], "quiet_lines": [], "hold_rows": [], "empty": False, "more": None,
                "rail": "col-rail" in cls, "done_href": None,
            })
        elif not self.columns:
            return
        elif tag == "a" and "rail-link" in cls:
            self.columns[-1]["done_href"] = a.get("href")
        elif tag == "h2":
            self._in_h2 = True
        elif tag == "b" and "n" in cls:
            self._in_count = True
        elif tag == "span" and "rail-lbl" in cls:
            self._in_rail_lbl = True
        elif tag == "article" and "card" in cls:
            self.columns[-1]["cards"].append(a)
        elif tag == "a" and "qline" in cls:
            self.columns[-1]["quiet_lines"].append(a)
        elif tag == "a" and "hrow" in cls:
            self._in_hold_row = True
            self.columns[-1]["hold_rows"].append({"key": a["data-hold"], "href": a["href"], "label": "", "count": None})
        elif self._in_hold_row and tag == "span" and "ht" in cls:
            self._in_hold_t = True
        elif self._in_hold_row and tag == "b" and "hn" in cls:
            self._in_hold_n = True
        elif tag == "p" and "col-empty" in cls:
            self.columns[-1]["empty"] = True
        elif tag == "a" and "more" in cls:
            self.columns[-1]["more"] = a["href"]

    def handle_endtag(self, tag):
        if tag == "h2":
            self._in_h2 = False
        elif tag == "b" and self._in_count:
            self._in_count = False
        elif tag == "span" and self._in_rail_lbl:
            self._in_rail_lbl = False
        elif tag == "a" and self._in_hold_row:
            self._in_hold_row = False
        elif tag == "span" and self._in_hold_t:
            self._in_hold_t = False
        elif tag == "b" and self._in_hold_n:
            self._in_hold_n = False

    def handle_data(self, text):
        if not self.columns:
            return
        col = self.columns[-1]
        if self._in_count:
            col["count_text"] += text.strip()
            if text.strip().isdigit():
                col["count"] = int(text.strip())
        elif self._in_h2:
            col["label"] += text.strip()
        elif self._in_rail_lbl:
            col["label"] += text.strip()
        elif self._in_hold_t:
            col["hold_rows"][-1]["label"] += text
        elif self._in_hold_n:
            col["hold_rows"][-1]["count"] = int(text.strip())

    def ids(self, key=None):
        cols = [c for c in self.columns if key is None or c["key"] == key]
        return [int(el["data-id"]) for c in cols for el in (*c["cards"], *c["quiet_lines"])]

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


def test_six_columns_in_order_with_counts_and_done_strip(client, data, db):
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
    for key in ("needs", "prog", "prob"):
        assert board.ids(key) == [made[key]]
    # On hold shows three counts, not cards; Done is always a strip linking to the list.
    assert board.ids("hold") == [] and board.ids("done") == []
    assert board.col("done")["rail"] is True
    assert board.col("done")["done_href"] == "/list?state=done&done_days=7"
    assert cancelled not in board.ids() and old_done not in board.ids()
    # The list it opens holds the counted task and not the one finished earlier.
    opened = client.get("/list?state=done&done_days=7").text
    assert f'href="/task/{old_done}"' not in opened and "Done in 7 days" in opened
    assert len(set(re.findall(r'href="/task/(\d+)"', opened))) == board.col("done")["count"] == 1
    for key in COLUMNS:
        assert re.search(rf'<section class="col[^"]*s-{key}" id="col-{key}"', html)


def test_empty_todo_and_problem_shrink_to_rails_while_needs_prog_hold_stay_columns(client, data):
    _, board = get_board(client)
    assert [c["count"] for c in board.columns] == [0] * 6
    assert board.col("needs")["rail"] is False and board.col("needs")["empty"] is True
    assert board.col("prog")["rail"] is False and board.col("prog")["empty"] is True
    assert board.col("hold")["rail"] is False
    assert board.col("todo")["rail"] is True
    assert board.col("prob")["rail"] is True
    assert board.col("done")["rail"] is True


def test_cards_carry_id_state_and_panel_link(client, data, db):
    made = one_of_each(data, db)
    _, board = get_board(client)
    for key in ("needs", "todo", "prog", "prob"):
        card = board.col(key)["cards"][0]
        assert card["data-id"] == str(made[key])
        assert card["data-state"] == key
        assert "data-updated-at" not in card and "data-draggable" not in card
        assert card["hx-get"] == f"/task/{made[key]}"
        assert card["hx-target"] == "#panel"
        assert card["hx-push-url"] == "true"


def test_in_progress_shows_moving_cards_with_running_time_then_quiet_lines(client, data, db):
    moving = make(data, "moving work", assignee="beta")
    db.execute("UPDATE agent_tasks SET status = 'running', started_at = now() - interval '95 minutes' WHERE id = %s",
               (moving,))
    quiet = make(data, "quiet work", assignee="alpha")
    db.execute("UPDATE agent_tasks SET status = 'running', lease_until = NULL, claimed_by = 'alpha', "
               "started_at = now() - interval '5 hours' WHERE id = %s", (quiet,))
    db.execute("UPDATE agent_task_events SET at = now() - interval '5 hours' WHERE task_id = %s", (quiet,))

    html, board = get_board(client)
    prog = board.col("prog")
    assert prog["count_text"] == "1 moving, 1 quiet"
    assert [int(c["data-id"]) for c in prog["cards"]] == [moving]
    assert [int(q["data-id"]) for q in prog["quiet_lines"]] == [quiet]
    assert re.search(r'<span class="rtime" title="Running time">1 h 3\d min</span>', html)
    assert '<h3 class="qhead">Quiet</h3>' in html
    assert 'class="qline"' in html and f'hx-get="/task/{quiet}"' in html


def test_on_hold_three_counts_equal_the_lists_they_open(client, data, db):
    dep = make(data, "dep", project="demo")
    make(data, "manual demo", hold=True, project="demo")
    make(data, "manual other", hold=True, project="other")
    make(data, "deps demo", depends_on=[dep], project="demo")
    sched = make(data, "sched demo", project="demo")
    db.execute("SELECT task_schedule(%s, 'tester', '{\"start_after\": \"2035-01-01T00:00:00Z\"}'::jsonb)", (sched,))

    for url in ("/board", "/board?project=demo"):
        _, board = get_board(client, url)
        hold = board.col("hold")
        rows = hold["hold_rows"]
        assert [(r["key"], r["label"]) for r in rows] == [
            ("manual", "Held by hand"),
            ("deps", "Waiting for another task"),
            ("scheduled", "Waiting for a date"),
        ]
        assert sum(r["count"] for r in rows) == hold["count"]
        for r in rows:
            list_html = client.get(r["href"]).text
            listed = len(re.findall(r'<tr id="row-\d+"', list_html))
            assert listed == r["count"], (url, r)
            assert parse_qs(urlsplit(r["href"]).query)["hold"] == [r["key"]]


def test_project_filter_narrows_cards_and_counts(client, data, db):
    made = one_of_each(data, db)
    _, board = get_board(client, "/board?project=demo")
    assert sorted(board.ids()) == sorted([made["needs"], made["todo"]])
    assert board.col("todo")["count"] == 1 and board.col("prog")["count"] == 0
    assert board.col("hold")["count"] == 0 and board.col("done")["count"] == 1


def test_phase_assignee_and_kind_filters_narrow_cards(client, data, db):
    made = one_of_each(data, db)
    assert sorted(get_board(client, "/board?phase=1+Setup")[1].ids()) == sorted([made["needs"], made["todo"]])
    assert get_board(client, "/board?assignee=opus")[1].ids() == [made["prob"]]
    assert get_board(client, "/board?kind=admin")[1].ids() == [made["todo"]]
    assert sorted(get_board(client, "/board?project=&phase=&assignee=&kind=&q=")[1].ids()) == sorted(
        [made["needs"], made["todo"], made["prog"], made["prob"]])


def test_search_by_text_and_by_id(client, data, db):
    made = one_of_each(data, db)
    assert get_board(client, "/board?q=PROB")[1].ids() == [made["prob"]]
    assert get_board(client, f"/board?q=%23{made['todo']}")[1].ids() == [made["todo"]]
    html, _ = get_board(client, "/board?q=prob")
    assert re.search(r'<input type="search" id="q" name="q" form="filters" value="prob"', html)


def test_filters_sit_in_one_line_and_show_only_what_is_set(client, data, db):
    one_of_each(data, db)
    plain, _ = get_board(client)
    assert 'class="bfilters-active"' in plain
    assert 'data-clear=' not in plain  # nothing set -> no active filter chips shown

    filtered, _ = get_board(client, "/board?project=demo&assignee=opus")
    assert '<option value="demo" selected' in filtered
    assert '<option value="opus" selected title="opus">opus</option>' in filtered
    assert re.search(r'<select[^>]*name="kind"[^>]*>\s*<option value="">All kinds</option>', filtered)
    assert re.search(r'<form id="filters"[^>]*method="get" action="/board"', filtered)
    chips = re.findall(r'data-clear="(\w+)"[^>]*>([^<]+)</a>', filtered)
    assert chips == [("project", "Demo ×"), ("assignee", "Assignee: opus ×")]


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
    assert sorted(Board(html).ids()) == sorted([made["needs"], made["todo"]])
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


def test_board_has_tasks_switcher_and_shell_assets(client, data, db):
    one_of_each(data, db)
    html, _ = get_board(client)
    assert '<nav class="tviews" aria-label="Tasks view">' in html
    assert re.search(r'<a href="/board" aria-current="page">', html)
    assert '<link rel="stylesheet" href="/static/css/board.css?v=2">' in html
    assert '<script src="/static/js/board.js?v=2" defer></script>' in html
    assert "/new" not in html and "Sortable" not in html and "ptabs" not in html
    assert re.search(r'<a class="navlink" href="/tasks" aria-current="page">', html)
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
    assert "margin: -32px" not in css and "mask-image" not in css
    phone = css.split("@media (max-width: 719.98px)")[1]
    assert "flex-direction: column" in phone and ".col.is-empty" in phone
    js = (STATIC / "js" / "board.js").read_text()
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|eval\(", js)


def test_board_js_has_no_drag_and_drop_or_writes():
    js = (STATIC / "js" / "board.js").read_text()
    for gone in ("Sortable", "MOVES", "/action/", "/done-preview", "fetch(", '"POST"'):
        assert gone not in js, gone


def test_cards_do_not_inherit_the_columns_outer_swap(client, data):
    data.create({"title": "t", "assignee": "worker"})
    html = client.get("/board").text
    start = html.index('hx-target="#panel"')
    card = html[html.rindex("<", 0, start):html.index(">", start)]
    assert 'hx-target="#panel"' in card and 'hx-swap="innerHTML"' in card


# -- combined one-line lane alerts (paused or down only) ----------------------------------------

@pytest.fixture
def pause(db):
    def add(agent, ends, reason="maintenance", actor="owner"):
        db.execute("INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) "
                   "VALUES (%s, now() + %s::interval, %s, %s)", (agent, ends, reason, actor))
    db.execute("DELETE FROM agent_lane_pause")
    yield add
    db.execute("DELETE FROM agent_lane_pause")


@pytest.fixture
def lanes(db, pause):
    def clean():
        db.execute("DELETE FROM agent_heartbeats")
        db.execute("DELETE FROM entity_hosts WHERE key = ANY(%s)", (["alpha", "beta", "gamma", "delta"],))

    def beat(agent, minutes_ago):
        db.execute("INSERT INTO agent_heartbeats (agent, component, at) "
                   "VALUES (%s, 'inbox', now() - make_interval(mins => %s))", (agent, minutes_ago))
    clean()
    yield beat
    clean()


def alert_items(client, path="/board"):
    html = client.get(path).text
    return [(k, state, body) for state, k, body in
            re.findall(r'<li class="lane is-(\w+)" data-lane="([^"]+)">(.*?)</li>', html, re.S)]


def text(item):
    return " ".join(re.sub(r"<[^>]*>", " ", item).split())


def test_no_alerts_when_all_lanes_are_up_stale_off_or_unknown(client, db, lanes, pause):
    db.execute("INSERT INTO entity_hosts (key, label, os, role, power) "
               "VALUES ('delta', 'd', 'linux', 'x', 'on_demand')")
    lanes("alpha", 0)
    lanes("beta", 8)
    lanes("delta", 60)
    # gamma has no heartbeat -> unknown; none are paused or down
    assert 'class="lanes"' not in client.get("/board").text
    assert 'class="lanes"' not in client.get("/board/columns").text


def test_alerts_show_only_paused_and_down_lanes_in_one_line(client, db, lanes, pause):
    lanes("alpha", 0)   # up -> omitted
    lanes("beta", 8)    # stale -> omitted
    lanes("gamma", 60)  # down -> shown
    pause("delta", None, "hardware fault")  # paused -> shown
    items = alert_items(client)
    assert [(k, state) for k, state, _ in items] == [("gamma", "down"), ("delta", "paused")]
    assert text(items[0][2]) == "gamma down · 1 h 00 min"
    assert text(items[1][2]) == "delta paused until resumed (hardware fault)"
    assert alert_items(client, "/board/columns") == items


def test_pause_reason_is_escaped_and_cleans_raw_file_names(client, pause):
    pause("alpha", None, "<script>x</script>")
    html = client.get("/board").text
    assert "&lt;script&gt;x&lt;/script&gt;" in html

    assert _pause_reason("~/.hermes/dispatcher.pause") == "paused on host"
    assert _pause_reason("/home/user/.hermes/dispatcher.pause") == "paused on host"
    assert _pause_reason("dispatcher.pause") == "paused on host"
    assert _pause_reason("pause file: (no text)") == "paused on host"
    assert _pause_reason("pause file: ~/.hermes/dispatcher.pause") == "paused on host"
    assert _pause_reason("pause file: role-switch 1798002204") == "role switch"
    assert _pause_reason("pause file: ios-fallback") == "ios-fallback"
    assert _pause_reason("hardware fault") == "hardware fault"


def test_model_down_and_timed_pauses(client, lanes, pause):
    pause("alpha", None, "model unavailable: no answer", actor="owner")
    pause("beta", "10 days", "model unavailable: HTTP 503", actor="dispatcher:beta")
    html = client.get("/board").text
    items = {k: text(body) for k, body in re.findall(r'data-lane="([^"]+)">(.*?)</li>', html, re.S)}
    assert "model down" not in items["alpha"]
    assert "model down" in items["beta"]
    assert re.search(r"paused until \d{1,2} [A-Z][a-z]{2} \d\d:\d\d \(", items["beta"])


@pytest.mark.parametrize("until, expected", [
    (None, "resumed"),
    ((2030, 1, 2, 19, 30), "14:30"),
    ((2030, 1, 3, 4, 59), "23:59"),
    ((2030, 1, 3, 19, 30), "Thu 14:30"),
    ((2030, 1, 8, 19, 30), "Tue 14:30"),
    ((2030, 1, 9, 19, 30), "9 Jan 14:30"),
])
def test_pause_end(monkeypatch, until, expected):
    monkeypatch.setenv("TASKDESK_TZ", "America/New_York")
    now = dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC)
    assert pause_end(until and dt.datetime(*until, tzinfo=dt.UTC), now) == expected


@pytest.mark.parametrize("paused, inbox, run, power, state", [
    (True, 0, 0, "always_on", "paused"),
    (False, 2, None, "always_on", "up"),
    (False, 40, 2, "always_on", "up"),
    (False, None, 2, None, "up"),
    (False, 3, None, "always_on", "stale"),
    (False, 15, None, "on_demand", "stale"),
    (False, None, 10, "always_on", "stale"),
    (False, 16, None, "on_demand", "off"),
    (False, 16, None, "always_on", "down"),
    (False, 16, None, None, "down"),
    (False, 20, 10, "always_on", "down"),
    (False, None, None, "on_demand", "unknown"),
])
def test_lane_state(paused, inbox, run, power, state):
    now = dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC)
    minute = dt.timedelta(minutes=1)
    assert lane_state(now, paused=paused, inbox_at=None if inbox is None else now - inbox * minute,
                      run_heartbeat_at=None if run is None else now - run * minute, power=power) == state
