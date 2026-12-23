-- bootstrap_roles.sql (tasks 1453, 1656): the cluster roles Task Desk grants to. Group roles first, then the
-- generic roles; all NOLOGIN, none named after a person or a host (docs/ENTITIES.md section d). Rerunnable: every
-- CREATE ROLE is guarded, every GRANT and ALTER ROLE repeats harmlessly.
--
-- Needs a role with CREATEROLE (CI's postgres user, or the cluster superuser). Roles are cluster-wide: this runs
-- once per cluster, not per schema. apply.py --fresh runs it first unless --skip-roles is given; deploy/setup.sh
-- calls apply.py. No passwords and no secrets here: logins are made afterwards (setup.sh gives taskdesk_app LOGIN
-- and a password; agent hosts get their own login roles as members of a group, see README "First-time setup").
--
--   taskdesk_owner owns every Task Desk object of a fresh install (apply.py --fresh builds under SET ROLE to it), so
--                  the SECURITY DEFINER functions never run with a superuser's rights. NOLOGIN, no other attribute
--   agents         agent hosts that run the agent-task CLI and dispatchers; owner-level rights on the task tables
--   agent_workers  worker hosts that must not hold owner rights: the queue, note and CLI functions they call and
--                  the task-table rights the queue functions need (they run with the caller's rights)
--   lease_users    hosts that only take resource leases (res_request, res_renew, res_release, res_take)
--   taskdesk_app   the web app: reads the tables, writes only through task_* / note_* functions
--   grafana_ro     dashboards: read-only
--   agent_inbox    inbox model runs: least privilege, NOINHERIT
-- The object grants for all of them are at the end of db/migrations/000_baseline.sql.

DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['taskdesk_owner', 'agents', 'agent_workers', 'lease_users', 'taskdesk_app', 'grafana_ro',
                     'agent_inbox'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN', r);
    END IF;
  END LOOP;
END $$;

-- Role settings.
ALTER ROLE grafana_ro SET default_transaction_read_only = on;
ALTER ROLE grafana_ro SET statement_timeout = '15s';
ALTER ROLE agent_inbox NOINHERIT;
ALTER ROLE agent_inbox CONNECTION LIMIT 20;
ALTER ROLE agent_inbox SET statement_timeout = '60s';
DO $$
BEGIN
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO agent_inbox', current_database());
END $$;

-- agent_workers: the functions a worker host calls (the dispatcher's queue calls, progress notes, cost, and the
-- agent-task CLI's attach / detach / ask / note-ingest) and the reads and task-table writes they need. The same set
-- is granted in 000_baseline.sql; this block repeats it for a database built before the group existed (an owner
-- without CREATEROLE ran apply.py, an administrator creates the roles afterwards and reruns this file with
-- search_path set to the Task Desk schema). It does nothing before the schema exists, as in apply.py --fresh.
-- tests/test_db_apply.py checks that this set and the baseline's agent_workers block stay equal.
DO $$
BEGIN
  IF to_regclass('agent_tasks') IS NULL THEN
    RETURN;
  END IF;
  GRANT EXECUTE ON FUNCTION
    task_claim(text, text),
    task_start(bigint, text),
    task_heartbeat(bigint, text, jsonb),
    task_crashed(bigint, text, text),
    task_finish(bigint, text, text, text, text, text),
    task_enqueue(text, text, text, text, text, text, integer, integer, text[], text, text, text),
    task_reap(),
    task_cost(bigint, text, numeric, text),
    note_add(text, text, text, bigint),
    note_ingest(bigint, text, text, bigint[]),
    task_attach(text, bigint, text, text, text, text, bigint, text, text, boolean),
    task_attach_remove(bigint, text),
    task_attach_reviewed(bigint, text),
    note_ask_new(text, text, text, bigint)
    TO agent_workers;
  GRANT SELECT ON agent_projects, agent_task_activity, agent_task_board, agent_task_dash,
                  agent_task_attachments, agent_notes, agent_project_progress TO agent_workers;
  -- agent_task_dash reads the registry through worker_group() and fin_lane(), with the caller's rights
  IF to_regclass('entity_settings') IS NOT NULL THEN
    GRANT SELECT ON entity_agents, entity_fin_lanes, entity_flow_lanes, entity_people, entity_quota_providers,
                    entity_settings, entity_worker_patterns, entity_workers TO agent_workers;
  END IF;
  GRANT SELECT, INSERT, UPDATE ON agent_tasks, agent_task_events, agent_task_deps TO agent_workers;
  GRANT SELECT, USAGE ON SEQUENCE agent_tasks_id_seq, agent_task_events_id_seq TO agent_workers;
END $$;
