"""Finance, Efficiency view (task 2507). All runs are made up; "alpha" is the main agent of the example seed."""
import html as html_lib
import re

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps, fin_db, finance_efficiency
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from tests.test_task_time_predictions import adjust, event, predict, run, task

SONNET, GEMINI = "Claude Code Sonnet", "Gemini 3"


@pytest.fixture
def data(db, schema, test_dsn):
    fin_db._CACHES.clear()
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()
    fin_db._CACHES.clear()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def group(db, n, size="M", worker=SONNET, minutes=10, title="t", **cols):
    out = []
    for i in range(n):
        tid = task(db, size=size, worker=worker, title=title, **cols)
        run(db, tid, minutes=minutes + i % 3, worker=worker)
        out.append(tid)
    return out


def listed(client, href):
    """The "All" tab count of a list link."""
    page = client.get(html_lib.unescape(href))
    assert page.status_code == 200
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page.text))
    return int(re.search(r"\bAll (\d+)", text)[1])


def stated(html):
    """(number shown or stated, href) of every list link on the page."""
    out = []
    for attrs, text in re.findall(r'<a class="num" ([^>]*)>([^<]*)</a>', html):
        href = re.search(r'href="([^"]+)"', attrs)[1]
        title = re.search(r'title="(\d+)', attrs)
        out.append((int(title[1]) if title else int(text) if text.isdigit() else None, href))
    return out


def sections(html):
    return {m[0]: m[1] for m in re.findall(r'<article class="ef-size" data-size="(\w+)">(.*?)</article>', html, re.S)}


def names(section):
    return re.findall(r'<span class="ef-name"><i></i>([^<]*)</span>', section)


def test_panels_rows_and_verdict(client, db):
    group(db, 21, "M", SONNET, minutes=30)
    group(db, 20, "M", GEMINI, minutes=5)
    group(db, 3, "M", "Claude Code Opus", minutes=1)  # thin: after the others although quickest
    group(db, 2, "M", "Claude Code Haiku")  # under 3: no row
    group(db, 25, "S", SONNET)  # one model with enough tasks: nothing to compare
    html = client.get("/finance/efficiency").text
    found = sections(html)
    assert list(found) == ["S", "M", "XS", "L"]
    assert names(found["M"]) == ["Gemini", "Claude Sonnet", "Claude Opus"]
    assert "Quickest to an accepted result: <b>Gemini</b>" in found["M"]
    assert found["M"].count("ef-thin") == 1
    assert "Too few tasks per model to compare yet" in found["S"]
    assert names(found["XS"]) == [] and "No model has 3 tasks" in found["XS"]
    assert "Too few tasks per model to compare yet" in found["L"]
    assert "style=" not in html.split('class="fin-main fin-eff"')[1]


def test_redo_is_hatched_after_the_typical_time(client, db):
    ids = group(db, 4, minutes=10)
    run(db, ids[0], start=100, minutes=40)  # a second run: redo
    event(db, ids[0], "retried", 90)
    html = client.get("/finance/efficiency").text
    view = db.execute("SELECT * FROM worker_efficiency").fetchone()
    assert view["accepted_minutes"] > view["typical_minutes"]
    assert '<rect class="redo"' in html and ">75%</a>" in html


def test_gpt_has_its_own_label_colour_and_drilldown(client, db):
    group(db, 3, worker="GPT (ChatGPT) on beta")
    page = client.get("/finance/efficiency")
    assert page.status_code == 200
    panel = sections(page.text)["M"]
    assert names(panel) == ["GPT (ChatGPT)"]
    assert 'data-pc="2"' in panel
    assert listed(client, "/list?efficiency=gpt.M.work") == 3


def test_every_number_lists_exactly_its_tasks(client, db):
    ids = group(db, 6)
    event(db, ids[0], "failed", 1)
    event(db, ids[1], "reopened", 1)
    db.execute("INSERT INTO agent_tasks (created_by, assignee, title, brief, status, parent_id, result, size) "
               "VALUES ('o', 'beta', 'Review it', 'b', 'done', %s, 'VERDICT: CHANGES', 'S')", (ids[2],))
    run(db, ids[3], start=50, rework=True)
    blocked = task(db, status="blocked")
    run(db, blocked)
    running = task(db, status="running")
    run(db, running)  # not finished: in no group
    parent = task(db)  # a lane copy's parent: counted once, as the copy
    event(db, parent, "claimed", 0)
    event(db, parent, "done", 20)
    event(db, parent, "failed", 1)
    group(db, 1, parent_id=parent)
    group(db, 3, worker="alpha main")  # the main agent is left out
    group(db, 4, size="XS", worker=GEMINI)
    group(db, 3, title="Review the thing")
    for kind in ("", "?kind=reviews"):
        links = stated(client.get("/finance/efficiency" + kind).text)
        assert links
        for n, href in links:
            if n is not None:
                assert listed(client, href) == n, href
    for row in db.execute("SELECT * FROM worker_efficiency").fetchall():
        key = f"{row['model']}.{row['size']}.{'review' if row['review'] else 'work'}"
        assert len(data_ids(client, key)) == row["tasks"], key
        assert len(data_ids(client, key, accepted=True)) == row["accepted_first_time"], key


