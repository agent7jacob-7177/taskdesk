#!/usr/bin/env python3
"""Generate a Markdown database schema reference from a live PostgreSQL database."""

import argparse
import sys
from pathlib import Path

import psycopg


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", default="service=agent_db")
    parser.add_argument("--schema", default="public")
    parser.add_argument("--out", type=Path, default=Path("schema.md"))
    args = parser.parse_args(argv)

    with psycopg.connect(args.dsn, autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = on")
        schema = args.schema

        # Tables
        tables = conn.execute(
            """SELECT tablename, pg_catalog.obj_description(
                  (schemaname || '.' || tablename)::regclass, 'pg_class')
               FROM pg_tables WHERE schemaname = %s ORDER BY tablename""",
            (schema,),
        ).fetchall()

        lines = [
            "# Database reference\n",
            "Generated from the database schema when the site is built. Do not edit.\n",
            "## Tables\n",
        ]
        for tab, tcomment in tables:
            lines.append(f"### {tab}\n")
            if tcomment:
                lines.append(f"{tcomment}\n")
            cols = conn.execute(
                """SELECT column_name, data_type, is_nullable, column_default
                   FROM information_schema.columns
                   WHERE table_schema = %s AND table_name = %s
                   ORDER BY ordinal_position""",
                (schema, tab),
            ).fetchall()
            lines.append("| Column | Type | Null | Default | Comment |")
            lines.append("|---|---|---|---|---|")
            for col, dtype, nullable, defval in cols:
                lines.append(
                    f"| {col} | {dtype} | {'NOT NULL' if nullable == 'N' else 'NULL'} | "
                    f"{defval if defval is None else defval} | |"
                )
            # Primary keys
            pks = conn.execute(
                """SELECT a.attname
                   FROM pg_catalog.pg_attribute a
                   JOIN pg_catalog.pg_constraint c
                     ON c.conrelid = a.attrelid AND a.attnum = ANY(c.conkey)
                   WHERE c.contype = 'p'
                     AND a.attrelid = %s::regclass
                   ORDER BY a.attnum""",
                (f"{schema}.{tab}",),
            ).fetchall()
            if pks:
                lines.append(f"Primary key: {', '.join(r[0] for r in pks)}")
            # Foreign keys
            fks = conn.execute(
                """SELECT a.attname, cc.relname, bc.attname
                   FROM pg_catalog.pg_attribute a
                   JOIN pg_catalog.pg_constraint c
                     ON c.conrelid = a.attrelid AND a.attnum = ANY(c.conkey)
                   JOIN pg_catalog.pg_class cc ON cc.oid = c.confrelid
                   JOIN pg_catalog.pg_attribute bc
                     ON bc.attrelid = c.confrelid AND bc.attnum = ANY(c.confkey)
                   WHERE c.contype = 'f'
                     AND a.attrelid = %s::regclass
                   ORDER BY a.attnum""",
                (f"{schema}.{tab}",),
            ).fetchall()
            if fks:
                fk_str = ", ".join(f"{r[0]} -> {r[1]}({r[2]})" for r in fks)
                lines.append(f"Foreign keys: {fk_str}")
            lines.append("")

        # Views
        views = conn.execute(
            """SELECT viewname, pg_catalog.obj_description(
                  (schemaname || '.' || viewname)::regclass, 'pg_class')
               FROM pg_views WHERE schemaname = %s ORDER BY viewname""",
            (schema,),
        ).fetchall()
        lines.append("## Views\n")
        for vname, vcomment in views:
            lines.append(f"### {vname}\n")
            if vcomment:
                lines.append(f"{vcomment}\n")
            cols = conn.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                (schema, vname),
            ).fetchall()
            lines.append(
                "Columns: " + ", ".join(f"{r[0]} ({r[1]})" for r in cols) + "\n"
            )

        # Functions
        lines.append("## Functions\n")
        funcs = conn.execute(
            """SELECT p.proname,
                      pg_catalog.pg_get_function_arguments(p.oid) AS args,
                      pg_catalog.pg_get_function_result(p.oid) AS ret,
                      p.prosecdef,
                      pg_catalog.obj_description(p.oid, 'pg_function') AS comment
               FROM pg_catalog.pg_proc p
               LEFT JOIN pg_catalog.pg_depend d
                 ON d.objid = p.oid AND d.deptype = 'e'
               WHERE p.prokind = 'f'
                 AND d.objid IS NULL
                 AND p.pronamespace = %s::regnamespace
               ORDER BY p.proname""",
            (schema,),
        ).fetchall()
        lines.append("| Function | Returns | Security | Comment |")
        lines.append("|---|---|---|---|")
        for fname, fargs, ret, secdef, _fcomment in funcs:
            sec = "definer" if secdef else "invoker"
            lines.append(f"| {fname}({fargs}) | {ret} | {sec} | |")
        lines.append("")

        # Roles and grants
        lines.append("## Roles and grants\n")
        group_roles = [
            "taskdesk_owner", "taskdesk_app", "agents", "agent_workers",
            "lease_users", "grafana_ro", "agent_inbox",
        ]
        for role in group_roles:
            exists = conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)
            ).fetchone()
            if not exists:
                continue
            sel_tables = sorted(
                r[0]
                for r in conn.execute(
                    """SELECT c.relname
                       FROM pg_class c
                       JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = %s AND c.relkind = 'r'
                         AND has_table_privilege(%s, c.oid, 'SELECT')
                       ORDER BY c.relname""",
                    (schema, role),
                ).fetchall()
            )
            iud_tables = sorted(
                r[0]
                for r in conn.execute(
                    """SELECT c.relname
                       FROM pg_class c
                       JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = %s AND c.relkind = 'r'
                         AND has_table_privilege(%s, c.oid, 'INSERT,UPDATE,DELETE')
                       ORDER BY c.relname""",
                    (schema, role),
                ).fetchall()
            )
            funcs_exec = sorted(
                r[0]
                for r in conn.execute(
                    """SELECT proname FROM pg_proc
                       WHERE pronamespace = %s::regnamespace
                         AND has_function_privilege(%s, oid, 'EXECUTE')
                       ORDER BY proname""",
                    (schema, role),
                ).fetchall()
            )
            if sel_tables:
                lines.append(f"{role}: SELECT on {', '.join(sel_tables)}")
            if iud_tables:
                lines.append(
                    f"{role}: INSERT/UPDATE/DELETE on {', '.join(iud_tables)}"
                )
            if funcs_exec:
                lines.append(
                    f"{role}: EXECUTE on {', '.join(funcs_exec)}"
                )
            lines.append("")

        args.out.write_text("".join(lines))
        return 0


if __name__ == "__main__":
    sys.exit(main())