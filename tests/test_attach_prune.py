"""scripts/attach_prune.py (task 997): temp store plus the test schema (db/migrations/020_attach_prune.sql)."""
import importlib.util
import os
import re
import time
from dataclasses import replace
from pathlib import Path

import pytest

from taskdesk.config import Settings

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "attach_prune.py"
spec = importlib.util.spec_from_file_location("attach_prune", SCRIPT)
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)

DAY = 86400
SHA = {n: (str(n) * 64)[:64] for n in "123456"}


@pytest.fixture
def settings(schema, test_dsn, tmp_path):
    return Settings(dsn=test_dsn, schema=schema, attach_dir=tmp_path / "store")


def put(settings, sha, size=100, age_s=2 * 3600):
    path = settings.attach_dir / sha[:2] / sha
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    old = time.time() - age_s
    os.utime(path, (old, old))
    return path


def closed_task(db, days, status="done"):
    tid = db.execute("SELECT task_plan('t', 'alpha', 'closed', 'b') AS id").fetchone()["id"]
    db.execute("UPDATE agent_tasks SET status = %s WHERE id = %s", (status, tid))
    db.execute("INSERT INTO agent_task_events (task_id, actor, kind, at) "
               "VALUES (%s, 'x', %s, now() - make_interval(days => %s))", (tid, status, days))
    return tid


def attach(db, tid, sha, name="f.png"):
    return db.execute("SELECT task_attach('alpha', %s, 'file', 'T', %s, 'image/png', 100, %s) AS id",
                      (tid, name, sha)).fetchone()["id"]


def removed(db, aid):
    return db.execute("SELECT removed_at FROM agent_task_attachments WHERE id = %s", (aid,)).fetchone()["removed_at"]


def test_eligible_row_pruned_and_its_file_deleted(db, settings):
    old, young = closed_task(db, 181), closed_task(db, 179)
    a, b = attach(db, old, SHA["1"]), attach(db, young, SHA["2"])
    f1, f2 = put(settings, SHA["1"], 300), put(settings, SHA["2"], 200)
    res = prune.run(settings)
    assert removed(db, a) is not None and removed(db, b) is None
    assert not f1.exists() and f2.exists()
    assert (res.rows_pruned, res.deleted, res.deleted_bytes, res.files, res.used) == (1, 1, 300, 1, 200)
    ev = db.execute("SELECT actor FROM agent_task_events WHERE kind = 'attachment_removed'").fetchall()
    assert [e["actor"] for e in ev] == ["taskdesk-prune"]


def test_file_shared_with_a_live_row_is_kept(db, settings):
    gone, live = attach(db, closed_task(db, 300), SHA["1"]), attach(db, closed_task(db, 1, "cancelled"), SHA["1"])
    path = put(settings, SHA["1"])
    res = prune.run(settings)
    assert removed(db, gone) is not None and removed(db, live) is None
    assert path.exists() and res.rows_pruned == 1 and res.deleted == 0


def test_unreferenced_old_file_deleted_but_fresh_one_kept(db, settings):
    old = put(settings, SHA["3"], age_s=2 * 3600)
    fresh = put(settings, SHA["4"], age_s=600)
    res = prune.run(settings)
    assert not old.exists() and fresh.exists()
    assert res.deleted == 1 and res.files == 1


def test_a_row_removed_earlier_does_not_keep_its_file(db, settings):
    a = attach(db, closed_task(db, 1), SHA["5"])
    db.execute("SELECT task_attach_remove(%s, 'owner')", (a,))
    path = put(settings, SHA["5"])
    prune.run(settings)
    assert not path.exists()


def test_temp_files(db, settings):
    root = settings.attach_dir
    root.mkdir(parents=True)
    old, new = root / ".tmp-aaaa", root / ".tmp-bbbb"
    old.write_bytes(b"x"), new.write_bytes(b"x")
    t = time.time() - 25 * 3600
    os.utime(old, (t, t))
    res = prune.run(settings)
    assert not old.exists() and new.exists() and res.temp_deleted == 1


def test_junk_names_and_links_are_ignored(db, settings, tmp_path):
    root = settings.attach_dir
    old = time.time() - 3 * DAY
    junk = [root / "ab" / "notasha", root / "ab" / ("c" * 64),          # wrong prefix for the sha
            root / "zz" / (("z" * 63) + "1"), root / "readme.txt", root / ".tmp-x.keep" / "f"]
    for p in junk:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"junk")
        os.utime(p, (old, old))
    outside = tmp_path / "outside"
    outside.write_bytes(b"precious")
    os.utime(outside, (old, old))
    (root / "dd").mkdir()
    (root / "dd" / ("d" * 64)).symlink_to(outside)            # a symlink named like a stored file
    (root / "ee").symlink_to(tmp_path)                          # a symlinked prefix directory
    (root / ".tmp-link").symlink_to(outside)                    # a symlinked temp name
    os.utime(root / ".tmp-link", (old, old), follow_symlinks=False)
    res = prune.run(settings)
    assert all(p.exists() for p in junk) and outside.read_bytes() == b"precious"
    assert (root / "dd" / ("d" * 64)).is_symlink() and (root / ".tmp-link").is_symlink()
    assert (res.deleted, res.temp_deleted, res.files) == (0, 0, 0)


def test_summary_line_format(db, settings):
    attach(db, closed_task(db, 1), SHA["1"])
    put(settings, SHA["1"], size=5 * 1024 * 1024)
    gone = put(settings, SHA["2"], size=2048)
    res = prune.run(settings)
    line = res.line(20 * 1024 ** 3)
    assert not gone.exists()
    assert re.fullmatch(r"attach-prune: store 5\.0 MB of 20 GB \(0%\), 1 files, 0 rows pruned, "
                        r"1 files deleted \(2\.0 KB\), 0 temp files deleted", line)
    assert "\n" not in line
    assert replace(res, dry_run=True).line(20 * 1024 ** 3).endswith("[dry run: nothing changed]")


def test_main_prints_exactly_one_summary_line(db, settings, monkeypatch, capsys):
    monkeypatch.setenv("TASKDESK_DSN", settings.dsn)
    monkeypatch.setenv("TASKDESK_SCHEMA", settings.schema)
    monkeypatch.setenv("TASKDESK_ATTACH_DIR", str(settings.attach_dir))
    put(settings, SHA["1"])
    assert prune.main([]) == 0
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1 and out.startswith("attach-prune: store ")
    assert prune.main(["--bogus"]) == 2


def test_dry_run_changes_nothing(db, settings):
    a = attach(db, closed_task(db, 400), SHA["1"])
    f1, orphan = put(settings, SHA["1"]), put(settings, SHA["2"])
    tmp = settings.attach_dir / ".tmp-old"
    tmp.write_bytes(b"x")
    t = time.time() - 30 * 3600
    os.utime(tmp, (t, t))
    events = db.execute("SELECT count(*) AS n FROM agent_task_events").fetchone()["n"]
    res = prune.run(settings, dry_run=True)
    assert (res.rows_pruned, res.deleted, res.temp_deleted) == (1, 2, 1)
    assert removed(db, a) is None and f1.exists() and orphan.exists() and tmp.exists()
    assert db.execute("SELECT count(*) AS n FROM agent_task_events").fetchone()["n"] == events


def test_missing_store_directory_is_fine(db, settings):
    res = prune.run(settings)
    assert (res.files, res.deleted, res.temp_deleted) == (0, 0, 0)
