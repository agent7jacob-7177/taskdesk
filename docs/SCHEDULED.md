# Scheduled items: planned start, due date, and the scheduled-jobs mirror

Contract for epic 1510 (decision, 2026-12-16: "Tracking scheduled items through task desk"). Read this before working
on any of tasks 1511-1519. Schema: the task dates and schedules, in `db/migrations/000_baseline.sql` with their grants, tests in `tests/test_task_dates.py` and
`tests/test_schedules_db.py`.

Decisions:
- Both parts: dates on tasks, and a read-only Scheduled page.
- Task Desk shows the **full prompt** of every Hermes job. With open LAN mode on, Task Desk needs no login on the home network, so
  anyone on the network can read them; the collector replaces secret-like values with `[redacted]` first.
- The page lists Hermes cron jobs, systemd timers and launchd jobs.

## 1. Planned start and due date on tasks (024)

| Column | Meaning |
| --- | --- |
| `agent_tasks.start_after` | Planned start. While it is ahead, the row waits as `status = 'hold'`, `hold_reason = 'scheduled'`. |
| `agent_tasks.due_at` | Deadline. Display only (chips, filters); it never changes dispatch. |

Why a hold and not a filter on queued rows: the power managers wake a peer agent for any `queued` row of its
lane, and the stall watch flags queued rows after 3 h. Both already ignore held rows, and `task_claim` only takes
`queued` rows, so no dispatcher, power manager or watcher needed a change.

### Rules

Dependencies win over the clock, the clock wins over a plain release, and force starts now.

| Event | Result |
| --- | --- |
| `task_schedule` sets a planned start ahead on a `queued` row | `hold` / `scheduled` |
| ... on a `manual` or `deps` hold | the reason stays; the planned start applies when that hold ends |
| ... on a claimed, running, done or cancelled row | `'locked'`, nothing changes |
| `task_schedule` clears the planned start or moves it into the past on a `scheduled` hold | `deps` if a dependency is open, else `queued` (+ NOTIFY) |
| `task_release_due()` (every minute, actor `scheduler`) and the planned start has come | `deps` if a dependency is open, else `queued` (+ NOTIFY) |
| last dependency done (trigger) or removed (`task_dep_remove`) while the planned start is ahead | `scheduled` instead of `queued` |
| `task_dep_add` with an open dependency on a `scheduled` row | `deps` |
| `task_release(id, actor)` without force while the planned start is ahead | returns false; a manual hold becomes `scheduled` |
| `task_release(id, actor, true)` | `queued` now, whatever the dependencies and the planned start |
| `task_hold` on a `scheduled` row | `manual` (the timer leaves it alone) |
| `task_work_start` on a `scheduled` row (main agent and owner rows) | `running` now |
| `task_reopen` of a row whose planned start is ahead | `scheduled` |

`task_plan` and `task_enqueue` are unchanged. A client that creates a row with dates calls `task_schedule` in the
same transaction, so a dispatcher never sees the row queued.

### Functions

- `task_schedule(id, actor, changes jsonb) -> text`: keys `start_after` and `due_at` (JSON `null` clears). Returns
  `ok`, `not_found`, `locked`, `invalid:changes`, `invalid:start_after` or `invalid:due_at`. One event row
  (`kind = 'scheduled'`) per changed value; no event when the value is unchanged.
- `task_release_due(actor default 'scheduler') -> integer`: how many rows went to `queued`. Safe to run from more
  than one host at once (`FOR UPDATE SKIP LOCKED`).
- Helpers: `task_wait_reason(id)` (`deps` / `scheduled` / NULL) and `task_time_text(ts)` (`YYYY-MM-DD HH:MI ET`
  for event details). They keep PUBLIC execute because the trigger runs as whoever finishes a task.

Grants: `task_schedule` and `task_release_due` go to `agents` only. Task Desk stays read-only and gets neither.

### Who runs what

- The release timer `task-release-due` on the main agent calls `task_release_due('scheduler')` every minute (task 1513).
  `agent_task_watch` reports a `scheduled` row that is more than 5 minutes late.
- `agent-task add --start-after/--due` and `agent-task schedule` (task 1514) wrap `task_schedule`.
  `agent-task release --force` = start now.
- Task Desk shows the planned start in the state pill ("Scheduled · Tue 10:00") and due/overdue chips (task 1518).
- Notes and comments: "start now" = `release --force`; "move it to Friday 9am" = `agent-task schedule`.

### When to use a planned start instead of a Hermes one-shot

