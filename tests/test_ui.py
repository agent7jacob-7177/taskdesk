"""Design system: templates, macros, view helpers, tokens, contrast, static-file rules (task 3.1)."""
import hashlib
import re
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from taskdesk import ui
from taskdesk.app import create_app

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "taskdesk"
CSS = PKG / "static" / "css"
JS = PKG / "static" / "js"
VENDOR = PKG / "static" / "vendor"
TEMPLATES = PKG / "templates"

SHELL = {"section": "list", "csrf_token": "tok-123", "grafana_url": "http://192.0.2.9:3000/d/projects", "user": "owner"}

TASK = {"id": 7, "title": "Backup <script>alert(1)</script> & co", "project": "ops", "project_name": "Ops",
        "phase": "1 <b>Setup</b>", "assignee": "alpha", "size": "S", "state": "todo", "status": "queued"}


def render(name: str, **ctx) -> str:
    return ui.templates.get_template(name).render(**ctx)


def macro(name: str):
    return getattr(ui.templates.env.get_template("components/macros.html").module, name)


# ── templates render ─────────────────────────────────────────────────

def test_base_renders_the_shell():
    html = render("base.html", **SHELL)
    assert '<meta name="csrf-token" content="tok-123">' in html
    for href in ("/static/css/tokens.css", "/static/css/base.css", "/static/css/components.css"):
        assert f'href="{href}"' in html
    head = html.split("</head>")[0]
    assert '<script src="/static/js/theme.js"></script>' in head  # not deferred: runs before first paint
    assert "Sortable" not in head  # no drag and drop since task 973
    assert 'href="/static/css/find.css"' in head and '<script src="/static/js/find.js" defer></script>' in head
    for src in ("/static/vendor/htmx.min.js", "/static/js/app.js", "/static/js/find.js"):
        assert f'<script src="{src}" defer></script>' in head
    assert re.search(r'<a class="navlink" href="/tasks" aria-current="page">', html)
    assert not re.search(r'href="/live" aria-current', html)
    assert re.findall(r'<a class="navlink" href="([^"]+)"', html) == [
        "/live", "/finance/planned", "/calendar", "/tasks", "/wiki"] * 2
    assert html.count('<details class="menu navmore">') == 2
    for label in ("Money", "Spend", "Planned", "Efficiency", "System", "Scheduled jobs", "Grafana", "Appearance"):
        assert label in html
    for href in ("/list", "/projects"):  # moved into Tasks switcher in B6
        assert f'<a href="{href}">' not in html
    assert 'href="http://192.0.2.9:3000/d/projects"' in html
    assert 'action="/logout"' in html and '<input type="hidden" name="csrf_token" value="tok-123">' in html
    assert re.search(r'id="toasts"[^>]*aria-live="polite"', html)
    assert '<div id="panel" class="overlay"' in html and '<div id="dialog" class="overlay"></div>' in html
    assert html.count('data-theme-set="auto"') == 2  # sidebar More and phone More
    mbar = re.search(r'<header class="mbar">(.*?)</header>', html, re.S).group(1)
    assert "<h1>" in mbar and "data-theme-set" not in mbar and "/logout" not in mbar
    assert "data-find" in mbar
    sidebar = re.search(r'<aside class="sidebar"[^>]*>(.*?)</aside>', html, re.S).group(1)
    assert "data-find" not in sidebar
    assert re.search(r'id="find"[^>]*hidden', html)
    assert re.search(r'role="dialog"[^>]*aria-modal="true"[^>]*aria-label="Search"', html)


def test_the_text_face_is_preloaded_and_both_fonts_ship_with_their_licence():
    link = ('<link rel="preload" href="/static/fonts/AtkinsonHyperlegibleNext.woff2" '
            'as="font" type="font/woff2" crossorigin>')
    assert link in render("base.html", **SHELL) and link in render("login.html", message="x")
    faces = re.findall(r'url\("?/static/fonts/([\w-]+\.woff2)"?\)', (CSS / "base.css").read_text())
    assert sorted(faces) == ["AtkinsonHyperlegibleMono.woff2", "AtkinsonHyperlegibleNext.woff2"]
    for name in faces + ["OFL.txt"]:
        assert (PKG / "static" / "fonts" / name).is_file(), name


