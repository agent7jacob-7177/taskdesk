# Task Desk

A web UI for an agent task queue in Postgres. It was built for one home lab's agents and is shared as is: no
support, no promise that it fits another setup.

View the task table (`agent_tasks`) as a board or a list, open a task with its dependencies and history, and talk to
the agents through notes (on project pages) and comments (in the task panel). That is the only input: the agents make
every change to tasks and projects (decision, task 973).

Names of people, agents, hosts and lanes are not in the code. They come from an entity registry in the same database
(design: [docs/ENTITIES.md](docs/ENTITIES.md); after tasks 1655 and 1656). In this README and the other docs the
owner is "the owner", the agent that receives the owner's messages is "the main agent", the others are "peer
agents", and examples use the demo seed: owner `owner` (display "Alex"), agents `alpha`, `alpha-main`, `beta`,
`gamma`, `delta`, host `omega`.

## Features

- Tasks: board, list, a read-only task panel with comments, projects and project pages with notes.
- Agent questions: an agent asks in a task or project thread, the owner answers there, and the question shows in
  the "Needs you" column.
- Live: what every machine is doing now, and two views of the main agent's last 24 hours: "<main agent> now" and
  "<main agent> clock" (with its wall view).
- Calendar: month, week and day views of finished runs, planned starts, due dates, scheduled jobs and quota resets.
- Scheduled: planned starts, due dates and a read-only mirror of scheduled jobs per host.
- Finance: Spend, Planned and Efficiency views of cost, open work and the cheapest way to route it.
- Wiki: a read-only view of a folder of markdown notes (`TASKDESK_WIKI_DIR`, optional), with search through a QMD
  server and a file scan as the fallback.
- Attachments: review files that agents upload to a task (images, audio, video, PDF, text), shown in the panel.
- Light and dark themes, phone layout, no external requests (the app loads nothing from the internet), no build
  step.

## Requirements

- Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).
- PostgreSQL 16 or newer (CI runs 18), reachable from the app, and a role that can create roles for the first-time
  setup.
- Optional: a Prometheus server (quota data for Calendar and Finance), a QMD server (wiki search), a Grafana
  dashboard (the "Grafana" link), Chromium with Playwright (the browser walks).

## Run locally

```sh
uv sync
uv run uvicorn taskdesk.app:app --host 127.0.0.1 --port 8787
```

## First-time setup

You need PostgreSQL 16 or later, `python3`, `uv` and `psql` on the machine that runs the script. Run it from a
checkout of this repository:

```sh
deploy/setup.sh --admin-dsn "dbname=<db> host=<db host> user=<admin>" [options]
```

The admin role needs `CREATEROLE` (or is a superuser) and the right to create objects in an empty database (the
database owner does). It does not have to be a superuser, and it is better if it is not. The steps, each skipped
when it is already done, so the script can be run again:

1. **Prerequisites:** `python3`, `uv`, `psql`; the database answers, runs PostgreSQL 16 or later, and the admin role
   may create roles (not checked with `--skip-roles`).
2. **The schema:** `db/apply.py --fresh`. As the admin it creates the group roles and `taskdesk_owner`, the
   extensions and the schema. Then it builds as `taskdesk_owner` (`SET ROLE`, reset at the end): the baseline
   `db/migrations/000_baseline.sql`, later files and the example seed (`db/seed/example/`) or your own with
   `--seed DIR`. Every table, view, sequence and function belongs to `taskdesk_owner`, a role that cannot log in, so
   the `SECURITY DEFINER` functions the app may call never run with a superuser's rights. On a schema that already
   has Task Desk, only the pending files run and nothing is seeded.
3. **The app's database login:** `taskdesk_app` gets `LOGIN` and a password, read from a prompt or from the first line
   of `--app-password-file` (at least 12 characters). The password is hashed on your machine (SCRAM-SHA-256,
   `scripts/set_app_login.py`, the password on stdin) and only the hash is sent: the server and its statement log never
   see the plaintext.
4. **The web login password:** `scripts/set_password.py` stores a hash in the config directory
   (`~/.config/taskdesk/`), unless one is set. Until then nobody can log in.
5. **The service:** `deploy/install.sh [REF]` installs a systemd user unit, runs the read-only smoke
   (`deploy/smoke.sh [BASE_URL]`) and rolls back on a failed smoke.

Options:

| Option | Meaning |
|---|---|
| `--admin-dsn DSN` | connection as the administrator (required) |
| `--schema NAME` | target schema (default `public`) |
| `--seed DIR` / `--no-seed` | a site seed instead of `db/seed/example`, or no seed |
| `--site-dir DIR` | a site layer (`DIR/ORDER`, `DIR/history/`, `DIR/roles.sql`), passed to `apply.py` |
| `--skip-roles` | an administrator ran the role script `db/bootstrap_roles.sql` already; the connecting role must then be `taskdesk_owner` or a member with `SET` (`GRANT taskdesk_owner TO <role> WITH SET TRUE`), otherwise `apply.py` refuses |
| `--app-password-file FILE` | read the `taskdesk_app` password from FILE instead of a prompt |
| `--no-app-login` | leave the `taskdesk_app` login alone |
| `--no-web-password` | do not run `scripts/set_password.py` |
| `--no-install` | stop before `deploy/install.sh` |
| `--ref REF` | the commit `install.sh` deploys (default: its own, `origin/main`) |
| `--dry-run` | print the steps, change nothing |

