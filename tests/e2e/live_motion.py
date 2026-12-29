"""Browser check of the Live flow page's motion and clicks (task 2459). The real template and static files with made-up
documents, every request answered here (no server, no database):

    uv run --with playwright python tests/e2e/live_motion.py [screenshot dir]
"""
import copy
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["TASKDESK_CONFIG_DIR"] = tempfile.mkdtemp()

from fastapi.testclient import TestClient  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from taskdesk import deps  # noqa: E402
from taskdesk.app import create_app  # noqa: E402

BASE = "http://live.test"
SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None
TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png"}
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))


def page_html():
    app = create_app()
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    app.state.db = None
    response = TestClient(app).get("/live")
    return response.text, response.headers["content-security-policy"]


class World:
    """The made-up document; every change gets a new version."""

    def __init__(self):
        self.n = 0
        self.cards, self.facts, self.rules = {}, [], []
        for i in range(101, 131):
            self.add(i, "waiting")
        self.add(201, "running", "box-b")
        self.add(202, "running", "box-c")
        for i in range(301, 304):
            self.add(i, "done", "box-b")

    def add(self, i, state, machine=None):
        self.cards[i] = {"id": i, "copy_id": None, "title": f"Made-up task number {i}", "project": "demo-app",
                         "size": "S", "state": state, "quiet": False, "lane": "beta", "main_lane": "alpha",
                         "machine": machine, "worker": "Local model on beta", "model": "local", "active_at": None,
                         "done_at": None, "url": f"https://example.com/demo/pull/{i}" if state == "done" else None,
                         "evidence": f"demo PR #{i}" if state == "done" else None}

    def move(self, i, state, machine=None, link="picked up by"):
        card = self.cards[i]
        card["state"] = state
        card["machine"] = machine or card["machine"]
        if state == "done":
            card["url"], card["evidence"] = f"https://example.com/demo/pull/{i}", f"demo PR #{i}"
        kinds = {"running": ["Task", "Worker", "Model", "Host", "Agent"], "done": ["Task", "Evidence"]}
        self.n += 1
        self.facts.insert(0, {"at": datetime.now(UTC).isoformat(), "subject": f"Task {i}", "link": link,
                              "object": f"step {self.n}", "task": i, "state": state, "machine": card["machine"],
                              "kinds": kinds.get(state, ["Task", "Lane"])})

    def doc(self):
        order = ("waiting", "running", "blocked", "review", "done")
        cards = sorted(self.cards.values(), key=lambda c: (order.index(c["state"]), c["id"]))
        busy = [c for c in cards if c["state"] == "running"]
        done = [c for c in cards if c["state"] == "done"]
        names = {
            "Person": ["oldest 11 d"],
            "Project": ["demo-app"],
            "Task": [f"#{c['id']}" for c in busy],
            "Lane": ["beta"] if busy else [],
            "Agent": ["1 at work"] if busy else [],
            "Worker": ["Local model on beta"] if busy else [],
            "Model": ["Local model"] if busy else [],
            "Host": sorted({c["machine"] for c in busy if c["machine"]} | {"box-c"}),
            "Resource": ["1 gpu"],
            "Evidence": [c["evidence"] for c in done if c["evidence"]],
            "Rule": sorted({r["rule"] for r in self.rules}, key=lambda r: (len(r), r)),
        }
        values = {"Person": 1, "Project": 1, "Task": len(busy), "Lane": len(names["Lane"]), "Agent": 3,
                  "Worker": len(names["Worker"]), "Model": len(names["Model"]), "Host": len(names["Host"]),
                  "Resource": 1, "Evidence": len(done), "Rule": len(self.rules)}
        strip = [{"kind": k, "value": v, "names": names[k]} for k, v in values.items()]
        strip[7]["of"] = 4
        hosts = [{"key": k, "label": k, "role": "made-up machine", "power": "on_demand", "agents": [a],
                  "running": sum(c["machine"] == k for c in busy), "quiet": 0, "leased": []}
                 for k, a in (("box-a", "alpha"), ("box-b", "beta"), ("box-c", "gamma"), ("box-d", "delta"))]
        hosts[2]["leased"] = [{"resource": "gpu:box-c", "kind": "gpu", "agent": "gamma", "task": 202, "since": None,
                               "work": "Graphics card in use"}]
        return copy.deepcopy({
            "version": str(self.n), "at": datetime.now(UTC).isoformat(), "strip": strip, "counts": {},
            "cards": cards, "hosts": hosts, "facts": self.facts, "rules": self.rules,
            "people": [{"id": 90, "title": "Pick a name", "project": "demo-app", "person": "Alex", "since": None}],
            "agents": [{"key": "alpha", "label": "alpha", "kind": "agent", "main": True, "machine": "box-a"},
                       {"key": "beta", "label": "beta", "kind": "agent", "main": False, "machine": "box-b"}]})