def test_base_without_user_or_grafana_has_no_logout_or_link():
    html = render("base.html", section="board", csrf_token="", grafana_url=None, user=None)
    assert 'action="/logout"' not in html
    assert "Grafana" not in html
    open_lan = render("base.html", **{**SHELL, "open_lan": True})
    assert 'action="/logout"' not in open_lan


def test_nav_items_and_section_mapping():
    assert [i["label"] for i in ui.NAV_ITEMS] == ["Live", "Planned", "Calendar", "Tasks", "Wiki", "More"]
    assert [i["href"] for i in ui.NAV_ITEMS] == ["/live", "/finance/planned", "/calendar", "/tasks", "/wiki", None]
    expected = {
        "graph": "live", "planned": "planned", "calendar": "calendar",
        "tasks": "tasks", "board": "tasks", "list": "tasks", "projects": "tasks",
        "wiki": "wiki", "finance": "more", "scheduled": "more", None: None, "other": None,
    }
    for sec, key in expected.items():
        assert ui.nav_key(sec) == key
    for sec in ("finance", "scheduled"):
        html = render("base.html", **{**SHELL, "section": sec})
        assert re.search(r'<summary class="navlink" aria-current="page">.*?<span>More</span>', html, re.S)
    planned_html = render("base.html", **{**SHELL, "section": "planned"})
    assert re.search(r'<a class="navlink" href="/finance/planned" aria-current="page">', planned_html)
    assert not re.search(r'<summary class="navlink" aria-current="page">', planned_html)


def test_base_tasks_badge_and_screen_reader_text():
    html = render("base.html", **{**SHELL, "needs_count": 7})
    assert html.count('<b class="nbadge" aria-hidden="true">7</b>') == 2
    assert html.count('<span class="sr-only">, 7 need you</span>') == 2
    one = render("base.html", **{**SHELL, "needs_count": 1})
    assert one.count('<span class="sr-only">, 1 needs you</span>') == 2
    zero = render("base.html", **{**SHELL, "needs_count": 0})
    assert "nbadge" not in zero


def test_styleguide_renders_every_macro():
    html = render("styleguide.html", **SHELL)
    for marker in ('class="state s-needs"', 'class="state s-prob"', 'class="proj" data-pc=', 'class="sz"', 'class="av"',
                   'class="card s-', 'class="btn primary"', 'class="btn good"', 'class="btn danger"', 'class="chip',
                   'role="dialog"', 'class="fld', 'class="seg"', 'class="tog"', 'class="tabsbar"', 'class="tbl"',
                   'class="empty"', 'class="skel', 'class="toast', 'class="panel"', 'class="md"'):
        assert marker in html, marker
    assert "<script>alert" not in html


def test_task_card_escapes_the_title_and_phase():
    html = str(macro("task_card")(TASK))
    assert "<script>" not in html and "<b>Setup" not in html
    assert "Backup &lt;script&gt;alert(1)&lt;/script&gt; &amp; co" in html
    assert 'href="/task/7"' in html
    assert f'data-pc="{ui.project_colour("ops")}"' in html


def test_task_card_marks_locked_waiting_and_problem_rows():
    locked = str(macro("task_card")({**TASK, "status": "running", "worker": "beta", "state": "in progress"}))
    assert 'data-locked="1"' in locked and "running on beta" in locked
    waiting = str(macro("task_card")({**TASK, "state": "waiting", "status": "hold", "waiting_on": [3, 4]}))
    assert "waits on #3, #4" in waiting
    problem = str(macro("task_card")({**TASK, "state": "problem", "status": "failed", "attempt": 2, "max_attempts": 2}))
    assert "card s-prob" in problem and "attempt 2 of 2" in problem


def test_task_card_attrs_are_escaped():
    html = str(macro("task_card")(TASK, attrs={"hx-get": '/task/7"><script>'}))
    assert 'hx-get="/task/7&#34;&gt;&lt;script&gt;"' in html


