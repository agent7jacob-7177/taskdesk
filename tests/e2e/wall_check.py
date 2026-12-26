#!/usr/bin/env python3
"""Compare the wall screens of two running Task Desk builds: every visible element's computed style (task 2703;
tests/e2e/README.md, docs/PAGES.md "The wall keeps working").

    uv run --with playwright python tests/e2e/wall_check.py BASE NEW

Loads /graph/clock/wall (24 h and 1 h) and /live/wall from both builds, dark and light, waits until each has drawn its
data, and exits 1 when a style differs, an element is in one build only, a page has an error or a wall drew nothing.
Both builds should show the same data: for demo data, start both previews just before the check.

Computed values are compared, not used ones ("width: auto" stays "auto"), so texts and times may differ. Left out is
what a script or the data sets: properties in an element's own style attribute and SVG geometry attributes (and the
logical names that repeat physical ones). Classes
that come with time (the idle pointer, the stale collector line, a card running over an hour) are compared both off
and on, so that neither the clock nor their rules escape.
"""
import argparse
import sys

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

PAGES = ("/graph/clock/wall", "/graph/clock/wall?window=1h", "/live/wall")
THEMES = ("dark", "light")
SCREEN = {"width": 1920, "height": 1080}
TIMEOUT_MS = 20_000

# What shows that a wall has drawn its data, not only its frame.
DRAWN = {
    "/live/wall": "() => !!document.querySelector('.lw-card')"
                  " && [...document.querySelectorAll('[data-count] b')].every((b) => b.textContent !== '–')",
    "/graph/clock/wall": "() => !!document.querySelector("
                         "'svg.fclock.ticking :is(.fdotin, .fband, .fopenarc, .fsched, .ftick)')",
}

# [where the element is, {property: computed value}] of every visible element. on: the time classes are set.
STYLES_JS = """(on) => {
  for (const [where, name] of [['body', 'idle'], ['.wfresh', 'stale'], ['.lw-card.s-prog', 'lw-long'],
                               ['.fsring', 'flash']])
    for (const e of document.querySelectorAll(where)) e.classList.toggle(name, on);
  document.getAnimations().forEach((a) => a.cancel());
  const GEOMETRY = ['d', 'x', 'y', 'cx', 'cy', 'r', 'rx', 'ry', 'width', 'height', 'transform'];
  // htmx marks what it swaps for a moment (the clock wall, on the minute); that is no difference
  const step = (e) => e.tagName.toLowerCase() + [...e.classList].filter((c) => !c.startsWith('htmx-')).sort().map((c) => '.' + c).join('');
  return [document.body, ...document.body.querySelectorAll('*')].filter((e) => e.getClientRects().length).map((e) => {
    const path = [];
    for (let a = e; a && a !== document.documentElement; a = a.parentElement) path.unshift(step(a));
    const skip = new Set([...e.style, ...GEOMETRY.filter((name) => e.hasAttribute(name))]);
    const style = {};
    const computed = e.computedStyleMap();
    for (const name of computed.keys()) {
      // left out: custom properties (what uses them is compared) and the logical names (inline-size,
      // margin-block-start), which repeat width, margin-top and the rest
      if (name.startsWith('--') || skip.has(name) || /(^|-)(inline|block)(-|$)/.test(name)) continue;
      style[name] = computed.getAll(name).map(String).join(', ');
    }
    return [path.join(' > '), style];
  });
}"""


def read(browser, base: str, path: str, theme: str) -> tuple[dict[str, set], list[str]]:
    """({where: {styles}}, errors) of one wall."""
    route = path.partition("?")[0]
    url = f"{base.rstrip('/')}{path}{'&' if '?' in path else '?'}theme={theme}"
    context = browser.new_context(viewport=SCREEN, reduced_motion="reduce", color_scheme=theme)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"script error: {e}"))
    page.on("console", lambda m: errors.append(f"console error: {m.text}")
            if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
    page.on("response", lambda r: errors.append(f"response {r.status}: {r.url}") if r.status >= 400 else None)
    found: dict[str, set] = {}
    try:
        page.goto(url, timeout=TIMEOUT_MS)
        page.wait_for_function(DRAWN[route], timeout=TIMEOUT_MS)
        page.evaluate("() => document.fonts.ready.then(() => true)")
        page.wait_for_timeout(500)  # the lines and the last layout of the first draw
        for on in (False, True):
            for where, style in page.evaluate(STYLES_JS, on):
                found.setdefault(where, set()).add(tuple(sorted(style.items())))
    except PlaywrightTimeout:
        errors.append(f"the wall drew nothing within {TIMEOUT_MS // 1000} s")
    except Exception as exc:  # noqa: BLE001 - report it and check the other walls
        errors.append(str(exc).splitlines()[0])
    finally:
        context.close()
    return found, errors


def differences(base: dict[str, set], new: dict[str, set]) -> list[str]:
    out = [f"only in base: {where}" for where in sorted(base.keys() - new.keys())]
    out += [f"only in new: {where}" for where in sorted(new.keys() - base.keys())]
    for where in sorted(base.keys() & new.keys()):
        if base[where] == new[where]:
            continue
        # one of the styles that only one side has, to say which properties moved
        old = dict(sorted(base[where] - new[where] or base[where])[0])
        now = dict(sorted(new[where] - base[where] or new[where])[0])
        changed = [f"{k}: {old.get(k)} -> {now.get(k)}" for k in sorted(old.keys() | now.keys())
                   if old.get(k) != now.get(k)]
        out.append(f"{where}: {'; '.join(changed[:3]) or 'one of its styles is gone'}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Compare the wall screens of two running builds.")
    ap.add_argument("base", help="the build before the change, for example http://127.0.0.1:18791")
    ap.add_argument("new", help="the build with the change, for example http://127.0.0.1:18790")
    args = ap.parse_args(argv)
    failed = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for path in PAGES:
            for theme in THEMES:
                (base, base_errors), (new, new_errors) = (read(browser, url, path, theme)
                                                          for url in (args.base, args.new))
                problems = [f"base: {e}" for e in dict.fromkeys(base_errors)]
                problems += [f"new: {e}" for e in dict.fromkeys(new_errors)]
                diff = differences(base, new) if base and new else []
                failed += len(problems) + len(diff)
                print(f"{path} {theme}: {len(base)} and {len(new)} kinds of element, {len(diff)} differences",
                      flush=True)
                for line in problems + diff[:10]:
                    print(f"  {line}")
        browser.close()
    print(f"wall_check: {'FAIL' if failed else 'no difference'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
