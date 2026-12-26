"""Browser walk of the project page, notes, comments and agent questions on the scratch schema taskdesk_review.
Never public. Setup as in README.md (make_review_schema.sh, devapp on :8799). Usage: walk_notes.py OUT_DIR [--desktop WxH] [--phone WxH]"""
import os

from playwright.sync_api import sync_playwright
from walklib import BASE, arguments, check, finish, main_key, no_overflow, owner_key, sql, watch_errors

ARGS = arguments(__doc__)
OUT = ARGS.out
os.makedirs(OUT, exist_ok=True)
OWNER, MAIN = owner_key(), main_key()  # from the registry
P = "taskdesk"
CHIP = sql(f"select max(id) from agent_tasks where project = '{P}'")  # the task the ingest "created"


def project_questions():
    return int(sql(f"select count(*) from agent_notes where project = '{P}' and task_id is null"
                   " and kind = 'ask' and state = 'question'"))


def heading_count(page):
    qn = page.locator("#pnotes-qn")
    return 0 if qn.get_attribute("hidden") is not None else int(qn.inner_text().split()[0])


with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport=ARGS.desktop, color_scheme="dark", device_scale_factor=1.5)
    errs = []
    watch_errors(pg, errs)
    pg.on("dialog", lambda d: d.accept())

    # 1. projects page -> project page (read-only header)
    pg.goto(BASE + "/projects"); pg.wait_for_timeout(1500)
    pg.click(f'#project-{P} h2 a'); pg.wait_for_timeout(2000)
    check(f"projects card opens /project/{P}", pg.url.endswith(f"/project/{P}"), pg.url)
    check("header shows the project name", "Task Desk" in pg.inner_text("#ptitle"))
    check("open tasks listed", pg.locator(".prow").count() > 0, pg.locator(".prow").count())
    check("no Edit project button", pg.locator('#phead [aria-label="Edit project"], #phead form').count() == 0)
    pg.screenshot(path=OUT + "/notes_1_project.png", full_page=True)

    # 2. add two notes with Ctrl+Enter, edit one, delete the other
    box = pg.locator("#pnotes .nwrite textarea[name=body]")
    box.fill("walk note A: split the export into two tasks"); box.press("Control+Enter"); pg.wait_for_timeout(1200)
    box = pg.locator("#pnotes .nwrite textarea[name=body]")
    box.fill("walk note B: to be deleted"); box.press("Control+Enter"); pg.wait_for_timeout(1200)
    a = sql("select max(id) from agent_notes where body = 'walk note A: split the export into two tasks' and task_id is null")
    bid = sql("select max(id) from agent_notes where body = 'walk note B: to be deleted'")
    check("two notes stored as the owner (open, project note)", a and bid and sql(
        f"select count(*) from agent_notes where id in ({a or 0}, {bid or 0}) and created_by = '{OWNER}' and state = 'open'"
        f" and project = '{P}' and task_id is null") == "2", (a, bid))
    check("both shown as open", pg.locator(f"#note-{a}").count() == 1 and pg.locator(f"#note-{bid}").count() == 1)
    pg.click(f"#note-{a} [data-note-edit]"); pg.wait_for_timeout(400)
    pg.fill(f"#note-{a}-text", "walk note A (edited): split the export into two tasks")
    pg.click(f"#note-{a}-form button[type=submit]"); pg.wait_for_timeout(1200)
    check("note edited", "(edited)" in sql(f"select body from agent_notes where id = {a}"))
    pg.click(f"#note-{bid} .ndel"); pg.wait_for_timeout(1200)
    check("note deleted", sql(f"select count(*) from agent_notes where id = {bid}") == "0")

    # 3. the main agent puts the owner's note in question (old flow) -> answer by editing
    sql(f"select note_question({a}, '{MAIN}', 'Which export do you mean?')")
    pg.reload(); pg.wait_for_timeout(2000)
    check("question shown", "Which export do you mean?" in pg.inner_text(f"#note-{a}"))
    check("Edit to answer offered", "Edit to answer" in pg.inner_text(f"#note-{a}"))
    pg.screenshot(path=OUT + "/notes_2_question.png", full_page=True)
    pg.click(f"#note-{a} [data-note-edit]"); pg.wait_for_timeout(400)
    pg.fill(f"#note-{a}-text", "walk note A: the CSV export")
    pg.click(f"#note-{a}-form button[type=submit]"); pg.wait_for_timeout(1200)
    check("answer returns the note to open", sql(f"select state from agent_notes where id = {a}") == "open")

    # 4. the main agent ingests -> tray closed with count, outcome and chip; Read again
    sql(f"select note_ingest({a}, '{MAIN}', 'Created #{CHIP} for the CSV export.', array[{CHIP}]::bigint[])")
    pg.reload(); pg.wait_for_timeout(2000)
    tray = pg.locator("#pnotes details.tray")
    check("tray present and closed", tray.count() == 1 and tray.get_attribute("open") is None)
    n_tray = int(sql(f"select count(*) from agent_notes where project = '{P}' and task_id is null and state = 'ingested'"))
    check("tray count = DB", f"Ingested ({n_tray})" in tray.locator("summary").inner_text(), tray.locator("summary").inner_text())
    tray.locator("summary").click(); pg.wait_for_timeout(400)
    check("outcome visible", f"Created #{CHIP}" in tray.inner_text())
    chip = tray.locator(f'#note-{a} a.nchip[href="/task/{CHIP}"]')
    check("task chip present", chip.count() == 1)
    pg.screenshot(path=OUT + "/notes_3_tray.png", full_page=True)
    chip.click(); pg.wait_for_timeout(1500)
    check("chip opens the task panel", f"#{CHIP}" in pg.locator("#panel").inner_text())
    pg.keyboard.press("Escape"); pg.wait_for_timeout(600)
    pg.goto(BASE + f"/project/{P}"); pg.wait_for_timeout(2000)
    pg.locator("#pnotes details.tray summary").click(); pg.wait_for_timeout(300)
    pg.click(f"#note-{a} button:has-text('Read again')"); pg.wait_for_timeout(1200)
    check("Read again reopens the note", sql(f"select state from agent_notes where id = {a}") == "open")

    # 5. a project-level agent question, answered from the project page
    q0 = project_questions()
    badge0 = int(pg.locator(".sidebar .nbadge").inner_text()) if pg.locator(".sidebar .nbadge").count() else 0
    qid = sql(f"select note_ask_new(p_actor => '{MAIN}', p_question => 'Walk project question?', p_project => '{P}')")
    pg.reload(); pg.wait_for_timeout(2000)
    check("heading: N questions for you", heading_count(pg) == q0 + 1 and "for you" in pg.inner_text("#pnotes-qn").lower(),
          (pg.inner_text("#pnotes-qn"), q0))
    first = pg.locator("#pnotes .nlist").first.locator("li.nitem").first
    check("question first in the notes, with the Answer box",
          first.get_attribute("id") == f"note-{qid}" or pg.locator(f"#pnotes li.ask#note-{qid}").count() == 1)
    # the page shows the agent's label from the registry; its key is the title
    asker = pg.locator(f"#note-{qid} .nql[title='{MAIN}']")
    check("question shows the asker", asker.count() == 1 and asker.inner_text().strip().lower().endswith(" asks"),
          pg.locator(f"#note-{qid} .nql").all_inner_texts())
    check("question has no Edit or Delete", pg.locator(f"#note-{qid} [data-note-edit], #note-{qid} .ndel").count() == 0)
    check("Board badge counts it", int(pg.locator(".sidebar .nbadge").inner_text()) == badge0 + 1)
    pg.screenshot(path=OUT + "/notes_4_project_question.png", full_page=True)
    pg.fill(f"#note-{qid}-answer", "Walk project answer.")
    pg.click(f"#note-{qid} .nanswer button[type=submit]"); pg.wait_for_timeout(1500)
    ans = sql(f"select id from agent_notes where reply_to = {qid}")
    check("question ingested, outcome 'Answered in N<id>'",
          ans and sql(f"select state || '|' || outcome from agent_notes where id = {qid}") == f"ingested|Answered in N{ans}")
    check("answer is an open project note by the owner", ans and sql(
        f"select state || '|' || created_by || '|' || coalesce(task_id::text, '-') || '|' || project from agent_notes"
        f" where id = {ans}") == f"open|{OWNER}|-|{P}")
    check("heading count updated without a reload", heading_count(pg) == q0, pg.inner_text("#pnotes-qn"))
    check("answer shown as 'Answer to <main agent>'", ans and f"answer to {MAIN.lower()}" in pg.inner_text(f"#note-{ans}").lower())
    pg.locator("#pnotes details.tray summary").click(); pg.wait_for_timeout(300)
    check("question in the tray with your answer",
          "Walk project answer." in pg.inner_text(f"#pnotes details.tray #note-{qid}"))
    pg.screenshot(path=OUT + "/notes_5_answered.png", full_page=True)
    pg.reload(); pg.wait_for_timeout(1500)
    check("Board badge back down", (int(pg.locator(".sidebar .nbadge").inner_text())
                                    if pg.locator(".sidebar .nbadge").count() else 0) == badge0)

    # 6. task panel: project link and comments
    pg.goto(BASE + f"/task/{CHIP}"); pg.wait_for_timeout(2000)
    check("panel project pill links to the project page", pg.locator(f'a.plink[href="/project/{P}"]').count() == 1)
    c = pg.locator(f"#comments-{CHIP} .nwrite textarea[name=body]")
    check("comments box in the task panel", c.count() == 1)
    ev0 = int(sql(f"select count(*) from agent_task_events where task_id = {CHIP} and kind = 'commented'"))
    c.fill("walk comment: please lower the priority"); c.press("Control+Enter"); pg.wait_for_timeout(1200)
    check("comment stored on the task", sql(f"select state from agent_notes where task_id = {CHIP}"
                                            " and body = 'walk comment: please lower the priority' order by id desc limit 1") == "open")
    check("commented event in task history",
          int(sql(f"select count(*) from agent_task_events where task_id = {CHIP} and kind = 'commented'")) == ev0 + 1)
    pg.screenshot(path=OUT + "/notes_6_comment.png", full_page=True)

    # 7. light theme and phone width
    pl = b.new_page(viewport=ARGS.phone, color_scheme="light", device_scale_factor=2)
    pl.goto(BASE + f"/project/{P}"); pl.wait_for_timeout(2000)
    check("phone: no horizontal scroll", no_overflow(pl))
    pl.screenshot(path=OUT + "/notes_7_phone_light.png", full_page=True)
    check("no console errors", not errs, errs[:3])
    pg.goto(BASE + "/project/no-such-project"); pg.wait_for_timeout(1000)  # answers 404 on purpose
    check("unknown project shows the empty state", "no such" in pg.inner_text("body").lower())

    b.close()

finish()
