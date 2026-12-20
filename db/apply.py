#!/usr/bin/env python3
"""Apply the Task Desk migrations in db/ORDER to a schema and keep a ledger (tasks 1453, 1656).

  python3 db/apply.py --dsn service=agent_db --schema public            apply what is pending
  python3 db/apply.py --dsn ... --dry-run               list pending files and the history, change nothing
  python3 db/apply.py --dsn ... --fresh                 new database: bootstrap_roles.sql, extensions, then,
                                                        as taskdesk_owner, 000_baseline.sql, later files, the seed
  python3 db/apply.py --dsn ... --fresh --seed DIR      ... with a site seed directory instead (--no-seed: none)
  python3 db/apply.py --dsn ... --seed DIR              apply what is pending, then run the seed files of DIR
  python3 db/apply.py --dsn ... --site-dir DIR          also the site layer: DIR/ORDER (files in DIR/history/),
                                                        then DIR/roles.sql (and DIR/owners.sql with --site-owners)
  python3 db/apply.py --dsn ... --adopt-baseline        a database built from the numbered history: record
                                                        000_baseline.sql as applied, run nothing
  python3 db/apply.py --dsn ... --baseline              record every file as applied, run none
  python3 db/apply.py --dsn ... --baseline --baseline-skip FILE
                                                        ... except files the database does not have yet
  python3 db/apply.py --dsn ... --skip-roles            leave out bootstrap_roles.sql, *_role_* files and roles.sql
  python3 db/apply.py --dsn ... --allow-changed FILE    re-apply a file whose content changed

Each file runs in its own transaction and is recorded in schema_migrations(file, sha256, ...). The schema's own
search_path is the only one set: several functions pin it ("SET search_path FROM CURRENT").

000_baseline.sql holds the whole schema up to the ledger number in its "covers-ledger-through:" header line. A
database that grew through the older numbered files (a site history) has those rows in its ledger instead: a plain
run refuses until --adopt-baseline has recorded the baseline. Ledger rows that no ORDER file names, and site files
the baseline covers, are reported as history and never run.

--fresh builds as the role taskdesk_owner (NOLOGIN, made by bootstrap_roles.sql), never as the connecting role: the
connecting role runs bootstrap_roles.sql and the extensions, makes the schema usable by taskdesk_owner (CREATE SCHEMA
... AUTHORIZATION, or GRANT USAGE, CREATE), grants USAGE on it to the six Task Desk roles, makes sure it may SET ROLE
taskdesk_owner (PostgreSQL 16+: GRANT ... WITH SET TRUE unless it may already), then runs the ledger table, the
files and the seed under SET ROLE and resets the role at the end, also on failure. Every table, view, sequence and
function then belongs to taskdesk_owner, so the SECURITY DEFINER functions do not run as a superuser. With
--skip-roles the connecting role must be taskdesk_owner or a member with SET (otherwise exit 2). Other modes
(--adopt-baseline, --baseline, --dry-run) do not change roles.

A plain run (also with --site-dir or --seed) keeps that invariant: when schema_migrations belongs to taskdesk_owner,
which is true of every database built by --fresh, it runs SET ROLE taskdesk_owner before the files and resets the
role at the end, also on failure. If the connecting role is not taskdesk_owner and may not SET ROLE to it, the run is
refused (exit 2) with the GRANT to make. A ledger with any other owner (a database that grew before --fresh existed,
where no taskdesk_owner role need exist) changes nothing: files run as the connecting role, as before.

Seed files run in name order, each in its own transaction, and are not recorded (they are idempotent by design).
Exit codes: 0 ok, 1 error (the failing file is rolled back), 2 refused (changed file, --fresh on a used schema,
--fresh on PostgreSQL before 16, --fresh or a plain run without the right to act as taskdesk_owner, history
without the baseline, --adopt-baseline on a database without the history).
"""
import argparse
import hashlib
import re
import sys
from pathlib import Path

import psycopg
from psycopg import sql

DB_DIR = Path(__file__).resolve().parent
BASELINE = "000_baseline.sql"
OWNER = "taskdesk_owner"
MIN_SERVER = 160000  # PostgreSQL 16: pg_has_role(..., 'SET'), GRANT ... WITH SET
ROLES = ("agents", "agent_workers", "lease_users", "taskdesk_app", "grafana_ro", "agent_inbox")
LEDGER_DDL = """CREATE TABLE IF NOT EXISTS schema_migrations (
  file text PRIMARY KEY, sha256 text NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now(), applied_by text NOT NULL DEFAULT current_user)"""
ROLE_FILE = re.compile(r"_role[_.]")  # 007_role_taskdesk.sql, 018_role_agent_flow.sql, 023_inbox_role_grants.sql
COVERS = re.compile(r"^-- covers-ledger-through: (\d+)\s*$", re.M)


