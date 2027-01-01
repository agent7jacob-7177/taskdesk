"""The Wiki section (task 841), against a made-up wiki in tmp_path and a fake QMD server. No database."""
import json
import os
import re
import subprocess
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from taskdesk import auth, deps, qmd
from taskdesk.app import create_app
from taskdesk.registry import Registry
from taskdesk.views import wiki as view

CSS = Path(__file__).parent.parent / "taskdesk" / "static" / "css" / "wiki.css"
OUTSIDE = "text-from-outside-the-wiki"

GUIDE = """# 📊 METADATA BLOCK
Goal: explain things
Status: Active
Priority: High
Keywords: alpha, <b>beta</b>
Updated: 2026-11-27

---

# The Guide

Needle in the haystack. <script>alert(1)</script>

## Set up & run

[other](./other.md#part-two) [up](../index.md) [archive](../_Archive/old.md) [dir](../notes)
[pic](img/pic.png) [paper](../_Archive/paper%20one.pdf) [script](run.sh) [out](../../secret.md)
[web](https://example.com/x.md) [here](#set-up--run) bare https://example.org/page and README.md
![diagram](img/pic.png) ![remote](https://example.com/t.png)

| a | b |
|---|---|
| ~~1~~ | 2 |

```sh
echo <hi>
```

## Set up & run

## Main
"""


@pytest.fixture
def root(tmp_path):
    base = tmp_path / "wiki"
    files = {
        "index.md": "# Wiki Index\n\n- [guide](guides/guide.md)\n",
        "guides/README.md": "# Guides readme\n\nAbout the guides.\n",
        "guides/guide.md": GUIDE,
        "guides/other.md": "```\n# not a title\n```\n# Other page\n\nneedle again\n",
        "guides/untitled.md": "no heading here\n",
        "guides/run.sh": "echo needle\n",
        "notes/a.md": "# A\n",
        "_Archive/old.md": "# Old page\n\nneedle in the archive\n",
        "00_Raw_Sources/raw.md": "# Raw\n\nneedle raw\n",
        "scripts/tool.md": "# Tool\n\nneedle tool\n",
        ".secret/x.md": "# Dot\n\nneedle dot\n",
        ".git/config.md": "# git\n",
        ".env.md": "# env\n",
    }
    for name, text in files.items():
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        (base / name).write_text(text, encoding="utf-8")
    (base / "guides/img").mkdir()
    (base / "guides/img/pic.png").write_bytes(b"\x89PNG fake")
    (base / "guides/img/v.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>")
    (base / "_Archive/paper one.pdf").write_bytes(b"%PDF fake")
    (tmp_path / "secret.md").write_text(f"# {OUTSIDE}\n\nneedle {OUTSIDE}\n")
    (tmp_path / "secret.png").write_text(OUTSIDE)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside/o.md").write_text(f"# {OUTSIDE}\n")
    (base / "guides/escape.md").symlink_to(tmp_path / "secret.md")
    (base / "guides/escape.png").symlink_to(tmp_path / "secret.png")
    (base / "outdir").symlink_to(tmp_path / "outside")
    (base / "guides/gitlink.md").symlink_to(base / ".git/config.md")
    (base / "guides/fake.png").symlink_to(base / "guides/run.sh")
    return base


@pytest.fixture
def app(root, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TASKDESK_WIKI_DIR", str(root))
    monkeypatch.setenv("TASKDESK_QMD_URL", "http://127.0.0.1:9/mcp")  # nothing listens: the scan answers
    return create_app()


@pytest.fixture
def client(app):
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


def get(client, url):
    response = client.get(url)
    assert response.status_code == 200, f"{url}: {response.status_code}"
    return response.text


def article(page):
    return re.search(r'<article class="md wmd">(.*?)</article>', page, re.S).group(1)


# -- login -------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["/wiki", "/wiki/", "/wiki/guides/guide.md", "/wiki/search?q=needle",
                                 "/wiki-file/guides/img/pic.png"])