def open_page(browser, html, csp, world, errors, **options):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, **options)

    def answer(route):
        path = urlparse(route.request.url).path
        if path == "/live":
            route.fulfill(body=html, content_type="text/html", headers={"content-security-policy": csp})
        elif path == "/live/version":
            route.fulfill(json={"version": str(world.n)})
        elif path == "/live/data":
            route.fulfill(json=world.doc())
        elif path.startswith("/static/") and (ROOT / "taskdesk" / path[1:]).is_file():
            file = ROOT / "taskdesk" / path[1:]
            route.fulfill(body=file.read_bytes(), content_type=TYPES.get(file.suffix, "application/octet-stream"))
        else:
            route.fulfill(status=204, body="")

    context.route("**/*", answer)
    page = context.new_page()
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{BASE}/live")
    page.wait_for_selector(".lv-cd")
    return context, page


BOXES = {"waiting": ".lv-waiting", "review": ".lv-review", "done": ".lv-finished"}


def box(state, machine=None):
    return BOXES.get(state) or f'[data-host="{machine}"]'


def updated(page, world):
    """Wait until the page has drawn the world's newest fact."""
    text = f"step {world.n}"
    page.wait_for_function("t => document.querySelector('.lv-facts').textContent.includes(t)", arg=text, timeout=15000)


def landed(page):
    page.wait_for_function("() => !document.querySelector('.lv-ghost, .lv-cd[data-away]')", timeout=5000)


def ghosts(page):
    return sorted(page.eval_on_selector_all(".lv-ghost", "nodes => nodes.map(n => Number(n.dataset.ghost))"))


def in_box(page, i, selector):
    return page.locator(f'{selector} .lv-cd[data-id="{i}"]').count() == 1


def closest_pass(page):
    """Smallest distance between two visible copies over the whole flight, stepping the animations' clock."""
    return page.evaluate("""() => {
      const all = document.getAnimations().filter(a => a.effect.target.classList.contains('lv-ghost'));
      all.forEach(a => a.pause());
      let least = Infinity;
      for (let t = 0; t <= 2000; t += 20) {
        all.forEach(a => { a.currentTime = t; });
        const seen = [...document.querySelectorAll('.lv-ghost')].filter(n => Number(getComputedStyle(n).opacity) > .3)
          .map(n => n.getBoundingClientRect());
        for (let i = 0; i < seen.length; i++) for (let j = i + 1; j < seen.length; j++) {
          least = Math.min(least, Math.hypot(seen[i].x - seen[j].x, seen[i].y - seen[j].y));
        }
      }
      all.forEach(a => { a.currentTime = 0; a.play(); });
      return least;
    }""")


