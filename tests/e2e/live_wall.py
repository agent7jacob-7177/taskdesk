"""Browser check of the Live flow wall (task 2496): the real template and static files with made-up documents, every
request answered here (no server, no database). At four TV sizes, busy, quiet and crowded: nothing overlaps or leaves
the screen, and no text is under 2 % of the height.

    uv run --with playwright python tests/e2e/live_wall.py [screenshot dir]
"""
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

BASE = "http://wall.test"
SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None
SIZES = ((1366, 768), (1920, 1080), (2560, 1080), (3840, 2160), (1470, 923), (1024, 768))  # TVs, a laptop, a tablet
TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
HOSTS = (("attic-pc", "alpha"), ("blue-box", "beta"), ("cellar-mini", "gamma"), ("den-server", "delta"),
         ("eaves-node", "epsilon"))
TITLES = ("Add a search box to the recipe list", "Fix the login page on small screens", "Draft the release notes",
          "Move the image resizer to its own worker and report progress while it runs", "Rename the settings tabs",
          "Check the nightly backup restores", "Cache the weather widget", "Write tests for the date parser")
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    if not ok:
        print(f"FAIL {name}  {detail}")


def page():
    app = create_app()
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    app.state.db = None
    response = TestClient(app).get("/live/wall")
    return response.text, response.headers["content-security-policy"]


def ago(minutes):
    return (datetime.now(UTC) - timedelta(minutes=minutes, seconds=5)).isoformat()


def document(name):
    """busy: 13 running cards; quiet: none; crowded: far more than fits, on many machines."""
    cards = []

    def add(state, machine=None, minutes=None, quiet=False, model="sonnet"):
        i = 101 + len(cards)
        cards.append({"id": i, "state": state, "quiet": quiet, "machine": machine, "title": TITLES[i % len(TITLES)],
                      "model": model, "since": None if minutes is None else ago(minutes)})

    hosts = list(HOSTS)
    if name == "busy":
        for minutes in (74, 14):
            add("running", "attic-pc", minutes, model="opus")
        for minutes in (41, 28, 19, 16, 9, 8, 7, 1):
            add("running", "blue-box", minutes)
        for minutes in (52, 3):
            add("running", "cellar-mini", minutes, model="gemini")
        add("running", "den-server", 33, model="local")
        add("blocked", "attic-pc", 2900)
        add("running", "attic-pc", 400, quiet=True)
        for minutes in (73, 5, 2):
            add("review", minutes=minutes)
        for _ in range(5):
            add("waiting")
        for minutes in range(17):
            add("done", "blue-box", minutes)
    elif name == "quiet":
        add("blocked", "attic-pc", 2900)
        add("running", "cellar-mini", 400, quiet=True)
        add("review", minutes=9)
        for _ in range(4):
            add("waiting")
        for minutes in range(7):
            add("done", "blue-box", minutes)
    else:
        hosts += [(f"spare-machine-{n}", f"agent-{n}") for n in range(1, 16)]
        for key, _ in hosts[:12]:
            for minutes in range(9):
                add("running", key, minutes * 13)
        for state in ("review", "waiting", "done"):
            for minutes in range(40):
                add(state, minutes=minutes)
        add("running", None, 5)
    leases = {} if name != "quiet" else {
        "blue-box": [{"work": "Building Recipe Box", "since": ago(4)}, {"work": "Simulator in use", "since": ago(1)}],
        "den-server": [{"work": "Graphics card in use", "since": ago(75)}], "eaves-node": [{"work": None, "since": ago(500)}]}
    order = ("waiting", "running", "blocked", "review", "done")
    cards.sort(key=lambda c: order.index(c["state"]))
    counts = {s: sum(c["state"] == s and not c["quiet"] for c in cards) for s in order}
    done = [c for c in cards if c["state"] == "done"]
    newest = done[0]
    return {"version": name, "at": datetime.now(UTC).isoformat(), "counts": counts, "cards": cards,
            "hosts": [{"key": k, "label": k, "agents": [a], "leased": leases.get(k, []), "quiet": 0} for k, a in hosts],
            "agents": [{"key": "alpha", "label": "alpha-main", "kind": "agent", "main": True, "machine": "attic-pc"}],
            "facts": [{"at": ago(1), "subject": f"Task {newest['id']}", "link": "proven by", "object": "demo-app PR #55",
                       "task": newest["id"], "state": "done"}]}


