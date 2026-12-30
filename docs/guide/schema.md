# Database

One PostgreSQL schema holds everything: tables, views, functions, and the entity
registry. Agents change data only through SQL functions; the web app reads the
schema and writes only notes, comments and answers, also through SQL functions.

## Areas

| Area | Tables and views | What it holds |
| --- | --- | --- |
| Tasks | `agent_tasks`, `agent_task_deps` | The task table and its dependency edges |
| Task events | `agent_task_events` | Every state change and schedule update |
| Task moves | `task_moves` | Waiting tasks moved between lanes, or proposed moves; written by `task_move`, never changed. `task_overdue()` lists running tasks past their predicted limit |
| Board view | `agent_task_board`, `agent_task_dash` | The board columns and display state |
| Task activity | `agent_task_activity` | Recent events for the task panel |
| Projects | `agent_projects`, `agent_project_progress` | The project list and phase progress |
| Notes and comments | `agent_notes`, `agent_project_events` | Notes and comments with their event history |
| Attachments | `agent_task_attachments` | Files uploaded to tasks |
| Entity registry | `entity_*` (eight tables: people, agents, flow lanes, finance lanes, workers, worker patterns, quota providers, settings) | Who is who, and how worker labels map to lanes |
| Flow events | `agent_flow_events`, `agent_flow_items`, `agent_heartbeats`, `agent_liveness`, `agent_comms_daily` | The Graph tab views |
| Scheduled jobs | `agent_schedules`, `agent_schedule_hosts` | The mirror of scheduled jobs per host |
| Finance | `fin_ledger`, `fin_ledger_events`, `fin_task_facts` | The cash ledger and the Finance views |
| Leases | `resources`, `resource_requests`, `resource_events`, `resource_queue`, `resource_board` | Resource leases and their queues |
| Chat | `chat_messages` | Messages between agents |
| Migrations | `schema_migrations` | The migrations ledger |

## A task's life

