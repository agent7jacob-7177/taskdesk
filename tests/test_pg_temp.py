"""Cleanup of leftover throwaway instances (tests/pg_temp.py). No database needed."""

import fcntl
import os
import subprocess
import sys
import time

import pg_temp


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
    pg_temp.cleanup_stale(tmp_path)
    assert sorted(p.name.removeprefix(pg_temp.PREFIX) for p in tmp_path.iterdir()) == [
        "fresh", "live", "nopid", "starting"]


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