def data_ids(client, key, accepted=False):
    store = client.app.state.db
    return store.tasks(Filters(efficiency=key, accepted=accepted), limit=1000)


def test_reviews_are_apart(client, db):
    group(db, 3, "M", SONNET)
    group(db, 3, "M", GEMINI, title="Review a change")
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('a', 'A')")
    db.execute("UPDATE agent_tasks SET project = 'a'")
    work = client.get("/finance/efficiency").text
    reviews = client.get("/finance/efficiency?kind=reviews").text
    assert names(sections(work)["M"]) == ["Claude Sonnet"]
    assert names(sections(reviews)["M"]) == ["Gemini"]
    assert 'href="/finance/efficiency" aria-current="page">Work' in work
    assert 'href="/finance/efficiency?kind=reviews" aria-current="page">Reviews' in reviews
    assert 'name="kind" value="reviews"' in reviews  # the projects form keeps the switch


def test_empty_database(client, db):
    html = client.get("/finance/efficiency").text
    assert html.count("Too few tasks per model to compare yet") == 4
    assert "0 finished work tasks with a prediction so far; the chart shows from 20." in html
    assert "ef-plot" not in html


def predicted_tasks(db, n, minutes, typical=10, limit=30, **cols):
    out = []
    for _ in range(n):
        tid = task(db, status="queued", **cols)
        predict(db, tid, typical=typical, limit=limit)  # before the run: a started task's prediction is kept
        db.execute("UPDATE agent_tasks SET status = 'done' WHERE id = %s", (tid,))
        run(db, tid, minutes=minutes)
        out.append(tid)
    return out


def test_under_twenty_predicted_tasks_one_line(client, db):
    predicted_tasks(db, 19, 10)
    html = client.get("/finance/efficiency").text
    assert "19</a> finished work tasks with a prediction so far" in html
    assert "ef-plot" not in html and "Stayed within the limit" not in html
    assert listed(client, "/list?predicted=work") == 19


def test_predicted_against_real(client, db):
    predicted_tasks(db, 14, 10)  # within, close
    predicted_tasks(db, 4, 30)  # on the limit: within; 3 x typical: not close
    predicted_tasks(db, 2, 45)  # over
    changed = predicted_tasks(db, 1, 45)  # over the raw limit, within the changed one
    adjust(db, task=changed[0], factor=4, **{"from": "2026-01-01"})  # in force when the task finished
    html = client.get("/finance/efficiency").text
    assert html.count('<circle class="ov"') == 6  # 3 over, in the desktop and the phone chart
    assert ">86%</a>" in html and ">67%</a>" in html  # 18 and 14 of 21, raw
    assert "Predictions changed afterwards:" in html and ">100%</a> stayed within the limit" in html
    links = stated(html)
    for n, href in links:
        if n is not None:
            assert listed(client, href) == n, href
    assert {18, 14, 21, 1} <= {n for n, _ in links}
    assert "Stayed within" not in client.get("/finance/efficiency?kind=reviews").text


def test_model_name_with_markup_stays_text(client, db):
    group(db, 3)
    db.execute("UPDATE agent_models SET label = %s WHERE key = 'sonnet'", ('<img src=x onerror="a">',))
    try:
        html = client.get("/finance/efficiency").text
    finally:
        db.execute("UPDATE agent_models SET label = 'Claude Sonnet' WHERE key = 'sonnet'")
    assert "<img" not in html and "&lt;img src=x onerror=&#34;a&#34;&gt;" in html


@pytest.mark.parametrize("query", ["efficiency=sonnet", "efficiency=a'b.M.work", "accepted=1", "predicted=all",
                                   "pred_part=within"])
def test_bad_list_values_are_dropped(client, db, query):
    group(db, 2)
    assert listed(client, f"/list?{query}") == 2


def test_list_chips(client, db):
    group(db, 2)
    html = client.get("/list?efficiency=sonnet.M.work&accepted=1").text
    assert "Efficiency: sonnet, size M, work" in html and "Accepted first time ×" in html
    assert "Within the limit ×" in client.get("/list?predicted=work&pred_part=within").text


def test_axis_and_durations():
    assert [finance_efficiency.duration(m) for m in (0.5, 8.2, 59.7, 78, 900)] == \
        ["<1 min", "8 min", "1 h 00", "1 h 18", "15 h"]
    assert finance_efficiency.axis_top([5]) == 360 and finance_efficiency.axis_top([500]) == 720