def step(page, world, name, moves, hot=()):
    """Apply `moves` as one update: each moved card glides, then sits in the box of its new state."""
    for move in moves:
        world.move(*move)
    updated(page, world)
    ids = [m[0] for m in moves]
    check(f"{name}: the moved cards glide", ghosts(page) == sorted(ids), ghosts(page))
    durations = page.evaluate("() => document.getAnimations().filter(a => a.effect.target.matches('.lv-ghost'))"
                              ".map(a => a.effect.getTiming().duration)")
    check(f"{name}: about a second, by the Web Animations API", durations and set(durations) == {1000}, durations)
    for key in hot:
        cls = page.get_attribute(f'[data-line="{key}"]', "class")
        check(f"{name}: line {key} is dashed and coloured", "lv-hot s-" in cls, cls)
    if len(ids) > 1:
        gap = closest_pass(page)
        check(f"{name}: the cards never travel stacked", gap > 12, gap)
    landed(page)
    for i in ids:
        card = world.cards[i]
        where = box(card["state"], card["machine"])
        shown = page.locator(f'.lv-cd[data-id="{i}"]').count()
        if shown:
            check(f"{name}: #{i} is in {where}", in_box(page, i, where))
        else:
            check(f"{name}: #{i} is under +N more of {where}",
                  f"#{i} " in (page.locator(f"{where} .lv-more").get_attribute("title") or ""))


