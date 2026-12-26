#!/usr/bin/env python3
"""The work of run_ci.sh: load made-up data into the empty database E2E_DSN, start the app (devapp.py) on a free
loopback port and run the walks. Usage (through run_ci.sh): run_ci.py SCREENSHOT_DIR

The data is db/seed/demo/, then seed.sql here; the wiki and Prometheus are preview.py's made-up ones. walk_wiki.py gets
an app with wiki_fixture/wiki instead, walk_auth.py starts its own.
Exit codes: 0 every walk passed, 1 a walk failed or skipped a part or the app logged a Traceback, 2 E2E_DSN refused.
"""
import contextlib
import importlib.util
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

E2E = Path(__file__).resolve().parent
ROOT = E2E.parents[1]
LOOPBACK = ("127.0.0.1", "localhost", "::1")

_spec = importlib.util.spec_from_file_location("preview", E2E / "preview.py")
preview = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(preview)
shots = preview.shots


def check_database(dsn: str) -> str | None:
    """Why *dsn* must not be written to, or None. Nothing is written here."""
    info = conninfo_to_dict(dsn)
    if info.get("service") or info.get("host") not in LOOPBACK or not info.get("port"):
        return "E2E_DSN must name a loopback host and a port, and no service"
    with psycopg.connect(dsn) as conn:
        if shots.database_objects(conn):
            return "the database E2E_DSN is not empty"
    return None


@contextlib.contextmanager
def app_server(env: dict[str, str], log: Path):
    """devapp.py (login and CSRF off) on a free loopback port; stopped on every way out."""
    port = shots.free_port()
    base = f"http://127.0.0.1:{port}"
    with log.open("w") as out:
        proc = subprocess.Popen(  # noqa: S603 - fixed arguments
            [sys.executable, "-m", "uvicorn", "--app-dir", str(E2E), "devapp:app", "--host", "127.0.0.1",
             "--port", str(port)], cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            if proc.poll() is not None:
                raise shots.ShotError("the app stopped at start")
            try:
                shots.fetch(f"{base}/healthz")
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise shots.ShotError("the app did not become healthy")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def walk(script: str, env: dict[str, str], out: Path) -> bool:
    """Run one walk, passing its output through. False when it fails or skips a part."""
    print(f"\n== {script}", flush=True)
    skipped = False
    proc = subprocess.Popen(  # noqa: S603 - fixed arguments
        [sys.executable, "-u", str(E2E / script), str(out)], cwd=ROOT, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True)
    try:
        for line in proc.stdout:
            print(line, end="", flush=True)
            skipped = skipped or line.startswith("SKIP ")  # walklib.skip()
        code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    if skipped:
        print(f"run_ci: {script} skipped a part (the lines starting with SKIP)", flush=True)
    if code:
        print(f"run_ci: {script} exited {code}", flush=True)
    return code == 0 and not skipped


def run(dsn: str, out: Path, work: Path) -> int:
    env = shots.clean_env(dict(os.environ))
    shots.load(dsn, env)
    subprocess.run(  # noqa: S603, S607 - fixed arguments
        ["psql", "-X", "-w", "-q", "-v", "ON_ERROR_STOP=1", "-d", dsn, "-f", str(E2E / "seed.sql")],
        env=env, check=True)
    shots.fill_attachments(work / "attachments")
    preview.build_wiki(work / "wiki")
    logs = [work / "app.log", work / "app_wiki.log"]
    ok = False
    try:
        with shots.prometheus_stub(preview.series, preview.series_range) as prometheus:
            env = shots.app_env(dict(os.environ), dsn=dsn, work=work, prometheus=prometheus)
            fixture = {**env, "TASKDESK_WIKI_DIR": str(E2E / "wiki_fixture" / "wiki")}
            with app_server(env, logs[0]) as base, app_server(fixture, logs[1]) as wiki_base, \
                    psycopg.connect(dsn, autocommit=True) as conn:
                walk_env = {**env, "WALK_DSN": dsn, "WALK_SCHEMA": "public", "WALK_BASE": base}
                passed = []
                for script, more in (("walk.py", {}), ("walk_notes.py", {}), ("walk_wiki.py", {"WALK_BASE": wiki_base}),
                                     ("walk_auth.py", {"WALK_PASSWORD": secrets.token_hex(12)})):
                    # the Graph views call the flow collector stale after 5 minutes
                    conn.execute("UPDATE public.agent_heartbeats SET at = now()")
                    passed.append(walk(script, {**walk_env, **more}, out / Path(script).stem))
                ok = all(passed)
    finally:
        text = "\n".join(log.read_text(errors="replace") for log in logs if log.exists())
        traceback = "Traceback" in text
        if not ok or traceback:
            print(f"\n== app log\n{text}", flush=True)
        if traceback:
            print("run_ci: the app log holds a Traceback", flush=True)
    return 0 if ok and not traceback else 1


def main() -> int:
    out = Path(sys.argv[1])
    dsn = os.environ["E2E_DSN"]
    for name in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS", "PGHOSTADDR"):  # every connection sees E2E_DSN only
        os.environ.pop(name, None)
    refusal = check_database(dsn)
    if refusal:
        print(f"run_ci: refused: {refusal}", file=sys.stderr)
        return 2
    for name in preview.STOP_SIGNALS:  # raise, so that the app and the walk are stopped
        signal.signal(name, preview._stop)
    out.mkdir(parents=True, exist_ok=True)
    print(f"run_ci: screenshots in {out}", flush=True)
    try:
        with tempfile.TemporaryDirectory(prefix="taskdesk-e2e-") as td:
            return run(dsn, out, Path(td))
    except shots.ShotError as exc:
        print(f"run_ci: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("run_ci: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
