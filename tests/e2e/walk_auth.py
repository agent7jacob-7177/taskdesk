"""End-to-end browser walk of login, sessions and CSRF (task 952). Unlike walk.py it needs no running server: it
starts the real app (taskdesk.app, not devapp.py) itself, with a password from WALK_PASSWORD kept in a temporary
config directory and open LAN mode off. Writes one comment into WALK_SCHEMA (default taskdesk_review, never the live
public). Setup in README.md here. Usage: walk_auth.py OUT_DIR [--desktop WxH] [--phone WxH]"""
import argparse
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright
from walklib import DSN, SCHEMA, check, finish, no_overflow, owner_key, sql, sql_rows, watch_errors

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from taskdesk.auth import COOKIE, set_password  # noqa: E402

DEAD_URL = "http://127.0.0.1:9"  # discard port: no Prometheus, QMD or Grafana behind this walk
START_PAGE = "/list?state=open"  # a path with a query: the whole of it must survive the login


def window(text):
    """'390x844' as a Playwright viewport."""
    m = re.fullmatch(r"([1-9]\d*)x([1-9]\d*)", text)
    if not m:
        raise argparse.ArgumentTypeError(f"not WIDTHxHEIGHT: {text!r}")
    return {"width": int(m[1]), "height": int(m[2])}


