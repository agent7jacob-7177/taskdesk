# Setup

Task Desk runs as a single FastAPI process backed by PostgreSQL 16 or newer.
This page covers how to try it in a throwaway container, install it as a
systemd user service, configure it, and keep it up to date.

## Requirements

Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

PostgreSQL 16 or newer, reachable from the app, and a role that can create
roles for the first-time setup.

Optional: a Prometheus server (quota data for Calendar and Finance), a QMD
server (wiki search), a Grafana dashboard (the "Grafana" link).

## Try it in a container

These steps build a throwaway Task Desk inside Docker. The database password
and the app password are generated at runtime and never stored in the repo.

```sh
PG_PASS=$(openssl rand -hex 16)
echo "$PG_PASS" > "$TMPDIR/pg-pass"
docker run -d --name taskdesk-db \
  -e POSTGRES_PASSWORD="$PG_PASS" \
  -e POSTGRES_DB=taskdesk_fresh \
  -e POSTGRES_USER=ci_admin \
  -p 55432:5432 \
  -v "$TMPDIR/pg-data:/var/lib/postgresql" \
  postgres:18

ADMIN_DSN="postgresql://ci_admin:$PG_PASS@127.0.0.1:55432/postgres"
psql "$ADMIN_DSN" -c "CREATE ROLE ci_admin LOGIN CREATEROLE PASSWORD 'ci-only-admin-password'"
psql "$ADMIN_DSN" -c 'CREATE DATABASE taskdesk_fresh OWNER ci_admin'
ADMIN_DSN="postgresql://ci_admin:$PG_PASS@127.0.0.1:55432/taskdesk_fresh"

APP_PASS=$(openssl rand -hex 16)
echo "$APP_PASS" > "$TMPDIR/app-pass"
deploy/setup.sh --admin-dsn "$ADMIN_DSN" \
  --app-password-file "$TMPDIR/app-pass" \
  --no-web-password --no-install

export TASKDESK_DSN="postgresql://taskdesk_app:<admin password>@127.0.0.1:55432/taskdesk_fresh"
export TASKDESK_OPEN_LAN=1
export TASKDESK_CONFIG_DIR="$TMPDIR/taskdesk-config"
mkdir -p "$TASKDESK_CONFIG_DIR"
uv run uvicorn taskdesk.app:app --host 127.0.0.1 --port 18787

# Open http://127.0.0.1:18787/board
```

All passwords are generated at runtime and written only to files under
`$TMPDIR`. Stop everything when done:

```sh
kill %1
docker rm -f taskdesk-db
rm -rf "$TMPDIR/pg-data" "$TMPDIR/pg-pass" "$TMPDIR/app-pass" "$TMPDIR/taskdesk-config"
```

## Install for real

### What `deploy/setup.sh` does

Run from a checkout of this repository:

```sh
deploy/setup.sh --admin-dsn "dbname=<db> host=<db host> user=<admin>" [options]
```

The script runs five steps, each skipped when it is already done:

1. **Prerequisites:** checks that `python3`, `uv` and `psql` are installed;
   verifies the database answers, runs PostgreSQL 16 or later, and the admin
   role may create roles.
2. **The schema:** runs `db/apply.py --fresh` as the admin role. This creates
   the group roles and `taskdesk_owner`, the extensions and the schema, then
   applies the baseline migration and the example seed (or a custom seed
   passed with `--seed DIR`). Every table, view, sequence and function belongs
   to `taskdesk_owner`, a role that cannot log in. On a database that already
   has Task Desk, only the pending files run.
3. **The app's database login:** creates the `taskdesk_app` role with `LOGIN`
   and a password. The password is read from a prompt or from the first line
   of `--app-password-file` (at least 12 characters). The password is hashed
   on the local machine (SCRAM-SHA-256, by libpq) and only the hash is sent
   to the server. The plaintext is never written anywhere.
4. **The web login password:** runs `scripts/set_password.py` to store a hash
   in the config directory (`~/.config/taskdesk/`), unless one is already set.
5. **The service:** runs `deploy/install.sh`, which installs a systemd user
   unit, runs a read-only smoke check, and rolls back on failure.

### Options

| Option | Meaning |
|---|---|
| `--admin-dsn DSN` | connection as the administrator (required) |
| `--schema NAME` | target schema (default `public`) |
| `--seed DIR` / `--no-seed` | a site seed instead of `db/seed/example/`, or no seed |
| `--site-dir DIR` | a site layer passed to `apply.py` |
| `--skip-roles` | an administrator created the group roles already |
| `--app-password-file FILE` | read the `taskdesk_app` password from FILE |
| `--no-app-login` | leave the `taskdesk_app` login alone |
| `--no-web-password` | do not run `scripts/set_password.py` |
| `--no-install` | stop before `deploy/install.sh` |
| `--ref REF` | the commit `install.sh` deploys (default: its own) |
| `--dry-run` | print the steps, change nothing |

### What it never stores

