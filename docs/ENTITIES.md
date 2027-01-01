# Entity registry: design (task 1654)

Task Desk names people, agents, hosts, lanes and worker labels in code: Python constants, template text, CSS
comments, SQL functions and views, grant files and tests. This document moves those names into the database (an
**entity registry** in the same Postgres database as the tasks). Task Desk loads it at start-up. The schema ships
with Task Desk as a baseline that a first-time setup can apply. This is a design only; the implementation rows are
in section i.

Wording used here and in every public doc (section i, docs row):
- **the owner** is the person the board works for (lower case, a role, never a name). In examples the owner has
  the key `owner` and the display name "Alex".
- **the main agent** is the agent host that receives the owner's messages and hands out work (example key `alpha`).
  Its interactive lane, a separate assignee, has the example key `alpha-main`.
- **peer agents** are the other agent hosts (examples `beta`, `gamma`, `delta`). A **dispatcher** is a host whose
  dispatcher claims queued rows for its key. **Hosts** that only run schedules or hold resources (example `omega`)
  are agents of kind `host`.
- A site's real names live only in its private site layer (a "site seed" and a "site db" directory).

---

## a. Inventory summary

`git grep -n -i -w` for the owner's name and the agent/host names, over the tree at 8a931a9 with the design kit
left out (it moved to the private design archive under #1650/#1658). 900 lines match; 914 match without `-w`. The extra 14 are a
file name in `db/ORDER`, repository URLs in a seed, a PR URL in a doc, and four test function names. The `-w`
gate does not see them, but the private denylist (#1652) must.

| Area | Lines | Files | What they are |
|---|---|---|---|
| App Python (`taskdesk/`, `scripts/`) | 91 | 20 | lane tables (flow, calendar, finance), upload hosts, login user, actor and dispatcher defaults, the owner dashboard state, Graph titles, docstrings and comments |
| Templates | 61 | 19 | Graph view titles and the core label, notes ("Answer to ..."), login footer, finance explanations, the style guide samples |
| JS | 9 | 4 | comments only |
| CSS | 10 | 5 | comments only (the colours are slot tokens, not names) |
| SQL migrations, logic | 14 | 6 | the live objects: the dashboard view state (3 copies, the last one is live), `worker_group()`, `fin_lane()`, `fin_lane_from_text()`, `fin_task_facts` (2 places), the flow-lane CHECK constraint |
| SQL migrations, one-off data | 51 | 1 | the worker-label backfill (not in `db/ORDER`, never applied by `apply.py`) |
| SQL migrations, comments | 32 | 10 | file headers and `COMMENT ON` text |
| SQL migrations, grant files | 19 | 3 | grants to per-host login roles (`*_role_*` files) |
| SQL bootstrap, rollback, seeds, drift report | 28 | 5 | the role script's role list, one rollback copy of the view, the projects and resources seeds, the drift report |
| Deploy | 5 | 3 | peers file, the forced-command comment, smoke checks on page titles |
| Docs and README | 130 | 7 | prose |
| Tests | 450 | 45 | fixture assignees and workers, expected labels, e2e walks |

In the live database catalog, 3 functions, 2 views, 1 CHECK constraint and 2 object comments hold names. Grants go
to 5 per-host login roles, and the main agent's role owns 8 tables (section d). Nothing else in the catalog has a
name: column defaults, triggers and other function bodies are clean.

The full file:line list and the live values are in the private site notes, not in this repository.

---

## b. The registry

### Existing tables that already hold a list

| Table | Holds | Decision |
|---|---|---|
| `resources` | lockable things per host (`kind:host` keys, `host` column) | **Reuse as is.** `host` values are `entity_agents` keys. No FK: the lease functions and their callers stay as they are. The rows move from the old resources seed to the site seed; the example seed has two demo rows. |
| `agent_projects` | the project list | **Reuse as is.** The real rows go to the site seed; the example seed has three demo projects. |
| `fin_ledger` (+ `fin_ledger_events`) | the cash ledger | **Reuse as is.** Data only; nothing in its schema names anyone. |
| `agent_schedules`, `agent_schedule_hosts` | scheduled jobs and the hosts the collector polls | **Reuse as is.** `host` values are `entity_agents` keys (kind `agent` or `host`, `schedule_host = true`). The collector stays the only writer. |
| `agent_heartbeats` | `(agent, component)` liveness | **Reuse as is.** `agent` values are `entity_agents` keys. The app finds the flow collector's row through the main agent's key, not a literal. |
| `chat_messages` (`sender`, `receiver`) | the agents that message each other | **Reuse as is, no FK.** The agent keys equal the live receivers. Stray senders/receivers from old tests and system messages stay unregistered; nothing joins on them. |
| `agents` (legacy: `agent_id`, `name`, `skills`, `status`) | 3 old rows, no reader in Task Desk or the agent tools | **Leave it** (still created by the baseline; a site may drop it later). Not reused: its `NOT NULL skills` and its status values mean something else, it lacks most hosts, and its name collides with the `agents` group role. |
| `agent_tasks.assignee`, `agent_tasks.worker`, `agent_flow_events.lane` | the values the registry describes | **Unchanged.** Registry keys are these exact strings, so no existing row changes. No FK from `agent_tasks` (the CLI writes free values, and non-agent assignees such as a gate exist). The flow-lane CHECK becomes an FK (section c). |

### New tables (DDL sketch)

All new tables have the prefix `entity_`. They are small (tens of rows) and read by every reader role. Only the
owner role of the schema writes them, through the site seed or by hand. The app never writes them: its database
role is read-only.

```sql
-- Settings: one value per key. Unknown keys are ignored by the app.
CREATE TABLE entity_settings (
  key   text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]*$'),
  value text NOT NULL,
  note  text NOT NULL DEFAULT ''
);
-- keys used: login_user (the web login name), site_label (login page footer), finance_epic (task id where
-- "apply N" comments land), quota_host (Prometheus host label to prefer). Example values: login_user = owner,
-- site_label = 'demo · home network', finance_epic = 0 (= no epic; the Planned page then hides the note box).

-- People: the owner and anyone else the UI names.
CREATE TABLE entity_people (
  key     text PRIMARY KEY,                -- = agent_tasks.assignee / actor for that person
  display text NOT NULL,                   -- shown in prose: "Alex decides the plan"
  role    text NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'member'))
);
CREATE UNIQUE INDEX entity_people_one_owner ON entity_people ((true)) WHERE role = 'owner';

-- Agents and hosts: every assignee lane, message endpoint and host the UI shows.
CREATE TABLE entity_agents (
  key            text PRIMARY KEY,         -- = agent_tasks.assignee, chat_messages.receiver, resources.host, ...
  label          text NOT NULL,            -- display label (calendar lane, chips): 'alpha · main'
  kind           text NOT NULL CHECK (kind IN ('human', 'agent', 'lane', 'host')),
                                           -- human: a person's lane (person_key set); agent: a machine running an
                                           -- agent; lane: an assignee that is not a machine (the main agent's
                                           -- interactive lane, host_key set); host: a machine without an agent
  person_key     text REFERENCES entity_people(key),
  host_key       text REFERENCES entity_agents(key),
  is_main        boolean NOT NULL DEFAULT false,  -- the main agent (Graph tab subject, notes reader); at most one
  dispatches     boolean NOT NULL DEFAULT false,  -- a dispatcher claims queued rows for this key
  peer           boolean NOT NULL DEFAULT false,  -- shown as a peer-agent lane in the Graph views
  uploads        boolean NOT NULL DEFAULT false,  -- may hold an attachments upload token
  schedule_host  boolean NOT NULL DEFAULT false,  -- polled by the schedules collector
  on_calendar    boolean NOT NULL DEFAULT false,  -- a lane on the calendar timeline
  sort           integer NOT NULL DEFAULT 100,    -- lane order (calendar, filters, assignee pickers)
  colour_slot    smallint NOT NULL DEFAULT 7 CHECK (colour_slot BETWEEN 0 AND 7),
  runs_on        text REFERENCES entity_hosts(key), -- the host the agent runs on (nullable)
  program        text,                          -- the program running the agent (e.g. 'hermes')
  CHECK (kind <> 'human' OR person_key IS NOT NULL)
);
CREATE UNIQUE INDEX entity_agents_one_main ON entity_agents ((true)) WHERE is_main;

-- Machines, with or without an agent (migration 042). No addresses.
CREATE TABLE entity_hosts (
  key     text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_-]*$'),
  label   text NOT NULL,
  os      text NOT NULL,
  role    text NOT NULL,                   -- what the machine is for, in a few words
  power   text NOT NULL DEFAULT 'always_on' CHECK (power IN ('always_on', 'on_demand')),
  sort    integer NOT NULL DEFAULT 100
);

-- Graph tab lanes (agent_flow_events.lane): where work comes in from and goes out to.
CREATE TABLE entity_flow_lanes (
  key          text PRIMARY KEY,           -- = agent_flow_events.lane
  dir          text NOT NULL CHECK (dir IN ('in', 'out')),
  label        text NOT NULL,              -- 'You · desktop', 'Local Qwen', 'beta'
  style        text NOT NULL CHECK (style IN ('you', 'peer', 'cli', 'cc', 'qwen', 'sub', 'sched')),
                                           -- the existing CSS classes .l-you ... .l-sched (colours by role)
  agent_key    text REFERENCES entity_agents(key),  -- out lanes that are a peer agent
  task_lane    boolean NOT NULL DEFAULT false,      -- hand-offs are agent_tasks rows (the list's handoff filter)
  owner_input  boolean NOT NULL DEFAULT false,      -- counts as "input from you" (quiet hours, clock ring)
  sort         integer NOT NULL DEFAULT 100
);

-- Finance lane groups (what fin_lane() returns today) and their roles in the Finance views.
CREATE TABLE entity_fin_lanes (
  key            text PRIMARY KEY,         -- = fin_task_facts.lane / likely_lane values
  label          text NOT NULL,            -- long label (tables, legends)
  short          text NOT NULL,            -- short label (risk strip)
  sort           integer NOT NULL,
  colour_slot    smallint NOT NULL CHECK (colour_slot BETWEEN 0 AND 7),   -- slot 3 is the cash colour: not used
  pool           text,                     -- quota pool: lanes in the same pool blend thin cost cells
  quota_provider text REFERENCES entity_quota_providers(key),
  zero_cost      boolean NOT NULL DEFAULT false,   -- a row with no recorded cost counts as $0
  unmeasured     boolean NOT NULL DEFAULT false,   -- cost recorded on few rows
  main_work      boolean NOT NULL DEFAULT false,   -- the main agent's own work: never routable
  is_other       boolean NOT NULL DEFAULT false,   -- the catch-all lane; exactly one
  ladder_step    smallint,                 -- 1, 2, 3 = the cheapest-first escalation ladder
  default_sizes  text[] NOT NULL DEFAULT '{}',     -- sizes routed here when nothing else says (XS, S, M, L; XL is never routed)
  text_words     text[] NOT NULL DEFAULT '{}'      -- words in a lane hint or a lane:<x> label that mean this lane
);
CREATE UNIQUE INDEX entity_fin_lanes_one_other ON entity_fin_lanes ((true)) WHERE is_other;

-- Worker labels (agent_tasks.worker): exact labels first, then ordered patterns for legacy free text.
CREATE TABLE entity_workers (
  label        text PRIMARY KEY,           -- = agent_tasks.worker, exactly
  chart_group  text NOT NULL,              -- what worker_group() returns (Grafana series name)
  fin_lane     text NOT NULL REFERENCES entity_fin_lanes(key),
  agent_key    text REFERENCES entity_agents(key),  -- the host it runs on, when there is one
  cli_accepts  boolean NOT NULL DEFAULT true        -- the agent-task CLI accepts it (false = history only)
);
CREATE TABLE entity_worker_patterns (
  priority     integer PRIMARY KEY,        -- lowest first
  pattern      text NOT NULL,              -- ILIKE pattern, e.g. '%sonnet%'
  chart_group  text NOT NULL,
  fin_lane     text NOT NULL REFERENCES entity_fin_lanes(key)
);
-- plus entity_settings keys worker_group_other ('Other') for a label nothing matches.

-- Quota providers (Prometheus series the calendar and Finance read).
CREATE TABLE entity_quota_providers (
  key    text PRIMARY KEY,                 -- metric prefix or pool label value, e.g. 'claude_max', 'gemini'
  match  text NOT NULL CHECK (match IN ('metric_prefix', 'pool_label')),
  label  text NOT NULL,                    -- 'Claude Max'
  sort   integer NOT NULL DEFAULT 100
);

-- Agent model access (task 2308): how an agent reaches a model.
CREATE TABLE agent_model_access (
  agent      text NOT NULL REFERENCES entity_agents(key) ON UPDATE CASCADE,
  model      text NOT NULL REFERENCES agent_models(key) ON UPDATE CASCADE,
  via        text NOT NULL,               -- how the agent reaches the model: 'local', 'Claude Code', 'Antigravity', …
  model_name text,                        -- exact model string; may be empty
  is_default boolean NOT NULL DEFAULT false, -- at most one default per agent
  PRIMARY KEY (agent, model, via)
);
CREATE UNIQUE INDEX agent_model_access_one_default ON agent_model_access (agent) WHERE is_default;

-- Task evidence (task 2312, migration 044): a view, one row per finished task (status done, kind task).
-- id, project, title, worker, size, finished (= updated_at), evidence, detail, in_scope.
-- evidence, from result_url and progress.no_url: 'pull request' (GitHub /pull/N), 'commit', 'test run', 'page'
-- (any other http(s) link), 'file' (a path), 'none, with reason', 'unknown'. A link wins over a reason.
-- detail: the link, path or reason. in_scope: created on or after entity_settings rules_since. Rule R2 of
-- rule_violations goes by the finish time and knows check-only, so its rows can differ from "unknown and in_scope".

-- Pull request states (task 2313, migration 046), written by an hourly collector. The group role agents writes; the
-- other readers only read.
CREATE TABLE task_pull_requests (
  url        text PRIMARY KEY,            -- = agent_tasks.result_url, trimmed
  state      text NOT NULL CHECK (state IN ('OPEN', 'CLOSED', 'MERGED')),
  merged_at  timestamptz,
  checked_at timestamptz NOT NULL DEFAULT now()
);
-- View rule_violations (migrations 039, 046, 047, 054, 064, 066), one row per violation of a working-model rule: rule,
-- subject_type, subject_id, project, title, detail, since. "finished" = the last done event, else updated_at.
--   R1  a done task by a Claude worker records a lane_reason or escalated_from; a lane_reason that is only
--       "suggested model" does not count (rules_v2_since)
--   R2  a done task has a result_url or a no_url reason; with the label check-only, a result of 20 characters or more
--       is the evidence
--   R3  an open task or admin row has a size
--   R4  an active project has a repository
--   R5  an active project has a sponsor
--   R6  assignees and workers are registered
--   R7  an XL task is split before work starts
--   R8  a finished task's pull request is merged. Listed 24 hours after the finish: OPEN or CLOSED in
--       task_pull_requests, or a well-formed github.com pull request URL with no row there ("pull request not found").
--       /files, a slash or a # part may follow the number. Listed at once: another github.com URL with /pull/
--       ("pull request link is broken"). Not listed with
--       progress.not_merged (a reason), outcome rejected or replaced, or while the task waits (recheck_at > now())
--   R9  an app release (kind task or admin) names its passed regression run in progress.regression. A release has the
--       label app-release; from rules_v2_since also a result_url that is an app page on apps.apple.com or
--       play.google.com, or a result or no_url that release_text() reads as one, and it is no review (title starting
--       "review" or label review). progress.not_release (a reason) opts out
--   R10 nothing sits unnoticed: a running or claimed task has an update, heartbeat or comment within 24 hours; a
--       failed or blocked task has an update or comment within 3 days. Hidden while the task waits
--   R11 a finished task with a merged pull request (kind task, finished 24 hours ago or more) has a review by another
--       agent. One row per pull request (same repository and number), on the tracked (parent) task before its lane
--       copy. A review is a done task "Review <repo name> #<number>: ..." (its github_ref, when set, is that
--       owner/name; up to 40 characters without "#" may stand between the number and the colon, as in "#7 again:"), or progress.reviewed_by (an agent key). The builder is the assignee of the machine-lane task with
--       the pull request, else of the listed task; a lane (kind lane) counts as its host. Detail: "no review by another
--       agent" or "reviewed only by the agent that built it". Not listed: review tasks, outcome rejected or replaced,
--       pull requests not merged (R8), and with progress.no_review (why no review was needed). task_set_review(id,
--       actor, reviewed_by, no_review) (roles agents and taskdesk_app) writes the two keys on a done task: exactly one
--       value, both NULL clears; reviewed_by must be a registered agent and not the builder
-- R2 and R8 count tasks finished on or after entity_settings rules_since; R1, R9 and done rows of R6 count tasks
-- created on or after it. entity_settings rules_v2_since (YYYY-MM-DD): the newer R1 and R9 checks count tasks finished
-- from that day; while the key is missing, R1 and R9 do without them. entity_settings rules_v3_since (YYYY-MM-DD): R11
-- counts tasks finished from that day and lists nothing while the key is missing.

-- View waits_on_person (task 3181, migration 067): kind, id, person, project, title, since, days, due_at, holds_up.
-- What has waited on a person for more than 7 days. It informs only: no rule, no message, no alert.
--   task      a queued task whose assignee is in entity_people (rows on hold are left out). since = the last event after
--             which it was queued (created, released, requeued, retried, reopened, stopped, dep_removed "; queued"),
--             else created_at. A move or edit to another assignee does not restart it
--   question  a row of agent_notes in state question. since = created_at; person = the project's sponsor (of several the
--             owner, else the first key), NULL without one; title = the first 200 characters of the question;
--             due_at = that of its task
-- days = whole days since then. holds_up = open tasks (not done, not cancelled) that wait for the task, or for the
-- question's task, directly or through other open tasks (agent_task_deps); 0 for a question without a task.
-- Readers as for rule_violations.

-- Daily record of rule violations (task 3148, migration 065). rule_violations_snapshot() (group role agents) writes
-- today's rows (date in America/New_York) and returns how many it added. A later run the same day adds what is new and
-- removes nothing. Two rows of one subject under one rule become one, with the details joined. Readers as for
-- rule_violations; only the function writes.
CREATE TABLE rule_violation_days (
  day          date NOT NULL,
  rule         text NOT NULL,
  subject_type text NOT NULL,
  subject_id   text NOT NULL,
  project      text,
  detail       text,
  PRIMARY KEY (day, rule, subject_type, subject_id)
);
CREATE TABLE rule_violation_runs (       -- the days that had a run, also a run that found nothing
  day          date PRIMARY KEY,
  first_run_at timestamptz NOT NULL DEFAULT now(),
  last_run_at  timestamptz NOT NULL DEFAULT now()
);
-- View rule_violation_history (day, rule, open, new, gone): per recorded day, a row for each of R1 to R10. new and
-- gone compare with the recorded day before and are NULL on the first one. A day with no run has no rows.

-- Agent skills and toolsets (task 2315, migration 045), written by a daily read-only collector: names and versions
-- only, never the content of a skill or memory. The group role agents writes; the other readers only read.
CREATE TABLE agent_skills (
  agent       text NOT NULL REFERENCES entity_agents(key) ON UPDATE CASCADE,
  program     text NOT NULL,              -- hermes, claude, antigravity
  skill       text NOT NULL,
  category    text NOT NULL DEFAULT '',
  version     text,                       -- from the skill's own header; may be empty
  fingerprint text NOT NULL,              -- first 12 hex characters of the SHA-256 of SKILL.md
  first_seen  timestamptz NOT NULL DEFAULT now(),
  last_seen   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (agent, program, category, skill)
);
CREATE TABLE agent_toolsets (
  agent     text NOT NULL REFERENCES entity_agents(key) ON UPDATE CASCADE,
  program   text NOT NULL,
  toolset   text NOT NULL,
  enabled   boolean NOT NULL,
  last_seen timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (agent, program, toolset)
);
-- View agent_skill_spread, one row per program and skill: agents (sorted), agent_count, versions (distinct
-- fingerprints), equal (one fingerprint).
```

(The sketch lists `entity_fin_lanes` before `entity_quota_providers` for reading. The migration creates them in
dependency order.)

Notes:
- **Lanes on the views.** The board has no lanes: its columns are states, and avatars keep today's hashed colour,
  so nothing there changes. The **calendar** lanes are `entity_agents` rows with `on_calendar`, in `sort` order,
  with `label` and `colour_slot`. An assignee without a row falls into the "other" colour, as today. The **Graph**
  lanes are `entity_flow_lanes`. The **Finance** lanes are `entity_fin_lanes`. Assignees map to calendar lanes by
  key; worker labels map to Finance lanes and chart groups through `entity_workers` (exact label), then
  `entity_worker_patterns`.
- **The owner** is the `entity_people` row with `role = 'owner'`. That same key is the owner's assignee value and
  their `entity_agents` row (kind `human`, `person_key` = the key). The app's actor default
  (`TASKDESK_ACTOR`) becomes "the owner's key"; the environment can still override it.
- **The main agent** is the `entity_agents` row with `is_main`. The flow-collector heartbeat lookup uses its key.
  Graph titles ("<main> now", "<main> clock"), the clock's centre and the notes texts ("Answer to <main>") use
  `Registry.main_name`: the label of its interactive lane (kind `lane`, `host_key` = the main agent), else its key.
- **Names.** A lane, agent or worker is shown by `Registry.label(key)` (the template filter `lane_label`): the
  agent's label, else the Finance lane's, else the person's name; other text, such as a worker's, keeps its wording
  with the machines and agents named in it labelled. A machine, and whoever signed an event, a note or a file, is
  shown by `Registry.host_label(key)` (filter `host_label`): the `entity_hosts` label. An agent's key also names its
  machine, and it signs with that key whichever of its lanes worked, so the lane's label would be wrong there. Addresses, filters, forms and `data-*` keep the key; `title` shows it.
- **Avatars** take their initials from the label (`ui.initials`) and their colour from the key; no column is
  needed.
- **Keys = stored values.** Every key equals a value already in `agent_tasks.assignee`, `agent_tasks.worker`,
  `agent_flow_events.lane`, `chat_messages.receiver` or `resources.host`. The live fill only inserts registry rows
  and changes no existing row.
- **Hosts and agent placement.** `entity_hosts` holds machines; `entity_agents.runs_on` references a host key
  (nullable). `entity_agents.program` records the program running the agent (e.g. `'hermes'`). Both are addition
  only: existing rows are unaffected. An agent without a host row has `runs_on IS NULL`.

### Wiki pages and what they are about (migration 070)

The wiki is a folder of markdown pages. The first line of a page is `📊 METADATA BLOCK`, without a leading `#`, so
that the search engine takes the page's own `# Title` as the title. The header has `Key: value` lines and ends with
`---`. Two of the lines follow `Keywords:`:

- `Project:` keys of `agent_projects`, comma-separated, or `none`.
- `About:` what the page describes, as comma-separated `kind:key`, or `none`. Kinds: `host` (`entity_hosts`),
  `service` (`entity_services`), `agent` (`entity_agents`, kind agent). Only what the page is really about, usually one
  to four.

The header is the source for the page links; the tables are a copy that a loader rewrites. `agent_db` stays the only
store.

| Table or view | Holds |
|---|---|
| `entity_pages` | one row per page: `path` (relative to the wiki root, the key), `title`, `goal`, `status`, `created`, `updated`, `keywords`, `loaded_at` |
| `entity_page_links` | `(path, kind, key)`, kind `project`, `host`, `service` or `agent`; goes with its page. No foreign key on `key` |
| `task_page_links` | `(task_id, path, source)`, source `brief`, `result`, `result_url` or `attachment`; goes with its task. No foreign key on `path`: a page can be renamed later |
| `entity_about` (view) | `kind, key, path, title, status, updated`: the pages about one thing |

```sql
SELECT path, title FROM entity_about WHERE kind = 'host' AND key = '<host key>';
```

The roles that read `waits_on_person` may read all four. The tables are written by two functions, which the group
`agents` may call (`PUBLIC` may not). Each call replaces everything in one transaction and refuses an empty list, so
that a broken read cannot empty the tables. A value that does not fit its column (for example `updated` that is not a
`YYYY-MM-DD` date) fails the whole call and changes nothing. Two loads never overlap: the second waits for the first.

- `entity_pages_replace(p_pages jsonb)` takes every page as
  `{"path", "title", "goal", "status", "created", "updated", "keywords": [], "projects": ["<key>"], "about": ["<kind>:<key>"]}`
  (all but `path` may be left out; `none` in a header is an empty list here). It removes pages that are not in the list
  and returns `{"pages", "links", "removed", "unknown"}`; `unknown` lists the `kind:key` pairs it does not know and did
  not store. `service` keys are checked against `entity_services` (below).
- `task_pages_replace(p_links jsonb)` takes every link as `{"task_id", "path", "source"}` and returns
  `{"links", "removed", "unknown"}`; `unknown` lists task ids that do not exist.

### Services and what stops when a host is down (migration 071)

A service is something that runs all the time and that other things rely on. The tables are filled by a site's own
seed (the demo seed has five invented services); only the schema owner writes them, and the roles that read
`waits_on_person` may read them and call `host_impact`.

| Table | Holds |
|---|---|
| `entity_services` | `key`, `label`, `kind`, `description`, `needs_hosts` (how many of its hosts must be up: 1 by default, 2 for a quorum of 3), `sort` |
| `entity_service_hosts` | `(service, host, role)`: the hosts of a service, role `primary` or `standby` |
| `entity_service_deps` | `(service, depends_on, strength, note)`: `hard` = it does not work without it, `soft` = it works with less. No service depends on itself; longer cycles are allowed |

`host_impact(p_hosts text[])` answers "what stops if these hosts go down?". It returns `(service, effect, because)`,
one row per affected service with its worst effect, in this order:

| Effect | When |
|---|---|
| `down` | a host is lost and fewer than `needs_hosts` are left, or a hard dependency is down (through any number of steps) |
| `degraded` | a soft dependency is down. It is not passed on: what depends on a degraded service is not affected by that |
| `failover` | a `primary` host is lost, and the service is neither down nor degraded |

Services that are not affected have no row. `because` gives the reason for the effect shown, for example
`primary lost: demo-nfs-01`. An unknown host key, or `NULL`, is an error. The function reads these tables only: it does
not look at what is running.

```sql
SELECT * FROM host_impact(ARRAY['<host key>']);
```

---

## c. SQL that hard-codes a name, and what reads the registry instead

| Object (live definition) | Name in it today | After |
|---|---|---|
| `agent_task_dash` view, `state` column (from the attachments migration; also in 006 and 009, superseded; now in `000_baseline.sql`) | `assignee = '<owner key>' THEN 'needs <owner key>'` | `assignee = (SELECT key FROM entity_people WHERE role = 'owner') THEN 'needs owner'`. A scalar subquery in the view runs once per query (InitPlan) and is checked against the view owner's rights. |
| `worker_group(text)` (from the worker-group migration, now in `000_baseline.sql`), IMMUTABLE | patterns for the main agent's labels and the owner's label, plus model patterns | `STABLE` SQL function: the exact `entity_workers.label` match, else the first `entity_worker_patterns` row by priority, else the setting `worker_group_other`. Output strings stay the live ones (they are registry data), so the Grafana series names and colour overrides do not change. No index or generated column uses it (checked on the live catalog), so IMMUTABLE -> STABLE is safe. |
| `fin_lane(text)` (from the finance migration, now in `000_baseline.sql`), IMMUTABLE | the two main-agent worker labels | `STABLE`: `entity_workers.fin_lane` for the exact label, else patterns, else the `is_other` lane. |
| `fin_lane_from_text(text)` | the word for the main lane | the words from `entity_fin_lanes.text_words` (unnest), same "earliest word wins, then lane key" order. IMMUTABLE -> STABLE, because it now reads a table. |
| `fin_task_facts` view: `main_work` | `likely_lane = '<main lane>'` | `likely_lane IN (SELECT key FROM entity_fin_lanes WHERE main_work)` |
| `fin_task_facts` view: `is_open` (the finance open-work filter) | `assignee IS DISTINCT FROM '<owner key>'` | `assignee IS DISTINCT FROM (SELECT key FROM entity_people WHERE role = 'owner')` |
| `fin_task_facts` view: default lane by size | lane names in a CASE | `(SELECT key FROM entity_fin_lanes WHERE t.size = ANY (default_sizes) ORDER BY sort LIMIT 1)` |
| `fin_label_lane(text[])` | `'Local Qwen'` for the local-agent label | the lane whose `text_words` contains `local-agent`; IMMUTABLE -> STABLE |
| `agent_flow_events_lane_check` (from the agent-flow migration, now in `000_baseline.sql`) | the three peer host names in the CHECK list | `DROP CONSTRAINT`, then `FOREIGN KEY (lane) REFERENCES entity_flow_lanes(key)`. A new peer lane becomes a registry row instead of a migration. |
| `COMMENT ON COLUMN agent_tasks.worker`, `COMMENT ON FUNCTION worker_group` | example labels | generic text that points at `entity_workers` |

**Rules for every switched function.** Each function that reads the registry is `STABLE`, never `IMMUTABLE`, because an IMMUTABLE function that reads a table can be folded to a stale constant. A NULL or empty input returns exactly what the live definition returns today; the equivalence check (#1656a) includes NULL and `''`. With an empty registry, `is_open` compares with a NULL owner, so every task counts as open. That is intended: there is no owner to wait on, and the empty-registry banner explains it (section f).

**Grants this needs.** Table references inside a view are checked as the view owner. A function body runs with the
caller's rights. `worker_group()` and `fin_lane()` are called from the views, so every role that can read
`agent_task_dash` or `fin_task_facts` also needs `SELECT` on `entity_workers`, `entity_worker_patterns`,
`entity_fin_lanes` and `entity_settings`. Today those roles are the app role, the Grafana role, the agents group,
the inbox role (it reads every table) and the explicit-grant worker role. Without the grant, their queries fail. The
registry migration grants `SELECT` on every `entity_*` table to exactly those roles, which are the group roles of
section d.

### The owner state: 'needs owner'

Today `agent_task_dash.state` holds the literal `needs <owner key>`. The proposal is a stable value,
**`needs owner`**. The app already shows that column as "Needs you" (`ui.py` maps the state to the key `needs` and
the label "Needs you"). Where prose names the owner ("Alex decides the plan"), the app reads
`entity_people.display` for the owner. The app treats any state that starts with `needs ` as the owner state, so the
same app build works before and after the view changes (section h).

Consumers of the literal outside Task Desk (read-only grep of the site's ops repository; the exact paths and
lines are in the private notes):
1. The deployed Grafana "projects" dashboard JSON: 3 panels (the "waiting on you" stat, the "what I need from you"
   table and its ORDER BY, and the per-project progress counts).
2. The generator script that writes that dashboard: 5 places.
3. A generated copy of the dashboard JSON next to the generator: 3 panels.
4. The old SQL copies in the agent-tools directory (`006`, `009`): its tests assert the literal state and build
   their schema from those copies. They are historical (Task Desk's `db/` has been the source since task 1453):
   the test changes with the rename or reads Task Desk's files.
5. The agent-tools README mentions the state.

No alert rule reads the view or the state. Other readers of the view (an audit script, a password-rotation check)
only count rows. Renaming breaks items 1-3 unless they change in the same release. Section h sequences this so they
never break: the dashboards first accept both values, the view changes later, and the old value is removed from the
dashboards last.

Alternative, if the dashboards must not change at all: `'needs ' || <owner key>` computed from the registry keeps
the live value identical. It is not recommended, because the state stops being a fixed value: every consumer, the
app's own tests and a public install's dashboards would depend on site data (open question for the owner).

`worker_group()` output (Grafana series and colour overrides by series name) does **not** change on the live site,
because the strings come from `entity_workers.chart_group` and the live fill copies today's values.

---

## d. Roles and grants

**Public (in the baseline and later public migrations): group roles only.** All are `NOLOGIN` in
`db/bootstrap_roles.sql`, and none is named after a person or a host. The role `taskdesk_owner` (task 1682) is
not a group: it is `NOLOGIN` with no other attribute and owns every object of a fresh install (section g).

| Group role | Today | Privileges (unchanged from today's grant files) |
|---|---|---|
| `agents` | exists; the 3 dispatcher hosts are members; owns most task tables (members inherit owner rights) | EXECUTE on the `task_*`/`note_*` API, etc. |
| `agent_workers` (new) | the same privileges are granted directly to one worker host's login role (028, 029), because that host must not inherit owner rights | the agent-task CLI functions and reads that host has today |
| `lease_users` (new) | the same privileges are granted directly to one lease-only host's role (028), and also to the worker host | `res_request`, `res_renew`, `res_release`, `res_take`, `SELECT` on the resource views |
| `taskdesk_app` | exists (generic) | unchanged |
| `grafana_ro` | exists (generic) | unchanged |
| `agent_inbox` | exists (generic, NOINHERIT) | unchanged |

The schema owner is whoever runs `apply.py`. The baseline has no `ALTER ... OWNER` and no grant to a login role.

**Private site layer (`taskdesk-site/db/` in the site's ops repository):**
- `roles.sql`: the per-host login roles (`CREATE ROLE ... LOGIN`, no passwords), `CREATEDB` for the main host,
  and the memberships: the 3 dispatcher hosts in `agents`, the worker host in `agent_workers` and `lease_users`,
  the lease-only host in `lease_users`.
- `owners.sql` (fresh site rebuilds only): the live ownership, with most task tables owned by `agents` and the
  flow, schedule and finance tables owned by the main host's role.
- The history `001`-`029` (and the new `030`, `031`), including the `*_role_*` files that grant to login roles by
  name.

**Why it is 1:1 with no privilege change on the live database:**
1. The live grants are not revoked. The new group roles get exactly the privilege set the named roles hold today:
   `agent_workers` = the worker host's current explicit grants (028 + 029), and `lease_users` = the lease-only
   host's current set. The named roles then become members.
2. A role's effective rights = its own grants ∪ its groups' grants. The groups' grants are a subset of what the
   role already has, so nothing changes. Revoking the now-redundant direct grants is an optional later clean-up,
   not part of this work.
3. Proof: a privilege matrix taken before and after, which must be identical for every role over every object that
   existed before. Rows for the new `entity_*` tables and the 2 new group roles are the expected additions, listed
   in the migration.

```sql
-- privilege matrix (read-only); run before and after, diff the two outputs
SELECT r.rolname, c.oid::regclass AS obj, p.priv,
       has_table_privilege(r.oid, c.oid, p.priv) AS ok
  FROM pg_roles r
 CROSS JOIN pg_class c
 CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(priv)
 WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','v','m','S','p')
   AND r.rolname !~ '^pg_'
UNION ALL
SELECT r.rolname, f.oid::regprocedure::text, 'EXECUTE', has_function_privilege(r.oid, f.oid, 'EXECUTE')
  FROM pg_roles r CROSS JOIN pg_proc f
 WHERE f.pronamespace = 'public'::regnamespace AND r.rolname !~ '^pg_'
 ORDER BY 1, 2, 3;
```

Ownership and membership are compared the same way (`pg_class.relowner`, `pg_auth_members`).

---

## e. Migrations

### Layout after the move

| Where | What |
|---|---|
| public `db/migrations/000_baseline.sql` | The whole schema after `031`: tables, functions and views reading the registry, comments, and grants to the group roles of section d. Generated once (see below); edited once more before the live adoption (task 1682: the maintenance grants wait for PostgreSQL 17, every group role gets `USAGE` on the schema), then never; its header says which site history it replaces (`covers-ledger-through: 031`). |
| public `db/migrations/032_*.sql` ... | Later public changes, numbered on from 032 so they never clash with a name in the live ledger. |
| public `db/ORDER` | `000_baseline.sql`, then the later files. |
| public `db/bootstrap_roles.sql` | `taskdesk_owner` and the group roles, all `NOLOGIN`. |
| public `db/bootstrap_extensions.sql` | unchanged |
| public `db/seed/example/` | The demo registry (owner "Alex", agents `alpha`, `alpha-main`, `beta`, `gamma`, `delta`, host `omega`, the generic flow and Finance lanes, worker labels for the demo hosts, quota providers), 3 demo projects and 2 demo resources. Used by tests, `--fresh` and the README. |
| site `taskdesk-site/db/history/` | the objects-only file for a long-lived database and the numbered files up to `031` exactly as applied (sha256 unchanged, so the live ledger still matches), the `*_role_*` files, the rollbacks, the drift report. Its own `ORDER`. |
| site `taskdesk-site/db/roles.sql`, `owners.sql` | login roles and memberships; live ownership (section d) |
| site `taskdesk-site/db/seed/` | the real registry fill (the registry fill), projects and resources |

The registry migration (the tables of section b, their grants, the example-free helpers) and the switch migration
(section c) were written in the private repository before publishing. They ran on the live database on 2026-12-17
(section h), are now part of `000_baseline.sql`, and moved to the site history with the rest.

**Generating the baseline** (done). After 031 was live: `pg_dump --schema-only --no-owner --no-privileges --schema=public`
of the live database, with the legacy objects kept. Then add the group-role grants, rebuilt from the live ACLs by
mapping each named login role to its group (section d) and dropping grants to login roles. Run the gate grep on the
file, which must print nothing. Then prove equivalence with the drift check below. Remove `--no-owner` noise such as
`SET` lines that `apply.py`'s schema handling does not want. The functions that pin `search_path FROM CURRENT` keep
doing so.

### `db/apply.py`

The existing switches (`--dry-run`, `--allow-changed`, `--skip-roles`, `--db-dir`; the record-only mode for
databases that have the files already stays too) stay. New and changed:

- **(i) Empty database: `--fresh`.** Refuses unless the schema has no `agent_tasks`, as today. As the
  connecting administrator it runs `bootstrap_roles.sql` (`taskdesk_owner` and the group roles; skipped with
  `--skip-roles`) and `bootstrap_extensions.sql` (schema `public` only), makes the schema usable by `taskdesk_owner`
  (`CREATE SCHEMA ... AUTHORIZATION`, or `GRANT USAGE, CREATE` on an existing one), grants `USAGE` on it to the group
  roles, and makes sure it may `SET ROLE taskdesk_owner` (a superuser always may; otherwise it grants itself
  membership with the SET option, PostgreSQL 16 or later). Then, **as `taskdesk_owner`**: the ledger table,
  `000_baseline.sql`, then every later file, recording each in `schema_migrations`, and the seed. The role is reset
  at the end, also on failure. With `--skip-roles` the connecting role must be `taskdesk_owner` or a member of it
  with SET, else exit 2 with the `GRANT` to run. It then seeds:
  `db/seed/example/` by default, `--seed PATH` for a site seed directory instead (files run in name order, each in
  its own transaction, not recorded in the ledger, idempotent by design), or `--no-seed`. `--site-dir PATH` also
  runs the site's `roles.sql` (and `owners.sql` when asked) after the group roles.
- **(ii) A database grown from the numbered history** (the live database was one). Its ledger holds the
  pre-baseline history (the objects-only file and the numbered files `001`-`031`). A plain run on a schema that has `agent_tasks` but no `000_baseline.sql` row **refuses** (exit 2)
  and says to adopt the baseline. `--adopt-baseline` records `000_baseline.sql` with its sha256 and runs nothing. It
  refuses unless the ledger already has a file starting with the `covers-ledger-through` number (`031_`) and
  `entity_settings` exists. After that, plain runs apply only `032+`. The history rows stay in the ledger untouched.
- **Plain runs keep the owner invariant; existing databases are unaffected.** When `schema_migrations` belongs to
  `taskdesk_owner` (every database built by `--fresh`), a plain run, also with `--site-dir` or `--seed`, does
  `SET ROLE taskdesk_owner` before the files and resets the role at the end, also on failure; a connecting role that
  may not `SET ROLE` to it is refused (exit 2) with the `GRANT` to make. When the ledger has any other owner (the live
  database, which has no `taskdesk_owner`), nothing changes: files run as the connecting role, nothing is reassigned,
  and the live `SECURITY DEFINER` functions keep the owner they have. `--dry-run`, `--adopt-baseline` and `--baseline`
  never change roles.
- Ledger rows that are in neither the public `ORDER` nor the site `ORDER` are reported, not treated as errors
  (`--dry-run` prints them as `history`).
- The inbox grants file was pending in the live ledger before the cut-over (applied by hand, never recorded,
  `--dry-run` showed "1 pending, 39 applied"). It was recorded first, so that the "ledger agrees" check means
  something. Done.

### Drift check (#1454) afterwards

The check builds into a scratch schema from public `000_baseline.sql` + later files + site `roles.sql`
memberships (roles are cluster-wide, so only the grants matter). It compares that with the live schema:
- objects: a normalized `pg_dump --schema-only --no-owner` of both (schema name rewritten);
- privileges: the matrix of section d for the site's login roles;
- ledger: every public and site `ORDER` file is recorded with a matching sha256, `000_baseline.sql` is recorded,
  and the only other rows are history.

Expected after the cut-over: no differences. A later public migration that is not yet applied shows up as pending,
not as drift.

### Fresh-start drill (#1455) afterwards

There are two drills:
1. **Public path** (CI, every push, the job `fresh-install` on PostgreSQL 16, 17 and 18): an empty database and an
   administrator that is not a superuser (`LOGIN CREATEROLE`, owner of the database); `deploy/setup.sh` runs
   `apply.py --fresh` with the example seed, the app starts without a wiki folder, and `deploy/smoke.sh` passes
   against it. It also asserts that `taskdesk_owner` owns every relation and function, that no `SECURITY DEFINER`
   function belongs to a superuser, and that `taskdesk_app` has a SCRAM verifier. This proves that a new install
   works with no site files.
2. **Site path** (manual, on a throwaway cluster, as today): `apply.py --fresh --site-dir <site>/db
   --seed <site>/db/seed`, then `pg_restore --data-only --disable-triggers` from the nightly dump, then the app
   starts with the site env. The key pages and the privilege matrix are compared with live.

---

## f. App loading

**Module `taskdesk/registry.py`.** It holds frozen dataclasses (`Registry`, `Person`, `Agent`, `FlowLane`,
`FinLane`, `Worker`, `QuotaProvider`) and `load(conn) -> Registry`. `load` runs one read-only transaction with one
SELECT per table, in `sort` order. The registry is a few kilobytes.

**Refresh: a cache with a 60-second TTL, not LISTEN/NOTIFY.** Reasons:
- The registry changes rarely (a new host, a new worker label). Seeing a change within a minute is enough.
- The app connects through a multi-host DSN to a Patroni cluster. A LISTEN connection is lost silently on a
  switchover. Making it reliable would need a dedicated long-lived connection, a reconnect loop and a "missed
  notifications" reload, which is more moving parts than the problem deserves.
- The app role is read-only and pooled. A TTL needs nothing on the database side: no trigger, no NOTIFY grant.
- It matches the existing 60-second cache for the quota data.

The registry loads at start-up (lifespan). A request after the TTL reloads it in the request path (one round trip),
and only one reload runs at a time. If a reload fails, the app keeps the last good copy and logs a warning. If the
first load fails, the app starts with an empty registry (see below).

**How views and templates get it.**
- `deps.get_registry` is a FastAPI dependency, like `get_db`. Views that compute lanes take it as an argument.
- The pure modules (`flow.py`, `finance*.py`) stop holding lane constants. Their functions take the lane lists
  (`reg.flow_lanes`, `reg.fin_lanes`) as parameters, so they stay I/O-free and testable with hand-built registries.
- `ui.page_context` adds `reg` to every template: `{{ reg.main.label }} now`, `{{ reg.owner.display }}`,
  `{{ reg.setting('site_label') }}`.
- `config.Settings` keeps the environment overrides (`TASKDESK_ACTOR`, `TASKDESK_DISPATCHERS`). When they are unset,
  the values come from the registry (the owner key, the agents with `dispatches`).
- `attachments.HOSTS` becomes the agents with `uploads`. `scripts/agent_token.py` reads the same list.
- `auth.USER` becomes the setting `login_user`, falling back to the owner key.
- `finance_apply.py` (run by the main agent, never by the web app) uses the main agent's key as its actor.

**CSS colours.** Today there are already 8 colour slots: the tokens `--pc-0`..`--pc-7` (text-safe) and
`--pcs-0`..`--pcs-7` (solid), selected by `data-pc="0..7"`, and the calendar uses `var(--pcs-N)`. The registry's
`colour_slot` (0-7) feeds those existing hooks. That replaces the hard-coded slot numbers in `views/calendar.py` and
`finance_view.py`, so no new `lane-1`..`lane-8` classes are needed. The Graph views keep their role classes
(`.l-you`, `.l-peer`, `.l-cli`, `.l-cc`, `.l-qwen`, `.l-sub`, `.l-sched`), chosen by `entity_flow_lanes.style`. No
CSS file changes except comments.

**Empty registry** (a new database without a seed, or the first load failed):
- Every page still renders. A banner on every page says "The entity registry is empty: run `db/apply.py --seed
  db/seed/example` or load your site seed". The app cannot seed it, because its role is read-only.
- No owner: no task shows the owner state, the actor falls back to `TASKDESK_ACTOR` or else `owner`, and prose
  says "the owner".
- No main agent: Graph titles say "Main agent".
- No lanes: the calendar puts every assignee on an "other" lane, the Graph and Finance views show "Other", and
  uploads are refused (no upload hosts).
- `--fresh` seeds the example by default, so a new install never starts empty unless asked to.

**Tests.** `tests/conftest.py` builds the throwaway schema from `db/ORDER` (baseline + later files), then runs
`db/seed/example/*.sql` into it. Fixtures use the example keys (`owner`, `alpha`, `alpha-main`, `beta`, `gamma`,
`delta`, `omega`) and worker labels such as `local Qwen on beta`. Unit tests of the pure modules build a `Registry`
by hand. A test loads the registry from the example seed and checks the invariants: one owner, one main agent, one
"other" Finance lane, slots in 0-7, and every flow lane in the CHECK-replacing FK. The CI guard (#1659) runs the gate
grep over the whole tree, tests included.

---

## g. First-time setup

`deploy/setup.sh`, idempotent, for a new install (README "First-time setup" lists its options):
1. Prerequisites check: Python and `uv`, `psql`, a reachable Postgres of version 16 or later, and a role that can
   create roles (or `--skip-roles` when an admin has created the roles already).
2. `python3 db/apply.py --dsn "<admin dsn>" --fresh [--seed <site seed dir> | --no-seed] [--site-dir <site db dir>]`:
   roles, extensions and schema as the administrator; then, as `taskdesk_owner`, the baseline, later files, and the
   example or site seed (section e). Every object belongs to `taskdesk_owner` (`NOLOGIN`, no other attribute), so the
   `SECURITY DEFINER` task_* and note_* functions that `taskdesk_app` may execute never run as a superuser, even when
   the administrator is one. The administrator needs `CREATEROLE` and `CREATE` on the database, not `SUPERUSER`.
3. Login roles. The public path makes one login for the app: `ALTER ROLE taskdesk_app LOGIN PASSWORD '<verifier>'`.
   The password is read from a prompt or a file (at least 12 characters), hashed on the client with libpq
   (`scripts/set_app_login.py`, SCRAM-SHA-256, the plaintext on stdin only), and only the verifier is sent, so the
   plaintext never reaches the server or its statement log. Nothing is stored in the repo. Agent hosts get their own
   login roles with membership in `agents` (or `agent_workers`/`lease_users`). A site does that in its `roles.sql`; a
   new install follows the README.
4. The web login password: `scripts/set_password.py` writes `~/.config/taskdesk/` as today. The login name is the
   registry's `login_user`.
5. Install the service: `deploy/install.sh <ref>` (unchanged: fetch, check out the ref, `uv sync`, systemd unit,
   smoke, roll back by SHA on a failed smoke). The unit reads an `EnvironmentFile` (#1653).

**Existing databases are unaffected.** The owner role applies to `--fresh` only. A database adopted with
`--adopt-baseline` and the live database keep the owner they have. A plain `apply.py` run acts as `taskdesk_owner` only
when the ledger table belongs to it (a database built by `--fresh`).

Upgrades keep today's flow. `deploy/install.sh <ref>` deploys the app. Pending migrations are applied first with
`db/apply.py --dsn ...` by the schema owner, then site files with `--db-dir <site>/db`. Rollback is `install.sh` to
the previous SHA plus the matching site rollback file (rollbacks are kept with the site).

---

## h. Live cut-over

**Done on 2026-12-17** (steps 1 to 6; the baseline adoption of step 7 follows the merge of task 1682). What follows is the plan as it was run.

Before anything else: record the inbox grants file in the ledger (section e) so `--dry-run` shows 0 pending.

1. **Snapshots, read-only.**
   - The privilege matrix, ownership and memberships (section d).
   - `apply.py --dry-run`.
   - `SELECT worker, worker_group(worker), fin_lane(worker), count(*) ... GROUP BY 1,2,3`.
   - `SELECT state, count(*) FROM agent_task_dash GROUP BY 1`.
   - An md5 of `fin_task_facts` ordered by id.
   - The HTML of the key pages as the app user: board, list, a task page with notes, project, calendar
     month/week/day, Graph tasks/now/week/lanes/clock, Finance overview/spend/risk/paths, scheduled, login. Fetch
     them twice a minute apart to learn which lines are noise (clock times, ages, CSP nonces).
2. **Dashboards accept both values.** Change the 3 dashboard panels, the generator and the generated copy to
   `state IN ('needs <owner key>', 'needs owner')`, then deploy Grafana. The dashboards show the same numbers.
3. **The registry migration + the site fill**, in one `apply.py` run. Nothing visible
   changes: the tables are new and nothing reads them yet. Check the row counts against the private mapping.
4. **App deploy** (#1655 build): staging first, then live with `install.sh`. The app reads the registry. It
   accepts both state values, and renders the same labels, colours and order from registry data as it did from
   constants. Diff the page snapshots: no differences beyond the noise lines.
5. **The switch migration** (section c). It is guarded: it refuses when `agent_tasks` has rows and there is no
   owner, main agent or `entity_workers` row for a worker label in use. It records the ledger.
6. **Verification:**
   - Page snapshots identical (beyond the noise lines).
   - The `worker_group`/`fin_lane` table identical to step 1.
   - The `agent_task_dash` state counts identical, with `needs owner` in place of the old value.
   - The `fin_task_facts` md5 identical.
   - The privilege matrix identical for every pre-existing object (the new `entity_*` rows and the two group roles
     are the only additions).
   - `apply.py --dry-run` shows 0 pending, and the drift check is clean.
   - The Grafana panels show the same values.
   - The password-rotation check (each role counts `agent_task_dash`) still passes.
7. **Baseline adoption** (#1656, after 6): generate `000_baseline.sql` and prove it with the drift check against
   live (the drift report is kept with the site). Run `apply.py --adopt-baseline` and move the history to the site repository. Run `--dry-run` again
   (0 pending) and the drift check again (clean).
8. **Later, after a week:** remove the old literal from the dashboards.

**Rollback.**
- After step 5: run the site rollback of the switch migration. It restores the previous function and view definitions
  verbatim, and the CHECK constraint, and removes the `031` ledger row. The dashboards
  still accept both values.
- After step 4: `install.sh` to the previous SHA. The old app ignores the registry tables.
- After step 3: the tables can stay (nothing reads them), or the site rollback of the registry migration drops them and
  the ledger row.
- Step 2 is harmless to keep.
- The group roles and memberships (part of 030) are revoked by that rollback. Effective privileges never
  changed, so revoking them changes nothing either.

---

## i. Implementation rows

The plan has #1656 after #1655. That is reversed in part here, because the app cannot be tested before the
registry tables exist, and the baseline cannot be generated before the SQL switch is live. #1656 is split in two.
No two rows edit the same file.

| Row | What | Size | Files it owns (only it edits them) | After |
|---|---|---|---|---|
| **#1656a** (new) Registry tables + SQL switch | the registry migration (tables, grants to the existing generic roles and the 2 new group roles), the switch migration (section c), the example seed, conftest seeding, registry SQL tests; site: the live fill, `030`/`031` rollbacks, the dashboards' dual accept | M | the two migrations (now in `db/migrations/000_baseline.sql`), `db/ORDER`, `db/seed/example/**`, their site rollbacks, `tests/conftest.py`, `tests/test_entity_registry.py` (new), `tests/test_finance_sql.py`, `tests/test_schema.py`; site repo: the site's registry fill under `taskdesk-site/db/seed/`, the Grafana projects dashboard, its generator and copy, the agent-tools SQL test | this design |
| **#1655** App layer | `taskdesk/registry.py`; every module, view, template, JS/CSS comment and constant of sections c (app side) and f; the empty-registry banner; tests on the example seed | L | `taskdesk/**` (incl. `templates/`, `static/`), `scripts/agent_token.py`, `scripts/attach_prune.py`, `deploy/smoke.sh`, `tests/**` except the files owned by #1656a and #1656 | #1656a, #1653 |
| **#1656** Database layer: roles, baseline, setup | the group roles in the role script, `apply.py` (`--seed`, `--no-seed`, `--site-dir`, `--adopt-baseline`, the history report), `000_baseline.sql` generated after the cut-over, moving `001`-`031`/role files/rollbacks/real seeds to the site repo, `deploy/setup.sh`, the CI fresh-from-baseline job, drift check and drill updates | L | `db/apply.py`, `db/bootstrap_roles.sql`, `db/bootstrap_extensions.sql`, `db/migrations/**` (the registry and switch migrations until they moved), the rollbacks and the real seeds (moved to the site), `deploy/install.sh`, `deploy/setup.sh` (new), `.github/workflows/ci.yml`, `tests/test_db_apply.py`, `tests/test_deploy_scripts.py`; site repo `taskdesk-site/db/{history,roles.sql,owners.sql,ORDER}` | #1656a live (baseline step); code can start in parallel with #1655 |
| **#1657** Docs | the wording rule below, applied to `README.md` and `docs/*.md` incl. this file; site text to the private notes page; ARCHITECTURE file owners for `registry.py`, `setup.sh`, `db/seed/example` | M | `README.md`, `docs/**` | this design |

**Files no row above owns.** Other rows already handle them: `deploy/peers` (now `deploy/peers.example`), `deploy/peer-deploy.sh` and `deploy/taskdesk.service` (#1653), and the design kit and the drift report of 2026-12-16 (copied to the private notes by #1650 and removed by #1658).

**In parallel:**
- #1657 can start now.
- #1656a runs first among the code rows. It is small, unblocks both others, and its live part is steps 2, 3 and 5
  of section h.
- After #1656a merges, #1655 and the code part of #1656 run in parallel.
- #1656's baseline generation and adoption wait until #1655 and #1656a are live (section h, step 7).
- `.github/workflows/ci.yml` belongs to #1656. The CI guard rails row (#1659) adds its own workflow file
  (`.github/workflows/guard.yml`) so the two never collide.
- `taskdesk/config.py` is edited by #1653 and then by #1655, so those two rows run in sequence, as the plan already
  says.

**Wording rule for docs (#1657).**
- People and agents are named by role:
  - "the owner" (never a name, never "you" in reference text, but "you" in UI strings that already say it);
  - "the main agent";
  - "the main agent's interactive lane";
  - "peer agents";
  - "dispatcher hosts";
  - "hosts".
- Examples use the demo seed only: owner key `owner`, display "Alex"; agents `alpha`, `alpha-main`, `beta`, `gamma`,
  `delta`; host `omega`.
- Placeholders that a reader substitutes are in angle brackets: `<owner key>`, `<main agent>`.
- Graph view names are written "<main agent> now", "<main agent> week" and so on.
- No IP addresses outside the documentation ranges, no home paths, no host names.
- Site facts ("our deployment") go to the private notes page.
- Task numbers in prose are fine.
