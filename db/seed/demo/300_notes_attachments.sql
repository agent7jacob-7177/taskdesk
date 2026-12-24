-- Demo data set, part 3: task comments, project notes, agent questions and the attachments of the anchor task.
-- Written with the note_* and task_attach functions; times are moved back afterwards.
SELECT setval(pg_get_serial_sequence('agent_task_attachments', 'id'), 499, true);

CREATE FUNCTION pg_temp.demo_task(p_title text) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
  v bigint;
BEGIN
  SELECT id INTO STRICT v FROM agent_tasks WHERE title = p_title;
  RETURN v;
END $$;

-- Move the newest event of a task (or of a project) to p_at.
CREATE FUNCTION pg_temp.demo_stamp(p_task bigint, p_project text, p_at timestamptz) RETURNS void LANGUAGE sql AS $$
  UPDATE agent_task_events SET at = p_at
   WHERE id = (SELECT max(id) FROM agent_task_events WHERE task_id = p_task);
  UPDATE agent_project_events SET at = p_at
   WHERE id = (SELECT max(id) FROM agent_project_events WHERE project = p_project);
$$;

CREATE FUNCTION pg_temp.demo_note(p_actor text, p_body text, p_project text, p_task bigint, p_at timestamptz)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
  v bigint;
BEGIN
  v := note_add(p_actor, p_body, p_project, p_task);
  UPDATE agent_notes SET created_at = p_at, updated_at = p_at WHERE id = v;
  PERFORM pg_temp.demo_stamp(p_task, CASE WHEN p_task IS NULL THEN p_project END, p_at);
  RETURN v;
END $$;

CREATE FUNCTION pg_temp.demo_ingest(p_note bigint, p_outcome text, p_task_ids bigint[], p_at timestamptz)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  n agent_notes;
BEGIN
  PERFORM note_ingest(p_note, 'alpha', p_outcome, p_task_ids);
  SELECT * INTO n FROM agent_notes WHERE id = p_note;
  UPDATE agent_notes SET ingested_at = p_at, updated_at = p_at WHERE id = p_note;
  PERFORM pg_temp.demo_stamp(n.task_id, CASE WHEN n.task_id IS NULL THEN n.project END, p_at);
END $$;

DO $$
DECLARE
  sync bigint := pg_temp.demo_task('Add offline sync to the Orchard app');
  conflict bigint := pg_temp.demo_task('Offline sync: conflict screen');
  help bigint := pg_temp.demo_task('Write the offline help page');
  ask bigint := pg_temp.demo_task('Choose how long queued changes are kept');
  asked bigint := pg_temp.demo_task('Pick the chart style for the dashboard');
  frost bigint := pg_temp.demo_task('Warn when frost is likely tonight');
  beta_pub bigint := pg_temp.demo_task('Publish the beta to testers');
  sitemap bigint := pg_temp.demo_task('Generate the sitemap during the build');
  n bigint;
  q bigint;