def test_every_route_needs_a_login(app, url):
    anonymous = TestClient(app)
    response = anonymous.get(url, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("/login?next=")
    assert anonymous.get(url, headers={"HX-Request": "true"}).status_code == 401


def test_signed_in_session_gets_the_page(app, tmp_path):
    auth.set_password(tmp_path / "config", "pw")
    browser = TestClient(app)
    browser.post("/login", data={"password": "pw"})
    assert "What changed" in get(browser, "/wiki")
    assert "Wiki Index" in get(browser, "/wiki/index.md")


# -- pages -------------------------------------------------------------------------------------

def test_home_index_and_nav(client):
    home = get(client, "/wiki")
    assert 'action="/wiki/search"' in home
    assert "What changed" in home and "Folders" in home
    assert "Pinned" not in home  # absent without wiki_pins
    assert "About this wiki" not in home  # no README.md at root in this fixture

    page = get(client, "/wiki/index.md")
    assert 'href="/wiki/guides/guide.md"' in article(page)
    nav = re.findall(r'class="navlink" href="(/[\w/]+)"', home)
    assert nav == ["/live", "/finance/usage", "/calendar", "/tasks", "/wiki"] * 2
    assert 'href="/wiki" aria-current="page"' in home
    assert nav == re.findall(r'class="navlink" href="(/[\w/]+)"', page)


def test_metadata_block_becomes_a_header_line(client):
    page = get(client, "/wiki/guides/guide.md")
    meta = re.search(r'<p class="wmeta">(.*?)</p>', page, re.S).group(1)
    assert "<b>Status</b> Active" in meta and "<b>Updated</b> 2026-11-27" in meta
    assert "alpha, &lt;b&gt;beta&lt;/b&gt;" in meta
    body = article(page)
    assert "METADATA" not in body and "explain things" not in body and "<h1 id=\"the-guide\">" in body


def test_rendering(client):
    body = article(get(client, "/wiki/guides/guide.md"))
    assert "<script>" not in body and "&lt;script&gt;" in body
    assert '<div class="wtable"><table>' in body and "</table>\n</div>" in body and "<s>1</s>" in body
    assert '<code class="language-sh">echo &lt;hi&gt;' in body
    assert 'id="set-up--run"' in body and 'id="set-up--run-1"' in body
    assert 'id="main-1"' in body  # "main" belongs to the app shell
    assert '<a href="https://example.org/page">' in body
    assert "README.md</a>" not in body  # a file name is not a domain


def test_links_are_rewritten(client):
    body = article(get(client, "/wiki/guides/guide.md"))
    links = {text: href for href, text in re.findall(r'<a href="([^"]*)">([^<]*)</a>', body)}
    assert links["other"] == "/wiki/guides/other.md#part-two"
    assert links["up"] == "/wiki/index.md"
    assert links["archive"] == "/wiki/_Archive/old.md"
    assert links["dir"] == "/wiki/notes"
    assert links["pic"] == "/wiki-file/guides/img/pic.png"
    assert links["paper"] == "/wiki-file/_Archive/paper%20one.pdf"
    assert links["web"] == "https://example.com/x.md"
    assert links["here"] == "#set-up--run"
    assert links["remote"] == "https://example.com/t.png"  # not loaded as an image
    assert "script" not in links and "out" not in links
    assert re.findall(r'<img src="([^"]*)"', body) == ["/wiki-file/guides/img/pic.png"]
    for url in (links["archive"], links["paper"], links["dir"]):
        assert client.get(url).status_code == 200, url


def test_breadcrumb(client):
    page = get(client, "/wiki/guides/guide.md")
    crumbs = re.search(r'<nav class="wcrumbs".*?</ol>', page, re.S).group(0)
    assert 'href="/wiki"' in crumbs and 'href="/wiki/guides"' in crumbs
    assert '<span aria-current="page">guide.md</span>' in crumbs


def test_folder_page(client):
    page = get(client, "/wiki/guides")
    assert "About the guides." in article(page)
    listed = page.split('class="wlist"')[1]
    assert "Other page" in listed and "The Guide" in listed and "untitled.md<small>" in listed
    assert 'href="/wiki/guides/img"' in listed
    for absent in ("escape.md", "gitlink.md", "README.md", "run.sh"):
        assert absent not in listed


def test_hidden_folders_and_the_toggle(client):
    def listed(url):
        return set(re.findall(r'<a href="(/wiki/[^"?]*)', get(client, url).split('class="wlist"')[1]))

    assert listed("/wiki/") == {"/wiki/guides", "/wiki/notes", "/wiki/index.md"}
    assert listed("/wiki/?all=1") == listed("/wiki/") | {"/wiki/_Archive", "/wiki/00_Raw_Sources"}
    for url in ("/wiki/_Archive/old.md", "/wiki/00_Raw_Sources/raw.md", "/wiki/scripts/tool.md",
                "/wiki/_Archive"):
        assert client.get(url).status_code == 200, url


@pytest.mark.parametrize("path", [
    "guides/escape.md", "guides/gitlink.md", "outdir", "outdir/o.md", "%2e%2e/secret.md",
    "guides/%2e%2e/%2e%2e/secret.md", "guides%2f..%2f..%2fsecret.md", "%2Fetc/passwd", ".git/config.md",
    ".secret/x.md", ".secret", ".env.md", "guides/guide.md%00", "guides/run.sh", "guides/img/pic.png",
    "missing.md", "a" * 400 + ".md",
])
def test_unsafe_or_unknown_pages_are_404(client, path):
    response = client.get("/wiki/" + path)
    assert response.status_code == 404, path
    assert OUTSIDE not in response.text


@pytest.mark.parametrize("path", [
    "guides/escape.png", "guides/fake.png", "%2e%2e/secret.png", "guides/%2e%2e/%2e%2e/secret.png",
    "outdir/o.md", "guides/guide.md", "guides/run.sh", "guides/img", "guides/img/pic.png%00", "nope.png",
])
def test_unsafe_or_unknown_files_are_404(client, path):
    response = client.get("/wiki-file/" + path)
    assert response.status_code == 404, path
    assert OUTSIDE not in response.text


def test_files(client):
    png = client.get("/wiki-file/guides/img/pic.png")
    assert png.content == b"\x89PNG fake" and png.headers["content-type"] == "image/png"
    assert png.headers["x-content-type-options"] == "nosniff"
    svg = client.get("/wiki-file/guides/img/v.svg")
    assert svg.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'"
    assert svg.headers["content-disposition"] == "attachment"
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert client.get("/wiki-file/_Archive/paper%20one.pdf").headers["content-type"] == "application/pdf"


def test_a_page_over_the_cap_is_not_rendered(client, root):
    (root / "big.md").write_text("# Big\n" + "x" * (2 * 1024 * 1024))
    response = client.get("/wiki/big.md")
    assert response.status_code == 413 and "over 2 MB" in response.text


def test_nothing_in_the_wiki_is_changed(client, root):
    def snapshot():
        return {p: p.lstat().st_mtime_ns for p in root.rglob("*")}

    before = snapshot()
    for url in ("/wiki", "/wiki/guides", "/wiki/guides/guide.md", "/wiki/search?q=needle"):
        get(client, url)
    assert snapshot() == before


# -- search ------------------------------------------------------------------------------------

class FakeQmd(BaseHTTPRequestHandler):
    hits: list = []
    delay = 0.0
    seen: list = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeQmd.seen.append((message, self.headers.get("Mcp-Session-Id")))
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
            return
        if message["method"] == "tools/call":
            time.sleep(FakeQmd.delay)
            result = {"structuredContent": {"results": FakeQmd.hits}}
        else:
            result = {"protocolVersion": "2025-06-18"}
        body = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result})}\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        if message["method"] == "initialize":
            self.send_header("Mcp-Session-Id", "s-1")
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture
def fake_qmd(app, monkeypatch):
    FakeQmd.hits, FakeQmd.delay, FakeQmd.seen = [], 0.0, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeQmd)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    object.__setattr__(app.state.settings, "qmd_url", url)
    yield FakeQmd
    server.shutdown()
    server.server_close()