def inline_service(dsn):
    try:
        from taskdesk.pg import inline_service as inline
    except ImportError:  # run as a bare script outside the taskdesk environment
        return dsn
    return inline(dsn)


def read_order(db_dir=DB_DIR):
    names = []
    for line in (db_dir / "ORDER").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.append(line)
    return names


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sql_files(db_dir, names, skip_roles):
    return [n for n in names if not (skip_roles and ROLE_FILE.search(n))]


def number(name):
    m = re.match(r"(\d+)_", name)
    return int(m.group(1)) if m else None


def covers(mig_dir):
    """The ledger number 000_baseline.sql covers (its header), or None when there is no baseline file."""
    path = mig_dir / BASELINE
    if not path.is_file():
        return None
    with path.open() as fh:
        m = COVERS.search(fh.read(4096))
    return int(m.group(1)) if m else None


def ledger(conn):
    """{file: sha256} from the ledger; empty when the table does not exist yet (read only)."""
    exists = conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL").fetchone()[0]
    if not exists:
        return {}
    return dict(conn.execute("SELECT file, sha256 FROM schema_migrations").fetchall())


def run_script(conn, path):
    with conn.transaction():
        conn.execute(path.read_text())


def record(conn, name, digest):
    conn.execute("INSERT INTO schema_migrations (file, sha256) VALUES (%s, %s) "
                 "ON CONFLICT (file) DO UPDATE SET sha256 = EXCLUDED.sha256, applied_at = now(), "
                 "applied_by = current_user", (name, digest))


def seed_files(seed_dir):
    return sorted(Path(seed_dir).glob("*.sql"))


