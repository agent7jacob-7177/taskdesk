#!/bin/bash
# First-time setup of Task Desk (task 1656, docs/ENTITIES.md section g). Run from a checkout of this repository:
#   deploy/setup.sh --admin-dsn "dbname=<db> host=<db host> user=<admin>" [options]
# Steps, each skipped when it is already done, so the script can be run again:
#   1. prerequisites: python3, uv, psql, the database answers, the admin role may create roles (or --skip-roles)
#   2. the schema: db/apply.py --fresh. As the admin it creates the group roles and taskdesk_owner, the extensions
#      and the schema; then, as taskdesk_owner (SET ROLE), db/migrations/000_baseline.sql, later files and the
#      example seed or --seed DIR. Every object belongs to taskdesk_owner, so the SECURITY DEFINER functions do
#      not run as a superuser. On a database that already has Task Desk, only the pending files run.
#   3. the app's database login: taskdesk_app gets LOGIN and a password, read from a prompt or --app-password-file.
#      The password goes to scripts/set_app_login.py on stdin; it is hashed there (SCRAM-SHA-256, by libpq) and
#      only the hash is sent to the server (ALTER ROLE ... PASSWORD '<hash>'). The plaintext is not written
#      anywhere; give it to the app yourself (~/.pgpass for the DSN in deploy/taskdesk.service, or TASKDESK_DSN in
#      ~/.config/taskdesk/env)
#   4. the web login password: scripts/set_password.py (stored as a hash in ~/.config/taskdesk/), when none is set
#   5. the service: deploy/install.sh [REF] (systemd user unit, smoke check, rollback on a failed smoke)
# PostgreSQL 16 or later (the server of --admin-dsn). Agent hosts get login roles of their own as members of agents, agent_workers or lease_users (README).
#
# Options:
#   --admin-dsn DSN            connection as an administrator: a role with CREATEROLE (or a superuser) that may
#                              create objects in the database (required)
#   --schema NAME              target schema (default public)
#   --seed DIR | --no-seed     a site seed instead of db/seed/example, or no seed
#   --site-dir DIR             a site layer (DIR/ORDER, DIR/history/, DIR/roles.sql), passed to apply.py
#   --skip-roles               an administrator created the group roles already (bootstrap_roles.sql)
#   --app-password-file FILE   read the taskdesk_app password from FILE (first line) instead of a prompt
#   --no-app-login             leave the taskdesk_app login alone
#   --no-web-password          do not run scripts/set_password.py
#   --no-install               stop before deploy/install.sh
#   --ref REF                  the commit install.sh deploys (default: its own default, origin/main)
#   --dry-run                  print the steps, change nothing
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
CONFIG_DIR=${TASKDESK_CONFIG_DIR:-$HOME/.config/taskdesk}

ADMIN_DSN="" SCHEMA=public SEED_ARGS=() SITE_ARGS=() SKIP_ROLES=() PW_FILE="" APP_LOGIN=1 WEB_PW=1 INSTALL=1 REF=""
DRY=0
usage() { sed -n '2,/^set -euo/p' "$0" | sed -e '$d' -e 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [ $# -gt 0 ]; do
  case $1 in
    --admin-dsn) ADMIN_DSN=$2; shift ;;
    --schema) SCHEMA=$2; shift ;;
    --seed) SEED_ARGS=(--seed "$2"); shift ;;
    --no-seed) SEED_ARGS=(--no-seed) ;;
    --site-dir) SITE_ARGS=(--site-dir "$2"); shift ;;
    --skip-roles) SKIP_ROLES=(--skip-roles) ;;
    --app-password-file) PW_FILE=$2; shift ;;
    --no-app-login) APP_LOGIN=0 ;;
    --no-web-password) WEB_PW=0 ;;
    --no-install) INSTALL=0 ;;
    --ref) REF=$2; shift ;;
    --dry-run) DRY=1 ;;
    -h|--help) usage 0 ;;
    *) echo "setup: unknown option $1" >&2; usage 2 >&2 ;;
  esac
  shift
done
if [ -z "$ADMIN_DSN" ]; then
  echo "setup: --admin-dsn is required" >&2
  exit 2
fi

step() { echo "== $*"; }
run() {  # print the command; run it unless --dry-run
  echo "   \$ $*"
  [ "$DRY" = 1 ] || "$@"
}
psql_admin() { psql "$ADMIN_DSN" -X -v ON_ERROR_STOP=1 -At "$@"; }

