#!/usr/bin/env python3
"""Take the docs site's screenshots from the demo data set (task 1719; contract: docs/SITE.md).

    uv run --with playwright python scripts/site_shots.py --dsn DSN --out DIR [--denylist FILE]

DSN is a THROWAWAY database. The script builds the schema there (db/apply.py --fresh with db/seed/demo), starts the
app on free 127.0.0.1 ports and takes every shot of docs/guide/shots.toml with Playwright Chromium.

Guard: the script runs only on a database that holds no objects of its own (extensions aside), or on one that an
earlier run of this script left. It records that in the schema "site_shots" (table marker): while loading, the state
is "loading"; afterwards the marker lists every object the load made. A later run accepts the database only when the
state is "loading" or no object outside that list exists, then drops the schema public and builds it again. Anything
else, an existing Task Desk install above all, is refused before a single write.

The app gets its environment from app_env(): nothing from the caller's TASKDESK_* variables reaches it, Prometheus
is a local stub with invented round numbers, the Grafana URLs are empty and the wiki search has no server. So no real
reading can show in a picture. Every page's text is checked by scripts/privacy_check.py before its picture is saved.
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

ROOT = Path(__file__).resolve().parent.parent
SHOTS_FILE = ROOT / "docs" / "guide" / "shots.toml"
SEED = ROOT / "db" / "seed" / "demo"
PRIVACY = ROOT / "scripts" / "privacy_check.py"
TZ_NAME = "America/New_York"
VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "phone": {"width": 390, "height": 844}}
PHONE_STYLE = ".bnav { position: static !important; }"
MAX_BYTES = 400 * 1024
TIMEOUT_MS = 20_000
DEAD_URL = "http://127.0.0.1:9"  # discard port: nothing answers
LIVE_PORT = 8787  # a live Task Desk may listen here
# The wiki shown in the pictures: the site's own pages (docs/SITE.md lists them), nothing else of docs/.
WIKI_FILES = ("index.md", "ARCHITECTURE.md", "DESIGN_SYSTEM.md", "ENTITIES.md", "SCHEDULED.md", "CALENDAR.md",
              "FINANCE.md")
SHOT_IMAGE = re.compile(r"!\[[^\]]*\]\([^)\s]*shots/[^)\s]*\)[ \t]*\n?")


class ShotError(Exception):
    pass


class Refused(ShotError):
    pass


# ---------------------------------------------------------------------------------------------- the guard
OBJECTS_SQL = """
WITH ns AS (
  SELECT oid, nspname FROM pg_namespace
   WHERE nspname !~ '^pg_' AND nspname NOT IN ('information_schema', 'site_shots')),
ext AS (SELECT classid, objid FROM pg_depend WHERE deptype = 'e')
SELECT 'schema ' || nspname FROM ns
 WHERE nspname <> 'public' AND NOT EXISTS (SELECT 1 FROM ext WHERE classid = 'pg_namespace'::regclass
                                           AND objid = ns.oid)
UNION ALL
SELECT 'relation ' || n.nspname || '.' || c.relname FROM pg_class c JOIN ns n ON n.oid = c.relnamespace
 WHERE c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
   AND NOT EXISTS (SELECT 1 FROM ext WHERE classid = 'pg_class'::regclass AND objid = c.oid)
UNION ALL
SELECT 'function ' || n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')'
  FROM pg_proc p JOIN ns n ON n.oid = p.pronamespace
 WHERE NOT EXISTS (SELECT 1 FROM ext WHERE classid = 'pg_proc'::regclass AND objid = p.oid)
UNION ALL
SELECT 'type ' || n.nspname || '.' || t.typname FROM pg_type t JOIN ns n ON n.oid = t.typnamespace
 WHERE t.typtype IN ('e', 'd', 'r') AND NOT EXISTS (SELECT 1 FROM ext WHERE classid = 'pg_type'::regclass
                                                    AND objid = t.oid)