No database password in a file or in process arguments (the
`taskdesk_app` password goes over stdin to the hashing step and only its
hash is kept, in the database). No plaintext web password (only its hash in
the config directory). No connection string for the app. Give the app its
password yourself: `~/.pgpass` for the DSN in `deploy/taskdesk.service`
(`service=agent_db user=taskdesk_app`), or `TASKDESK_DSN` in
`~/.config/taskdesk/env`.

### The systemd user service

`deploy/install.sh [REF]` clones the repository into
`~/.local/share/taskdesk`, installs the unit file
(`deploy/taskdesk.service`), and starts it. The unit runs from its own
checkout, so work in the development checkout never changes what is running.

After the restart, `deploy/smoke.sh` checks the running app read-only (GET
only: `/healthz`, the login page, board, list, projects, wiki for a signed-in
session) and the service journal is searched for a Traceback since the
restart. If either fails, the previous commit is redeployed and checked, and
the script exits 1 ("ROLLED BACK"). Set `TASKDESK_NO_ROLLBACK=1` to keep the
failed build running for debugging.

### Open LAN mode

`TASKDESK_OPEN_LAN=1` signs in every request from a private or loopback
address without a password. Anyone on the network can read every task and
write notes and comments. Leave it at `0` unless the network is yours alone.
The app speaks plain HTTP; put your own access control in front of it when
it is reachable from elsewhere.

## Configuration

Read once at start-up from the environment (`taskdesk/config.py`). The full
table with the meaning of each setting is in
[ARCHITECTURE.md](../ARCHITECTURE.md).

| Variable | Default | Meaning |
|---|---|---|
| `TASKDESK_DSN` | `service=agent_db` | libpq connection string |
| `TASKDESK_SCHEMA` | `public` | Schema with the task tables |
| `TASKDESK_ACTOR` | the owner's key in the registry | Actor written to the event log |
| `TASKDESK_DISPATCHERS` | the registry's dispatcher hosts | Assignees whose queued tasks start at once |
| `TASKDESK_CONFIG_DIR` | `~/.config/taskdesk` | Password hash, session key, lockout state |
| `TASKDESK_OPEN_LAN` | `0` | `1` signs in from private/loopback without a password |
| `TASKDESK_GRAFANA_URL` | `http://localhost:3000/d/projects` | Target of the "Grafana" link |
| `TASKDESK_GRAFANA_FALLBACK_URL` | empty | Link while the primary Grafana does not answer |
| `TASKDESK_WIKI_DIR` | none | Folder of markdown notes the Wiki shows (read-only) |
| `TASKDESK_QMD_URL` | `http://127.0.0.1:8181/mcp` | QMD endpoint for wiki search |
| `TASKDESK_PROMETHEUS_URL` | `http://localhost:9090` | Prometheus HTTP API for quota data |
| `TASKDESK_QUIET_HOURS` | `2` | Hours without activity before a task shows "quiet" |
| `TASKDESK_ATTACH_DIR` | `~/.local/share/taskdesk-attachments` | Uploaded review files |
| `TASKDESK_TZ` | `America/New_York` | Time zone of the Graph, Calendar and Scheduled views |

## Your own names

People, agents, hosts and lanes come from the entity registry seed in
`db/seed/example/`. The seed provides demo rows: owner `owner` (display name
"Alex"), agents `alpha`, `alpha-main`, `beta`, `gamma`, `delta`, and host
`omega`.

To use your own names, write a seed directory following the same SQL file
format (`.sql` files ordered `010_people_agents.sql` through `080_resources.sql`)
and pass `--seed DIR` to `deploy/setup.sh`. See
[ENTITIES.md](../ENTITIES.md) for the registry design.

## Connecting agents

Agent hosts get login roles of their own, created by the administrator. Each
role is added as a member of the group roles (`agents`, `agent_workers`,
`lease_users`) using `SET` so the grant is permanent:

```sql
GRANT agents TO <agent_role> WITH SET TRUE;
```

Agents work through the SQL functions described in
[guide/schema.md](schema.md). Do not describe any agent-side tool or CLI in
these docs: none is in this repository.

## Upgrading

Pull the latest code, test the migrations with `python3 db/apply.py --dsn
<dsn> --dry-run`, apply with `python3 db/apply.py --dsn <dsn>`, then deploy
with `deploy/install.sh`. The smoke check runs automatically and rolls back
on failure.

## Troubleshooting

### `db/apply.py` exit codes

| Exit code | Meaning |
|---|---|
| `0` | All pending files applied successfully |
| `1` | A migration failed (check the error output) |
| `2` | The schema ledger owner does not match `taskdesk_owner` (run with
`--skip-roles` if the roles already exist), or a file was changed after
it was applied (override with `--allow-changed FILE`) |

### The smoke check fails

`deploy/smoke.sh` checks `/healthz` (HTTP 200), `/api/summary` (JSON with
`needs_you`), `/login`, and several pages. If it fails, check the service
journal for a Traceback:

```sh
journalctl --user -u taskdesk.service --since "10 min ago" --no-pager -o cat
```

If the app restarts and the smoke still fails, the rollback script redeployed
the previous commit. Set `TASKDESK_NO_ROLLBACK=1` to keep the failed build
running for debugging.