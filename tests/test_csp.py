"""App-wide Content-Security-Policy (task 997) and the static rules that keep it enforceable."""
import asyncio
import hashlib
import re
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from taskdesk import deps, ui
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.csp import CSP, CSPMiddleware
from taskdesk.db import Database
from taskdesk.views.attachments import CSP as FILE_CSP

ROOT = Path(__file__).resolve().parent.parent / "taskdesk"
PLAN_CSP = ("default-src 'self'; img-src 'self'; media-src 'self'; object-src 'none'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'; style-src 'self' 'unsafe-inline'")


def test_policy_is_the_one_in_the_plan():
    assert CSP == PLAN_CSP


@pytest.fixture
def app(db, schema, test_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TASKDESK_ATTACH_DIR", str(tmp_path / "store"))
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "Home.md").write_text("# Home\n")
    monkeypatch.setenv("TASKDESK_WIKI_DIR", str(wiki))
    application = create_app()
    application.state.db = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    application.dependency_overrides[deps.require_login] = lambda: "owner"

    @application.get("/_styleguide")  # the styleguide has no route of its own; same shell the tests render it with
    def styleguide(request: Request):
        return ui.templates.TemplateResponse(request, "styleguide.html", ui.page_context(request, None))

    yield application
    application.state.db.close()


def cps(response):
    return [v for k, v in response.headers.multi_items() if k.lower() == "content-security-policy"]


def test_every_page_sends_the_header_exactly_once(app):
    db = app.state.db
    task = db.create({"title": "csp check", "assignee": "owner"})
    pages = [("/board", {}), ("/board/columns", {}), ("/tasks", {}), (f"/tasks/{task}", {}),
             ("/list", {}), (f"/task/{task}", {}),
             (f"/task/{task}", {"HX-Request": "true"}), ("/projects", {}), (f"/notes/task/{task}", {}),
             ("/wiki", {}), ("/graph/now", {}), ("/graph/clock", {}),
             ("/graph/clock/wall", {}), ("/login", {}), ("/_styleguide", {}), ("/healthz", {})]
    with TestClient(app) as client:
        for path, headers in pages:
            response = client.get(path, headers=headers)
            assert response.status_code == 200, (path, response.status_code)
            assert cps(response) == [CSP], path


def test_error_and_redirect_responses_have_it_too(app):
    with TestClient(app, follow_redirects=False) as client:
        missing = client.get("/no-such-page")
        assert missing.status_code == 404 and cps(missing) == [CSP]
        app.dependency_overrides.clear()
        guarded = client.get("/board")
        assert guarded.status_code in (303, 401) and cps(guarded) == [CSP]


def test_a_response_with_its_own_policy_keeps_it(app):
    mine = "default-src 'none'; sandbox"

    @app.get("/_own")
    def own():
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse("x", headers={"Content-Security-Policy": mine})

    with TestClient(app) as client:
        assert cps(client.get("/_own")) == [mine]


def test_attachment_response_keeps_its_sandbox_policy(app, db, tmp_path):
    task = app.state.db.create({"title": "has a file", "assignee": "owner"})
    data = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    sha = hashlib.sha256(data).hexdigest()
    (tmp_path / "store" / sha[:2]).mkdir(parents=True)
    (tmp_path / "store" / sha[:2] / sha).write_bytes(data)
    aid = db.execute("SELECT task_attach('alpha', %s, 'file', 'T', 'shot.png', 'image/png', %s, %s) AS id",
                     (task, len(data), sha)).fetchone()["id"]
    with TestClient(app) as client:
        response = client.get(f"/attachment/{aid}")
        assert response.status_code == 200 and response.content == data
        assert cps(response) == [FILE_CSP] and FILE_CSP != CSP
        ranged = client.get(f"/attachment/{aid}", headers={"Range": "bytes=0-7"})
        assert ranged.status_code == 206 and ranged.content == data[:8] and cps(ranged) == [FILE_CSP]