# Every box, card, line and text is on screen, siblings do not overlap, nothing is cut off by its column, and the
# smallest text is at least 2 % of the height (of a 16:9 picture on a narrower window).
LAYOUT = """() => {
  const W = innerWidth, H = innerHeight, bad = [];
  const rect = n => n.getBoundingClientRect();
  const name = n => (n.className || n.tagName) + ' ' + n.textContent.slice(0, 30);
  const seen = [...document.querySelectorAll('.lw-stage *')].filter(n => rect(n).width && rect(n).height);
  for (const n of seen) {
    const r = rect(n);
    if (r.left < -.5 || r.top < -.5 || r.right > W + .5 || r.bottom > H + .5) bad.push('off screen: ' + name(n));
  }
  for (const col of document.querySelectorAll('.lw-col')) {
    for (const n of col.querySelectorAll('.lw-box, .lw-card, .lw-head, .lw-more')) {
      if (rect(n).bottom > rect(col).bottom + .5) bad.push('cut off: ' + name(n));
    }
  }
  for (const parent of [document.querySelector('.lw-top'), document.querySelector('.lw-counts'),
      document.querySelector('.lw-board'), document.querySelector('.lw-stage'),
      ...document.querySelectorAll('.lw-col, .lw-box, .lw-head, .lw-card')]) {
    const kids = [...parent.children].filter(n => !n.matches('.lw-fill, .lw-mark, .lw-wires, .lw-layer') && rect(n).width && rect(n).height);
    for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
      const a = rect(kids[i]), b = rect(kids[j]);
      if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > .5 &&
          Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > .5) bad.push('overlap: ' + name(kids[i]) + ' / ' + name(kids[j]));
    }
  }
  for (const n of document.querySelectorAll('.lw-clock, .lw-name, .lw-date, .lw-count, .lw-id, .lw-time, .lw-note')) {
    if (n.scrollWidth > n.clientWidth + 1 && n.clientWidth) bad.push('text too wide: ' + name(n));
  }
  const small = seen.filter(n => [...n.childNodes].some(c => c.nodeType === 3 && c.textContent.trim()))
    .filter(n => parseFloat(getComputedStyle(n).fontSize) < Math.min(H, W * 9 / 16) * .02 - .01).map(name);
  if (small.length) bad.push('small text: ' + small.slice(0, 3));
  return bad.slice(0, 8);
}"""


def serve(html, csp, doc):
    def answer(route):
        path = urlparse(route.request.url).path
        file = ROOT / "taskdesk" / path[1:]
        if path == "/live/wall":
            route.fulfill(body=html, content_type="text/html", headers={"content-security-policy": csp})
        elif path == "/live/version":
            route.fulfill(json={"version": doc["version"]})
        elif path == "/live/data":
            route.fulfill(json=doc)
        elif path.startswith("/static/") and file.is_file():
            route.fulfill(body=file.read_bytes(), content_type=TYPES.get(file.suffix, "text/plain"))
        else:
            route.fulfill(status=204, body="")

    return answer


# minutes running, typical, limit -> solid label, place of the mark
TIMES = (("under its limit", 20, 12, 45, False, "20%"), ("over its limit", 50, 12, 45, True, "20%"),
         ("no prediction, under an hour", 50, None, None, False, None),
         ("no prediction, over an hour", 70, None, None, True, None),
         ("limit adjusted to 90", 70, 75, 90, False, None), ("adjusted typical alone", 50, 30, None, False, "50%"))


def times(browser, html, csp, errors):
    """The solid time label follows the card's own limit; the mark is its typical time, when under a full card."""
    doc = document("busy")
    running = [c for c in doc["cards"] if c["state"] == "running" and not c["quiet"]]
    for card, (_, minutes, typical, limit, _, _) in zip(running, TIMES, strict=False):
        card.update(since=ago(minutes), typical_minutes=typical, limit_minutes=limit)
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    context.route("**/*", serve(html, csp, doc))
    tab = context.new_page()
    tab.on("pageerror", lambda e: errors.append(str(e)))
    tab.goto(f"{BASE}/live/wall")
    tab.wait_for_selector(".lw-card")
    for card, (name, _, _, _, solid, mark) in zip(running, TIMES, strict=False):
        node = tab.locator(f'.lw-card[data-id="{card["id"]}"]')
        check(f"{name}: solid label", ("lw-long" in node.get_attribute("class")) == solid)
        found = node.locator(".lw-mark").evaluate("n => n.style.display === 'none' ? null : n.style.left")
        check(f"{name}: mark", found == mark, found)
    check("times: layout", not tab.evaluate(LAYOUT))
    if SHOTS:
        tab.screenshot(path=str(SHOTS / "wall_times_dark_1920x1080.png"))
        tab.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
        tab.screenshot(path=str(SHOTS / "wall_times_light_1920x1080.png"))
    context.close()


