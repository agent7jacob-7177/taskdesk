#!/usr/bin/env python3
"""Write the database reference (Markdown) from a Task Desk schema, read-only (task 1710).

    uv run python scripts/schema_doc.py --dsn DSN [--schema public] --out PATH

Reads pg_catalog only, in read-only transactions. The output is sorted and carries no timestamp, host, database or
user name, so two runs against the same schema give the same file.
"""

import argparse
import sys
from pathlib import Path

import psycopg

GROUP_ROLES = ("taskdesk_owner", "taskdesk_app", "agents", "agent_workers", "lease_users", "grafana_ro", "agent_inbox")

COLUMNS = """
SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
       pg_get_expr(d.adbin, d.adrelid), col_description(a.attrelid, a.attnum)
FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attnum"""

RELATIONS = """
SELECT c.oid, c.relname, obj_description(c.oid, 'pg_class')
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relkind = ANY(%s::"char"[])
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                  AND d.deptype = 'e')
ORDER BY c.relname"""

FUNCTIONS = """
SELECT p.oid, p.proname, pg_get_function_identity_arguments(p.oid), pg_get_function_result(p.oid), p.prosecdef,
       obj_description(p.oid, 'pg_proc')
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = %s AND p.prokind IN ('f', 'p')
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid
                  AND d.deptype = 'e')
ORDER BY p.proname, pg_get_function_identity_arguments(p.oid)"""

FOREIGN_KEYS = """
SELECT (SELECT string_agg(a.attname, ', ' ORDER BY k.ord) FROM unnest(c.conkey) WITH ORDINALITY k(n, ord)
          JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n),
       f.relname,
       (SELECT string_agg(a.attname, ', ' ORDER BY k.ord) FROM unnest(c.confkey) WITH ORDINALITY k(n, ord)
          JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.n)
FROM pg_constraint c JOIN pg_class f ON f.oid = c.confrelid
WHERE c.conrelid = %s AND c.contype = 'f'
ORDER BY 1, 2"""


def cell(value) -> str:
    """A Markdown table cell: one line, pipes escaped."""
    if value is None:
        return ""
    return " ".join(str(value).split()).replace("|", "\\|")


def _tables(cur, schema: str) -> list[str]:
    out = ["## Tables", ""]
    for oid, name, comment in cur.execute(RELATIONS, (schema, ["r", "p"])).fetchall():
        out += [f"### {name}", ""]
        if comment:
            out += [cell(comment), ""]
        out += ["| Column | Type | Null | Default | Comment |", "|---|---|---|---|---|"]
        for col, typ, notnull, default, ccomment in cur.execute(COLUMNS, (oid,)).fetchall():
            out.append(f"| {cell(col)} | {cell(typ)} | {'no' if notnull else 'yes'} | {cell(default)} "
                       f"| {cell(ccomment)} |")
        out.append("")
        pk = cur.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s AND contype = 'p'", (oid,)
        ).fetchone()
        if pk:
            out += [f"Primary key: {pk[0].removeprefix('PRIMARY KEY ')}", ""]
        fks = cur.execute(FOREIGN_KEYS, (oid,)).fetchall()
        if fks:
            out += ["Foreign keys: " + "; ".join(f"{a} -> {t}({b})" for a, t, b in fks), ""]
    return out


def _views(cur, schema: str) -> list[str]:
    out = ["## Views", ""]
    for oid, name, comment in cur.execute(RELATIONS, (schema, ["v", "m"])).fetchall():
        out += [f"### {name}", ""]
        if comment:
            out += [cell(comment), ""]
        cols = cur.execute(COLUMNS, (oid,)).fetchall()
        out += ["Columns: " + ", ".join(f"{c[0]} ({c[1]})" for c in cols), ""]
    return out


def _functions(cur, schema: str) -> list[str]:
    out = ["## Functions", "", "| Function | Returns | Security | Comment |", "|---|---|---|---|"]
    for _oid, name, args, returns, secdef, comment in cur.execute(FUNCTIONS, (schema,)).fetchall():
        out.append(f"| {cell(f'{name}({args})')} | {cell(returns)} | {'definer' if secdef else 'invoker'} "
                   f"| {cell(comment)} |")
    return out + [""]


def _grants(cur, schema: str) -> list[str]:
    out = ["## Roles and grants", ""]
    rels = cur.execute(RELATIONS, (schema, ["r", "p", "v", "m"])).fetchall()
    funcs = cur.execute(FUNCTIONS, (schema,)).fetchall()
    for role in GROUP_ROLES:
        if not cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            continue

        def rel_with(priv: str, col_priv: str, role: str = role) -> list[str]:
            # Whole-table grants by name; grants on some columns only are marked "(some columns)".
            found = []
            for oid, name, _c in rels:
                if cur.execute("SELECT has_table_privilege(%s, %s::oid, %s)", (role, oid, priv)).fetchone()[0]:
                    found.append(name)
                elif cur.execute("SELECT has_any_column_privilege(%s, %s::oid, %s)",
                                 (role, oid, col_priv)).fetchone()[0]:
                    found.append(f"{name} (some columns)")
            return found

        # Overloaded functions are listed with their arguments, so each grant names one function.
        overloaded = {n for n in (row[1] for row in funcs) if sum(1 for r in funcs if r[1] == n) > 1}
        execs = sorted(f"{row[1]}({row[2]})" if row[1] in overloaded else row[1] for row in funcs
                       if cur.execute("SELECT has_function_privilege(%s, %s::oid, 'EXECUTE')",
                                      (role, row[0])).fetchone()[0])
        out += [f"### {role}", ""]
        out.append("- SELECT: " + (", ".join(rel_with("SELECT", "SELECT")) or "none"))
        writes = rel_with("INSERT,UPDATE,DELETE", "INSERT,UPDATE")
        out.append("- INSERT, UPDATE or DELETE: " + (", ".join(writes) or "none"))
        out.append("- EXECUTE: " + (", ".join(execs) or "none"))
        out.append("")
    return out


def render(conn, schema: str) -> str:
    """The whole reference; conn must already be read-only (see main)."""
    with conn.cursor() as cur:
        # Types of the documented schema print unqualified, so the text does not depend on the schema's name.
        cur.execute("SELECT set_config('search_path', %s, true)", (f'"{schema}", pg_catalog',))
        lines = ["# Database reference", "",
                 "Generated from the database schema when the site is built. Do not edit.", ""]
        lines += _tables(cur, schema) + _views(cur, schema) + _functions(cur, schema) + _grants(cur, schema)
    conn.rollback()
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Write the database reference (Markdown) from a Task Desk schema.")
    ap.add_argument("--dsn", required=True, help="libpq connection string")
    ap.add_argument("--schema", default="public")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    with psycopg.connect(args.dsn, autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = on")
        conn.autocommit = False
        found = conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (args.schema,)).fetchone()
        conn.rollback()
        if not found:
            print(f"schema_doc: schema {args.schema!r} not found", file=sys.stderr)
            return 1
        text = render(conn, args.schema)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
