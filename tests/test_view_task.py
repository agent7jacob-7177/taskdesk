"""The task panel, against the real data layer in the throwaway schema."""
import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.views.task import describe, short_time

HX = {"HX-Request": "true"}
DISPATCHERS = ("alpha", "beta", "gamma")


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner", dispatchers=DISPATCHERS))
    yield database
    database.close()


@pytest.fixture
def app(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps.require_login] = lambda: "owner"
    return application


@pytest.fixture
def client(app):
    app.dependency_overrides[deps.csrf_protect] = lambda: None
    return TestClient(app)


def make(data, title="t", assignee="worker", **fields):
    return data.create({"title": title, "assignee": assignee, **fields})


def set_row(db, task_id, **values):
    for column, value in values.items():
        query = sql.SQL("UPDATE agent_tasks SET {} = %s WHERE id = %s").format(sql.Identifier(column))
        db.execute(query, (value, task_id))


def event(db, task_id, kind, detail=None, actor="alpha"):
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, detail) VALUES (%s, %s, %s, %s)",
               (task_id, actor, kind, detail))


def panel(client, task_id, **headers):
    response = client.get(f"/task/{task_id}", headers={**HX, **headers})
    assert response.status_code == 200, response.text
    return response.text


def section(page, element_id):
    """The element with this id, up to its matching end tag (same-name tags are counted)."""
    start = re.search(rf'<(\w+)\b[^>]*\bid="{element_id}"[^>]*>', page)
    assert start, element_id
    tag, depth = start.group(1), 0
    for match in re.compile(rf"<(/?){tag}\b[^>]*>").finditer(page, start.start()):
        depth += -1 if match.group(1) else 1
        if depth == 0:
            return page[start.start():match.end()]
    raise AssertionError(f"{element_id} is not closed")


# -- partial, page, 404 ------------------------------------------------------------------------

def test_htmx_request_gets_the_panel_partial(client, data):
    task_id = make(data, "Partial <b>title</b>")
    page = panel(client, task_id)
    assert "<html" not in page
    assert f'id="tpanel-{task_id}"' in page
    assert 'class="scrim soft" data-close' in page
    assert 'href="/static/css/task.css"' in page and 'src="/static/js/task.js"' in page
    assert "Partial &lt;b&gt;title&lt;/b&gt;" in page and "<b>title</b>" not in page
    assert f'aria-labelledby="ptitle-{task_id}"' in page and "autofocus" in page


def test_full_page_shows_the_same_panel(client, data):
    task_id = make(data, "Whole page")
    response = client.get(f"/task/{task_id}")
    assert response.status_code == 200
    page = response.text
    assert page.startswith("<!doctype html>")
    assert '<div id="task-page" class="tpage">' in page
    assert f'id="tpanel-{task_id}"' in page and "Whole page" in page
    assert "scrim soft" not in page  # not an overlay
    assert 'data-host="#task-page"' in page
    assert f"<title>Task #{task_id} · Task Desk</title>" in page


def test_panel_reloaded_inside_the_page_targets_the_page(client, data):
    task_id = make(data)
    page = panel(client, task_id, **{"HX-Target": "task-page"})
    assert 'data-host="#task-page"' in page and "scrim" not in page
    assert 'data-host="#panel"' in panel(client, task_id)


@pytest.mark.parametrize("headers", [{}, HX])
@pytest.mark.parametrize("task_id", [999999, 0, 2**63])
def test_unknown_task_is_404_with_empty_state(client, data, headers, task_id):
    response = client.get(f"/task/{task_id}", headers=headers)
    assert response.status_code == 404
    assert 'class="empty"' in response.text and "There is no such task" in response.text
    assert ("<!doctype html>" in response.text) == (not headers)


def test_requires_login(app, data):
    task_id = make(data)
    del app.dependency_overrides[deps.require_login]
    response = TestClient(app).get(f"/task/{task_id}", headers=HX)
    assert response.status_code == 401


# -- read-only panel (task 973) ----------------------------------------------------------------

STATES = [
    ("todo", {}, {}),
    ("needs owner", {"assignee": "owner"}, {}),
    ("in progress by hand", {}, {"started_at": datetime(2026, 11, 1, tzinfo=UTC)}),
    ("claimed", {"assignee": "alpha"}, {"status": "claimed"}),
    ("running", {"assignee": "alpha"}, {"status": "running"}),
    ("on hold", {"hold": True}, {}),
    ("failed", {}, {"status": "failed"}),
    ("blocked", {}, {"status": "blocked"}),
    ("done", {}, {"status": "done"}),
    ("cancelled", {}, {"status": "cancelled"}),
]


