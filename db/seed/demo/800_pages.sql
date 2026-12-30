-- Demo data set, part 8 (task 2703): what the pages of docs/PAGES.md need on top of parts 2 to 7: owner tasks that
-- hold up work, quiet and review cards on every machine, leases, a calendar for the next 14 days, one broken rule and
-- the pinned wiki pages. It uses the pg_temp helpers of 200_tasks.sql and 300_notes_attachments.sql. Last file, so that
-- no earlier id moves. Every time is relative to now().

-- ------------------------------------------------------------------------------------------ Tasks: Needs you
DO $$
DECLARE
  r record;
  v_id bigint;
  v_blocked bigint;
  v_att bigint;
  v_at timestamptz;
BEGIN
  -- two of the owner's open items hold up other work
  FOR r IN SELECT * FROM (VALUES
      ('Confirm the new domain name',          'delta', 'website',     '3 Launch', 'S', 'Point the new domain at the site'),
      ('Decide the price of the pro version',  'beta',  'orchard-app', '3 Launch', 'S', 'Write the pro version page')
    ) AS v(waits_on, agent, project, phase, size, title)
  LOOP
    v_blocked := pg_temp.demo_plan(r.agent, r.title, r.project, r.phase, r.size,
                                   p_deps => ARRAY[pg_temp.demo_task(r.waits_on)]);
    PERFORM pg_temp.demo_times(v_blocked, array_fill(now() - interval '2 days', ARRAY[(
      SELECT count(*)::int FROM agent_task_events WHERE task_id = v_blocked)]));
  END LOOP;

  -- one more item for "When you have time", with a brief, a file and a comment
  v_id := pg_temp.demo_plan('owner', 'Approve the cover of the field guide', 'books', '3 Print', 'S',
    E'Two drafts are attached as notes. Pick one, or say what to change.\n\n1. Read the notes.\n'
    || E'2. Write your choice below.\n3. The layout starts after your note.');
  v_at := now() - interval '3 days';
  PERFORM pg_temp.demo_times(v_id, ARRAY[v_at]);
  v_att := task_attach('gamma', v_id, 'file', 'Cover drafts', 'cover-drafts.md', 'text/markdown; charset=utf-8', 200,
                       '401b09930b99771ad12fe1c6b29543914f0a3ccfe144b914cb73cbaa41346c6b', NULL, true);
  UPDATE agent_task_attachments SET added_at = now() - interval '2 days' WHERE id = v_att;
  PERFORM pg_temp.demo_stamp(v_id, NULL, now() - interval '2 days');
  PERFORM pg_temp.demo_note('gamma', 'Draft B reads better at a small size.', NULL, v_id, now() - interval '1 day');

  -- "Coming up for you": the owner's tasks that are not yet due to start
  FOR r IN SELECT * FROM (VALUES
      ('website',     'Read the launch checklist',           3,  4),
      ('orchard-app', 'Try the offline mode on your phone',  7,  8),
      ('weather',     'Choose the winter frost limit',      11, 13)
    ) AS v(project, title, start, due)
  LOOP
    v_id := pg_temp.demo_plan('owner', r.title, r.project, '3 Launch', 'S');
    PERFORM task_schedule(v_id, 'alpha', jsonb_build_object('start_after', pg_temp.demo_at(-r.start, 9),
                                                            'due_at', pg_temp.demo_at(-r.due, 17)));
    PERFORM pg_temp.demo_times(v_id, array_fill(now() - interval '4 days', ARRAY[(
      SELECT count(*)::int FROM agent_task_events WHERE task_id = v_id)]));
  END LOOP;
END $$;

-- ------------------------------------------------------------------- Calendar: starts and due dates, next 14 days
-- Day 2 has more entries than a month cell shows, day 4 a task that starts and is due on one day, and one task starts
-- later today. start / due: days from today.
DO $$
DECLARE
  r record;
  v_id bigint;
  v_start timestamptz;
  c jsonb;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('beta',  'orchard-app', 'Tidy the tree list filters',       NULL::int,  2),
      ('delta', 'website',     'Check the contact form mails',     NULL,       2),
      ('gamma', 'weather',     'Export the winter readings',       2,          NULL),
      ('alpha', 'demo-ops',    'Test the backup on a spare disk',  2,          NULL),
      ('beta',  'books',       'Number the figures',               NULL,       2),
      ('delta', 'weather',     'Publish the monthly rain totals',  4,          4),
      ('gamma', 'demo-app',    'Refresh the sample data',          5,          8),
      ('beta',  'demo-site',   'Update the install page',          9,          12),
      ('delta', 'website',     'Archive the old site',             10,         14),
      ('alpha', 'demo-ops',    'Send the morning note',            0,          NULL)
    ) AS v(agent, project, title, start, due)
  LOOP
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, NULL, 'S');
    -- "today" is halfway between now and midnight, so that it is still today and still to come
    v_start := CASE WHEN r.start = 0 THEN now() + (pg_temp.demo_at(-1, 0) - now()) / 2
                    ELSE pg_temp.demo_at(-r.start, 9) END;
    c := '{}';
    IF r.start IS NOT NULL THEN c := c || jsonb_build_object('start_after', v_start); END IF;
    IF r.due IS NOT NULL THEN c := c || jsonb_build_object('due_at', pg_temp.demo_at(-r.due, 17)); END IF;
    PERFORM task_schedule(v_id, 'alpha', c);
    PERFORM pg_temp.demo_times(v_id, array_fill(now() - interval '1 day', ARRAY[(
      SELECT count(*)::int FROM agent_task_events WHERE task_id = v_id)]));
  END LOOP;