def app_env(work):
    """The caller's environment without its TASKDESK_* settings and the password, plus this walk's own."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("TASKDESK_") and k != "WALK_PASSWORD"}
    env.update(TASKDESK_DSN=DSN, TASKDESK_SCHEMA=SCHEMA, TASKDESK_OPEN_LAN="0",
               TASKDESK_CONFIG_DIR=str(work / "config"), TASKDESK_ATTACH_DIR=str(work / "attachments"),
               TASKDESK_PROMETHEUS_URL=DEAD_URL, TASKDESK_QMD_URL=DEAD_URL, TASKDESK_GRAFANA_URL=DEAD_URL)
    return env


def start_app(work, log):
    """uvicorn with the real app on a free loopback port; returns (process, base URL) once /healthz answers."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with log.open("w") as out:
        proc = subprocess.Popen(  # noqa: S603 - fixed arguments
            [sys.executable, "-m", "uvicorn", "taskdesk.app:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=app_env(work), stdout=out, stderr=subprocess.STDOUT)
    for _ in range(60):
        if proc.poll() is not None:
            break
        try:
            urllib.request.urlopen(base + "/healthz", timeout=5).close()  # noqa: S310 - loopback
            return proc, base
        except OSError:
            time.sleep(0.5)
    stop_app(proc)
    sys.exit(f"walk_auth: the app did not start:\n{log.read_text(errors='replace')}")


def stop_app(proc):
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def at_login(page, next_path):
    """True when *page* shows the login form and will return to *next_path*."""
    url = urlsplit(page.url)
    return (url.path == "/login" and parse_qs(url.query).get("next") == [next_path]
            and page.locator('form[action="/login"] input[name="password"]').count() == 1)


def signed_in(context):
    return any(c["name"] == COOKIE for c in context.cookies())


def sign_in(page, password):
    page.fill("#password", password)
    page.click('button:has-text("Sign in")')
    page.wait_for_load_state()


def stored(body):
    """The notes with this text, as [state, task_id, created_by] rows."""
    return sql_rows("select state, coalesce(task_id::text, ''), created_by from agent_notes"
                    f" where body = '{body}'")


def walk(browser, base, out, password, desktop, phone):
    owner = owner_key()
    task = sql("select id from agent_task_dash where state = 'todo' order by id desc limit 1")
    if not task:
        sys.exit("walk_auth: no To do task in the schema (README.md here: load the data first)")
    stamp = f"{int(time.time())}-{os.getpid()}"  # this run's comments, so an earlier run's rows never count
    print(f"walk task #{task}", flush=True)

    ctx = browser.new_context(viewport=desktop, color_scheme="dark")
    pg = ctx.new_page()
    errs = []
    watch_errors(pg, errs, ignore=("status of 401",))  # the wrong password answers 401

    # 1. no session: /healthz answers, /board leads to the login with next=
    r = ctx.request.get(base + "/healthz", max_redirects=0)
    check("healthz answers without a login", r.status == 200 and r.json() == {"ok": True}, (r.status, r.text()[:80]))
    pg.goto(base + "/board")
    check("unauthenticated /board redirects to /login?next=/board", at_login(pg, "/board"), pg.url)
    check("unauthenticated /board shows no board", pg.locator("#columns").count() == 0)

    # 2. a wrong password shows the error and does not log in
    pg.goto(base + START_PAGE)
    check(f"unauthenticated {START_PAGE} keeps path and query in next=", at_login(pg, START_PAGE), pg.url)
    sign_in(pg, password + "-wrong")
    check("wrong password: error shown on the login page",
          urlsplit(pg.url).path == "/login" and pg.locator(".error").all_inner_texts() == ["Incorrect password."],
          (pg.url, pg.locator(".error").all_inner_texts()))
    check("wrong password: no session cookie", not signed_in(ctx))
    pg.screenshot(path=out + "/walk_auth_1_wrong.png")

    # 3. the right password, typed into the page the wrong one left, lands on the original page
    sign_in(pg, password)
    check("right password lands on the original page", pg.url == base + START_PAGE, pg.url)
    check("right password: session cookie set and the list shown",
          signed_in(ctx) and pg.locator("#list-body").count() == 1)

    # 4. a write with the page's CSRF token succeeds; without it, or with a wrong one, 403 and nothing stored
    pg.goto(base + f"/task/{task}"); pg.wait_for_load_state("networkidle")
    body = f"walk_auth comment {stamp}"
    box = pg.locator(f"#comments-{task} .nwrite textarea[name=body]")
    box.fill(body)
    with pg.expect_response(lambda x: x.request.method == "POST" and x.url == f"{base}/notes/task/{task}") as info:
        box.press("Control+Enter")
    check("comment from the page: sent with X-CSRF-Token, answered 200",
          info.value.status == 200 and bool(info.value.request.headers.get("x-csrf-token")), info.value.status)
    check("comment from the page: stored in the DB", stored(body) == [["open", task, owner]], stored(body))
    pg.screenshot(path=out + "/walk_auth_2_comment.png")

    url = f"{base}/notes/task/{task}"
    token = pg.get_attribute('meta[name="csrf-token"]', "content")
    for what, headers in (("without a token", {}), ("with a wrong token", {"X-CSRF-Token": "not-the-token"})):
        body = f"walk_auth refused {what} {stamp}"
        r = ctx.request.post(url, form={"body": body}, headers=headers, max_redirects=0)
        check(f"POST {what}: 403", r.status == 403, r.status)
        check(f"POST {what}: nothing stored", stored(body) == [], stored(body))
    # the same request with the token goes through, so the 403s above are the token's
    body = f"walk_auth direct with token {stamp}"
    r = ctx.request.post(url, form={"body": body}, headers={"X-CSRF-Token": token}, max_redirects=0)
    check("the same POST with the token: 200 and stored",
          r.status == 200 and stored(body) == [["open", task, owner]], (r.status, stored(body)))
    r = ctx.request.post(base + "/logout", max_redirects=0)
    check("POST /logout without a token: 403, still signed in", r.status == 403 and signed_in(ctx), r.status)

    # 5. Sign out ends the session
    pg.locator(".sidebar .navmore summary").click()
    pg.locator(".sidebar .more-out").click()
    pg.wait_for_url("**/login")
    check("logout leads to /login", pg.url == base + "/login", pg.url)
    check("logout removes the session cookie", not signed_in(ctx))
    pg.goto(base + "/board")
    check("after logout /board redirects to the login again", at_login(pg, "/board"), pg.url)
    body = f"walk_auth after logout {stamp}"
    r = ctx.request.post(url, form={"body": body}, headers={"X-CSRF-Token": token}, max_redirects=0)
    check("after logout the old token writes nothing",
          r.status != 200 and stored(body) == [], (r.status, stored(body)))
    check("healthz still answers without a login", ctx.request.get(base + "/healthz", max_redirects=0).status == 200)
    pg.screenshot(path=out + "/walk_auth_3_logged_out.png")
    check("no JS errors (desktop)", not errs, errs[:4])
    ctx.close()

    # 6. phone: the login page fits, login returns to the page asked for, Sign out is in the bottom nav's More
    ctx = browser.new_context(viewport=phone, color_scheme="light")
    ph = ctx.new_page()
    perrs = []
    watch_errors(ph, perrs)
    ph.goto(base + "/board")
    check("phone: /board redirects to the login", at_login(ph, "/board"), ph.url)
    check("phone login: no horizontal overflow", no_overflow(ph))
    ph.screenshot(path=out + "/walk_auth_phone_login.png")
    sign_in(ph, password)
    check("phone: login lands on /board", ph.url == base + "/board" and ph.locator("#columns").count() == 1, ph.url)
    ph.locator(".bnav summary").click()
    ph.locator(".bnav .more-out").click()
    ph.wait_for_url("**/login")
    check("phone: Sign out ends the session", not signed_in(ctx), ph.url)
    check("no JS errors (phone)", not perrs, perrs[:4])
    ctx.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", metavar="OUT_DIR", help="directory for the screenshots and the app log")
    ap.add_argument("--desktop", type=window, default="1440x900", metavar="WxH")
    ap.add_argument("--phone", type=window, default="390x844", metavar="WxH")
    args = ap.parse_args()
    password = os.environ.get("WALK_PASSWORD")
    if not password:
        ap.error("set WALK_PASSWORD to a throw-away password, never a real one")
    os.makedirs(args.out, exist_ok=True)
    log = Path(args.out) / "walk_auth_app.log"

    with tempfile.TemporaryDirectory(prefix="taskdesk-walk-auth-") as td:
        work = Path(td)
        set_password(work / "config", password)
        proc, base = start_app(work, log)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                walk(browser, base, args.out, password, args.desktop, args.phone)
                browser.close()
        finally:
            stop_app(proc)
    check("the app log holds no Traceback", "Traceback" not in log.read_text(errors="replace"), log)
    finish()


if __name__ == "__main__":
    main()