"""


def database_objects(conn) -> set[str]:
    return {row[0] for row in conn.execute(OBJECTS_SQL).fetchall()}


def read_marker(conn) -> tuple[str, list[str]] | None:
    """(state, recorded objects) of an earlier run, or None."""
    if not conn.execute("SELECT to_regclass('site_shots.marker') IS NOT NULL").fetchone()[0]:
        return None
    return conn.execute("SELECT state, objects FROM site_shots.marker").fetchone()


def check_guard(found: set[str], marker: tuple[str, list[str]] | None) -> str:
    """"empty" or "reset" (an earlier run of this script left the database); raises Refused otherwise."""
    if marker is None:
        if found:
            raise Refused(f"refused: the database is not empty ({len(found)} objects, for example {min(found)}). "
                          "Screenshots are built only in an empty throwaway database.")
        return "empty"
    state, recorded = marker
    foreign = found - set(recorded)
    if state != "loading" and foreign:
        raise Refused(f"refused: the database holds objects no earlier screenshot run made, for example "
                      f"{min(foreign)}.")
    return "reset"


def guard(conn) -> str:
    """Check the database and claim it: write the marker in state "loading". Drops what an earlier run left."""
    action = check_guard(database_objects(conn), read_marker(conn))
    with conn.transaction():
        conn.execute("CREATE SCHEMA IF NOT EXISTS site_shots")
        conn.execute("CREATE TABLE IF NOT EXISTS site_shots.marker (state text NOT NULL, objects text[] "
                     "NOT NULL, at timestamptz NOT NULL DEFAULT now())")
        conn.execute("DELETE FROM site_shots.marker")
        conn.execute("INSERT INTO site_shots.marker (state, objects) VALUES ('loading', '{}')")
    if action == "reset":
        with conn.transaction():
            conn.execute("DROP SCHEMA public CASCADE")
            conn.execute("CREATE SCHEMA public")
            conn.execute("GRANT USAGE ON SCHEMA public TO PUBLIC")
    return action


def finish_marker(conn) -> None:
    conn.execute("UPDATE site_shots.marker SET state = 'ready', objects = %s, at = now()",
                 (sorted(database_objects(conn)),))


# ------------------------------------------------------------------------------- the made-up Prometheus
def stub_series(query: str, now: float) -> list[tuple[dict, float]]:
    """Instant values for the metrics taskdesk/quota.py asks for; invented round numbers, demo host names."""
    day = 86400
    reset_5h, reset_week = now + 2 * 3600, now + 3.5 * day
    claude = {"host": "omega"}
    if query.startswith("claude_max_scrape_ok"):
        return [(claude, 1)]
    if query.startswith("claude_max_resets_at_seconds"):
        rows = [({**claude, "window": "5h"}, reset_5h), ({**claude, "window": "7d"}, reset_week)]
    elif query.startswith("claude_max_utilization_percent"):
        rows = [({**claude, "window": "5h"}, 20), ({**claude, "window": "7d"}, 40)]
    elif query.startswith("antigravity_allowance_resets_at_seconds"):
        rows = [({"pool": p, "window": w}, at) for p in ("gemini", "claude_gpt")
                for w, at in (("five_hour", reset_5h), ("weekly", reset_week))]
    elif query.startswith("antigravity_allowance_remaining_percent"):
        rows = [({"pool": p, "window": w}, left) for p, left in (("gemini", 70), ("claude_gpt", 80))
                for w in ("five_hour", "weekly")]
    elif "ups_load_percent" in query:
        return [({"ups": "omega"}, 20)]
    elif query.startswith("ups_realpower_nominal_watts"):
        return [({"ups": "omega"}, 500)]
    elif "nvidia_smi_power_draw_watts" in query:
        return [({"host": "demo-gpu-01"}, 100)]
    else:
        return []
    window = re.search(r'window="([^"]+)"', query)
    return [r for r in rows if not window or r[0]["window"] == window.group(1)]


def stub_range(query: str, start: float, end: float, step: float, now: float) -> list[dict]:
    """Range values: weekly utilization climbs 80 points a week (40 now); reset times move on at each reset."""
    week = 7 * 86400
    first_reset = now + 3.5 * 86400
    out = []
    for metric, value in stub_series(query, now):
        values = []
        t = start
        while t <= end:
            upcoming = first_reset - int((first_reset - t) // week) * week
            if "utilization" in query:
                v = round(80 * (1 - (upcoming - t) / week))
            elif "resets_at" in query:
                v = upcoming if metric.get("window") in ("7d", "weekly") else value
            else:
                v = value
            values.append([t, str(v)])
            t += step
        out.append({"metric": metric, "values": values})
    return out


class _Stub(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the handler's name
        url = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        now = time.time()
        if url.path == "/api/v1/query":
            result = [{"metric": m, "value": [now, str(v)]} for m, v in self.server.series(q.get("query", ""), now)]
        elif url.path == "/api/v1/query_range":
            result = self.server.series_range(q.get("query", ""), float(q["start"]), float(q["end"]), float(q["step"]),
                                              now)
        else:
            self.send_error(404)
            return
        body = json.dumps({"status": "success", "data": {"result": result}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def prometheus_stub(series=stub_series, series_range=stub_range):
    """A made-up Prometheus on a free loopback port; tests/e2e/preview.py passes its own readings."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    server.series, server.series_range = series, series_range
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