def results(page):
    return re.findall(r'<li><a href="([^"]*)">([^<]*)</a>', page.split('class="wresults"')[-1])


def hit(file, snippet="1: @@ -1,2 @@ (0 before, 3 after)\n2: # 📊 METADATA BLOCK\n3: Goal: <i>x</i>", title=None):
    return {"file": file, "snippet": snippet, **({} if title is None else {"title": title})}


def test_search_through_qmd(client, fake_qmd):
    fake_qmd.hits = [hit("agent-notes/guides/guide.md"), hit("qmd://agent-notes/guides/other.md"),
                     hit("agent-notes/_Archive/old.md"), hit("agent-notes/scripts/tool.md"),
                     hit("agent-notes/guides/escape.md"), hit("agent-notes/gone.md")]
    page = get(client, "/wiki/search?q=needle")
    assert "answered by QMD" in page
    assert results(page) == [("/wiki/guides/guide.md", "The Guide"), ("/wiki/guides/other.md", "Other page")]
    assert "Goal:" not in page.split('class="wresults"')[1] and "@@" not in page
    assert [m["method"] for m, _ in fake_qmd.seen] == ["initialize", "notifications/initialized", "tools/call"]
    assert [s for _, s in fake_qmd.seen] == [None, "s-1", "s-1"]
    arguments = fake_qmd.seen[-1][0]["params"]["arguments"]
    assert arguments == {"searches": [{"type": "lex", "query": "needle"}], "rerank": False, "limit": 20}

    page = get(client, "/wiki/search?q=needle&all=1")
    assert ("/wiki/_Archive/old.md", "Old page") in results(page)
    # Task 960: the archive is its own QMD collection, left out of default queries, so "all" names it.
    arguments = fake_qmd.seen[-1][0]["params"]["arguments"]
    assert arguments["collections"] == ["agent-notes", "archive"]


def test_qmd_archive_collection_hits_map_to_wiki_paths(client, fake_qmd):
    fake_qmd.hits = [hit("qmd://archive/_Archive/old.md"), hit("archive/guides/guide.md")]
    assert results(get(client, "/wiki/search?q=needle&all=1")) == [
        ("/wiki/_Archive/old.md", "Old page"), ("/wiki/guides/guide.md", "The Guide")]
    assert results(get(client, "/wiki/search?q=needle")) == [("/wiki/guides/guide.md", "The Guide")]


def test_a_slow_qmd_falls_back_to_the_scan(client, fake_qmd, monkeypatch):
    monkeypatch.setattr(view, "_QMD_TIMEOUT", 0.3)
    fake_qmd.delay = 1.5
    started = time.monotonic()
    page = get(client, "/wiki/search?q=NEEDLE")
    assert time.monotonic() - started < 1.4
    assert "answered by file scan" in page
    assert [href for href, _ in results(page)] == ["/wiki/guides/guide.md", "/wiki/guides/other.md"]


