"""End-to-end browser walk of the read-only Task Desk (task 973) on the scratch schema taskdesk_review (never public).
Every step is checked against the database. Setup in README.md here.
Usage: walk.py OUT_DIR [--desktop WxH] [--phone WxH]. The wall screens and the 360 px phone keep their sizes."""
import datetime as dt
import os
import re
import sys
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright
from walklib import (
    BASE,
    NEEDS,
    arguments,
    check,
    finish,
    main_key,
    no_overflow,
    owner_key,
    skip,
    sql,
    sql_rows,
    watch_errors,
)

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from taskdesk.views.flow import local_tz  # noqa: E402, F401

ARGS = arguments(__doc__)
OUT = ARGS.out
os.makedirs(OUT, exist_ok=True)
OWNER, MAIN = owner_key(), main_key()  # from the registry
MAIN_NAME = sql(f"select label from entity_agents where kind = 'lane' and host_key = '{MAIN}'"
                " order by sort desc, key desc") or MAIN  # Registry.main_name (sql takes the last row)
WRITE_PATHS = re.compile(r"/task/\d+/(action|edit|deps|preview)|/new\b|/project/[^/]+/edit")


def needs_count():
    return int(sql(f"select (select count(*) from agent_task_dash where {NEEDS})"
                   " + (select count(*) from agent_notes where kind = 'ask' and state = 'question')"))


def badge(page, where=".sidebar"):
    b = page.locator(f"{where} .nbadge")
    return int(b.inner_text()) if b.count() else 0


def card_column(page, task_id):
    return page.evaluate(f"(document.querySelector('#columns .card[data-id=\"{task_id}\"]')"
                         "?.closest('.cards') || {}).dataset?.key ?? null")


def list_total(page):
    """Rows the list page reports: the pager's 'of N', else the rows on the page."""
    pager = page.locator(".pager .mut")
    if pager.count():
        m = re.search(r"of (\d+)|(\d+) tasks", pager.first.inner_text())
        if m:
            return int(m.group(1) or m.group(2))
    return page.locator("tr[id^='row-']").count()


# Tasks used by the walk: a To do task with a brief and history (the panel, a comment, a question, the drag)
# and a second To do task that is set running (the locked display).
# T needs a project, a brief and history; one with dependencies comes first (Waits on / Blocks).
USABLE = ("select d.id, d.project from agent_task_dash d join agent_tasks t on t.id = d.id"
          " where d.project is not null and t.brief <> ''"
          " and exists (select 1 from agent_task_events e where e.task_id = d.id)")
PREFER = (" order by exists (select 1 from agent_task_deps x where x.task_id = d.id or x.depends_on = d.id) desc,"
          " d.id desc limit 1")
found = sql_rows(f"{USABLE} and d.state = 'todo'{PREFER}")
if not found:
    # A copy of live data can have an empty queue: then the walk queues a task on hold, in its scratch schema only.
    found = sql_rows(f"{USABLE} and d.state = 'waiting' and d.kind = 'task' and t.project is not null"
                     f" and d.assignee is distinct from '{OWNER}'{PREFER}")
    if not found:
        sys.exit("walk: no task to use: no To do task and no task on hold with a project, a brief and history")
    # started_at too: the view shows a queued task that has started as In progress, not To do
    sql(f"update agent_tasks set status = 'queued', hold_reason = null, started_at = null where id = {found[0][0]}")
    print(f"empty queue: task #{found[0][0]} taken off hold for the walk", flush=True)
T, PROJ = found[0]
TITLE = sql(f"select title from agent_tasks where id = {T}")
# A task on hold does as well here: the walk sets it running itself.
LOCKED = sql(f"select id from agent_task_dash where state in ('todo', 'waiting') and id <> {T}"
             " order by state = 'todo' desc, id desc limit 1")
if not LOCKED:
    sys.exit(f"walk: no second task to use: no To do or waiting task besides #{T}")
