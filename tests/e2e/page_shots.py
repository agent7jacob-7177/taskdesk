#!/usr/bin/env python3
"""Full-page pictures of Task Desk pages at three sizes, dark and light, with the checks a picture can miss
(task 2703; tests/e2e/README.md).

    uv run --with playwright python tests/e2e/page_shots.py BASE OUTDIR PATH...

Writes OUTDIR/<page>_<width>x<height>_<theme>.png. Prints and exits 1 on sideways overflow, a script error (a CSP
refusal included), a response of 400 or more, and text cut off with neither an ellipsis nor a title.
"""
import argparse
import re
import sys
import urllib.parse
from pathlib import Path

SIZES = ((1470, 923), (820, 1180), (390, 844))
THEMES = ("dark", "light")
TZ_NAME = "America/New_York"  # as scripts/site_shots.py: the preview's days are Eastern
TIMEOUT_MS = 20_000
QUIET_MS = 5_000  # how long to wait for the network to rest; a page that polls often may never
SETTLE_MS = 800  # pages ease in under 0.7 s (docs/PAGES.md "The look")

# How far the page is wider than the window, and what sticks out.
OVERFLOW_JS = """(width) => {
  const wide = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - width;
  if (wide <= 0) return null;
  const scrolls = (e) => {
    for (let a = e.parentElement; a && a !== document.body; a = a.parentElement)
      if (getComputedStyle(a).overflowX !== 'visible') return true;
    return false;
  };
  const out = [...document.body.querySelectorAll('*')]
    .filter((e) => e.getBoundingClientRect().right > width + 1 && !scrolls(e))
    .slice(0, 3).map((e) => e.tagName.toLowerCase() + (e.getAttribute('class') ? '.' + e.getAttribute('class')
      .trim().split(/\\s+/).join('.') : ''));
  return {wide, out};
}"""

# Text that an ancestor with overflow hidden or clip cuts off, with no ellipsis and no title to say what is missing.
# A box that scrolls cuts nothing: the reader can get there. A box of 1 px is for screen readers only.
CUT_JS = """() => {
  const found = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const clips = (v) => v === 'hidden' || v === 'clip';
  const scrolls = (v) => v === 'auto' || v === 'scroll';
  const titled = (el, box, text) => {
    const t = el.closest('[title]');
    if (t && (box.contains(t) || t.title.includes(text))) return true;
    for (let e = el; e instanceof SVGElement; e = e.parentElement)
      if (e.querySelector(':scope > title')) return true;
    return false;
  };
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = node.textContent.trim();
    const el = node.parentElement;
    if (!text || el.closest('script, style, noscript, title, select, textarea')) continue;
    if (!el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const rects = [...range.getClientRects()].filter((r) => r.width > 0 && r.height > 0);
    if (!rects.length) continue;
    let checkX = true, checkY = true, clamped = false, escape = '';
    for (let a = el; a && a !== document.body && a !== document.documentElement; a = a.parentElement) {
      const s = getComputedStyle(a);
      clamped = clamped || (s.webkitLineClamp !== 'none' && s.webkitLineClamp !== '');
      // an absolute or fixed box is not clipped by the ancestors it is taken out of
      const holds = s.transform !== 'none' || (escape === 'absolute' && s.position !== 'static');
      if (a !== el && escape && !holds) continue;
      escape = s.position === 'absolute' || s.position === 'fixed' ? s.position : '';
      const r = a.getBoundingClientRect();
      const box = {left: r.left + a.clientLeft, top: r.top + a.clientTop};
      const svg = a instanceof SVGElement;
      box.right = svg ? r.right : box.left + a.clientWidth;
      box.bottom = svg ? r.bottom : box.top + a.clientHeight;
      const x = checkX && clips(s.overflowX), y = checkY && clips(s.overflowY);
      if ((x || y) && (svg || s.display !== 'inline')) {  // an <svg> clips even as an inline box
        if (box.right - box.left <= 1 || box.bottom - box.top <= 1) break;
        // cut text starts inside the box; text wholly outside it is a hidden part, not a cut one
        const seen = rects.some((t) => t.left < box.right && t.right > box.left && t.top < box.bottom - 2
          && t.bottom > box.top + 2);
        const overX = x && rects.some((t) => t.left < box.left - 1 || t.right > box.right + 1);
        const overY = y && rects.some((t) => {
          const slack = Math.max(2, t.height * 0.2);  // a tight line height cuts no letters
          return t.top < box.top - slack || t.bottom > box.bottom + slack;
        });
        // in a box narrower than two letters the "…" itself cannot show
        const ellipsis = s.textOverflow !== 'clip' && box.right - box.left >= 2 * parseFloat(s.fontSize);
        if (seen && ((overX && !ellipsis && !clamped) || (overY && !clamped)) && !titled(el, a, text)) {
          const cls = (el.getAttribute('class') || '').trim().split(/\\s+/).filter(Boolean).join('.');
          found.add(el.tagName.toLowerCase() + (cls ? '.' + cls : '') + ' "' + text.slice(0, 60) + '"');
          break;
        }
        if (overX && ellipsis) checkX = false;  // shown as "…": the boxes outside see the shortened line
      }
      if (scrolls(s.overflowX)) checkX = false;
      if (scrolls(s.overflowY)) checkY = false;
    }
  }
  return [...found];
}"""


def slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", path).strip("-") or "home"


def address(base: str, path: str, theme: str) -> str:
    """The page's address. A wall page takes its theme from the address: it has no saved setting."""
    url = base.rstrip("/") + "/" + path.lstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.path.endswith("/wall"):
        url += ("&" if parts.query else "?") + f"theme={theme}"
    return url


def settle(page, timeout_error) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=QUIET_MS)
    except timeout_error:
        pass
    page.wait_for_function("() => !document.querySelector('.htmx-request, .htmx-swapping, .htmx-settling')")
    page.evaluate("() => document.fonts.ready.then(() => true)")
    page.wait_for_timeout(SETTLE_MS)


def take(context, url: str, width: int, height: int, target: Path, timeout_error) -> list[str]:
    """One picture; returns what is wrong with the page."""
    page = context.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda e: problems.append(f"script error: {e}"))
    page.on("console", lambda m: problems.append(f"console error: {m.text}")
            if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
    page.on("response", lambda r: problems.append(f"response {r.status}: {r.url}") if r.status >= 400 else None)
    page.on("requestfailed", lambda r: problems.append(f"request failed: {r.url} {r.failure}")
            if "ERR_ABORTED" not in (r.failure or "") else None)
    try:
        page.goto(url, wait_until="load")
        settle(page, timeout_error)
        over = page.evaluate(OVERFLOW_JS, width)
        if over:
            problems.append(f"sideways overflow of {over['wide']} px: {', '.join(over['out']) or 'the page'}")
        problems += [f"text cut off: {text}" for text in page.evaluate(CUT_JS)[:10]]
        # a taller window, not Playwright's full_page: a 100vh sidebar would stop halfway down
        full = page.evaluate("document.documentElement.scrollHeight")
        if full > height:
            page.set_viewport_size({"width": width, "height": full})
            page.wait_for_timeout(SETTLE_MS)
        page.screenshot(path=str(target), animations="disabled", caret="hide")
    except Exception as exc:  # noqa: BLE001 - a page that cannot be taken is a problem; the others still count
        problems.append(f"no picture: {str(exc).splitlines()[0]}")
    finally:
        page.close()
    return list(dict.fromkeys(problems))


def run(base: str, out: Path, paths: list[str]) -> int:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    out.mkdir(parents=True, exist_ok=True)
    taken = failed = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, height in SIZES:
            for theme in THEMES:
                phone = width < 500
                context = browser.new_context(
                    viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone, color_scheme=theme,
                    reduced_motion="reduce", locale="en-US", timezone_id=TZ_NAME)
                context.set_default_timeout(TIMEOUT_MS)
                # the app's own theme setting (static/js/theme.js)
                context.add_init_script(f"window.localStorage.setItem('taskdesk-theme', '{theme}')")
                for path in paths:
                    target = out / f"{slug(path)}_{width}x{height}_{theme}.png"
                    target.unlink(missing_ok=True)  # a failed run must not leave an older picture behind
                    problems = take(context, address(base, path, theme), width, height, target, PlaywrightTimeout)
                    taken += target.exists()
                    failed += len(problems)
                    for problem in problems:
                        print(f"{path} {width}x{height} {theme}: {problem}", flush=True)
                context.close()
        browser.close()
    print(f"page_shots: {taken} pictures in {out}, {failed} problems")
    return 1 if failed else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Full-page pictures at three sizes, dark and light, with checks.")
    ap.add_argument("base", help="for example http://127.0.0.1:18790")
    ap.add_argument("out", type=Path)
    ap.add_argument("paths", nargs="+", metavar="PATH", help="for example /live /board")
    args = ap.parse_args(argv)
    return run(args.base, args.out, args.paths)


if __name__ == "__main__":
    sys.exit(main())