def test_scan_when_qmd_is_down(client):
    page = get(client, "/wiki/search?q=needle")
    assert "answered by file scan" in page and OUTSIDE not in page
    assert "<mark>Needle</mark> in the haystack. &lt;script&gt;" in page
    everything = [href for href, _ in results(get(client, "/wiki/search?q=needle&all=1"))]
    assert everything == ["/wiki/00_Raw_Sources/raw.md", "/wiki/_Archive/old.md", "/wiki/guides/guide.md",
                          "/wiki/guides/other.md"]


def test_snippets_are_plain_text(client, root):
    (root / "notes/links.md").write_text("# L\n\n- [Quokka **guide**](./a.md) on `quokka`\n- [x](./wombat.md)\n")
    assert "<p><mark>Quokka</mark> guide on <mark>quokka</mark></p>" in get(client, "/wiki/search?q=quokka")
    assert "<p>- [x](./<mark>wombat</mark>.md)</p>" in get(client, "/wiki/search?q=wombat")  # only the target matches


def test_scan_stops_at_50(client, root):
    for i in range(60):
        (root / "notes" / f"n{i:02}.md").write_text("# N\n\nzebra\n")
    assert len(results(get(client, "/wiki/search?q=zebra"))) == 50


def test_search_box_and_empty_query(client):
    assert 'action="/wiki/search"' in get(client, "/wiki/guides/guide.md")
    page = get(client, "/wiki/search?q=+")
    assert "answered by" not in page and "Search the wiki" in page


@pytest.mark.parametrize("url", ["not a url", "http://127.0.0.1:9/mcp", "ftp://x/mcp"])
def test_qmd_errors_are_one_exception(url):
    with pytest.raises(qmd.QmdError):
        qmd.search(url, "x", timeout=1)


def test_wiki_css_uses_tokens_only():
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", CSS.read_text())


# --- no wiki folder (task 1682) -----------------------------------------------------------------------------------

def _no_folder_client(monkeypatch, tmp_path, folder):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path / "config"))
    if folder is None:
        monkeypatch.delenv("TASKDESK_WIKI_DIR", raising=False)
    else:
        monkeypatch.setenv("TASKDESK_WIKI_DIR", str(folder))
    monkeypatch.setenv("TASKDESK_QMD_URL", "http://127.0.0.1:9/mcp")
    app = create_app()
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


@pytest.mark.parametrize("folder", [None, "missing-folder"])
def test_wiki_without_a_folder_answers_200_and_says_how_to_set_one(monkeypatch, tmp_path, folder):
    client = _no_folder_client(monkeypatch, tmp_path, folder and tmp_path / folder)
    for url in ("/wiki", "/wiki/guides", "/wiki/guides/guide.md", "/wiki/search", "/wiki/search?q=needle",
                "/wiki/search?q=needle&all=1"):
        text = get(client, url)
        assert "No wiki folder is configured" in text and "TASKDESK_WIKI_DIR" in text, url
    assert client.get("/wiki-file/img/pic.png").status_code == 404


def test_wiki_dir_has_no_default(monkeypatch):
    from taskdesk.config import get_settings
    monkeypatch.delenv("TASKDESK_WIKI_DIR", raising=False)
    assert get_settings().wiki_dir is None
    monkeypatch.setenv("TASKDESK_WIKI_DIR", "  ")
    assert get_settings().wiki_dir is None
    monkeypatch.setenv("TASKDESK_WIKI_DIR", "/srv/notes")
    assert get_settings().wiki_dir == Path("/srv/notes")


def test_wiki_attachment_without_a_folder_has_no_link():
    from datetime import UTC, datetime

    from taskdesk.views.task import present_attachment
    row = {"kind": "wiki", "name": None, "ref": "guides/guide.md", "size_bytes": None, "sha256": None,
           "added_at": datetime(2026, 1, 1, tzinfo=UTC), "removed_at": None}
    assert present_attachment(row, Path("/nonexistent"), None)["wiki_href"] is None


# --- mermaid diagrams (task 2432) ---------------------------------------------------------------------------------

def test_mermaid_fence_output_and_other_fences_unchanged(root):
    from taskdesk import wiki as wiki_mod

    diagram = wiki_mod.render(root, "m.md", "```mermaid\ngraph TD\n  A --> B\n```\n")
    assert diagram["has_mermaid"] is True
    assert '<pre class="mermaid">graph TD\n  A --&gt; B\n</pre>' in str(diagram["html"])
    assert "language-mermaid" not in str(diagram["html"])

    for fence_lang in ("mermaid foo", "mermaid-js", "sh"):
        other = wiki_mod.render(root, "o.md", f"```{fence_lang}\nA --> B\n```\n")
        assert other["has_mermaid"] is False
        assert '<pre class="mermaid">' not in str(other["html"])
        assert f'class="language-{fence_lang.split()[0]}"' in str(other["html"])


