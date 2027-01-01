"""tests/e2e/preview.py (task 2703): the made-up quota readings give every verdict of the Usage page, the wiki is a
repository with its history, and the preview starts, answers and leaves nothing behind. No browser is needed."""
import importlib.util
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pg_temp import PgTempError, find_pg_binaries

from taskdesk import quota, usage

ROOT = Path(__file__).resolve().parent.parent
PREVIEW = ROOT / "tests" / "e2e" / "preview.py"
_spec = importlib.util.spec_from_file_location("preview", PREVIEW)
preview = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(preview)


def fetch(url):
    """Prometheus as preview.py's readings answer it, without a server."""
    path, _, query = url.partition("?")
    q = dict(urllib.parse.parse_qsl(query))
    now = time.time()
    if path.endswith("/query"):
        result = [{"metric": m, "value": [now, str(v)]} for m, v in preview.series(q["query"], now)]
    else:
        result = preview.series_range(q["query"], float(q["start"]), float(q["end"]), float(q["step"]), now)
    return {"status": "success", "data": {"result": result}}


@pytest.fixture
def readings():
    quota._cache.clear()
    now = datetime.now(UTC)
    yield usage.usage(now, fetch=fetch), usage.history(now, fetch=fetch), now
    quota._cache.clear()


def verdict(window, history, period, now):
    """The verdict of docs/PAGES.md "Usage"."""
    used = window.used_pct
    if window.resets_at is None:
        return "nearly full" if used >= 80 else "fine"
    left = window.resets_at - now
    elapsed = 1 - left / period
    if elapsed < 0.1 and used < 50:
        return "just reset"
    even = used / elapsed
    if even <= 100:
        return "on pace"
    if period >= timedelta(hours=48):
        before = min(history, key=lambda p: abs(p[0] - (now - timedelta(hours=48))))[1]
        if used + (used - before) * (left / timedelta(hours=48)) <= 100:
            return "slowing down"
    return "runs out early"


def test_every_verdict_of_the_usage_page(readings):
    found, history, now = readings
    assert found.ok and not any(a.stale for a in found.allowances)
    windows = {(a.key, w.label): w for a in found.allowances for w in a.windows}
    week, hours = timedelta(days=7), timedelta(hours=5)

    def of(key, label, period, series=None):
        return verdict(windows[key, label], history.get(series), period, now)

    assert of("claude", "Weekly", week, "Claude weekly") == "on pace"  # the main allowance
    assert of("claude", "5 h", hours) == "just reset"
    assert of("gemini", "Weekly", week, "Gemini weekly") == "runs out early"
    assert windows["gemini", "Weekly"].used_pct < 90  # amber
    assert of("gemini", "5 h", hours) == "runs out early"
    assert windows["gemini", "5 h"].used_pct >= 90  # red
    assert of("claude_gpt", "Weekly", week, "Claude/GPT weekly") == "slowing down"
    assert windows["claude_gpt", "5 h"].used_pct < 5  # only in the table
    assert of("actions:example-org", "Storage", None) == "nearly full"
    assert of("actions:example-user", "Storage", None) == "fine"
    assert windows["actions:example-user", "Minutes"].used_pct < 5
    assert of("chatgpt", "Weekly", week, "ChatGPT weekly") == "on pace"
    assert of("chatgpt", "5 h", hours) == "on pace"
    credit = windows["claude_api", "Monthly"]
    assert (credit.used_pct, credit.detail) == (0, "$0.00 of $95.00 · closed for agents")


def test_history_ends_at_the_value_read_now(readings):
    found, history, now = readings
    windows = {(a.key, w.label): w for a in found.allowances for w in a.windows}
    for name, key in (("Claude weekly", "claude"), ("Gemini weekly", "gemini"), ("Claude/GPT weekly", "claude_gpt"),
                      ("ChatGPT weekly", "chatgpt")):
        assert history[name][-1][1] == pytest.approx(windows[key, "Weekly"].used_pct, abs=1), name
    assert {"Actions, example-org", "Actions, example-user"} <= history.keys()


def test_weekly_resets_move_on(readings):
    """The calendar reads past resets from the range: the reset time jumps when the old one has come."""
    _found, _history, now = readings
    events = quota.quota_events(now - timedelta(days=9), now + timedelta(days=9), now, fetch=fetch)
    assert not events["stale"]
    weekly = [e["at"] for e in events["events"] if e["provider"] == quota.CLAUDE and e["window"] == "weekly"]
    assert any(at < now for at in weekly) and any(at > now for at in weekly)


def test_wiki_is_a_repository_with_five_commits(tmp_path, monkeypatch):
    other = tmp_path / "other.git"
    monkeypatch.setenv("GIT_DIR", str(other))  # as inside a git hook: the commits must not land there
    preview.build_wiki(tmp_path / "wiki")
    assert not other.exists()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path / "wiki"), *args], env=env, check=True,  # noqa: S603, S607
                              capture_output=True, text=True).stdout.splitlines()

    assert len(git("log", "--format=%s")) == 5
    assert git("status", "--porcelain") == []
    in_repository = set(git("ls-files"))
    source = preview.WIKI_SOURCE
    assert in_repository == {p.relative_to(source).as_posix() for p in source.rglob("*.md")}


def test_a_taken_port_is_refused(capsys):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        assert preview.main(["--port", str(taken.getsockname()[1])]) == 1
    assert "is taken" in capsys.readouterr().err


@pytest.mark.parametrize("stop", [signal.SIGINT, signal.SIGTERM])
def test_preview_runs_and_cleans_up(stop):
    try:
        find_pg_binaries()
    except PgTempError:
        pytest.skip("no PostgreSQL server binaries: the preview starts its own instance")
    if not shutil.which("git"):
        pytest.skip("no git")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k != "PGSERVICEFILE"}
    proc = subprocess.Popen([sys.executable, str(PREVIEW), "--port", str(port)], cwd=ROOT, env=env,  # noqa: S603
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        ready, _, _ = select.select([proc.stdout], [], [], 90)
        line = proc.stdout.readline() if ready else ""
        if f"http://127.0.0.1:{port}/" not in line:  # show all it said: the first line of a traceback tells nothing
            proc.terminate()
            pytest.fail(line + proc.communicate(timeout=30)[0])
        for path in ("/healthz", "/board", "/finance/usage", "/wiki/orchard/release-plan.md"):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=20) as r:  # noqa: S310
                assert r.status == 200, path
        made = [Path(p) for p in re.search(r"removes (\S+) and (\S+)\)", line).groups()]
        assert all(p.is_dir() for p in made), made
        proc.send_signal(stop)
        assert proc.wait(30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    assert not any(p.exists() for p in made)
    assert preview.port_is_free(port)