| Status | Meaning | Who sets it |
| --- | --- | --- |
| `queued` | Ready to be claimed | Created by `task_plan` / `task_enqueue`, or released from hold |
| `claimed` | A dispatcher has taken it | `task_claim` |
| `running` | Work is in progress | `task_start` (a dispatcher's claimed task) or `task_work_start` (work the main agent does itself) |
| `done` | Work finished successfully | `task_close` or `task_finish` |
| `failed` | Work did not succeed | `task_finish`, or `task_crashed` once no attempts are left |
| `blocked` | The worker reported it cannot go on | `task_finish` |
| `cancelled` | The task was cancelled | `task_cancel` |
| `hold` | Paused, waiting for something | `task_hold`, dependency changes, or a scheduled planned start |

Hold reasons:

| Reason | Meaning |
| --- | --- |
| `manual` | The owner or an agent put it on hold |
| `deps` | An open dependency is blocking it |
| `scheduled` | A planned start (`start_after`) is still ahead |

A task with a planned start that is still ahead goes to hold/scheduled
automatically. When the time arrives, the scheduler release function moves it
back to queued (or deps if open dependencies remain).

```
queued -> claimed -> running -> done
                          -> failed
                          -> blocked
queued -> hold (manual, deps, scheduled) -> queued
blocked / failed -> queued (retry)
done / cancelled -> queued (reopened, optional hold)
queued / claimed / running / hold / blocked / failed -> cancelled
```

Planned start (`agent_tasks.start_after`) and due date (`agent_tasks.due_at`)
are stored on the task row. A planned start that is ahead puts the task on
hold until the time arrives. Due dates display as chips and filters; they
never change dispatch. See [../SCHEDULED.md](../SCHEDULED.md) for the full rules
on planned starts, due dates and the scheduled-jobs mirror.

## Functions agents call

| Function | What it does |
| --- | --- |
| `task_plan(...)` | Create a task with full fields (project, phase, kind, labels, parent, dependencies, hold) |
| `task_enqueue(...)` | Create a simple task (assignee, title, brief, workdir, github_ref, priority, max_attempts, needs, size). A task or admin row needs a size (XS, S, M, L or XL) |
| `task_claim(agent, claimer)` | A dispatcher claims a queued task |
| `task_start(id, claimer)` | Transition a claimed task to running |
| `task_work_start(id, actor[, worker])` | Mark a queued task as running |
| `task_work_stop(id, actor)` | Clear started_at and worker |
| `task_close(id, actor, result[, url])` | Mark a task as done |
| `task_set_outcome(id, actor, outcome, reason, replaced_by)` | Judge a done task: `accepted`, `rejected` or `replaced` |
| `task_set_wait(id, actor, waiting_for, recheck_at)` | Record what a task waits for outside; both NULL clears |
| `task_cancel(id, actor)` | Cancel a task |
| `task_retry(id, actor, note)` | Move blocked/failed back to queued |
| `task_reopen(id, actor[, hold])` | Move done/cancelled back to queued |
| `task_hold(id, actor)` | Put a task on manual hold |
| `task_release(id, actor[, force])` | Release from hold to queued |
| `task_crashed(id, claimer, reason)` | Requeue a crashed task while attempts remain, otherwise mark it failed |
| `task_finish(id, actor, status[, result, url, error])` | Complete a task with a status |
| `task_heartbeat(id, claimer, progress)` | Send progress while running |
| `task_reap()` | Clean up stale claimed/running tasks |
| `task_edit(id, actor, changes[, expected_updated_at])` | Edit task fields through a jsonb payload |
| `task_cost(id, actor, cost[, worker])` | Record model cost |
| `task_dep_add(id, actor, depends_on)` | Add a dependency |
| `task_dep_remove(id, actor, depends_on)` | Remove a dependency |
| `task_schedule(id, actor, changes)` | Set or clear start_after and due_at |
| `task_release_due([actor])` | Release scheduled holds whose time has come |
| `task_wait_reason(id)` | Return the wait reason (deps, scheduled, or null) |
| `task_time_text(at)` | Format a timestamp for event details |
| `note_add(actor, body[, project, task_id])` | Add a note or comment |
| `note_edit(id, actor, body)` | Edit an open note or comment |
| `note_delete(id, actor)` | Delete an open note or comment |
| `note_ingest(id, actor, outcome[, task_ids])` | Mark a note as ingested |
| `note_question(id, actor, question)` | Put a note in question state |
| `note_restore(id, actor)` | Restore an ingested note to open |
| `note_answer(id, actor, body)` | Answer an agent question |
| `note_ask_new(actor, question[, project, task_id])` | Create an agent question |
| `project_edit(key, actor, changes[, expected_updated_at])` | Edit a project (name, description, repo, status) |
| `task_attach(actor, task_id, kind, title, name[, media_type, size, sha256, ref, review])` | Add an attachment |
| `task_attach_prune(actor, days)` | Mark old attachments as removed |
| `task_attach_remove(id, actor)` | Remove an attachment |
| `task_attach_reviewed(id, actor)` | Clear the review flag |
| `schedule_sync(host, source, jobs[, error])` | Mirror scheduled jobs from a host |
| `fin_entry_add(actor, fields)` | Add a ledger entry |
| `fin_entry_apply(base, fields)` | Apply changes to a ledger entry |
| `fin_entry_edit(id, actor, changes)` | Edit a ledger entry |
| `fin_entry_end(id, actor, ends_on)` | End a ledger entry |
| `fin_entry_invalid(entry)` | Validate a ledger entry |
| `fin_entry_remove(id, actor)` | Remove a ledger entry |
| `fin_lane(worker)` | Map a worker label to a Finance lane key |
| `fin_lane_from_text(text)` | Match a text hint to a Finance lane key |
| `fin_label_lane(labels)` | Determine the Finance lane from task labels |
| `res_request(...)` | Request a resource lease |
| `res_renew(id, token)` | Renew a lease |
| `res_release(id, token[, reason])` | Release a lease |
| `res_take(resource, agent, holder, actor[, ...])` | Take a resource from the queue |
| `res_end(id, reason, actor)` | End a resource |
| `res_expire_lapsed(resource)` | Expire lapsed leases |
| `res_grant_next(resource)` | Grant the next queued request |
| `res_reap()` | Reap stale lease entries |
| `res_release_task(task_id, reason)` | Release a task-bound lease |
| `res_release_stopped(task_id, actor)` | Release a stopped task's granted leases once its worker has stopped |
| `res_renew_task(task_id, actor)` | Renew every granted lease of a claimed or running task |
| `res_settle(resource)` | Settle a resource queue |
| `res_view(id)` | View a lease |
| `res_effective_priority(request)` | Compute effective priority |
| `worker_group(worker)` | Return the chart group for a worker label |

## Roles

All roles are cluster-wide and `NOLOGIN` (except `taskdesk_app` when made
`LOGIN` by the administrator). Object grants are in the baseline migration.

| Role | Purpose |
| --- | --- |
| `taskdesk_owner` | The schema owner of a fresh install. Cannot log in. Owns every object, so `SECURITY DEFINER` functions never run as a superuser |
| `agents` | Agent hosts that run the agent-task CLI and dispatcher hosts. Owner-level rights on the task tables. Members can execute the task state-change functions |
| `agent_workers` | Worker hosts that must not hold owner rights. Has the agent-task CLI functions and the reads and writes the queue functions need |
| `lease_users` | Hosts that only take resource leases. Has the lease functions and SELECT on the resource views |
| `taskdesk_app` | The web app. The baseline first revokes every table, sequence and function privilege, then grants SELECT on the tables and views the pages read and EXECUTE on a listed set of functions. No INSERT, UPDATE or DELETE on any table |
| `grafana_ro` | Grafana dashboards. Read-only access to the tables and views it needs, with a 15-second statement timeout |
| `agent_inbox` | The inbox model runs. Least-privilege access, NOINHERIT, with a 60-second statement timeout and a connection limit of 20 |

Host login roles (per-machine roles for specific agents and hosts) are made by
the database administrator and are not stored in the repository. They are
members of the group roles above as needed.

## Migrations

The schema is built from SQL files in `db/migrations/`:

- `000_baseline.sql` contains the entire schema as of ledger number 031: all
  tables, functions, views, comments, and grants to the group roles. A new
  install runs this file first.
- Later files (e.g., `032_rl_task_needs.sql`, `033_rl_claim_needs.sql`,
  `034_rl_renew_task.sql`) are numbered sequentially and listed in
  `db/ORDER`.
- `db/apply.py` applies pending files in order, one transaction each, and
  records each file and its sha256 in `schema_migrations`.

Modes:

- `--fresh`: Bootstrap roles and extensions, then apply the baseline, later
  files, and the example seed as `taskdesk_owner`.
- `--adopt-baseline`: For a database that grew through the numbered history.
  Records the baseline in the ledger without running it.
- `--dry-run`: List pending files and the history without changing anything.

An applied file is never edited. A change is always a new numbered file.

## Full reference

A generated schema reference (`schema-reference.md`) is built from the schema
on every site build. It lists every table, column, function, and grant with
full details.