def history_report(done, known, dry_run):
    """Ledger rows no ORDER names: printed one per line by --dry-run, as one summary line otherwise."""
    rows = sorted((n for n in done if n not in known), key=lambda n: (number(n) is None, number(n) or 0, n))
    if not rows:
        return
    if dry_run:
        for n in rows:
            print(f"history {n}")
    print(f"history: {len(rows)} ledger rows from before the baseline ({rows[0]} .. {rows[-1]}), kept, never run")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", required=True)
    ap.add_argument("--schema", default="public")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--adopt-baseline", action="store_true",
                    help="record 000_baseline.sql on a database whose ledger has the history it covers; run nothing")
    ap.add_argument("--skip-roles", action="store_true")
    ap.add_argument("--baseline-skip", action="append", default=[], metavar="FILE",
                    help="with --baseline: do not record FILE (not in the database yet; a plain run applies it)")
    ap.add_argument("--allow-changed", action="append", default=[], metavar="FILE")
    seed = ap.add_mutually_exclusive_group()
    seed.add_argument("--seed", type=Path, metavar="DIR",
                      help="seed files to run after the migrations (default with --fresh: db/seed/example)")
    seed.add_argument("--no-seed", action="store_true", help="with --fresh: run no seed")
    ap.add_argument("--site-dir", type=Path, metavar="DIR",
                    help="site layer: DIR/ORDER with files in DIR/history/, applied after the public files, then "
                         "DIR/roles.sql (unless --skip-roles)")
    ap.add_argument("--site-owners", action="store_true", help="with --fresh --site-dir: also run DIR/owners.sql")
    ap.add_argument("--db-dir", type=Path, default=DB_DIR, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    db_dir = args.db_dir
    order = read_order(db_dir)
    mig = db_dir / "migrations"
    missing = [n for n in order if not (mig / n).is_file()]
    if missing:
        print(f"ORDER names files that do not exist in db/migrations: {', '.join(missing)}", file=sys.stderr)
        return 1
    if args.site_owners and not (args.fresh and args.site_dir):
        print("--site-owners needs --fresh and --site-dir (ownership is for a fresh site rebuild only)",
              file=sys.stderr)
        return 1
    files = {n: mig / n for n in sql_files(db_dir, order, args.skip_roles)}
    through = covers(mig) if BASELINE in order else None

    site_order, site_files, covered = [], {}, []
    if args.site_dir:
        site_order = read_order(args.site_dir)
        hist = args.site_dir / "history"
        missing = [n for n in site_order if not (hist / n).is_file()]
        if missing:
            print(f"site ORDER names files that do not exist in {hist}: {', '.join(missing)}", file=sys.stderr)
            return 1
        for n in sql_files(args.site_dir, site_order, args.skip_roles):
            if n in files:
                print(f"site file {n} has the name of a public file", file=sys.stderr)
                return 1
            if through is not None and number(n) is not None and number(n) <= through:
                covered.append(n)  # the baseline holds it: history, never run
            else:
                site_files[n] = hist / n
    todo = {**files, **site_files}

    conn = psycopg.connect(inline_service(args.dsn), autocommit=True, connect_timeout=10)
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(args.schema)))
    if not schema_exists(conn, args.schema) and not args.fresh:
        print(f"schema {args.schema} does not exist (CREATE SCHEMA it first)", file=sys.stderr)
        return 1

    used = conn.execute("SELECT to_regclass('agent_tasks') IS NOT NULL").fetchone()[0]
    if args.fresh and used:
        print(f"refused: schema {args.schema} already has an agent_tasks table; --fresh is for an empty schema",
              file=sys.stderr)
        return 2

    done = ledger(conn)
    known = set(order) | set(site_order)

    if args.adopt_baseline:
        return adopt(conn, args, mig, done, through, known)

    needs_adoption = used and through is not None and BASELINE not in done and not args.baseline
    if needs_adoption and not args.dry_run:
        print(f"refused: schema {args.schema} has Task Desk tables but its ledger has no {BASELINE}. A database built "
              f"from the numbered history adopts the baseline once: apply.py --adopt-baseline (it checks that the "
              f"ledger has the history through {through:03d}).", file=sys.stderr)
        return 2

    changed = [n for n, p in todo.items() if n in done and done[n] != sha256(p) and n not in args.allow_changed]
    if changed:
        for n in changed:
            print(f"CHANGED {n}: applied with sha {done[n][:12]}, file now {sha256(todo[n])[:12]}", file=sys.stderr)
        print("refused: an applied migration was edited. Add a new numbered file instead, or pass "
              "--allow-changed FILE to re-apply it and update the ledger.", file=sys.stderr)
        return 2

    pending = [n for n, p in todo.items() if n not in done or done[n] != sha256(p)]
    if needs_adoption:
        pending = [n for n in pending if n != BASELINE]
    if args.dry_run:
        if needs_adoption:
            print(f"adopt   {BASELINE} (the ledger has the history; run --adopt-baseline before anything else)")
        for n in pending:
            print(f"pending {n}")
        for n in covered:
            if n not in done:
                print(f"covered {n} (in {BASELINE}, never run)")
        print(f"{len(pending)} pending, {len(todo) - len(pending) - int(needs_adoption)} applied")
        history_report(done, known, True)
        return 0

    if args.baseline:
        conn.execute(LEDGER_DDL)
        for n, p in todo.items():
            if n in args.baseline_skip:
                print(f"left     {n}")
                continue
            if n in done and n not in args.allow_changed:
                print(f"kept     {n}")
                continue
            record(conn, n, sha256(p))
            print(f"baseline {n}")
        return 0

    owner_session = False
    if args.fresh:
        refused = become_owner(conn, args, db_dir)
        if refused:
            return refused
        owner_session = True
    elif ledger_owner(conn) == OWNER:  # a database built by --fresh keeps building as the owner
        me = conn.execute("SELECT current_user").fetchone()[0]
        if me != OWNER:
            if not may_set_owner(conn):
                print(f"refused: the ledger of schema {args.schema} belongs to {OWNER}, so files run as {OWNER}, "
                      f"and {me} may not SET ROLE to it. An administrator grants it: "
                      f"GRANT {OWNER} TO {me} WITH SET TRUE; (or connect as {OWNER})", file=sys.stderr)
                return 2
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(OWNER)))
            owner_session = True
            print(f"building as {OWNER}")
    try:
        return build(conn, args, db_dir, todo, pending, known)
    finally:
        if owner_session:
            conn.execute("RESET ROLE")


def schema_exists(conn, schema):
    return conn.execute("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)", (schema,)).fetchone()[0]


def ledger_owner(conn):
    """Owner of schema_migrations in the search_path schema, or None when there is no ledger table."""
    row = conn.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = to_regclass('schema_migrations')"
                       ).fetchone()
    return row[0] if row else None


def may_set_owner(conn):
    return conn.execute("SELECT pg_has_role(current_user, %s, 'SET')", (OWNER,)).fetchone()[0]


