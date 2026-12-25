"""Browser check of the Live flow wall's motion and wall-screen behaviour (task 2497): the real template and static
files with made-up documents, every request answered here (no server, no database):

    uv run --with playwright python tests/e2e/live_wall_motion.py [screenshot dir]
"""
import copy
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from live_wall import BASE, LAYOUT, SHOTS, page, serve  # sets up the import path and an empty config
from playwright.sync_api import sync_playwright

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))


def ago(minutes):
    return (datetime.now(UTC) - timedelta(minutes=minutes, seconds=5)).isoformat()


class World(dict):
    """The made-up document; every change gets a new version."""

    def __init__(self):
        super().__init__()
        self.n = 0
        self.cards = {}
        self.facts = []
        for i in range(101, 121):
            self.add(i, "waiting")
        self.add(201, "running", "box-b")
        self.add(202, "running", "box-c")
        self.add(301, "done", "box-b")
        self.publish()

    def add(self, i, state, machine=None):
        self.cards[i] = {"id": i, "state": state, "quiet": False, "machine": machine, "model": "local",
                         "title": f"Made-up task number {i}", "since": ago(200 - i % 100)}

    def move(self, i, state, machine=None):
        card = self.cards[i]
        card.update(state=state, machine=machine or card["machine"], since=ago(0))
        self.facts.insert(0, {"at": datetime.now(UTC).isoformat(), "subject": f"Task {i}", "link": "moved to",
                              "object": state, "task": i, "state": state})

    def publish(self):
        self.n += 1
        order = ("waiting", "running", "blocked", "review", "done")
        cards = sorted(self.cards.values(), key=lambda c: (order.index(c["state"]), c["id"]))
        hosts = [{"key": k, "label": k, "agents": [a], "leased": [], "quiet": 0}
                 for k, a in (("box-a", "alpha"), ("box-b", "beta"), ("box-c", "gamma"), ("box-d", "delta"))]
        self.update(copy.deepcopy({
            "version": str(self.n), "at": datetime.now(UTC).isoformat(), "cards": cards, "hosts": hosts,
            "counts": {s: sum(c["state"] == s for c in cards) for s in order}, "facts": self.facts[:5],
            "agents": [{"key": "alpha", "label": "alpha-main", "kind": "agent", "main": True, "machine": "box-a"}]}))


def open_wall(browser, html, csp, world, errors, clock=False, **options):
    context = browser.new_context(viewport={"width": 1920, "height": 1080}, **options)
    asked = []
    answer = serve(html, csp, world)

    def route(request):
        asked.append(urlparse(request.request.url).path)
        answer(request)

    context.route("**/*", route)
    tab = context.new_page()
    if clock:
        tab.clock.install()
    tab.on("console", lambda m: m.type == "error" and errors.append(m.text))
    tab.on("pageerror", lambda e: errors.append(str(e)))
    tab.goto(f"{BASE}/live/wall")
    if clock:
        tab.clock.run_for(1000)
    tab.wait_for_selector(".lw-card")
    return context, tab, asked


def updated(tab, world):
    """Wait until the page has drawn the world's newest fact."""
    text = f"{world.facts[0]['subject']} moved to {world.facts[0]['object']}"
    tab.wait_for_function("t => document.getElementById('lw-fact').textContent.includes(t)", arg=text, timeout=15000)


def landed(tab):
    tab.wait_for_function("() => !document.querySelector('.lw-ghost, .lw-card[data-away]')", timeout=6000)


def ghosts(tab):
    return sorted(tab.eval_on_selector_all(".lw-ghost", "nodes => nodes.map(n => Number(n.dataset.ghost))"))


# The box and heading a card is drawn under.
WHERE = """i => {
  const card = document.querySelector(`.lw-board .lw-card[data-id="${i}"]`);
  if (!card) return null;
  let head = card.previousElementSibling;
  while (head && !head.classList.contains('lw-head')) head = head.previousElementSibling;
  const box = card.parentElement;
  return [box.dataset.host || box.dataset.line, head.querySelector('h2').textContent];
}"""


def expected(card):
    if card["state"] in ("running", "blocked"):
        return [card["machine"], card["machine"]]
    return {"waiting": ["main", "Waiting"], "review": ["main", "Back for review"],
            "done": ["ev", "Finished"]}[card["state"]]


def step(tab, world, name, moves, hot=()):
    """Apply `moves` as one update: each moved card glides, then sits in the box of its new state."""
    for move in moves:
        world.move(*move)
    world.publish()
    updated(tab, world)
    ids = sorted(m[0] for m in moves)
    check(f"{name}: the moved cards glide", ghosts(tab) == ids, ghosts(tab))
    durations = tab.evaluate("() => document.getAnimations().filter(a => a.effect.target.matches('.lw-ghost'))"
                             ".map(a => a.effect.getTiming().duration)")
    check(f"{name}: about 1.5 s", durations and set(durations) == {1500}, durations)
    for key in hot:
        cls = tab.get_attribute(f'[data-wire="{key}"]', "class")
        check(f"{name}: line {key} is dashed and coloured", "lw-hot s-" in cls, cls)
    if SHOTS and name == "hand-out":
        tab.wait_for_timeout(600)
        tab.screenshot(path=str(SHOTS / "wall_motion_hand_out.png"))
    landed(tab)
    for i in ids:
        where = tab.evaluate(WHERE, i)
        check(f"{name}: #{i} ends in {expected(world.cards[i])}", where == expected(world.cards[i]), where)
    bad = tab.evaluate(LAYOUT)
    check(f"{name}: nothing overlaps or leaves the screen", not bad, bad)


