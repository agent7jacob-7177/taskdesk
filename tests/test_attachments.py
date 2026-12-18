"""Attachments storage and API (task 991): upload with an agent token, the file route, the refusals.
Runs against the throwaway schema; files go to tmp_path."""
import hashlib
import json
import stat
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from registry_example import EXAMPLE

from taskdesk import attachments as store
from taskdesk import auth, deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database

PAD = b"\x00" * 64
FILES = {
    "shot.png": (b"\x89PNG\r\n\x1a\n" + PAD, "image/png"),
    "photo.jpg": (b"\xff\xd8\xff\xe0" + PAD, "image/jpeg"),
    "photo.jpeg": (b"\xff\xd8\xff\xe1" + PAD, "image/jpeg"),
    "anim.gif": (b"GIF89a" + PAD, "image/gif"),
    "pic.webp": (b"RIFF\x00\x00\x00\x00WEBP" + PAD, "image/webp"),
    "clip.mp4": (b"\x00\x00\x00\x18ftypmp42" + PAD, "video/mp4"),
    "clip.m4v": (b"\x00\x00\x00\x18ftypM4V " + PAD, "video/mp4"),
    "clip.mov": (b"\x00\x00\x00\x14ftypqt  " + PAD, "video/quicktime"),
    "clip.webm": (b"\x1a\x45\xdf\xa3" + PAD, "video/webm"),
    "song.mp3": (b"ID3\x04" + PAD, "audio/mpeg"),
    "song2.mp3": (b"\xff\xfb\x90\x00" + PAD, "audio/mpeg"),
    "voice.m4a": (b"\x00\x00\x00\x18ftypM4A " + PAD, "audio/mp4"),
    "voice.aac": (b"\xff\xf1\x50\x80" + PAD, "audio/aac"),
    "voice.ogg": (b"OggS\x00" + PAD, "audio/ogg"),
    "voice.oga": (b"OggS\x00" + PAD, "audio/ogg"),
    "sound.wav": (b"RIFF\x00\x00\x00\x00WAVEfmt " + PAD, "audio/wav"),
    "report.pdf": (b"%PDF-1.7\n" + PAD, "application/pdf"),
    "notes.md": ("# Hello ✓\n".encode(), "text/markdown; charset=utf-8"),
    "notes.txt": (b"plain\n", "text/plain; charset=utf-8"),
    "app.log": (b"line\n", "text/plain; charset=utf-8"),
    "data.csv": (b"a,b\n1,2\n", "text/csv; charset=utf-8"),
    "data.json": (b'{"a": 1}', "application/json"),
    "conf.yaml": (b"a: 1\n", "application/yaml; charset=utf-8"),
    "conf.yml": (b"a: 1\n", "application/yaml; charset=utf-8"),
}
INLINE = ("image/", "video/", "audio/", "application/pdf")

HOSTS = EXAMPLE.upload_hosts  # alpha, beta, gamma, delta


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TASKDESK_ATTACH_DIR", str(tmp_path / "store"))
    return tmp_path


@pytest.fixture
def app(data, env):
    application = create_app()
    application.state.db = data
    return application


@pytest.fixture
def token(app):
    return store.create_token(app.state.settings.config_dir, "beta", hosts=HOSTS)


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def task(data):
    return data.create({"title": "review me", "assignee": "owner"})


def post(client, task_id, token, name="shot.png", content=None, title="A title", review=None, **extra):
    if content is None:
        content = FILES[name][0] if name in FILES else b"x"
    form = {"title": title, **({"review": review} if review is not None else {})}
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post(f"/api/tasks/{task_id}/attachments", files={"file": (name, content)}, data=form,
                       headers=headers, **extra)


def stored_files(app):
    root = app.state.settings.attach_dir
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def row(db, attachment_id):
    return db.execute("SELECT * FROM agent_task_attachments WHERE id = %s", (attachment_id,)).fetchone()


