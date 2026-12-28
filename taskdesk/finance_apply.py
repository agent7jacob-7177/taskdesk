"""Carry out a Finance suggestion (task 1595; docs/FINANCE.md "Suggestions", "Apply actions").

Run by the main agent with its own database role, never by the web app (Task Desk's role only reads):

    python -m taskdesk.finance_apply <number|key> [value] [--apply] [--dsn DSN]

The default is a dry run that prints what would change. ``--apply`` makes the changes through the database
functions ``agent-task`` uses (``task_edit``, ``note_add``) as the main agent (its key in the entity registry), then
adds the summary paragraph as a comment on the Finance epic (the registry setting ``finance_epic``). The numbering is
``finance_paths.compute``'s, the Planned page's own. The output is one short paragraph that the main agent's ingest job
can paste as its reply note.

Exit codes: 0 done (or planned); 1 a change was refused by the database; 2 unknown suggestion or bad value;
3 nothing to apply (no automatic action, or no row can change).
"""
import argparse
import sys
from dataclasses import replace
from datetime import datetime

from taskdesk import finance, finance_paths
from taskdesk.config import Settings
from taskdesk.db import Database
from taskdesk.fin_db import FinanceStore
from taskdesk.notes_db import NotesStore

DEFAULT_DSN = "service=agent_db"  # the main agent's role; never taskdesk_app
SIZES = ("XS", "S", "M", "L", "XL")
SHOWN = 8  # row ids named in the paragraph
STARTED_STATUS = ("running", "claimed")
# 'order' raises rows inside the dispatcher's normal scale (claims go by priority DESC; open rows use 0-4, and 4 is
# kept for urgent work): the first third of the projects to 3, the next to 2, the rest to 1. It never lowers a row.
ORDER_BANDS = (3, 2, 1)


class Refused(Exception):
    """A bad suggestion or value (exit 2)."""


def started(row: dict) -> bool:
    """Running, claimed, or queued with a first start: the row is (or was) being worked, so it is left alone."""
    return row["status"] in STARTED_STATUS or (row["status"] == "queued" and row["first_start_at"] is not None)


def _ids(ids) -> str:
    ids = list(ids)
    text = ", ".join(f"#{i}" for i in ids[:SHOWN])
    return text + (f" and {len(ids) - SHOWN} more" if len(ids) > SHOWN else "")


def find(suggestions, target: str):
    """The suggestion with this number or key, or None."""
    for s in suggestions:
        if target == str(s.number) or target == s.key:
            return s
    return None


def main_actor(db: Database) -> str:
    """The main agent's key from the entity registry (the actor of every change), else "main"."""
    main = db.reg.main
    return main.key if main else "main"


