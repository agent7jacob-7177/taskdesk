"""Markdown and text attachment viewers (task 993)."""
import hashlib

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
HX = {"HX-Request": "true"}


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()


@pytest.fixture
def app(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TASKDESK_ATTACH_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("TASKDESK_WIKI_DIR", str(tmp_path / "wiki"))
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "Guide.md").write_text("# Guide\n")
    application = create_app()
    application.state.db = data
    application.dependency_overrides[deps.require_login] = lambda: "owner"
    return application


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def task(data):
    return data.create({"title": "review me", "assignee": "owner"})


def add_file(app, db, task, name, content=b"x", title="A title", store=True, **cols):
    sha = hashlib.sha256(content + name.encode()).hexdigest()
    if store:
        path = app.state.settings.attach_dir / sha[:2] / sha
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return insert(db, task, "file", title, name=name, media_type="application/octet-stream",
                  size_bytes=len(content), sha256=sha, **cols)


def insert(db, task, kind, title, **cols):
    cols = {"task_id": task, "kind": kind, "title": title, "added_by": "beta", **cols}
    query = sql.SQL("INSERT INTO agent_task_attachments ({}) VALUES ({}) RETURNING id").format(
        sql.SQL(", ").join(map(sql.Identifier, cols)), sql.SQL(", ").join(sql.Placeholder() * len(cols)))
    return db.execute(query, list(cols.values())).fetchone()["id"]


# -- view route tests --------------------------------------------------------


def test_markdown_view(app, client, db, task):
    """Markdown is rendered with headings and lists."""
    content = "# Heading\n- item 1\n- item 2\n"
    pid = add_file(app, db, task, "notes.md", content=content.encode(), title="Notes")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert '<div class="md">' in html
    assert "Heading</h1>" in html
    assert "<li>item 1</li>" in html
    assert "<li>item 2</li>" in html


def test_text_view(app, client, db, task):
    """Short text is escaped in <pre>."""
    content = "line1\nline2"
    pid = add_file(app, db, task, "log.txt", content=content.encode(), title="Log")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert '<pre>line1\nline2</pre>' in html
    assert "Showing" not in html


def test_text_cut(app, client, db, task):
    """Long text cuts at 2,000 lines with a download link."""
    content = "\n".join([f"line {i}" for i in range(2500)])
    pid = add_file(app, db, task, "log.txt", content=content.encode(), title="Log")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert "line 0" in html
    assert "line 1999" in html
    assert "line 2000" not in html
    assert "Showing 2,000 of 2,500 lines" in html
    assert f"/attachment/{pid}?download=1" in html


def test_short_text_no_download(app, client, db, task):
    """A short text file has no 'Showing' or download line."""
    content = "short log"
    pid = add_file(app, db, task, "short.log", content=content.encode(), title="Short")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert "short log" in html
    assert "Showing" not in html
    assert "Download" not in html


def test_markdown_script_escaped(app, client, db, task):
    """Raw <script> in markdown is escaped."""
    content = "<script>alert(1)</script>\n"
    pid = add_file(app, db, task, "notes.md", content=content.encode(), title="Notes")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert "&lt;script&gt;" in html
    assert "<script>" not in html


def test_markdown_javascript_link_dropped(app, client, db, task):
    """javascript: and data: links are dropped."""
    content = "[bad](javascript:alert(1)) [also](data:text/html,hi) [ok](https://example.com)\n"
    pid = add_file(app, db, task, "notes.md", content=content.encode(), title="Notes")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert 'href="javascript:' not in html
    assert 'href="data:' not in html
    assert 'href="https://example.com"' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html


def test_markdown_relative_image_same_task(app, client, db, task):
    """Same-task relative image points at /attachment/<id>/<name>."""
    img_pid = add_file(app, db, task, "shot.png", content=PNG, title="Shot")
    md_pid = add_file(app, db, task, "notes.md",
                      content=b"![alt](shot.png)\n", title="Notes")
    html = client.get(f"/attachment/{md_pid}/view", headers=HX).text
    assert f'src="/attachment/{img_pid}/shot.png"' in html