def login(app):
    app.dependency_overrides[deps.require_login] = lambda: "owner"


# -- uploads -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(FILES))
def test_good_upload_of_each_type(app, client, token, task, db, name):
    content, media_type = FILES[name]
    response = post(client, task, token, name=name, review="false")
    assert response.status_code == 201, response.text
    body = response.json()
    sha = hashlib.sha256(content).hexdigest()
    assert body["sha256"] == sha and body["size"] == len(content)
    saved = row(db, body["id"])
    assert (saved["kind"], saved["name"], saved["media_type"], saved["size_bytes"], saved["sha256"]) == \
           ("file", name, media_type, len(content), sha)
    assert saved["added_by"] == "beta" and saved["review"] is False and saved["title"] == "A title"
    assert (app.state.settings.attach_dir / sha[:2] / sha).read_bytes() == content
    login(app)
    got = client.get(f"/attachment/{body['id']}")
    assert got.status_code == 200 and got.content == content
    assert got.headers["content-type"] == media_type


def test_store_modes_and_default_review(app, client, token, task, db):
    body = post(client, task, token).json()
    root = app.state.settings.attach_dir
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    sha = body["sha256"]
    assert stat.S_IMODE((root / sha[:2] / sha).stat().st_mode) == 0o600
    assert row(db, body["id"])["review"] is True
    assert not [p for p in root.iterdir() if p.name.startswith(".tmp")]


def test_blank_title_falls_back_to_name(client, token, task, db):
    body = post(client, task, token, title="  ").json()
    assert row(db, body["id"])["title"] == "shot.png"


def test_same_file_twice_is_stored_once(app, client, token, task, db):
    first = post(client, task, token).json()
    second = post(client, task, token, name="again.png", content=FILES["shot.png"][0]).json()
    assert first["id"] != second["id"] and first["sha256"] == second["sha256"]
    assert len(stored_files(app)) == 1
    assert db.execute("SELECT count(*) AS n FROM agent_task_attachments").fetchone()["n"] == 2


# -- tokens ------------------------------------------------------------------------------------------

def test_missing_and_bad_token(app, client, token, task):
    assert post(client, task, None).status_code == 401
    assert post(client, task, "wrong").status_code == 401
    assert post(client, task, token[:-1]).status_code == 401
    assert client.post(f"/api/tasks/{task}/attachments", files={"file": ("a.png", b"x")},
                       headers={"Authorization": f"Basic {token}"}).status_code == 401
    assert stored_files(app) == []


def test_token_file_holds_only_hashes(app, token):
    path = app.state.settings.config_dir / "agent_tokens.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert token not in path.read_text()
    assert json.loads(path.read_text()) == {"beta": hashlib.sha256(token.encode()).hexdigest()}


def test_each_host_has_its_own_token_and_rotation_replaces(app):
    config = app.state.settings.config_dir
    a, b = store.create_token(config, "alpha", hosts=HOSTS), store.create_token(config, "delta", hosts=HOSTS)
    assert store.host_for_token(config, a, HOSTS) == "alpha" and store.host_for_token(config, b, HOSTS) == "delta"
    a2 = store.create_token(config, "alpha", HOSTS)
    assert store.host_for_token(config, a, HOSTS) is None and store.host_for_token(config, a2, HOSTS) == "alpha"
    with pytest.raises(ValueError):
        store.create_token(config, "evil", HOSTS)
    # a host the registry no longer lists for uploads: its token stops working
    assert store.host_for_token(config, a2, ("delta",)) is None
    with pytest.raises(ValueError):
        store.create_token(config, "alpha", ())


def test_cookie_session_cannot_upload(app, client, task, monkeypatch):
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    cookie = auth._session_serializer(app.state.settings.config_dir).dumps({"user": "owner", "csrf": "c"})
    client.cookies.set(auth.COOKIE, cookie)
    response = client.post(f"/api/tasks/{task}/attachments", files={"file": ("a.png", FILES["shot.png"][0])},
                           headers={"X-CSRF-Token": "c"})
    assert response.status_code == 401 and stored_files(app) == []


