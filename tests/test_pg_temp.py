"""Tests for tests/pg_temp.py and lazy PG_TEST_DSN resolution (task 2691)."""

from __future__ import annotations

import os
import subprocess
import sys

import conftest
import pg_temp
import pytest

from taskdesk.pg import inline_service


def _make_fake_bin(bin_dir):
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("initdb", "pg_ctl"):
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


def test_cleanup_stale_removes_dead_and_keeps_live(tmp_path):
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = proc.pid
    proc.wait()

    stale_dir = tmp_path / f"{pg_temp.PREFIX}stale"
    (stale_dir / "data").mkdir(parents=True)
    (stale_dir / "data" / "postmaster.pid").write_text(f"{dead_pid}\n/tmp/x\n")

    live_dir = tmp_path / f"{pg_temp.PREFIX}live"
    (live_dir / "data").mkdir(parents=True)
    (live_dir / "data" / "postmaster.pid").write_text(f"{os.getpid()}\n/tmp/y\n")

    no_pid_dir = tmp_path / f"{pg_temp.PREFIX}nopid"
    (no_pid_dir / "data").mkdir(parents=True)

    other_dir = tmp_path / "unrelated-dir"
    other_dir.mkdir()

    pg_temp.cleanup_stale(tmp_path)

    assert not stale_dir.exists()
    assert live_dir.exists()
    assert no_pid_dir.exists()
    assert other_dir.exists()