BEGIN
  -- the anchor task: four comments, one of them taken in
  n := pg_temp.demo_note('owner', 'Please make sure nothing is lost when the phone restarts in the middle of a sync.',
                         NULL, sync, now() - interval '4 hours 30 minutes');
  PERFORM pg_temp.demo_ingest(n, 'Added a restart test to the sync tests.', ARRAY[sync],
                              now() - interval '4 hours 5 minutes');
  PERFORM pg_temp.demo_note('beta', 'The queue now survives a restart. Next: the conflict case.', NULL, sync,
                            now() - interval '3 hours 10 minutes');
  PERFORM pg_temp.demo_note('alpha', 'The conflict screen has its own task; keep this one to the queue and the server calls.',
                            NULL, sync, now() - interval '2 hours 40 minutes');
  PERFORM pg_temp.demo_note('owner', 'Good. Photos can wait until the phone is on an unmetered network.', NULL, sync,
                            now() - interval '55 minutes');

  -- comments on other tasks
  PERFORM pg_temp.demo_note('owner', 'Show both versions side by side, the newer one on the right.', NULL, conflict,
                            now() - interval '1 day 3 hours');
  PERFORM pg_temp.demo_note('gamma', 'I will start once the conflict screen has its final wording.', NULL, help,
                            now() - interval '1 day 1 hour');
  n := pg_temp.demo_note('owner', 'Warn from 2 degrees, not from 0.', NULL, frost, now() - interval '6 days');
  PERFORM pg_temp.demo_ingest(n, 'The warning limit is now 2 degrees.', ARRAY[frost], now() - interval '5 days 22 hours');
  PERFORM pg_temp.demo_note('owner', 'The signing key will be ready on Monday.', NULL, beta_pub,
                            now() - interval '2 days 5 hours');
  PERFORM pg_temp.demo_note('beta', 'Splitting the sitemap into one file per section should need less memory.', NULL,
                            sitemap, now() - interval '1 day 18 hours');

  -- agent questions: one open (the "question task"), one answered
  q := note_ask_new('alpha', 'How long should the phone keep changes it could not send: 7 days, 30 days, or until they '
                    || 'are sent?', NULL, ask);
  UPDATE agent_notes SET created_at = now() - interval '6 hours', updated_at = now() - interval '6 hours' WHERE id = q;
  PERFORM pg_temp.demo_stamp(ask, NULL, now() - interval '6 hours');

  q := note_ask_new('gamma', 'Lines or bars for the daily temperatures?', NULL, asked);
  UPDATE agent_notes SET created_at = now() - interval '3 days' WHERE id = q;
  PERFORM pg_temp.demo_stamp(asked, NULL, now() - interval '3 days');
  n := note_answer(q, 'owner', 'Lines, with the minimum and maximum as a shaded band.');
  UPDATE agent_notes SET created_at = now() - interval '2 days 20 hours', updated_at = now() - interval '2 days 20 hours'
   WHERE id = n;
  UPDATE agent_notes SET ingested_at = now() - interval '2 days 20 hours', updated_at = now() - interval '2 days 20 hours'
   WHERE id = q;
  PERFORM pg_temp.demo_stamp(asked, NULL, now() - interval '2 days 20 hours');

  -- project notes: open ones, and ones the agents took in with an outcome line
  PERFORM pg_temp.demo_note('owner', 'Testers asked for a way to print the list of trees. Worth a task after the release?',
                            'orchard-app', NULL, now() - interval '20 hours');
  PERFORM pg_temp.demo_note('beta', 'The storage library has a new major version. I suggest we wait until after the release.',
                            'orchard-app', NULL, now() - interval '2 days 6 hours');
  n := pg_temp.demo_note('owner', 'Offline use is the most important thing this month.', 'orchard-app', NULL,
                         now() - interval '12 days');
  PERFORM pg_temp.demo_ingest(n, 'Made the offline mode epic and moved it to the top.',
                              ARRAY[pg_temp.demo_task('Orchard app: offline mode'), sync],
                              now() - interval '11 days 20 hours');
  PERFORM pg_temp.demo_note('owner', 'Could the frost warning also go to a second e-mail address?', 'weather', NULL,
                            now() - interval '30 hours');
  n := pg_temp.demo_note('owner', 'The chart is hard to read on the phone.', 'weather', NULL, now() - interval '8 days');
  PERFORM pg_temp.demo_ingest(n, 'Added a task for a week view.', ARRAY[pg_temp.demo_task('Add a week view to the dashboard')],
                              now() - interval '7 days 22 hours');
  PERFORM pg_temp.demo_note('alpha', 'The old site can be switched off two weeks after the new one is live.', 'website',
                            NULL, now() - interval '3 days 2 hours');
END $$;

-- Attachments of the anchor task. The files are in attachments/; README.md says how to put them in the store.
DO $$
DECLARE
  sync bigint := pg_temp.demo_task('Add offline sync to the Orchard app');
  v bigint;
BEGIN
  v := task_attach('beta', sync, 'file', 'Offline sync plan', 'offline-sync-plan.md', 'text/markdown; charset=utf-8', 508,
                   'c8e2ac957059f7993523bea9ef54e2385f40f5aa02d00fb9b9861b34900e61cc', NULL, true);
  UPDATE agent_task_attachments SET added_at = now() - interval '2 hours' WHERE id = v;
  PERFORM pg_temp.demo_stamp(sync, NULL, now() - interval '2 hours');
  v := task_attach('beta', sync, 'file', 'Sync test run', 'sync-test-run.log', 'text/plain; charset=utf-8', 258,
                   'c90927a57cdc00d1dd308869d17549e59e53512cb6497b23998f7dfe4e8c5bfd', NULL, false);
  UPDATE agent_task_attachments SET added_at = now() - interval '30 minutes' WHERE id = v;
  PERFORM pg_temp.demo_stamp(sync, NULL, now() - interval '30 minutes');
END $$;