# ------------------------------------------------------------------------------------- environment and app
def clean_env(base: dict[str, str]) -> dict[str, str]:
    """*base* without anything that configures the app or redirects libpq, in Eastern time."""
    drop = ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")
    env = {k: v for k, v in base.items()
           if not k.startswith("TASKDESK_") and k not in drop and not k.lower().endswith("_proxy")}
    env.update(TZ=TZ_NAME, PGTZ=TZ_NAME, NO_PROXY="127.0.0.1,localhost")
    return env


def app_env(base: dict[str, str], *, dsn: str, work: Path, prometheus: str, open_lan: bool = True) -> dict[str, str]:
    env = clean_env(base)
    env.update(
        TASKDESK_DSN=dsn, TASKDESK_SCHEMA="public", TASKDESK_TZ=TZ_NAME,
        TASKDESK_OPEN_LAN="1" if open_lan else "0",
        TASKDESK_CONFIG_DIR=str(work / "config"), TASKDESK_ATTACH_DIR=str(work / "attachments"),
        TASKDESK_WIKI_DIR=str(work / "wiki"),
        TASKDESK_PROMETHEUS_URL=prometheus,
        TASKDESK_GRAFANA_URL="", TASKDESK_GRAFANA_FALLBACK_URL="",
        TASKDESK_QMD_URL=DEAD_URL,  # the default port may hold a real search server
    )
    return env


def free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port != LIVE_PORT:
            return port


