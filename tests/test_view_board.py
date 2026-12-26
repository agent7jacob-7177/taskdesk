"""Board screen: GET /, /board and /board/columns against the real data layer in the throwaway schema."""
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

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
    assert '<option value="opus" selected>opus</option>' in html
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
    assert '<link rel="stylesheet" href="/static/css/board.css">' in html
    assert '<script src="/static/js/board.js" defer></script>' in html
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


def test_cards_do_not_inherit_the_columns_outer_swap(client, data, db):
    """#columns refreshes itself with hx-swap="outerHTML"; htmx attributes are inherited, so a card that
    loads the panel must set its own swap or it would replace the #panel container itself."""
    data.create({"title": "t", "assignee": "worker"})
    html = client.get("/board").text
    start = html.index('hx-target="#panel"')
    card = html[html.rindex("<", 0, start):html.index(">", start)]
    assert 'hx-target="#panel"' in card and 'hx-swap="innerHTML"' in card


# -- lane pause banner (task 1469) ---------------------------------------------------------------


def _insert_pause(db, agent="alpha", paused_until=None, reason="maintenance"):
    """Insert or replace a row in agent_lane_pause."""
    conflict = ("ON CONFLICT (agent) DO UPDATE "
                "SET paused_until = EXCLUDED.paused_until, reason = EXCLUDED.reason, actor = EXCLUDED.actor")
    if paused_until is not None:
        sql = ("INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) "
               "VALUES (%s, %s, %s, 'owner') " + conflict)
        db.execute(sql, (agent, paused_until, reason))
    else:
        sql = ("INSERT INTO agent_lane_pause (agent, paused_until, reason, actor) "
               "VALUES (%s, NULL, %s, 'owner') " + conflict)
        db.execute(sql, (agent, reason))


def _delete_all_pauses(db):
    db.execute("DELETE FROM agent_lane_pause")


def test_timed_pause_shows_banner(client, data, db):
    _insert_pause(db, "alpha", "2027-01-01 14:30:00+00", "model update")
    html, _ = get_board(client)
    assert 'class="lane-pause"' in html
    assert "Paused: alpha" in html
    assert "model update" in html
    # The time is displayed in local timezone (America/New_York = UTC-5), so 14:30 UTC = 09:30 ET
    assert "09:30" in html or "14:30" in html  # timezone dependent
    _delete_all_pauses(db)


def test_pause_without_end_shows_resumed(client, data, db):
    _insert_pause(db, "alpha", None, "hardware fault")
    html, _ = get_board(client)
    assert "Paused: alpha until resumed" in html
    assert "hardware fault" in html
    _delete_all_pauses(db)


def test_expired_pause_shows_no_banner(client, data, db):
    _insert_pause(db, "alpha", "2020-01-01 00:00:00+00", "old issue")
    html, _ = get_board(client)
    assert 'class="lane-pause"' not in html
    _delete_all_pauses(db)


def test_no_pause_shows_no_banner(client, data, db):
    html, _ = get_board(client)
    assert 'class="lane-pause"' not in html


def test_two_lanes_show_two_banners(client, data, db):
    _insert_pause(db, "alpha", "2027-01-01 10:00:00+00", "alpha reason")
    _insert_pause(db, "beta", "2027-01-01 11:00:00+00", "beta reason")
    html, _ = get_board(client)
    assert html.count('class="lane-pause"') == 2
    assert "alpha reason" in html
    assert "beta reason" in html
    _delete_all_pauses(db)


def test_script_in_reason_is_escaped(client, data, db):
    _insert_pause(db, "alpha", "2027-01-01 14:30:00+00", '<script>alert("x")</script>')
    html, _ = get_board(client)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    _delete_all_pauses(db)


def test_banner_in_board_and_columns(client, data, db):
    _insert_pause(db, "alpha", "2027-01-01 14:30:00+00", "test")
    # /board page
    html_page, _ = get_board(client, "/board")
    assert html_page.count('class="lane-pause"') == 1
    # /board/columns partial
    response = client.get("/board/columns")
    assert response.status_code == 200
    assert 'class="lane-pause"' in response.text
    _delete_all_pauses(db)


def test_pause_banner_has_role_status_and_correct_class(client, data, db):
    _insert_pause(db, "alpha", "2027-01-01 14:30:00+00", "test")
    html, _ = get_board(client)
    assert 'class="lane-pause" role="status"' in html
    assert 'aria-live="polite"' in html
    _delete_all_pauses(db)
