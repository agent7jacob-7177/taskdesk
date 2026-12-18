#!/usr/bin/env python3
"""Give the database role taskdesk_app a login and a password, hashing the password here (task 1682).

  printf '%s' "$password" | python3 scripts/set_app_login.py "<admin libpq DSN>"

The password is read from stdin (never argv or the environment), turned into a SCRAM-SHA-256 verifier by libpq on
this side of the connection, and only the verifier is sent: ALTER ROLE taskdesk_app LOGIN PASSWORD '<verifier>'.
The plaintext never reaches the server, its logs or pg_stat_activity. Exit codes: 0 done, 1 failed, 2 bad input.
"""
import sys

import psycopg
from psycopg import sql

ROLE = "taskdesk_app"
MIN_LENGTH = 12


def main(argv, stdin=sys.stdin):
    if len(argv) != 1:
        print("usage: set_app_login.py DSN   (the password on stdin)", file=sys.stderr)
        return 2
    password = stdin.readline().rstrip("\r\n")
    if len(password) < MIN_LENGTH:
        print(f"set_app_login: use at least {MIN_LENGTH} characters for the {ROLE} password", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(argv[0], autocommit=True, connect_timeout=10) as conn:
            verifier = conn.pgconn.encrypt_password(password.encode(), ROLE.encode(), b"scram-sha-256").decode()
            conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(ROLE),
                                                                           sql.Literal(verifier)))
    except psycopg.Error as exc:
        print(f"set_app_login: ALTER ROLE {ROLE} failed: {str(exc).splitlines()[0]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
