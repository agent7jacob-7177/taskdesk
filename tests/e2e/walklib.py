"""Shared helpers for the browser walks: SQL on the scratch schema taskdesk_review (never public) and the check list.

DSN: WALK_DSN, else TASKDESK_DSN, else service=agent_db. The schema is always taskdesk_review.
"""
import argparse
import os
import re
import subprocess
import sys

BASE = os.environ.get("WALK_BASE", "http://127.0.0.1:8799")
DSN = os.environ.get("WALK_DSN") or os.environ.get("TASKDESK_DSN") or "service=agent_db"
SCHEMA = os.environ.get("WALK_SCHEMA", "taskdesk_review")
DESKTOP, PHONE = "1440x900", "390x844"  # the default windows, width x height in CSS pixels
results = []
skipped = []


def window(text):
    """'390x844' as a Playwright viewport."""
    m = re.fullmatch(r"([1-9]\d*)x([1-9]\d*)", text)
    if not m:
        raise argparse.ArgumentTypeError(f"not WIDTHxHEIGHT: {text!r}")
    return {"width": int(m[1]), "height": int(m[2])}


def arguments(description, argv=None):
    """The command line of a walk: OUT_DIR [--desktop WxH] [--phone WxH]."""
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("out", metavar="OUT_DIR", help="directory for the screenshots")
    ap.add_argument("--desktop", type=window, default=DESKTOP, metavar="WxH", help=f"desktop window (default {DESKTOP})")
    ap.add_argument("--phone", type=window, default=PHONE, metavar="WxH", help=f"phone window (default {PHONE})")
    return ap.parse_args(argv)


def sql_rows(q):
    """Rows of *q* in taskdesk_review as lists of strings; raises on any SQL error."""
    r = subprocess.run(["psql", "-X", "-w", "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-d", DSN,
                        "-c", f"set search_path={SCHEMA}", "-c", q], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"psql failed: {r.stderr.strip()}\n{q}")
    lines = r.stdout.splitlines()[1:]  # first line is the SET tag
    return [line.split("\t") for line in lines if line]


def sql(q):
    """First column of the last row of *q* ('' when no rows)."""
    rows = sql_rows(q)
    return rows[-1][0] if rows else ""


# The owner's state: 'needs owner' after 031_entity_switch.sql, 'needs <owner key>' before it (docs/ENTITIES.md c).
NEEDS = ("state in ('needs owner', 'needs ' || coalesce((select key from entity_people where role = 'owner'),"
         " 'owner'))")


def owner_key():
    """The owner's key in the schema's entity registry: the actor of every note and comment the UI writes."""
    return sql("select coalesce((select key from entity_people where role = 'owner'), 'owner')")


def main_key():
    """The main agent's key in the registry: the Graph titles ("<main agent> now") and the notes reader."""
    return sql("select coalesce((select key from entity_agents where is_main), 'Main agent')")


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (" :: " + str(detail) if detail and not ok else ""), flush=True)
    return bool(ok)


def skip(name, why):
    """Checks that could not run on this server: named in the summary, not counted as passed."""
    skipped.append(name)
    print(f"SKIP {name} :: {why}", flush=True)


def no_overflow(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def watch_errors(page, errs, ignore=()):
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("console", lambda m: errs.append(m.text)
            if m.type == "error" and not any(s in m.text for s in ignore) else None)


def finish():
    """Print the summary and exit: 0 only when checks ran and every one passed."""
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    for name, _, detail in failed:
        print(f"  failed: {name}" + (f" :: {detail}" if detail else ""))
    for name in skipped:
        print(f"  skipped: {name}")
    sys.exit(1 if failed or not results else 0)