def test_mermaid_hostile_labels_are_escaped_and_html_stays_false(root):
    from taskdesk import wiki as wiki_mod

    md = (
        "<script>alert(0)</script>\n\n"
        "```mermaid\n"
        "graph TD\n"
        '  A["<script>alert(1)</script>"] --> B["<img src=x onerror=alert(2)>"]\n'
        '  B --> C["<a href=\\"javascript:alert(3)\\">x</a>"]\n'
        '  click A "javascript:alert(4)"\n'
        "```\n"
    )
    rendered = str(wiki_mod.render(root, "hostile.md", md)["html"])
    assert "<script" not in rendered and "<img" not in rendered and "<a " not in rendered
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in rendered
    assert '&lt;img src=x onerror=alert(2)&gt;' in rendered
    assert 'click A &quot;javascript:alert(4)&quot;' in rendered


def test_mermaid_scripts_loaded_only_when_needed_and_csp_unchanged(client, root):
    from taskdesk.csp import CSP

    plain_page = get(client, "/wiki/guides/guide.md")
    assert "/static/vendor/mermaid.min.js" not in plain_page
    assert "/static/js/wiki.js" not in plain_page

    (root / "notes" / "diagram.md").write_text("# Diagram\n\n```mermaid\ngraph LR\n  A --> B\n```\n")
    response = client.get("/wiki/notes/diagram.md")
    assert response.status_code == 200
    assert response.headers.get("content-security-policy") == CSP
    html = response.text
    assert '<meta charset="utf-8">' in html
    assert '<script src="/static/vendor/mermaid.min.js" defer></script>' in html
    assert '<script src="/static/js/wiki.js" defer></script>' in html
    assert '<pre class="mermaid">graph LR\n  A --&gt; B\n</pre>' in html


def test_clean_and_plain_strip_markdown_and_metadata():
    from taskdesk import wiki
    raw = (
        "1: @@ -1,5 +1,5 @@\n"
        "2: Goal: ship it\n"
        "3: Status: Done\n"
        "4: Priority: High\n"
        "5: Associated Skill/Workflow: deploy\n"
        "6: Keywords: alpha, beta\n"
        "7: Created: 2026-01-01\n"
        "8: Updated: 2026-01-02\n"
        "9: ### Heading text\n"
        "10: - bullet item\n"
        "11: | col1 | col2 |\n"
        "12: |---|---|\n"
        "13: | val1 | val2 |\n"
    )
    cleaned = qmd._clean(raw)
    assert "@@" not in cleaned and cleaned.startswith("Goal: ship it\nStatus: Done\n")  # line numbers gone
    assert wiki.plain(cleaned) == "Heading text bullet item col1 col2 val1 val2"


def test_snippet_parts_word_bounds_middle_and_no_match():
    from taskdesk import wiki
    prefix = " ".join(f"word{i:02d}" for i in range(40))
    suffix = " ".join(f"tail{i:02d}" for i in range(40))
    text = f"{prefix} needle {suffix}"

    parts = wiki.snippet_parts(text, "needle")
    joined = "".join(t for t, _ in parts)
    assert len(joined) <= 240
    assert joined.startswith("…") and joined.endswith("…")
    assert not joined[1].isspace() and not joined[-2].isspace()
    assert ("needle", True) in parts

    no_match = wiki.snippet_parts(text, "missing")
    joined_no = "".join(t for t, _ in no_match)
    assert len(joined_no) <= 240
    assert joined_no.startswith("word00 ") and joined_no.endswith("…")
    assert all(not is_m for _, is_m in no_match)


def test_search_hostile_text_and_regex_query_escaped(client, root):
    (root / "notes" / "hostile.md").write_text(
        "# H\n\nPrefix <script>alert(1)</script> <img onerror=alert(2)> a(b[ match\n"
    )
    page = get(client, "/wiki/search?q=a(b[")
    assert "<script>" not in page
    assert "<img onerror" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;img onerror=alert(2)&gt;" in page
    assert "<mark>a(b[</mark>" in page


def test_qmd_snippets_are_cleaned_marked_and_escaped(client, fake_qmd):
    fake_qmd.hits = [hit("agent-notes/guides/guide.md",
                         "1: @@ -1,4 @@ (0 before, 3 after)\n2: Status: Done\n3: ### The <b>needle</b>\n"
                         "4: | a | <img onerror=x> |\n5: |---|---|")]
    page = get(client, "/wiki/search?q=needle")
    assert "<p>The &lt;b&gt;<mark>needle</mark>&lt;/b&gt; a &lt;img onerror=x&gt;</p>" in page


def test_a_hit_in_the_metadata_block_shows_the_pages_own_text(client, fake_qmd, root):
    (root / "notes/meta.md").write_text("# 📊 METADATA BLOCK\nStatus: Done\nKeywords: quorum\n\n---\n\n# Votes\n\n"
                                        "Three members make a quorum.\n")
    fake_qmd.hits = [hit("agent-notes/notes/meta.md", "1: @@ -1,3 @@\n2: # 📊 METADATA BLOCK\n3: Keywords: quorum")]
    snippet = re.search(r"<p>(.*)</p></li>", get(client, "/wiki/search?q=quorum")).group(1)
    assert snippet == "Votes Three members make a <mark>quorum</mark>."


