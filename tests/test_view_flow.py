"""alpha flow views (tasks 1029-1031): pages, live fragment, collector freshness and the list click-through,
against the throwaway schema."""
import datetime as dt
import re
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database, Filters
from taskdesk.flow import _arc, _pt
from taskdesk.flow_db import FlowStore


@pytest.fixture
def data(db, schema, test_dsn):
    db.execute("TRUNCATE agent_flow_events, agent_heartbeats")
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_TZ", "America/New_York")
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    with TestClient(app) as c:
        yield c


def flow(db, key, dir, lane, minutes_ago, item=None, task_id=None, label=None, detail=None):
    db.execute("INSERT INTO agent_flow_events (src_key, at, dir, lane, item, label, task_id, detail) "
               "VALUES (%s, now() - make_interval(mins => %s), %s, %s, %s, %s, %s, %s)",
               (key, minutes_ago, dir, lane, item, label, task_id, detail))


def task(db, id, assignee="beta", title="Walk the wiki"):
    db.execute("INSERT INTO agent_tasks (id, created_by, assignee, title, brief) VALUES (%s, 'alpha', %s, %s, '')",
               (id, assignee, title))


def seed(db):
    for i in (1, 2, 3):
        task(db, i)
    task(db, 4, "alpha", "Audit tests")
    # Minutes ago, kept inside today unless the test runs right after midnight (then the rail just shows less).
    flow(db, "m1", "in", "desktop", 5)
    flow(db, "m2", "in", "chat", 6, detail="whatsapp")
    flow(db, "c1", "in", "cron", 7, label="Task Desk notes ingest")
    flow(db, "t1o", "out", "beta", 9, "task:1", 1, "#1 Walk the wiki")
    flow(db, "t1b", "back", "beta", 3, "task:1", 1, "#1 Walk the wiki", "done")
    flow(db, "t2o", "out", "beta", 8, "task:2", 2, "#2 Walk the wiki")
    flow(db, "t3o", "out", "beta", 60 * 24 * 10, "task:3", 3, "#3 old")  # outside the 7-day window
    flow(db, "t4o", "out", "qwen", 4, "task:4", 4, "#4 Audit tests")
    flow(db, "p1o", "out", "cli", 4, "proc:a", None, "build / test", "pid=1")
    flow(db, "ch1", "out", "beta", 2, "chat:9", None, "message")
    db.execute("INSERT INTO agent_heartbeats (agent, component, host, at, info) "
               "VALUES ('alpha', 'flow-collector', 'alpha', now(), '{\"rows\": 3}')")


def test_now_page(client, db):
    seed(db)
    r = client.get("/graph/now")
    assert r.status_code == 200
    html = r.text
    assert 'aria-current="page">alpha now' in html
    assert 'hx-get="/graph/now/live"' in html and 'class="fnow anim"' in html
    assert re.search(r"Last 24 hours: \d+ in · \d+ handed out", html)
    assert 'href="/task/2"' in html and 'href="/task/4"' in html  # task arcs open the task
    assert "Collector last ran just now." in html
    # Task 1251: task arcs carry the pick card's data and a wide hit stroke; the picker script is loaded.
    assert '<script src="/static/js/flowpick.js" defer></script>' in html
    assert 'data-pick="4"' in html and 'data-lane="Local Qwen"' in html and 'data-name="Audit tests"' in html
    assert html.count('class="farc-hit"') == html.count('class="farc-link"') == 3  # tasks 1, 2 and 4
    assert "data-pick-card" in html and "data-pick-hi" in html
    # The CLI run and the chat message have no task: no link, no hit stroke.
    assert html.count('<path class="farc ') == 5
    # Task 1255: the task list under the chart, one row per task, newest first, each row tied to its arc.
    assert "Tasks handed out in the last 24 hours <b>3</b>" in html
    rows = re.findall(r'<a class="fprow l-\w+" href="/task/(\d+)" data-arc="(\d+)">', html)
    assert [int(t) for t, _ in rows] == [4, 2, 1]  # out 4, 8 and 9 minutes ago
    arcs = dict(re.findall(r'data-pick="(\d+)" data-arc="(\d+)"', html))
    assert all(arcs[t] == n for t, n in rows)
    assert "data-pick-style" not in html and "?pick=" not in html
    # The strip links to the list's state tabs.
    for state in ("prog", "prob", "needs"):
        assert f'href="/list?state={state}"' in html


