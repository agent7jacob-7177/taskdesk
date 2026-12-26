-- End-to-end walk seed (task 887): extends the demo data with states the walks need.
-- Loads after db/seed/demo/* (100–800). Uses direct SQL (no pg_temp functions) since
-- pg_temp functions are session-scoped and may not be available when this file loads.
-- Uses only synthetic demo names; nothing from a live database.

-- -------------------------------------------------------------------------- taskdesk project for walk_notes.py
-- walk_notes.py hardcodes P = "taskdesk" as the project key. The demo data doesn't have this project,
-- so we create it here. This is a synthetic project for testing purposes only.
DO $$
DECLARE
BEGIN
  INSERT INTO agent_projects
    (key, name, description, repo, status, created_at, updated_at)
  VALUES
    ('taskdesk', 'Task Desk', 'The Task Desk application itself.', NULL, 'active', now(), now())
  ON CONFLICT (key) DO NOTHING;

  -- Add a task to the taskdesk project so walk_notes.py can find it
  -- The walk_notes.py looks for max(id) from agent_tasks where project = 'taskdesk'
  -- We create a task with id 300 in the taskdesk project
  INSERT INTO agent_tasks
    (id, created_by, assignee, title, brief, project, phase, kind, labels, size, parent_id,
     status, hold_reason, needs, updated_at)
  VALUES
    (300, 'alpha', 'alpha', 'Task Desk: core functionality',
     'The main task for the Task Desk application.',
     'taskdesk', NULL, 'task', '{}', 'S', NULL,
     'queued', NULL, NULL, now())
  ON CONFLICT (id) DO NOTHING;

  -- Add a history event for this task (use ID well above demo's max of 462)
  INSERT INTO agent_task_events
    (id, task_id, actor, kind, detail, at)
  VALUES
    (5001, 300, 'alpha', 'created', 'Task Desk: core functionality', now() - interval '1 day')
  ON CONFLICT DO NOTHING;

  PERFORM setval('agent_tasks_id_seq', GREATEST(COALESCE((SELECT MAX(id) FROM agent_tasks), 300), 301), false);
  PERFORM setval('agent_task_events_id_seq', GREATEST(COALESCE((SELECT MAX(id) FROM agent_task_events), 5001), 5002), false);
END $$;

-- -------------------------------------------------------------------------- queued task with deps
-- The walk selects a todo task ordered by whether it has deps. The demo's queued tasks have no deps,
-- so we add one that waits on another queued task. This gives the walk a task with both
-- Waits on and Blocks in its panel.
--
-- We create task 501 (queued, no deps) that task 502 depends on.
-- 502 will be held with hold_reason = 'deps'.
DO $$
DECLARE
  v_at timestamptz := now() - interval '1 day';
BEGIN
  -- Step 1: insert X (queued, no deps, with a brief)
  INSERT INTO agent_tasks
    (id, created_by, assignee, title, brief, project, phase, kind, labels, size, parent_id,
     status, hold_reason, needs, updated_at)
  VALUES
    (501, 'alpha', 'delta', 'Walk: the blocker task',
     'A queued task that another task depends on, for the walk''s dependency check.',
     'orchard-app', '2 Build', 'task', '{}', 'S', NULL,
     'queued', NULL, NULL, now())
  ON CONFLICT (id) DO NOTHING;

  -- Step 2: insert Y (held by deps on X)
  INSERT INTO agent_tasks
    (id, created_by, assignee, title, brief, project, phase, kind, labels, size, parent_id,
     status, hold_reason, needs, updated_at)
  VALUES
    (502, 'alpha', 'delta', 'Walk: the waiting task',
     'Depends on the blocker task above.',
     'orchard-app', '2 Build', 'task', '{}', 'S', NULL,
     'hold', 'deps', NULL, now())
  ON CONFLICT (id) DO NOTHING;

  -- Insert the dependency: Y depends on X
  INSERT INTO agent_task_deps (task_id, depends_on) VALUES (502, 501)
    ON CONFLICT DO NOTHING;

  -- Insert events for X (created)
  INSERT INTO agent_task_events
    (id, task_id, actor, kind, detail, at)
  VALUES
    (5002, 501, 'alpha', 'created', 'Walk: the blocker task', v_at)
  ON CONFLICT DO NOTHING;

  -- Insert events for Y (created, held)
  INSERT INTO agent_task_events
    (id, task_id, actor, kind, detail, at)
  VALUES
    (5003, 502, 'alpha', 'created', 'Walk: the waiting task', v_at),
    (5004, 502, 'alpha', 'held', 'deps', v_at)
  ON CONFLICT DO NOTHING;

  -- Update sequences
  PERFORM setval('agent_tasks_id_seq', GREATEST(COALESCE((SELECT MAX(id) FROM agent_tasks), 502), 503), false);
  PERFORM setval('agent_task_events_id_seq', GREATEST(COALESCE((SELECT MAX(id) FROM agent_task_events), 5004), 5005), false);
END $$;

-- -------------------------------------------------------------------------- hold_reason = 'scheduled'
-- The walk checks board hold counts for manual, deps, and scheduled.
-- The demo has manual (p_hold => true) and deps (task_plan sets this), but no scheduled.
-- We create a task with status='hold', hold_reason='scheduled', and a future start_after.
DO $$
DECLARE
  v_id bigint := 503;
  v_at timestamptz := now() - interval '30 minutes';
BEGIN
  INSERT INTO agent_tasks
    (id, created_by, assignee, title, brief, project, phase, kind, labels, size, parent_id,
     status, hold_reason, needs, start_after, updated_at)
  VALUES
    (v_id, 'alpha', 'alpha', 'Walk: scheduled hold task',
     'A task that was supposed to start yesterday.',
     'demo-ops', NULL, 'task', '{}', 'S', NULL,
     'hold', 'scheduled', NULL, now() + interval '2 days', v_at)
  ON CONFLICT (id) DO NOTHING;

  -- Insert events (created, scheduled)
  INSERT INTO agent_task_events
    (id, task_id, actor, kind, detail, at)
  VALUES
    (5005, v_id, 'alpha', 'created', 'Walk: scheduled hold task', v_at),
    (5006, v_id, 'alpha', 'scheduled', 'released to its planned start', v_at)
  ON CONFLICT DO NOTHING;

  PERFORM setval('agent_tasks_id_seq', GREATEST(COALESCE((SELECT MAX(id) FROM agent_tasks), v_id), v_id + 1), false);
  PERFORM setval('agent_task_events_id_seq', GREATEST(COALESCE((SELECT MAX(id) FROM agent_task_events), 5006), 5007), false);
END $$;
