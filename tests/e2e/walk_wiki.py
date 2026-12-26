"""Browser walk of the Wiki and the task search of the search box (task 951). Needs the app on the walk seed
(tests/e2e/seed.sql) with tests/e2e/wiki_fixture/wiki as its wiki folder; setup in README.md here.
Usage: walk_wiki.py OUT_DIR [--desktop WxH] [--phone WxH]"""
import http.client
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from walklib import BASE, arguments, check, finish, no_overflow, sql, watch_errors

ARGS = arguments(__doc__)
OUT = ARGS.out
os.makedirs(OUT, exist_ok=True)

FIXTURE = Path(__file__).resolve().parent / "wiki_fixture"
PAGE = "/wiki/guides/walk-page.md"
SECOND = "/wiki/guides/second-page.md"
DRAWING = "/wiki-file/img/drawing.svg"
WORD = "quokkaberry"
MARKER = "outside-the-wiki-marker"
TASK_TITLE = "Walk: the task that comes first"  # seed.sql
TASK = sql(f"select id from agent_tasks where title = '{TASK_TITLE}'")


def path_of(page):
    return urlsplit(page.url).path


def raw_get(path):
    """(status, body) of *path* sent as written: a browser would resolve "../" before sending it."""
    base = urlsplit(BASE)
    conn = http.client.HTTPConnection(base.hostname, base.port, timeout=10)
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        return r.status, r.read().decode("utf-8", "replace")
    finally:
        conn.close()


def open_task_search(page, button=None):
    """Open the search box (Ctrl+K, else *button*), type the task's title, return the task rows of the answer."""
    if button:
        page.locator(button).click()
    else:
        page.keyboard.press("Control+k")
    page.locator("#find-in").fill(TASK_TITLE)
    # the box lists recent tasks before anything is typed: wait for the answer to the title, which the last row names
    page.locator("#find-list a.find-more", has_text=TASK_TITLE).wait_for(timeout=5000)
    return page.locator('#find-list a.find-item[href^="/task/"]')


def only_the_task(rows):
    return rows.count() == 1 and rows.first.get_attribute("href") == f"/task/{TASK}"