def walk(browser, html, csp, errors):
    world = World()
    context, page = open_page(browser, html, csp, world, errors)
    check("first load: nothing glides", not ghosts(page))
    check("lines: one per machine, finished work and the person", page.locator(".lv-wire").count() == 6)
    check("lines: a working machine's line is dashed",
          "lv-hot s-prog" in page.get_attribute('[data-line="box-b"]', "class"))
    check("lines: an idle one is not", page.get_attribute('[data-line="box-d"]', "class") == "lv-wire")
    note = page.text_content('[data-host="box-c"] .lv-note')
    check("a machine that works without a task is not idle", "Graphics card in use" in note and "idle" not in note, note)

    check("key: says quiet = silent for 3 h", "quiet = silent for 3 h" in page.text_content(".lv-key"))
    ev_tile = page.locator('button[data-kind="Evidence"]')
    check("tile: shows at most 2 names and +N",
          ev_tile.locator("em span").nth(0).text_content() == "demo PR #301, demo PR #302"
          and ev_tile.locator(".lv-plus").text_content() == "+1"
          and "demo PR #303" in (ev_tile.get_attribute("title") or ""))
    check("tile: plural for 3 PRs", ev_tile.locator("small").text_content() == "PRs")

    step(page, world, "hand-out", [(101, "running", "box-b"), (102, "running", "box-b")], hot=["box-b"])
    lit = page.eval_on_selector_all(".lv-count.lv-lit button", "nodes => nodes.map(n => n.dataset.kind)")
    check("counts: those the new fact uses light up", lit == ["Task", "Agent", "Worker", "Model", "Host"], lit)
    step(page, world, "review", [(101, "review", None, "handed back to")], hot=["box-b"])
    step(page, world, "done", [(101, "done", None, "proven by")], hot=["ev"])
    step(page, world, "blocked", [(103, "blocked", "box-d", "blocked on")], hot=["box-d"])
    check("out of +N more: #130 starts hidden", not in_box(page, 130, ".lv-waiting"))
    step(page, world, "out of +N more", [(130, "running", "box-d")])
    step(page, world, "two out of +N more", [(128, "running", "box-a"), (129, "running", "box-a")])
    step(page, world, "into +N more", [(201, "waiting", None, "queued on")])
    check("into +N more: #201 is hidden", not page.locator('.lv-cd[data-id="201"]').count())
    step(page, world, "two swap machines", [(202, "running", "box-b"), (102, "running", "box-c")])
    step(page, world, "eight at once", [(i, "running", "box-a") for i in range(118, 126)])
    if SHOTS:
        page.screenshot(path=SHOTS / "desktop.png")

    # Counts
    count = page.locator('button[data-kind="Evidence"]')
    count.click()
    dimmed = page.eval_on_selector_all(".lv-bx.lv-dim", "nodes => nodes.length")
    check("count: other boxes dim", dimmed == 6 and "lv-dim" not in page.get_attribute(".lv-finished", "class"), dimmed)
    check("count: says it is pressed", count.get_attribute("aria-pressed") == "true")
    count.click()
    check("count: clicked again, clear", not page.locator(".lv-dim").count())
    count.focus()
    page.keyboard.press("Enter")
    check("count: works by keyboard", count.get_attribute("aria-pressed") == "true")
    ring = count.evaluate("n => getComputedStyle(n).outlineStyle")
    check("count: focus is visible", ring == "solid", ring)
    page.keyboard.press("Escape")
    check("escape clears", not page.locator(".lv-dim").count())

    # Following a task
    card = page.locator('.lv-cd[data-id="101"]')
    card.click(position={"x": 120, "y": 8})
    facts = page.eval_on_selector_all(".lv-fact", "nodes => nodes.map(n => n.dataset.task)")
    check("follow: the facts list shows only that task", facts == ["101"] * 3, facts)
    check("follow: the other cards dim",
          page.locator(".lv-cd.lv-dim").count() == page.locator(".lv-cd").count() - 1)
    check("follow: the number links to the task", card.locator("a.lv-id").get_attribute("href") == "/task/101")
    check("follow: the finished card keeps its pull request link",
          card.locator("a.lv-extra").get_attribute("href") == "https://example.com/demo/pull/101")
    check("follow: so does the facts heading", page.locator(".lv-facts-head a").get_attribute("href") == "/task/101")
    card.click(position={"x": 120, "y": 8})
    check("follow: clicked again, clear", not page.locator(".lv-dim, .lv-sel").count())

    for i, label in ((103, "blocked"), (130, "model name")):
        at = page.locator(f'.lv-cd[data-id="{i}"] .lv-extra').bounding_box()
        page.mouse.click(at["x"] + at["width"] / 2, at["y"] + at["height"] / 2)  # the follow button covers the label
        check(f"follow: a click on the {label} counts too", page.locator(f'.lv-cd.lv-sel[data-id="{i}"]').count() == 1)
        page.keyboard.press("Escape")

    button = page.locator('.lv-cd[data-id="103"] button')
    button.focus()
    page.keyboard.press("Space")
    check("card by keyboard: followed", button.get_attribute("aria-pressed") == "true")
    check("card by keyboard: focus stays",
          page.evaluate("() => document.activeElement.closest('.lv-cd')?.dataset.id") == "103")
    outline = button.evaluate("n => getComputedStyle(n, '::after').outlineStyle")
    check("card by keyboard: focus is visible", outline == "solid", outline)
    world.move(104, "running", "box-a")
    page.wait_for_selector('[data-host="box-a"] .lv-cd[data-id="104"]', state="attached", timeout=15000)
    landed(page)
    check("card by keyboard: focus survives an update",
          page.evaluate("() => document.activeElement.closest('.lv-cd')?.dataset.id") == "103")
    page.keyboard.press("Escape")

    fact = page.locator('.lv-fact[data-task="104"]').first
    fact.focus()
    page.keyboard.press("Enter")
    check("fact by keyboard: follows its task", page.locator('.lv-cd.lv-sel[data-id="104"]').count() == 1)
    check("fact by keyboard: focus stays",
          page.evaluate("() => document.activeElement.dataset.task") == "104")
    page.locator('.lv-fact[data-task="104"]').first.click()
    check("fact clicked again: clear", not page.locator(".lv-sel").count())
    page.locator(".lv-fact[data-task='102']").first.click()
    check("fact click: follows its task", page.locator('.lv-cd.lv-sel[data-id="102"]').count() == 1)
    page.keyboard.press("Escape")

    # Holding an update under the pointer
    asked = []
    page.on("request", lambda r: urlparse(r.url).path in ("/live/version", "/live/data")
            and asked.append(urlparse(r.url).path))
    page.locator('.lv-cd[data-id="104"]').hover()
    world.move(105, "running", "box-a")
    page.wait_for_timeout(4500)
    check("hover: the update waits", in_box(page, 105, ".lv-waiting"))
    updated(page, world)
    polls = asked.index("/live/data")
    check("hover: at most 3 polls", polls == 4, asked)  # three held, the fourth loads
    landed(page)
    check("hover: then it is applied", in_box(page, 105, '[data-host="box-a"]'))
    page.mouse.move(2, 2)

    # A tab that comes back
    hide = "v => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => v});" \
           " document.dispatchEvent(new Event('visibilitychange')); }"
    page.evaluate(hide, True)
    world.move(106, "running", "box-a")
    page.evaluate(hide, False)
    updated(page, world)
    check("tab return: no glide", not ghosts(page) and in_box(page, 106, '[data-host="box-a"]'))
    step(page, world, "the update after it", [(107, "running", "box-b")])

    # A tab hidden and shown again while the data is on its way
    page.evaluate("""() => {
      const real = window.fetch;
      window.fetch = async (url, options) => {
        const response = await real(url, options);
        if (url === '/live/data' && window.gate) { window.waiting = true; await window.gate; }
        return response;
      };
      window.gate = new Promise(open => { window.open_gate = () => { window.gate = null; open(); }; });
    }""")
    world.move(108, "running", "box-b")
    page.wait_for_function("() => window.waiting", timeout=15000)
    page.evaluate(hide, True)
    world.move(109, "running", "box-b")
    page.evaluate(hide, False)
    page.evaluate("() => window.open_gate()")
    updated(page, world)
    check("answer from before the hide: what changed while hidden does not glide",
          not ghosts(page) and in_box(page, 109, '[data-host="box-b"]'), ghosts(page))

    # Resize
    before = page.get_attribute('[data-line="box-b"]', "d")
    page.set_viewport_size({"width": 1200, "height": 820})
    page.wait_for_function("d => document.querySelector('[data-line=\"box-b\"]').getAttribute('d') !== d", arg=before)
    check("resize: the lines are redrawn", True)
    page.set_viewport_size({"width": 1000, "height": 820})
    page.wait_for_function("() => !document.querySelector('.lv-wire')")
    check("narrow: no lines", True)

    # Rule tile: "15 broken", names the rules, click still lights the boxes
    world.rules = [{"rule": r, "subject_type": "host", "subject_id": "box-c", "title": "t", "detail": "d"}
                   for r in ("R2", "R4", "R8", "R10") for _ in range(4)][:15]
    world.move(110, "running", "box-a")
    updated(page, world)
    landed(page)
    rule_tile = page.locator('button[data-kind="Rule"]')
    check("rule tile: says 15 broken and names the rules",
          rule_tile.locator("b").text_content() == "15"
          and rule_tile.locator("small").text_content() == "broken"
          and rule_tile.locator("em span").nth(0).text_content() == "R2, R4"
          and rule_tile.locator(".lv-plus").text_content() == "+2")
    rule_tile.click()
    check("rule tile: click lights up its boxes",
          "lv-dim" not in page.get_attribute('[data-host="box-c"]', "class")
          and "lv-dim" in page.get_attribute(".lv-finished", "class"))
    rule_tile.click()
    context.close()