def test_now_page_comment_dots_open_their_task(client, db):
    seed(db)
    task(db, 7, "alpha", "Fix the board")
    flow(db, "n1", "in", "taskdesk", 6, None, 7, "comment on #7", "comment")
    html = client.get("/graph/now").text
    assert '<a href="/task/7" class="fin-link"' in html and 'class="fin-hit"' in html


def test_comment_dot_hit_circle_stays_invisible():
    # Task 1255: ".fin circle { fill: var(--c) }" (0,1,1) beat ".fin-hit" (0,1,0) and painted 11 px blue blobs; the
    # transparent rule must be at least as specific as the dot's fill.
    from pathlib import Path
    css = (Path(__file__).parent.parent / "taskdesk/static/css/flow.css").read_text()
    assert ".fin .fin-hit { fill: transparent;" in css and ".fin circle { fill: var(--c); }" in css


def test_live_fragment_does_not_replay_animations(client, db):
    seed(db)
    r = client.get("/graph/now/live")
    assert r.status_code == 200
    assert r.text.lstrip().startswith('<div id="flow-now" class="fnow"')
    assert "<html" not in r.text


def test_stale_collector_is_flagged(client, db):
    seed(db)
    db.execute("UPDATE agent_heartbeats SET at = now() - interval '2 hours'")
    html = client.get("/graph/now").text
    assert 'class="ffresh stale"' in html and "the view is not live" in html
    db.execute("TRUNCATE agent_heartbeats")
    assert "has not reported yet" in client.get("/graph/now").text


def test_handoff_filter_lists_the_lanes_tasks(client, db, data):
    seed(db)
    # beta: tasks 1 and 2 in the window (3 is older); the chat message has no task.
    assert "Handed to beta in the last 7 days" in client.get("/list?handoff=beta&week=7").text
    assert sorted(t["id"] for t in data.tasks(Filters(handoff="beta", week=7))) == [1, 2]
    assert data.counts(Filters(handoff="beta", week=7))["all"] == 2
    assert data.counts(Filters(handoff="qwen", week=7))["all"] == 1


def test_unknown_handoff_is_ignored_by_the_list(client, db):
    seed(db)
    r = client.get("/list?handoff=nowhere")
    assert r.status_code == 200 and "Handed to" not in r.text


def test_empty_views(client, db):
    assert client.get("/graph/now").status_code == 200


def test_switcher_on_tasks_view(client, db):
    html = client.get("/graph").text
    assert 'aria-current="page">Tasks this week' in html and 'href="/graph/now"' in html


def test_nav_graph_lands_on_live_flow(client, db):
    # Task 2474: the Graph item in the sidebar and the phone nav opens Live flow, the landing page.
    shell = client.get("/graph/now").text.split('class="gviews"')[0]  # sidebar + phone nav, before the switcher
    assert 'href="/live"' in shell and 'href="/graph' not in shell


def test_projects_menu_sits_left_of_the_switcher(client, db):
    # Task 1048: on "Tasks this week" the menu comes before the switcher, so the switcher keeps its place.
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('fd', 'Fan Deck') ON CONFLICT DO NOTHING")
    task(db, 7, "alpha", "Fix search")
    html = client.get("/graph").text
    assert 'id="graph-projects"' in html
    assert html.index('id="graph-projects"') < html.index('class="gviews"')


def test_items_include_runs_still_out_from_earlier_days(data, db):
    seed(db)
    now = dt.datetime.now(dt.UTC)
    start = now - dt.timedelta(minutes=30)
    items = FlowStore(data).items(start, now + dt.timedelta(minutes=1), open_since=now - dt.timedelta(days=35))
    assert {i["item"] for i in items} >= {"task:1", "task:2", "task:4", "proc:a", "task:3"}
    assert next(i for i in items if i["item"] == "task:1")["back_at"] is not None


# ── alpha clock (task 1034) ──────────────────────────────────────────────────

def test_clock_page_and_live_block(client, db):
    seed(db)
    html = client.get("/graph/clock").text
    assert 'aria-current="page">alpha clock' in html and 'class="fclock"' in html
    assert re.search(r"Hours with no input from you</dt><dd>\d+ \(hatched\)", html)
    assert html.count('class="fquiet"') == int(re.search(r"<dd>(\d+) \(hatched\)", html).group(1))
    live = client.get("/graph/clock/live").text
    assert live.lstrip().startswith('<div id="flow-clock"') and "<html" not in live