def walk(browser, html, csp, errors):
    world = World()
    context, tab, _ = open_wall(browser, html, csp, world, errors)
    check("first load: nothing glides", not ghosts(tab))
    wires = sorted(tab.eval_on_selector_all(".lw-wire", "nodes => nodes.map(n => n.dataset.wire)"))
    check("lines: one per machine and finished work", wires == ["box-a", "box-b", "box-c", "box-d", "ev"], wires)
    check("lines: a working machine's line is dashed",
          "lw-hot s-prog" in tab.get_attribute('[data-wire="box-b"]', "class"))
    check("lines: an idle one is not", tab.get_attribute('[data-wire="box-d"]', "class") == "lw-wire")

    step(tab, world, "hand-out", [(101, "running", "box-a")], hot=["box-a"])
    step(tab, world, "review", [(101, "review")], hot=["box-a"])
    step(tab, world, "done", [(101, "done")], hot=["ev"])
    step(tab, world, "blocked", [(102, "blocked", "box-d")], hot=["box-d"])
    step(tab, world, "several at once", [(103, "running", "box-b"), (201, "review"), (202, "running", "box-d")])
    check("out of +N more: #120 starts hidden", tab.evaluate(WHERE, 120) is None)
    step(tab, world, "out of +N more", [(120, "running", "box-a")])
    if SHOTS:
        tab.screenshot(path=str(SHOTS / "wall_motion_end.png"))

    world.move(104, "running", "box-b")
    world.publish()
    tab.wait_for_selector(".lw-ghost", state="attached", timeout=15000)
    tab.set_viewport_size({"width": 1366, "height": 768})
    tab.wait_for_function("() => !document.querySelector('.lw-ghost, .lw-card[data-away]')", timeout=1000)
    check("resize: a glide ends at once", tab.evaluate(WHERE, 104) == ["box-b", "box-b"])
    bad = tab.evaluate(LAYOUT)
    check("resize: layout", not bad, bad)

    hide = "v => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => v});" \
           " document.dispatchEvent(new Event('visibilitychange')); }"
    tab.evaluate(hide, True)
    world.move(105, "running", "box-b")
    world.publish()
    tab.evaluate(hide, False)
    updated(tab, world)
    check("tab return: no glide", not ghosts(tab) and tab.evaluate(WHERE, 105) == ["box-b", "box-b"], ghosts(tab))
    step(tab, world, "the update after it", [(106, "running", "box-c")])
    context.close()


def reduced(browser, html, csp, errors):
    world = World()
    context, tab, _ = open_wall(browser, html, csp, world, errors, reduced_motion="reduce")
    for move in ((101, "running", "box-a"), (101, "review"), (101, "done"), (102, "blocked", "box-d")):
        world.move(*move)
        world.publish()
        updated(tab, world)
        card = world.cards[move[0]]
        check(f"reduced motion, {card['state']}: no animation, card in its box",
              tab.evaluate("() => document.getAnimations().length") == 0 and not ghosts(tab)
              and tab.evaluate(WHERE, move[0]) == expected(card))
    context.close()


def screen(browser, html, csp, errors):
    """The behaviour taken from the clock wall (static/js/wall.js)."""
    context, tab, asked = open_wall(browser, html, csp, World(), errors, clock=True)
    button = tab.locator("[data-wall-full]")
    opacity = "n => getComputedStyle(n).opacity"
    tab.mouse.move(100, 100)
    check("button shows while the pointer moves", button.evaluate(opacity) == "1")
    tab.clock.run_for(3500)
    check("pointer and buttons hide after 3 s", button.evaluate(opacity) == "0"
          and tab.locator('a.lw-tool[href="/live"]').evaluate(opacity) == "0"
          and tab.evaluate("() => getComputedStyle(document.body).cursor") == "none")
    tab.mouse.move(200, 200)
    button.click()
    tab.wait_for_function("() => !!document.fullscreenElement")
    check("button: full screen", button.get_attribute("aria-label") == "Exit full screen")
    tab.keyboard.press("f")
    tab.wait_for_function("() => !document.fullscreenElement")
    check("F key: leaves full screen", True)
    shift = "() => document.getElementById('lw-stage').style.transform"
    check("no shift yet", tab.evaluate(shift) == "")
    tab.clock.run_for(5 * 60 * 1000)
    check("shifted against burn-in after 5 min", tab.evaluate(shift).startswith("translate("), tab.evaluate(shift))
    tab.evaluate("() => { window.stays = true; }")
    tab.clock.fast_forward("06:00:00")
    tab.wait_for_function("() => !window.stays", timeout=10000)
    check("reloads after 6 h, once /healthz answered", "/healthz" in asked and asked.count("/live/wall") == 2, asked[-8:])
    context.close()


def main():
    html, csp = page()
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        walk(browser, html, csp, errors)
        reduced(browser, html, csp, errors)
        screen(browser, html, csp, errors)
        browser.close()
    check("no console or page errors", not errors, errors[:5])
    print(f"{sum(results)} of {len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