What it does not store: no database password in a file or in the process arguments (the `taskdesk_app` password goes
over stdin to the hashing step and only its hash is kept, in the database), no plaintext web password (only its hash
in the config directory), and no connection string for the app. Give the app its password yourself: `~/.pgpass`
for the DSN in `deploy/taskdesk.service` (`service=agent_db user=taskdesk_app`; change the service name to your own),
or `TASKDESK_DSN` in `~/.config/taskdesk/env`, which the unit reads (`EnvironmentFile`).

Agent hosts get login roles of their own, made by the administrator, as members of `agents`, `agent_workers` or
`lease_users`; they hold no password in this repository either. To use your own names, write a seed (people, agents,
hosts, lanes; see `db/seed/example/`) and pass its directory with `--seed`.

A database that grew through the numbered history of an older install (a site history, kept outside this
repository) records the baseline once with `python3 db/apply.py --dsn <dsn> --adopt-baseline` instead; nothing is
run. `--fresh`, `--adopt-baseline` and plain runs are described under "Database schema".

## Configuration

Read once at start-up from the environment (`taskdesk/config.py`). The full table with the meaning of each
setting is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

| Variable | Default | Meaning |
|---|---|---|
| `TASKDESK_DSN` | `service=agent_db` | libpq connection string |
| `TASKDESK_SCHEMA` | `public` | Schema with the task tables |
| `TASKDESK_ACTOR` | the owner's key in the registry | Actor written to the event log |
| `TASKDESK_DISPATCHERS` | the registry's dispatcher hosts | Assignees whose queued tasks start at once |
| `TASKDESK_CONFIG_DIR` | `~/.config/taskdesk` | Password hash, session key, lockout state |
| `TASKDESK_OPEN_LAN` | `0` | `1` signs in every request from a private or loopback address without a password |
| `TASKDESK_GRAFANA_URL` | `http://localhost:3000/d/projects` | Target of the "Grafana" link |
| `TASKDESK_GRAFANA_FALLBACK_URL` | empty | Link used while the primary Grafana does not answer |
| `TASKDESK_WIKI_DIR` | none | Folder of markdown notes the Wiki shows (read-only). Unset or missing: `/wiki` says no folder is configured, search and wiki attachments stay quiet |
| `TASKDESK_QMD_URL` | `http://127.0.0.1:8181/mcp` | QMD endpoint for wiki search |
| `TASKDESK_PROMETHEUS_URL` | `http://localhost:9090` | Prometheus HTTP API for quota data |
| `TASKDESK_PROMETHEUS_FALLBACK_URL` | empty | Second Prometheus with the same metrics, asked while the first does not answer |
| `TASKDESK_FLOW_CREDITS` | `0` | `1` adds the Google Flow credits row to Finance > Usage; needs an exporter of the `flow_credits_*` metrics (`docs/USAGE.md`) |
| `TASKDESK_QUIET_HOURS` | `2` | Hours without activity before an interactive task shows "quiet" |
| `TASKDESK_ATTACH_DIR` | `~/.local/share/taskdesk-attachments` | Uploaded review files |
| `TASKDESK_TZ` | `America/New_York` | Time zone of the Graph, Calendar and Scheduled views |

Open LAN mode trades security for convenience: anyone on the network can read every task and write notes and
comments. Leave it at `0` unless the network is yours alone. The app speaks plain HTTP; put your own access control
in front of it when it is reachable from elsewhere.

## Development

The gate every change must pass:

```sh
uv run ruff check . && uv run pytest -q
```

Database tests create and drop a throwaway schema `taskdesk_test_<pid>`, built from the migrations in `db/migrations`
in the order of `db/ORDER` (the baseline, then later files), followed by the example seed. When `PG_TEST_DSN` is
unset, they start a throwaway local PostgreSQL 16+ instance for the session (`tests/pg_temp.py`) and never fall back
to `service=agent_db`; when `PG_TEST_DSN` is set, they use that database and never touch the `public` schema. GitHub Actions runs the same checks on
every push and pull request (`.github/workflows/ci.yml`) against a `postgres:18` service; the schema comes from this
repository's `db/`, so CI needs no other checkout or secret. A second job, `fresh-install`, runs `deploy/setup.sh`
on an empty database of PostgreSQL 16, 17 and 18 as a non-superuser admin, checks that `taskdesk_owner` owns every
object and that the app's password is stored as a SCRAM verifier, and runs the smoke without a wiki folder.