@pytest.mark.parametrize(("label", "create", "update"), STATES, ids=[s[0] for s in STATES])
def test_panel_has_no_write_controls_in_any_state(client, data, db, label, create, update):
    first = make(data, "dep")
    task_id = make(data, depends_on=[first], **create)
    set_row(db, task_id, **update)
    partial = panel(client, task_id)
    assert "<form" not in partial  # comments load into their own section
    for page in (partial, client.get(f"/task/{task_id}").text):
        for path in ("/action/", "/edit", "/done-preview", "/deps", "/tasks/search", "/preview", "/new"):
            assert path not in page, path
        assert f'id="acts-{task_id}"' not in page and f'id="edit-btn-{task_id}"' not in page
    locked = update.get("status") in ("claimed", "running")
    assert ("An agent is running this task" in panel(client, task_id)) == locked


def test_error_is_shown_first_for_a_failed_or_blocked_task(client, data, db):
    for status in ("failed", "blocked"):
        task_id = make(data, size="S")
        predict(db, task_id, 11, 41, 30)
        set_row(db, task_id, status=status, error="boom <x>")
        page = panel(client, task_id)
        assert "boom &lt;x&gt;" in section(page, f"error-{task_id}")
        assert (page.index(f'id="fields-{task_id}"')
                < page.index(f'id="error-{task_id}"')
                < page.index(f'id="prediction-{task_id}"'))


# -- fields, brief, result ---------------------------------------------------------------------

def test_fields_grid(client, data, db):
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('ops', 'Ops (servers)')")
    task_id = make(data, "Backups", assignee="owner", project="ops", phase="2 Watch", kind="admin", priority=5,
                  size="S", labels=["backup", "db"], github_ref="owner/repo#20")
    set_row(db, task_id, worker="Claude Code", cost_usd=1.5,
            created_at=datetime(2026, 12, 1, 22, 1, tzinfo=UTC))
    page = panel(client, task_id)
    grid = section(page, f"fields-{task_id}")
    facts = re.search(r'<div class="fields t-facts">(.*?)</div>\s*<details', grid, re.S).group(1)
    fact_values = dict(re.findall(r'<div class="f"><span>([^<]+)</span><div>(.*?)</div></div>', facts, re.S))
    assert list(fact_values) == ["Assignee", "Size", "Worker", "Cost"]
    details = section(grid, f"details-{task_id}")
    assert ' open' not in details.split(">", 1)[0]
    assert "9 more details" in details
    detail_values = dict(re.findall(r'<div class="f"><span>([^<]+)</span><div>(.*?)</div></div>', details, re.S))
    assert list(detail_values) == [
        "Kind", "Priority", "Model", "Thinking", "Phase", "Labels", "Repo", "Created", "Updated"]
    values = {**fact_values, **detail_values}
    assert "owner" in values["Assignee"] and 'class="av' in values["Assignee"]
    assert values["Kind"] == "admin" and values["Priority"] == "5"
    assert '<span class="sz"' in values["Size"]
    assert values["Phase"] == "2 Watch"
    assert "none" in values["Model"] and "none" in values["Thinking"]  # the owner is a person: no suggestion
    assert re.findall(r'<span class="lab">([^<]+)</span>', values["Labels"]) == ["backup", "db"]
    assert "owner/repo#20" in values["Repo"]
    assert short_time(datetime(2026, 12, 1, 22, 1, tzinfo=UTC)) in values["Created"]
    assert values["Worker"] == '<span title="Claude Code">Claude Code</span>' and "$1.50" in values["Cost"]
    assert 'class="proj"' in page and "Ops" in page  # project pill

    set_row(db, task_id, workdir="/srv/work", start_after=datetime(2026, 12, 30, 9, 0, tzinfo=UTC),
            due_at=datetime(2026, 12, 31, 17, 0, tzinfo=UTC))
    with_extra = panel(client, task_id)
    extra_grid = section(with_extra, f"fields-{task_id}")
    extra_facts = re.search(r'<div class="fields t-facts">(.*?)</div>\s*<details', extra_grid, re.S).group(1)
    assert list(dict(re.findall(r'<div class="f"><span>([^<]+)</span><div>(.*?)</div></div>', extra_facts, re.S))) == [
        "Assignee", "Size", "Worker", "Cost", "Planned start", "Due"]
    assert "10 more details" in section(extra_grid, f"details-{task_id}")
    assert "/srv/work" in section(extra_grid, f"details-{task_id}")


