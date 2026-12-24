-- Demo data set, part 5: the mirror of scheduled jobs, written with schedule_sync() as the collector does.
-- Job ids are fixed: the sequence starts at 100 and "Nightly task digest" (the anchor job) comes first.
SELECT setval(pg_get_serial_sequence('agent_schedules', 'id'), 99, true);

-- The collector's detail: how often, and the run times 40 days either side of today (the Calendar draws them).
CREATE FUNCTION pg_temp.demo_detail(p_freq text, p_hour numeric, p_every integer DEFAULT 1) RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT jsonb_build_object('freq', p_freq,
    'runs_per_day', CASE p_freq WHEN 'high' THEN 96 WHEN 'hourly' THEN 24 WHEN 'daily' THEN 1 END,
    'occurrences', CASE WHEN p_freq = 'high' THEN '[]'::jsonb ELSE (
      SELECT jsonb_agg((day + make_interval(mins => (p_hour * 60)::int)) AT TIME ZONE 'America/New_York')
        FROM (SELECT date_trunc('day', now() AT TIME ZONE 'America/New_York') + make_interval(days => d) AS day, d
                FROM generate_series(-40, 40) AS d) x
       WHERE CASE p_freq WHEN 'weekly' THEN (d - p_every) % 7 = 0 ELSE true END) END)
$$;

-- One job. p_hour is its Eastern time of day; next and last run follow from it.
CREATE FUNCTION pg_temp.demo_job(p_key text, p_name text, p_schedule text, p_freq text, p_hour numeric,
                                 p_kind text DEFAULT 'script', p_offset integer DEFAULT 1,
                                 p_extra jsonb DEFAULT '{}') RETURNS jsonb
LANGUAGE sql STABLE AS $$
  WITH t AS (
    SELECT (date_trunc('day', now() AT TIME ZONE 'America/New_York') + make_interval(mins => (p_hour * 60)::int))
           AT TIME ZONE 'America/New_York' AS today
  ), r AS (
    SELECT CASE p_freq
             WHEN 'high' THEN now() + interval '7 minutes'
             WHEN 'hourly' THEN date_trunc('hour', now()) + interval '1 hour'
             WHEN 'weekly' THEN today + make_interval(days => p_offset)
             ELSE CASE WHEN today > now() THEN today ELSE today + interval '1 day' END END AS next_at,
           CASE p_freq
             WHEN 'high' THEN now() - interval '8 minutes'
             WHEN 'hourly' THEN date_trunc('hour', now())
             WHEN 'weekly' THEN today + make_interval(days => p_offset - 7)
             ELSE CASE WHEN today <= now() THEN today ELSE today - interval '1 day' END END AS last_at
      FROM t
  )
  SELECT jsonb_build_object('job_key', p_key, 'name', p_name, 'schedule', p_schedule, 'kind', p_kind,
           'enabled', true, 'state', 'scheduled', 'next_run_at', next_at, 'last_run_at', last_at, 'last_status', 'ok',
           'failure_streak', 0, 'timezone', 'America/New_York',
           'detail', pg_temp.demo_detail(p_freq, p_hour, p_offset)) || p_extra
    FROM r
$$;

DO $$
DECLARE
  digest_tasks jsonb;
  backup_task jsonb;
  release_task jsonb;
  report timestamptz := (date_trunc('day', now() AT TIME ZONE 'America/New_York') + interval '2 days 10 hours')
                        AT TIME ZONE 'America/New_York';
BEGIN
  SELECT jsonb_agg(id ORDER BY id) INTO digest_tasks FROM agent_tasks
   WHERE title IN ('Add offline sync to the Orchard app', 'Offline mode release checklist');
  SELECT jsonb_agg(id) INTO backup_task FROM agent_tasks WHERE title = 'Test restoring last month''s backup';
  SELECT jsonb_agg(id) INTO release_task FROM agent_tasks WHERE title = 'Offline mode release checklist';

  PERFORM schedule_sync('alpha', 'hermes', jsonb_build_array(
    pg_temp.demo_job('digest', 'Nightly task digest', 'every day 21:30', 'daily', 21.5, 'agent', 1, jsonb_build_object(
      'task_ids', digest_tasks, 'deliver', 'chat', 'skills', jsonb_build_array('task-summary'),
      'prompt', 'Summarise what changed today on every open task, the offline sync work first.')),
    pg_temp.demo_job('questions', 'Check the open questions', 'every 1 hour', 'hourly', 0, 'agent-gated', 1,
      '{"prompt": "Look for new answers from the owner and carry them out.", "deliver": "chat"}'),
    pg_temp.demo_job('flow', 'Flow collector', 'every 15 minutes', 'high', 0),
    pg_temp.demo_job('weekly', 'Weekly project review', 'every week 09:00', 'weekly', 9, 'agent', 3,
      jsonb_build_object('task_ids', release_task,
                         'prompt', 'Review each project and list what is stuck.'))));
  PERFORM schedule_sync('alpha', 'systemd-user', jsonb_build_array(
    pg_temp.demo_job('agent-summary.timer', 'Morning summary', '*-*-* 07:00', 'daily', 7,
                     'script', 1, '{"script": "agent-summary"}')));
  PERFORM schedule_sync('beta', 'hermes', jsonb_build_array(
    pg_temp.demo_job('nightly-build', 'Nightly app build', 'every day 02:15', 'daily', 2.25),
    pg_temp.demo_job('release-note', 'Release status report', 'once', 'once', 10, 'agent', 2, jsonb_build_object(
      'one_shot', true, 'next_run_at', report, 'last_run_at', NULL, 'last_status', NULL, 'task_ids', release_task,
      'detail', jsonb_build_object('freq', 'once'), 'prompt', 'Report what is left before the release.'))));
  PERFORM schedule_sync('gamma', 'systemd-user', jsonb_build_array(
    pg_temp.demo_job('link-check.timer', 'Website link check', '*-*-* 05:00', 'daily', 5, 'script', 1,
      '{"last_status": "error", "last_error": "3 links answer with 404", "failure_streak": 2, "script": "check-links"}'),
    pg_temp.demo_job('photo-resize.timer', 'Resize new photos', '*:0/15', 'high', 0)));
  PERFORM schedule_sync('omega', 'systemd', jsonb_build_array(
    pg_temp.demo_job('backup.timer', 'Database backup', '*-*-* 03:30', 'daily', 3.5, 'script', 1,
                     '{"script": "backup-database"}'),
    pg_temp.demo_job('restore-test.timer', 'Restore test', 'Mon *-*-* 04:00', 'weekly', 4, 'script', 4,
                     jsonb_build_object('task_ids', backup_task))));
  PERFORM schedule_sync('delta', 'launchd', jsonb_build_array(
    pg_temp.demo_job('org.example.sensor-export', 'Export sensor readings', 'hourly', 'hourly', 0, 'script', 1,
                     '{"next_run_at": null, "last_run_at": null, "last_status": null}'),
    pg_temp.demo_job('org.example.frost-check', 'Frost check', 'every day 17:00', 'daily', 17, 'script', 1,
                     '{"next_run_at": null, "last_run_at": null, "last_status": null}'),
    pg_temp.demo_job('org.example.cleanup', 'Clean the photo cache', 'every week Sun 23:00', 'weekly', 23, 'script', 5)));
  -- one host that did not answer the last read: the page keeps its rows and shows a warning
  PERFORM schedule_sync('delta', 'launchd', NULL, 'the host is asleep');
END $$;