def test_middleware_is_pure_asgi_and_passes_streams_and_other_scopes_through():
    sent = []

    async def downstream(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"a", "more_body": True})
        await send({"type": "http.response.body", "body": b"b", "more_body": False})

    async def send(message):
        sent.append(message)

    asyncio.run(CSPMiddleware(downstream)({"type": "http"}, None, send))
    assert sent[0]["headers"] == [(b"content-type", b"text/plain"), (b"content-security-policy", CSP.encode())]
    assert [m.get("body") for m in sent[1:]] == [b"a", b"b"] and sent[1]["more_body"] is True
    seen = []

    async def lifespan_app(scope, receive, send):
        seen.append(scope["type"])

    asyncio.run(CSPMiddleware(lifespan_app)({"type": "lifespan"}, None, send))
    assert seen == ["lifespan"]


# -- static rules: nothing in templates or our own JS needs 'unsafe-inline' / 'unsafe-eval' for scripts ----------

def _files(sub, suffixes):
    base = ROOT / sub
    return [p for p in sorted(base.rglob("*")) if p.is_file() and p.suffix in suffixes and "vendor" not in p.parts]


INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc\s*=)", re.I)
HANDLER = re.compile(r"""<[a-z][^>]*\s(on[a-z]+)\s*=""", re.I)
HX_ON = re.compile(r"\bhx-on\b|\bhx-on[:-]", re.I)
JS_URL = re.compile(r"""javascript\s*:""", re.I)
HX_EVAL = re.compile(r"""hx-vals\s*=\s*["']\s*(js:|javascript:)|hx-trigger\s*=\s*"[^"]*\[""", re.I)


def test_templates_and_js_have_no_inline_script_handlers_or_javascript_urls():
    problems = []
    for path in _files("templates", {".html"}):
        text = path.read_text()
        # The styleguide shows escaping-test strings and an unsafe-link sample: they are data, rendered inert.
        if path.name == "styleguide.html":
            text = re.sub(r"<script>[^<]*</script>", "", text)
            text = text.replace('ext_link("javascript:alert(1)")', "")
        # The clock wall shrink script (task 2853) is the only allowed inline script;
        # it uses document.fonts.ready and sets inline style, which is safe with the CSP.
        if path.name == "clock_wall.html":
            text = re.sub(r"<script>.*?</script>", "", text, flags=re.S)
        for name, rx in (("inline <script>", INLINE_SCRIPT), ("on*= attribute", HANDLER), ("hx-on", HX_ON),
                         ("javascript: URL", JS_URL), ("eval-needing htmx", HX_EVAL)):
            if rx.search(text):
                problems.append(f"{path.relative_to(ROOT)}: {name}")
    for path in _files("static/js", {".js"}):
        text = path.read_text()
        for name, rx in (("javascript: URL", JS_URL),):
            if rx.search(text):
                problems.append(f"{path.relative_to(ROOT)}: {name}")
        if re.search(r"\beval\s*\(|new\s+Function\s*\(", text):
            problems.append(f"{path.relative_to(ROOT)}: eval")
    assert problems == []


def test_static_check_would_catch_each_violation():
    assert INLINE_SCRIPT.search("<script>x()</script>") and not INLINE_SCRIPT.search('<script src="/a.js"></script>')
    assert HANDLER.search('<a href="#" onclick="x()">') and HANDLER.search("<img onerror=x>")
    assert not HANDLER.search('<a data-one="1" href="/on">')
    assert HX_ON.search('<div hx-on:click="x()">') and HX_ON.search('<div hx-on="click: x()">')
    assert JS_URL.search('<a href="javascript:x()">')
    assert HX_EVAL.search("""<div hx-vals='js:{a: 1}'>""") and HX_EVAL.search('<i hx-trigger="click[ok()]">')
    assert not HX_EVAL.search('<i hx-trigger="load, every 10s, task-changed from:body">')


def test_htmx_eval_is_switched_off_where_htmx_is_loaded():
    app_js = (ROOT / "static/js/app.js").read_text()
    wall_js = (ROOT / "static/js/wall.js").read_text()
    for text in (app_js, wall_js):
        assert "htmx.config.allowEval = false" in text
    for tpl, js in (("base.html", "app.js"), ("graph/clock_wall.html", "wall.js")):
        html = (ROOT / "templates" / tpl).read_text()
        assert "htmx.min.js" in html and js in html
