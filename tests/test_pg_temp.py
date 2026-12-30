"""Tests for tests/pg_temp.py and lazy PG_TEST_DSN resolution (task 2691)."""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import time

import conftest
import pg_temp
import pytest

from taskdesk.pg import inline_service


def _make_fake_bin(bin_dir, names=("initdb", "pg_ctl", "postgres")):
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        exe = bin_dir / name
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)


def test_dsn_override_wins(monkeypatch):
    override = "postgresql://user@127.0.0.1:59999/custom_db"
    monkeypatch.setenv("PG_TEST_DSN", override)
    monkeypatch.setattr(conftest, "_cached_dsn", None)
    monkeypatch.setattr(conftest, "_temp_pg", None)

    def _boom(*args, **kwargs):
        raise AssertionError("PgTemp should not be started when PG_TEST_DSN is set")

    monkeypatch.setattr(conftest, "PgTemp", _boom)
    assert conftest.get_dsn() == override


def test_no_fallback_to_service_agent_db_and_pgservicefile_isolated(monkeypatch, tmp_path):
    monkeypatch.delenv("PG_TEST_DSN", raising=False)
    monkeypatch.setattr(conftest, "_cached_dsn", None)
    monkeypatch.setattr(conftest, "_temp_pg", None)

    class _FakePgTemp:
        def __init__(self, *, dbname="postgres", **_kwargs):
            self.dbname = dbname
            self.stopped = False

        def start(self):
            svc = tmp_path / "pg_service.conf"
            svc.write_text(f"[agent_db]\nhost={tmp_path}\nport=5432\nuser=postgres\ndbname={self.dbname}\n")
            monkeypatch.setenv("PGSERVICEFILE", str(svc))
            return f"host={tmp_path} port=5432 user=postgres dbname={self.dbname}"

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(conftest, "PgTemp", _FakePgTemp)
    monkeypatch.setattr(conftest, "_bootstrap_temp_db", lambda _dsn: None)
    try:
        dsn = conftest.get_dsn()
        assert "service=agent_db" not in dsn
        assert str(tmp_path) in dsn
        expanded = inline_service("service=agent_db")
        assert str(tmp_path) in expanded
        assert "service=" not in expanded
    finally:
        conftest._stop_temp_pg()
        monkeypatch.setattr(conftest, "_cached_dsn", None)