def test_ext_link_only_links_http_urls():
    ext_link = macro("ext_link")
    assert '<a href="https://example.invalid/x"' in str(ext_link("https://example.invalid/x"))
    assert "<a " not in str(ext_link("javascript:alert(1)"))


def test_tasks_views_macro_marks_current_view_and_shows_needs_count():
    html = str(macro("tasks_views")("tasks", 7))
    assert '<nav class="tviews" aria-label="Tasks view">' in html
    assert '<a href="/tasks" aria-current="page">' in html
    assert '<b class="tv-n">7</b>' in html
    for href in ("/board", "/list", "/projects"):
        assert f'<a href="{href}">' in html


# ── helpers ──────────────────────────────────────────────────────────

def test_render_markdown_drops_raw_html_and_keeps_lists_and_code():
    out = ui.render_markdown("<script>alert(1)</script>\n\n- one\n- two\n\nrun `ls -l`\n\n<img src=x onerror=y>")
    assert "<script>" not in out and "<img" not in out
    assert "&lt;script&gt;" in out
    assert "<ul>" in out and "<li>one</li>" in out
    assert "<code>ls -l</code>" in out
    assert hasattr(out, "__html__")  # Markup: Jinja inserts it as is
    assert "<a" not in ui.render_markdown("see https://example.invalid")  # linkify off
    assert 'href="javascript' not in ui.render_markdown("[x](javascript:alert(1))")


def test_safe_url():
    assert ui.safe_url("https://github.com/o/r/pull/1") == "https://github.com/o/r/pull/1"
    assert ui.safe_url("http://192.0.2.1:3000/d") == "http://192.0.2.1:3000/d"
    for bad in ("javascript:alert(1)", "JavaScript:alert(1)", " javascript:alert(1)", "data:text/html,x",
                "//evil.example", "ftp://x", "", None, "https://a b"):
        assert ui.safe_url(bad) is None, bad


def test_project_colour_is_stable_and_in_range():
    keys = ["books", "mon-ha", "ops", "sports-fan", "tech-updates", "wotw", "taskdesk", "", None]
    for key in keys:
        assert 0 <= ui.project_colour(key) < 8
        assert ui.project_colour(key) == ui.project_colour(key)
    # fixed values: the index must not depend on Python's per-process hash seed
    assert [ui.project_colour(k) for k in ("books", "taskdesk", "ops")] == [2, 3, 7]
    assert len({ui.project_colour(f"p{i}") for i in range(200)}) == 8


def test_initials_and_state_class():
    assert ui.initials("owner") == "O"
    assert [ui.initials(a) for a in ("beta", "alpha", "gamma", "alpha-main")] == ["B", "A", "G", "AM"]
    assert [ui.initials(a) for a in ("node7", "node07", "node007")] == ["7", "07", "007"]
    assert ui.initials("Claude Code") == "CC"
    assert ui.initials("") == "?" and ui.initials(None) == "?"
    expected = {"needs owner": "needs", "todo": "todo", "in progress": "prog", "waiting": "hold",
                "problem": "prob", "done": "done", "cancelled": "cancelled", "prog": "prog"}
    for state, cls in expected.items():
        assert ui.state_class(state) == cls
    assert ui.state_label("needs owner") == "Needs you"


def test_templates_autoescape_and_register_helpers():
    env = ui.templates.env
    assert env.from_string("{{ x }}").render(x="<i>") == "&lt;i&gt;"
    for name in ("project_colour", "initials", "state_class", "safe_url", "render_markdown"):
        assert name in env.globals
    assert "markdown" in env.filters