def test_short_words_are_marked_only_without_a_longer_one():
    from taskdesk import wiki
    marked = lambda q: [t for t, m in wiki.snippet_parts("All about a lane and an agent", q) if m]  # noqa: E731
    assert marked("what is a lane") == ["lane"]
    assert marked("an") == ["an", "an"]


def test_result_count_says_first_only_at_the_limit(client, fake_qmd, root):
    for i in range(20):
        (root / "notes" / f"twenty_{i:02}.md").write_text("# T\n\nquorum\n")
    pages = [hit(f"agent-notes/notes/twenty_{i:02}.md", "1: quorum") for i in range(20)]
    fake_qmd.hits = pages
    assert "first 20 results for" in get(client, "/wiki/search?q=quorum")
    fake_qmd.hits = pages[:19]
    page = get(client, "/wiki/search?q=quorum")
    assert "19 results for" in page and "first 19" not in page
    # QMD returned its limit, one of them a page the wiki hides: there may still be more.
    fake_qmd.hits = [*pages[:19], hit("agent-notes/_Archive/old.md")]
    assert "first 19 results for" in get(client, "/wiki/search?q=quorum")


def test_scan_count_says_first_only_at_its_own_limit(client, root):
    for i in range(50):
        (root / "notes" / f"many_{i:02}.md").write_text("# T\n\n" + ("quorum zebra\n" if i < 20 else "zebra\n"))
    page = get(client, "/wiki/search?q=quorum")
    assert "20 results for" in page and "first 20" not in page  # all there are, not a cut list
    assert "first 50 results for" in get(client, "/wiki/search?q=zebra")


# --- home page: git changes, fallback, pins, folders (task 2727) --------------------------------------------------

def _init_git_repo(root: Path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Alex", GIT_AUTHOR_EMAIL="alex@example.com",
               GIT_COMMITTER_NAME="Alex", GIT_COMMITTER_EMAIL="alex@example.com")

    def git(*args, extra_env=None):
        subprocess.run(["git", *args], env={**env, **(extra_env or {})}, check=True)  # noqa: S603, S607

    git("init", "--quiet", "--initial-branch=main", str(root))

    def commit(msg: str, ts: int, files: dict[str, str]):
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        git("-C", str(root), "add", "--all")
        date = f"{ts} +0000"
        git("-C", str(root), "commit", "--quiet", "-m", msg,
            extra_env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})

    return commit


def test_home_with_git_repo_hostile_text_and_odd_names(tmp_path, monkeypatch):
    from taskdesk import wiki as wiki_mod

    wiki_mod.clear_changes_cache()
    base = tmp_path / "wiki_git"
    base.mkdir()
    commit = _init_git_repo(base)
    now = int(datetime.now(UTC).timestamp())

    commit("Initial docs (task 10) (#1)", now - 7200, {
        "README.md": "# Team Wiki\n\nOverview.\n",
        "index.md": "# Index\n",
        "log.md": "# Log\n",
        "_Archive/old.md": "# Archived\n",
    })
    # Commit touching 6 pages + README.md + log.md: excluded files dropped, 4 shown + "+2 pages"
    commit("Add guide pages (task 101) (#12)", now - 3600, {
        "guides/README.md": "# Guides\n\nGoal: step by step setup for hosts, services, backups and more.\n",
        "guides/p1.md": "# Page One\n",
        "guides/p2.md": "# Page Two\n",
        "guides/p3.md": "# Page Three\n",
        "guides/p4.md": "# Page Four\n",
        "guides/p5.md": "# Page Five\n",
        "guides/p6.md": "# Page Six\n",
        "log.md": "# Log\n\nUpdated.\n",
    })
    # Commit with hostile commit subject, multi-line body, and odd filenames
    commit("task 42: fix <script>alert(1)</script> & \"quotes\" (#99)\n\nSecond line ignored.", now - 1800, {
        "notes/-dash name.md": "# -Dash & <tag>\n",
        "notes/a & b #1 ?q.md": "# Odd chars\n",
    })
    # Commit whose message only has task/PR numbers: original text is kept
    commit("(task 77) (#8)", now - 600, {
        "notes/only-nums.md": "# Only numbers\n",
    })
    # Commit touching only excluded files: skipped from What changed
    commit("Update index only", now - 300, {
        "index.md": "# Index v2\n",
    })

    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("TASKDESK_WIKI_DIR", str(base))
    app = create_app()
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    app.state.db = SimpleNamespace(
        reg=Registry(settings={
            "wiki_pins": "notes/only-nums.md\nnotes/-dash name.md | <script>Pin</script>\nmissing.md\n../secret.md",
        }),
        projects=lambda: [],
        needs_count=lambda: 0,
    )
    client = TestClient(app)
    page = get(client, "/wiki")

    # Search form + About this wiki
    assert 'action="/wiki/search"' in page and 'method="get"' in page
    assert 'href="/wiki/README.md">About this wiki</a>' in page
    assert get(client, "/wiki/README.md") and "Team Wiki" in get(client, "/wiki/README.md")

    # What changed: grouped by commit, task/PR cleaned, hostile text escaped, odd filenames clickable
    assert "Update index only" not in page
    assert "(task 77) (#8)" in page  # kept when nothing left after cleaning
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert(1)</script>" not in page
    assert "Fix &lt;script&gt;alert(1)&lt;/script&gt; &amp; &#34;quotes&#34;" in page
    assert "Second line ignored." not in page
    assert "Add guide pages" in page and "(task 101)" not in page and "(#12)" not in page
    assert "+2 pages" in page
    assert ">Page One</a>" in page and ">Page Four</a>" in page and ">Page Five</a>" not in page
    for odd in ("/wiki/notes/-dash%20name.md", "/wiki/notes/a%20%26%20b%20%231%20%3Fq.md"):
        assert odd in page
        assert client.get(odd).status_code == 200

    # Pinned: valid pins shown, custom label escaped, missing/unsafe left out
    assert "Pinned" in page
    assert "&lt;script&gt;Pin&lt;/script&gt;" in page
    assert "missing.md" not in page and "secret.md" not in page

    # Folders: Goal: line used for guides, no README for notes
    assert "step by step setup for hosts, services, backups and more." in page
    assert 'href="/wiki/notes"' in page


