-- Demo data set, part 2: tasks, their history, dependencies, costs and run records.
-- Rows are made with the SQL functions agents use (task_plan, task_work_start, task_finish, ...), so events and
-- states are consistent. The functions stamp now(); pg_temp.demo_times() then moves each row back in time.
-- Task ids are fixed: the sequence starts at 100, and the first eight rows below are the anchored stories.
-- The helper functions live in this session: run the files through db/apply.py, not one psql call per file.

SELECT setval(pg_get_serial_sequence('agent_tasks', 'id'), 99, true);

-- A local (Eastern) time of day, p_days days ago.
CREATE FUNCTION pg_temp.demo_at(p_days integer, p_hour numeric) RETURNS timestamptz LANGUAGE sql STABLE AS $$
  SELECT (date_trunc('day', now() AT TIME ZONE 'America/New_York') - make_interval(days => p_days)
          + make_interval(mins => round(p_hour * 60)::int)) AT TIME ZONE 'America/New_York'
$$;

-- A time today between local midnight and now: fraction 1 is now.
CREATE FUNCTION pg_temp.demo_today(p_fraction numeric) RETURNS timestamptz LANGUAGE sql STABLE AS $$
  SELECT pg_temp.demo_at(0, 0) + (now() - pg_temp.demo_at(0, 0)) * p_fraction::float8
$$;

-- Give the events of a task these times, oldest event first. The count must match, so a change in what a function
-- records shows up here and not as a wrong history.
CREATE FUNCTION pg_temp.demo_times(p_id bigint, p_times timestamptz[]) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  n integer;
BEGIN
  SELECT count(*) INTO n FROM agent_task_events WHERE task_id = p_id;
  IF n <> cardinality(p_times) THEN
    RAISE EXCEPTION 'demo_times: task % has % events, % times given', p_id, n, cardinality(p_times);
  END IF;
  UPDATE agent_task_events e SET at = p_times[x.rn]
    FROM (SELECT id, row_number() OVER (ORDER BY id) AS rn FROM agent_task_events WHERE task_id = p_id) x
   WHERE e.id = x.id;
  UPDATE agent_tasks SET created_at = p_times[1], updated_at = p_times[cardinality(p_times)] WHERE id = p_id;
END $$;

CREATE FUNCTION pg_temp.demo_plan(p_assignee text, p_title text, p_project text, p_phase text, p_size text,
                                  p_brief text DEFAULT NULL, p_labels text[] DEFAULT '{}', p_parent bigint DEFAULT NULL,
                                  p_deps bigint[] DEFAULT '{}', p_hold boolean DEFAULT false, p_kind text DEFAULT 'task',
                                  p_priority integer DEFAULT 0, p_by text DEFAULT 'alpha') RETURNS bigint
LANGUAGE sql AS $$
  SELECT task_plan(p_created_by => p_by, p_assignee => p_assignee, p_title => p_title,
                   p_brief => coalesce(p_brief, p_title || '.' || E'\n\n' || 'Done when the change is reviewed and '
                              || 'the result is linked here.'),
                   p_project => p_project, p_phase => p_phase, p_kind => p_kind, p_labels => p_labels,
                   p_size => p_size, p_parent_id => p_parent, p_depends_on => p_deps, p_hold => p_hold,
                   p_priority => p_priority)
$$;

-- A finished row: started, finished (after one failed attempt when p_retry), with worker, cost, reason, link and, for
-- Claude lanes, a run record.
CREATE FUNCTION pg_temp.demo_finish(p_id bigint, p_worker text, p_cost numeric, p_started timestamptz,
                                    p_ended timestamptz, p_result text, p_retry boolean DEFAULT false) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  t agent_tasks;
  v_actor text;
  v_created timestamptz;
  v_before integer;
  v_times timestamptz[];
  v_run bigint;
