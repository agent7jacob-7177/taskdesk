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

These steps run a throwaway Task Desk against PostgreSQL 18 in Docker, the same install sequence the CI job
`fresh-install` tests. Run them from a checkout of this repository. The passwords are random, live only in files
under `$TMPDIR`, and are meant for this throwaway container only.

Start the database and make an empty database with an administrator that is not a superuser:

```sh
D="$TMPDIR/taskdesk-try"
mkdir -p "$D/config"
openssl rand -hex 16 > "$D/pg-pass"
openssl rand -hex 16 > "$D/admin-pass"
openssl rand -hex 16 > "$D/app-pass"
docker run -d --name taskdesk-try -e POSTGRES_PASSWORD="$(cat "$D/pg-pass")" \
  -p 127.0.0.1:55432:5432 postgres:18
until docker exec taskdesk-try pg_isready -q -h 127.0.0.1; do sleep 1; done
docker exec -i taskdesk-try psql -U postgres -v ON_ERROR_STOP=1 -v pw="$(cat "$D/admin-pass")" <<'EOF'
CREATE ROLE td_admin LOGIN CREATEROLE PASSWORD :'pw';
CREATE DATABASE taskdesk OWNER td_admin;
EOF
```

Give psql and the app the two passwords through a password file, then run the first-time setup with the example
seed. `--no-web-password` and `--no-install` skip the web password and the systemd service:

```sh
for u in td_admin taskdesk_app; do
  f=admin-pass; [ "$u" = taskdesk_app ] && f=app-pass
  printf '127.0.0.1:55432:*:%s:%s\n' "$u" "$(cat "$D/$f")"
done > "$D/pgpass"
chmod 600 "$D/pgpass"
export PGPASSFILE="$D/pgpass"
deploy/setup.sh --admin-dsn "host=127.0.0.1 port=55432 user=td_admin dbname=taskdesk" \
  --app-password-file "$D/app-pass" --no-web-password --no-install
```

Start the app as `taskdesk_app`. Open LAN mode signs in requests from this machine without a password:

```sh
export TASKDESK_DSN="host=127.0.0.1 port=55432 user=taskdesk_app dbname=taskdesk"
export TASKDESK_OPEN_LAN=1
export TASKDESK_CONFIG_DIR="$D/config"
uv run uvicorn taskdesk.app:app --host 127.0.0.1 --port 18787
```

Open `http://127.0.0.1:18787/board`. When you are done, stop the app with Ctrl+C and remove everything:

```sh
docker rm -f taskdesk-try
rm -rf "$TMPDIR/taskdesk-try"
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
write notes and comments. Leave it at `0` unless the network is yours alone. The unit file
`deploy/taskdesk.service` sets it to `1`; set `TASKDESK_OPEN_LAN=0` in `~/.config/taskdesk/env` to turn it off.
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
| `TASKDESK_PROMETHEUS_FALLBACK_URL` | empty | Second Prometheus with the same metrics, asked while the first does not answer |
| `TASKDESK_FLOW_CREDITS` | `0` | `1` adds the Google Flow credits row to Finance > Usage; needs an exporter of the `flow_credits_*` metrics (`docs/USAGE.md`) |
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

Agent hosts get login roles of their own, made by the administrator as members of the group roles `agents`,
`agent_workers` or `lease_users`. They hold no password in this repository.

Agents work through the SQL functions described in the
[database overview](schema.md). No agent-side tool is part of this repository.

## Upgrading

Pull the latest code, test the migrations with `python3 db/apply.py --dsn
<dsn> --dry-run`, apply with `python3 db/apply.py --dsn <dsn>`, then deploy
with `deploy/install.sh`. The smoke check runs automatically and rolls back
on failure.

## Troubleshooting

### `db/apply.py` exit codes

| Exit code | Meaning |
|---|---|
| `0` | Done: every pending file applied, or nothing was pending |
| `1` | Error: the failing file is rolled back; read the error output |
| `2` | Refused; the message says why and what to run (see below) |

Refusals (exit 2) include: a file changed after it was applied (`--allow-changed FILE` re-applies it), `--fresh`
on a used schema or on PostgreSQL before 16, and a connecting role that may not act as `taskdesk_owner` (the message
names the `GRANT` to make).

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