print(f"walk task #{T} ({PROJ}), locked row #{LOCKED}", flush=True)

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport=ARGS.desktop, color_scheme="dark", device_scale_factor=1.5)
    errs = []
    watch_errors(pg, errs)
    pg.on("dialog", lambda d: d.accept())

    # 1. board loads; badge = Needs you; no New task button on any screen
    pg.goto(BASE + "/board"); pg.wait_for_timeout(1500)
    check("board loads with its columns", pg.locator("#columns .col").count() >= 6, pg.locator("#columns .col").count())
    n0 = needs_count()
    check("Board badge = tasks waiting on the owner + open questions", badge(pg) == n0, (badge(pg), n0))
    check("Needs you column count = badge", pg.inner_text("#colh-needs .n").strip() == str(n0), pg.inner_text("#colh-needs .n"))
    pg.screenshot(path=OUT + "/walk_1_board.png")
    for path in ("/board", "/list", "/projects", f"/project/{PROJ}", "/live"):
        if path != "/board":
            pg.goto(BASE + path); pg.wait_for_timeout(1000)
        # the whole text, not a part of it: a task's title may hold the words
        n = (pg.get_by_role("link", name="New task", exact=True).count()
             + pg.get_by_role("button", name="New task", exact=True).count()
             + pg.locator('a[href="/new"], [hx-get="/new"]').count())
        check(f"no New task button on {path}", n == 0, n)

    # 2. open a task from the board: read-only panel with title, brief, deps, history, comments
    pg.goto(BASE + f"/board?project={PROJ}"); pg.wait_for_timeout(1500)
    pg.click(f'#columns .card[data-id="{T}"]'); pg.wait_for_timeout(1500)
    panel = pg.locator("#panel")
    check("panel opens from a board card", panel.locator(f"#ptitle-{T}").inner_text().strip() == TITLE,
          panel.inner_text()[:120])
    check(f"url pushed to /task/{T}", pg.url.endswith(f"/task/{T}"), pg.url)
    check("panel shows the brief", panel.locator(f"#brief-{T}").count() == 1)
    check("panel shows Waits on / Blocks", panel.locator(f"#waits-{T}").count() == 1 and panel.locator(f"#blocks-{T}").count() == 1)
    n_ev = int(sql(f"select count(*) from agent_task_events where task_id = {T}"))
    check("panel history lists every event", panel.locator(f"#history-{T} li.ev").count() == n_ev,
          (panel.locator(f"#history-{T} li.ev").count(), n_ev))
    posts = pg.evaluate("[...document.querySelectorAll('#panel form, #panel [hx-post], #panel [hx-put], #panel [hx-delete]')]"
                        ".map(e => e.getAttribute('hx-post') || e.getAttribute('action') || e.getAttribute('hx-put')"
                        " || e.getAttribute('hx-delete') || '')")
    check("panel: no form posts to action/edit/deps", not any(WRITE_PATHS.search(u) for u in posts), posts)
    check("panel: every write goes to the notes routes", all(u.startswith(("/notes/task/", "/note/")) for u in posts if u), posts)
    btns = pg.evaluate("[...document.querySelectorAll('#panel button')].filter(e => !e.closest('.sec[id^=comments-]'))"
                       ".map(e => e.textContent.trim()).filter(Boolean)")
    check("panel: no state buttons outside Comments", not set(btns) & {"Edit", "Hold", "Release", "Done", "Reopen", "Start", "Stop", "Cancel", "Retry"}, btns)
    check("panel: open task starts with Brief open and Details/History folded",
          pg.evaluate(f"document.getElementById('tbrief-{T}').open && !document.getElementById('details-{T}').open && !document.getElementById('thistory-{T}').open"))
    panel.locator(f"#details-{T} > summary").click()
    panel.locator(f"#thistory-{T} > summary").click()
    panel.locator(f"#comments-{T} .nwrite textarea[name=body]").fill("walk draft")
    pg.evaluate(f"htmx.ajax('GET', '/task/{T}', {{target: '#panel', swap: 'innerHTML'}})")
    pg.wait_for_timeout(1200)
    check("panel refresh keeps opened details and half-written comment",
          pg.evaluate(f"document.getElementById('details-{T}').open && document.getElementById('thistory-{T}').open")
          and panel.locator(f"#comments-{T} .nwrite textarea[name=body]").input_value() == "walk draft")
    pg.screenshot(path=OUT + "/walk_2_panel.png")

    # a link to a folded part opens it once; the reader may close it again, also when the page refreshes itself
    pt = b.new_page(viewport=ARGS.desktop, color_scheme="dark")
    pt.goto(f"{BASE}/task/{T}#history-{T}", wait_until="networkidle")
    is_open = f"document.getElementById('thistory-{T}').open"
    check("task page: #history-N opens the history", pt.evaluate(is_open))
    pt.locator(f"#thistory-{T} > summary").click()
    pt.evaluate(f"htmx.ajax('GET', '/task/{T}', {{target: '#task-page', swap: 'innerHTML'}})")
    pt.wait_for_timeout(1200)
    check("task page: a part the reader closed stays closed after a refresh", not pt.evaluate(is_open))
    pt.close()

    # 3. comment in the task panel (Ctrl+Enter)
    box = panel.locator(f"#comments-{T} .nwrite textarea[name=body]")
    box.fill("walk comment: read-only panel check"); box.press("Control+Enter"); pg.wait_for_timeout(1500)
    row = sql_rows("select id, state, coalesce(task_id::text, ''), created_by, kind from agent_notes"
                   " where body = 'walk comment: read-only panel check' order by id desc limit 1")
    check("comment stored (open, task_id set, by the owner)", row and row[0][1:] == ["open", T, OWNER, "note"], row)
    check("comment shown in the thread", row and panel.locator(f"#note-{row[0][0]}").count() == 1)
    pg.screenshot(path=OUT + "/walk_3_comment.png")
    pg.keyboard.press("Escape"); pg.wait_for_timeout(500)

    # 4. dragging a card does not move it (no Sortable)
    pg.goto(BASE + f"/board?project={PROJ}"); pg.wait_for_timeout(1500)
    before = sql(f"select status || '/' || coalesce(hold_reason, '') from agent_tasks where id = {T}")
    check("card starts in To do", card_column(pg, T) == "todo", card_column(pg, T))
    pg.locator(f'#columns .card[data-id="{T}"]').drag_to(pg.locator("#col-hold"), target_position={"x": 60, "y": 40})
    pg.wait_for_timeout(1500)
    pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
    check("dragged card stays in To do", card_column(pg, T) == "todo", card_column(pg, T))
    check("drag saved nothing", sql(f"select status || '/' || coalesce(hold_reason, '') from agent_tasks where id = {T}") == before)
    check("no Sortable on the page", pg.evaluate("typeof window.Sortable === 'undefined'"))

    # 5. agent question on the task: Needs you card and badge, answered from the panel
    qid = sql(f"select note_ask_new(p_actor => '{MAIN}', p_question => 'Walk question?', p_task_id => {T})")
    pg.goto(BASE + "/board"); pg.wait_for_timeout(1500)
    qcard = pg.locator(f'#col-needs .qcard[data-question="{qid}"]')
    check("question card in Needs you", qcard.count() == 1 and "Walk question?" in qcard.inner_text())
    check("Board badge up by one", badge(pg) == n0 + 1, (badge(pg), n0))
    check("Needs you count up by one", pg.inner_text("#colh-needs .n").strip() == str(n0 + 1))
    pg.screenshot(path=OUT + "/walk_4_question_card.png")
    qcard.locator("a.t").click(); pg.wait_for_timeout(1800)
    ask = pg.locator(f"#note-{qid}")
    check("question card opens the task with the Answer box", ask.locator(f"#note-{qid}-answer").count() == 1)
    pg.fill(f"#note-{qid}-answer", "Walk answer.")
    pg.screenshot(path=OUT + "/walk_5_answer.png")
    ask.locator('button:has-text("Answer")').click(); pg.wait_for_timeout(1500)
    q = sql_rows(f"select state, coalesce(outcome, '') from agent_notes where id = {qid}")[0]
    ans = sql_rows(f"select id, state, coalesce(task_id::text, ''), created_by from agent_notes where reply_to = {qid}")
    check("question ingested, outcome 'Answered in N<id>'", ans and q == ["ingested", f"Answered in N{ans[0][0]}"], (q, ans))
    check("answer is a new open note on the task", ans and ans[0][1:] == ["open", T, OWNER], ans)
    check("answer shown in the thread", ans and pg.locator(f"#note-{ans[0][0]}").count() == 1)
    pg.goto(BASE + "/board"); pg.wait_for_timeout(1500)
    check("question card gone from Needs you", pg.locator(f'.qcard[data-question="{qid}"]').count() == 0)
    check("Board badge back down", badge(pg) == n0, (badge(pg), n0))

    # 5b. one-line lane alerts (B6): present only when a lane is paused or down
    pause_rows = sql("select e.key, e.label from agent_lane_pause p join entity_agents e on e.key = p.agent where p.paused_until is null or p.paused_until > now() order by p.agent")
    paused_keys = [r["key"] for r in pause_rows]
    shown_paused = pg.locator("#columns .lanes .lane.is-paused").evaluate_all("els => els.map(e => e.dataset.lane)")
    check("board: paused lanes = active pauses", shown_paused == paused_keys, (shown_paused, paused_keys))
    lines = pg.locator("#columns .lanes .lane.is-paused").all_inner_texts()
    for row in pause_rows:
        check(f"pause alert for {row['label']}", any(f"{row['label']} paused until " in t for t in lines), lines)
    check("board: lanes strip shows only paused or down lanes",
          pg.locator("#columns .lanes .lane:not(.is-paused):not(.is-down)").count() == 0)

    # 5c. On hold three counts equal the lists they open (B6)
    for reason in ("manual", "deps", "scheduled"):
        row = pg.locator(f'#col-hold a.hrow[data-hold="{reason}"]')
        n_hold = int(row.locator(".hn").inner_text())
        href = row.get_attribute("href")
        pg.goto(BASE + href); pg.wait_for_timeout(800)
        check(f"board On hold {reason}: count = list total", list_total(pg) == n_hold, (n_hold, list_total(pg), href))
        pg.goto(BASE + "/board"); pg.wait_for_timeout(800)

    # 5d. Tasks switcher keeps its place across /tasks, /board, /list, /projects
    tv_boxes = {}
    for path in ("/tasks", "/board", "/list", "/projects"):
        pg.goto(BASE + path); pg.wait_for_timeout(700)
        bb = pg.locator(".tviews").bounding_box()
        tv_boxes[path] = tuple(round(bb[k]) for k in ("x", "y", "width", "height"))
    check("tasks switcher keeps its box across Needs you, Board, List, Projects", len(set(tv_boxes.values())) == 1, tv_boxes)

    # 6. Live and the main agent's flow views (tasks 1030-1032, 2776): switcher, live block, strip = DB, task lanes
    # click through to exactly the number shown (the list's handoff filter = the chart's SQL)
    # task 2474: the Live nav item (the Graph's landing page) lands on Live flow, and the switcher sits in the same place on every view
    pg.goto(BASE + "/board"); pg.wait_for_timeout(800)
    pg.locator('.navlink[href="/live"]').first.click(); pg.wait_for_load_state()
    check("nav Live lands on Live flow", pg.url.endswith("/live")
          and pg.locator('.gviews a[aria-current="page"]').inner_text() == "Live flow", pg.url)
    # task 2497: the wall view of Live flow, there and back (errs above covers its console)
    pg.locator('a.lv-wall[href="/live/wall"]').click(); pg.wait_for_selector(".lw-box")
    check("live wall: its own page with counts, boxes and lines", pg.url.endswith("/live/wall")
          and pg.locator(".sidebar").count() == 0 and pg.locator(".lw-count").count() == 5
          and pg.locator(".lw-wires path").count() > 0, pg.url)
    pg.screenshot(path=OUT + "/walk_6b_live_wall.png")
    pg.mouse.move(5, 5)
    pg.locator('a.lw-tool[href="/live"]').click(); pg.wait_for_load_state()
    check("live wall: links back to Live flow", pg.url.endswith("/live"), pg.url)
    spots = set()
    for path in ("/live", "/graph/now", "/graph/clock"):
        pg.goto(BASE + path); pg.wait_for_timeout(700)
        bb = pg.locator(".gviews").bounding_box()
        spots.add((round(bb["x"]), round(bb["y"]), round(bb["width"])))
    check("view switcher keeps its place across the Graph views", len(spots) == 1, spots)
    # task 2713: the nav is Live, Usage, Calendar, Tasks, Wiki and More (the menu holds Finance and Scheduled)
    hrefs = pg.eval_on_selector_all(".nav .navlink", "els => els.map(e => e.getAttribute('href'))")
    check("nav: Live, Usage, Calendar, Tasks, Wiki, then More (no address)",
          hrefs == ["/live", "/finance/usage", "/calendar", "/tasks", "/wiki", None], hrefs)
    # task 1592: the Finance switcher keeps its box on its views (task 2713: Usage is not one of them)
    boxes = {}
    for path, name in (("/finance", "Spend"), ("/finance/planned", "Planned"), ("/finance/efficiency", "Efficiency")):
        pg.goto(BASE + path); pg.wait_for_timeout(700)
        bb = pg.locator(".fviews").bounding_box()
        boxes[path] = tuple(round(bb[k]) for k in ("x", "y", "width", "height"))
        check(f"finance {path}: switcher marks {name}", pg.locator('.fviews a[aria-current="page"]').inner_text() == name)
        check(f"finance {path}: projects menu is left of the switcher",
              pg.locator("#finance-projects").count() == 0 or
              pg.locator("#finance-projects").bounding_box()["x"] < bb["x"])
    check("finance switcher keeps its box across Spend, Planned and Efficiency", len(set(boxes.values())) == 1, boxes)
    pg.goto(BASE + "/graph/now"); pg.wait_for_timeout(1800)
    check("main agent now: switcher marks the view", pg.locator('.gviews a[aria-current="page"]').inner_text() == f"{MAIN_NAME} now")
    check("main agent now: rail renders", pg.locator("svg.frail").count() == 1 and pg.locator("svg.frail .fecg").count() == 2)
    check("main agent now: refreshes itself every 60 s",
          pg.get_attribute("#flow-now", "hx-trigger") == "every 60s" and pg.get_attribute("#flow-now", "hx-get") == "/graph/now/live")
    strip = {k: int(pg.locator(f'.fstrip a[href="/list?state={k}"] b').inner_text()) for k in ("prog", "prob", "needs")}
    db_strip = {k: int(sql("select count(*) from agent_task_dash where " + (f"state = '{s}'" if s else NEEDS)))
                for k, s in (("prog", "in progress"), ("prob", "problem"), ("needs", None))}
    check("main agent now: strip counts = DB", strip == db_strip, (strip, db_strip))
    links = pg.locator("svg.frail a.farc-link")
    if links.count():
        href = links.first.get_attribute("href")
        check("main agent now: task arcs open a task", re.fullmatch(r"/task/\d+", href or "") is not None, href)
    pg.screenshot(path=OUT + "/walk_6b_flow_now.png")
    # task 1251: the task arc nearest the pointer lights up with a card, a click opens that task, and arcs without a
    # task never catch the pointer
    free = pg.evaluate("() => [...document.querySelectorAll('svg.frail path.farc')].filter(p => !p.closest('a'))"
                       ".map(p => getComputedStyle(p).pointerEvents)")
    check("main agent now: arcs without a task never catch the pointer", all(v == "none" for v in free), set(free))
    if links.count():
        spot = pg.evaluate("""() => { const svg = document.querySelector('svg.frail');
          const path = svg.querySelector('a.farc-link path.farc'), len = path.getTotalLength(); let low = null;
          for (let s = 0; s <= len; s += 2) { const q = path.getPointAtLength(s); if (!low || q.y > low.y) low = q; }
          const p = new DOMPoint(low.x, low.y).matrixTransform(svg.getScreenCTM()); return {x: p.x, y: p.y}; }""")
        pg.mouse.move(spot["x"], spot["y"] + 10); pg.wait_for_timeout(400)
        card = pg.evaluate("() => { const c = document.querySelector('[data-pick-card]');"
                           " return c.classList.contains('on') ? c.querySelector('[data-k=id]').textContent : null; }")
        check("main agent now: 10 px off an arc shows its task in the tooltip", re.fullmatch(r"#\d+", card or "") is not None,
              card)
        # task 1255 (the owner's pick): the tooltip rides above the main agent's line, the other arcs only step back
        tip = pg.evaluate("""() => { const svg = document.querySelector('svg.frail');
          const spine = new DOMPoint(0, +svg.getAttribute('data-pick-spine')).matrixTransform(svg.getScreenCTM()).y;
          const ops = [...svg.querySelectorAll('path.farc')].map(x => +getComputedStyle(x).opacity);
          return {above: document.querySelector('[data-pick-card]').getBoundingClientRect().bottom <= spine - 10,
                  minop: Math.min(...ops)}; }""")
        check("main agent now: tooltip above the main agent's line, other arcs stay visible", tip["above"] and tip["minop"] >= 0.13,
              tip)
        pg.screenshot(path=OUT + "/walk_6b_flow_now_pick.png")
        pg.mouse.click(spot["x"], spot["y"] + 10); pg.wait_for_load_state(); pg.wait_for_timeout(800)
        check("main agent now: a click opens the picked task", bool(card) and pg.url.endswith("/task/" + card[1:]), pg.url)
    # task 1255: the task list under the chart, one row per task handed out in the window (= SQL), tied to its arc
    pg.goto(BASE + "/graph/now"); pg.wait_for_timeout(1200)
    rows = pg.evaluate("""() => { const arcs = Object.fromEntries([...document.querySelectorAll('a.farc-link')]
        .map(a => [a.getAttribute('data-arc'), a.getAttribute('data-pick')]));
      return [...document.querySelectorAll('.fprow')].map(r => [r.getAttribute('href'), arcs[r.getAttribute('data-arc')]]); }""")
    in_db = int(sql("select count(distinct task_id) from agent_flow_items where task_id is not null"
                    " and out_at >= now() - interval '24 hours'"))
    check("main agent now: task list = distinct tasks handed out in 24 h (DB)", len(rows) == in_db, (len(rows), in_db))
    check("main agent now: every row is tied to its task's arc", all(h == f"/task/{t}" for h, t in rows), rows[:3])
    if rows:
        first = pg.locator(".fprow").first
        first.scroll_into_view_if_needed(); first.hover(); pg.wait_for_timeout(300)
        lit = pg.evaluate("() => document.querySelector('[data-pick-hi]').classList.contains('on')")
        check("main agent now: hovering a row lights its arc", lit)
        first.click(); pg.wait_for_load_state(); pg.wait_for_timeout(600)
        check("main agent now: a row opens its task", pg.url.endswith(rows[0][0]), pg.url)
    # task 1034: <main agent> clock
    pg.goto(BASE + "/graph/clock"); pg.wait_for_timeout(1500)
    check("main agent clock: renders and refreshes on the minute (clock.js fires clocktick)",
          pg.locator("svg.fclock").count() == 1 and pg.get_attribute("#flow-clock", "hx-trigger") == "clocktick")
    quiet = pg.locator(".fstats dd").nth(2).inner_text()
    check("main agent clock: hatched hours = the number in Rhythm",
          quiet.startswith(f"{pg.locator('path.fquiet').count()} (hatched)"), quiet)
    check("main agent clock: one track per lane in the legend",
          pg.locator("circle.ftrack").count() == pg.locator(".fkey .kband").count() > 0)
    # task 1304: no "last 24 h · now" line and no track names on the dial (a track's name is its hover title)
    dial = pg.evaluate("""(() => { const s = document.querySelector('svg.fclock');
      const names = new Set([...s.querySelectorAll('circle.ftrack > title')].map(t => t.textContent.trim()));
      const texts = [...s.querySelectorAll('text')].map(t => t.textContent.trim());
      return {names: names.size, named: texts.filter(t => names.has(t)), timeline: texts.filter(t => t.includes('now'))}; })()""")
    check("main agent clock: the dial shows no track names and no 'last 24 h · now' line",
          dial["names"] > 0 and not dial["named"] and not dial["timeline"], dial)
    # task 1099: the hand breathes (clock.js): ring filling, ping running
    ring_fill = "parseFloat(getComputedStyle(document.querySelector('[data-clock-ring]')).strokeDasharray)"
    f0 = pg.evaluate(ring_fill)
    pg.wait_for_timeout(1300)
    f1 = pg.evaluate(ring_fill)
    check("main agent clock: the centre ring fills toward the next update", 0 <= f0 < f1 <= 60, (f0, f1))
    # task 1286: the ring follows the clock's seconds, not the page load (dash 0..60 = seconds into the minute)
    sec = pg.evaluate("new Date().getSeconds() + new Date().getMilliseconds() / 1000")
    check("main agent clock: the centre ring shows the seconds of the minute", abs(f1 - sec) < 1.5 or abs(f1 - sec) > 58.5,
          (f1, sec))
    check("main agent clock: the hand tip pings",
          pg.evaluate("document.getAnimations().some(a => a.animationName === 'fping')"))
    pg.evaluate("htmx.ajax('GET', '/graph/clock/live', {target: '#flow-clock', swap: 'outerHTML'})")
    pg.wait_for_timeout(1200)
    f2 = pg.evaluate(ring_fill)
    sec = pg.evaluate("new Date().getSeconds() + new Date().getMilliseconds() / 1000")
    check("main agent clock: a refresh keeps the ring on the seconds and flashes it once",
          (abs(f2 - sec) < 1.5 or abs(f2 - sec) > 58.5) and pg.locator("[data-clock-ring].flash").count() == 1, (f2, sec))
    pg.screenshot(path=OUT + "/walk_6e_flow_clock.png")
    check("main agent clock: links to the wall view", pg.locator('a.fwall[href="/graph/clock/wall"]').count() == 1)
    # task 1312: the seam label stays clear of the hand (every angle is in test_flow_layout; this is the real font)
    # task 1357: the hand points up inside a group rotated to the time (clock.js turns it), so take its ends through
    # the group's transform
    seam_fn = """() => { const s = document.querySelector('svg.fclock'), b = s.querySelector('text.fseam').getBBox();
      const h = s.querySelector('line.fhand'), m = s.querySelector('[data-clock-hand]').transform.baseVal.consolidate().matrix;
      const p = (x, y) => [m.a * x + m.c * y + m.e, m.b * x + m.d * y + m.f];
      const [x1, y1] = p(+h.getAttribute('x1'), +h.getAttribute('y1')), [x2, y2] = p(+h.getAttribute('x2'), +h.getAttribute('y2'));
      for (let k = 0; k <= 200; k++) { const x = x1 + (x2 - x1) * k / 200, y = y1 + (y2 - y1) * k / 200;
        if (x > b.x - 2 && x < b.x + b.width + 2 && y > b.y - 2 && y < b.y + b.height + 2) return false; }
      return true; }"""
    seam_clear = f"({seam_fn})()"
    hand_angle = """(() => { const g = document.querySelector('svg.fclock [data-clock-hand]');
      return parseFloat(/rotate\\(([-\\d.]+)/.exec(g.getAttribute('transform'))[1]); })()"""
    check("main agent clock: the seam label is clear of the hand", pg.evaluate(seam_clear))
    # task 1312: the 24 h | 1 h switch sits left of the view switcher, which keeps its place
    views_24 = pg.locator(".gviews").bounding_box()
    pg.locator('.gwin a[href="/graph/clock?window=1h"]').click()
    pg.wait_for_url("**/graph/clock?window=1h"); pg.wait_for_timeout(1500)
    face = """(() => { const s = document.querySelector('svg.fclock'), n = sel => s.querySelectorAll(sel).length;
      const sw = document.querySelector('.gwin').getBoundingClientRect(), v = document.querySelector('.gviews').getBoundingClientRect();
      return {window: s.dataset.window, labels: n('text.faxis'), minutes: n('line.fmin'), quiet: n('path.fquiet'),
              ticks: n('line.ftick'), seam: s.querySelector('text.fseam').textContent,
              poll: document.querySelector('#flow-clock').getAttribute('hx-get'),
              current: document.querySelector('.gwin [aria-current]').textContent, left: sw.right <= v.left}; })()"""
    hour = pg.evaluate(face)
    check("main agent clock 1 h: a 60-minute face (12 labels, a tick each minute, no hatched hours), polled in its window",
          hour == {"window": "1h", "labels": 12, "minutes": 60, "quiet": 0, "ticks": 0, "seam": "← 1 h ago",
                   "poll": "/graph/clock/live?window=1h", "current": "1 h", "left": True}, hour)
    check("main agent clock 1 h: the view switcher keeps its place", pg.locator(".gviews").bounding_box() == views_24,
          (views_24, pg.locator(".gviews").bounding_box()))
    check("main agent clock 1 h: the seam label is clear of the hand", pg.evaluate(seam_clear))
    check("main agent clock 1 h: links to the 1-hour wall",
          pg.locator('a.fwall[href="/graph/clock/wall?window=1h"]').count() == 1)
    pg.evaluate("htmx.trigger(document.querySelector('#flow-clock'), 'clocktick')"); pg.wait_for_timeout(1500)
    check("main agent clock 1 h: the poll brings back the 1-hour face",
          pg.evaluate("document.querySelector('svg.fclock').dataset.window") == "1h"
          and pg.locator("[data-clock-ring].flash").count() == 1)
    pg.screenshot(path=OUT + "/walk_6e_flow_clock_1h.png")
    # task 1357 (the owner: "the jump is jerky"): the hand moves on between polls (6° a minute on the 1-hour face), the
    # open arcs end at it, and a poll swaps in the same picture
    a0 = pg.evaluate(hand_angle); pg.wait_for_timeout(2000); a1 = pg.evaluate(hand_angle)
    check("main agent clock 1 h: the hand moves on between polls (0.1° a second)", 0.12 <= (a1 - a0) % 360 <= 0.32, (a0, a1))
    ends = pg.evaluate("""(() => { const s = document.querySelector('svg.fclock');
      return [...s.querySelectorAll('path.fopenarc')].map(p => { const e = p.getPointAtLength(p.getTotalLength());
        return (Math.atan2(e.x - 380, 380 - e.y) * 180 / Math.PI + 360) % 360; }); })()""")
    n_open = int(re.search(r"(\d+) still out", pg.locator("#fclock-h").inner_text()).group(1))
    hand = pg.evaluate(hand_angle)
    check("main agent clock 1 h: the open arcs end at the hand",
          (bool(ends) and all(abs((e - hand + 180) % 360 - 180) < 0.3 for e in ends)) if n_open else not ends,
          ("in-flight" if n_open else "quiet", n_open, hand, ends))
    swap = pg.evaluate("""new Promise(done => {
      const angle = () => parseFloat(/rotate\\(([-\\d.]+)/.exec(document.querySelector('svg.fclock [data-clock-hand]')
        .getAttribute('transform'))[1]);
      const old = document.querySelector('svg.fclock'), a0 = angle(), t0 = Date.now();
      htmx.trigger(document.querySelector('#flow-clock'), 'clocktick');
      const wait = () => { const s = document.querySelector('svg.fclock');
        if (s !== old && s.tdBorn) { done({a0, a1: angle(), dt: Date.now() - t0}); } else { requestAnimationFrame(wait); } };
      requestAnimationFrame(wait); })""")
    drift = abs((swap["a1"] - swap["a0"] - swap["dt"] / 10000 + 180) % 360 - 180)
    check("main agent clock 1 h: a poll swaps in the hand where it was (no jump)", drift < 0.06, swap)
    seam_bad = pg.evaluate(f"""(async () => {{ const s = document.querySelector('svg.fclock'), keep = s.getAttribute('data-a-now');
      const clear = {seam_fn}, frame = () => new Promise(r => requestAnimationFrame(r)), bad = [];
      for (let a = 0; a < 360; a++) {{ s.setAttribute('data-a-now', a); await frame(); await frame(); if (!clear()) bad.push(a); }}
      s.setAttribute('data-a-now', keep); await frame(); return bad; }})()""")
    check("main agent clock 1 h: the moving seam label stays clear of the hand at every angle (clock.js, real font)",
          not seam_bad, seam_bad)
    pg.locator('.gwin a[href="/graph/clock"]').click(); pg.wait_for_url("**/graph/clock"); pg.wait_for_timeout(800)
    check("main agent clock: the switch leads back to 24 h, a plain URL",
          pg.evaluate("document.querySelector('svg.fclock').dataset.window") == "24h" and pg.url.endswith("/graph/clock"))
    # task 1114: wall view (layout B) on a 1080p and a 768p landscape screen; task 1357: a MacBook's full screen
    # (16:10, where the controls stacked and corner lines wrapped in Safari) and a portrait window (corners above
    # and below the dial)
    no_wrap = """(() => { const lines = [...document.querySelectorAll('.wc .wline, .wc .wsub:not(.wfresh), .wname, .wtime')];
      const wrapped = lines.filter(e => { const fs = Math.max(...[e, ...e.querySelectorAll('*')].map(
        x => parseFloat(getComputedStyle(x).fontSize))); return e.getBoundingClientRect().height > fs * 1.75; });
      const a = document.querySelector('[data-wall-full]').getBoundingClientRect(),
            b = document.querySelector('.wwin').getBoundingClientRect();
      return {wrapped: wrapped.map(e => e.textContent.trim()), row: Math.abs(a.top - b.top) < 1 && Math.abs(a.height - b.height) < 1
              && b.right <= a.left}; })()"""
    for w, h in ((1920, 1080), (1366, 768), (1512, 982), (700, 900)):
        wl = b.new_page(viewport={"width": w, "height": h}, color_scheme="light")
        wl.goto(BASE + "/graph/clock/wall"); wl.wait_for_timeout(1500)
        check(f"wall {w}x{h}: dark by default, no app chrome",
              wl.evaluate("document.documentElement.getAttribute('data-theme')") == "dark"
              and wl.locator(".sidebar, .gviews").count() == 0 and wl.locator("svg.fclock").count() == 1)
        wall_layout = """(() => {
          const box = e => e.getBoundingClientRect();
          const dial = box(document.querySelector('svg.fclock'));
          const hit = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
          const corners = [...document.querySelectorAll('.wc')].map(box);
          const off = r => r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight;
          const out = [...document.querySelectorAll('.wstage *')].filter(e => { const r = box(e); return r.width && off(r); })
            .length + [...document.querySelectorAll('.wc, .wc *')].filter(e => e.scrollWidth > e.clientWidth + 1).length;
          const what = [...document.querySelectorAll('.wc, .wc *')].filter(e => e.scrollWidth > e.clientWidth + 1)
            .map(e => e.className + ': ' + e.textContent.trim().replace(/\\s+/g, ' ').slice(0, 80) + ' ' + e.scrollWidth + '>' + e.clientWidth);
          return {what, corners: corners.length, touching: corners.filter(c => hit(c, dial)).length, out,
                  square: Math.abs(dial.width - dial.height) < 1, fill: dial.height / innerHeight}; })()"""
        fill = 0.9 if w / h > 1.12 else 0.5  # a portrait window keeps room above and below the dial
        layout = wl.evaluate(wall_layout)
        check(f"wall {w}x{h}: four corners clear of the dial, nothing off screen, dial fills the height",
              layout["corners"] == 4 and layout["touching"] == 0 and layout["out"] == 0 and layout["square"]
              and layout["fill"] > fill, layout)
        wl.mouse.move(310, 310); wl.wait_for_timeout(300)
        lines = wl.evaluate(no_wrap)
        check(f"wall {w}x{h}: no corner line wraps; the switch and the full-screen button share one row",
              not lines["wrapped"] and lines["row"], lines)
        # task 2853: names of up to ten characters keep the full size, a longer one shrinks to stay in its corner
        names = wl.evaluate("""(() => { const e = document.querySelector('.wname'), was = [e.textContent, e.style.cssText];
          const out = [5, 10, 12, 30].map(n => { e.textContent = 'M'.repeat(n); e.style.setProperty('--len', n);
            return {n, size: parseFloat(getComputedStyle(e).fontSize), fits: e.scrollWidth <= e.clientWidth + 1}; });
          [e.textContent, e.style.cssText] = was; return out; })()""")
        sizes = [n["size"] for n in names]
        check(f"wall {w}x{h}: a long main-agent name shrinks to fit its corner, a short one does not",
              all(n["fits"] for n in names) and sizes[0] == sizes[1] > sizes[2] > sizes[3], names)
        if w == 1920:
            live = wl.evaluate("fetch('/graph/clock/live').then(r => r.text())")
            head24 = re.search(r"Last 24 hours: (\d+) in · (\d+) handed out · (\d+) back · (\d+) still out", live).groups()
            nums = tuple(wl.locator(".wc.bl .wline b").all_inner_texts())
            check("wall: corner numbers = the clock page's header", nums == head24, (nums, head24))
            t0 = wl.locator("[data-wall-time]").inner_text(); wl.wait_for_timeout(1200)
            t1 = wl.locator("[data-wall-time]").inner_text()
            now = dt.datetime.now(ZoneInfo(os.environ.get("TASKDESK_TZ", "America/New_York")))
            shown = dt.datetime.combine(now.date(), dt.time.fromisoformat(t1), now.tzinfo) if re.fullmatch(
                r"\d\d:\d\d:\d\d", t1) else None
            check("wall: the big time ticks seconds in the server's zone; the date is today's",
                  t0 != t1 and shown is not None and abs((now - shown).total_seconds()) % 86400 < 5
                  and wl.locator("[data-wall-date]").inner_text() == f"{now:%A} {now.day} {now:%B}", (t0, t1, now))
            check("wall: the dial shows no track names and no 'last 24 h · now' line (task 1304)",
                  wl.locator("svg.fclock .ftrackname, svg.fclock [data-clock-now]").count() == 0
                  and not wl.evaluate("[...document.querySelectorAll('svg.fclock text')]"
                                      ".some(t => t.textContent.includes('last 24 h'))"))
            wl.mouse.move(300, 300); wl.wait_for_timeout(300)
            shown = wl.locator("[data-wall-full]").is_visible() and not wl.evaluate("document.body.classList.contains('idle')")
            wl.wait_for_timeout(3500)
            check("wall: the pointer and the full-screen button hide after 3 s still",
                  shown and wl.evaluate("document.body.classList.contains('idle')"))
            wl.evaluate("htmx.ajax('GET', '/graph/clock/wall/live', {target: '#flow-wall', swap: 'outerHTML'})")
            wl.wait_for_timeout(1200)
            check("wall: a refresh keeps one dial and the corners",
                  wl.locator("svg.fclock").count() == 1 and wl.locator(".wc").count() == 4
                  and wl.locator("[data-clock-ring].flash").count() == 1)
            wl.screenshot(path=OUT + "/walk_6f_flow_wall.png")
        # task 1312: the 1-hour wall, through the 24 h | 1 h switch beside the full-screen button
        wl.mouse.move(320, 320); wl.wait_for_timeout(300)
        covered = wl.evaluate("""[...document.querySelectorAll('[data-wall-full], .wwin a')].filter(e => {
          const r = e.getBoundingClientRect(), hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
          return !e.contains(hit); }).map(e => e.textContent)""")
        check(f"wall {w}x{h}: the full-screen button and the window switch take clicks (nothing covers them)",
              not covered, covered)
        wl.locator('.wwin a[href="/graph/clock/wall?window=1h"]').click()
        wl.wait_for_url("**/graph/clock/wall?window=1h"); wl.wait_for_timeout(1500)
        layout = wl.evaluate(wall_layout)
        check(f"wall {w}x{h} 1 h: four corners clear of the dial, nothing off screen, dial fills the height",
              layout["corners"] == 4 and layout["touching"] == 0 and layout["out"] == 0 and layout["square"]
              and layout["fill"] > fill, layout)
        # "last from you" names a day when it was yesterday: checked at any hour, as the page may show it any time
        last = wl.evaluate("""(() => { const e = document.querySelector('.wlast'), was = [e.textContent, e.style.cssText];
          const out = ['–', '21:53', 'Wed 23:59'].map(t => { e.textContent = t; e.style.setProperty('--len', t.length);
            const c = e.closest('.wc');
            return {t, size: parseFloat(getComputedStyle(e).fontSize), fits: c.scrollWidth <= c.clientWidth + 1}; });
          [e.textContent, e.style.cssText] = was; return out; })()""")
        check(f"wall {w}x{h} 1 h: 'last from you' with a day fits its corner, a time alone keeps the full size",
              all(n["fits"] for n in last) and last[0]["size"] == last[1]["size"] > last[2]["size"], last)
        wl.mouse.move(330, 330); wl.wait_for_timeout(300)
        lines = wl.evaluate(no_wrap)
        check(f"wall {w}x{h} 1 h: no corner line wraps; the controls share one row", not lines["wrapped"] and lines["row"],
              lines)
        if w == 1920:
            hour = wl.evaluate("""(() => ({window: document.querySelector('svg.fclock').dataset.window,
              span: document.querySelector('.wc.tl .wsub').textContent,
              current: document.querySelector('.wwin [aria-current]').textContent,
              poll: document.querySelector('#flow-wall').getAttribute('hx-get')}))()""")
            check("wall 1 h: the 1-hour dial, 'last hour' under the name, the switch on 1 h, polled in its window",
                  hour == {"window": "1h", "span": "last hour", "current": "1 h",
                           "poll": "/graph/clock/wall/live?window=1h"}, hour)
            live = wl.evaluate("fetch('/graph/clock/live?window=1h').then(r => r.text())")
            head = re.search(r"Last hour: (\d+) in · (\d+) handed out · (\d+) back · (\d+) still out", live).groups()
            nums = tuple(wl.locator(".wc.bl .wline b").all_inner_texts())
            check("wall 1 h: corner numbers = the 1-hour clock's header", nums == head, (nums, head))
            check("wall 1 h: the seam label is clear of the hand", wl.evaluate(seam_clear))
            wl.wait_for_timeout(3900)
            check("wall 1 h: the window switch hides with the full-screen button after 3 s still",
                  wl.evaluate("getComputedStyle(document.querySelector('.wwin')).opacity") == "0"
                  and wl.evaluate("getComputedStyle(document.querySelector('[data-wall-full]')).opacity") == "0")
            wl.screenshot(path=OUT + "/walk_6f_flow_wall_1h.png")
        wl.close()

    # 7. theme switch (inside More) and More menu behaviour: Auto by default, Light sticks across a reload, Auto can be chosen again
    pg.goto(BASE + "/list"); pg.wait_for_timeout(1000)
    check("theme defaults to auto", pg.evaluate("document.documentElement.getAttribute('data-theme')") is None)
    pg.locator(".sidebar .navmore summary").click(); pg.wait_for_timeout(200)
    check("More opens on click and closes on Escape", pg.locator(".sidebar .navmore").get_attribute("open") is not None)
    pg.keyboard.press("Escape"); pg.wait_for_timeout(200)
    check("More closes on Escape", pg.locator(".sidebar .navmore").get_attribute("open") is None)
    pg.locator(".sidebar .navmore summary").click(); pg.wait_for_timeout(200)
    pg.locator("main").click(position={"x": 10, "y": 10}); pg.wait_for_timeout(200)
    check("More closes on click outside", pg.locator(".sidebar .navmore").get_attribute("open") is None)
    pg.locator(".sidebar .navmore summary").click(); pg.wait_for_timeout(200)
    pg.locator('[data-theme-set="light"]:visible').first.click(); pg.wait_for_timeout(300)
    pg.reload(); pg.wait_for_timeout(1000)
    check("light theme kept after reload", pg.evaluate("document.documentElement.getAttribute('data-theme')") == "light")
    pg.locator(".sidebar .navmore summary").click(); pg.wait_for_timeout(200)
    pg.locator('[data-theme-set="auto"]:visible').first.click(); pg.wait_for_timeout(300)
    check("back to auto", pg.evaluate("document.documentElement.getAttribute('data-theme')") is None)

    # 8. a locked (running) row: notice, no write controls besides comments
    sql(f"update agent_tasks set status = 'running', claimed_by = 'walk:1' where id = {LOCKED}")
    pg.goto(BASE + f"/task/{LOCKED}"); pg.wait_for_timeout(1500)
    check("locked row: running notice shown", "agent is running" in pg.inner_text(".lockmsg").lower())
    posts = pg.evaluate("[...document.querySelectorAll('main form, main [hx-post]')].map(e => e.getAttribute('hx-post') || e.getAttribute('action'))")
    check("locked row: only the comment form", all((u or "").startswith(("/notes/task/", "/note/")) for u in posts), posts)
    check("locked row shown In progress", "In progress" in pg.inner_text(f"#tpanel-{LOCKED} .ph1"), pg.inner_text(f"#tpanel-{LOCKED} .ph1"))
    pg.screenshot(path=OUT + "/walk_8_locked.png")

    # 9. a list row opens the panel
    pg.goto(BASE + f"/list?project={PROJ}&state=open"); pg.wait_for_timeout(1200)
    pg.click("#list-body tbody tr >> nth=0"); pg.wait_for_timeout(1500)
    check("list row opens the panel", pg.locator("#panel .tpanel").count() == 1 and "/task/" in pg.url, pg.url)
    pg.screenshot(path=OUT + "/walk_9_list_panel.png")
    check("no JS errors (desktop)", not errs, errs[:4])

    # 10. phone: pages fit, board tabs, panel, bottom nav with Graph and the badge
    for name, path in (("board", "/board"), ("list", "/list"), ("projects", "/projects"),
                       ("live", "/live"), ("graph-now", "/graph/now"), ("graph-clock", "/graph/clock"),
                       ("graph-clock-1h", "/graph/clock?window=1h"),
                       ("project", f"/project/{PROJ}"), ("task", f"/task/{T}")):
        ph = b.new_page(viewport=ARGS.phone, color_scheme="dark", device_scale_factor=2)
        ph.goto(BASE + path); ph.wait_for_timeout(1500); ph.screenshot(path=OUT + f"/walk_phone_{name}.png")
        check(f"phone {name}: no horizontal overflow", no_overflow(ph))
        ph.close()
    ph = b.new_page(viewport=ARGS.phone, color_scheme="light", device_scale_factor=2)
    perrs = []
    watch_errors(ph, perrs)
    ph.goto(BASE + f"/board?project={PROJ}"); ph.wait_for_timeout(1500)
    check("phone: bottom nav shows Live, Usage, Calendar, Tasks, Wiki and More, each at least 60 px wide",
          all(ph.locator(f'.bnav a[href="{h}"]').is_visible() for h in ("/live", "/finance/usage", "/calendar", "/tasks", "/wiki"))
          and ph.locator(".bnav summary").is_visible()
          and all(w >= 60 for w in ph.eval_on_selector_all(".bnav .navlink", "els => els.map(e => e.getBoundingClientRect().width)")))
    check("phone: bottom nav badge = needs count", ph.locator(".bnav .nbadge").is_visible() and badge(ph, ".bnav") == n0,
          (badge(ph, ".bnav"), n0))
    check("phone: sidebar hidden", not ph.locator(".sidebar").is_visible())
    check("phone: stacked columns visible without tabs",
          ph.locator(".ptabs").count() == 0
          and ph.locator("#col-todo").is_visible()
          and ph.locator("#col-hold").is_visible()
          and ph.locator("#col-hold").bounding_box()["y"] > ph.locator("#col-todo").bounding_box()["y"])
    ph.screenshot(path=OUT + "/walk_phone_board_todo.png")
    ph.click(f'#col-todo .card[data-id="{T}"]'); ph.wait_for_timeout(1500)
    check("phone: card opens the panel", ph.locator(f"#panel #tpanel-{T}").is_visible())
    check("phone panel: no horizontal overflow", no_overflow(ph))
    ph.screenshot(path=OUT + "/walk_phone_panel.png")
    ph.goto(BASE + "/graph/now"); ph.wait_for_timeout(1200)
    check("phone main agent now: lane bars instead of the rail", ph.locator(".fbars li").first.is_visible()
          and not ph.locator("svg.frail").is_visible())
    for path in ("/graph/clock", "/graph/clock?window=1h"):
        ph.goto(BASE + path); ph.wait_for_timeout(1000)
        check(f"phone {path}: bars instead of the chart", ph.locator(".fbars li").first.is_visible()
              and not ph.locator("svg.fclock").first.is_visible())
    check("no JS errors (phone)", not perrs, perrs[:4])

    # 11. Calendar (tasks 1564-1567, 2721): month, week, day and agenda on desktop and phone
    cal_today = dt.datetime.now(ZoneInfo("America/New_York")).date()  # the walk runs any day, never a fixed date
    CAL = (("month", "/calendar"), ("week", f"/calendar/week/{cal_today}"), ("day", f"/calendar/day/{cal_today}"),
           ("agenda", "/calendar/agenda"))
    for dev, size in (("desktop", ARGS.desktop), ("phone", ARGS.phone)):
        cp = b.new_page(viewport=size, color_scheme="dark")
        cerrs = []
        watch_errors(cp, cerrs)
        boxes = {}
        for name, path in CAL:
            resp = cp.goto(BASE + path); cp.wait_for_timeout(800)
            check(f"calendar {dev} {name}: loads", resp.status == 200, resp.status)
            check(f"calendar {dev} {name}: current view marked", cp.locator(".cviews a[aria-current=page]").inner_text().strip().lower() == name)
            boxes[name] = cp.locator(".cviews").bounding_box()
            cp.screenshot(path=OUT + f"/walk_calendar_{dev}_{name}.png", full_page=True)
            if dev == "desktop" and name in ("month", "week"):  # weeks run Sunday to Saturday (task 1622)
                sel = ".mh" if name == "month" else ".tl-ax .tl-tk"
                days = cp.evaluate(f"[...document.querySelectorAll('{sel}')].map(e => e.textContent.trim().slice(0, 3))")
                check(f"calendar desktop {name}: weeks run Sunday to Saturday",
                      days == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], days)
            if dev == "phone":
                check(f"calendar phone {name}: no horizontal overflow at {ARGS.phone['width']}", no_overflow(cp))
        same = all(boxes[n] == boxes["month"] for n in boxes)
        check(f"calendar {dev}: view switcher x/y/width identical on month, week, day, agenda", same, boxes)
        check(f"calendar {dev}: no JS errors", not cerrs, cerrs[:4])
        cp.close()

    # phone, 360 and the phone window: the page never scrolls sideways; week and day scroll inside their own box
    for w in sorted({360, ARGS.phone["width"]}):
        cp = b.new_page(viewport={**ARGS.phone, "width": w}, color_scheme="dark")
        for name, path in CAL + (("month every", "/calendar?show=done,running,plan,due,notable,every,quota"),):
            cp.goto(BASE + path); cp.wait_for_timeout(600)
            check(f"calendar phone {name} at {w}: scrollWidth <= innerWidth",
                  cp.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        cp.close()
    cp = b.new_page(viewport=ARGS.phone, color_scheme="dark")
    for name, path in CAL[1:3]:  # week and day; the agenda has no timeline
        cp.goto(BASE + path); cp.wait_for_timeout(600)
        sc = cp.evaluate("(() => { const e = document.querySelector('.tl-scroll'); return [e.scrollWidth, e.clientWidth]; })()")
        check(f"calendar phone {name}: timeline wider than its box, scrolls inside it", sc[0] > sc[1], sc)
        lefts = []
        for x in (150, 300):
            cp.evaluate(f"document.querySelector('.tl-scroll').scrollLeft = {x}")
            lefts.append(cp.evaluate("document.querySelector('.tl-ln').getBoundingClientRect().left"))
        edge = cp.evaluate("document.querySelector('.tl-scroll').getBoundingClientRect().left")
        check(f"calendar phone {name}: lane names stay at the box's left edge while the timeline scrolls",
              abs(lefts[0] - lefts[1]) < 1 and lefts[0] - edge < 2, (lefts, edge))
    cp.goto(BASE + f"/calendar/day/{cal_today}"); cp.wait_for_timeout(600)
    ag = cp.evaluate("[document.querySelector('.tlcard').getBoundingClientRect().bottom, document.querySelector('.agenda').getBoundingClientRect().top]")
    check("calendar phone day: agenda below the timeline", ag[1] >= ag[0] - 1, ag)

    # phone month: Today strip, 7-day cards, then compact 7-column month grid with numbers only
    cp.goto(BASE + "/calendar"); cp.wait_for_timeout(600)
    order = cp.evaluate("""[
        document.querySelector('.ctoday').getBoundingClientRect().bottom,
        document.querySelector('.cal-next7').getBoundingClientRect().top,
        document.querySelector('.cal-next7').getBoundingClientRect().bottom,
        document.querySelector('.mgrid').getBoundingClientRect().top,
    ]""")
    check("calendar phone month: Today strip, then 7-day cards, then month grid",
          order[0] <= order[1] + 1 and order[2] <= order[3] + 1 and cp.locator(".cal-daycard").count() == 7, order)
    check("calendar phone month: every day visible as a compact number",
          cp.evaluate("[...document.querySelectorAll('.mc')].every(e => e.getBoundingClientRect().height > 0)"
                      " && [...document.querySelectorAll('.mc .mc-cnt, .mc .cchip')].every(e => getComputedStyle(e).display === 'none')"))
    check("calendar phone month: today highlighted",
          cp.evaluate("(() => { const t = document.querySelector('.mc.today'); return !!t && getComputedStyle(t).outlineWidth === '2px'; })()"))
    cp.close()

    # desktop month: Today strip, Show menu, and every-run job line in the flow
    cp = b.new_page(viewport=ARGS.desktop, color_scheme="dark")
    cp.goto(BASE + "/calendar?show=done,running,plan,due,notable,every,quota"); cp.wait_for_timeout(600)
    check("calendar desktop month: Show menu marks non-default count",
          cp.locator(".showmenu summary").inner_text().strip() == "Show · 1")
    clamp = cp.evaluate("[...document.querySelectorAll('.cchip .ct')].every(e => getComputedStyle(e).webkitLineClamp === '3')")
    check("calendar desktop month: chip text clamped to 3 lines", clamp)
    # the live data may have no job line (no timer runs known), so a line is added to a cell with chips and measured
    ov = cp.evaluate("""(() => {
        const c = [...document.querySelectorAll('.mc.future')].find(x => x.querySelector('.cchip'));
        if (!c) return null;
        const e = document.createElement('div'); e.className = 'bg'; e.textContent = '↻ 3 daily · ~1.2k timer runs'; c.appendChild(e);
        const kids = [...c.children].filter(x => x !== e && !x.classList.contains('heat') && x.getBoundingClientRect().height);
        const prev = kids.reduce((m, x) => Math.max(m, x.getBoundingClientRect().bottom), 0);
        return [getComputedStyle(e).position, e.getBoundingClientRect().top - prev]; })()""")
    check("calendar desktop month: job-count line in the flow, clear of the chips",
          ov is not None and ov[0] != "absolute" and ov[1] >= -0.5, ov)

    # a past day's count = the number of rows on the /list page it links to
    # last month: every day in it is past, so a count link always exists
    prev = cal_today.replace(day=1) - dt.timedelta(days=1)
    cp.goto(BASE + f"/calendar/month/{prev:%Y-%m}"); cp.wait_for_timeout(600)
    # Not nth(3) blindly: tracking began on Nov 28, so last month can have fewer than four counted days.
    links = cp.locator(".mc.past:not(.out) a.mc-cnt")
    if check("calendar past day: last month has a counted day", links.count(), prev):
        a = links.nth(min(3, links.count() - 1))
        n_cal, href = int(re.match(r"(\d+)", a.inner_text()).group(1)), a.get_attribute("href")
        cp.goto(BASE + href); cp.wait_for_timeout(1200)
        check("calendar past day: count = /list total it links to", list_total(cp) == n_cal,
              (n_cal, list_total(cp), href))
    cp.close()

    # 12. Finance (tasks 1592-1595, 2507, 2797): Spend, Planned, Usage, Efficiency — dark desktop & phone, light desktop, switcher position,
    #     phone overflow, drill-down /list counts, comments panel
    VIEWS = (("spend", "/finance"), ("planned", "/finance/planned"), ("usage", "/finance/usage"),
             ("efficiency", "/finance/efficiency"))
    for dev, size in (("desktop", ARGS.desktop), ("phone", ARGS.phone)):
        fp = b.new_page(viewport=size, color_scheme="dark")
        ferrs = []
        watch_errors(fp, ferrs)
        boxes = {}
        for name, path in VIEWS:
            resp = fp.goto(BASE + path); fp.wait_for_timeout(800)
            check(f"finance {dev} {name}: loads", resp is not None and resp.status == 200, resp.status if resp else None)
            bb = fp.locator(".fviews").bounding_box() if fp.locator(".fviews").count() else None  # Usage has none
            boxes[name] = {k: round(bb[k]) for k in ("x", "y", "width")} if bb else None
            if dev == "phone":
                check(f"finance phone {name}: no horizontal overflow", no_overflow(fp))
            # A fixed bottom nav is frozen mid-page in a full-page shot: draw it after the content for the image only.
            fp.screenshot(path=OUT + f"/walk_finance_{dev}_{name}.png", full_page=True,
                          style=".bnav { position: static !important; }")
        shown = {k: v for k, v in boxes.items() if k != "usage"}
        same = all(shown.values()) and all(box == shown["spend"] for box in shown.values())
        check(f"finance {dev}: switcher x/y/width identical on Spend, Planned, Efficiency", same, boxes)
        check(f"finance {dev}: Usage is titled Usage and has no switcher",
              boxes["usage"] is None and fp.goto(BASE + "/finance/usage") is not None
              and fp.locator("main h1").first.inner_text() == "Usage", boxes["usage"])
        check(f"finance {dev}: no JS errors", not ferrs, ferrs[:4])
        fp.close()

    # light theme desktop: no JS errors on all three views
    lp = b.new_page(viewport=ARGS.desktop, color_scheme="light")
    lerrs = []
    watch_errors(lp, lerrs)
    for _name, path in VIEWS:
        lp.goto(BASE + path); lp.wait_for_timeout(600)
    check("finance light desktop: no JS errors", not lerrs, lerrs[:4])
    lp.close()

    # drill-down counts on desktop (dark): up to 6 links that state a count, spread over the page (first, last and
    # evenly between), each equal to the /list total it opens. The count rules of the skill's list_linkcheck.py: a bare
    # number as the visible text (SVG <title> left out), else "N row(s)" in the title attribute or an SVG <title>.
    dp = b.new_page(viewport=ARGS.desktop, color_scheme="dark")
    for name, path in VIEWS:
        dp.goto(BASE + path); dp.wait_for_timeout(1200)
        found = dp.evaluate("""() => [...document.querySelectorAll('a[href^="/list?"]')].map(a => {
          const c = a.cloneNode(true); c.querySelectorAll('title').forEach(t => t.remove());
          return {href: a.getAttribute('href'), text: c.textContent.trim(), title: a.getAttribute('title') || '',
                  svg: [...a.querySelectorAll('title')].map(t => t.textContent.trim()).join(' ')};
        })""")
        stated = []
        for lnk in found:
            bare = re.fullmatch(r"\d[\d,]*", lnk["text"])
            rows = re.search(r"\b(\d[\d,]*) rows?\b", lnk["title"] + " " + lnk["svg"])
            num = bare.group(0) if bare else rows.group(1) if rows else None
            if num:
                stated.append((int(num.replace(",", "")), lnk["href"]))
        if name == "usage" and dp.locator(".u-empty").count():
            skip("finance usage drill-downs", "the server under test has no Prometheus reading")
            continue
        check(f"finance {name}: at least 3 drill-down links state a count", len(stated) >= 3, len(stated))
        picks = sorted({round(i * (len(stated) - 1) / 5) for i in range(6)}) if len(stated) > 6 else range(len(stated))
        for i in picks:
            n, href = stated[i]
            dp.goto(BASE + href); dp.wait_for_timeout(1000)
            check(f"finance {name}: count = /list total", list_total(dp) == n, (n, list_total(dp), href))

    # Spend (D2, task 2795): one chart with ?by=model switch keeping projects, 8 projects + closed rest, 3 closed groups
    dp.goto(BASE + "/finance"); dp.wait_for_timeout(800)
    check("finance spend: one chart with by project / by model switch, no quota line or axis",
          dp.locator(".sp-seg a[aria-current='page']").inner_text() == "by project"
          and dp.locator(".qline, .qax").count() == 0)
    check("finance spend: 3 closed ledger groups in What I pay a month",
          dp.locator(".sp-grp").count() == 3 and dp.locator(".sp-grp[open]").count() == 0)
    dp.locator(".sp-seg a", has_text="by model").click(); dp.wait_for_timeout(800)
    check("finance spend: by model switch updates URL and stays active",
          "by=model" in dp.url and dp.locator(".sp-seg a[aria-current='page']").inner_text() == "by model")
    if dp.locator("#finance-projects input[name='project']").count() >= 2:
        dp.locator("#finance-projects summary").click()
        dp.locator("#finance-projects [data-select='none']").click()
        dp.locator("#finance-projects input[name='project']").first.check()
        dp.locator("#finance-projects [data-apply]").click(); dp.wait_for_timeout(800)
        check("finance spend: choosing projects keeps ?by=model",
              "by=model" in dp.url and "project=" in dp.url, dp.url)

    # Planned (task 2797): the old addresses lead to it; the note box is /notes/task/1584's thread
    dp.goto(BASE + "/finance/risk?project=taskdesk"); dp.wait_for_timeout(800)
    check("finance planned: /finance/risk leads to it and keeps the projects",
          dp.url.endswith("/finance/planned?project=taskdesk"), dp.url)
    dp.goto(BASE + "/finance/paths"); dp.wait_for_timeout(2000)
    check("finance planned: comments panel loads (#1584's thread; the walk never types in it)",
          dp.locator(".comments textarea[name=body]").count() >= 1 and
          dp.locator(".comments textarea[name=body]").first.is_visible())

    # 13. Tasks: Needs you (B5) — badge = switcher = list, item switch, arrow keys, draft kept, save message, phone back
    dp.goto(BASE + "/tasks"); dp.wait_for_timeout(1200)
    n_tasks = needs_count()
    check("tasks: badge, switcher number and list agree",
          badge(dp) == n_tasks
          and dp.locator(".tviews .tv-n").inner_text().strip() == str(n_tasks)
          and dp.locator(".ny-list .ny-li").count() == n_tasks,
          (badge(dp), n_tasks, dp.locator(".ny-list .ny-li").count()))
    if n_tasks >= 2:
        items = dp.locator(".ny-list .ny-li")
        first_href = items.nth(0).get_attribute("href")
        second_href = items.nth(1).get_attribute("href")
        dp.locator("#ny-detail .nwrite textarea[name=body]").fill("unsaved draft text")
        items.nth(1).click(); dp.wait_for_timeout(800)
        check("tasks: clicking second item updates URL", dp.url.endswith(second_href), dp.url)
        dp.keyboard.press("ArrowUp"); dp.wait_for_timeout(800)
        check("tasks: ArrowUp moves back to first item and keeps typed draft",
              dp.url.endswith(first_href)
              and dp.locator("#ny-detail .nwrite textarea[name=body]").input_value() == "unsaved draft text",
              dp.url)
        dp.locator("#ny-detail .nwrite textarea[name=body]").fill("walk tasks note")
        dp.locator("#ny-detail .nwrite button[type=submit]").click(); dp.wait_for_timeout(1200)
        check("tasks: saved note stays and shows read hint",
              dp.url.endswith(first_href)
              and f"Saved. {MAIN_NAME} reads it 10 minutes after your last edit."
              in dp.locator("#ny-detail .nthread .nhint").inner_text())

        tph = b.new_page(viewport=ARGS.phone, color_scheme="dark")
        tph.goto(BASE + "/tasks"); tph.wait_for_timeout(1200)
        check("tasks phone: starts on the list",
              tph.locator(".ny-list").is_visible() and not tph.locator("#ny-detail").is_visible())
        tph.locator(".ny-list .ny-li").first.click(); tph.wait_for_timeout(1000)
        check("tasks phone: item opens with All N back button",
              tph.locator("#ny-detail").is_visible()
              and f"All {n_tasks}" in tph.locator("#ny-detail .ny-back").inner_text())
        check("tasks phone: no horizontal overflow", no_overflow(tph))
        tph.go_back(); tph.wait_for_timeout(800)
        check("tasks phone: browser Back returns to list",
              tph.locator(".ny-list").is_visible() and not tph.locator("#ny-detail").is_visible())
        tph.close()

    # 13. Search box (piece A3): Ctrl+K / / opens, Esc closes, keys 1-5 open the 5 pages, phone search icon
    dp.goto(BASE + "/board"); dp.wait_for_timeout(800)
    check("sidebar has no search button", dp.locator(".sidebar [data-find]").count() == 0)
    dp.keyboard.press("Control+k"); dp.wait_for_timeout(300)
    check("Ctrl+K opens the search dialog and focuses input",
          dp.locator("#find .find-box[role='dialog']").is_visible()
          and dp.evaluate("document.activeElement.id") == "find-in")
    dp.locator("#find-in").fill("task"); dp.wait_for_timeout(400)
    check("search box lists results and ends with Search the wiki for ...",
          dp.locator("#find-list .find-item").count() >= 2
          and "Search the wiki for" in dp.locator("#find-list .find-item").last.inner_text()
          and "/wiki/search?q=task" in (dp.locator("#find-list .find-item").last.get_attribute("href") or ""))
    dp.keyboard.press("Escape"); dp.wait_for_timeout(200)
    check("Escape closes the search dialog", dp.locator("#find").is_hidden())
    dp.keyboard.press("2"); dp.wait_for_timeout(2500)  # Usage reads Prometheus first
    check("key 2 opens Usage", dp.url.endswith("/finance/usage"), dp.url)
    # 13b. Project page (D5): ring open count equals Open tasks list count; folded phases and >8 on hold work
    dp.goto(BASE + f"/project/{PROJ}"); dp.wait_for_timeout(800)
    p_open_ring = dp.locator(".pstats b").nth(2).inner_text().strip()
    p_open_list = dp.locator("#ptasks-h .count").inner_text().strip()
    check("project page: ring open count = Open tasks count", p_open_ring == p_open_list, (p_open_ring, p_open_list))
    if dp.locator("#pphases-done").count():
        check("project page: finished phases fold starts closed", dp.locator("#pphases-done").get_attribute("open") is None)
        dp.locator("#pphases-done summary").click()
        check("project page: finished phases fold opens", dp.locator("#pphases-done").get_attribute("open") is not None)
    if dp.locator("#pgroup-hold-more").count():
        check("project page: hold fold starts closed with 8 visible rows",
              dp.locator("#pgroup-hold-more").get_attribute("open") is None
              and dp.locator("#pgroup-hold > ul.prows > li").count() == 8)
    dp.close()

    ph_find = b.new_page(viewport=ARGS.phone, color_scheme="dark")
    ph_find.goto(BASE + "/live"); ph_find.wait_for_timeout(800)
    check("phone top bar has search button", ph_find.locator(".mbar [data-find]").is_visible())
    ph_find.locator(".mbar [data-find]").click(); ph_find.wait_for_timeout(300)
    check("phone search button opens the search dialog",
          ph_find.locator("#find .find-box[role='dialog']").is_visible() and no_overflow(ph_find))
    ph_find.close()

    # 13. Wiki (task 2727): search first, what changed, pinned (when set), folders, About this wiki, phone stack
    wp = b.new_page(viewport=ARGS.desktop, color_scheme="dark")
    werrs = []
    watch_errors(wp, werrs)
    wp.goto(BASE + "/wiki"); wp.wait_for_timeout(800)
    if not wp.locator(".whome").count():
        skip("wiki", "the server under test has no TASKDESK_WIKI_DIR")
        wp.close()
    else:
        check("wiki: search form first, submits to /wiki/search",
              wp.locator('form.wsearch[action="/wiki/search"][method="get"]').count() == 1)
        check("wiki: What changed and Folders cards shown",
              wp.locator('#wh-changed').is_visible() and wp.locator('#wh-folders').is_visible())
        if not sql("select value from entity_settings where key = 'wiki_pins'"):
            check("wiki: no Pinned card without the setting wiki_pins", wp.locator("#wh-pinned").count() == 0)
        if wp.locator(".wabout").count():
            href = wp.locator(".wabout").get_attribute("href")
            check("wiki: About this wiki opens README", href == "/wiki/README.md", href)
        wp.locator('.wsearch input[name="q"]').fill("task")
        wp.locator('.wsearch input[name="q"]').press("Enter"); wp.wait_for_timeout(800)
        check("wiki: Enter in the search field opens /wiki/search", "/wiki/search?" in wp.url, wp.url)
        check("wiki: no JS errors", not werrs, werrs[:4])
        wp.close()

        wph = b.new_page(viewport=ARGS.phone, color_scheme="dark")
        wph.goto(BASE + "/wiki"); wph.wait_for_timeout(800)
        check("wiki phone: no horizontal overflow", no_overflow(wph))
        ys = wph.evaluate("""() => {
          const box = (sel) => { const e = document.querySelector(sel); return e ? e.getBoundingClientRect().top : null; };
          return [box('.wsearch'), box('#wh-changed'), box('#wh-pinned'), box('#wh-folders')];
        }""")
        ordered = [y for y in ys if y is not None]
        check("wiki phone: search, what changed, pinned, folders stacked vertically",
              len(ordered) >= 3 and ordered == sorted(ordered), ys)
        wph.close()

    # 14. Scheduled jobs (D4, task 2799): sentence, failed first, one closed <details> per machine, no Source/Kind
    sp = b.new_page(viewport=ARGS.desktop, color_scheme="dark")
    serrs = []
    watch_errors(sp, serrs)
    sp.goto(BASE + "/scheduled"); sp.wait_for_timeout(800)
    n_fail_db = int(sql("select count(*) from agent_schedules where not one_shot and removed_at is null"
                        " and enabled is not false and coalesce(failure_streak, 0) > 0"))
    n_mach_db = int(sql("select count(distinct host) from agent_schedules where not one_shot and removed_at is null"))
    check("scheduled: summary sentence links to Agenda",
          sp.locator('.ssent a[href="/calendar/agenda"]').count() == 1)
    check("scheduled: Failed section matches live enabled failure_streak count",
          sp.locator(".srow-fail").count() == n_fail_db
          and (sp.locator("#fail-h").count() == 1) == (n_fail_db > 0), (sp.locator(".srow-fail").count(), n_fail_db))
    check("scheduled: one <details> per machine, closed when more than one",
          sp.locator("details.smach").count() == n_mach_db
          and sp.locator("details.smach[open]").count() == (1 if n_mach_db == 1 else 0),
          (sp.locator("details.smach").count(), n_mach_db))
    if n_mach_db > 1:
        sp.locator("details.smach summary").first.click(); sp.wait_for_timeout(200)
    first_job = sp.locator("details.smach .srow-main a").first
    # the review schema may hold no jobs at all: then the page has no job row to open
    check("scheduled: job row opens /scheduled/<id> with Source and Kind", first_job.count() == (1 if n_mach_db else 0))
    if first_job.count():
        first_job.click(); sp.wait_for_load_state(); sp.wait_for_timeout(500)
        check("scheduled job page shows Source and Kind",
              "/scheduled/" in sp.url and all(sp.locator(".fields.sjob .f > span").get_by_text(k, exact=True).count() == 1
                                             for k in ("Source", "Kind")), sp.url)
    check("scheduled: no JS errors", not serrs, serrs[:4])
    sp.close()

    sph = b.new_page(viewport=ARGS.phone, color_scheme="dark")
    sph.goto(BASE + "/scheduled"); sph.wait_for_timeout(800)
    check("scheduled phone: no horizontal overflow", no_overflow(sph))
    sph.close()
    b.close()

finish()