def behaviour(browser, html, csp, errors):
    """A new version is drawn, text stays text, the light theme applies, and silence shows as "not live"."""
    doc = document("busy")
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    context.route("**/*", serve(html, csp, doc))
    tab = context.new_page()
    tab.clock.install()
    tab.on("pageerror", lambda e: errors.append(str(e)))
    tab.goto(f"{BASE}/live/wall")
    tab.clock.run_for(1000)
    tab.wait_for_selector(".lw-card")
    check("live: no warning", tab.text_content("#lw-fresh") == "")
    doc["cards"][0]["title"] = "<img src=x> made-up markup"
    doc["version"] = "next"
    tab.clock.run_for(5000)
    tab.wait_for_function("() => document.querySelector('.lw-stage').textContent.includes('<img src=x>')")
    check("text from the data stays text", tab.locator(".lw-stage img").count() == 0)
    context.unroute("**/*")
    context.route("**/*", lambda route: route.fulfill(status=503, body=""))
    tab.clock.run_for(40000)
    tab.wait_for_function("() => document.getElementById('lw-fresh').textContent.startsWith('not live')")
    check("silent for 30 s: the cards stay", tab.locator(".lw-card").count() > 0)
    context.close()
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    light = html.replace('class="lw-page"', 'class="lw-page" data-theme="light"')
    context.route("**/*", serve(light, csp, document("busy")))
    tab = context.new_page()
    tab.goto(f"{BASE}/live/wall")
    tab.wait_for_selector(".lw-card")
    check("light theme: layout", not tab.evaluate(LAYOUT))
    if SHOTS:
        tab.screenshot(path=str(SHOTS / "wall_busy_light_1920x1080.png"))
    context.close()


def main():
    html, csp = page()
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in SIZES:
            for name in ("busy", "quiet", "crowded"):
                doc = document(name)
                context = browser.new_context(viewport={"width": width, "height": height})

                context.route("**/*", serve(html, csp, doc))
                tab = context.new_page()
                tab.on("console", lambda m: m.type == "error" and errors.append(m.text))
                tab.on("pageerror", lambda e: errors.append(str(e)))
                tab.goto(f"{BASE}/live/wall")
                tab.wait_for_selector(".lw-box")
                tab.evaluate("() => document.fonts.ready")
                label = f"{name} {width}x{height}"
                bad = tab.evaluate(LAYOUT)
                check(f"{label}: layout", not bad, bad)
                running = tab.locator(".lw-card.s-prog").count()
                more = tab.locator(".lw-more").all_text_contents()
                if name == "busy":
                    check(f"{label}: all 13 running cards", running == 13, f"{running} {more}")
                if name == "quiet":
                    check(f"{label}: no running card, quiet ones counted",
                          running == 0 and "1 quiet" in tab.locator('[data-host="cellar-mini"]').text_content())
                    heads = {k: tab.locator(f'[data-host="{k}"]').text_content() for k, _ in HOSTS}
                    check(f"{label}: machine work without a task",
                          "Building Recipe Box · 4 min +1" in heads["blue-box"] and "idle" not in heads["blue-box"]
                          and "Graphics card in use · 1 h 15" in heads["den-server"]
                          and heads["eaves-node"].endswith("idle"), heads)
                if name == "crowded":
                    check(f"{label}: the rest is counted", any("more" in t for t in more), more)
                print(f"{label}: {running} running cards drawn, {len(more)} '+N more'")
                if SHOTS and name != "crowded":
                    tab.screenshot(path=str(SHOTS / f"wall_{name}_{width}x{height}.png"))
                context.close()
        times(browser, html, csp, errors)
        behaviour(browser, html, csp, errors)
        browser.close()
    check("no console or page errors", not errors, errors[:5])
    print(f"{sum(results)} of {len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