def walk(b):
    pg = b.new_page(viewport=ARGS.desktop, color_scheme="dark")
    errs = []
    watch_errors(pg, errs)

    # 1. index, a page, markdown, internal links and back, the image
    resp = pg.goto(BASE + "/wiki")
    check("wiki index: loads", resp.status == 200 and pg.locator(".whome").count() == 1, resp.status)
    folder = pg.locator('a.wfold[href="/wiki/guides"]')
    check("wiki index: lists the fixture's folder", folder.count() == 1 and "Guides" in folder.inner_text())
    pg.screenshot(path=OUT + "/wiki_1_index.png", full_page=True)
    folder.click()
    pg.locator(f'.wlist a[href="{PAGE}"]').click()
    pg.wait_for_url("**" + PAGE)
    article = pg.locator("article.wmd")
    check("wiki page: opens from the folder listing", article.locator("h1").inner_text() == "Walk page")
    check("markdown: headings", article.locator("h2").all_inner_texts() == ["Code block", "Table", "Links"],
          article.locator("h2").all_inner_texts())
    code = article.locator("pre code")
    check("markdown: code block", code.count() == 1 and code.inner_text().startswith('echo "a long line'))
    table = article.locator(".wtable table")
    check("markdown: table with its cells", table.locator("th").count() == 5 and table.locator("tbody td").count() == 5
          and table.locator("tbody td").first.inner_text() == "alpha-value-long")
    img = article.locator(f'img[src="{DRAWING}"]')
    img.scroll_into_view_if_needed()
    pg.wait_for_function("() => [...document.querySelectorAll('article.wmd img')].every(i => i.complete)")
    check("image: served by /wiki-file and drawn", img.count() == 1 and img.evaluate("i => i.naturalWidth") == 160)
    check("file link: points at /wiki-file", article.locator(f'a[href="{DRAWING}"]').inner_text() == "drawing")
    served = pg.request.get(BASE + DRAWING)
    check("file: /wiki-file answers with the drawing", served.status == 200
          and served.headers.get("content-type", "").startswith("image/svg+xml") and b"<rect" in served.body(),
          (served.status, served.headers.get("content-type")))
    pg.screenshot(path=OUT + "/wiki_2_page.png", full_page=True)
    article.get_by_role("link", name="second page").click()
    pg.wait_for_url("**" + SECOND)
    check("internal link: opens the second page", pg.locator("article.wmd h1").inner_text() == "Second page")
    pg.go_back()
    pg.wait_for_url("**" + PAGE)
    check("back: returns to the first page", pg.locator("article.wmd h1").inner_text() == "Walk page")
    pg.locator('.wcrumbs a[href="/wiki"]').click()
    pg.wait_for_url("**/wiki")
    check("breadcrumb: leads back to the index", pg.locator(".whome").count() == 1)

    # 2. wiki search
    pg.locator('.wsearch input[name="q"]').fill(WORD)
    pg.locator('.wsearch input[name="q"]').press("Enter")
    pg.wait_for_url("**/wiki/search?**")
    hits = pg.locator(".wresults li a")
    check("wiki search: finds the known page, and only it",
          hits.count() == 1 and hits.first.get_attribute("href") == PAGE, hits.all_inner_texts())
    check("wiki search: marks the word", WORD in pg.locator(".wresults mark").all_inner_texts())
    pg.screenshot(path=OUT + "/wiki_3_search.png", full_page=True)
    hits.first.click()
    pg.wait_for_url("**" + PAGE)
    check("wiki search: the result opens the page", pg.locator("article.wmd h1").inner_text() == "Walk page")
    pg.goto(BASE + "/wiki/search?q=")
    check("wiki search: an empty search shows the empty state",
          pg.locator(".empty", has_text="Type a word above").is_visible() and pg.locator(".wresults").count() == 0)
    pg.screenshot(path=OUT + "/wiki_4_search_empty.png")
    pg.goto(BASE + "/wiki/search?q=no-page-has-this-word")
    check("wiki search: no match shows Nothing found",
          pg.locator(".empty", has_text="Nothing found").is_visible() and pg.locator(".wresults").count() == 0)

    # 3. task search: the search box (Ctrl+K), from the board
    pg.goto(BASE + "/board")
    rows = open_task_search(pg)
    check("task search: returns the known task, and only it",
          only_the_task(rows) and f"#{TASK} {TASK_TITLE}" in rows.first.inner_text(), rows.all_inner_texts())
    pg.screenshot(path=OUT + "/wiki_5_task_search.png", animations="disabled")
    rows.first.click()
    pg.wait_for_url(f"**/task/{TASK}")
    check("task search: the result opens the task",
          pg.locator(f"#ptitle-{TASK}").inner_text().strip() == TASK_TITLE)
    check("no JS errors (desktop)", not errs, errs[:4])
    pg.close()

    # 4. phone
    ph = b.new_page(viewport=ARGS.phone, color_scheme="light", has_touch=True)
    perrs = []
    watch_errors(ph, perrs)
    for name, path, sel in (("index", "/wiki", ".whome"), ("page", PAGE, "article.wmd table"),
                            ("search", f"/wiki/search?q={WORD}", ".wresults"),
                            ("empty search", "/wiki/search?q=", ".empty")):
        ph.goto(BASE + path, wait_until="networkidle")
        check(f"phone wiki {name}: renders without horizontal overflow",
              ph.locator(sel).first.is_visible() and no_overflow(ph),
              ph.evaluate("[document.documentElement.scrollWidth, innerWidth]"))
        ph.screenshot(path=OUT + f"/wiki_phone_{name.replace(' ', '_')}.png", full_page=True)
    ph.goto(BASE + "/board", wait_until="networkidle")
    rows = open_task_search(ph, button=".mbar [data-find]")
    check("phone task search: finds the task without horizontal overflow",
          only_the_task(rows) and rows.first.is_visible() and no_overflow(ph), rows.all_inner_texts())
    ph.screenshot(path=OUT + "/wiki_phone_task_search.png", animations="disabled")
    rows.first.click()
    ph.wait_for_url(f"**/task/{TASK}")
    check("phone task search: the result opens the task",
          ph.locator(f"#ptitle-{TASK}").inner_text().strip() == TASK_TITLE)
    check("no JS errors (phone)", not perrs, perrs[:4])
    ph.close()


def traversal():
    """"../" must not lead out of the wiki folder. The files asked for exist next to it."""
    check("traversal: the files outside the wiki exist",
          all(MARKER in (FIXTURE / n).read_text() for n in ("outside.md", "outside.svg")))
    for route, name in (("/wiki", "outside.md"), ("/wiki-file", "outside.svg")):
        for up in (f"../{name}", f"guides/../../{name}", f"%2e%2e/{name}", f"..%2f{name}"):
            status, body = raw_get(f"{route}/{up}")
            check(f"traversal: {route}/{up} is 404", status == 404 and MARKER not in body, (status, body[:80]))


# the walk is only true of the fixture: with another wiki folder every later check would mislead
status, body = raw_get(PAGE)
if check("setup: the server's wiki is the walk fixture", status == 200 and WORD in body, status) \
        and check("setup: the walk seed is loaded", TASK, TASK_TITLE):
    traversal()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        walk(browser)
        browser.close()

finish()