def test_page_context_through_the_app(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_GRAFANA_URL", "http://192.0.2.9:3000/d/x")
    app = create_app()

    @app.get("/_ctx")
    def ctx(request: Request):
        c = ui.page_context(request, "projects")
        return {k: c[k] for k in ("section", "csrf_token", "grafana_url", "user")}

    with TestClient(app) as client:
        data = client.get("/_ctx").json()
    assert data == {"section": "projects", "csrf_token": "", "grafana_url": "http://192.0.2.9:3000/d/x", "user": None}


class _S:
    def __init__(self, url, fallback):
        self.grafana_url, self.grafana_fallback_url = url, fallback


def test_grafana_link_falls_back_while_primary_is_down(monkeypatch):
    probed = []

    def fake_up(url, timeout=1.0):
        probed.append(url)
        return up

    monkeypatch.setattr(ui, "_grafana_up", fake_up)
    s = _S("http://localhost:3000/d/projects", "http://standby.local:3000/d/projects")
    up = True
    assert ui.grafana_link(s) == "http://localhost:3000/d/projects"
    up = False
    assert ui.grafana_link(s) == "http://standby.local:3000/d/projects"
    assert probed == ["http://localhost:3000/d/projects"] * 2
    # No (or an unsafe, or the same) fallback: primary, unprobed.
    probed.clear()
    for fb in ("", "javascript:alert(1)", s.grafana_url):
        assert ui.grafana_link(_S(s.grafana_url, fb)) == s.grafana_url
    assert probed == []


def test_grafana_up_probes_health_and_caches(monkeypatch):
    calls = []

    class _Resp:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_open(url, timeout):
        calls.append(url)
        if "down" in url:
            raise OSError("refused")
        return _Resp()

    monkeypatch.setattr(ui.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(ui, "_grafana_up_cache", {})
    assert ui._grafana_up("http://up.local:3000/d/x") is True
    assert ui._grafana_up("http://up.local:3000/d/other") is True   # same origin: cached
    assert ui._grafana_up("http://down.local:3000/d/x") is False
    assert calls == ["http://up.local:3000/api/health", "http://down.local:3000/api/health"]


# ── login and placeholder ────────────────────────────────────────────

def test_login_page_keeps_the_form(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    with TestClient(create_app()) as client:
        html = client.get("/login").text
        wrong = client.post("/login", data={"password": "x"}).text
    assert re.search(r'<form method="post" action="/login">', html)
    assert re.search(r'<input [^>]*type="password"[^>]*name="password"', html)
    assert '<p class="error">' in wrong and "set_password.py" in wrong
    assert "/static/js/theme.js" in html and "/static/css/tokens.css" in html
    assert 'class="sidebar"' not in html


def test_placeholder_home_uses_the_shell():
    html = render("placeholder.html", about="Task Desk <app>", routers=["taskdesk.auth"])
    assert "/static/css/tokens.css" in html and 'class="sidebar"' in html
    assert "Task Desk &lt;app&gt;" in html and "Screens installed: 1." in html


# ── CSS tokens ───────────────────────────────────────────────────────

def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _decls(body: str) -> dict[str, str]:
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"(--[\w-]+)\s*:\s*([^;]+);", body)}


def token_blocks() -> dict[str, dict[str, str]]:
    text = _strip_comments((CSS / "tokens.css").read_text())
    media = re.search(r'@media\s*\(prefers-color-scheme:\s*light\)\s*\{'
                      r'\s*:root:not\(\[data-theme="dark"\]\)\s*\{([^}]*)\}', text)
    assert media, "light tokens for Auto must sit in @media (prefers-color-scheme: light) :root:not([data-theme=dark])"
    attr = re.search(r':root\[data-theme="light"\]\s*\{([^}]*)\}', text)
    assert attr, 'light tokens must sit under :root[data-theme="light"]'
    no_media = text[:media.start()] + text[media.end():]
    root = {}
    for body in re.findall(r"(?<![\w\]\)]):root\s*\{([^}]*)\}", no_media):
        root.update(_decls(body))
    return {"root": root, "light": _decls(attr.group(1)), "light_auto": _decls(media.group(1))}


def used_vars() -> set[str]:
    names = set()
    for f in ("base.css", "components.css", "find.css", "tasks.css"):
        names |= set(re.findall(r"var\(\s*(--[\w-]+)", _strip_comments((CSS / f).read_text())))
    return names


def test_every_var_used_is_defined_in_tokens_for_both_themes():
    blocks = token_blocks()
    used = used_vars()
    assert len(used) > 30
    dark = blocks["root"]
    light = {**blocks["root"], **blocks["light"]}
    for theme in (dark, light):
        assert used <= set(theme), sorted(used - set(theme))


def test_light_tokens_cover_every_theme_colour_and_auto_matches_light():
    blocks = token_blocks()
    assert blocks["light"] == blocks["light_auto"]
    themed = {k for k, v in blocks["root"].items() if re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", v)
              and not k.startswith(("--pcs-", "--g-", "--logo", "--on-acc"))}  # chart fills are one set
    assert themed == set(blocks["light"]), sorted(themed ^ set(blocks["light"]))
    for state in ("needs", "todo", "prog", "hold", "prob", "done"):
        assert f"--{state}" in blocks["light"]
    for i in range(8):
        assert f"--pc-{i}" in blocks["light"] and f"--pcs-{i}" in blocks["root"]
        assert re.search(rf'\[data-pc="{i}"\]\s*\{{[^}}]*--pc:\s*var\(--pc-{i}\)', (CSS / "tokens.css").read_text())
        assert f"--g-{i}" in blocks["root"]
        assert re.search(rf'\[data-pc="{i}"\]\s*\{{[^}}]*--g:\s*var\(--g-{i}\)', (CSS / "tokens.css").read_text())


def test_no_hex_colours_outside_tokens():
    for f in ("base.css", "components.css", "find.css", "tasks.css"):
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", _strip_comments((CSS / f).read_text())), f


# ── contrast (WCAG 2.x), the pairs listed in docs/DESIGN_SYSTEM.md ──

def _rgb(hexa: str) -> tuple[float, ...]:
    h = hexa.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _lum(c) -> float:
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _mix(c, pct, base):
    return tuple(c[i] * pct + base[i] * (1 - pct) for i in range(3))


# (text token, background token, tint) - tint (token, share) means color-mix(in srgb, tint share, background)
CONTRAST_PAIRS = (
    [(fg, bg, None) for fg in ("--tx", "--mut") for bg in ("--bg", "--surf", "--surf2", "--surf3")]
    + [("--acc", "--surf", None), ("--acc", "--bg", None), ("--acc", "--surf", ("--acc", .16)),
       ("--on-acc", "--acc-bg", None), ("--on-acc", "--acc-bg2", None), ("--bg", "--tx", None)]
    + [(f"--{s}", "--surf", (f"--{s}", .14)) for s in ("needs", "todo", "prog", "hold", "prob", "done")]
    + [(f"--{s}", "--surf", (f"--{s}", .15)) for s in ("needs", "todo", "prog", "prob", "done")]
    + [("--tx", "--surf", ("--hold", .30)), ("--prob", "--surf", ("--prob", .12)),
       ("--prog", "--surf", ("--prog", .12)), ("--done", "--surf", ("--done", .09)), ("--done", "--surf", None),
       ("--prob", "--surf", None), ("--prob", "--bg", None), ("--needs", "--surf", None), ("--needs", "--surf2", None)]
    + [(f"--pc-{i}", "--surf", (f"--pc-{i}", .13)) for i in range(8)]
    + [("--on-acc", f"--pcs-{i}", None) for i in range(8)]
    # a state colour as text on a raised chip (confidence, links) and on the hover tint of the good button
    + [(f"--{s}", "--surf3", None) for s in ("needs", "todo", "prog", "hold", "prob", "done")]
    + [("--done", "--surf", ("--done", .16))]
    # the light of work: running task cards and Live boxes, a radial tint under their text
    + [(fg, "--surf", (f"--{s}", .17)) for s in ("needs", "todo", "prog") for fg in ("--tx", "--mut", f"--{s}")]
    # a Live card: its id in the state colour on 11 % of that colour
    + [(fg, "--surf2", (f"--{s}", .11)) for s in ("needs", "todo", "prog", "hold", "prob", "done")
       for fg in ("--tx", "--mut", f"--{s}")]
    # a task that waits for an answer, and its hover
    + [(fg, "--surf", ("--needs", p)) for p in (.09, .12) for fg in ("--tx", "--mut", "--needs")]
)


def contrast_table() -> list[tuple[str, str, str, float]]:
    blocks = token_blocks()
    rows = []
    for theme, tokens in (("dark", blocks["root"]), ("light", blocks["root"] | blocks["light"])):
        for fg, bg, tint in CONTRAST_PAIRS:
            back = _rgb(tokens[bg])
            label = bg
            if tint:
                back = _mix(_rgb(tokens[tint[0]]), tint[1], back)
                label = f"{tint[0]} {round(tint[1] * 100)}% on {bg}"
            rows.append((theme, fg, label, contrast(_rgb(tokens[fg]), back)))
    return rows


def test_text_colours_have_at_least_4_5_contrast_in_both_themes():
    failing = [r for r in contrast_table() if r[3] < 4.5]
    assert not failing, failing


# ── static-file rules ────────────────────────────────────────────────

def _own_files():
    for folder in (CSS, JS, TEMPLATES):
        yield from (p for p in folder.rglob("*") if p.is_file())


def test_no_internet_urls_in_css_js_or_templates():
    files = list(_own_files())
    assert any(p.name == "base.html" for p in files)
    for path in files:
        assert not re.search(r"https?://", path.read_text(encoding="utf-8")), path


def test_own_js_has_no_eval_or_inner_html():
    for path in JS.glob("*.js"):
        text = path.read_text()
        assert not re.search(r"\beval\s*\(|innerHTML|outerHTML|insertAdjacentHTML|new Function", text), path


def test_app_js_wires_csrf_toast_and_theme():
    text = (JS / "app.js").read_text()
    assert "htmx:configRequest" in text and '"X-CSRF-Token"' in text and 'meta[name="csrf-token"]' in text
    assert re.search(r"409,\s*422,\s*423", text) and ".textContent = text" in text
    assert '"taskdesk-theme"' in text and "aria-pressed" in text
    assert "details.menu[open]" in text and "Escape" in text and "m.contains(ev.target)" in text
    assert "data-search" not in text
    theme = (JS / "theme.js").read_text()
    assert '"taskdesk-theme"' in theme and 'removeAttribute("data-theme")' in theme


def test_no_inline_scripts_in_rendered_pages():
    pages = [render("styleguide.html", **SHELL), render("login.html", message="x"),
             render("placeholder.html", about="a", routers=[], **SHELL)]
    for html in pages:
        tags = re.findall(r"<script\b[^>]*>", html)
        assert tags
        for tag in tags:
            assert "src=" in tag, tag


def test_reduced_motion_turns_animation_off():
    text = (CSS / "base.css").read_text()
    block = text[text.index("prefers-reduced-motion: reduce"):]
    assert "animation: none" in block and "transition: none" in block


@pytest.mark.parametrize("name", ["htmx.min.js", "mermaid.min.js"])
def test_vendored_files_match_the_recorded_sha256(name):
    doc = (ROOT / "docs" / "DESIGN_SYSTEM.md").read_text()
    digest = hashlib.sha256((VENDOR / name).read_bytes()).hexdigest()
    assert f"`{name}`" in doc and digest in doc
    assert (VENDOR / f"{name.split('.')[0]}-LICENSE").exists()


def test_known_projects_get_distinct_colours():
    keys = ["books", "mon-ha", "ops", "sports-fan", "taskdesk", "tech-updates", "wotw"]
    try:
        ui.set_project_order(keys)
        assert [ui.project_colour(k) for k in keys] == list(range(7))
        assert 0 <= ui.project_colour("someone-else") < 8
    finally:
        ui.set_project_order([])


def test_short_name_drops_a_bracketed_note_and_the_pill_keeps_the_full_name_as_title():
    assert ui.short_name("Task Desk (task management UI)") == "Task Desk"
    assert ui.short_name("Ops and tooling") == "Ops and tooling"
    assert ui.short_name("(odd)") == "(odd)" and ui.short_name(None) == ""
    html = str(macro("project_pill")("taskdesk", "Task Desk (task management UI)"))
    assert ">Task Desk</span>" in html and 'title="Task Desk (task management UI)"' in html