def test_default_settings_never_name_a_real_host_before_the_instance_runs(tmp_path):
    """A new session with a real-looking service file and an exported DSN: neither may be used."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".pg_service.conf").write_text("[agent_db]\nhost=live.invalid\ndbname=agent_db\n")
    env = {k: v for k, v in os.environ.items() if k not in ("PG_TEST_DSN", "PGSERVICEFILE")}
    env |= {"HOME": str(home), "TASKDESK_DSN": "host=live.invalid dbname=agent_db"}
    code = ("import conftest\nfrom taskdesk.config import Settings\nfrom taskdesk.pg import inline_service\n"
            "print(inline_service(Settings().dsn))\n")
    tests_dir = os.path.dirname(os.path.abspath(conftest.__file__))
    env["PYTHONPATH"] = os.pathsep.join([tests_dir, os.path.dirname(tests_dir)])
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,  # noqa: S603
                         text=True, check=True).stdout
    assert "live.invalid" not in out
    assert out.strip() == "service=agent_db"  # unresolved: libpq refuses it, no host is contacted


def test_missing_binaries_gives_clear_error(tmp_path):
    linux_root = tmp_path / "linux"
    homebrew_root = tmp_path / "homebrew"
    # Version 15 must be ignored because 16+ is required.
    _make_fake_bin(linux_root / "15" / "bin")

    with pytest.raises(pg_temp.PgTempError, match=r"PostgreSQL 16\+.*PG_TEST_DSN"):
        pg_temp.find_pg_binaries(path_env="", linux_root=linux_root, homebrew_root=homebrew_root)


def test_find_pg_binaries_picks_highest_version(tmp_path):
    linux_root = tmp_path / "linux"
    homebrew_root = tmp_path / "homebrew"
    _make_fake_bin(linux_root / "16" / "bin")
    _make_fake_bin(linux_root / "18" / "bin")
    _make_fake_bin(homebrew_root / "postgresql@17" / "bin")

    initdb, pg_ctl = pg_temp.find_pg_binaries(path_env="", linux_root=linux_root, homebrew_root=homebrew_root)
    assert initdb == linux_root / "18" / "bin" / "initdb"
    assert pg_ctl == linux_root / "18" / "bin" / "pg_ctl"


def test_find_pg_binaries_homebrew_fallback(tmp_path):
    linux_root = tmp_path / "linux"
    homebrew_root = tmp_path / "homebrew"
    _make_fake_bin(homebrew_root / "postgresql@17" / "bin")

    initdb, pg_ctl = pg_temp.find_pg_binaries(path_env="", linux_root=linux_root, homebrew_root=homebrew_root)
    assert initdb == homebrew_root / "postgresql@17" / "bin" / "initdb"
    assert pg_ctl == homebrew_root / "postgresql@17" / "bin" / "pg_ctl"


def test_find_pg_binaries_skips_incomplete_path_dir_for_homebrew(tmp_path):
    incomplete = tmp_path / "path_incomplete"
    _make_fake_bin(incomplete, names=("initdb", "pg_ctl"))
    homebrew_root = tmp_path / "homebrew"
    _make_fake_bin(homebrew_root / "postgresql@18" / "bin")

    initdb, pg_ctl = pg_temp.find_pg_binaries(
        path_env=str(incomplete),
        linux_root=tmp_path / "linux",
        homebrew_root=homebrew_root,
    )
    assert initdb == homebrew_root / "postgresql@18" / "bin" / "initdb"
    assert pg_ctl == homebrew_root / "postgresql@18" / "bin" / "pg_ctl"


def test_find_pg_binaries_uses_complete_path_dir(tmp_path):
    complete = tmp_path / "path_complete"
    _make_fake_bin(complete)

    initdb, pg_ctl = pg_temp.find_pg_binaries(
        path_env=str(complete),
        linux_root=tmp_path / "linux",
        homebrew_root=tmp_path / "homebrew",
    )
    assert initdb == complete / "initdb"
    assert pg_ctl == complete / "pg_ctl"


def test_find_pg_binaries_skips_split_symlink_path_dir_for_homebrew(tmp_path):
    client_only = tmp_path / "client_only"
    _make_fake_bin(client_only, names=("initdb", "pg_ctl"))
    other_server = tmp_path / "other_server"
    _make_fake_bin(other_server, names=("postgres",))

    path_dir = tmp_path / "path_links"
    path_dir.mkdir()
    (path_dir / "initdb").symlink_to(client_only / "initdb")
    (path_dir / "pg_ctl").symlink_to(client_only / "pg_ctl")
    (path_dir / "postgres").symlink_to(other_server / "postgres")

    homebrew_root = tmp_path / "homebrew"
    _make_fake_bin(homebrew_root / "postgresql@18" / "bin")

    initdb, pg_ctl = pg_temp.find_pg_binaries(
        path_env=str(path_dir),
        linux_root=tmp_path / "linux",
        homebrew_root=homebrew_root,
    )
    assert initdb == homebrew_root / "postgresql@18" / "bin" / "initdb"
    assert pg_ctl == homebrew_root / "postgresql@18" / "bin" / "pg_ctl"


def test_find_pg_binaries_follows_complete_symlink_path_dir(tmp_path):
    target_bin = tmp_path / "real_pg" / "bin"
    _make_fake_bin(target_bin)

    path_dir = tmp_path / "path_links"
    path_dir.mkdir()
    for name in ("initdb", "pg_ctl", "postgres"):
        (path_dir / name).symlink_to(target_bin / name)

    initdb, pg_ctl = pg_temp.find_pg_binaries(
        path_env=str(path_dir),
        linux_root=tmp_path / "linux",
        homebrew_root=tmp_path / "homebrew",
    )
    assert initdb == target_bin / "initdb"
    assert pg_ctl == target_bin / "pg_ctl"


def test_find_pg_binaries_only_incomplete_dirs_raises(tmp_path):
    incomplete_path = tmp_path / "path_incomplete"
    _make_fake_bin(incomplete_path, names=("initdb", "pg_ctl"))
    linux_root = tmp_path / "linux"
    _make_fake_bin(linux_root / "18" / "bin", names=("initdb", "pg_ctl"))
    homebrew_root = tmp_path / "homebrew"
    _make_fake_bin(homebrew_root / "postgresql@18" / "bin", names=("initdb", "pg_ctl"))

    with pytest.raises(pg_temp.PgTempError, match=r"PostgreSQL 16\+.*PG_TEST_DSN"):
        pg_temp.find_pg_binaries(
            path_env=str(incomplete_path),
            linux_root=linux_root,
            homebrew_root=homebrew_root,
        )


def _leftover(base, name, pid=None, lock=False, age=0):
    """A directory as a run leaves it; with lock=True also an unheld lock file."""
    root = base / f"{pg_temp.PREFIX}{name}"
    (root / "data").mkdir(parents=True)
    if pid:
        (root / "data" / "postmaster.pid").write_text(f"{pid}\n")
    if lock:
        (root / pg_temp.LOCK_NAME).touch()
    if age:
        then = time.time() - age
        os.utime(root, (then, then))
    return root


def _dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_cleanup_keeps_a_directory_whose_lock_is_held(tmp_path):
    """The owner may run in another pid namespace: its pid does not exist here."""
    root = _leftover(tmp_path, "held", pid=_dead_pid(), lock=True, age=2 * pg_temp.UNLOCKED_MAX_AGE)
    with (root / pg_temp.LOCK_NAME).open() as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        pg_temp.cleanup_stale(tmp_path)
        assert root.exists()


def test_cleanup_removes_a_directory_whose_lock_is_free(tmp_path):
    root = _leftover(tmp_path, "free", pid=os.getpid(), lock=True)
    pg_temp.cleanup_stale(tmp_path)
    assert not root.exists()


def test_cleanup_without_a_lock_file_needs_a_dead_pid_and_a_day(tmp_path):
    old = 2 * pg_temp.UNLOCKED_MAX_AGE
    _leftover(tmp_path, "fresh", pid=_dead_pid())
    _leftover(tmp_path, "starting")
    _leftover(tmp_path, "live", pid=os.getpid(), age=old)
    _leftover(tmp_path, "nopid", age=old)
    _leftover(tmp_path, "dead", pid=_dead_pid(), age=old)
    (tmp_path / "unrelated").mkdir()
    pg_temp.cleanup_stale(tmp_path)
    assert sorted(p.name.removeprefix(pg_temp.PREFIX) for p in tmp_path.iterdir()) == [
        "fresh", "live", "nopid", "starting", "unrelated"]


def test_lock_is_held_by_the_owner_only(tmp_path):
    """Neither a started program nor a forked child keeps the lock, else a crashed run would never look dead."""
    root = _leftover(tmp_path, "owned")
    fd = pg_temp._take_lock(root)
    read_end, write_end = os.pipe()
    ready_read, ready_write = os.pipe()
    started = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                               stdin=subprocess.PIPE, close_fds=False)
    child = os.fork()
    if child == 0:
        os.close(write_end)
        os.write(ready_write, b"1")  # the at-fork hook has run
        os.read(read_end, 1)
        os._exit(0)
    try:
        os.read(ready_read, 1)
        pg_temp.cleanup_stale(tmp_path)
        assert root.exists()
        pg_temp._release_lock(fd)
        pg_temp.cleanup_stale(tmp_path)
        assert not root.exists()
    finally:
        os.close(write_end)
        os.close(read_end)
        os.close(ready_read)
        os.close(ready_write)
        os.waitpid(child, 0)
        started.communicate()