def test_suggested_model_and_thinking_are_shown_and_marked_default(client, data):
    def values(task_id):
        grid = section(panel(client, task_id), f"fields-{task_id}")
        return dict(re.findall(r'<div class="f"><span>([^<]+)</span><div>(.*?)</div></div>', grid, re.S))

    default = values(make(data, size="M"))
    assert "sonnet" in default["Model"] and "medium" in default["Thinking"]
    assert "default" in default["Model"] and "default" in default["Thinking"]
    chosen = values(make(data, size="M", model="opus", thinking="high"))
    assert "opus" in chosen["Model"] and "high" in chosen["Thinking"]
    assert "default" not in chosen["Model"] and "default" not in chosen["Thinking"]


def test_empty_fields_show_none_and_no_worker_or_cost(client, data):
    task_id = make(data)
    grid = section(panel(client, task_id), f"fields-{task_id}")
    assert grid.count('<em class="none">none</em>') == 6  # size, model, thinking, phase, labels, repo
    assert "Worker" not in grid and "Cost" not in grid


def test_brief_markdown_escapes_html_and_renders_lists(client, data):
    task_id = make(data, brief="Intro <script>alert(1)</script>\n\n- one\n- **two**\n")
    brief = section(panel(client, task_id), f"brief-{task_id}")
    assert "<script>" not in brief and "&lt;script&gt;alert(1)&lt;/script&gt;" in brief
    assert "<ul>" in brief and "<li>one</li>" in brief and "<strong>two</strong>" in brief


def test_result_with_safe_link_when_done(client, data, db):
    task_id = make(data)
    set_row(db, task_id, status="done", result="Shipped <it>", result_url="https://example.com/pr/1")
    result = section(panel(client, task_id), f"result-{task_id}")
    assert "Shipped &lt;it&gt;" in result
    assert '<a href="https://example.com/pr/1" rel="noopener noreferrer" target="_blank">' in result


def test_unsafe_result_url_is_not_linked(client, data, db):
    task_id = make(data)
    set_row(db, task_id, status="done", result="ok", result_url="javascript:alert(1)")
    result = section(panel(client, task_id), f"result-{task_id}")
    assert "<a " not in result and "javascript:alert(1)" in result


def test_result_not_shown_unless_done(client, data, db):
    task_id = make(data)
    set_row(db, task_id, result="old result")
    assert f'id="result-{task_id}"' not in panel(client, task_id)


# -- dependencies, parent, children ------------------------------------------------------------

def test_waits_on_and_blocks_chips(client, data, db):
    upstream = make(data, "Upstream <u>")
    done_dep = make(data, "Finished dep")
    set_row(db, done_dep, status="done")
    task_id = make(data, "Middle", depends_on=[upstream, done_dep])
    downstream = make(data, "Downstream", depends_on=[task_id])
    page = panel(client, task_id)
    waits = section(page, f"waits-{task_id}")
    chips = re.findall(r'<a class="dchip" href="/task/(\d+)" hx-get="/task/\1" hx-target="#panel"', waits)
    assert chips == [str(upstream), str(done_dep)]
    assert "Upstream &lt;u&gt;" in waits
    assert re.findall(r'<em class="tg s-(\w+)">', waits) == ["todo", "done"]
    assert "<form" not in waits
    blocks = section(page, f"blocks-{task_id}")
    assert re.findall(r'class="dchip" href="/task/(\d+)"', blocks) == [str(downstream)]
    assert "<form" not in section(page, f"deps-{task_id}") and 'name="depends_on"' not in page


def test_no_dependencies_show_nothing(client, data):
    task_id = make(data)
    page = panel(client, task_id)
    assert '<em class="none">nothing</em>' in section(page, f"waits-{task_id}")
    assert '<em class="none">nothing</em>' in section(page, f"blocks-{task_id}")


def test_parent_and_children(client, data):
    epic = make(data, "The epic", kind="epic")
    child = make(data, "A child", parent_id=epic)
    assert f'href="/task/{epic}"' in section(panel(client, child), f"parent-{child}")
    children = section(panel(client, epic), f"children-{epic}")
    assert f'href="/task/{child}"' in children and "A child" in children
    assert f'id="parent-{epic}"' not in panel(client, epic)


