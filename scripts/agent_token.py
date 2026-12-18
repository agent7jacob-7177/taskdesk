"""Create an upload token for an agent host: uv run python scripts/agent_token.py <host>

Prints the token once; only its hash goes into TASKDESK_CONFIG_DIR/agent_tokens.json (mode 600). Running it
again for the same host replaces that host's token. Hosts: the entity registry's agents with uploads (read with
TASKDESK_DSN and TASKDESK_SCHEMA, like the app).
"""
import os
import sys


def upload_hosts(settings) -> tuple[str, ...]:
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row

    from taskdesk import registry
    from taskdesk.pg import inline_service

    with psycopg.connect(inline_service(settings.dsn), autocommit=True, row_factory=dict_row,
                         connect_timeout=10) as conn:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(settings.schema)))
        return registry.load(conn).upload_hosts


def main() -> int:
    # Make the repo root importable: this script lives in scripts/, the package in taskdesk/.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from taskdesk.attachments import create_token
    from taskdesk.config import get_settings

    settings = get_settings()
    try:
        hosts = upload_hosts(settings)
    except Exception as exc:  # noqa: BLE001 - say why, do not print a traceback
        print(f"agent_token.py: cannot read the upload hosts from the entity registry: {exc}", file=sys.stderr)
        return 1
    if len(sys.argv) != 2 or sys.argv[1] not in hosts:
        print(f"usage: agent_token.py <{'|'.join(hosts) or 'no upload hosts in the registry'}>", file=sys.stderr)
        return 2
    token = create_token(settings.config_dir, sys.argv[1], hosts)
    print(token)
    print(f"Token for {sys.argv[1]} printed once; put it in ~/.config/agent-task/taskdesk-token (mode 600) there.",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