def test_open_lan_session_cannot_upload(env, data, task, monkeypatch):
    monkeypatch.setenv("TASKDESK_OPEN_LAN", "1")
    monkeypatch.setattr(auth, "is_local_client", lambda request: True)
    application = create_app()
    application.state.db = data
    client = TestClient(application)
    assert client.get("/healthz").status_code == 200
    response = client.post(f"/api/tasks/{task}/attachments", files={"file": ("a.png", FILES["shot.png"][0])})
    assert response.status_code == 401 and stored_files(application) == []


def test_unknown_task_is_404(client, token):
    assert post(client, 999999, token).status_code == 404
    assert post(client, 2 ** 70, token).status_code == 422


# -- refusals ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(f"x{ext}" for ext in store.REFUSED_EXTENSIONS))
def test_refused_extensions(app, client, token, task, name):
    assert post(client, task, token, name=name, content=b"<html>hi</html>\n").status_code == 415
    assert stored_files(app) == []


@pytest.mark.parametrize("name", ["noext", "x.docx", "x.zip", "x.bin", "x.tar.gz", "x.PNG.exe", "x.php", "x."])
def test_unknown_extensions_refused(client, token, task, name):
    assert post(client, task, token, name=name, content=b"hello").status_code == 415


@pytest.mark.parametrize("name,content", [
    ("shot.png", b"GIF89a" + PAD),               # right family, wrong signature
    ("clip.mp4", b"\x89PNG\r\n\x1a\n" + PAD),
    ("song.mp3", b"%PDF-1.4" + PAD),
    ("report.pdf", b"<html><script>1</script></html>" + PAD),
    ("pic.webp", b"RIFF\x00\x00\x00\x00WAVE" + PAD),
    ("sound.wav", b"RIFF\x00\x00\x00\x00WEBP" + PAD),
    ("short.png", b"\x89PN"),
])
def test_wrong_signature_with_allowed_extension(app, client, token, task, name, content):
    assert post(client, task, token, name=name, content=content).status_code == 415
    assert stored_files(app) == []


@pytest.mark.parametrize("name", ["a.png", "a.mp4", "a.pdf", "a.txt", "a.md", "a.json", "a.mp3"])
@pytest.mark.parametrize("content", [
    b"\x7fELF\x02\x01\x01" + PAD,
    b"\xcf\xfa\xed\xfe" + PAD,
    b"\xca\xfe\xba\xbe" + PAD,
    b"MZ\x90\x00" + PAD,
    b"PK\x03\x04" + PAD,
])
def test_executable_and_zip_signatures_refused(app, client, token, task, name, content):
    assert post(client, task, token, name=name, content=content).status_code == 415
    assert stored_files(app) == []


@pytest.mark.parametrize("content", [b"ab\x00cd", b"\xff\xfe\xfa not utf8", "é".encode("latin-1") * 3])
def test_text_must_be_utf8_without_nul(app, client, token, task, content):
    assert post(client, task, token, name="n.txt", content=content).status_code == 415
    assert stored_files(app) == []