def test_parent_heading_uses_epic_or_plain(client, data, db):
    """Council members hang under a plain task (kind 'task'); children of an epic show 'Parent epic'."""
    # Council member: parent is a plain task
    epic = make(data, "The epic", kind="epic")
    child = make(data, "A child", parent_id=epic)
    child_page = panel(client, child)
    child_parent = section(child_page, f"parent-{child}")
    assert "<h4>Parent epic</h4>" in child_parent

    # Council member: parent is a plain task
    member_parent = make(data, "Council parent", kind="task")
    member = make(data, "Council member", parent_id=member_parent)
    member_page = panel(client, member)
    member_parent_section = section(member_page, f"parent-{member}")
    assert "<h4>Parent</h4>" in member_parent_section
    assert "Parent epic" not in member_parent_section


# -- history -----------------------------------------------------------------------------------

EVENTS = [
    ("created", "t", "created the task"),
    ("started", "Claude Code", "started work (Claude Code)"),
    ("stopped", None, "stopped work"),
    ("held", "manual", "put the task on hold"),
    ("held", "deps", "put the task on hold until its dependencies are done"),
    ("released", "manual", "released the task"),
    ("released", "forced", "released the task without waiting for its dependencies"),
    ("dep_added", "#281; hold (deps)", "made this task wait on #281 and put it on hold"),
    ("dep_added", "#282", "made this task wait on #282"),
    ("dep_removed", "#281; queued", "removed the dependency on #281 and queued the task"),
    ("dep_removed", "#283", "removed the dependency on #283"),
    ("done", "all good", "marked the task done"),
    ("cancelled", None, "cancelled the task"),
    ("reopened", "queued", "reopened the task"),
    ("reopened", "hold (manual)", "reopened the task on hold"),
    ("retried", "try again", "retried the task"),
    ("claimed", "attempt 1", "claimed the task (attempt 1)"),
    ("running", None, "started running the task"),
    ("failed", "timeout", "reported the task failed: timeout"),
    ("blocked", "needs a key", "reported the task blocked: needs a key"),
    ("requeued", "lease expired", "put the task back in the queue: lease expired"),
    ("heartbeat_state", "testing", "reported its state: testing"),
    ("mystery", "what <is> this", "mystery: what <is> this"),
]


@pytest.mark.parametrize(("kind", "detail", "sentence"), EVENTS)
def test_history_sentence_for_each_event_kind(client, data, db, kind, detail, sentence):
    task_id = make(data)
    db.execute("DELETE FROM agent_task_events WHERE task_id = %s", (task_id,))
    event(db, task_id, kind, detail)
    assert describe({"kind": kind, "detail": detail, "actor": "alpha"})["text"] == sentence
    timeline = section(panel(client, task_id), f"history-{task_id}")
    escaped = sentence.replace("<", "&lt;").replace(">", "&gt;")
    assert f'<span class="evs"><b title="alpha">alpha</b> {escaped}</span>' in timeline
    assert f'data-kind="{kind}"' in timeline


def test_history_notes_for_done_and_retried(client, data, db):
    task_id = make(data)
    event(db, task_id, "done", "Result <b>text</b>")
    timeline = section(panel(client, task_id), f"history-{task_id}")
    assert '<div class="evnote pre">Result &lt;b&gt;text&lt;/b&gt;</div>' in timeline


def test_history_marks_owners_events_and_orders_newest_first(client, data, db):
    task_id = make(data)
    db.execute("UPDATE agent_task_events SET actor = 'alpha', at = now() - interval '1 hour' WHERE task_id = %s",
               (task_id,))
    event(db, task_id, "held", "manual", actor="owner")
    timeline = section(panel(client, task_id), f"history-{task_id}")
    items = re.findall(r'<li class="ev( mine)?" data-kind="(\w+)">', timeline)
    assert items == [(" mine", "held"), ("", "created")]
    assert '<i aria-hidden="true" class="e-j"></i>' in timeline
    assert '<b title="owner">Alex</b> put the task on hold' in timeline
    assert re.search(r"<time datetime=\"[^\"]+\">[A-Z][a-z]{2} \d{1,2}, \d\d:\d\d</time>", timeline)