def become_owner(conn, args, db_dir):
    """--fresh: roles, extensions and the schema as the connecting (admin) role, then SET ROLE taskdesk_owner for
    everything that creates objects. Returns an exit code (2: refused) or 0 with the session acting as the owner."""
    version = conn.execute("SELECT current_setting('server_version_num')::int").fetchone()[0]
    if version < MIN_SERVER:
        print(f"refused: --fresh needs PostgreSQL 16 or later (this server is {version // 10000})", file=sys.stderr)
        return 2
    me = conn.execute("SELECT current_user").fetchone()[0]
    ident = sql.Identifier
    if args.skip_roles:
        if not conn.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s)", (OWNER,)).fetchone()[0]:
            print(f"refused: --skip-roles, but the role {OWNER} does not exist: an administrator runs "
                  f"db/bootstrap_roles.sql first", file=sys.stderr)
            return 2
        if me != OWNER and not may_set_owner(conn):
            print(f"refused: --fresh --skip-roles builds as {OWNER}, and {me} may not SET ROLE to it. An "
                  f"administrator grants it: GRANT {OWNER} TO {me} WITH SET TRUE; (or connect as {OWNER})",
                  file=sys.stderr)
            return 2
    else:
        run_script(conn, db_dir / "bootstrap_roles.sql")
        print("applied  bootstrap_roles.sql")
        if args.schema == "public":  # extensions are database-wide: never from a scratch schema
            run_script(conn, db_dir / "bootstrap_extensions.sql")
            print("applied  bootstrap_extensions.sql")
        if me != OWNER and not may_set_owner(conn):
            conn.execute(sql.SQL("GRANT {} TO {} WITH SET TRUE").format(ident(OWNER), ident(me)))
            print(f"granted  {OWNER} to {me} (with SET)")
        if schema_exists(conn, args.schema):
            conn.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(ident(args.schema), ident(OWNER)))
        else:
            conn.execute(sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(ident(args.schema), ident(OWNER)))
            print(f"created  schema {args.schema} (owner {OWNER})")
        for role in ROLES:  # the admin may own or administer the schema; the owner role may not on public
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(ident(args.schema), ident(role)))
    conn.execute(sql.SQL("SET ROLE {}").format(ident(OWNER)))
    if not schema_exists(conn, args.schema):  # --skip-roles: nobody made it yet
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(ident(args.schema)))
        print(f"created  schema {args.schema} (owner {OWNER})")
    print(f"building as {OWNER}")
    return 0


def build(conn, args, db_dir, todo, pending, known):
    """Ledger table, migration files, site layer and seed, on the session's current role."""
    conn.execute(LEDGER_DDL)
    for n, path in todo.items():
        if n not in pending:
            print(f"skip     {n}")
            continue
        try:
            with conn.transaction():
                conn.execute(path.read_text())
                record(conn, n, sha256(path))
        except psycopg.Error as exc:
            print(f"FAILED   {n}: {exc}", file=sys.stderr)
            return 1
        print(f"applied  {n}")
    history_report(ledger(conn), known, False)

    seed_dir = None if args.no_seed else args.seed or (db_dir / "seed" / "example" if args.fresh else None)
    if seed_dir is not None:
        if not Path(seed_dir).is_dir():
            print(f"seed directory {seed_dir} not found", file=sys.stderr)
            return 1
        for path in seed_files(seed_dir):
            try:
                run_script(conn, path)
            except psycopg.Error as exc:
                print(f"FAILED   seed {path.name}: {exc}", file=sys.stderr)
                return 1
            print(f"seeded   {path.name}")

    if args.site_dir:
        # roles.sql and owners.sql need CREATEROLE / object ownership: run as the connecting admin.
        # Reset before them; SET ROLE back if anything follows (nothing does here, so no SET ROLE after).
        conn.execute("RESET ROLE")
        extra = [] if args.skip_roles else ["roles.sql"]
        if args.site_owners:
            extra.append("owners.sql")
        for name in extra:
            path = args.site_dir / name
            if not path.is_file():
                print(f"site     {name}: not in {args.site_dir}, left out")
                continue
            try:
                run_script(conn, path)
            except psycopg.Error as exc:
                print(f"FAILED   site {name}: {exc}", file=sys.stderr)
                return 1
            print(f"applied  site {name}")

    return 0


def adopt(conn, args, mig, done, through, known):
    """--adopt-baseline: record 000_baseline.sql on a database whose ledger already holds the history it covers."""
    if through is None:
        print(f"refused: no {BASELINE} with a covers-ledger-through line in db/ORDER", file=sys.stderr)
        return 2
    if BASELINE in done:
        print(f"kept     {BASELINE} (already in the ledger)")
        return 0
    last = [n for n in done if number(n) == through]
    if not last:
        print(f"refused: the ledger has no {through:03d}_* file: {BASELINE} covers the history through {through:03d}, "
              f"so this database must have it before it adopts the baseline (apply the history first)", file=sys.stderr)
        return 2
    if not conn.execute("SELECT to_regclass('entity_settings') IS NOT NULL").fetchone()[0]:
        print(f"refused: the ledger names {last[0]} but entity_settings does not exist", file=sys.stderr)
        return 2
    if args.dry_run:
        print(f"adopt   {BASELINE} (the ledger has {last[0]})")
        return 0
    record(conn, BASELINE, sha256(mig / BASELINE))
    print(f"adopted  {BASELINE} (the ledger has {last[0]}; nothing was run)")
    history_report(done, known | {BASELINE}, False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