def test_what_changed_caches_60s_per_folder_and_uses_fixed_git_args(tmp_path, monkeypatch):
    from taskdesk import wiki as wiki_mod

    wiki_mod.clear_changes_cache()
    base = tmp_path / "wiki_cache"
    base.mkdir()
    commit = _init_git_repo(base)
    commit("First page (task 1)", int(datetime.now(UTC).timestamp()) - 100, {"notes/a.md": "# A\n"})

    calls = []
    real_run = subprocess.run

    def spy_run(args, **kwargs):
        if len(args) >= 4 and args[3] == "log":
            calls.append((args, kwargs))
        return real_run(args, **kwargs)

    now = [1000.0]
    monkeypatch.setattr(wiki_mod.subprocess, "run", spy_run)

    first = wiki_mod.recent_changes(base, clock=lambda: now[0])
    second = wiki_mod.recent_changes(base, clock=lambda: now[0] + 59.0)
    assert first == second and len(calls) == 1

    args, kwargs = calls[0]
    assert args[0] == "git" and args[1] == "-C" and "log" in args and "--" in args
    assert args.index("--") < len(args) - 1
    assert kwargs.get("shell") is not True
    assert kwargs["timeout"] == 3.0

    # After 60 s it runs git log again
    commit("Second page (task 2)", int(datetime.now(UTC).timestamp()), {"notes/b.md": "# B\n"})
    third = wiki_mod.recent_changes(base, clock=lambda: now[0] + 61.0)
    assert len(calls) == 2
    assert third["items"][0]["summary"] == "Second page"


@pytest.mark.parametrize("mode", ["nongit", "missing", "timeout"])
def test_what_changed_falls_back_to_newest_files(tmp_path, monkeypatch, mode):
    from taskdesk import wiki as wiki_mod

    wiki_mod.clear_changes_cache()
    base = tmp_path / f"wiki_{mode}"
    base.mkdir()
    if mode != "nongit":
        commit = _init_git_repo(base)
        commit("Old commit", 1700000000, {"notes/older.md": "# Older\n", "notes/newer.md": "# Newer\n"})
    else:
        (base / "notes").mkdir()
        (base / "notes/older.md").write_text("# Older\n")
        (base / "notes/newer.md").write_text("# Newer\n")
    (base / "README.md").write_text("# Readme\n")
    (base / "index.md").write_text("# Index\n")
    (base / "log.md").write_text("# Log\n")
    (base / "_Archive").mkdir()
    (base / "_Archive/arch.md").write_text("# Archived\n")

    os.utime(base / "notes/older.md", (1700000100, 1700000100))
    os.utime(base / "notes/newer.md", (1700000500, 1700000500))
    os.utime(base / "README.md", (1700000900, 1700000900))
    os.utime(base / "_Archive/arch.md", (1700000900, 1700000900))

    if mode == "missing":
        monkeypatch.setattr(wiki_mod.subprocess, "run",
                            lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("no git")))
    elif mode == "timeout":
        monkeypatch.setattr(wiki_mod.subprocess, "run",
                            lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 3.0)))

    res = wiki_mod.recent_changes(base)
    assert res["source"] == "files"
    assert [it["path"] for it in res["items"]] == ["notes/newer.md", "notes/older.md"]


def test_folder_summary_goal_sentence_and_90_char_word_cut():
    from taskdesk import wiki as wiki_mod

    assert wiki_mod.folder_summary("# Title\n\nGoal: keep hosts clean.\n\nOther prose.\n") == "keep hosts clean."
    assert wiki_mod.folder_summary("# Title\n\nFirst sentence here. Second sentence.\n") == "First sentence here."
    long_goal = "Goal: " + " ".join(["word"] * 25)
    summary = wiki_mod.folder_summary(long_goal)
    assert len(summary) <= 90 and summary.endswith("…")
    assert not summary[:-1].endswith("wor")  # cut at a word boundary
    assert wiki_mod.folder_summary("# Only heading\n\n- [Page](p.md)\n") == ""


