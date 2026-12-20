-- 035_lane_pause.sql (task 1462): lane pause mechanism and task_requeue_infra helper.
--
-- Adds agent_lane_pause table so an agent can temporarily stop claiming tasks.
-- Modifies task_claim to skip claims when the agent's lane is paused (paused_until
-- is NULL or in the future). Adds task_requeue_infra to return a claimed/running
-- task to queued without consuming an attempt.

-- Lane-pause registry: one row per agent. A NULL paused_until means not paused.
CREATE TABLE agent_lane_pause (
    agent       text PRIMARY KEY,
    paused_until timestamptz NOT NULL,
    reason      text,
    actor       text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Modify task_claim to skip when the agent's lane is paused.
CREATE OR REPLACE FUNCTION task_claim(p_agent text, p_claimer text) RETURNS agent_tasks
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t        agent_tasks;
  v_passed bigint[] := '{}';
BEGIN
  IF coalesce(p_claimer, '') = '' THEN
    RAISE EXCEPTION 'task_claim: claimer must be non-empty (a NULL claimer could never be reaped)';
  END IF;
  LOOP
    SELECT * INTO t FROM agent_tasks c
     WHERE c.assignee = p_agent AND c.status = 'queued' AND c.kind = 'task'
       AND c.id <> ALL (v_passed)
       AND (c.needs IS NULL
            OR NOT EXISTS (
              SELECT 1 FROM resource_requests w
              JOIN resource_requests g
                ON g.resource = w.resource
               AND g.status = 'granted'
               AND g.task_id IS DISTINCT FROM c.id
             WHERE w.task_id = c.id AND w.status = 'waiting'
            ))
       AND NOT EXISTS (
         SELECT 1 FROM agent_lane_pause p
          WHERE p.agent = p_agent
            AND (p.paused_until IS NULL OR p.paused_until > now())
       )
     ORDER BY c.priority DESC, c.id
     LIMIT 1
       FOR UPDATE SKIP LOCKED;
    EXIT WHEN NOT FOUND;
    IF t.needs IS NOT NULL AND NOT res_acquire(t, p_claimer) THEN
      v_passed := v_passed || t.id;
      CONTINUE;
    END IF;
    UPDATE agent_tasks
       SET status = 'claimed', attempt = attempt + 1, claimed_by = p_claimer,
           lease_until = now() + make_interval(secs => lease_s),
           started_at = coalesce(started_at, now()),
           updated_at = now()
     WHERE id = t.id
    RETURNING * INTO t;
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (t.id, p_claimer, 'claimed', 'attempt ' || t.attempt);
    RETURN t;
  END LOOP;
  t := NULL;
  RETURN t;
END $$;

-- Requeue a claimed/running task back to queued without using an attempt.
-- Emits a 'requeued' event with the given reason.
CREATE OR REPLACE FUNCTION task_requeue_infra(p_id bigint, p_actor text, p_reason text)
    RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_old_status text;
BEGIN
  SELECT status INTO v_old_status FROM agent_tasks
   WHERE id = p_id AND status IN ('claimed', 'running')
     AND claimed_by = p_actor
   FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE agent_tasks
     SET status = 'queued', claimed_by = NULL, lease_until = NULL,
         started_at = NULL, heartbeat_at = NULL, progress = '{}'::jsonb,
         updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'requeued', coalesce(p_reason, 'infra'));
  PERFORM pg_notify('agent_tasks_' || (SELECT assignee FROM agent_tasks WHERE id = p_id), p_id::text);
  PERFORM res_release_task(p_id, 'requeued');
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION task_claim(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION task_requeue_infra(bigint, text, text) FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION task_claim(text, text) TO agents;
    GRANT EXECUTE ON FUNCTION task_requeue_infra(bigint, text, text) TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    GRANT EXECUTE ON FUNCTION task_claim(text, text) TO agent_workers;
  END IF;
END $$;
