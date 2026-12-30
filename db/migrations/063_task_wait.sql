-- 063_task_wait.sql (task 3144): a task, or its open pull request, can wait for something outside (a store review,
-- a release day, a person). (1) Two columns on agent_tasks, both set or both NULL. (2) task_set_wait.
-- Safe to apply twice.

ALTER TABLE agent_tasks
    ADD COLUMN IF NOT EXISTS waiting_for text,
    ADD COLUMN IF NOT EXISTS recheck_at timestamptz;

ALTER TABLE agent_tasks DROP CONSTRAINT IF EXISTS agent_tasks_wait_check;
ALTER TABLE agent_tasks ADD CONSTRAINT agent_tasks_wait_check CHECK ((waiting_for IS NULL) = (recheck_at IS NULL));

COMMENT ON COLUMN agent_tasks.waiting_for IS
  'What the task, or its open pull request, waits for outside: a store review, a release day, a person. Set with recheck_at, by task_set_wait.';
COMMENT ON COLUMN agent_tasks.recheck_at IS 'When to check the wait again (at most 60 days after it was set).';

-- -> ok, not_found or invalid:<field>. Both NULL clears. A cancelled row can only be cleared. updated_at is left
-- alone: rules R8 and R10 use it as their clock.
CREATE OR REPLACE FUNCTION task_set_wait(
    p_id bigint,
    p_actor text,
    p_waiting_for text,
    p_recheck_at timestamptz
) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_status text;
  v_for    text := btrim(p_waiting_for);
BEGIN
  IF btrim(coalesce(p_actor, '')) = '' THEN
    RETURN 'invalid:actor';
  END IF;
  IF v_for = '' OR (v_for IS NULL AND p_recheck_at IS NOT NULL) THEN
    RETURN 'invalid:waiting_for';
  END IF;
  IF (v_for IS NOT NULL AND p_recheck_at IS NULL)
     OR p_recheck_at <= now() OR p_recheck_at > now() + interval '60 days' THEN
    RETURN 'invalid:recheck_at';
  END IF;
  SELECT status INTO v_status FROM agent_tasks WHERE id = p_id FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF v_status = 'cancelled' AND v_for IS NOT NULL THEN
    RETURN 'invalid:status';
  END IF;
  UPDATE agent_tasks SET waiting_for = v_for, recheck_at = p_recheck_at WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'wait',
          coalesce('until ' || to_char(p_recheck_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI "UTC"') || ': ' || v_for,
                   'cleared'));
  RETURN 'ok';
END $$;

COMMENT ON FUNCTION task_set_wait(bigint, text, text, timestamptz) IS
  'Record what a task waits for outside and when to check again (in the future, at most 60 days ahead). Both NULL clears.';

-- Same grants as task_close (033). Default privileges may have handed out more.
REVOKE ALL ON FUNCTION task_set_wait(bigint, text, text, timestamptz) FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    REVOKE ALL ON FUNCTION task_set_wait(bigint, text, text, timestamptz) FROM agent_workers;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION task_set_wait(bigint, text, text, timestamptz) TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
    GRANT EXECUTE ON FUNCTION task_set_wait(bigint, text, text, timestamptz) TO taskdesk_app;
  END IF;
END $$;