def test_empty_file_and_missing_file_part(client, token, task):
    assert post(client, task, token, name="e.txt", content=b"").status_code == 400
    response = client.post(f"/api/tasks/{task}/attachments", data={"title": "t"},
                           headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 400
    response = client.post(f"/api/tasks/{task}/attachments", json={"a": 1},
                           headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 400


def test_bad_review_value(client, token, task):
    assert post(client, task, token, review="maybe").status_code == 400


def test_too_many_form_parts_refused(app, client, token, task):
    extra = {f"f{i}": "x" for i in range(10)}
    res = client.post(f"/api/tasks/{task}/attachments", files={"file": ("shot.png", FILES["shot.png"][0])},
                      data={"title": "t", **extra}, headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 400 and "form parts" in res.json()["error"]
    assert stored_files(app) == []


def test_huge_part_header_refused(app, client, token, task):
    boundary = "b0undary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"title\"\r\nX-Pad: {'a' * 9000}\r\n\r\nt\r\n"
            f"--{boundary}--\r\n").encode()
    res = client.post(f"/api/tasks/{task}/attachments", content=body,
                      headers={"Authorization": f"Bearer {token}",
                               "Content-Type": f"multipart/form-data; boundary={boundary}"})
    assert res.status_code == 400  # python_multipart's own header limit or ours, never a 500
    assert stored_files(app) == []


def test_malformed_multipart_is_400_not_500(app, client, token, task):
    boundary = "b0undary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.png\"\r\n"
            "no blank line").encode()
    for junk in (body, b"--b0undary\r\n\x00\x01garbage", f"--{boundary}\r\nBroken header line\r\n\r\n".encode()):
        res = client.post(f"/api/tasks/{task}/attachments", content=junk,
                          headers={"Authorization": f"Bearer {token}",
                                   "Content-Type": f"multipart/form-data; boundary={boundary}"})
        assert res.status_code == 400, (junk, res.status_code)
    assert stored_files(app) == []


# -- size caps ---------------------------------------------------------------------------------------

def test_caps_match_the_plan():
    mb = store.MB
    caps = {ext: kind.cap // mb for ext, kind in store.ALLOWED.items()}
    assert {caps[e] for e in (".md", ".txt", ".csv", ".json", ".yaml")} == {2}
    assert {caps[e] for e in (".png", ".jpg", ".gif", ".webp")} == {15}
    assert {caps[e] for e in (".mp3", ".m4a", ".ogg", ".wav", ".aac")} == {50}
    assert {caps[e] for e in (".mp4", ".mov", ".webm", ".pdf")} == {200}
    assert store.TASK_CAP == 500 * mb and store.STORE_QUOTA == 20 * 1024 * mb


@pytest.mark.parametrize("name", ["shot.png", "song.mp3", "clip.mp4", "report.pdf", "notes.md"])
def test_oversize_per_type(app, client, token, task, monkeypatch, name):
    monkeypatch.setitem(store.ALLOWED, "." + name.rsplit(".", 1)[1], replace(store.kind_of(name), cap=200))
    content, _ = FILES[name]
    content = content + (b"a" * 300 if name.endswith(".md") else b"\x00" * 300)
    assert post(client, task, token, name=name, content=content).status_code == 413
    assert stored_files(app) == []
    ok = content[:150] if not name.endswith(".md") else b"# short\n"
    assert post(client, task, token, name=name, content=ok).status_code == 201


def test_real_text_cap_two_megabytes(app, client, token, task):
    assert post(client, task, token, name="big.txt", content=b"a" * (2 * store.MB + 1)).status_code == 413
    assert post(client, task, token, name="ok.txt", content=b"a" * (2 * store.MB)).status_code == 201
    assert not [p for p in app.state.settings.attach_dir.iterdir() if p.name.startswith(".tmp")]


def test_per_task_cap(app, client, token, task, data, monkeypatch):
    monkeypatch.setattr(store, "TASK_CAP", 1000)
    first = post(client, task, token, name="a.txt", content=b"a" * 600)
    assert first.status_code == 201
    assert post(client, task, token, name="b.txt", content=b"b" * 600).status_code == 413
    assert post(client, task, token, name="c.txt", content=b"c" * 400).status_code == 201
    other = data.create({"title": "other", "assignee": "owner"})
    assert post(client, other, token, name="b.txt", content=b"b" * 600).status_code == 201


def test_removed_attachment_frees_task_budget(client, token, task, db, monkeypatch):
    monkeypatch.setattr(store, "TASK_CAP", 1000)
    first = post(client, task, token, name="a.txt", content=b"a" * 800).json()
    assert post(client, task, token, name="b.txt", content=b"b" * 800).status_code == 413
    db.execute("SELECT task_attach_remove(%s, 'owner')", (first["id"],))
    assert post(client, task, token, name="b.txt", content=b"b" * 800).status_code == 201


def test_store_quota(app, client, token, task, data, monkeypatch):
    monkeypatch.setattr(store, "STORE_QUOTA", 1000)
    assert post(client, task, token, name="a.txt", content=b"a" * 700).status_code == 201
    other = data.create({"title": "other", "assignee": "owner"})
    response = post(client, other, token, name="b.txt", content=b"b" * 700)
    assert response.status_code == 413 and "quota" in response.json()["error"]
    assert len(stored_files(app)) == 1


# -- traversal ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["../../evil.png", "..\\..\\evil.png", "/etc/passwd.png", "a/b/../../../c.png",
                                  "..%2f..%2fevil.png"])
