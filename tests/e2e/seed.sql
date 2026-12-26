-- What the browser walks (walk.py, walk_notes.py) need and the demo data (db/seed/demo/) lacks (task 887).
-- Load it once, after the demo data, into a throwaway database only: psql -v ON_ERROR_STOP=1 -d "$DSN" -f tests/e2e/seed.sql
-- It is not part of the demo data: the preview and the docs site's pictures do not show these rows.
-- Made with the functions agents use, so states and history agree. Demo names only, nothing from a real installation.
DO $$
DECLARE
  blocker bigint;
  v_id bigint;
  v_end timestamptz;
  n integer;
BEGIN
  IF EXISTS (SELECT 1 FROM agent_projects WHERE key = 'taskdesk') THEN
    RAISE EXCEPTION 'the walk seed is loaded already, or this is not a database with the demo data only';
  END IF;

  -- The project walk_notes.py works on, with an open task: its notes, its question and the comment are made by the walk.
  INSERT INTO agent_projects (key, name, description, status)
  VALUES ('taskdesk', 'Task Desk', 'The project the notes walk writes on.', 'active');
  PERFORM task_plan(p_created_by => 'alpha', p_assignee => 'delta', p_title => 'Walk: a task to comment on',
                    p_brief => 'The notes walk opens this task and comments on it.', p_project => 'taskdesk',
                    p_size => 'S');

  -- A To do task that another one waits for: the walk opens it for "Waits on" and "Blocks". The demo's To do tasks
  -- have no dependencies. The second task is held (hold_reason deps).
  blocker := task_plan(p_created_by => 'alpha', p_assignee => 'delta', p_title => 'Walk: the task that comes first',
                       p_brief => 'Another task waits for this one.', p_project => 'orchard-app',
                       p_phase => '2 Build', p_size => 'S');
  PERFORM task_plan(p_created_by => 'alpha', p_assignee => 'delta', p_title => 'Walk: the task that waits',
                    p_brief => 'Starts when the first one is done.', p_project => 'orchard-app',
                    p_phase => '2 Build', p_size => 'S', p_depends_on => ARRAY[blocker]);

  -- Finished tasks last month, on the 10th to the 13th at noon: the walk opens a counted day of last month's calendar,
  -- and the demo data goes back two weeks only.
  FOR n IN 1..4 LOOP
    v_end := (date_trunc('month', now() AT TIME ZONE 'America/New_York') - interval '1 month'
              + make_interval(days => 8 + n, hours => 12)) AT TIME ZONE 'America/New_York';
    v_id := task_plan(p_created_by => 'alpha', p_assignee => 'delta', p_title => 'Walk: finished last month, ' || n,
                      p_brief => 'A finished task for the calendar.', p_project => 'demo-ops', p_size => 'S');
    PERFORM task_work_start(v_id, 'delta', 'local Qwen on delta');
    PERFORM task_finish(v_id, 'delta', 'done', 'Done.', 'https://example.com/demo-ops/pull/' || v_id, NULL);
    UPDATE agent_task_events SET at = v_end - CASE kind WHEN 'done' THEN interval '0' ELSE interval '20 minutes' END
     WHERE task_id = v_id;
    UPDATE agent_tasks SET created_at = v_end - interval '20 minutes', started_at = v_end - interval '20 minutes',
           updated_at = v_end WHERE id = v_id;
  END LOOP;

  -- The clock wall's top left corner at 1512x982 has room for about ten characters; "alpha · main" has twelve.
  UPDATE entity_agents SET label = 'alpha' WHERE key = 'alpha-main';
END $$;