def plan(s, facts: dict[int, dict], value: str | None, lanes: finance.Lanes | None = None) -> dict:
    """What applying *s* would do: ``changes`` [(row id, task_edit changes)], ``skipped`` [(id, why)], ``text`` (the
    action in words), ``auto`` False when there is no automatic action."""
    a = s.apply
    action = a.get("action")
    if value is not None and action != "size":
        raise Refused(f"suggestion {s.number} ({s.key}) takes no value")
    if action is None:
        lanes = lanes or finance.Lanes()
        who = lanes.owner if s.kind == "tier" else lanes.main
        text = f"{s.title}: no automatic action, {who} acts on it"
        return {"auto": False, "changes": [], "skipped": [], "text": text}
    changes, skipped = [], []
    if action == "size":
        size = (value or "").strip().upper()
        if not size:
            raise Refused(f"suggestion {s.number} ({s.key}) needs the size the owner chose, e.g. apply {s.number}: M")
        if size not in SIZES:
            raise Refused(f"bad size {value!r}: use one of {', '.join(SIZES)}")
    for rid in a["rows"]:
        row = facts.get(rid)
        if row is None:
            skipped.append((rid, "no longer exists"))
        elif action != "size" and started(row):
            skipped.append((rid, f"already started ({row['status']})"))
        elif row["status"] in STARTED_STATUS:
            skipped.append((rid, f"in progress ({row['status']})"))
        elif action == "label":
            cur = row["labels"] or []
            other = [x for x in cur if x.startswith("lane:") and x != a["value"]]
            if a["value"] in cur and not other:
                skipped.append((rid, "already has the label"))
            else:
                changes.append((rid, {"labels": [x for x in cur if not x.startswith("lane:")] + [a["value"]]}))
        elif action == "priority":
            order, key = a["value"], row["project"] or "(none)"
            band = ORDER_BANDS[min(order.index(key) * len(ORDER_BANDS) // len(order), len(ORDER_BANDS) - 1)] \
                if key in order else None
            cur = row.get("priority") or 0
            if band is None:
                skipped.append((rid, "project not in the order"))
            elif cur >= band:
                skipped.append((rid, f"priority {cur} already at or above {band}"))
            else:
                changes.append((rid, {"priority": band}))
        else:  # size
            if row["size"] == size:
                skipped.append((rid, f"already size {size}"))
            else:
                changes.append((rid, {"size": size}))
    what = {"label": f"set label {a['value']}",
            "priority": "raise priorities to 3, 2 or 1 by thirds of the order " + ", ".join(a["value"] or [])
            + " (no row lowered)",
            "size": f"set size {(value or '').strip().upper()}"}[action]
    return {"auto": True, "changes": changes, "skipped": skipped, "text": what}


def paragraph(s, p: dict, apply: bool, results: dict[int, str]) -> str:
    """The short paragraph for the reply note."""
    head = f"apply {s.number} ({s.key})"
    if not p["auto"]:
        return f"{head}: {p['text']}."
    done = [i for i, _c in p["changes"] if results.get(i, "ok") == "ok"]
    failed = [f"#{i} ({r})" for i, r in results.items() if r != "ok"]
    if apply:
        body = f"{p['text']} on {len(done)} {'row' if len(done) == 1 else 'rows'} ({_ids(done)})" if done else \
            f"{p['text']}: no row changed"
        lead = f"{head}: done, {body}"
    else:
        ids = [i for i, _c in p["changes"]]
        lead = (f"Dry run, nothing changed. {head} would {p['text']} on {len(ids)} "
                f"{'row' if len(ids) == 1 else 'rows'} ({_ids(ids)})")
    if p["skipped"]:
        lead += f"; skipped {len(p['skipped'])}: " + ", ".join(f"#{i} {why}" for i, why in p["skipped"][:SHOWN])
        lead += f" and {len(p['skipped']) - SHOWN} more" if len(p["skipped"]) > SHOWN else ""
    if failed:
        lead += "; refused by the database: " + ", ".join(failed)
    return lead + ("." if apply else ". Run again with --apply to make the change.")


def run(db: Database, target: str, value: str | None = None, apply: bool = False, now: datetime | None = None,
        out=print) -> int:
    """Plan (and with *apply* carry out) one suggestion on *db*, printing the paragraph with *out*. Returns the exit
    code."""
    reg = db.reg
    lanes = finance.lanes_of(reg)
    paths = finance_paths.compute(FinanceStore(db), now, lanes=lanes)
    if target.isdigit() and paths.history.now_pct is None:
        # tier and order drop out without readings, so this number may mean another suggestion than on the page
        out(f"No quota readings (is TASKDESK_PROMETHEUS_URL set?), so number {target} may differ from the page. "
            "Use the suggestion's key instead, e.g. apply resize.")
        return 2
    s = find(paths.fleet, target)
    if s is None:
        known = ", ".join(f"{x.number} {x.key}" for x in paths.fleet)
        out(f"No suggestion {target!r} on the page now. Current suggestions: {known}.")
        return 2
    facts = {r["id"]: r for r in paths.facts}
    if s.apply.get("action") == "priority":  # fin_task_facts has no priority: read the current ones (never lower)
        with db.pool.connection() as conn:
            cur = {r["id"]: r["priority"] for r in conn.execute(
                "SELECT id, priority FROM agent_tasks WHERE id = ANY(%s)", (list(s.apply["rows"]),)).fetchall()}
        facts = {i: {**r, "priority": cur.get(i, 0)} for i, r in facts.items()}
    try:
        p = plan(s, facts, value, lanes)
    except Refused as exc:
        out(str(exc))
        return 2
    results: dict[int, str] = {}
    if apply and p["changes"]:
        for rid, changes in p["changes"]:
            results[rid] = db.edit(rid, changes, None)
    text = paragraph(s, p, apply, results)
    out(text)
    if not p["auto"] or not p["changes"]:
        return 3
    if apply:
        done = [i for i, r in results.items() if r == "ok"]
        epic = finance_paths.finance_epic(reg)
        if done and epic:
            NotesStore(db, main_actor(db)).add(text, task_id=epic)
        return 0 if len(done) == len(results) else 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m taskdesk.finance_apply", description=__doc__.split("\n\n")[0])
    ap.add_argument("target", help="suggestion number or key, as on the Planned page")
    ap.add_argument("value", nargs="?", help="for a re-size: the size the owner chose (XS, S, M, L or XL)")
    ap.add_argument("--apply", action="store_true", help="make the change (default: a dry run)")
    ap.add_argument("--dsn", default=DEFAULT_DSN, help="libpq connection string (default: the main agent's role)")
    args = ap.parse_args(argv)
    if "taskdesk_app" in args.dsn:
        print("finance_apply never runs as taskdesk_app: use the main agent's role.")
        return 2
    db = Database(Settings(dsn=args.dsn))
    db.settings = replace(db.settings, actor=main_actor(db))
    try:
        return run(db, args.target, args.value, args.apply)
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