def reduced(browser, html, csp, errors):
    world = World()
    context, page = open_page(browser, html, csp, world, errors, reduced_motion="reduce")
    for move in ((101, "running", "box-b"), (101, "review"), (101, "done"), (103, "blocked", "box-d")):
        world.move(*move)
        updated(page, world)
        count = page.evaluate("() => document.getAnimations().length")
        card = world.cards[move[0]]
        check(f"reduced motion, {card['state']}: no animation, card in its box",
              count == 0 and not ghosts(page) and in_box(page, move[0], box(card["state"], card["machine"])), count)
    context.close()


def phone(browser, html, csp, errors):
    world = World()
    context, page = open_page(browser, html, csp, world, errors)
    for width in (360, 390):
        page.set_viewport_size({"width": width, "height": 800})
        page.wait_for_function("() => document.querySelectorAll('.lv-col:empty').length === 3")
        no_scroll = page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        check(f"phone {width}px: no sideways scroll", no_scroll)

        ordered = page.evaluate("""() => {
          const boxes = [...document.querySelectorAll('.lv-bx')];
          const tops = boxes.map(b => b.getBoundingClientRect().top);
          const mono = tops.every((t, i) => i === 0 || t >= tops[i - 1]);
          const cls = boxes.map(b => b.classList.contains('lv-owner') ? 'owner'
            : b.classList.contains('lv-main') ? 'main'
            : b.classList.contains('lv-finished') ? 'finished'
            : b.classList.contains('lv-facts') ? 'facts'
            : b.classList.contains('lv-idle') ? 'idle' : 'busy');
          const first = k => cls.indexOf(k), last = k => cls.lastIndexOf(k);
          return mono && cls[0] === 'owner' && last('busy') < first('idle')
            && last('idle') < first('main') && first('main') < first('finished')
            && first('finished') < first('facts');
        }""")
        check(f"phone {width}px: box order", ordered)

        tap_ok = page.evaluate("""() => {
          const els = document.querySelectorAll('.lv-count button, .lv-cd, .lv-fact[data-task]');
          return [...els].every(el => el.getBoundingClientRect().height >= 32);
        }""")
        check(f"phone {width}px: tap targets >= 32px", tap_ok)

        cut = page.evaluate("""() => [...document.querySelectorAll('.lv-bx, .lv-list')]
          .filter((n) => n.scrollHeight > n.clientHeight + 1).map((n) => n.className)""")
        check(f"phone {width}px: nothing cut off", not cut, cut)

        counted = page.evaluate("""() => [...document.querySelectorAll('.lv-list')].reduce((sum, list) => {
          if (list.closest('.lv-facts')) return sum;
          const more = list.querySelector('.lv-more');
          return sum + list.querySelectorAll('.lv-cd').length + (more ? Number(/\\d+/.exec(more.textContent)[0]) : 0);
        }, 0)""")
        drawn = sum(not c["quiet"] for c in world.doc()["cards"])
        check(f"phone {width}px: every card drawn or counted", counted == drawn, (counted, drawn))

        bottom_ok = page.evaluate("""() => {
          window.scrollTo(0, document.body.scrollHeight);
          const nav = document.querySelector('.bnav');
          const facts = document.querySelector('.lv-facts');
          if (!nav || getComputedStyle(nav).display === 'none') return true;
          return facts.getBoundingClientRect().bottom <= nav.getBoundingClientRect().top;
        }""")
        check(f"phone {width}px: nothing behind bottom nav", bottom_ok)
    context.close()