@contextlib.contextmanager
def app_server(env: dict[str, str], log: Path, port: int | None = None):
    port = port or free_port()
    base = f"http://127.0.0.1:{port}"
    with log.open("w") as out:
        proc = subprocess.Popen(  # noqa: S603 - fixed arguments
            [sys.executable, "-m", "uvicorn", "taskdesk.app:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            if proc.poll() is not None:
                raise ShotError(f"the app stopped at start:\n{log.read_text()}")
            try:
                with urllib.request.urlopen(f"{base}/healthz", timeout=2):  # noqa: S310 - loopback
                    break
            except OSError:
                time.sleep(0.5)
        else:
            raise ShotError(f"the app did not become healthy:\n{log.read_text()}")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def load(dsn: str, env: dict[str, str]) -> None:
    """The load command of db/seed/demo/README.md, extended with tests/e2e/seed.sql."""
    r = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, str(ROOT / "db" / "apply.py"), "--dsn", dsn, "--fresh", "--seed", str(SEED)],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    if r.returncode:
        raise ShotError(f"db/apply.py failed ({r.returncode}):\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    # Load the e2e walk seed (extends demo with states the walks need)
    seed_e2e = ROOT / "tests" / "e2e" / "seed.sql"
    if seed_e2e.is_file():
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(seed_e2e.read_text())


def fill_attachments(store: Path) -> None:
    for source in (SEED / "attachments").iterdir():
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        (store / digest[:2]).mkdir(parents=True, exist_ok=True)
        shutil.copy(source, store / digest[:2] / digest)


def fill_wiki(target: Path, docs: Path = ROOT / "docs") -> None:
    """Copy the site's pages. Their screenshot images are taken out: the pictures do not exist yet."""
    pages = [docs / name for name in WIKI_FILES]
    pages += [p for p in sorted((docs / "guide").rglob("*.md"))
              if "shots" not in p.relative_to(docs).parts and p.name != "schema-reference.md"]
    for source in pages:
        dest = target / source.relative_to(docs)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(SHOT_IMAGE.sub("", source.read_text(encoding="utf-8")), encoding="utf-8")


# ------------------------------------------------------------------------------------------ shot list
def anchors() -> dict[str, str]:
    return dict(re.findall(r"^anchor: (.+?) = (.+?)\s*$", (SEED / "README.md").read_text(), re.M))


def resolve(text: str, values: dict[str, str], today: str) -> str:
    def one(m):
        name = m.group(1)
        if name == "today":
            return today
        if name.startswith("anchor ") and name[7:] in values:
            return values[name[7:]]
        raise ShotError(f"unknown placeholder {{{name}}}")

    return re.sub(r"\{([a-z][a-z ]*)\}", one, text)


def load_shots(values: dict[str, str], today: str, path: Path = SHOTS_FILE) -> list[dict]:
    shots = tomllib.loads(path.read_text(encoding="utf-8"))["shot"]
    for s in shots:
        s["path"] = resolve(s["path"], values, today)
        s["wait"] = [resolve(w, values, today) for w in s.get("wait", [])]
        if s["viewport"] not in VIEWPORTS or s["theme"] not in ("light", "dark"):
            raise ShotError(f"{s['id']}: bad viewport or theme")
    return shots


# ------------------------------------------------------------------------------------------ the pictures
def check_text(shot_id: str, text: str, denylist: str | None = None) -> None:
    """Fail when *text* holds what scripts/privacy_check.py calls private."""
    cmd = [sys.executable, str(PRIVACY), "text"]
    cmd += ["--denylist", denylist] if denylist else ["--no-denylist"]
    r = subprocess.run(cmd, input=text, capture_output=True, text=True, check=False)  # noqa: S603
    if r.returncode:
        raise ShotError(f"{shot_id}: the page holds text outside the demo data:\n{r.stdout}{r.stderr}")


def fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=TIMEOUT_MS / 1000) as r:  # noqa: S310 - loopback
        return r.read().decode("utf-8", "replace")


def take(browser, shot: dict, base: str, out: Path, denylist: str | None) -> int:
    """One picture; returns its size. Nothing is written when a check fails."""
    url = base + shot["path"]
    check_text(shot["id"], fetch(url), denylist)
    phone = shot["viewport"] == "phone"
    context = browser.new_context(
        viewport=VIEWPORTS[shot["viewport"]], is_mobile=phone, has_touch=phone, color_scheme=shot["theme"],
        reduced_motion="reduce", locale="en-US", timezone_id=TZ_NAME)
    try:
        context.set_default_timeout(TIMEOUT_MS)
        # the app's own theme setting (static/js/theme.js)
        context.add_init_script(f"window.localStorage.setItem('taskdesk-theme', '{shot['theme']}')")
        context.route(re.compile(r"^(?!http://127\.0\.0\.1:|data:)"), lambda route: route.abort())
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        page.goto(url, wait_until="networkidle")
        for selector in shot["wait"]:
            page.wait_for_selector(selector, state="attached")
        page.wait_for_function("() => !document.querySelector('.htmx-request, .htmx-swapping, .htmx-settling')")
        page.evaluate("() => document.fonts.ready.then(() => true)")
        if errors:
            raise ShotError(f"{shot['id']}: {'; '.join(errors)}")
        check_text(shot["id"], page.content(), denylist)  # again, with the parts htmx loaded
        options = {"animations": "disabled", "caret": "hide"}
        if phone:
            options["style"] = PHONE_STYLE
        if "scroll" in shot:
            page.locator(shot["scroll"]).first.evaluate("el => el.scrollIntoView({block: 'start'})")
        if "element" in shot:
            png = page.locator(shot["element"]).screenshot(**options, style=f"{shot['element']} {{ padding: 16px; }}")
        else:
            if shot.get("full_page"):
                # a taller window, not Playwright's full_page: the sidebar is 100vh and would stop halfway down
                height = page.evaluate("document.documentElement.scrollHeight")
                page.set_viewport_size({"width": VIEWPORTS[shot["viewport"]]["width"], "height": height})
            png = page.screenshot(**options)
    finally:
        context.close()
    if len(png) >= MAX_BYTES:
        raise ShotError(f"{shot['id']}: {len(png)} bytes, the limit is {MAX_BYTES}")
    (out / f"{shot['id']}.png").write_bytes(png)
    return len(png)


def run(dsn: str, out: Path, denylist: str | None) -> int:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    os.environ.update(TZ=TZ_NAME, PGTZ=TZ_NAME)
    time.tzset()
    for name in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"):  # the guard, the load and the app see one database
        os.environ.pop(name, None)
    today = datetime.now(ZoneInfo(TZ_NAME)).date().isoformat()
    shots = load_shots(anchors(), today)
    out.mkdir(parents=True, exist_ok=True)
    for shot in shots:  # a failed run must not leave an older picture behind
        (out / f"{shot['id']}.png").unlink(missing_ok=True)

    with psycopg.connect(dsn, autocommit=True) as conn, tempfile.TemporaryDirectory() as td:
        work = Path(td)
        guard(conn)
        load(dsn, clean_env(dict(os.environ)))
        finish_marker(conn)
        fill_attachments(work / "attachments")
        fill_wiki(work / "wiki")
        failed = []
        with prometheus_stub() as prometheus:
            env = app_env(dict(os.environ), dsn=dsn, work=work, prometheus=prometheus)
            closed = app_env(dict(os.environ), dsn=dsn, work=work, prometheus=prometheus, open_lan=False)
            with app_server(env, work / "app.log") as base, app_server(closed, work / "login.log") as login_base, \
                    sync_playwright() as p:
                browser = p.chromium.launch()
                for shot in shots:
                    started = time.monotonic()
                    for attempt in (1, 2):
                        try:
                            # the Graph views call the flow collector stale after 5 minutes
                            conn.execute("UPDATE public.agent_heartbeats SET at = now()")
                            size = take(browser, shot, base if shot.get("open_lan", True) else login_base, out,
                                        denylist)
                        except (PlaywrightTimeout, TimeoutError) as exc:
                            if attempt == 1:
                                print(f"{shot['id']}: timeout, trying once more", file=sys.stderr)
                                continue
                            failed.append(shot["id"])
                            print(f"{shot['id']}: FAILED {exc}", file=sys.stderr)
                        except Exception as exc:  # noqa: BLE001 - report every failing shot, then exit 1
                            failed.append(shot["id"])
                            print(f"{shot['id']}: FAILED {exc}", file=sys.stderr)
                        else:
                            print(f"{shot['id']} {size} bytes {int((time.monotonic() - started) * 1000)} ms",
                                  flush=True)
                        break
                browser.close()
            for log in ("app.log", "login.log"):
                if "Traceback" in (work / log).read_text():
                    print((work / log).read_text()[-4000:], file=sys.stderr)
                    failed.append(f"{log}: traceback")
    if failed:
        print(f"site_shots: {len(failed)} failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    print(f"site_shots: {len(shots)} shots in {out}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Take the docs site's screenshots from the demo data set.")
    ap.add_argument("--dsn", required=True, help="libpq connection string of an empty throwaway database")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--denylist", help="also check every page against this denylist (scripts/privacy_check.py)")
    args = ap.parse_args(argv)
    try:
        return run(args.dsn, args.out, args.denylist)
    except ShotError as exc:
        print(f"site_shots: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
