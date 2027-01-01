"""The Attachments partial of the task panel (task 992), against the throwaway schema; files go to tmp_path."""
import hashlib
import re
from datetime import datetime
from zoneinfo import ZoneInfo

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


def add_file(app, db, task, name, content=PNG, title="A title", store=True, **cols):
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


def partial(client, task):
    response = client.get(f"/task/{task}/attachments", headers=HX)
    assert response.status_code == 200, response.text
    return response.text


def test_requires_login(app, client, task):
    del app.dependency_overrides[deps.require_login]
    assert TestClient(app).get(f"/task/{task}/attachments", headers=HX).status_code == 401


def test_unknown_task_is_404(client):
    assert client.get("/task/999999/attachments").status_code == 404
    assert client.get("/task/0/attachments").status_code == 404


def test_newest_first_and_removed_last(app, client, db, task):
    old = add_file(app, db, task, "old.png", title="First one", added_at="2026-12-01T10:00:00Z")
    gone = add_file(app, db, task, "gone.png", title="Removed one", added_at="2026-12-09T10:00:00Z",
                    removed_at="2026-12-10T10:00:00Z")
    new = add_file(app, db, task, "new.png", title="Third one", added_at="2026-12-05T10:00:00Z")
    html = partial(client, task)
    order = [html.index(f'id="att-{i}"') for i in (new, old, gone)]
    assert order == sorted(order)


def test_image_thumbnail_lazy_and_lightbox_hooks(app, client, db, task):
    pid = add_file(app, db, task, "shot one.png", title="Login screen", review=True)
    html = partial(client, task)
    assert re.search(rf'<img src="/attachment/{pid}/shot%20one\.png" loading="lazy" alt="Login screen">', html)
    assert "data-att-full" in html and f"/attachment/{pid}?download=1" in html
    assert "for review" in html and "beta" in html and "<time" in html
    assert f"{datetime.now(ZoneInfo('America/New_York')):%b}" in html
    assert "<script" not in html and " on" not in re.sub(r'"[^"]*"', "", html).replace(" one", "")


def test_review_marker_only_while_review(app, client, db, task):
    add_file(app, db, task, "a.png", review=False)
    assert "for review" not in partial(client, task)


def test_pdf_open_and_download(app, client, db, task):
    pid = add_file(app, db, task, "report.pdf", content=b"%PDF-1.7\n", title="Report")
    html = partial(client, task)
    assert f'href="/attachment/{pid}/report.pdf" target="_blank" rel="noopener"' in html
    assert f"/attachment/{pid}?download=1" in html and "<iframe" not in html and "<img" not in html


@pytest.mark.parametrize("name", ["notes.md", "data.csv"])
def test_other_groups_title_and_download(app, client, db, task, name):
    pid = add_file(app, db, task, name, content=b"x", title="Some item")
    html = partial(client, task)
    assert "Some item" in html and f"/attachment/{pid}?download=1" in html
    assert "<video" not in html and "<audio" not in html and "<img" not in html


def test_script_title_is_text(app, client, db, task):
    add_file(app, db, task, "a.png", title="<script>alert(1)</script>")
    insert(db, task, "url", "<script>x</script>", ref="https://example.com/")
    html = partial(client, task)
    assert "<script" not in html and html.count("&lt;script&gt;") >= 2


def test_url_http_link_and_javascript_plain(app, client, db, task):
    insert(db, task, "url", "The PR", ref="https://github.com/o/r/pull/3")
    db.execute("ALTER TABLE agent_task_attachments DROP CONSTRAINT agent_task_attachments_url_check")
    try:
        bad = insert(db, task, "url", "Sneaky", ref="javascript:alert(1)")
        html = partial(client, task)
    finally:
        db.execute("DELETE FROM agent_task_attachments WHERE ref LIKE 'javascript:%'")
        db.execute("ALTER TABLE agent_task_attachments ADD CONSTRAINT agent_task_attachments_url_check "
                   "CHECK (kind <> 'url' OR ref ~* '^https?://[^[:space:]]+$')")
    assert 'href="https://github.com/o/r/pull/3" target="_blank" rel="noopener noreferrer"' in html
    assert "Sneaky" in html and "javascript" not in html
    item = html[html.index(f'id="att-{bad}"'):]
    assert "<a " not in item.split("</li>")[0]


def test_wiki_present_and_missing(client, db, task):
    insert(db, task, "wiki", "The guide", ref="Guide.md")
    insert(db, task, "wiki", "Ghost page", ref="Nope/Missing.md")
    html = partial(client, task)
    assert 'href="/wiki/Guide.md"' in html and "The guide" in html
    assert "Ghost page" in html and "not in the wiki clone" in html and "/wiki/Nope" not in html


def test_file_missing_on_this_host(app, client, db, task):
    pid = add_file(app, db, task, "lost.png", title="Lost shot", store=False)
    html = partial(client, task)
    item = html[html.index(f'id="att-{pid}"'):].split("</li>")[0]
    assert "Lost shot" in item and "file not available" in item and "beta" in item
    assert "<a " not in item and "<img" not in item


def test_removed_row(app, client, db, task):
    pid = add_file(app, db, task, "r.png", title="Old shot", removed_at="2026-12-10T10:00:00Z", review=True)
    html = partial(client, task)
    item = html[html.rindex("<li", 0, html.index(f'id="att-{pid}"')):].split("</li>")[0]
    assert "file removed" in item and "Dec 10" in item and "is-removed" in item
    assert "<a " not in item and "<img" not in item and "for review" not in item


def test_panel_section_only_when_rows(app, client, db, task):
    page = client.get(f"/task/{task}", headers=HX).text
    assert f"/task/{task}/attachments" not in page
    add_file(app, db, task, "a.png")
    page = client.get(f"/task/{task}", headers=HX).text
    assert f'hx-get="/task/{task}/attachments" hx-trigger="load" hx-swap="innerHTML"' in page
    assert page.index("attachments-") < page.index("Brief")


# -- video and audio players (task 994) --------------------------------------------------------------

@pytest.mark.parametrize("name,tag,media_type", [
    ("clip.mp4", "video", "video/mp4"), ("clip.m4v", "video", "video/mp4"), ("clip.mov", "video", "video/quicktime"),
    ("clip.webm", "video", "video/webm"), ("song.mp3", "audio", "audio/mpeg"), ("voice.m4a", "audio", "audio/mp4"),
    ("voice.aac", "audio", "audio/aac"), ("voice.ogg", "audio", "audio/ogg"), ("voice.oga", "audio", "audio/ogg"),
    ("sound.wav", "audio", "audio/wav")])
def test_player_for_media(app, client, data, db, task, name, tag, media_type):
    new = add_file(app, db, task, name)
    html = partial(client, task)
    assert f'<{tag} class="att-{"video" if tag == "video" else "audio"}" controls preload="metadata"' in html
    assert ("playsinline" in html) == (tag == "video")
    if media_type == "video/quicktime":  # browsers skip a quicktime-typed source they could play (alpha review)
        assert f'<source src="/attachment/{new}/{name}">' in html
    else:
        assert f'<source src="/attachment/{new}/{name}" type="{media_type}">' in html
    assert not re.search(r"\son\w+=", html) and "<script" not in html
    other = "audio" if tag == "video" else "video"
    assert f"<{other}" not in html


def test_no_player_for_missing_or_removed(app, client, db, task):
    add_file(app, db, task, "clip.mp4", store=False)
    add_file(app, db, task, "song.mp3", removed_at="2026-12-10T10:00:00Z")
    html = partial(client, task)
    assert "<video" not in html and "<audio" not in html and "<source" not in html
    assert "file not available" in html