Time-based one-off work is a task row with a planned start, so it shows in Task Desk and runs on the cheapest lane.
A Hermes one-shot cron job is still right when the job needs Hermes itself (the main model with skills, or delivery
to a chat). Such a job names its task (`task 315` in its name or prompt), has
`catch_up: true`, and the task gets a due date.

## 2. Mirror of scheduled jobs (025)

`agent_schedules` has one row per job, keyed by `(host, source, scope, job_key)`:

| source | scope | job_key |
| --- | --- | --- |
| `hermes` | Hermes profile (`''` = default) | Hermes job id |
| `systemd` | `''` | timer unit |
| `systemd-user` | the user | timer unit |
| `launchd` | domain (`system`, `gui`) | label |

The columns are name, schedule (as the source shows it), kind, one_shot, enabled, state, next/last run, last
status/error, failure_streak, prompt, script, skills, deliver, timezone, task_ids and detail, plus the bookkeeping
columns first_seen_at, seen_at, changed_at and removed_at.

- `kind`: `script` (no model), `agent` (a model run every time) or `agent-gated` (the job's monitor runs every
  tick, the model only when its output changed; show it as "wakes on change", never as "a model run every 5 min").
- `task_ids`: tasks named in the job's name or prompt (`task 1477`, `#315`; the same regex as housekeeping's
  `task_ids`).
- `changed_at`: when the definition last changed. Changes in run times don't count.
- `removed_at`: the host answered and the job was gone. The row is kept; it clears if the job comes back.

`agent_schedule_hosts (host, source)` records whether the last read worked: `checked_at`, `ok_at`, `ok`, `error`
and `jobs`. A part-time host that is off keeps its rows as last seen; show them with "as of `ok_at`".

`schedule_sync(host, source, jobs jsonb, error default NULL) -> integer` is the only writer. `jobs` is the full
current list for that host and source (each object needs `job_key` and `name`). `NULL` means the host did not
answer, and only `agent_schedule_hosts` changes.

Grants: `schedule_sync` goes to `agents` only. Agents have no direct writes on the two tables. `taskdesk_app` and
`grafana_ro` get SELECT.

### Collector (tasks 1515 and 1516)

The collector runs on the main agent as a 60 s user timer:
- the main agent's own Hermes jobs every tick (all profiles);
- Hermes cron on the peer agents, the systemd timers of the Linux hosts and the launchd jobs of the Macs, every
  5 minutes over ssh. The hosts polled are the registry's agents and hosts with `schedule_host`.

It skips stock OS timers (apt, logrotate, fstrim, snap, ...). It counts only launchd jobs that have
`StartCalendarInterval` or `StartInterval`, so KeepAlive services are left out. For timers and launchd jobs,
`script` holds the command they run (the service's `ExecStart` argv, or `ProgramArguments`), redacted like prompts
(task 1549); launchd records no next or last run time.

## 3. Scheduled page and Calendar Agenda (tasks 1517, 1518, 2721, 2799)

Both pages are read-only like the rest of Task Desk:
- **`/calendar/agenda`** holds the dated part (the next 14 days of planned starts, due dates, overdue first, one-shot
  jobs, recurring jobs that run less often than daily, and quota resets), grouped by day with one entry per task and
  day (`"09:20, due 23:59"` when both fall on one day), days without entries left out, and the Calendar Show menu and
  lane filter. Daily and more frequent jobs stay in `/scheduled` unless `Routine jobs, every run` is turned on;
- **`/scheduled`** opens with the summary sentence (how many jobs on how many machines, how many failed in the last run
  or that all worked, and a link to `/calendar/agenda`), then one warning line per host and error when a read failed,
  then **Failed** (live, non-paused recurring jobs with `failure_streak > 0`, absent when nothing failed), then
  **By machine** (one `<details>` line per machine showing name, jobs, failed/paused counts when any, and soonest next
  run — all closed at first except when there is only one — opening its jobs with name, schedule, last run and next run,
  without Source or Kind; schedules stay in words where the data has them, and 5-field cron expressions carry their
  words in `title`), and `?removed=1`;
- **`/scheduled/{id}`** shows one job with its Source, Kind, full prompt and linked tasks; for systemd and launchd jobs
  the unit, user or domain and the command instead of the Hermes-only fields (task 1550);
- a "Scheduled jobs" block on each linked task;
- the board card ("starts Tue 10:00" note, "due Fri" / "overdue" chip), the list ("Starts ..." pill, Due column,
  Overdue / Due in 7 days / Scheduled filters) and the task panel's state pill show the dates (task 1518).

Changes go through notes and comments, which the ingest job turns into `agent-task schedule` or `cronjob` calls.