END $$;

-- ------------------------------------------------------------------------------- Live: quiet and review on 3 machines
DO $$
DECLARE
  r record;
  v_main bigint;
  v_id bigint;
  v_run bigint;
BEGIN
  -- quiet: in progress with no sign of life for more than 3 hours, one per machine
  FOR r IN SELECT * FROM (VALUES
      ('alpha', 'demo-ops',  NULL,      'Sort the photo archive',          'local Qwen on alpha', 260),
      ('beta',  'books',     '2 Draft', 'Collect the reader questions',    'local Qwen on beta',  300),
      ('delta', 'weather',   '2 Build', 'Clean up the old sensor logs',    'local Qwen on delta', 345)
    ) AS v(agent, project, phase, title, worker, mins)
  LOOP
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, r.phase, 'S');
    PERFORM task_work_start(v_id, r.agent, r.worker);
    PERFORM pg_temp.demo_times(v_id, ARRAY[now() - make_interval(mins => r.mins + 60),
                                           now() - make_interval(mins => r.mins)]);
    UPDATE agent_tasks SET started_at = now() - make_interval(mins => r.mins),
           progress = jsonb_build_object('lane_reason', 'size S') WHERE id = v_id;
  END LOOP;

  -- back for review: the lane's copy is done, the main task is still open (700_live.sql has the first one)
  FOR r IN SELECT * FROM (VALUES
      ('delta', 'weather',  'Add a wind direction arrow',  'demo-nfs-01', 55, 24),
      ('alpha', 'website',  'Shrink the header images',    'demo-gpu-01', 70, 41)
    ) AS v(agent, project, title, machine, started, ended)
  LOOP
    v_main := pg_temp.demo_plan('alpha-main', r.title, r.project, '2 Build', 'S');
    PERFORM pg_temp.demo_times(v_main, ARRAY[now() - interval '2 hours']);
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, '2 Build', 'S', p_parent => v_main);
    PERFORM pg_temp.demo_finish(v_id, 'local Qwen on ' || r.agent, NULL, now() - make_interval(mins => r.started),
                                now() - make_interval(mins => r.ended), 'Done: ' || lower(r.title) || '.');
    v_run := run_begin(v_id, r.agent, 'local Qwen on ' || r.agent, r.machine, '{}'::jsonb);
    PERFORM run_end(v_run, r.agent, 'done', '{}'::jsonb);
    UPDATE agent_task_runs SET started_at = now() - make_interval(mins => r.started),
           ended_at = now() - make_interval(mins => r.ended)
     WHERE id = v_run;
  END LOOP;
END $$;

-- ------------------------------------------------------------------------------ Live: what the machines hold
INSERT INTO resources (key, kind, host, description, max_hold_s) VALUES
  ('model:demo-gpu-01',     'model', 'demo-gpu-01',     'The local model on demo-gpu-01',     86400),
  ('model:demo-compute-01', 'model', 'demo-compute-01', 'The local model on demo-compute-01', 86400),
  ('sim:demo-compute-01',   'sim',   'demo-compute-01', 'Phone simulator on demo-compute-01', 86400);

DO $$
DECLARE
  r record;
  v bigint;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('model:demo-gpu-01',     'alpha', 'the local model is loaded', 600),
      ('model:demo-compute-01', 'beta',  'the local model is loaded', 420),
      ('sim:demo-compute-01',   'beta',  'offline sync tests',        35)
    ) AS v(resource, agent, why, mins)
  LOOP
    SELECT x.id INTO v FROM res_request(r.resource, r.agent, r.agent || ':demo', r.why, p_ttl_s => 86400) x;
    UPDATE resource_requests SET requested_at = now() - make_interval(mins => r.mins),
           granted_at = now() - make_interval(mins => r.mins) WHERE id = v;
    UPDATE resource_events SET at = now() - make_interval(mins => r.mins) WHERE request_id = v;
  END LOOP;
END $$;

-- ------------------------------------------------------------------------- Live: one broken rule (R2, no evidence)
DO $$
DECLARE
  v bigint;
BEGIN
  v := pg_temp.demo_plan('gamma', 'Tune the chart colours by hand', 'weather', '2 Build', 'XS');
  PERFORM task_work_start(v, 'gamma', 'Gemini on gamma');
  PERFORM task_finish(v, 'gamma', 'done', 'Changed the colours on the screen itself.', NULL, NULL);
  PERFORM pg_temp.demo_times(v, ARRAY[pg_temp.demo_at(2, 9), pg_temp.demo_at(2, 10), pg_temp.demo_at(2, 11)]);
  UPDATE agent_tasks SET started_at = pg_temp.demo_at(2, 10) WHERE id = v;
END $$;

-- The rules about finished work count from this day on (no row: they count nothing).
INSERT INTO entity_settings (key, value, note) VALUES
  ('rules_since', to_char(pg_temp.demo_at(2, 0) AT TIME ZONE 'America/New_York', 'YYYY-MM-DD'),
   'rules about finished work count from this day'),
  ('rules_v3_since', to_char(pg_temp.demo_at(2, 0) AT TIME ZONE 'America/New_York', 'YYYY-MM-DD'),
   'the review rule (R11) counts tasks finished from this day');

-- ------------------------------------------------------------------------------ Wiki: the pages kept at hand
-- The pages are in wiki/ next to this file; tests/e2e/preview.py makes a git repository of them.
INSERT INTO entity_settings (key, value, note) VALUES
  ('wiki_pins', E'orchard/release-plan.md\nweather/station.md\nguides/backups.md', 'Wiki pages shown under Pinned');