step "1. prerequisites"
missing=0
for tool in python3 uv psql; do
  if command -v "$tool" >/dev/null; then echo "   ok      $tool"; else echo "   MISSING $tool"; missing=1; fi
done
[ "$missing" = 0 ] || { echo "setup: install the missing tools first" >&2; exit 1; }
if [ "$DRY" = 1 ]; then
  echo "   (dry run: the database checks are skipped)"
  built=unknown
else
  psql_admin -c 'SELECT 1' >/dev/null || { echo "setup: cannot connect with --admin-dsn" >&2; exit 1; }
  echo "   ok      the database answers"
  version=$(psql_admin -c 'SHOW server_version_num')
  [ "$version" -ge 160000 ] || { echo "setup: PostgreSQL 16 or later is required (the server is $((version / 10000)))" >&2; exit 1; }
  echo "   ok      PostgreSQL $((version / 10000))"
  if [ ${#SKIP_ROLES[@]} = 0 ]; then
    may=$(psql_admin -c "SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
    if [ "$may" != t ]; then
      echo "setup: the admin role may not create roles: use a role with CREATEROLE, or let an administrator run" \
           "db/bootstrap_roles.sql and pass --skip-roles" >&2
      exit 1
    fi
    echo "   ok      the admin role may create roles"
  fi
  # psql interpolates :'schema' only in input it reads, not in -c
  built=$(echo "SELECT to_regclass(format('%I.agent_tasks', :'schema')) IS NOT NULL" | psql_admin -v schema="$SCHEMA")
fi

step "2. the schema ($SCHEMA)"
run uv sync -q --frozen --project "$REPO"
APPLY=(uv run --project "$REPO" python "$REPO/db/apply.py" --dsn "$ADMIN_DSN" --schema "$SCHEMA")
if [ "$built" = t ]; then
  echo "   Task Desk is already in $SCHEMA: applying pending files only (no seed)"
  run "${APPLY[@]}" "${SITE_ARGS[@]}" "${SKIP_ROLES[@]}"
else
  run "${APPLY[@]}" --fresh "${SEED_ARGS[@]}" "${SITE_ARGS[@]}" "${SKIP_ROLES[@]}"
fi

step "3. the app's database login (taskdesk_app)"
if [ "$APP_LOGIN" = 0 ]; then
  echo "   skipped (--no-app-login)"
elif [ "$DRY" = 1 ]; then
  echo "   would read the password from ${PW_FILE:-a prompt}, hash it here (SCRAM-SHA-256) and run" \
       "ALTER ROLE taskdesk_app LOGIN PASSWORD '...' with the hash"
else
  if [ -n "$PW_FILE" ]; then
    IFS= read -r pw < "$PW_FILE" || true  # a last line without a newline still counts; empty fails the length check
  else
    IFS= read -r -s -p "   password for the database role taskdesk_app: " pw; echo
    IFS= read -r -s -p "   again: " pw2; echo
    [ "$pw" = "$pw2" ] || { echo "setup: the passwords differ" >&2; exit 1; }
  fi
  [ ${#pw} -ge 12 ] || { echo "setup: use at least 12 characters for the taskdesk_app password" >&2; exit 1; }
  # Hashed on this side by libpq (SCRAM-SHA-256); the password is on stdin of the helper, never in argv or the
  # environment, and only the verifier reaches the server and its statement log.
  printf '%s' "$pw" | uv run --project "$REPO" python "$REPO/scripts/set_app_login.py" "$ADMIN_DSN" \
    || { echo "setup: ALTER ROLE taskdesk_app failed" >&2; exit 1; }
  unset pw pw2
  echo "   ok      taskdesk_app may log in; give the app the password (~/.pgpass or TASKDESK_DSN in $CONFIG_DIR/env)"
fi

step "4. the web login password"
if [ "$WEB_PW" = 0 ]; then
  echo "   skipped (--no-web-password)"
elif [ -f "$CONFIG_DIR/password.hash" ]; then
  echo "   already set ($CONFIG_DIR/password.hash); change it with: uv run python scripts/set_password.py"
else
  run uv run --project "$REPO" python "$REPO/scripts/set_password.py"
fi

step "5. the service"
if [ "$INSTALL" = 0 ]; then
  echo "   skipped (--no-install); later: deploy/install.sh [REF]"
else
  run "$HERE/install.sh" ${REF:+"$REF"}
fi
echo "== done$([ "$DRY" = 1 ] && echo ' (dry run: nothing was changed)')"