def times(browser, html, csp, errors):
    """A running card shows how long it has run once that is past its limit (60 minutes without one)."""
    cases = {201: (20, 45, ""), 202: (50, 45, "50 min"), 203: (50, None, ""), 204: (70, None, "1 h 10"),
             205: (70, 90, ""), 206: (100, 90, "1 h 40")}  # id: minutes running, limit -> label
    world = World()
    for i, (minutes, limit, _) in cases.items():
        world.add(i, "running", "box-b" if i <= 203 else "box-a")
        since = (datetime.now(UTC) - timedelta(minutes=minutes, seconds=5)).isoformat()
        world.cards[i].update(since=since, limit_minutes=limit)
    for name, width, height in (("desktop", 1440, 1400), ("phone", 390, 844)):
        context, page = open_page(browser, html, csp, world, errors)
        page.set_viewport_size({"width": width, "height": height})
        for theme in ("dark", "light"):
            page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
            if SHOTS:
                page.screenshot(path=str(SHOTS / f"live_times_{name}_{theme}.png"), full_page=True)
        for i, (_, _, label) in cases.items():
            node = page.locator(f'.lv-cd[data-id="{i}"] .lv-time')
            found = node.text_content() if node.count() else "not drawn"
            check(f"times {name} #{i}: label", found == label, found)
        context.close()


def main():
    html, csp = page_html()
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        walk(browser, html, csp, errors)
        reduced(browser, html, csp, errors)
        phone(browser, html, csp, errors)
        times(browser, html, csp, errors)
        browser.close()
    check("no console errors", not errors, errors)
    failed = [name for name, ok in results if not ok]
    print(f"{len(results) - len(failed)}/{len(results)} passed" + "".join(f"\n  {n}" for n in failed))
    sys.exit(1 if failed else 0)


main()