def test_traversal_in_upload_names_never_reaches_disk_paths(app, client, token, task, db, env, name):
    response = post(client, task, token, name=name, content=FILES["shot.png"][0])
    if response.status_code == 201:
        saved = row(db, response.json()["id"])
        assert "/" not in saved["name"] and "\\" not in saved["name"]
    root = app.state.settings.attach_dir
    for path in env.rglob("*"):
        assert path == env or path.is_dir() or root in path.parents or env / "config" in path.parents
    assert not list(env.glob("evil*")) and not (env.parent / "evil.png").exists()
    sha = hashlib.sha256(FILES["shot.png"][0]).hexdigest()
    assert stored_files(app) in ([], [root / sha[:2] / sha])


@pytest.mark.parametrize("sha", ["../" * 3 + "etc/passwd", "a" * 63, "A" * 64, "a" * 64 + "\n", "", "../" + "a" * 61,
                                 "ab/" + "a" * 60, None])
def test_path_for_rejects_anything_but_a_lowercase_sha(tmp_path, sha):
    (tmp_path / "aa").mkdir()
    (tmp_path / "aa" / ("a" * 64)).write_bytes(b"x")
    assert store.path_for(tmp_path, sha) is None
    assert store.path_for(tmp_path, "a" * 64) == (tmp_path / "aa" / ("a" * 64)).resolve()


def test_path_for_does_not_follow_a_symlink_out(tmp_path):
    root = tmp_path / "root"
    (root / "aa").mkdir(parents=True)
    secret = tmp_path / "secret"
    secret.write_text("s")
    (root / "aa" / ("a" * 64)).symlink_to(secret)
    assert store.path_for(root, "a" * 64) is None


@pytest.mark.parametrize("url", ["/attachment/..%2f..%2fetc%2fpasswd", "/attachment/abc", "/attachment/0",
                                 "/attachment/-1", "/attachment/99999999999999999999999", "/attachment/1/..%2f..%2fx"])
def test_traversal_in_attachment_ids_and_names(app, client, token, task, url):
    post(client, task, token)
    login(app)
    assert client.get(url, follow_redirects=False).status_code in (307, 404, 422)


def test_forged_sha_row_cannot_read_outside_the_store(app, client, task, db, env):
    # A row can only hold a 64-hex sha (CHECK), and the route also validates it: nothing outside the store is read.
    login(app)
    secret = env / "secret.txt"
    secret.write_text("secret")
    new = db.execute(
        "SELECT task_attach('owner', %s, 'file', 't', 'x.txt', 'text/plain', 6, %s, NULL, true) AS id",
        (task, "f" * 64)).fetchone()["id"]
    got = client.get(f"/attachment/{new}")
    assert got.status_code == 404 and got.text == "file not on this host"


# -- the file route ----------------------------------------------------------------------------------

