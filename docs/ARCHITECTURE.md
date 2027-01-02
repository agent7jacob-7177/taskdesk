# Task Desk architecture contract

Everyone who works on this repo (people, local agents, Claude Code) follows this page. If a task needs something the page does not allow, stop and say so in the task result instead of working around it.

## What it is

A web interface for the agent task table in a Postgres database (`agent_db` by default). One user, the owner, on a home network. It shows tasks, projects, their history and dependencies. Since task 973 (decision, 2026-12-12) it is **read-only except notes and comments** (and one display setting, what the TV wall shows, task 2553): the owner writes notes on a project page and comments in the task panel, and agents make every change to tasks and projects. See [Read-only UI](#read-only-ui-task-973).

- Python 3.12+, FastAPI, uvicorn (one worker), psycopg 3 with a connection pool.
- Pages are rendered on the server with Jinja templates. htmx swaps parts of the page; it is vendored under `taskdesk/static/vendor/` (SortableJS was removed with drag and drop in task 973). **Nothing is loaded from the internet. No Node, no build step, no CSS framework.** `/static` answers with `Cache-Control: no-cache`, so browsers revalidate (ETag, 304) and never pair a new page with old CSS after a deploy.
- Every write (now only notes and comments) goes through a SQL function that records an event with the owner's key as actor. The app's database role cannot write to tables directly.

## Gate

Run from the repo root. Every branch must pass it before it is pushed, and CI runs the same two commands.

```sh
uv run ruff check . && uv run pytest -q
```

Database tests build their schema from `db/migrations` in the order of `db/ORDER` (see README, "Database schema"; `TASKDESK_SQL_DIR` can point at another migrations directory). When `PG_TEST_DSN` is unset, they start a throwaway local PostgreSQL 16+ instance for the session (`tests/pg_temp.py`) and never fall back to `service=agent_db`; when `PG_TEST_DSN` is set, they use it. They run in a throwaway schema `taskdesk_test_<pid>` and never touch real rows. Never run a test against the `public` schema.

## Files and who owns them

A task edits only its own files. Shared files are owned by one task and are not edited by others.

| Path | Owner task | Purpose |
|---|---|---|
| `taskdesk/app.py`, `config.py`, `deps.py`, `pg.py` | 2.1 skeleton | App factory, settings, shared dependencies. Not edited by later tasks. |
| `taskdesk/db.py`, `tests/test_db.py` | 2.4 data layer | Pool, read queries, write wrappers |
| `taskdesk/auth.py`, `taskdesk/templates/login.html`, `scripts/set_password.py`, `tests/test_auth.py` | 2.5 login | Login, session, CSRF, lockout, `/healthz` |
| ~~`taskdesk/actions.py`~~ | 2.6 actions | Removed in task 973 (the UI no longer changes tasks); `tests/test_read_only.py` checks the routes are gone |
| `taskdesk/templates/base.html`, `templates/components/`, `static/css/tokens.css`, `base.css`, `components.css`, `static/js/app.js`, `static/vendor/`, `docs/DESIGN_SYSTEM.md` | 3.1 design system | Shell, tokens, shared pieces |
| `taskdesk/views/board.py`, `templates/board/`, `static/css/board.css`, `static/js/board.js`, `tests/test_view_board.py` | 3.2 board | Six status columns (empty To do and Problem, and always Done, as narrow strips), filters in one line, search, live refresh; one line above the columns while a lane is paused or down; read-only since task 973. What is on it and why: `docs/PAGES.md`. |
| `taskdesk/views/list.py`, `templates/list/`, `static/css/list.css`, `tests/test_view_list.py` | 3.3 list | |
| `taskdesk/views/task.py`, `templates/task/`, `static/css/task.css`, `static/js/task.js`, `tests/test_view_task.py` | 3.4 task panel | |
| `views/projects.py`, `templates/projects/`, `static/css/projects.css`, `tests/test_view_projects.py` | 3.5 forms | The new-task dialog (`views/new.py`, `templates/new/`, `new.css`, `new.js`) was removed in task 973 |
| `tests/e2e/` | 3.6 walk | Playwright walk and screenshots |
| `deploy/` | 4.1 deploy | systemd unit |
| `taskdesk/notes_db.py`, `tests/test_notes_db.py` | 6.3 notes data | see Phase 6 |
| `taskdesk/views/notes.py`, `templates/notes/`, `static/css/notes.css`, `static/js/notes.js`, `tests/test_view_notes.py` | 6.4 notes thread | |
| `taskdesk/views/project.py`, `templates/project/`, `static/css/project.css`, `tests/test_view_project.py` | 6.5 project page | |
| `taskdesk/views/wiki.py`, `taskdesk/wiki.py`, `taskdesk/qmd.py`, `templates/wiki/`, `static/css/wiki.css`, `tests/test_view_wiki.py` | 841 wiki | see Wiki |
| `static/css/graph.css` | 976 graph | header switcher, clock window switch and shared `.gcard` styles (Tasks this week view, `views/graph.py`, `templates/graph/page.html`, `static/js/graph.js` and `test_view_graph.py` removed in task 2776) |
| `taskdesk/flow_db.py`, the `handoff` filter in `db.py` (`HANDOFF_TASKS`) and `views/list.py` | 1029 flow data | see Main-agent flow views |
| `taskdesk/flow.py`, `taskdesk/views/flow.py`, `templates/graph/_views.html`, `now.html`, `_now_live.html`, `inout.html`, `lanes.html`, `_lanes_live.html`, `clock.html`, `_clock_live.html`, `_clock_dial.html`, `clock_wall.html`, `_clock_wall_live.html`, `static/css/flow.css`, `static/css/wall.css`, `static/css/wall_tokens.css`, `static/css/wall_clock.css`, `static/js/clock.js`, `static/js/wall.js`, `static/js/flowpick.js`, `tests/test_flow_layout.py`, `tests/test_view_flow.py`, the design archive | 1030, 1031, 1033, 1034, 1099, 1114, 1251, 1286, 1304, 1312 flow views | see Main-agent flow views. Adding `taskdesk.views.flow` to `ROUTER_MODULES` in `app.py` was the one line outside these files. |
| `taskdesk/scheduled_db.py`, `taskdesk/views/scheduled.py`, `templates/scheduled/`, `static/css/scheduled.css`, `tests/test_view_scheduled.py` | 1517 scheduled page | see Scheduled page. Adding `taskdesk.views.scheduled` to `ROUTER_MODULES` in `app.py` was the one line outside these files (plus the nav entry in `base.html` and the task panel's dates and jobs block in `views/task.py`, `templates/task/_panel.html`). |
| `taskdesk/live.py`, `live_db.py`, `views/live.py`, `tests/test_live.py`, `docs/LIVE.md` | 2455 live flow read layer | see `docs/LIVE.md` (state rules, JSON shape, files of the later pieces). Adding `taskdesk.views.live` to `ROUTER_MODULES` in `app.py` was the one line outside these files. |
| `taskdesk/views/find.py`, `static/js/find.js`, `static/css/find.css`, `tests/test_find.py` | 2715 search box | Global search box (`GET /find?q=`, `Cmd+K`/`Ctrl+K`/`/`, keys `1`–`5`, phone `.mbar` search button). Adding `taskdesk.views.find` to `ROUTER_MODULES` in `app.py` was the one line outside these files. |
| `docs/PAGES.md` | phase 19 contract | What each page and element is for, navigation, names, the look, the wall rule, and which files each piece of phase 19 owns. Read it before changing any page |
| Finance tab: `taskdesk/finance*.py`, `fin_db.py`, `views/finance.py`, `templates/finance/`, `static/css/finance*.css`, `db/migrations/027_*finance.sql`, the design archive | 1586 contract, 1587-1600 | see `docs/FINANCE.md` (definitions, files per task, routes). |
| `taskdesk/registry.py`, the registry tables and SQL switch (in `db/migrations/000_baseline.sql`), `db/seed/example/` | 1655, 1656a | Entity registry: people, agents, hosts, lanes and worker labels live in the database, loaded by `registry.py` (after tasks 1655 and 1656). Design: `docs/ENTITIES.md`. |
| `deploy/setup.sh` | 1656 | First-time setup for a new install |
| `pyproject.toml`, `uv.lock` | 2.1 skeleton | A task that needs a new dependency says so in its result; it does not edit these files. Everything listed under Stack is already declared. |

**Routers are picked up automatically.** `app.py` imports each module in `ROUTER_MODULES` if it exists and includes its `router` (a `fastapi.APIRouter`). To add a screen, create the module; do not edit `app.py`.

**Per-screen CSS and JS** are linked from the screen's own template through the `head` block of `base.html`. Screen CSS uses only the custom properties defined in `tokens.css`: no new hex colours in screen files. The two wall screens are the exception: they load their own copy of the colours, sizes and dial rules (`wall_tokens.css`, `wall_clock.css`, `wall.css`, `live_wall.css`) and no sheet of the pages (task 2707, `docs/PAGES.md` "The wall keeps working").

## Settings (`taskdesk/config.py`)

| Variable | Default | Meaning |
|---|---|---|
| `TASKDESK_DSN` | `service=agent_db` | Connection string; a `service=` entry is expanded with `pg.inline_service` so failover across both hosts works |
| `TASKDESK_SCHEMA` | `public` | Schema with the task tables (the throwaway schema in tests) |
| `TASKDESK_ACTOR` | the owner's key from the registry (`owner` in the example seed) | Actor written to the event log |
| `TASKDESK_DISPATCHERS` | the registry's dispatcher hosts | Assignees whose queued `task` rows a dispatcher starts at once |
| `TASKDESK_CONFIG_DIR` | `~/.config/taskdesk` | Password hash, session secret, lockout state |
| `TASKDESK_GRAFANA_URL` | `http://localhost:3000/d/projects` | Link target for "Grafana" |
| `TASKDESK_GRAFANA_FALLBACK_URL` | empty | Standby Grafana: the link points here while the primary's `/api/health` does not answer (probe ≤ 1 s, cached 30 s). Empty disables it |
| `TASKDESK_WIKI_DIR` | none | Read-only folder of markdown notes (see Wiki); unset: `/wiki` says no folder is configured |
| `TASKDESK_ATTACH_DIR` | `~/.local/share/taskdesk-attachments` | Uploaded review files, mode 700, files named `<sha[:2]>/<sha256>` (see Attachments API) |
| `TASKDESK_QMD_URL` | `http://127.0.0.1:8181/mcp` | QMD MCP endpoint for wiki search |
| `TASKDESK_PROMETHEUS_URL` | `http://localhost:9090` | Prometheus HTTP API for quota reset data (task 1563) |
| `TASKDESK_PROMETHEUS_FALLBACK_URL` | empty | Second Prometheus with the same metrics, asked while the first does not answer (task 3468) |
| `TASKDESK_FLOW_CREDITS` | `0` | `1` adds the Google Flow credits row to Finance > Usage; needs an exporter of the `flow_credits_*` metrics (`docs/USAGE.md`) |

## Wiki

Read-only view of the notes folder in `TASKDESK_WIKI_DIR` (optional). Task Desk never writes or pulls there (the front page runs read-only `git log` with fixed arguments, `--` before paths, no shell and a 3 s limit, cached 60 s per folder; when the folder is not a git clone, `git` is missing or too slow, it lists the newest files by date). Without the variable, or when the folder is missing, `/wiki` answers 200 with a short page that says no wiki folder is configured, and wiki search and wiki attachments stay quiet.

| Method and path | Returns |
|---|---|
| `GET /wiki` | front page (`templates/wiki/home.html`): search first, what changed, pinned (`entity_settings` `wiki_pins`), top folders (`Goal:` or first sentence of each `README.md`), and "About this wiki" (`README.md`) |
| `GET /wiki/{path}` | a `.md` page (including `index.md` and `README.md`), or a folder: its `README.md` and a listing (`?all=1` adds `_Archive`, `00_Raw_Sources`) |
| `GET /wiki/search?q=&all=1` | search results (so a top folder named `search` could not be browsed) |
| `GET /wiki-file/{path}` | `.png .jpg .jpeg .gif .svg .pdf` only; SVG with a locked-down CSP, as an attachment |

- **Path safety** (`wiki.resolve`): no component may start with a dot, and the real path, symlinks followed, must stay under the root. Anything else is 404. Pages over 2 MB are not rendered (413).
- **Hidden** from listings and search: dotfiles, `_Archive`, `00_Raw_Sources`, `scripts`, `services`, `skills`, `tests`, `draft_sql`, `04_Templates`. Their pages still open by URL, so links into them work.
- **Rendering**: markdown-it (CommonMark, tables, strikethrough, linkify for full URLs) with `html=False`. A page header (first line `📊 METADATA BLOCK`, older pages with a leading `#`, up to the closing `---`) becomes a Status / Updated / Keywords / Project / About line (`Project` and `About` only when not `none`) and stays out of search snippets; relative links point at the routes above; images from other sites become links. Fences whose language is `mermaid` become `<pre class="mermaid">` with escaped source and load vendored `mermaid.min.js` + `static/js/wiki.js` only on pages that have one (`securityLevel: "strict"`, theme follows dark/light, parse errors keep the source visible).
- **Search** (`qmd.py`): one MCP streamable-HTTP session per search, `query` with a single `lex` search, no rerank, 5 s in total. A hit shows QMD's title unless that is the header line or the file name; then the page's first `# ` heading. On any failure the visible `.md` files are scanned (substring, 50 results at most). The page says which one answered.

## Database

The schema SQL is in `db/` (migrations, apply order, roles, seeds, `apply.py`); see README, "Database schema".

Tables: `agent_tasks`, `agent_task_deps (task_id, depends_on)`, `agent_task_events`, `agent_projects`. Views: `agent_task_dash` (one row per task with the display `state`, `worker`, `cost_usd`, `waiting_on`), `agent_project_progress`, `agent_task_activity`.

Raw `status`: `queued, claimed, running, done, blocked, failed, cancelled, hold`. `hold_reason`: `deps`, `manual` or `scheduled` (waits for its planned start `start_after`; display state `waiting`). `kind`: `task, epic, admin, gate`.

Planned start (`agent_tasks.start_after`), due date (`agent_tasks.due_at`) and the scheduled-jobs mirror (`agent_schedules`, `agent_schedule_hosts`): `docs/SCHEDULED.md` (SQL 024/025, epic 1510). `agent_task_dash` does not carry the two dates; read them from the joined `agent_tasks t`.

Display state (column `agent_task_dash.state`) and the board column it maps to:

| `state` | Board column | Meaning |
|---|---|---|
| `needs owner` | Needs you | queued and assigned to the owner's key (the column also lists open agent questions, see "Agent questions") |
| `todo` | To do | queued, not started |
| `in progress` | In progress | claimed or running by a dispatcher, or queued with `started_at` set |
| `waiting` | On hold | `hold` (deps or manual), or a queued gate |
| `problem` | Problem | failed or blocked |
| `done` | Done | |
| `cancelled` | (list only) | |

A row is **locked** when `status` is `claimed` or `running`: a dispatcher owns it. Locked rows are read-only in the UI except Cancel.

### Functions that already exist

```
task_plan(p_created_by, p_assignee, p_title, p_brief DEFAULT '', p_project, p_phase, p_kind DEFAULT 'task',
          p_labels text[], p_size, p_parent_id, p_depends_on bigint[], p_hold boolean,
          p_workdir, p_github_ref, p_priority int, p_max_attempts int) -> bigint   -- new id
task_work_start(p_id, p_actor, p_worker) -> boolean     -- queued, no dispatcher: mark in progress
task_hold(p_id, p_actor) -> boolean                     -- queued -> hold (manual)
task_release(p_id, p_actor, p_force boolean) -> boolean -- hold -> queued; force ignores open dependencies
task_close(p_id, p_actor, p_result, p_result_url) -> boolean  -- -> done; refuses claimed/running/done/cancelled
task_cancel(p_id, p_actor) -> boolean
task_retry(p_id, p_actor, p_note) -> boolean            -- blocked/failed -> queued
task_cost(p_id, p_actor, p_cost numeric, p_worker) -> boolean
task_set_outcome(p_id, p_actor, p_outcome, p_reason, p_replaced_by) -> text  -- done rows only (migration 062)
task_set_wait(p_id, p_actor, p_waiting_for, p_recheck_at) -> text  -- not on cancelled rows (migration 063)
```

`done` means that the worker stopped. What the work was worth is `agent_tasks.outcome`: NULL (not judged), `accepted`,
`rejected` (reviewed, not usable) or `replaced` (superseded without being judged bad), with `outcome_reason` and
`replaced_by`. `task_set_outcome` returns `ok`, `not_found`, `not_done` or `invalid:<field>`; `rejected` and `replaced`
need a reason or `replaced_by`, and a NULL outcome clears all three. It writes an event and leaves `updated_at` alone.
The views `suggestion_results` and `worker_efficiency` count `rejected` as trouble and leave `replaced` out.

A task, or its open pull request, that waits for something outside (a store review, a release day, a person) has
`agent_tasks.waiting_for` and `recheck_at`, both set or both NULL. `task_set_wait` returns `ok`, `not_found` or
`invalid:<field>`: `recheck_at` must be in the future and at most 60 days ahead, both NULL clears, and a cancelled row
can only be cleared (`invalid:status`). It writes an event and leaves `updated_at` alone. The task page shows the wait.

Marking a row done fires the trigger `task_release_dependents`: every row on `hold`/`deps` whose dependencies are now all done becomes `queued`.

### Queue functions: lane pause and infrastructure requeue (migration 048)

```
lane_pause(p_agent, p_actor, p_until timestamptz, p_reason) -> void  -- replaces the lane's pause; NULL p_until = until resumed
lane_resume(p_agent, p_actor) -> boolean                             -- false when the lane was not paused
task_requeue_infra(p_id, p_actor, p_reason) -> boolean               -- claimed/running -> queued, attempt given back
```

- `p_agent` is an `entity_agents` key; an unknown one is an error. Pauses are in `agent_lane_pause`; one whose
  `paused_until` has passed counts as not paused.
- `task_claim` returns nothing for a paused lane. Claimed and running tasks keep going.
- `task_requeue_infra` is for a fault that was not the task's. Only the claimer (`claimed_by`) may call it, else it
  returns false. It keeps `progress`, releases the task's resources, notifies the lane and writes a `requeued` event.
- The groups `agents` and `agent_workers` may call all three. Resuming sends no notify: a dispatcher finds the waiting
  tasks at its next poll.

### Functions added by task 2.2 (now part of `db/migrations/000_baseline.sql`)

All are `LANGUAGE plpgsql SET search_path FROM CURRENT`, use unqualified names, and write one row to `agent_task_events`.

```
task_edit(p_id bigint, p_actor text, p_changes jsonb, p_expected_updated_at timestamptz DEFAULT NULL) -> text
```
- Keys allowed in `p_changes`: `title, brief, project, phase, kind, assignee, priority, labels, size, parent_id, github_ref, workdir, result, result_url`. JSON null clears a nullable field. `labels` is a JSON array of strings.
- Returns `ok`, `not_found`, `stale` (when `p_expected_updated_at` is given and differs from the row's `updated_at`), `locked` (claimed/running), or `invalid:<key>` (unknown key, empty title, unknown project, kind outside the allowed list, parent that does not exist or is the row itself). Nothing is changed unless it returns `ok`.
- Event kind `edited`; detail lists each changed field as `field: old -> new`, with the brief shown only as `brief: changed` followed by the previous brief text. Unchanged fields are not listed; if nothing differs it returns `ok` and writes no event.
- Sets `updated_at = now()`.

```
task_reopen(p_id bigint, p_actor text, p_hold boolean DEFAULT false) -> boolean
```
- `done` or `cancelled` -> `queued`, or `hold`/`manual` when `p_hold`. If the row has dependencies that are not done and `p_hold` is false, it goes to `hold`/`deps`. Clears `started_at`, `claimed_by`, `lease_until`; keeps `result`. Event `reopened`. Rows already released by it stay released.

```
task_work_stop(p_id bigint, p_actor text) -> boolean
```
- `queued` with `started_at` set -> clears `started_at` and `worker`. Event `stopped`.

```
task_dep_add(p_id bigint, p_actor text, p_depends_on bigint) -> text
task_dep_remove(p_id bigint, p_actor text, p_depends_on bigint) -> boolean
```
- `task_dep_add` returns `ok`, `not_found`, `self`, `exists`, `cycle` (the new edge would make a loop), or `locked`. If the dependency is not done and the row is `queued` and not started, the row moves to `hold`/`deps`. Event `dep_added`.
- `task_dep_remove` deletes the edge; if the row is on `hold`/`deps` and nothing open remains, it becomes `queued`. Event `dep_removed`.

The role is made by the roles script (`db/bootstrap_roles.sql`; a role is cluster-wide) and its grants are at the end of `000_baseline.sql`.

Role `taskdesk_app` (login): `SELECT` on the four tables and three views, `EXECUTE` on the `task_*` functions listed above, and no `INSERT/UPDATE/DELETE` on any table. For that to work the role file marks exactly those functions `SECURITY DEFINER` (they are owned by the schema owner and pin their search_path), revokes `EXECUTE` from `PUBLIC` on them and grants it to the agent roles and `taskdesk_app`, so a read-only role cannot use them to write.

Behaviour of the 007 functions as built (as built): `task_edit` checks in the order not_found, stale, locked, then validates every key; JSON null for `labels` means no labels and for `brief` an empty brief; a non-integer priority is `invalid:priority`. `task_dep_add` and `task_dep_remove` always bump `updated_at`. `task_reopen` keeps `attempt`, `error` and `result`.

### Login module (`taskdesk/auth.py`, task 2.5)

```python
router: fastapi.APIRouter                      # GET/POST /login, POST /logout, GET /healthz
def current_user(request) -> str               # signed-in user name; otherwise raises HTTPException(303, headers={"Location": "/login"})
                                               # for page requests, or HTTPException(401) when the request has the HX-Request header
def check_csrf(request) -> None                # raises HTTPException(403) unless header X-CSRF-Token (or form field csrf_token,
                                               # read by the route) matches the token bound to the session
def csrf_token(request) -> str                 # token for templates (<meta name="csrf-token">)
def set_password(config_dir: Path, password: str) -> None   # used by scripts/set_password.py
```

Files in `TASKDESK_CONFIG_DIR` (created mode 700, files mode 600): `password.hash` (scrypt from the standard library `hashlib.scrypt`, stored as `scrypt$n$r$p$salt_hex$hash_hex`), `session.key` (random, created on first start), `lockout.json`. Cookie `taskdesk_session`, signed with `itsdangerous.URLSafeTimedSerializer`, 30 days, `HttpOnly`, `SameSite=Lax`. If no `password.hash` exists, every login is refused with a message telling the user to run `scripts/set_password.py`.

**Open LAN mode (task 947, the owner's choice 2026-12-12).** With `TASKDESK_OPEN_LAN=1` (set in `deploy/taskdesk.service`; a site can turn it off), `auth.open_lan_middleware` signs in every request whose peer address is private or loopback (`ipaddress` `is_private`/`is_loopback`, IPv4-mapped IPv6 unwrapped; `X-Forwarded-For` is not trusted). It mints a normal signed session for that request and sets the cookie on the response, so CSRF works as before and a cross-site post without the cookie and token is still refused. `GET /login` redirects home, and Sign out is hidden. Any other address still gets the password login, so the password file stays in place. Trade-off accepted by the owner: anyone on the network, including guests and IoT devices, can read every task and write notes and comments, which the main agent acts on. To require the password again, set `TASKDESK_OPEN_LAN=0` and restart. If a reverse proxy is put in front (task 614), every request then comes from the proxy's private address, so the proxy must do its own access control or this mode must be turned off.

### Data layer (`taskdesk/db.py`, task 2.4)

```python
class Database:
    def __init__(self, settings: Settings): ...       # psycopg_pool.ConnectionPool, min 1, max 4, dict rows
    def close(self) -> None: ...
    def ping(self) -> bool: ...                        # SELECT 1, used by /healthz

    # reads (all return plain dicts / lists of dicts)
    def board(self, filters: Filters) -> dict[str, list[dict]]   # keys: needs, todo, prog, hold, prob, done
    def counts(self, filters: Filters) -> dict[str, int]         # same keys, plus cancelled, all
    def tasks(self, filters: Filters, sort: str = "-updated_at", limit: int = 200, offset: int = 0) -> list[dict]
    def task(self, task_id: int) -> dict | None       # row + waits_on[], blocks[], parent, children[], events[]
    def projects(self) -> list[dict]                   # key, name, repo, phases[{phase,total,done,in_progress,...}]
    def options(self) -> dict                          # projects, phases per project, assignees, labels in use
    def search_tasks(self, text: str, limit: int = 10) -> list[dict]   # used by GET /find?q= (task 2715)
    def release_preview(self, task_id: int) -> list[dict]
        # rows waiting on task_id: {id, title, assignee, kind, will_release, still_waiting_on[], dispatcher_starts}

    def lane_status(self) -> list[dict]
        # the board's line of paused and down lanes, one row per entity_agents row of kind 'agent': {agent, label, inbox_at, power, task_id,
        # task_title, run_heartbeat_at, queued, claimed_at, paused_until, pause_reason, pause_actor}

    # writes: thin wrappers over the SQL functions, actor = settings.actor
    def create(self, fields: dict) -> int
    def edit(self, task_id: int, changes: dict, expected_updated_at: str | None) -> str
    def start(self, task_id) -> bool;  def stop(self, task_id) -> bool
    def hold(self, task_id) -> bool;   def release(self, task_id, force: bool = False) -> bool
    def done(self, task_id, result: str, url: str | None, cost: float | None) -> bool
    def cancel(self, task_id) -> bool; def retry(self, task_id, note: str) -> bool
    def reopen(self, task_id, hold: bool = False) -> bool
    def dep_add(self, task_id, depends_on) -> str;  def dep_remove(self, task_id, depends_on) -> bool
```

`Filters` is a dataclass: `project, phase, assignee, kind, state, q` (all optional strings), among others; `queued` (bool: raw `status = 'queued'`, `/list?queued=1`) is a plain list filter. `hold` (`manual`, `deps`, `scheduled`: status `hold` with that reason) and `done_days` (done, last changed within N days) are what the board's On hold counts and its Done strip open. `board()` returns the cards of `needs`, `todo`, `prog` and `prob` only; On hold and Done come as counts (`hold_counts`, `done_count`). `done` on the board key and `Database.done()` the method are different things: the first is a dict key.

Task 1518 adds two fields, both handled in `_where` so list counts and drill-downs match: `due` (`overdue`: open and
`due_at < now()`; `7d`: open and due within 7 days; open = not done and not cancelled) and `scheduled` (bool: `status = 'hold'
AND hold_reason = 'scheduled'`). `_ROW_SELECT` also returns `start_after` and `due_at`. `date_counts(filters)` gives the
list's three date chips their counts (`/list?due=overdue`, `due=7d`, `scheduled=1`). Board card: a scheduled hold shows a
"starts Tue 10:00" note (Eastern; "starts Dec 30" beyond 6 days) and an open task with a due date a chip in the `r3` row
("due Fri", "overdue" in the problem colour; none on done or cancelled). List: the state pill reads "Starts Tue 10:00" and a
Due column follows the state (on phones it shares the assignee's row).

As built: `counts()` ignores `Filters.state` and its `done` is every done row (the board uses `board().done_count` for the 7-day figure). `Filters.state` takes a board key (`needs`, `todo`, `prog`, `hold`, `prob`, `done`) or a view state (`cancelled`); there is no `open` value, so the list's Open tab is the sum of the first five keys and is filtered by the list view itself. `task()["project"]` is the stored value (None when unset); board and list rows carry the view's `(none)`. Writes are never retried; `create()` raises `ValueError` on an unknown field.

Rules for `db.py`: every value reaches SQL as a bound parameter; sort keys come from a fixed whitelist; the schema is set once per connection with `SET search_path` built by `psycopg.sql.Identifier`.

## HTTP routes

All routes except `/login`, `/healthz` and `/static` depend on `deps.require_login`. Every POST depends on `deps.csrf_protect`.

| Method and path | Module | Returns |
|---|---|---|
| `GET /` | board | redirect to `/live`, the default page (task 2474); login and the logo land here |
| `GET /tasks`, `GET /tasks/{id}`, `GET /tasks/q/{note_id}` | tasks | Needs you: items waiting on the owner and open agent questions, plus the open item detail (or detail partial on `HX-Request`) |
| `GET /board` | board | page; query: `project, phase, assignee, kind, q` |
| `GET /board/columns` | board | partial with all columns (polled every 10 s) |
| `GET /list` | list | page; query: filters plus `state, sort, page` |
| `GET /task/{id}` | task | panel partial when the request has `HX-Request`, full page otherwise. Shows the top facts row (assignee, size, worker, cost, planned start, due) and folds the remaining fields under `N more details`. Shows Error/Result first below the facts, Expected time while open (absent when done or cancelled; pale under 20 similar tasks), visible Attachments, Brief (open while open, folded when done or cancelled), Comments (right after Result and Attachments when done, after Brief when open), Dependencies/Parent/Children/Scheduled jobs, and folded History; changes are made by comment, not here |
| `GET /projects` | projects | page |
| `GET /graph` | flow | 303 redirect to `/live` ("Tasks this week" removed in task 2776) |
| `GET /graph/now`, `GET /graph/now/live` | flow | page "<main agent> now"; the live block (polled every 60 s) |
| `GET /graph/inout` | flow | 303 redirect to `/live` |
| `GET /graph/lanes`, `GET /graph/lanes/live` | flow | 303 redirect to `/graph/now` |
| `GET /graph/clock`, `GET /graph/clock/live` | flow | page "<main agent> clock"; the live block (polled on each full minute: `clock.js` fires `clocktick`, task 1286); `?window=1h` = the last hour (task 1312) |
| `GET /graph/clock/wall`, `GET /graph/clock/wall/live` | flow | the clock as a full-screen wall view for a monitor (no app chrome, `?theme=dark\|light\|auto`, dark by default, `?window=1h` = the last hour); its live block (polled on each full minute, like the clock page) |
| `GET /live/wall` | live | Live flow as a full-screen view for a TV (no app chrome, `?theme=dark\|light\|auto`, dark by default): cards glide to their new box in about 1.5 s, lines join the main lane to the machines and finished work, and `wall.js` (the clock wall's) gives full screen, hidden pointer, burn-in shift and reload; linked from `/live` and back. Data: `/live/data`, `/live/version` (`docs/LIVE.md`) |
| `GET /wall` | walls | one address for a TV: redirects to the wall view whose turn it is (`VIEWS`, 5 minutes each: the clock wall, the Live flow wall; `?theme=` is kept), or to the pinned one. The view gets `?turns=1`, stays until its turn ends and goes back to `/wall`, only once `/healthz` answers (`wall.js`). A browser in full screen by the F key leaves it at each change; a TV browser is full screen by itself (task 2546) |
| `GET /wall/show`, `POST /wall/show`, `GET /wall/switch` | walls | what every screen on `/wall` shows: `turns`, `clock` or `live` (task 2553), kept in `entity_settings` (`wall_show`), written only by `wall_show_set` (migration 051). GET is JSON; a view opened through `/wall` asks it every 3 s and goes back to `/wall` when it changed. POST (form field `show`, CSRF) returns the control `wall_switch.html` that `/live` and `/graph/clock` show; the wall has its own three buttons (`wall_pick.html`), hidden with the pointer. If the database does not answer, a pinned wall stays where it is |
| `GET /scheduled` | scheduled | page "Scheduled": the next 14 days, then recurring jobs per host; `?removed=1` also lists removed jobs |
| `GET /scheduled/{id}` | scheduled | one scheduled job (404 for an unknown id) with its full prompt |
| `GET /login`, `POST /login`, `POST /logout` | auth | |
| `GET /healthz` | auth | `200 {"ok": true}` when the database answers, else `503` |
| `GET /api/summary` | summary | JSON for desktop clients (task 1746, E1): `{"needs_you": <int, the nav badge count>, "questions": [{"id", "task_id", "project", "first_line", "url"}] (open agent questions, newest first, max 20), "waiting": [{"id", "kind", "task_id", "project", "project_name", "title", "group", "holds_up", "url"}] (Needs you items from `tasks.needs_items`, same order, max 20), "build": <40-char sha or "unknown">, "server_time": <ISO 8601 UTC>}`; behind the login like every page |
|| `GET /api/usage` | usage_api | JSON for desktop clients (task 1798): `{ok: bool, read: string, allowances: array, today: object, subscriptions_month_usd: number, subscriptions_unknown: number, url: string}`; behind the login like every page |
| `GET /live/data` | live | JSON for the Live flow page: cards, strip counts, facts, hosts and a version string (`docs/LIVE.md`) |
| `GET /live/version` | live | `{"version": str}`; the page polls it and loads the data when it changed |

The only POSTs left are `/login`, `/logout` and the notes routes (see Phase 6).

### Read-only UI (task 973)

The owner's decision (2026-12-12): "all interactions should be through comments and notes". Removed from the UI and the server:

- task state actions (start, stop, hold, release, done, cancel, retry, reopen): the action bar and the "Mark done" dialog, `POST /task/{id}/action/{name}`, `GET /task/{id}/done-preview`; the whole `actions.py` module
- task edit: the panel's Edit button, `GET`/`POST /task/{id}/edit`, `POST /task/{id}/preview`
- dependency editing: the add/remove forms, `POST /task/{id}/deps`, `POST /task/{id}/deps/{dep}/remove`, and the picker search `GET /tasks/search`; the panel still lists Waits on / Blocks / Parent / Children as links
- new task: every "New task" button, `GET`/`POST /new`
- project edit: the Edit button on the project page, `GET`/`POST /project/{key}/edit`
- board drag and drop (SortableJS); cards still open the panel

These paths now answer `404` or `405` (`tests/test_read_only.py`). The SQL functions (`task_edit`, `task_done`, `project_edit`, ...) and their `db.py` / `notes_db.py` wrappers stay: agents use them. The former status rules for the UI's writes are in git history (`actions.py` before task 973).

## Templates and front end

- Every page template extends `base.html` and fills the blocks `title`, `head`, `content`. Partials for htmx live in the screen's folder and start with an underscore (`board/_columns.html`).
- htmx conventions: forms post with `hx-post`; the CSRF token is sent by `app.js` as the `X-CSRF-Token` header on every htmx request (read from `<meta name="csrf-token">` in `base.html`). The board refreshes itself every 10 s (it fires `task-changed` on `<body>` to catch up after a skipped poll); the list and project page still listen for `task-changed`, which no server route sends since task 973.
- User text (titles, briefs, results, event details) is always escaped by Jinja autoescape. The brief is rendered with `markdown-it-py` in its default safe mode (`html=False`); never mark user text `|safe`.
- No inline `<script>` blocks with task data. No `eval`, no `innerHTML` with task text.
- Theme (the owner's decision at design approval): three settings, **Auto, Dark, Light**, and Auto is the default. Auto follows the system setting through `prefers-color-scheme` and changes live when the system changes. Tokens are defined for dark and light; `<html>` carries `data-theme="dark"` or `data-theme="light"` only when the user picked one, and no attribute means Auto (the light tokens then apply inside `@media (prefers-color-scheme: light)`). The choice is stored in `localStorage` key `taskdesk-theme` (`auto`, `dark`, `light`) and applied by a small script file loaded in `<head>` before first paint, so the page never flashes the wrong theme. The control is a three-way switch (Auto / Dark / Light) inside the More menu in both the sidebar and the phone bottom bar; it replaces the single "Theme" button drawn in the mockups. The login page follows the same setting.
- The visual spec is the design archive (kept privately, not in this repository): `main.html` and the mockups. Sizes, spacing, colours and timings come from there.

## Phase 6: project page, notes and comments

The owner writes free-hand **notes** on a project and **comments** on a task. The main agent reads them (about 10 minutes after the newest one was written), turns them into task and project changes, and marks each one *ingested* with a one-line outcome. Ingested items move to a collapsed tray. One table holds both: a project note has `task_id` NULL, a task comment has `task_id` set.

### SQL 008 (the notes functions and tables, now part of `db/migrations/000_baseline.sql`; their rollback is in the site history)

Additive only, safe to re-run, same style as 005-007 (unqualified names, `LANGUAGE plpgsql SET search_path FROM CURRENT`, `SELECT ... FOR UPDATE` on the row being changed).

```sql
ALTER TABLE agent_projects
  ADD COLUMN IF NOT EXISTS description text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS updated_at  timestamptz NOT NULL DEFAULT now();

CREATE TABLE IF NOT EXISTS agent_project_events (
  id bigserial PRIMARY KEY,
  project text NOT NULL REFERENCES agent_projects(key),
  at timestamptz NOT NULL DEFAULT now(),
  actor text NOT NULL,
  kind text NOT NULL,           -- edited, note_added, note_edited, note_deleted, note_ingested, note_question, note_restored
  detail text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS agent_notes (
  id bigserial PRIMARY KEY,
  project text REFERENCES agent_projects(key),        -- set for project notes; copied from the task for comments (may be NULL)
  task_id bigint REFERENCES agent_tasks(id) ON DELETE CASCADE,
  body text NOT NULL CHECK (btrim(body) <> ''),
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),       -- bumped by note_edit; the quiet period counts from here
  state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','question','ingested')),
  question text,                                       -- the main agent's question when state = 'question'
  outcome text,                                        -- what the main agent did, set by note_ingest
  task_ids bigint[] NOT NULL DEFAULT '{}',             -- tasks created or changed by the ingestion
  ingested_at timestamptz,
  ingested_by text,
  CHECK (project IS NOT NULL OR task_id IS NOT NULL)
);
-- indexes: (project, state), (task_id, state)
```

Functions. Every change writes one event: on `agent_task_events` when the note belongs to a task (kinds `commented`, `comment_edited`, `comment_deleted`, `comment_ingested`, `comment_question`, `comment_restored`; detail = the first 200 characters of the body, or the outcome / question), otherwise on `agent_project_events` (kinds above). `note_add`, `note_edit` and `note_restore` also run `pg_notify('agent_notes', id::text)`.

```
project_edit(p_key text, p_actor text, p_changes jsonb, p_expected_updated_at timestamptz DEFAULT NULL) -> text
```
- Keys: `name, description, repo, status`. Returns `ok`, `not_found`, `stale`, `invalid:<key>` (unknown key, empty name, status outside active/paused/done). JSON null clears `repo`; for `description` it means empty.
- Event `edited`, detail `field: old -> new` per changed field; the description is shown as `description: changed` followed by the previous text (as `task_edit` does for the brief). No change: `ok`, no event. Sets `updated_at`.

```
note_add(p_actor text, p_body text, p_project text DEFAULT NULL, p_task_id bigint DEFAULT NULL) -> bigint
```
- Exactly one of `p_project` / `p_task_id`. For a task the row's `project` is copied from the task. Raises `check_violation` with message `invalid:body`, `invalid:target` (both or neither given), `invalid:project` or `invalid:task` (does not exist). Returns the new id.

```
note_edit(p_id bigint, p_actor text, p_body text) -> text      -- ok, not_found, not_author, not_open, invalid:body
note_delete(p_id bigint, p_actor text) -> text                  -- ok, not_found, not_author, not_open
```
- Only the author (`created_by = p_actor`) and only while `state` is `open` or `question`. Editing a `question` note is the answer: it goes back to `open` and keeps `question` so the main agent sees what it asked. Delete removes the row; the event keeps the body.

```
note_ingest(p_id bigint, p_actor text, p_outcome text, p_task_ids bigint[] DEFAULT '{}') -> text   -- ok, not_found, already, invalid:outcome
note_question(p_id bigint, p_actor text, p_question text) -> text                                -- ok, not_found, already, invalid:question
note_restore(p_id bigint, p_actor text) -> text                                                    -- ok, not_found, not_ingested
```
- `note_ingest`: `open`/`question` -> `ingested`, sets `outcome`, `task_ids`, `ingested_at`, `ingested_by`. `already` when it is ingested. `note_question`: `open` -> `question` (`already` when not open). `note_restore`: `ingested` -> `open`, keeps the old `outcome` and `task_ids` (the main agent sees what it did last time), bumps `updated_at`.

The notes grants (the grant block of the baseline): `GRANT SELECT` on `agent_notes` and `agent_project_events` to `taskdesk_app`; for the seven functions above `SECURITY DEFINER`, `REVOKE EXECUTE ... FROM PUBLIC`, `GRANT EXECUTE ... TO agents, taskdesk_app`. The site rollback (outside this repository) dropped the functions, the two tables and the two columns.

### Data layer (`taskdesk/notes_db.py`, task 6.3)

A separate module so `db.py` is not edited. It reuses the pool of the existing `Database` object.

```python
class NotesStore:
    def __init__(self, db: Database, actor: str): ...
    def project(self, key: str) -> dict | None           # agent_projects row incl. description, updated_at
    def project_edit(self, key: str, changes: dict, expected_updated_at: str | None) -> str
    def thread(self, *, project: str | None = None, task_id: int | None = None) -> dict
        # {"open": [...], "tray": [...]}: open = state open/question, oldest first; tray = ingested, newest
        # ingested first. Project threads hold only task_id IS NULL rows. Each note dict carries its columns
        # plus "tasks": [{id, title, state}] for task_ids (state from agent_task_dash; missing ids dropped).
    def note(self, note_id: int) -> dict | None
    def add(self, body: str, *, project: str | None = None, task_id: int | None = None) -> int   # ValueError("invalid:...")
    def edit(self, note_id: int, body: str) -> str
    def delete(self, note_id: int) -> str
    def restore(self, note_id: int) -> str
```
`deps.py` is not edited: views get the `Database` with `Depends(deps.get_db)` and wrap it as `NotesStore(db, settings.actor)` (settings as the existing views read them). `app.py` already lists `taskdesk.views.project` and `taskdesk.views.notes` in `ROUTER_MODULES`. Test fixture: `agent_notes, agent_project_events` are in the `TRUNCATE` in `tests/conftest.py`.

### Routes (phase 6)

| Method and path | Module | Returns |
|---|---|---|
| `GET /project/{key}` | project | page (404 page when unknown) |
| `GET /notes/project/{key}`, `GET /notes/task/{id}` | notes | thread partial |
| `POST /notes/project/{key}`, `POST /notes/task/{id}` | notes | field `body`; thread partial, `422` empty |
| `POST /note/{id}/edit`, `POST /note/{id}/delete`, `POST /note/{id}/restore` | notes | thread partial of the note's owner; `403` not_author, `409` not_open / not_ingested (the main agent got there first), `422` invalid |
| `POST /note/{id}/answer` | notes | field `body`; answers an agent question with `note_answer` (actor `settings.actor`); thread partial of the question's owner, `404` unknown note, `409` not an open question (already answered), `422` empty |

Successful note POSTs send `HX-Trigger: notes-changed`. All POSTs use `deps.csrf_protect`.

### Screens

- **Project page** (`views/project.py`, `templates/project/`, `static/css/project.css`, `tests/test_view_project.py`, task 6.5, updated in task 2801): header with name, status pill, repo link (no Edit since task 973); description rendered with the same markdown filter as briefs (empty: "No description"); phase progress (reuse `views.projects._card` by importing it, do not edit `projects.py`; when two or more phases are finished, fold them into `<details>`, and show `open_count` as the ring's `"open"` figure so it matches the Open tasks list); the project's tasks that are not done or cancelled, grouped by board column (with On hold showing the first 8 rows and folding the rest in `<details>`), each opening the task panel in `#panel` the way the board does; a link "Done tasks" to `/list?project=KEY&state=done`; the notes thread loaded with `hx-get="/notes/project/KEY" hx-trigger="load" hx-swap="innerHTML"`.
- **Notes thread** (`views/notes.py`, `templates/notes/`, `static/css/notes.css`, `static/js/notes.js`, `tests/test_view_notes.py`, task 6.4): a write box (textarea, button "Add note" / "Add comment", Ctrl+Enter submits) with the hint "the main agent reads new notes about 10 minutes after you stop writing"; the open items (author, time, body as plain text with line breaks kept; Edit and Delete on the owner's own; a `question` item shows the main agent's question highlighted with "Edit to answer"); then `<details class="tray">` closed by default, summary "Ingested (N)", each item with body, outcome, ingested by/at, chips for its tasks, and "Read again" (restore). Empty thread: the write box alone. Every element inside that has its own `hx-*` sets `hx-swap` explicitly (htmx inheritance, see the board/panel bug).
- **Links** (task 6.6, small edits to files owned by earlier tasks): the project card title on `/projects` links to `/project/KEY`; the project pill in the task panel links there; `task/_panel.html` gets a "Comments" section before History: `<section class="sec" id="comments-{{ task.id }}"><h4>Comments</h4><div hx-get="/notes/task/{{ task.id }}" hx-trigger="load" hx-swap="innerHTML"></div></section>`.

### Main-agent side (tasks 6.7 and 6.8)

- `agent-task notes [--project KEY] [--all]` lists open notes (id, project, task, state, age, first line); `agent-task note ID` prints one note with its project/task context; `agent-task note-ingest ID --outcome TEXT [--task N ...]`; `agent-task note-ask ID TEXT`; `agent-task note-add (--project KEY | --task N) TEXT`. Actor as for the other commands.
- Ingestion runs from a scheduled job on the main agent, gated by a no-cost monitor script. Tasks it creates are queued at once with label `from-note` and the brief line `From note N.`

## Agent questions (tasks 974 and 975, epic 972)

The owner (2026-12-12): "If there are questions back to me, it should be a question back to me in the task or in the project, depending on the context." An agent asks in the task's comments or the project's notes, the owner answers there, and every open question also shows in Needs you.

### SQL 014 (agent questions, now part of `db/migrations/000_baseline.sql` with its grants)

- `agent_notes` gains `kind text NOT NULL DEFAULT 'note'` (`note` | `ask`) and `reply_to bigint REFERENCES agent_notes(id)`.
- An **agent question** is a row with `kind = 'ask'`, `state = 'question'`, `created_by` = the asking agent, `body` = `question` = the question; on a task (`task_id` set, `project` copied from the task) or on a project (`task_id` NULL). Agents create it with `note_ask_new(p_actor, p_question, p_project DEFAULT NULL, p_task_id DEFAULT NULL) -> bigint` (Task Desk never asks).
- `note_answer(p_id, p_actor, p_body) -> bigint`: adds the answer as a new **open** note by `p_actor` (`reply_to` = the question, `question` copied), so the normal ingest job reads it; marks the question `ingested` with outcome `Answered in N<id>`. Raises `check_violation` `invalid:body` / `not_question`, `no_data_found` `not_found`.
- The old flow still works: the main agent can put one of the owner's own notes in state `question` (`note_question`), and the owner edits the note to answer.
- Tests load it with the other SQL files of `db/ORDER` (`tests/conftest.py`).

### Data layer

- `NotesStore.thread()` rows also carry `asker` (who asked the question an answer replies to) and `answer_id, answer_body, answer_by, answer_at` (the first note whose `reply_to` is this row). Open agent questions come first in `open`.
- `NotesStore.answer(note_id, body) -> int` (raises `ValueError("invalid:body" | "not_question" | "not_found")`); `NotesStore.open_questions(project) -> int` counts the open questions on the project itself.
- `Database.questions(project=None) -> list[dict]`: open agent questions, oldest first, with `project_name` and `task_title`; `project` filters task questions too (a task question belongs to its task's project). `Database.needs_count() -> int`: tasks in `needs owner` plus open agent questions, unfiltered.

### Screens

- **Thread**: an open agent question is shown at the top as an amber "<agent> asks" block with an answer box (`POST /note/{id}/answer`, swaps the thread like the other note forms; refusals are toasts, a `409` reloads the thread). It has no Edit or Delete. The owner's answer then shows as his own open note headed "Answer to <agent>" with the question; it can be edited but not deleted (deleting would leave the closed question without its answer). In the Ingested tray the question shows "<agent> asked", the question, and "Your answer" with the answer text; it has no "Read again" (restoring would turn the question into an open note). The answer note reaches the tray through normal ingest, still headed "Answer to <agent>".
- **Needs you rule**: the column holds the tasks in state `needs owner` **plus** every open agent question, and its count is the sum. Question cards come first (oldest first), then the task cards (still capped at 50). Question cards follow the board's **project** filter only (phase, assignee, kind and search describe tasks). A task question card opens that task's panel like a task card; a project question card links to `/project/{key}#notes`. The phone opens on Needs you when it has a task or a question.
- **Nav badge**: the Tasks item in the sidebar and in the phone bottom nav shows `needs_count` (from `ui.page_context`, one query per page), hidden at 0, with the accessible name "Tasks, N need you" (or "1 need you"). It is computed on page load; htmx swaps do not update it.
- **Project page**: the notes section has `id="notes"`; the Notes heading shows "N questions for you" (open questions on the project itself, not its tasks). Each project thread render sends the count again out of band (`#pnotes-qn`), so answering updates it.

## Attachments API (task 991, `docs/ATTACHMENTS_PLAN.md`)

`taskdesk/attachments.py` (allowlist, signatures, caps, store, tokens) and `taskdesk/views/attachments.py`.

| Route | Auth | Notes |
|---|---|---|
| `POST /api/tasks/{id}/attachments` | `Authorization: Bearer <agent token>` only | multipart `file`, `title`, `review` (default true). Cookies and the open-LAN session are ignored; no CSRF. `401` bad/missing token, `404` unknown task, `413` over a cap, `415` wrong type or signature, `400` malformed. `201` with `{"id", "sha256", "size", "name"}`; the row is written by `task_attach` with the host name as actor |
| `GET /attachment/{id}`, `GET /attachment/{id}/{name}` | `deps.require_login` | A different `name` redirects (307) to the canonical URL; `?download=1` forces `attachment`. Range requests answer `206`. A row whose file is not on disk answers `404 file not on this host` |
| `GET /attachment/{id}/view` (task 993) | `deps.require_login` | HTML fragment for the panel's text viewers, text group only (`.md .txt .log .csv .json .yaml .yml`, 2 MB cap). Markdown goes through the wiki renderer (`wiki.view_markdown`, `html=False`): relative links and images resolve to the same task's live file attachments by file name, remote images become links (nothing loads from outside), `javascript:`/`data:` links are dropped. Other text is escaped into a `<pre>`, first 2,000 lines, with a download link for the rest. The panel opens the task's first markdown file on load; the others load on first expand. Registered before `/attachment/{id}/{name}`, so a file literally named `view` is served only at `/attachment/{id}` |

- **Types:** extension in the allowlist **and** matching first bytes; text must be UTF-8 without NUL. HTML, SVG, JS, XML, executables and ELF/Mach-O/PE/ZIP content are refused (`415`). Caps: text 2 MB, image 15 MB, audio 50 MB, video/PDF 200 MB, 500 MB per task, 20 GB for the store (`413`). The request body is parsed as a stream and stops at the cap; only the file part is written to disk.
- **Store:** `TASKDESK_ATTACH_DIR/<sha[:2]>/<sha256>` (files 600, dirs 700), written to `.tmp-*` first. The same bytes are stored once. Disk paths come only from a validated `^[0-9a-f]{64}$` sha (`attachments.path_for`, resolve + `relative_to`); names are metadata.
- **Tokens:** `uv run python scripts/agent_token.py <host>` (one of the registry's upload hosts) prints a token once and keeps only its SHA-256 in `TASKDESK_CONFIG_DIR/agent_tokens.json` (mode 600); running it again rotates that host's token. Compared in constant time.
- **File headers:** `X-Content-Type-Options: nosniff`, `Content-Type` from the allowlist (never the upload), `Cache-Control: private, max-age=3600`, the sandbox CSP, `Content-Disposition: inline` only for images, audio, video and PDF.
- Built on this API: the panel (992), media players (994), text viewers (993), the CLI (995) and the badge (996).
- **Badge (task 996):** board cards, list rows (in the title cell) and the task panel header show the `paperclip` icon with the count of live attachments (`agent_task_dash.attachments`, removed rows excluded) when it is above 0. It is amber (`--needs`, class `clip review`) while `attachments_review` is above 0. Title and `aria-label` read like "3 attachments, 1 for review". One macro, `clip_badge` in `components/macros.html`; `db._ROW_SELECT` and `Database.task` select the two counts.
- **Ingest rule (the `agent-task note-ingest` command):** after a note is ingested ok, if it is the owner's comment on a task, each live attachment of that task with `review` set and `added_at <=` the note's `created_at` is cleared with `task_attach_reviewed` and printed as `A<id> reviewed`. Attachments added after the comment keep their flag; notes by others or without a task change nothing. Task Desk itself never clears the flag.

### App-wide CSP and the weekly prune (task 997)

- **CSP:** `taskdesk/csp.py`, a pure ASGI middleware (it wraps `send`; no `BaseHTTPMiddleware`, so streaming and Range responses are untouched), added last in `create_app` so redirects, 401s and 404s get it too. Policy: `default-src 'self'; img-src 'self'; media-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; style-src 'self' 'unsafe-inline'`. A response that already has a `Content-Security-Policy` keeps it (the attachment file routes send the stricter sandbox policy; the wiki SVG route its own). Scripts need no `unsafe-inline` and no `unsafe-eval`: templates have no inline `<script>`, `on*=` attribute, `hx-on`, `javascript:` URL, `hx-vals='js:...'` or `[..]` trigger filter (`tests/test_csp.py` checks this statically, `static/vendor` excluded), and `app.js` / `wall.js` set `htmx.config.allowEval = false`. Keep it that way: new behaviour goes in `static/js/*.js`.
- **Prune:** `deploy/taskdesk-attach-prune.timer` (Mondays 05:30, `Persistent=true`, up to 10 minutes random delay) starts `taskdesk-attach-prune.service` (oneshot, same working directory and `TASKDESK_DSN` as the web service), which runs `scripts/attach_prune.py [--dry-run]`: `task_attach_prune('taskdesk-prune', 180)` (`task_attach_prune`, in the baseline: file rows of tasks done/cancelled over 180 days get `removed_at`), then deletes store files that no live row refers to (regular files `<2 hex>/<64 hex>` only, symlinks never followed, nothing modified in the last hour; a re-upload of stored bytes refreshes the mtime) and `.tmp-*` files older than 24 hours, and prints one line `attach-prune: store <used> of 20 GB (<pct>%), <n> files, <n> rows pruned, <n> files deleted (<size>), <n> temp files deleted`. A weekly log review can read that line from the service journal. `deploy/install.sh` installs and enables the timer for the live unit only (not for a staging or fallback copy). `--dry-run` runs the SQL call in a rolled-back transaction and deletes nothing.

## Security notes

- Plain HTTP, one password. Session cookie: signed, `HttpOnly`, `SameSite=Lax`, 30 days. Five wrong passwords lock login for five minutes.
- No secrets in the repo. The database password is read by libpq from `~/.pgpass`; the UI password hash and the session secret are in `TASKDESK_CONFIG_DIR`.
- No contact details, tracking, or external URLs other than the Grafana link from settings and `github_ref`/`result_url` values stored on tasks (rendered as links only when they start with `https://` or `http://`).

- **Scheduled-job prompts are shown in full** on `GET /scheduled/{id}` (decision, epic 1510). With open LAN mode on, Task Desk needs no login on the home network, so anyone on the network can read them. The collector replaces secret-like values with `[redacted]`, but prompts must still never contain secrets. Safer options if that changes: show prompts only to logged-in sessions, or only their first line. Prompts are rendered escaped inside a `<pre>`.

### Main-agent flow views (`taskdesk/views/flow.py`, `flow.py`, `flow_db.py`, tasks 1026-1034)

Two views in the Live / Graph tab alongside **Live flow** (`GET /live`): **<main agent> now** (`GET /graph/now`, the Heartbeat rail, task 1030) and
**<main agent> clock** (`GET /graph/clock`, task 1034). A segmented switcher in the top bar (`graph/_views.html`,
styles in `graph.css`) links the three views: Live flow | <main agent> now | <main agent> clock.
Older views — <main agent> lanes, <main agent> week (task 2684), and Tasks this week (task 2776) — were dropped;
their addresses redirect (see the route table above). The list's
`week`/`origin` filters and comma-separated `project` remain in `db._where` for `/list` drill-downs.

- **Data.** Both read only `agent_flow_events` and `agent_flow_items` (in `db/migrations/000_baseline.sql`;
  `taskdesk_app` has SELECT through the baseline's grants) plus the collector heartbeat in `agent_heartbeats`.
  The rows are written every minute by the flow collector on the main agent (a separate component, not in this repository). It reads the main agent's session store, its scheduled runs and the task database, and stores no chat text or shell
  commands, because the app may be open to the home network. Task Desk never writes these tables.
- **Geometry** is pure (`taskdesk/flow.py`: `rail()`, `lane_bars()`, `clock()`, tested in
  `tests/test_flow_layout.py`). Reads are in `flow_db.FlowStore` (`events`, `items`, `overlapping`,
  `collector`, `strip`, `script_runs`). Lane colours are token classes in `static/css/flow.css`: `l-you` (`--pc-1`,
  the owner: messages, Task Desk, asks to the owner), `l-peer` (`--pc-4`), `l-cli` (`--pc-5`), `l-cc` (`--pc-6`), `l-qwen`
  (`--pc-3`), `l-sub` (`--pc-0`), `l-sched` (`--hold`). The clock wall has its own copy of these and of the dial's rules in
  `static/css/wall_clock.css`: a change to the dial in `flow.css` reaches `/graph/clock` only.
- **<main agent> now** covers the last 24 hours plus half an hour of room right of now (local time, `TASKDESK_TZ`,
  default `America/New_York`). Arrivals (desktop, terminal, chat, Task Desk, peer agents) are dots above
  the main agent's line. Scheduled runs are ticks on the line (tall = agent runs, short = no-model scripts), and the line
  itself is an ECG with one blip per busy 10-minute bin. Each hand-off is an arc below the line, from out to back;
  deeper means longer away. Hand-offs still out are dashed and end at the now line, oldest deepest. Items still out
  from before the window are counted per lane in the legend, not drawn. Task arcs link to `/task/{id}`. Above the
  chart, a strip shows In progress / Problem / Needs you, counted from `agent_task_dash` and linked to the list's
  state tabs, plus the CLI runs and subagents still out. The block (`graph/_now_live.html`, `#flow-now`) reloads
  itself every 60 s with `hx-get="/graph/now/live"`. That fragment is rendered without the `anim` class, so the
  arcs do not redraw on every refresh. The card header shows the collector's freshness and turns red after
  5 minutes without a heartbeat ("the view is not live").
- **Picking a task on <main agent> now** (task 1251; the owner found items hard to click). A day holds 100+ arcs of 1.6 px,
  most of them in a few busy hours, so `static/js/flowpick.js` picks for the pointer: anywhere in the arc band, the
  task arc nearest the pointer (within 28 px) is redrawn on top in its own colour with a soft glow (`.fpick-hi`; a
  ring marks arcs too small to see), and a click opens that task (Cmd/Ctrl/Shift or middle click: new tab). Touch:
  the first tap picks, a second tap on the same arc opens it. Tabbing onto an arc picks it too.
- **How the pick looks** (task 1255, the owner's pick of three recorded options; the first
  version's 20 % dimming, white halo and pointer-following card distorted the UI). The other arcs only step back (opacity
  `--pick-dim`: .42 light, .28 dark); no halo; a pick lingers 180 ms so crossing the gap between two arcs never
  blinks; a click opens the arc that is lit whenever the pointer is within its reach. The task shows in a small
  tooltip (`[data-pick-card]`: #id, lane, out → back, title) that rides above the main agent's line at the pointer's x, so
  it never covers the arcs or the time axis. Under the chart, the task list (`flow.task_handoffs`: one row per task,
  its latest hand-off in the window, newest first, 8 rows then "Show all") opens the task from a row; hovering a row
  lights its arc (no tooltip). The list shows on phones too (title on two lines under id, time and state).
- **Picking, mechanics.** The arcs are sampled from their `d` (absolute M, C and L only; anything else falls back to
  `getPointAtLength`), well under a millisecond for a day of arcs. The 60 s refresh is cancelled in
  `htmx:beforeRequest` while the pointer, a pinned pick or keyboard focus is on the card (at most 3 polls in a row),
  and runs as soon as they leave, so nothing changes under the pointer; an open "Show all" stays open across
  refreshes. Arcs without a task (CLI runs, subagents) have `pointer-events: none`; task arcs have a 12-unit
  transparent hit stroke (`.farc-hit`) for browsers without JS. Task Desk comment dots (`task_id` set) link to their
  task; their 11-unit hit circle is `.fin .fin-hit` (a plain `.fin-hit` lost to `.fin circle` and drew blue blobs).
  `FlowStore.items` joins `agent_tasks` for the title.
- **Hand-off filter of the list.** `/list?handoff=<lane>&week=7` lists the tasks handed to a lane in the last 7 days.
  `Filters.handoff` is handled in `db._where` with `db.HANDOFF_TASKS`; when set it replaces the generic week rule. The
  list shows it as the chip "Handed to beta in the last 7 days ×". No page links to it any more; old links keep working.
- Phones (below 720 px) get bars instead of the SVGs: today's lanes on "<main agent> now", your inputs per hour on
  "<main agent> clock" (its Rhythm stats stay).
- **<main agent> clock** (`GET /graph/clock`, task 1034) puts the last 24 hours on a 24-hour dial, 00:00 at the top,
  the hand at now. The window starts 24 hours ago at the hand's own angle, so nothing is drawn past it; marks fade
  with age (`flow._fade`), and "← 24 h ago" marks the seam. Outer rings: your inputs (all surfaces) and peer
  messages; rim ticks: scheduled agent runs; hours with no input from you are hatched, by **local** hour
  (`TASKDESK_TZ`), so an hour with a message is never hatched. Inside: one track per destination that had work
  (no empty tracks), bands out → back (darker where they overlap), a thin line with an outline to the hand for
  work still out, and a dotted ring in the gap inside the track for work still out from before the window. The
  dial carries no track names and no time line (task 1304, the owner's request for a cleaner dial): a track's name is its hover title,
  and the side panel has the key and "Rhythm" (first message today, busiest hour, quiet hours, longest loop still
  open). The centre shows the main agent's label, the in / out counts and the scheduled runs.
  **The hand breathes** (task 1099, the owner's pick "C" of three mockups in the design archive; long
  minute/second hands were turned down because on a 24-hour face they point at hour labels that mean something
  else and sweep over the data): a ring just inside the centre disc fills over the refresh period since the block
  was rendered, so it closes when the poll swaps in new data, flashes once, and stays full while an update is
  overdue; the hand tip pings once a second. (The centre's ticking "now HH:MM:SS" went with task 1304; the wall
  view's big time ticks in the server's zone, `data-utc-offset`, so a browser in another zone still matches the
  dial.) All of it is `static/js/clock.js`
  (no inline script; elements are looked up every animation frame, so the 60 s swap needs no rebinding); with
  reduced motion there is no ping and no flash.
- **Wall view** (`GET /graph/clock/wall`, task 1114, the owner's layout B of two mockups in the design archive):
  the same dial (`graph/_clock_dial.html`, shared with `/graph/clock`) alone on a monitor, as large as the screen's
  height, with the stats in the corners: name and date, a big ticking time, in / handed out / back / still out (the
  clock page's header numbers), scheduled runs / quiet hours / busiest hour / collector freshness (red when stale).
  It is its own page without `base.html`: no sidebar, no theme switch (a kiosk browser has no saved theme, so dark
  unless `?theme=light|auto`), sizes in `vh` so 1080p and 4K look alike, and the big time shrinks to the width
  beside the dial (`--wc-w`). `static/js/wall.js`: full-screen button (under the date) and the F key; the pointer and
  the button hide after 3 s without input; every 5 minutes the page moves a few pixels against burn-in; every 6 hours
  it reloads to pick up deploys, only after `/healthz` answers (retries each minute). The Live flow wall
  (`/live/wall`, task 2497) loads the same `wall.js` unchanged, so a change there affects both walls and must stay
  readable to old TV browsers. The ticking time and date come
  from `clock.js`. Linked from the clock card header ("Wall view ↗", not on phones).
- **1 h / 24 h** (task 1312, the owner's pick of the concept in the design archive): the clock and the wall
  show the last 24 hours by default, a plain URL, or the last hour with `?window=1h` (`flow.clock(window=...)`,
  `flow.CLOCK_WINDOWS`; any other value shows the default). The 1-hour face is the same dial at 6° a minute:
  minutes 00-55, a tick each minute (longer every five), the hand a minute hand that steps with the refresh,
  "← 1 h ago" at the seam, marks fading over the hour. Scheduled runs are diamonds there, because evenly spaced
  radial ticks on a minute face read as a second scale; there are no hatched hours. Each lane keeps the radius the
  24-hour face gives it (lanes with work in the last 24 hours), and a lane idle this hour leaves its radius empty,
  so the dial never re-stacks and the centre keeps its size; the view therefore always reads the last 24 hours of
  rows, which also feeds "first message from you today". The switch (`.gwin`, 24 h | 1 h) sits left of the view
  switcher, so the switcher keeps its place; on the wall it sits beside
  the full-screen button (`.wwin`) and hides with it, keeping `?theme`. The live block's `hx-get`, the "Wall view ↗"
  link and the wall's poll carry the window. Header, key, Rhythm (last message from you instead of busiest hour and
  quiet hours), the wall's corners (older still out, last from you) and the phone bars (per five minutes) follow
  it. The seam label's anchor (`flow._seam_anchor`): outward on the sides, clockwise away from the hand near the
  top and the bottom; the earlier rule (outward everywhere) laid it across the hand with the hand at 120°-180° and
  308°-360° (08:00-12:00 and 20:30-24:00 on the 24-hour face). `test_clock_seam_label_never_crosses_the_hand`
  checks every degree on both faces at the page and wall font sizes. Scheduled runs on both faces count only runs
  where an agent ran: the collector skips the scheduler ticks a job's monitor suppressed (task 1310).
- **Runs without a known end.** The collector closes a CLI run that never sent a completion notice: "ended" when
  it saw the process die (accurate to a minute), "lost" when the run was already dead the first time it was
  checked. A "lost" run is drawn as a minimal mark with "end not recorded" in its tooltip.


## Scheduled page (epic 1510, task 1517)

Read-only view of `docs/SCHEDULED.md`: GET pages only, no forms. `scheduled_db.py` holds the queries (planned starts =
`hold`/`scheduled` rows with `start_after`; open tasks with `due_at`; `agent_schedules`; `agent_schedule_hosts`); the
view builds the page in Eastern time (`views/flow.local_tz()`).

- **Next 14 days**, grouped Overdue / Today / Tomorrow / dates: planned starts, due dates of open tasks (past ones in
  Overdue), one-shot jobs with a next run in the window, and recurring jobs whose `next_run_at - last_run_at` is at
  least 20 hours. Jobs that run every few minutes appear only in the table. Paused jobs stay out of the timeline.
- **Recurring**: one table per host; "as of HH:MM" in the heading and a "no answer since" line at the top when the last
  read of that host and source failed. Removed jobs are hidden unless `?removed=1`.
- **Job page** `/scheduled/{id}`: all fields, linked tasks, the full prompt.
- **Task panel**: planned start and due date in the facts ("overdue" when past and open) and a "Scheduled jobs" block
  for jobs whose `task_ids` contain the task.

## Calendar (epic 1559)

Contract, data sources, endpoint shape and file owners: `docs/CALENDAR.md`; mockups in the design archive (kept privately, not in this repository).

### Month view, `/api/calendar`, nav item (task 1564)

- Files: `taskdesk/calendar_db.py` (`CalendarStore`: the three SQL 026 functions, enabled jobs from `agent_schedules`, running/queued counts),
  `taskdesk/views/calendar.py`, `templates/calendar/month.html`, `static/css/calendar.css`, `tests/test_calendar.py`; the one line in
  `ROUTER_MODULES`, the "Calendar" nav item (between Usage and Tasks, sidebar and phone nav) and the `calendar` icon.
- Routes (GET only): `/calendar` (current month), `/calendar/month/{YYYY-MM}`, `/api/calendar?from=&to=&granularity=day|hour&lane=`.
  `views/calendar.build()` is the one code path: the page and the API both call it. The API rejects ranges over 100 days (8 for `hour`).
- Filters are query parameters on plain links: `show=` (comma list of `done,running,plan,due,notable,every,quota`; absent = all but `every`,
  `none` = all off) and `lane=` (one assignee; absent = all). Week and Day are enabled since tasks 1565 and 1566.
- Drill-down: `Filters.done_on` (db.py `_where`: latest `done` event on that Eastern day and status `done`, the rule of `calendar_done_daily`)
  and `/list?done_on=YYYY-MM-DD` with a removable chip; a day's count links to it, each lane segment adds `assignee=`.

### Week and Day timeline (tasks 1565, 1566)

- Routes (GET only): `/calendar/week/{date}` (any date -> its Sunday; weeks run Sunday to Saturday), `/calendar/day/{date}`; same `show=` and `lane=` as the month.
  Day for today is now-12 h .. now+24 h, any other date 00:00-24:00 Eastern.
- `views/calendar.timeline_context()` builds everything `templates/calendar/_timeline.html` draws (shared by both views, page
  `timeline.html`, switcher/filters in `_head.html`): percentages computed on the server, greedy `_pack()` into tracks (week 7 x 7 px,
  day 6 x 17 px, overflow shown as "+N stacked"), markers with flipped labels near the right edge, job rows (`high` band, hourly/daily ticks,
  weekly/one-off chips), the Subscriptions row, the now pill below the grid. No JS. Calendar CSS classes are prefixed `tl-`, `cstats`, `cal-`.
- Week adds five summary cards; Day adds the "Coming up" agenda (`agenda_context`, next 8 days from the same events list).

### Phone layout, contrast, walk (task 1567)

- Phone (< 720 px) month: the Today strip, the next seven days as cards, then the month as a grid of day numbers (task 2719); the
  "Jobs: every run" line is in the cell's flow. Week/day: the timeline scrolls in `.tl-scroll` with sticky
  lane names, the page never scrolls sideways (360 and 390 px), the agenda sits below the timeline.
- Contrast: `scripts/calendar_contrast.py` computes every calendar text token on its surface from `tokens.css`, both themes; the test asserts
  >= 4.5:1 and the table is in `docs/CALENDAR.md`. Text uses `--pc-N`, fills use `--pcs-N`.
- Walk: `tests/e2e/walk.py` step 11 (Calendar): month, week and day at 1440 and 390 px load without JS errors, the switcher's box is identical on
  the three views, no horizontal overflow on phone (360/390, month, week, day, month with every run), timeline scrolls inside its box with sticky
  lane names, agenda below on phone, strip, cards and grid in order and today marked on the phone month, the job line in flow on desktop, and a past day's count
  = the `/list` total it links to. `REVIEW_SCHEMA` / `WALK_SCHEMA` select another scratch schema than `taskdesk_review`.

## Finance (epic 1584, contract `docs/FINANCE.md`)

- **What it is:** a Finance section (in the More menu) with three views — Spend, Planned and Efficiency — over the
  projects and the ways of working. Usage (`/finance/usage`) has its own item in the navigation and no switcher.
  It is read-only, except for the comments on task #1584, which the Planned page embeds.
- **Routes:** `GET /finance` (Spend), `GET /finance/planned`, `GET /finance/usage` and
  `GET /finance/efficiency` (`?kind=reviews` for review tasks); `/finance/risk` and `/finance/paths` answer 303 to
  Planned with the same query. The projects dropdown sends
  `?project=KEY` once per chosen project (a comma-joined value works too); none or all chosen means every project.
  The Planned page loads the epic task's notes (`/notes/task/<epic id>`).
- **Files:** `taskdesk/finance.py` (pure math, tasks 1589-1590); `taskdesk/fin_db.py` and `taskdesk/quota.py`
  (reads from agent_db and Prometheus, task 1591); `taskdesk/views/finance.py` (routes, page and header, task 1592);
  `taskdesk/finance_view.py` (shared view layer) and `finance_spend.py` (task 1593); `finance_planned.py` (the Planned page,
  task 2797); `finance_risk.py` (the quota forecast); `finance_paths.py` (the suggestions) and
  `finance_apply.py` (task 1595); `taskdesk/templates/finance/`,
  `taskdesk/static/css/finance*.css` and `taskdesk/static/js/finance.js`.
- **Efficiency (task 2507):** `taskdesk/finance_efficiency.py` over the views `worker_efficiency` and `time_results`
  (migration 050); its list filters `efficiency`, `accepted`, `predicted` and `pred_part` are in `db._where`. Rules:
  `docs/FINANCE.md` "Efficiency view".
- **Data:** SQL 027 (finance, in `db/migrations/000_baseline.sql`): the view `fin_task_facts` and the tables `fin_ledger` and
  `fin_ledger_events`. Prometheus readings for the Claude Max quota and GPU power (electricity). A 60 s cache, and the
  fixed seed 1584 for the simulations.
- **Drill-downs:** every count links to `/list` through `Filters` fields in `db._where`: lane, likely, size,
  costed, routable, done_month, timed, has_cost, done_after, done_before and `project=none` (task 1621), next to the
  existing `state`, `kind` and `done_on`. Counts that no field can express are plain text (FINANCE.md lists them).
- **Suggestions:** The owner comments `apply N` on the Finance epic task (`finance_epic` setting). The main agent's notes-ingest job then runs
  `python -m taskdesk.finance_apply N [value] --apply` from its deployed copy,
  after a dry run without `--apply`. Exit codes: 0 ok, 1 a change refused by the database, 2 unknown suggestion or
  bad value, 3 nothing to apply. With `--apply` it posts its summary as a note on #1584.
- **Tests:** the `tests/test_*finance*.py` files, `tests/test_fin_db.py` and `tests/test_quota.py`, and section 12 of
  the browser walk (`tests/e2e/walk.py`, task 1596).

Details, definitions and the as-built notes per view: `docs/FINANCE.md`.