def test_clock_breathes(client, db):
    """Task 1099 (option C): seconds ring inside the core and a ping at the tip, from clock.js. Task 1304: the
    dial carries no time line and no track names."""
    seed(db)
    html = client.get("/graph/clock").text
    assert html.count('<script src="/static/js/clock.js" defer></script>') == 1
    svg = re.search(r'<svg class="fclock"[^>]*>', html).group(0)
    assert 'data-clock' in svg and 'data-refresh-s="60"' in svg
    offset = int(re.search(r'data-utc-offset="(-?\d+)"', svg).group(1))
    assert offset == int(dt.datetime.now(ZoneInfo("America/New_York")).utcoffset().total_seconds() // 60)
    disc = float(re.search(r'<circle class="fcore"[^>]*r="([\d.]+)"', html).group(1))
    ring = float(re.search(r'<circle class="fsring" data-clock-ring[^>]*r="([\d.]+)"', html).group(1))
    assert ring < disc  # inside the centre, never read as a data track
    tip = re.search(r'<circle class="fhandtip" cx="([\d.]+)" cy="([\d.]+)"', html).groups()
    assert re.search(rf'<circle class="fping" cx="{tip[0]}" cy="{tip[1]}"', html)
    svg_all = re.search(r'<svg class="fclock".*?</svg>', html, re.S).group(0)
    assert "last 24 h · now" not in svg_all and "data-clock-now" not in svg_all and "ftrackname" not in svg_all
    names = re.findall(r'<circle class="ftrack"[^>]*><title>([^<]+)</title>', svg_all)
    texts = re.findall(r"<text[^>]*>([^<]*)</text>", svg_all)
    assert names and not set(names) & {t.strip() for t in texts}  # a track's name is only its hover title
    live = client.get("/graph/clock/live").text
    assert "data-clock-ring" in live and "<script" not in live  # the poll swaps markup only
    js = client.get("/static/js/clock.js")
    assert js.status_code == 200 and "data-clock-ring" in js.text


def test_clock_wall_view(client, db):
    """Task 1114 (layout B): the dial alone for a monitor, the clock page's numbers in the corners, no app chrome."""
    seed(db)
    page = client.get("/graph/clock").text
    assert 'href="/graph/clock/wall"' in page
    html = client.get("/graph/clock/wall").text
    assert '<html lang="en" class="wallpage" data-theme="dark">' in html
    assert "<title>alpha clock wall · Task Desk</title>" in html
    assert 'class="sidebar"' not in html and 'class="gviews"' not in html and "theme.js" not in html
    for src in ("/static/vendor/htmx.min.js", "/static/js/clock.js", "/static/js/wall.js"):
        assert f'<script src="{src}" defer></script>' in html
    assert 'hx-get="/graph/clock/wall/live" hx-trigger="clocktick" hx-swap="outerHTML"' in html
    assert html.count('<svg class="fclock"') == 1 and "data-wall-time" in html and "data-wall-date" in html
    wall_svg = re.search(r'<svg class="fclock".*?</svg>', html, re.S).group(0)
    assert "last 24 h · now" not in wall_svg and "ftrackname" not in wall_svg  # task 1304
    header = re.search(r"Last 24 hours: (\d+) in · (\d+) handed out · (\d+) back · (\d+) still out", page).groups()
    corners = re.findall(r'<div class="wline"><b>(\d+)</b> (?:in|handed out|back|still out)</div>', html)
    assert tuple(corners) == header
    assert re.search(r'data-wall-date>\w+day \d{1,2} \w+</div>', html)
    assert 'class="wallpage" data-theme="light">' in client.get("/graph/clock/wall?theme=light").text
    assert 'class="wallpage">' in client.get("/graph/clock/wall?theme=auto").text
    assert "data-wall-turn" not in html
    assert 'data-wall-next="/wall"' in client.get("/graph/clock/wall?turns=1").text  # task 2546
    assert 'data-theme="dark"' in client.get("/graph/clock/wall", params={"theme": '"><x'}).text
    live = client.get("/graph/clock/wall/live").text
    assert live.lstrip().startswith('<div id="flow-wall"') and "<html" not in live and "<script" not in live
    for path in ("/static/js/wall.js", "/static/css/wall.css"):
        assert client.get(path).status_code == 200


def test_clock_window_switch(client, db):
    """Task 1312 (the owner's pick of the 1-hour concept): the clock and its wall show the last 24 hours by default, a
    plain URL, or the last hour with ?window=1h. The switch sits left of the view switcher; the poll, the wall link
    and the wall's switch keep the window (and the wall's theme)."""
    seed(db)
    day, hour = client.get("/graph/clock").text, client.get("/graph/clock?window=1h").text

    def switch(html, cls="gwin"):
        return re.search(rf'<nav class="{cls}" aria-label="Clock window">.*?</nav>', html, re.S).group(0)

    def svg(html):
        return re.search(r'<svg class="fclock".*?</svg>', html, re.S).group(0)

    top = day.index('<header class="topbar">')
    head = day[top:day.index("</header>", top)]
    assert head.index('class="gwin"') < head.index('class="gviews"')  # the view switcher keeps its place
    assert re.findall(r'href="([^"]+)"', switch(day)) == ["/graph/clock", "/graph/clock?window=1h"]
    assert 'aria-current="page">24 h</a>' in switch(day) and 'aria-current="page">1 h</a>' in switch(hour)
    assert switch(day).count("aria-current") == switch(hour).count("aria-current") == 1
    # the dial: a 60-minute face, scheduled runs as diamonds, no hatched hours
    assert 'data-window="24h"' in svg(day) and 'data-window="1h"' in svg(hour)
    assert ">← 24 h ago</text>" in svg(day) and ">← 1 h ago</text>" in svg(hour)
    assert svg(hour).count('<text class="faxis') == 12 and svg(day).count('<text class="faxis') == 24
    assert svg(hour).count('<line class="fmin') == 60 and 'class="fmin' not in svg(day)
    assert 'class="fquiet"' not in svg(hour) and 'class="fquiet"' in svg(day)
    assert svg(hour).count('<path class="fsched"') == 1 and 'class="ftick' not in svg(hour)  # seed: one cron run
    assert svg(day).count('<line class="ftick tall"') == 1 and 'class="fsched"' not in svg(day)
    # the card: its header, key, Rhythm and phone bars follow the window; the poll and the wall link keep it
    assert re.search(r"Last hour: \d+ in · \d+ handed out", hour) and "Last 24 hours: " not in hour
    assert 'hx-get="/graph/clock/live" hx-trigger="clocktick" hx-swap="outerHTML"' in day
    assert 'hx-get="/graph/clock/live?window=1h" hx-trigger="clocktick" hx-swap="outerHTML"' in hour
    assert 'class="fwall" href="/graph/clock/wall"' in day
    assert 'class="fwall" href="/graph/clock/wall?window=1h"' in hour
    assert "rim diamonds = scheduled agent runs" in hour and "hatched hours" not in hour and "rim ticks" in day
    assert "Last message from you</dt>" in hour and "Busiest hour" not in hour and "Busiest hour" in day
    assert "the last hour on a 60-minute dial" in hour and "the last 24 hours on a 24-hour dial" in day
    bars = re.compile(r'<ul class="fbars" aria-label="Your inputs ([^"]+)">(.*?)</ul>', re.S)
    (lab_h, li_h), (lab_d, li_d) = bars.search(hour).groups(), bars.search(day).groups()
    assert (lab_h, li_h.count("<li"), lab_d, li_d.count("<li")) == (
        "per 5 minutes over the last hour", 12, "per hour over the last 24 hours", 24)
    live = client.get("/graph/clock/live?window=1h").text
    assert live.lstrip().startswith('<div id="flow-clock" hx-get="/graph/clock/live?window=1h"')
    assert 'data-window="1h"' in live
    # anything but 1h is the default, and nothing of it reaches the page
    odd = client.get("/graph/clock", params={"window": '"><x'}).text
    assert 'data-window="24h"' in odd and '"><x' not in odd
    # the wall: the window under the name, the switch beside the full-screen button, the theme kept
    wall = client.get("/graph/clock/wall?window=1h&theme=light").text
    assert 'class="wallpage" data-theme="light">' in wall and 'data-window="1h"' in wall
    assert re.findall(r'href="([^"]+)"', switch(wall, "wwin")) == ["/graph/clock/wall?theme=light",
                                                                  "/graph/clock/wall?window=1h&amp;theme=light"]
    assert 'aria-current="page">1 h</a>' in switch(wall, "wwin")
    assert '<div class="wname">alpha</div><div class="wsub">last hour</div>' in wall
    assert 'hx-get="/graph/clock/wall/live?window=1h" hx-trigger="clocktick" hx-swap="outerHTML"' in wall
    assert "older, still out</div>" in wall and "</b> last from you</div>" in wall and "quiet hour" not in wall
    header = re.search(r"Last hour: (\d+) in · (\d+) handed out · (\d+) back · (\d+) still out", hour).groups()
    corners = re.findall(r'<div class="wline"><b>(\d+)</b> (?:in|handed out|back|still out)</div>', wall)
    assert tuple(corners) == header
    plain = client.get("/graph/clock/wall").text
    assert re.findall(r'href="([^"]+)"', switch(plain, "wwin")) == ["/graph/clock/wall", "/graph/clock/wall?window=1h"]
    assert '<div class="wsub">last 24 hours</div>' in plain and "quiet hour" in plain
    assert 'data-window="1h"' in client.get("/graph/clock/wall/live?window=1h").text


def test_clock_hand_moves_between_polls(client, db):
    """Task 1357 (the owner: "the jump is jerky"): clock.js turns the hand on between polls, so the server draws what it
    needs: the hand, its tip and the open arcs' ring markers pointing up in a group rotated by a_now, the window in
    seconds, each open arc's start, span and radius, the seam label's radius, and the wipe clip path around the
    marks that age out (dots, rim marks, bands), never around the open arcs or the hand."""
    seed(db)
    num = re.compile(r"-?\d+(?:\.\d+)?")
    for path, span_s in (("/graph/clock", 86400), ("/graph/clock?window=1h", 3600),
                         ("/graph/clock/wall?window=1h", 3600), ("/graph/clock/live?window=1h", 3600)):
        svg = re.search(r'<svg class="fclock".*?</svg>', client.get(path).text, re.S).group(0)
        assert f'data-span-s="{span_s}"' in svg, path
        a_now = float(re.search(r'data-a-now="([\d.]+)"', svg).group(1))
        group = re.search(r'<g class="fnow" data-clock-hand transform="rotate\(([\d.]+) 380 380\)">(.*?)</g>', svg,
                          re.S)
        assert float(group.group(1)) == a_now, path
        hand = re.search(r'<line class="fhand" x1="380" y1="([\d.]+)" x2="380" y2="([\d.]+)"/>', group.group(2))
        assert float(hand.group(2)) < float(hand.group(1)) < 380  # points up, from the centre disc out
        assert re.search(r'<circle class="fhandtip" cx="380" cy="118"', group.group(2))  # R_TICK[1] + 4 = 262
        rings = re.findall(r'<circle class="fopen l-(\w+)" cx="380" cy="([\d.]+)"', group.group(2))
        tracks = re.findall(r'<g class="l-(\w+)">\s*<circle class="ftrack" cx="380" cy="380" r="(\d+)"', svg)
        assert rings and all((col, str(380 - int(float(cy)))) in tracks for col, cy in rings)  # on their track
        seam = re.search(r'<text class="fseam" data-clock-seam data-r="(\d+)" x="([\d.]+)" y="([\d.]+)"', svg)
        assert seam.group(1) == "234", path
        assert all(abs(float(v) - w) <= 0.11 for v, w in zip(seam.group(2, 3), _pt(a_now + 9, 234), strict=True)), path
        # the open arcs: drawn from data-a0 over data-span at data-r, halo and arc alike; none inside the wipe
        opens = re.findall(r'<path class="fopen(?:halo|arc)" d="([^"]+)" data-a0="([\d.]+)" data-span="([\d.]+)" '
                           r'data-r="(\d+)"', svg)
        assert opens and len(opens) % 2 == 0, path
        for d, a0, span, r in opens:
            want = [float(v) for v in num.findall(_arc(float(a0), float(span), int(r)))]
            got = [float(v) for v in num.findall(d)]
            assert len(got) == len(want) and max(abs(a - b) for a, b in zip(got, want, strict=True)) <= 0.11
        assert svg.count('<clipPath id="fclock-wipe">') == 1 and "data-clock-wipe" in svg
        for wiped in re.findall(r'<g clip-path="url\(#fclock-wipe\)">(.*?)</g>', svg, re.S):
            assert "fopenarc" not in wiped and "fhand" not in wiped
        clipped = "".join(re.findall(r'<g clip-path="url\(#fclock-wipe\)">(.*?)</g>', svg, re.S))
        for mark in ('class="fdotin', 'class="fband"', 'class="fsched"', 'class="ftick'):
            assert clipped.count(mark) == svg.count(mark), mark
    js = client.get("/static/js/clock.js").text
    for hook in ("data-clock-hand", "data-clock-seam", "data-clock-wipe", "data-a-now", "data-span-s", "path[data-a0]"):
        assert hook in js


def test_clock_wall_corners_and_controls(client, db):
    """Task 1357 (Safari at MacBook sizes): the window switch and an icon full-screen button share one row, every
    corner stat puts its number first, one run is "1 scheduled run"; corner text is sized from the room beside the
    dial and never wraps."""
    seed(db)  # one cron run in the seed
    for window in ("24h", "1h"):
        html = client.get("/graph/clock/wall" + ("?window=1h" if window == "1h" else "")).text
        row = re.search(r'<div class="wctl">(.*?)</div></div>', html, re.S).group(1)
        assert row.index('<nav class="wwin"') < row.index('<button type="button" class="wfull" data-wall-full')
        button = re.search(r"<button[^>]*>.*?</button>", row, re.S).group(0)
        assert 'aria-label="Full screen"' in button and 'title="Full screen (F)"' in button
        assert re.sub(r"<[^>]+>", "", button).strip() == ""  # an icon, no text
        corners = re.findall(r'<div class="wline">(.*?)</div>', html)
        assert len(corners) == (7 if window == "1h" else 7 - (0 if "busiest hour" in html else 1))
        assert all(line.startswith("<b>") for line in corners), corners
        assert "<b>1</b> scheduled run</div>" in html and ">1 scheduled run</text>" in html
    css = client.get("/static/css/wall.css").text
    assert "--u: min(1vh, calc(var(--wc-w) / 26))" in css and "white-space: nowrap" in css
    assert "@media (max-aspect-ratio: 28/25)" in css


def test_clock_without_data(client, db):
    for path in ("/graph/clock", "/graph/clock/wall"):
        r = client.get(path)
        assert r.status_code == 200 and "has not reported yet" in r.text


def test_switcher_lists_four_views(client, db):
    html = client.get("/graph/clock").text
    nav = html[html.index('class="gviews"'):]
    nav = nav[:nav.index("</nav>")]
    assert re.findall(r'href="([^"]*)"', nav) == ["/live", "/graph", "/graph/now", "/graph/clock"]


def test_dropped_graph_views_redirect(client, db):
    for src, dst in (("/graph/lanes", "/graph/now"), ("/graph/lanes/live", "/graph/now"), ("/graph/inout", "/graph")):
        r = client.get(src, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == dst


def test_no_links_to_dropped_graph_views():
    # ARCHITECTURE.md's route table names both addresses, as redirects; nothing else may.
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    seen = 0
    for folder in ("taskdesk/templates", "taskdesk/static/js", "docs"):
        for path in (root / folder).rglob("*"):
            if path.is_file() and path.suffix in (".html", ".js", ".md", ".toml"):
                seen += 1
                for line in path.read_text(errors="ignore").splitlines():
                    if "303 redirect" not in line:
                        assert "/graph/lanes" not in line and "/graph/inout" not in line, path
    assert seen > 50


def test_clock_and_now_classes_have_a_style_rule():
    # The dial is shared with the wall view: a rule deleted with another view leaves black shapes there, and no
    # request test notices.
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "taskdesk"
    css = "".join((root / "static/css" / name).read_text() for name in ("flow.css", "graph.css"))
    unstyled = {"fnow"}  # a hook for flowpick.js and the tests
    checked = set()
    for name in ("_clock_dial", "_clock_live", "_now_live"):
        html = re.sub(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", " ", (root / f"templates/graph/{name}.html").read_text(),
                      flags=re.S)
        for value in re.findall(r'class="([^"]*)"', html):
            checked |= {c for c in value.split() if re.fullmatch(r"f[a-z][a-z0-9-]*", c)}
    missing = {c for c in checked - unstyled if not re.search(rf"\.{re.escape(c)}(?![\w-])", css)}
    assert len(checked) > 20 and not missing, missing


def test_overlapping_includes_work_that_began_before_the_window(data, db):
    seed(db)
    flow(db, "t5o", "out", "beta", 60 * 48, "task:5", 5, "#5 long")
    flow(db, "t5b", "back", "beta", 10, "task:5", 5, "#5 long", "done")          # back inside the window
    flow(db, "t6o", "out", "beta", 60 * 48, "task:6", 6, "#6 old")
    flow(db, "t6b", "back", "beta", 60 * 40, "task:6", 6, "#6 old", "done")      # back before it: not shown
    now = dt.datetime.now(dt.UTC)
    got = {i["item"] for i in FlowStore(data).overlapping(now - dt.timedelta(minutes=30), now + dt.timedelta(minutes=1),
                                                          now - dt.timedelta(days=35))}
    assert {"task:5", "task:3", "task:1", "task:2"} <= got and "task:6" not in got