The browser walks in `tests/e2e/` are not part of the gate; see [tests/e2e/README.md](tests/e2e/README.md).

More:

- **[Documentation site](https://agent7jacob-7177.github.io/taskdesk/):** intro, setup, database overview and every
  screen with pictures from demo data ([docs/SITE.md](docs/SITE.md): how it is built).
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the contract for everyone working on the code: stack, files and
  owners, settings, routes, SQL functions.
- [docs/ENTITIES.md](docs/ENTITIES.md): the entity registry design.
- [docs/DESIGN_SYSTEM.md](docs/DESIGN_SYSTEM.md), [docs/CALENDAR.md](docs/CALENDAR.md),
  [docs/FINANCE.md](docs/FINANCE.md), [docs/SCHEDULED.md](docs/SCHEDULED.md),
  [docs/ATTACHMENTS_PLAN.md](docs/ATTACHMENTS_PLAN.md): the contracts of the individual screens.
- Mockups and screenshots are in the design archive (kept privately, not in this repository).

## Database schema

The SQL for the database lives in `db/`:

| Path | What |
|---|---|
| `db/migrations/000_baseline.sql` | The whole schema as of ledger number 031 (its header says so): tables, functions, views, and the grants to the group roles. A new install runs it first; it holds no data and no owner. |
| `db/migrations/032_*.sql` and up | Later changes, one numbered file each (none yet). |
| `db/ORDER` | One file name per line: the apply order (the baseline first). |
| `db/bootstrap_roles.sql` | The cluster roles: `taskdesk_owner` (owns a fresh install, `NOLOGIN`, no other attribute) and the group roles `agents`, `agent_workers`, `lease_users`, `taskdesk_app`, `grafana_ro`, `agent_inbox`. All `NOLOGIN`, no passwords. |
| `db/bootstrap_extensions.sql` | `pgcrypto`, `pg_trgm`, `uuid-ossp` (schema `public` only). |
| `db/seed/example/` | The demo registry, projects and resources, run by `--fresh` unless `--no-seed`. |
| `db/apply.py` | Applies pending files in order, one transaction each, and records them in `schema_migrations(file, sha256, applied_at, applied_by)`. |

The numbered history before the baseline (the files up to 031, their rollbacks and the seeds of a real site) is not
in this repository: it belongs to the site that grew through it.

```sh
python3 db/apply.py --dsn <dsn> --dry-run                         # list pending files
python3 db/apply.py --dsn <dsn> --fresh                           # new database: roles, extensions, baseline, seed
python3 db/apply.py --dsn <dsn> --schema scratch --fresh          # ... into a schema of its own (created if missing)
python3 db/apply.py --dsn <dsn>                                   # apply what is pending (schema public)
python3 db/apply.py --dsn <dsn> --adopt-baseline                  # a database built from the numbered history
```

`--fresh` makes `taskdesk_owner` the owner of everything it creates (see step 2 above). A later plain run on such a
database (ledger owned by `taskdesk_owner`) also runs its files as `taskdesk_owner`, so new tables and functions keep
that owner; the connecting role needs `GRANT taskdesk_owner TO <role> WITH SET TRUE`, else `apply.py` refuses (exit 2).
On any other database (a different ledger owner) nothing changes and files run as the connecting role.
`--dry-run`, `--adopt-baseline` and `--baseline` never change roles. `--adopt-baseline` is for a database whose ledger already holds the
numbered history through 031: it records the baseline and runs nothing; a plain run on such a database refuses
until then. A new change is a new numbered file from 032 plus one line at the end of `db/ORDER`. An applied file is
never edited: its sha256 is in the ledger, and `apply.py` refuses (exit 2) when it differs (`--allow-changed FILE`
overrides). Several functions pin `search_path` to the schema they were created in, so `apply.py` sets exactly the
target schema. `python3 db/apply.py --help` lists the rest (`--site-dir`, `--seed`, `--skip-roles`).

Restoring data into a fresh build: `python3 db/apply.py --dsn <dsn> --fresh --no-seed` (skip the example seed so
the restore brings in the real site data), then `pg_restore --data-only --disable-triggers -L keep.list -d <db> <dump>`
where `keep.list` contains only the `TABLE DATA` and `SEQUENCE SET` entries for the build's own public tables (not
`schema_migrations`, not legacy tables the build has never seen). This avoids row-clash and missing-table errors that
a bare `pg_restore --data-only` on the whole dump produces (reported on #1660).

## Licence

MIT, copyright The Task Desk authors (the `LICENSE` file arrives with task 1659).

The fonts in `taskdesk/static/fonts/`, Atkinson Hyperlegible Next and Atkinson Hyperlegible Mono, are under the SIL Open
Font License 1.1 (`taskdesk/static/fonts/OFL.txt`).