def test_clean_commit_subject_cases():
    from taskdesk import wiki as wiki_mod

    assert wiki_mod.clean_commit_subject("Navigation: Live, Usage (task 2713) (#79)") == "Navigation: Live, Usage"
    assert wiki_mod.clean_commit_subject("task 1471: mission-control docs (#20)") == "Mission-control docs"
    assert wiki_mod.clean_commit_subject("(task 2678) Browsers revalidate (#64)") == "Browsers revalidate"
    assert wiki_mod.clean_commit_subject("Plan (epic 2499) and wall (epic 2494)") == "Plan and wall"
    assert wiki_mod.clean_commit_subject("(task 123) (#45)") == "(task 123) (#45)"
    assert wiki_mod.clean_commit_subject("First line (task 9)\n\nSecond line") == "First line"


def test_wiki_pins_absent_when_all_missing(tmp_path, monkeypatch):
    from taskdesk import wiki as wiki_mod

    wiki_mod.clear_changes_cache()
    base = tmp_path / "wiki_nopins"
    base.mkdir()
    (base / "README.md").write_text("# Root\n")
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("TASKDESK_WIKI_DIR", str(base))
    app = create_app()
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    app.state.db = SimpleNamespace(
        reg=Registry(settings={"wiki_pins": "missing.md\n.hidden.md"}),
        projects=lambda: [],
        needs_count=lambda: 0,
    )
    html = get(TestClient(app), "/wiki")
    assert "Pinned" not in html and 'href="/wiki/README.md">About this wiki</a>' in html


# -- page header with and without "#" (task 3425) ----------------------------------------------

BOTH_FORMS = pytest.mark.parametrize("first", ["# 📊 METADATA BLOCK", "📊 METADATA BLOCK"], ids=["hash", "bare"])


def headed(first, project="ops", about="host:alpha, service:database", body="# Votes\n\nThree make a quorum.\n"):
    return f"{first}\nStatus: Done\nKeywords: zebra\nProject: {project}\nAbout: {about}\n\n---\n\n{body}"


@BOTH_FORMS
def test_split_metadata_reads_both_header_forms(first):
    from taskdesk import wiki
    meta, body = wiki.split_metadata(headed(first))
    assert meta == {"Status": "Done", "Keywords": "zebra", "Project": "ops", "About": "host:alpha, service:database"}
    assert body.strip() == "# Votes\n\nThree make a quorum."


@BOTH_FORMS
def test_plain_and_qmd_clean_drop_the_header(first):
    from taskdesk import wiki
    assert wiki.plain(headed(first)) == "Votes Three make a quorum."
    assert wiki.plain(qmd._clean(f"1: @@ -1,3 @@\n2: {first}\n3: Project: ops\n4: About: none")) == ""
    assert "METADATA" not in qmd._clean(f"1: {first}")


@BOTH_FORMS
@pytest.mark.parametrize("needle", ["alpha", "metadata"])
def test_scan_snippet_of_a_header_match_shows_the_pages_own_text(client, root, first, needle):
    (root / "notes/meta.md").write_text(headed(first))
    page = get(client, f"/wiki/search?q={needle}")
    snippet = re.search(r'notes/meta\.md</small><p>(.*?)</p>', page).group(1)
    assert snippet == "Votes Three make a quorum."


@BOTH_FORMS
def test_folder_summary_skips_an_unclosed_header(first):
    from taskdesk import wiki
    assert wiki.folder_summary(f"{first}\nAbout: none\n\nThe guides.\n") == "The guides."


@BOTH_FORMS
def test_page_shows_project_and_about_unless_none(client, root, first):
    (root / "notes/meta.md").write_text(headed(first))
    page = get(client, "/wiki/notes/meta.md")
    meta = re.search(r'<p class="wmeta">(.*?)</p>', page, re.S).group(1)
    assert "<b>Project</b> ops" in meta and "<b>About</b> host:alpha, service:database" in meta
    assert "METADATA" not in article(page)
    (root / "notes/meta.md").write_text(headed(first, project="none", about="None"))
    meta = re.search(r'<p class="wmeta">(.*?)</p>', get(client, "/wiki/notes/meta.md"), re.S).group(1)
    assert "<b>Status</b> Done" in meta and "Project" not in meta and "About" not in meta


@BOTH_FORMS
@pytest.mark.parametrize(("found", "shown"), [
    ("The `Quorum` page", "The Quorum page"),
    ("📊 METADATA BLOCK", "Votes"),
    ("meta", "Votes"),
    ("meta.md", "Votes"),
    ("", "Votes"),
    (None, "Votes"),
])
def test_search_hit_uses_qmds_title_only_when_it_is_one(client, fake_qmd, root, first, found, shown):
    (root / "notes/meta.md").write_text(headed(first))
    fake_qmd.hits = [hit("agent-notes/notes/meta.md", title=found)]
    assert results(get(client, "/wiki/search?q=quorum")) == [("/wiki/notes/meta.md", shown)]