def test_markdown_relative_image_other_task(app, client, db, data, task):
    """Other-task relative image becomes alt text."""
    other_task = data.create({"title": "other", "assignee": "owner"})
    add_file(app, db, other_task, "other.png", content=PNG, title="Other")
    md_pid = add_file(app, db, task, "notes.md",
                      content=b"![other alt](other.png)\n", title="Notes")
    html = client.get(f"/attachment/{md_pid}/view", headers=HX).text
    assert 'src="/attachment/' not in html
    assert "<img" not in html
    assert "other alt" in html


def test_markdown_relative_image_missing_name(app, client, db, task):
    """Missing name in same task -> alt text."""
    md_pid = add_file(app, db, task, "notes.md",
                      content=b"![alt](missing.png)\n", title="Notes")
    html = client.get(f"/attachment/{md_pid}/view", headers=HX).text
    assert 'src="/attachment/' not in html
    assert "alt" in html


def test_markdown_remote_image_becomes_link(app, client, db, task):
    """Remote image -> link, no <img src="http>."""
    content = "![alt](http://example.com/img.png)\n"
    pid = add_file(app, db, task, "notes.md", content=content.encode(), title="Notes")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert '<img src="http' not in html
    assert "example.com" in html


def test_login_required(app, client, task):
    """View route requires login."""
    del app.dependency_overrides[deps.require_login]
    assert TestClient(app).get("/attachment/1/view", headers=HX).status_code == 401


def test_removed_is_404(app, client, db, task):
    """Removed attachment -> 404."""
    pid = add_file(app, db, task, "notes.md", content=b"# Hi\n", removed_at="2026-12-10T10:00:00Z")
    assert client.get(f"/attachment/{pid}/view").status_code == 404


def test_missing_on_disk_is_404(app, client, db, task):
    """File not on disk -> 404."""
    pid = add_file(app, db, task, "notes.md", content=b"# Hi\n", store=False)
    assert client.get(f"/attachment/{pid}/view").status_code == 404


def test_non_text_is_404(app, client, db, task):
    """Non-text type -> 404."""
    pid = add_file(app, db, task, "shot.png", content=PNG)
    assert client.get(f"/attachment/{pid}/view").status_code == 404


def test_unknown_id_is_404(app, client, task):
    assert client.get("/attachment/999999/view").status_code == 404


def test_csv_view(app, client, db, task):
    content = "a,b,c\n1,2,3\n"
    pid = add_file(app, db, task, "data.csv", content=content.encode(), title="CSV")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert '<pre>a,b,c' in html


def test_json_view(app, client, db, task):
    content = '{"key": "val"}\n'
    pid = add_file(app, db, task, "data.json", content=content.encode(), title="JSON")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert '<pre>' in html and "key" in html


def test_yaml_view(app, client, db, task):
    content = "key: val\n"
    pid = add_file(app, db, task, "config.yaml", content=content.encode(), title="YAML")
    html = client.get(f"/attachment/{pid}/view", headers=HX).text
    assert "<pre>" in html and "key" in html


def test_panel_details_hx_trigger(app, client, db, task):
    """First markdown attachment opens with hx-trigger='load'; others use 'toggle once' on <details>."""
    # Attachments are returned newest first, so add in reverse order of display:
    second_md = add_file(app, db, task, "second.md", content=b"# Second\n", title="Second")
    first_md = add_file(app, db, task, "first.md", content=b"# First\n", title="First")
    txt_id = add_file(app, db, task, "notes.txt", content=b"hello\n", title="Text")

    html = client.get(f"/task/{task}/attachments", headers=HX).text
    assert '<details class="att-view" open>' in html
    assert f'id="att-view-{first_md}" hx-get="/attachment/{first_md}/view" hx-trigger="load"' in html
    assert (
        f'<details class="att-view" hx-get="/attachment/{second_md}/view" '
        f'hx-trigger="toggle once" hx-target="#att-view-{second_md}"'
    ) in html
    assert (
        f'<details class="att-view" hx-get="/attachment/{txt_id}/view" '
        f'hx-trigger="toggle once" hx-target="#att-view-{txt_id}"'
    ) in html
    assert "Show first.md" in html
    assert "Show notes.txt" in html