def test_edited_event_lists_fields_and_folds_the_old_brief(client, data, db):
    task_id = make(data, "Old title", brief="Old brief <b>text</b>", priority=0)
    stamp = data.task(task_id)["updated_at"]
    assert data.edit(task_id, {"title": "New title", "priority": 5, "brief": "New brief"}, stamp) == "ok"
    timeline = section(panel(client, task_id), f"history-{task_id}")
    entry = re.search(r'<li class="ev mine" data-kind="edited">.*?</li>\s*</ul>.*?</li>', timeline, re.S).group(0)
    assert '<b title="owner">Alex</b> edited the task' in entry
    assert re.findall(r"<li><b>(\w+)</b> (.*?) → (.*?)</li>", entry) == [("title", "Old title", "New title"),
                                                                       ("priority", "0", "5")]
    old = re.search(r'<details class="oldbrief"><summary>.*?</summary><div class="pre">(.*?)</div></details>',
                    entry, re.S)
    assert old and old.group(1) == "Old brief &lt;b&gt;text&lt;/b&gt;"


def test_history_names_lanes_and_workers_by_label():
    label = {"alpha": "Anvil", "beta": "Birch", "local Qwen on beta": "local Qwen on Birch"}.get
    def text(kind, detail):
        return describe({"kind": kind, "detail": detail, "actor": "alpha"}, lambda key: label(key, key))["text"]

    assert text("moved", "alpha -> beta: beta is free") == "moved: Anvil -> Birch: beta is free"
    assert text("started", "local Qwen on beta") == "started work (local Qwen on Birch)"
    edited = describe({"kind": "edited", "actor": "alpha",
                       "detail": "assignee: alpha -> beta\ntitle: alpha -> beta"},
                      lambda key: label(key, key))
    assert edited["changes"] == [("assignee", "Anvil", "Birch"), ("title", "alpha", "beta")]


def test_edited_brief_only(client, data):
    task_id = make(data, brief="first")
    assert data.edit(task_id, {"brief": "second"}, data.task(task_id)["updated_at"]) == "ok"
    timeline = section(panel(client, task_id), f"history-{task_id}")
    assert "edited the brief" in timeline and '<div class="pre">first</div>' in timeline


def test_panel_links_project_and_loads_comments(client, data, db):
    """Task 348: the project pill opens the project page; comments load from the notes thread."""
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('a&b c', 'Amp')")
    task_id = make(data, project="a&b c")
    page = panel(client, task_id)
    assert '<a class="plink" href="/project/a%26b%20c"' in page
    comments = section(page, f"comments-{task_id}")
    assert f'hx-get="/notes/task/{task_id}" hx-trigger="load" hx-swap="innerHTML"' in comments
    assert (page.index(f'id="brief-{task_id}"')
            < page.index(f'id="comments-{task_id}"')
            < page.index(f'id="history-{task_id}"'))
    no_project = panel(client, make(data))
    assert 'class="plink"' not in no_project


def test_section_order_and_folded_parts_for_open_done_and_cancelled_tasks(client, data, db):
    dep = make(data, "Dep")
    open_id = make(data, "Open", brief="Do this", depends_on=[dep])
    db.execute("INSERT INTO agent_task_attachments (task_id, added_by, kind, title, ref)"
               " VALUES (%s, 'alpha', 'url', 'Spec', 'https://example.com')", (open_id,))
    predict(db, open_id, 10, 20, 30)
    open_page = panel(client, open_id)
    assert f'id="prediction-{open_id}"' in open_page
    assert ' open>' in section(open_page, f"tbrief-{open_id}").split("\n", 1)[0]
    assert ' open' not in section(open_page, f"thistory-{open_id}").split(">", 1)[0]
    assert "2 events<" in section(open_page, f"thistory-{open_id}")
    assert "1 event<" in section(panel(client, dep), f"thistory-{dep}")
    assert (open_page.index(f'id="prediction-{open_id}"')
            < open_page.index(f'id="attachments-{open_id}"')
            < open_page.index(f'id="tbrief-{open_id}"')
            < open_page.index(f'id="comments-{open_id}"')
            < open_page.index(f'id="deps-{open_id}"')
            < open_page.index(f'id="thistory-{open_id}"'))

    done_id = make(data, "Done", brief="Was asked", depends_on=[dep])
    db.execute("INSERT INTO agent_task_attachments (task_id, added_by, kind, title, ref)"
               " VALUES (%s, 'alpha', 'url', 'Shot', 'https://example.com')", (done_id,))
    set_row(db, done_id, status="done", result="Shipped it")
    predict(db, done_id, 10, 20, 30)
    done_page = panel(client, done_id)
    assert f'id="prediction-{done_id}"' not in done_page
    assert ' open' not in section(done_page, f"tbrief-{done_id}").split(">", 1)[0]
    assert ' open' not in section(done_page, f"thistory-{done_id}").split(">", 1)[0]
    assert (done_page.index(f'id="result-{done_id}"')
            < done_page.index(f'id="attachments-{done_id}"')
            < done_page.index(f'id="comments-{done_id}"')
            < done_page.index(f'id="tbrief-{done_id}"')
            < done_page.index(f'id="deps-{done_id}"')
            < done_page.index(f'id="thistory-{done_id}"'))

    cancelled_id = make(data, "Cancelled", brief="Nevermind")
    set_row(db, cancelled_id, status="cancelled")
    predict(db, cancelled_id, 10, 20, 30)
    cancelled_page = panel(client, cancelled_id)
    assert f'id="prediction-{cancelled_id}"' not in cancelled_page
    assert ' open' not in section(cancelled_page, f"tbrief-{cancelled_id}").split(">", 1)[0]
    assert cancelled_page.index(f'id="comments-{cancelled_id}"') < cancelled_page.index(f'id="tbrief-{cancelled_id}"')