BEGIN
  SELECT * INTO t FROM agent_tasks WHERE id = p_id;
  v_actor := t.assignee;
  -- most rows were written hours before they started, every sixth one more than a week before ("carried over")
  v_created := p_started - CASE WHEN p_id % 6 = 0 THEN make_interval(days => 8)
                                ELSE make_interval(mins => 30 + (p_id % 7)::int * 45) END;
  SELECT count(*) INTO v_before FROM agent_task_events WHERE task_id = p_id;
  PERFORM task_work_start(p_id, v_actor, p_worker);
  IF p_retry THEN
    PERFORM task_finish(p_id, v_actor, 'failed', NULL, NULL, 'the checks did not pass');
    PERFORM task_retry(p_id, 'alpha', 'Fix the failing check first.');
    PERFORM task_work_start(p_id, v_actor, p_worker);
  END IF;
  PERFORM task_finish(p_id, v_actor, 'done', p_result,
                      'https://example.com/' || coalesce(t.project, 'work') || '/pull/' || (p_id - 60), NULL);
  PERFORM task_cost(p_id, v_actor, p_cost, p_worker);
  v_times := array_fill(v_created, ARRAY[v_before]);
  IF p_retry THEN
    v_times := v_times || ARRAY[p_started - interval '50 minutes', p_started - interval '30 minutes',
                                p_started - interval '10 minutes', p_started, p_ended];
  ELSE
    v_times := v_times || ARRAY[p_started, p_ended];
  END IF;
  PERFORM pg_temp.demo_times(p_id, v_times);
  UPDATE agent_tasks
     SET started_at = p_started,
         progress = CASE WHEN p_worker LIKE 'Claude%' OR p_worker LIKE 'alpha %'
                         THEN jsonb_build_object('lane_reason', 'size ' || t.size) ELSE '{}'::jsonb END
   WHERE id = p_id;
  IF p_worker LIKE 'Claude%' THEN
    v_run := run_begin(p_id, v_actor, p_worker, 'omega', jsonb_build_object(
      'used_model', CASE WHEN p_worker LIKE '%Opus' THEN 'opus' ELSE 'sonnet' END, 'used_thinking', 'medium'));
    PERFORM run_end(v_run, v_actor, 'done', jsonb_build_object(
      'tokens_input', 40000 + p_id * 310, 'tokens_output', 6000 + p_id * 53));
    UPDATE agent_task_runs SET started_at = p_started, ended_at = p_ended WHERE id = v_run;
  END IF;
END $$;

-- ---------------------------------------------------------------------------------------------- anchored stories
DO $$
DECLARE
  epic bigint;       -- 100
  fmt bigint;        -- 101
  sync bigint;       -- 102  anchor: task
  conflict bigint;   -- 103
  help bigint;       -- 104
  ask bigint;        -- 105  anchor: question task
  asked bigint;      -- 106  an answered question
  fin bigint;        -- 107  the Finance epic (setting finance_epic)
  release bigint;
  t_fmt_done timestamptz := now() - interval '3 days 4 hours';
BEGIN
  epic := pg_temp.demo_plan('alpha', 'Orchard app: offline mode', 'orchard-app', '2 Build', NULL,
    'Everything the app needs to work with no network. Split into child tasks.', p_kind => 'epic', p_by => 'owner');
  fmt := pg_temp.demo_plan('beta', 'Design the sync format', 'orchard-app', '1 Design', 'M', p_labels => '{design}',
    p_parent => epic);
  sync := pg_temp.demo_plan('beta', 'Add offline sync to the Orchard app', 'orchard-app', '2 Build', 'L',
    'Queue changes on the phone and send them when the network is back.', p_parent => epic, p_deps => ARRAY[fmt],
    p_priority => 2);
  conflict := pg_temp.demo_plan('delta', 'Offline sync: conflict screen', 'orchard-app', '2 Build', 'M',
    p_parent => epic, p_deps => ARRAY[sync]);
  help := pg_temp.demo_plan('gamma', 'Write the offline help page', 'orchard-app', '3 Launch', 'S', p_labels => '{docs}',
    p_parent => epic, p_deps => ARRAY[conflict]);
  ask := pg_temp.demo_plan('alpha', 'Choose how long queued changes are kept', 'orchard-app', '2 Build', 'S',
    p_parent => epic, p_hold => true);
  asked := pg_temp.demo_plan('gamma', 'Pick the chart style for the dashboard', 'weather', '2 Build', 'S',
    p_hold => true);
  fin := pg_temp.demo_plan('alpha', 'Finance: keep costs in view', 'demo-ops', NULL, NULL,
    'Comment "apply N" here to take a suggestion of the Finance Planned page.', p_kind => 'epic', p_by => 'owner');
  release := pg_temp.demo_plan('alpha', 'Offline mode release checklist', 'orchard-app', '3 Launch', 'S',
    p_parent => epic, p_deps => ARRAY[sync, ask]);

  PERFORM pg_temp.demo_times(epic, ARRAY[now() - interval '12 days']);
  -- chain: format -> sync -> conflict screen -> help page. Finishing the format releases the sync row.
  PERFORM pg_temp.demo_finish(fmt, 'Claude Code Sonnet', 1.42, t_fmt_done - interval '2 hours', t_fmt_done,
                              'Format written down: one operation per change, versions checked by the server.');
  PERFORM task_edit(sync, 'alpha', jsonb_build_object('priority', 3, 'labels', jsonb_build_array('mobile')));
  PERFORM task_work_start(sync, 'beta', 'Claude Code Opus');
  PERFORM task_heartbeat(sync, 'beta', '{"state": "writing tests", "lane_reason": "size L"}');
  PERFORM task_heartbeat(sync, 'beta', '{"state": "running tests", "lane_reason": "size L"}');
  -- created, held, released, edited, started, state, state
  PERFORM pg_temp.demo_times(sync, ARRAY[now() - interval '6 days', now() - interval '6 days', t_fmt_done,
                                         now() - interval '2 days', now() - interval '5 hours',
                                         now() - interval '3 hours', now() - interval '25 minutes']);
  UPDATE agent_tasks SET started_at = now() - interval '5 hours', heartbeat_at = now() - interval '2 minutes',
         lease_until = now() + interval '8 minutes' WHERE id = sync;
  PERFORM pg_temp.demo_times(conflict, ARRAY[now() - interval '6 days', now() - interval '6 days']);
  PERFORM pg_temp.demo_times(help, ARRAY[now() - interval '6 days', now() - interval '6 days']);
  PERFORM pg_temp.demo_times(ask, ARRAY[now() - interval '2 days', now() - interval '2 days']);
  PERFORM pg_temp.demo_times(asked, ARRAY[now() - interval '4 days', now() - interval '4 days']);
  PERFORM pg_temp.demo_times(fin, ARRAY[now() - interval '13 days']);
  PERFORM pg_temp.demo_times(release, ARRAY[now() - interval '2 days', now() - interval '2 days']);
  PERFORM task_schedule(release, 'alpha', jsonb_build_object('due_at', pg_temp.demo_at(-9, 17)));
  UPDATE agent_task_events SET at = now() - interval '2 days' WHERE task_id = release AND kind = 'scheduled';

  UPDATE entity_settings SET value = fin::text WHERE key = 'finance_epic';