def test_file_route_needs_login(app, client, token, task):
    body = post(client, task, token).json()
    response = client.get(f"/attachment/{body['id']}", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("/login")
    assert client.get(f"/attachment/{body['id']}/shot.png", follow_redirects=False).status_code == 303


def test_unknown_attachment_is_404(app, client):
    login(app)
    assert client.get("/attachment/424242").status_code == 404


@pytest.mark.parametrize("name", ["shot.png", "clip.mp4", "song.mp3", "report.pdf", "notes.md", "data.csv",
                                  "data.json", "app.log"])
def test_headers_on_get(app, client, token, task, name):
    content, media_type = FILES[name]
    body = post(client, task, token, name=name).json()
    login(app)
    got = client.get(f"/attachment/{body['id']}/{name}")
    assert got.status_code == 200
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["content-type"] == media_type
    assert got.headers["cache-control"] == "private, max-age=3600"
    assert got.headers["content-security-policy"] == (
        "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox")
    disposition = got.headers["content-disposition"]
    assert disposition.startswith("inline" if media_type.startswith(INLINE) else "attachment")
    assert name in disposition


def test_download_flag_forces_attachment(app, client, token, task):
    body = post(client, task, token).json()
    login(app)
    assert client.get(f"/attachment/{body['id']}?download=1").headers["content-disposition"].startswith("attachment")


def test_content_type_ignores_the_upload(app, client, token, task):
    body = client.post(f"/api/tasks/{task}/attachments", headers={"Authorization": f"Bearer {token}"},
                       files={"file": ("shot.png", FILES["shot.png"][0], "text/html")}).json()
    login(app)
    assert client.get(f"/attachment/{body['id']}").headers["content-type"] == "image/png"


def test_wrong_name_redirects_to_canonical(app, client, token, task):
    body = post(client, task, token, name="a b.png", content=FILES["shot.png"][0]).json()
    login(app)
    response = client.get(f"/attachment/{body['id']}/other.png", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == f"/attachment/{body['id']}/a%20b.png"
    assert client.get(response.headers["location"]).status_code == 200


def test_range_request(app, client, token, task):
    content = b"RIFF\x00\x00\x00\x00WAVEfmt " + bytes(range(256)) * 4
    body = post(client, task, token, name="sound.wav", content=content).json()
    login(app)
    url = f"/attachment/{body['id']}"
    got = client.get(url, headers={"Range": "bytes=10-99"})
    assert got.status_code == 206 and got.content == content[10:100]
    assert got.headers["content-range"] == f"bytes 10-99/{len(content)}"
    assert got.headers["x-content-type-options"] == "nosniff"
    tail = client.get(url, headers={"Range": "bytes=-20"})
    assert tail.status_code == 206 and tail.content == content[-20:]
    assert client.get(url).headers["accept-ranges"] == "bytes"
    assert client.get(url, headers={"Range": "bytes=99999-"}).status_code == 416


def test_missing_file_on_disk(app, client, token, task):
    body = post(client, task, token).json()
    path = store.path_for(app.state.settings.attach_dir, body["sha256"])
    path.unlink()
    login(app)
    for url in (f"/attachment/{body['id']}", f"/attachment/{body['id']}/shot.png"):
        got = client.get(url)
        assert got.status_code == 404 and got.text == "file not on this host"


def test_removed_row_is_404(app, client, token, task, db):
    body = post(client, task, token).json()
    db.execute("SELECT task_attach_remove(%s, 'owner')", (body["id"],))
    login(app)
    assert client.get(f"/attachment/{body['id']}").status_code == 404


def test_url_kind_row_is_not_a_file(app, client, task, db):
    new = db.execute("SELECT task_attach('owner', %s, 'url', 'PR', NULL, NULL, NULL, NULL, 'https://x.example/', true)"
                     " AS id", (task,)).fetchone()["id"]
    login(app)
    assert client.get(f"/attachment/{new}").status_code == 404


def test_agent_token_script(tmp_path, schema, test_dsn):
    import os
    import subprocess
    import sys
    from pathlib import Path
    script = Path(__file__).parent.parent / "scripts" / "agent_token.py"
    # the upload hosts come from the registry of the test schema (the example seed)
    env = {**os.environ, "TASKDESK_CONFIG_DIR": str(tmp_path), "TASKDESK_DSN": test_dsn, "TASKDESK_SCHEMA": schema}
    done = subprocess.run([sys.executable, str(script), "delta"], env=env, capture_output=True, text=True)  # noqa: S603
    printed = done.stdout.strip()
    assert done.returncode == 0 and store.host_for_token(tmp_path, printed, hosts=HOSTS) == "delta"
    assert printed not in (tmp_path / "agent_tokens.json").read_text()
    assert subprocess.run([sys.executable, str(script), "nope"], env=env, capture_output=True).returncode == 2  # noqa: S603


def test_reusing_a_stored_file_refreshes_its_mtime(app, client, token, task):
    """The weekly prune keeps files modified in the last hour, so a re-upload of stored bytes must touch it."""
    import os
    import time
    body = post(client, task, token).json()
    path = app.state.settings.attach_dir / body["sha256"][:2] / body["sha256"]
    old = time.time() - 3 * 86400
    os.utime(path, (old, old))
    assert post(client, task, token, title="again").status_code == 201
    assert time.time() - path.stat().st_mtime < 60


# -- range behaviour the players need (task 994) -----------------------------------------------------

MEDIA = {"clip.mp4": "video/mp4", "clip.mov": "video/quicktime", "clip.webm": "video/webm",
         "song.mp3": "audio/mpeg", "voice.m4a": "audio/mp4", "voice.ogg": "audio/ogg", "sound.wav": "audio/wav"}


def media_row(client, task, token, name):
    content = FILES[name][0][:20] + bytes(range(256)) * 2
    return post(client, task, token, name=name, content=content).json()["id"], content


@pytest.mark.parametrize("name", sorted(MEDIA))
def test_media_full_get_and_head(app, client, token, task, name):
    attachment_id, content = media_row(client, task, token, name)
    login(app)
    url = f"/attachment/{attachment_id}/{name}"
    got = client.get(url)
    assert got.status_code == 200 and got.content == content
    assert got.headers["accept-ranges"] == "bytes"
    assert got.headers["content-length"] == str(len(content))
    assert got.headers["content-type"] == MEDIA[name]
    assert got.headers["content-disposition"].startswith("inline")
    head = client.head(url)
    assert head.status_code == 200 and head.content == b""
    assert head.headers["content-length"] == str(len(content))
    assert head.headers["accept-ranges"] == "bytes" and head.headers["content-type"] == MEDIA[name]
    assert client.head(f"/attachment/{attachment_id}").status_code == 200


@pytest.mark.parametrize("name", ["clip.webm", "song.mp3"])
def test_media_range_cases(app, client, token, task, name):
    attachment_id, content = media_row(client, task, token, name)
    login(app)
    url = f"/attachment/{attachment_id}/{name}"
    size = len(content)
    probe = client.get(url, headers={"Range": "bytes=0-1"})  # Safari's probe
    assert probe.status_code == 206 and probe.content == content[:2] and len(probe.content) == 2
    assert probe.headers["content-range"] == f"bytes 0-1/{size}"
    assert probe.headers["content-type"] == MEDIA[name]
    open_ended = client.get(url, headers={"Range": "bytes=100-"})
    assert open_ended.status_code == 206 and open_ended.content == content[100:]
    assert open_ended.headers["content-range"] == f"bytes 100-{size - 1}/{size}"
    suffix = client.get(url, headers={"Range": "bytes=-50"})
    assert suffix.status_code == 206 and suffix.content == content[-50:]
    assert suffix.headers["content-range"] == f"bytes {size - 50}-{size - 1}/{size}"
    assert client.get(url, headers={"Range": f"bytes={size}-"}).status_code == 416
    assert client.get(url, headers={"Range": f"bytes={size + 10}-{size + 20}"}).status_code == 416