def predict(db, task_id, typical, limit, similar, model="m-test"):
    db.execute("INSERT INTO agent_models (key, label) VALUES (%s, %s) ON CONFLICT DO NOTHING",
               (model, f"Model {model}"))
    db.execute("INSERT INTO task_time_predictions (task_id, model, typical_minutes, limit_minutes, similar_tasks,"
               " basis, version) VALUES (%s, %s, %s, %s, %s, 'model', 'v1')", (task_id, model, typical, limit, similar))


def words(html, task_id):
    box = html.split(f'id="prediction-{task_id}"')[1].split("</div>")[0]
    return " ".join(re.sub(r"<[^>]+>", " ", box.split(">", 1)[1]).split()).replace(" ,", ",")


def test_expected_time_names_its_model_and_says_when_it_is_rough(client, data, db):
    a, b, c = make(data, size="S"), make(data, size="M"), make(data)
    predict(db, a, 11, 125, 34)
    predict(db, a, 40, 90, 50, model="m-other")
    set_row(db, a, suggested_model="m-test")
    predict(db, b, 15, 50, 8)
    html = panel(client, a)
    assert words(html, a) == "Usually 11 min, 9 in 10 within 2 h 05 with Model m-test from 34 similar tasks"
    assert "predbox thin" not in html
    html = panel(client, b)
    assert "predbox thin" in html and words(html, b).endswith("rough: only 8 similar tasks")
    assert "prediction-" not in panel(client, c)


def test_a_change_shows_who_and_why_also_without_a_prediction(client, data, db):
    a, b = make(data), make(data)
    predict(db, a, 11, 41, 30)
    for task_id, limit in ((a, 60), (b, None)):
        db.execute("INSERT INTO time_adjustments (task_id, typical_minutes, limit_minutes, reason, made_by)"
                   " VALUES (%s, 20, %s, 'larger <schema>', 'Morgan')", (task_id, limit))
    html = panel(client, a)
    assert "<schema>" not in html
    assert words(html, a).startswith("Expected 20 min, 9 in 10 within 1 h 00 with Model m-test changed by Morgan")
    assert words(html, a).endswith("(predicted 11 min)")
    assert words(panel(client, b), b) == "Expected 20 min changed by Morgan: larger &lt;schema&gt;"


def test_a_group_change_for_reviews_counts_by_title_too(client, data, db):
    a, b = make(data, title="Review the parser", size="S"), make(data, title="Write the parser", size="S")
    for task_id in (a, b):
        predict(db, task_id, 10, 20, 30)
    db.execute("INSERT INTO time_adjustments (model, size, review, factor, reason, made_by)"
               " VALUES ('m-test', 'S', true, 2, 'slow reviews', 'Morgan')")
    assert words(panel(client, a), a).startswith("Expected 20 min, 9 in 10 within 40 min")
    assert words(panel(client, b), b).startswith("Usually 10 min")


def test_expected_time_is_absent_once_done(client, data, db):
    task_id = make(data, size="S")
    set_row(db, task_id, status="done")
    db.execute("INSERT INTO agent_task_runs (task_id, worker, started_at, ended_at, result)"
               " VALUES (%s, 'worker', now() - interval '14 minutes', now(), 'done')", (task_id,))
    assert f'id="prediction-{task_id}"' not in panel(client, task_id)