END $$;

-- ---------------------------------------------------------------------------------------------- finished work
-- w (worker): QA/QB/QG/QD = local Qwen on alpha/beta/gamma/delta, S = Claude Code Sonnet, O = Claude Code Opus,
-- M = alpha main (Opus), G = Gemini on gamma, J = the owner. flag: retry, verdict (a review with a VERDICT line),
-- plan (parent of the next two rows), before (older Field guide rows), today.
DO $$
DECLARE
  r record;
  n integer := 0;
  v_id bigint;
  v_plan bigint;
  v_children integer := 0;
  v_worker text;
  v_agent text;
  v_cost numeric;
  v_start timestamptz;
  v_end timestamptz;
  v_day integer;
  v_hour numeric;
  v_mins integer;
  v_today integer := 0;
  v_before integer := 0;
  hours constant numeric[] := ARRAY[9.4, 10.6, 11.2, 13.1, 13.6, 14.2, 14.7, 15.3, 16.0, 17.2, 19.8];
  claude_agents constant text[] := ARRAY['beta', 'delta', 'alpha-main'];
BEGIN
  FOR r IN
    SELECT * FROM (VALUES
      -- local Qwen, S
      ('orchard-app', '2 Build',  'S',  'QB', 'Add a date picker to the planting form', NULL),
      ('orchard-app', '2 Build',  'S',  'QB', 'Sort the tree list by row and position', NULL),
      ('orchard-app', '2 Build',  'S',  'QA', 'Show the last pruning date on each tree card', NULL),
      ('orchard-app', '2 Build',  'S',  'QD', 'Keep the search text when going back', NULL),
      ('orchard-app', '3 Launch', 'S',  'QB', 'Write the store listing text', NULL),
      ('books',       '2 Draft',  'S',  'QG', 'Format the captions of chapter two', NULL),
      ('books',       '2 Draft',  'S',  'QG', 'Build the index from the species names', NULL),
      ('books',       '2 Draft',  'S',  'QD', 'Check every Latin name against the list', NULL),
      ('books',       '2 Draft',  'S',  'QA', 'Turn the field notes into a table', 'retry'),
      ('weather',     '1 Sensors','S',  'QA', 'Log sensor readings once a minute', NULL),
      ('weather',     '1 Sensors','S',  'QA', 'Drop readings outside the sensor range', NULL),
      ('weather',     '2 Build',  'S',  'QD', 'Add a daily minimum and maximum', NULL),
      ('weather',     '2 Build',  'S',  'QD', 'Export a month of readings as CSV', NULL),
      ('website',     '2 Build',  'S',  'QB', 'Replace the old navigation menu', NULL),
      ('website',     '2 Build',  'S',  'QB', 'Add alt text to the gallery images', NULL),
      ('website',     '2 Build',  'S',  'QD', 'Redirect the old page addresses', NULL),
      ('demo-app',    '2 Build',  'S',  'QA', 'Add a version number to the footer', NULL),
      ('demo-app',    '2 Build',  'S',  'QB', 'Remember the chosen language', NULL),
      ('demo-site',   '2 Build',  'S',  'QG', 'Fix the broken table on the help page', NULL),
      ('demo-ops',    NULL,       'S',  'QA', 'Rotate the backup logs weekly', 'retry'),
      ('demo-ops',    NULL,       'S',  'QA', 'Report free disk space in the morning note', NULL),
      ('demo-ops',    NULL,       'S',  'QD', 'Remove packages nothing uses', NULL),
      -- local Qwen, XS
      ('website',     '2 Build',  'XS', 'QB', 'Fix a typo on the about page', NULL),
      ('website',     '3 Launch', 'XS', 'QB', 'Update the copyright year', NULL),
      ('books',       '3 Print',  'XS', 'QG', 'Rename the figure files', NULL),
      ('demo-ops',    NULL,       'XS', 'QA', 'Raise the log level of the collector', NULL),
      ('weather',     '2 Build',  'XS', 'QD', 'Show temperatures with one decimal', NULL),
      -- Claude Code Sonnet, M
      ('orchard-app', '1 Design', 'S',  'S',  'Sketch the offline status banner', NULL),
      ('orchard-app', '2 Build',  'M',  'S',  'Store tree photos in the local database', NULL),
      ('orchard-app', '2 Build',  'M',  'S',  'Add a harvest log with totals per tree', NULL),
      ('orchard-app', '2 Build',  'S',  'S',  'Load the tree list page by page', NULL),
      ('orchard-app', '2 Build',  'M',  'S',  'Add reminders for spraying and pruning', 'retry'),
      ('orchard-app', '3 Launch', 'S',  'S',  'Write the upgrade path for old data', NULL),
      ('weather',     '1 Sensors','S',  'S',  'Read the rain gauge over the serial line', NULL),
      ('weather',     '2 Build',  'M',  'S',  'Draw the temperature chart', NULL),
      ('weather',     '2 Build',  'M',  'S',  'Warn when frost is likely tonight', NULL),
      ('weather',     '2 Build',  'S',  'S',  'Keep readings while the database restarts', NULL),
      ('website',     '1 Design', 'S',  'S',  'Set the new type scale and colours', NULL),
      ('website',     '2 Build',  'S',  'S',  'Move the news pages to the new layout', NULL),
      ('website',     '2 Build',  'M',  'S',  'Add a search box with suggestions', NULL),
      ('website',     '2 Build',  'S',  'S',  'Compress images at build time', NULL),
      ('books',       '2 Draft',  'M',  'S',  'Draft the chapter on pollinators', NULL),
      ('books',       '2 Draft',  'M',  'S',  'Draft the chapter on leaf miners', NULL),
      ('books',       '2 Draft',  'S',  'S',  'Lay out the identification key', NULL),
      ('books',       '3 Print',  'S',  'S',  'Prepare the print file for the proof copy', NULL),
      ('demo-app',    '2 Build',  'M',  'S',  'Add sign-in with a one-time code', NULL),
      ('demo-app',    '2 Build',  'S',  'S',  'Cache the settings on the device', NULL),
      ('demo-site',   '2 Build',  'S',  'S',  'Add a feed of recent changes', NULL),
      ('demo-ops',    NULL,       'S',  'S',  'Restore a backup into an empty database', NULL),
      -- Claude Code Sonnet, S and L
      ('orchard-app', '2 Build',  'S',  'S',  'Review the harvest log change', 'verdict'),
      ('weather',     '2 Build',  'S',  'S',  'Review the frost warning change', 'verdict'),
      ('website',     '2 Build',  'S',  'S',  'Review the search box change', 'verdict'),
      ('demo-app',    '2 Build',  'S',  'S',  'Review the one-time code change', NULL),
      ('website',     '2 Build',  'S',  'S',  'Make the menu work with a keyboard', NULL),
      ('orchard-app', '2 Build',  'S',  'S',  'Handle a missing camera permission', NULL),
      ('weather',     '2 Build',  'S',  'S',  'Add units to the dashboard settings', NULL),
      ('books',       '3 Print',  'S',  'S',  'Proofread the introduction', NULL),
      ('website',     '2 Build',  'L',  'S',  'Rebuild the page templates', NULL),
      ('orchard-app', '2 Build',  'L',  'S',  'Move the app to the new storage library', NULL),
      -- Claude Code Opus
      ('orchard-app', '1 Design', 'L',  'O',  'Plan the offline mode', 'plan'),
      ('orchard-app', '1 Design', 'M',  'S',  'List the screens that need the network', NULL),
      ('orchard-app', '1 Design', 'S',  'QB', 'Count the records a phone has to hold', NULL),
      ('weather',     '1 Sensors','L',  'O',  'Plan the sensor and storage layout', 'plan'),
      ('weather',     '1 Sensors','S',  'QA', 'Label the sensor cables in the parts list', NULL),
      ('weather',     '1 Sensors','M',  'S',  'Write the sensor wiring notes', NULL),
      ('demo-ops',    NULL,       'L',  'O',  'Find why the nightly job sometimes hangs', 'retry'),
      ('orchard-app', '2 Build',  'L',  'O',  'Fix the crash when two photos upload at once', NULL),
      ('website',     '1 Design', 'L',  'O',  'Choose the structure of the new site', NULL),
      ('demo-app',    '2 Build',  'M',  'O',  'Untangle the settings screen', NULL),
      ('demo-app',    '2 Build',  'M',  'O',  'Make the importer resumable', NULL),
      ('weather',     '2 Build',  'M',  'O',  'Calibrate the humidity readings', NULL),
      ('demo-ops',    NULL,       'S',  'O',  'Review the restore procedure', 'verdict'),
      -- the main agent, Gemini, the owner
      ('demo-ops',    NULL,       'M',  'M',  'Set up the weekly summary', NULL),
      ('demo-ops',    NULL,       'S',  'M',  'Triage the notes of the week', NULL),
      ('orchard-app', '2 Build',  'S',  'M',  'Answer the questions on the harvest log', NULL),
      ('website',     '3 Launch', 'M',  'M',  'Check the new site before launch', NULL),
      ('books',       '2 Draft',  'S',  'G',  'Summarise the sources for chapter three', NULL),
      ('website',     '1 Design', 'S',  'G',  'Collect examples of clear landing pages', NULL),
      ('weather',     '2 Build',  'S',  'G',  'Compare two charting libraries', NULL),
      ('orchard-app', '3 Launch', 'S',  'G',  'Draft the release announcement', NULL),
      ('books',       '2 Draft',  'M',  'G',  'Describe the photos for the appendix', NULL),
      ('orchard-app', '3 Launch', 'S',  'J',  'Approve the new app icon', 'today'),
      ('books',       '3 Print',  'S',  'J',  'Order the proof copy', NULL),
      ('orchard-app', '2 Build',  'S',  'QB', 'Fix the spacing of the harvest totals', 'today'),
      ('website',     '2 Build',  'M',  'S',  'Add the contact form', 'today'),
      ('weather',     '2 Build',  'S',  'QD', 'Show when the last reading arrived', 'today'),
      -- Field guide, the older rows: done before 2026-12-14
      ('books',       '1 Outline','M',  'O',  'Outline the chapters', 'before'),
      ('books',       '1 Outline','M',  'O',  'Choose the species to cover', 'before'),
      ('books',       '1 Outline','M',  'O',  'Write a sample page', 'before'),
      ('books',       '1 Outline','S',  'O',  'Set the style rules for names', 'before'),
      ('books',       '1 Outline','M',  'O',  'Draft the chapter on beetles', 'before')
    ) AS v(project, phase, size, w, title, flag)
  LOOP
    n := n + 1;
    v_agent := CASE
      WHEN r.w LIKE 'Q_' THEN CASE substr(r.w, 2) WHEN 'A' THEN 'alpha' WHEN 'B' THEN 'beta' WHEN 'G' THEN 'gamma'
                              ELSE 'delta' END
      WHEN r.w = 'M' THEN 'alpha-main' WHEN r.w = 'G' THEN 'gamma' WHEN r.w = 'J' THEN 'owner'
      ELSE claude_agents[1 + n % 3] END;
    v_worker := CASE r.w WHEN 'S' THEN 'Claude Code Sonnet' WHEN 'O' THEN 'Claude Code Opus'
      WHEN 'M' THEN 'alpha main (Opus)' WHEN 'G' THEN 'Gemini on gamma' WHEN 'J' THEN 'owner'
      ELSE 'local Qwen on ' || v_agent END;
    -- cost only on the Claude lanes; two M rows are far above the rest (the sizing check)
    v_cost := CASE
      WHEN r.w = 'S' THEN CASE r.size WHEN 'S' THEN 0.38 WHEN 'M' THEN 1.15 ELSE 3.20 END * (80 + n * 17 % 45) / 100.0
      WHEN r.w = 'O' THEN CASE r.size WHEN 'S' THEN 1.10 WHEN 'M' THEN 3.40 ELSE 6.80 END * (85 + n * 13 % 35) / 100.0
      WHEN r.w = 'M' THEN CASE r.size WHEN 'S' THEN 0.90 ELSE 2.10 END
    END;
    IF r.title IN ('Add reminders for spraying and pruning', 'Add a search box with suggestions') THEN
      v_cost := v_cost * 4;
    END IF;
    v_mins := CASE r.size WHEN 'XS' THEN 6 WHEN 'S' THEN 18 WHEN 'M' THEN 55 ELSE 150 END + n * 7 % 25;
    v_hour := hours[1 + n % 11] + (n % 5) * 0.11;
    v_day := 1 + (n * 5) % 13;
    v_end := pg_temp.demo_at(v_day, v_hour) + make_interval(mins => v_mins);
    IF r.flag = 'today' THEN
      v_today := v_today + 1;
      v_end := pg_temp.demo_today(0.55 + v_today * 0.1);
      v_start := v_end - (v_end - pg_temp.demo_at(0, 0)) * 0.2;
    ELSE
      IF r.flag = 'before' THEN
        -- These rows have a fixed latest date (README.md).
        v_before := v_before + 1;
        v_end := least(pg_temp.demo_at(13, 9 + v_before),
                       timestamptz '2026-12-13 16:00 America/New_York' - make_interval(days => v_before - 1));
      ELSIF r.project = 'books' THEN
        v_end := greatest(v_end, least(timestamptz '2026-12-14 10:00 America/New_York' + make_interval(hours => n % 9),
                                       now() - interval '1 day'));
      END IF;
      v_start := v_end - make_interval(mins => v_mins);
    END IF;
    v_id := pg_temp.demo_plan(v_agent, r.title, r.project, r.phase, r.size,
      p_labels => CASE WHEN r.flag = 'verdict' THEN '{review}'::text[] WHEN r.flag = 'plan' THEN '{plan}'::text[]
                       ELSE '{}'::text[] END,
      p_parent => CASE WHEN v_children > 0 THEN v_plan END,
      p_by => CASE WHEN n % 4 = 0 THEN 'owner' ELSE 'alpha' END);
    IF v_children > 0 THEN v_children := v_children - 1; END IF;
    IF r.flag = 'plan' THEN v_plan := v_id; v_children := 2; END IF;
    PERFORM pg_temp.demo_finish(v_id, v_worker, v_cost, v_start, v_end,
      CASE WHEN r.flag = 'verdict' THEN E'Checked the diff and ran the tests.\nVERDICT: PASS'
           ELSE 'Done: ' || lower(left(r.title, 1)) || substr(r.title, 2) || '.' END,
      coalesce(r.flag = 'retry', false));
  END LOOP;
