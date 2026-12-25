-- Demo data set, part 7: the last hour, for the Live flow page (/live). Two tasks finished with a pull request and
-- one handed back for review. Running and waiting work is in 200_tasks.sql, whose pg_temp helpers this file uses.
-- Every time is relative to now(). Last file, so that no earlier id moves.
DO $$
DECLARE
  r record;
  v_main bigint;
  v_id bigint;
  v_run bigint;
BEGIN
  -- the main lane hands this one out; its lane copy is done and the main task is still open
  v_main := pg_temp.demo_plan('alpha-main', 'Add a print view for the tree list', 'orchard-app', '2 Build', 'S');
  PERFORM pg_temp.demo_times(v_main, ARRAY[now() - interval '90 minutes']);

  FOR r IN SELECT * FROM (VALUES
      ('delta', 'website',     '2 Build', 'S', 'Shorten the footer links',           'demo-nfs-01',     false, 48, 31),
      ('gamma', 'weather',     '2 Build', 'S', 'Label the axes of the rain chart',   'demo-compute-01', false, 37, 14),
      ('beta',  'orchard-app', '2 Build', 'S', 'Add a print view for the tree list', 'demo-compute-01', true,  26,  6)
    ) AS v(agent, project, phase, size, title, machine, is_copy, started, ended)
  LOOP
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, r.phase, r.size,
                              p_parent => CASE WHEN r.is_copy THEN v_main END);
    PERFORM pg_temp.demo_finish(v_id, 'local Qwen on ' || r.agent, NULL, now() - make_interval(mins => r.started),
                                now() - make_interval(mins => r.ended), 'Done: ' || lower(r.title) || '.');
    v_run := run_begin(v_id, r.agent, 'local Qwen on ' || r.agent, r.machine, '{}'::jsonb);
    PERFORM run_end(v_run, r.agent, 'done', '{}'::jsonb);
    UPDATE agent_task_runs SET started_at = now() - make_interval(mins => r.started),
           ended_at = now() - make_interval(mins => r.ended)
     WHERE id = v_run;
  END LOOP;
END $$;