END $$;

-- ---------------------------------------------------------------------------------------------- open work
DO $$
DECLARE
  r record;
  v_id bigint;
  v_created timestamptz;
  v_started timestamptz;
BEGIN
  -- running: a dispatcher's rows have a lease and a heartbeat; the last one is interactive and has gone quiet
  FOR r IN SELECT * FROM (VALUES
      ('gamma', 'weather',   '2 Build',  'M', 'Build the frost warning e-mail',   'Gemini on gamma',    'drafting',       true,  95),
      ('delta', 'website',   '2 Build',  'M', 'Speed up the gallery page',        'Claude Code Sonnet', 'measuring',      true,  40),
      ('alpha', 'books',     '2 Draft',  'S', 'Draft the chapter on aphids',      'local Qwen on alpha','writing',        true,  12),
      ('beta',  'demo-ops',  NULL,       'S', 'Update the build machine',         'local Qwen on beta', 'installing',     true,  7),
      ('owner', 'website',   '3 Launch', 'S', 'Write the launch post',            'owner',              NULL,             false, 320)
    ) AS v(agent, project, phase, size, title, worker, state, leased, mins)
  LOOP
    v_started := now() - make_interval(mins => r.mins);
    v_created := v_started - interval '7 hours';
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, r.phase, r.size);
    PERFORM task_work_start(v_id, r.agent, r.worker);
    IF r.leased THEN
      PERFORM task_heartbeat(v_id, r.agent, jsonb_build_object('state', r.state, 'lane_reason', 'size ' || r.size));
      PERFORM pg_temp.demo_times(v_id, ARRAY[v_created, v_started, now() - interval '3 minutes']);
      UPDATE agent_tasks SET heartbeat_at = now() - interval '1 minute', lease_until = now() + interval '9 minutes'
       WHERE id = v_id;
    ELSE
      PERFORM pg_temp.demo_times(v_id, ARRAY[v_created, v_started]);
    END IF;
    UPDATE agent_tasks SET started_at = v_started WHERE id = v_id;
  END LOOP;

  -- failed and blocked (the first blocked one has been open long enough to show up as late on Finance Risk)
  FOR r IN SELECT * FROM (VALUES
      ('failed',  'delta', 'weather',     '2 Build',  'M', 'Send readings to the public map',        'Claude Code Sonnet', 'the map service refused the upload: bad station id', 20),
      ('failed',  'beta',  'website',     '2 Build',  'S', 'Generate the sitemap during the build',  'local Qwen on beta', 'the build ran out of memory',                        44),
      ('failed',  'gamma', 'demo-app',    '2 Build',  'M', 'Add dark mode to the charts',            'Gemini on gamma',    'the screenshot comparison failed',                   70),
      ('blocked', 'beta',  'orchard-app', '3 Launch', 'M', 'Publish the beta to testers',            'Claude Code Sonnet', 'waiting for the signing key from the owner',         76),
      ('blocked', 'delta', 'books',       '3 Print',  'S', 'Get permission for the beetle photos',   'local Qwen on delta','the photographer has not answered yet',              50),
      ('blocked', 'alpha', 'demo-ops',    NULL,       'S', 'Renew the certificate for the site',     'local Qwen on alpha','the registrar needs a confirmation by the owner',    15)
    ) AS v(state, agent, project, phase, size, title, worker, note, hours_ago)
  LOOP
    v_started := now() - make_interval(hours => r.hours_ago);
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, r.phase, r.size);
    PERFORM task_work_start(v_id, r.agent, r.worker);
    PERFORM task_finish(v_id, r.agent, r.state, NULL, NULL, r.note);
    PERFORM pg_temp.demo_times(v_id, ARRAY[v_started - interval '5 hours', v_started, 
      -- the long-open row was marked blocked two days in: under 3 days ago, so R10 of rule_violations does not list it
      v_started + CASE WHEN r.hours_ago > 72 THEN interval '48 hours' ELSE interval '35 minutes' END]);
    UPDATE agent_tasks SET started_at = v_started, progress = jsonb_build_object('lane_reason', 'size ' || r.size)
     WHERE id = v_id;
  END LOOP;

  -- cancelled
  FOR r IN SELECT * FROM (VALUES
      ('beta',  'website',     'S', 'Add a visitor counter',                 9),
      ('delta', 'weather',     'M', 'Support a second wind sensor',          7),
      ('gamma', 'books',       'S', 'Translate the preface',                 4),
      ('alpha', 'orchard-app', 'M', 'Share a tree as a picture',             2)
    ) AS v(agent, project, size, title, days_ago)
  LOOP
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, NULL, r.size, p_by => 'owner');
    PERFORM task_cancel(v_id, 'owner');
    PERFORM pg_temp.demo_times(v_id, ARRAY[pg_temp.demo_at(r.days_ago + 1, 15), pg_temp.demo_at(r.days_ago, 11)]);
  END LOOP;

  -- queued (the owner's rows are "Needs you"), held by hand, and waiting for a planned start. A "Lane:" line or a
  -- lane: label says where a row would run; the Finance Planned page suggests a cheaper route for some.
  -- due / start: days from today (negative = past).
  FOR r IN SELECT * FROM (VALUES
      ('queued', 'owner', 'orchard-app', '3 Launch', 'S', 'Decide the price of the pro version',      NULL,                 NULL::text, 2,    NULL::int),
      ('queued', 'owner', 'books',       '3 Print',  'S', 'Read the proof of chapter two',            NULL,                 NULL,       -1,   NULL),
      ('queued', 'owner', 'website',     '3 Launch', 'XS','Confirm the new domain name',              NULL,                 NULL,       NULL, NULL),
      ('queued', 'beta',  'orchard-app', '2 Build',  'S', 'Add a filter for tree varieties',          'Lane: Sonnet.',      NULL,       6,    NULL),
      ('queued', 'beta',  'website',     '2 Build',  'S', 'Show reading time on articles',            'Lane: Sonnet.',      NULL,       NULL, NULL),
      ('queued', 'delta', 'weather',     '2 Build',  'S', 'Add a week view to the dashboard',         'Lane: Sonnet.',      NULL,       NULL, NULL),
      ('queued', 'delta', 'demo-app',    '2 Build',  'M', 'Page through long result lists',           'Lane: Opus.',        NULL,       NULL, NULL),
      ('queued', 'gamma', 'books',       '2 Draft',  'M', 'Draft the chapter on wasps',               NULL,                 'lane:opus',12,   NULL),
      ('queued', 'alpha', 'demo-ops',    NULL,       'M', 'Move the backups to the new storage',      'Lane: Opus.',        NULL,       NULL, NULL),
      ('queued', 'beta',  'demo-site',   '2 Build',  'XS','Update the screenshots on the demo site',  NULL,                 NULL,       NULL, NULL),
      ('queued', 'delta', 'website',     '2 Build',  'L', 'Add a second language to the site',        NULL,                 NULL,       20,   NULL),
      ('held',   'beta',  'orchard-app', '3 Launch', 'M', 'Turn on crash reports for testers',        NULL,                 NULL,       NULL, NULL),
      ('held',   'gamma', 'books',       '3 Print',  'M', 'Lay out the cover',                        NULL,                 NULL,       NULL, NULL),
      ('held',   'delta', 'weather',     '2 Build',  'S', 'Publish readings every hour',              'Lane: Sonnet.',      NULL,       NULL, NULL),
      ('held',   'alpha', 'demo-ops',    NULL,       'L', 'Upgrade the database server',              'Lane: Opus.',        NULL,       NULL, NULL),
      ('later',  'beta',  'orchard-app', '3 Launch', 'S', 'Send the newsletter about the release',    NULL,                 NULL,       NULL, 1),
      ('later',  'alpha', 'demo-ops',    NULL,       'M', 'Test restoring last month''s backup',      NULL,                 NULL,       NULL, 3),
      ('later',  'delta', 'weather',     '2 Build',  'S', 'Switch the dashboard to winter limits',    'Lane: Sonnet.',      NULL,       10,   6)
    ) AS v(state, agent, project, phase, size, title, brief, label, due, start)
  LOOP
    v_created := pg_temp.demo_at(1 + (length(r.title) % 13), 14 + (length(r.title) % 4));
    v_id := pg_temp.demo_plan(r.agent, r.title, r.project, r.phase, r.size, p_brief => r.brief,
      p_labels => CASE WHEN r.label IS NULL THEN '{}'::text[] ELSE ARRAY[r.label] END, p_hold => r.state = 'held',
      p_priority => CASE WHEN r.due < 0 THEN 2 ELSE 0 END);
    IF r.due IS NOT NULL THEN
      PERFORM task_schedule(v_id, 'alpha', jsonb_build_object('due_at', pg_temp.demo_at(-r.due, 17)));
    END IF;
    IF r.start IS NOT NULL THEN
      PERFORM task_schedule(v_id, 'alpha', jsonb_build_object('start_after', pg_temp.demo_at(-r.start, 9)));
    END IF;
    PERFORM pg_temp.demo_times(v_id, array_fill(v_created, ARRAY[(
      SELECT count(*)::int FROM agent_task_events WHERE task_id = v_id)]));
  END LOOP;
END $$;

-- Outcomes of two finished tasks (migration 062). The events are dated with the task's last change, not the seed run.
DO $$
DECLARE
  v_ids bigint[];
BEGIN
  SELECT array_agg(id ORDER BY id) INTO v_ids
    FROM (SELECT id FROM agent_tasks WHERE status = 'done' AND kind = 'task' ORDER BY id LIMIT 2) x;
  PERFORM task_set_outcome(v_ids[1], 'owner', 'accepted', NULL, NULL);
  PERFORM task_set_outcome(v_ids[2], 'owner', 'rejected', 'The result did not do what the brief asked for.', NULL);
  UPDATE agent_task_events e SET at = t.updated_at
    FROM agent_tasks t WHERE t.id = e.task_id AND e.kind = 'outcome' AND e.task_id = ANY (v_ids);
END $$;

-- One finished task that waits for something outside (migration 063), checked again in five days.
DO $$
DECLARE
  v_id bigint;
BEGIN
  SELECT id INTO v_id FROM agent_tasks WHERE status = 'done' AND kind = 'task' ORDER BY id OFFSET 2 LIMIT 1;
  PERFORM task_set_wait(v_id, 'owner', 'the store review', pg_temp.demo_at(-5, 9));
  UPDATE agent_task_events e SET at = t.updated_at
    FROM agent_tasks t WHERE t.id = e.task_id AND e.kind = 'wait' AND e.task_id = v_id;
END $$;
