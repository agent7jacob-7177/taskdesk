-- 048_lane_pause.sql (task 2415): pause a lane, and requeue a task after an infrastructure fault.
-- (1) agent_lane_pause: one row per paused lane. paused_until NULL = until someone resumes it; a time that has
--     passed counts as not paused.
-- (2) lane_pause / lane_resume write it.
-- (3) task_claim returns nothing for a paused lane. Tasks already claimed or running keep going.
-- (4) task_requeue_infra puts the caller's claimed or running task back to queued and gives the attempt back.
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS agent_lane_pause (
    agent        text PRIMARY KEY REFERENCES entity_agents(key) ON UPDATE CASCADE,
    paused_until timestamptz,
    reason       text NOT NULL,
    actor        text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE agent_lane_pause IS
    'Paused lanes (task 2415): task_claim hands a paused lane nothing. Written by lane_pause and lane_resume.';
COMMENT ON COLUMN agent_lane_pause.paused_until IS
    'NULL = paused until someone resumes it. A time that has passed counts as not paused.';

-- Replaces an existing pause of the lane.
CREATE OR REPLACE FUNCTION lane_pause(p_agent text, p_actor text, p_until timestamptz, p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM entity_agents WHERE key = p_agent) THEN
    RAISE EXCEPTION 'lane_pause: unknown agent %', coalesce(p_agent, 'NULL');
  END IF;
  INSERT INTO agent_lane_pause (agent, paused_until, reason, actor)
  VALUES (p_agent, p_until, p_reason, p_actor)
  ON CONFLICT (agent) DO UPDATE
    SET paused_until = EXCLUDED.paused_until, reason = EXCLUDED.reason, actor = EXCLUDED.actor, created_at = now();
END $$;

-- false when the lane was not paused. An expired row is removed too. p_actor is not stored: the row goes.
CREATE OR REPLACE FUNCTION lane_resume(p_agent text, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_until timestamptz;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM entity_agents WHERE key = p_agent) THEN
    RAISE EXCEPTION 'lane_resume: unknown agent %', coalesce(p_agent, 'NULL');
  END IF;
  DELETE FROM agent_lane_pause WHERE agent = p_agent RETURNING paused_until INTO v_until;
  RETURN FOUND AND (v_until IS NULL OR v_until > now());
END $$;

-- task_claim as in 037, plus: a paused lane claims nothing.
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
       AND c.size IS DISTINCT FROM 'XL'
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
       AND NOT EXISTS (SELECT 1 FROM agent_lane_pause p
                        WHERE p.agent = p_agent AND (p.paused_until IS NULL OR p.paused_until > now()))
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

-- Like the requeue path of task_crashed, but the fault was not the task's: the attempt is given back, progress is
-- kept (last progress note, lane reason) and max_attempts does not matter. Only the claimer may call it.
CREATE OR REPLACE FUNCTION task_requeue_infra(p_id bigint, p_actor text, p_reason text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t agent_tasks;
BEGIN
  SELECT * INTO t FROM agent_tasks
   WHERE id = p_id AND claimed_by = p_actor AND status IN ('claimed','running')
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE agent_tasks
     SET status = 'queued', attempt = greatest(attempt - 1, 0), claimed_by = NULL, lease_until = NULL,
         started_at = NULL, heartbeat_at = NULL, updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'requeued', 'infrastructure fault: ' || coalesce(p_reason, 'unknown reason'));
  PERFORM pg_notify('agent_tasks_' || t.assignee, p_id::text);
  PERFORM res_release_task(p_id, 'infra');
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION lane_pause(text, text, timestamptz, text), lane_resume(text, text),
  task_requeue_infra(bigint, text, text) FROM PUBLIC;

-- Grants: the readers of agent_skills (045) read the table; only the group agents writes it directly. Both
-- dispatcher groups may pause, resume and requeue: a dispatcher pauses its own lane while its model is down. A missing
-- role is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE agent_lane_pause TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT INSERT, UPDATE, DELETE ON TABLE agent_lane_pause TO agents;
    GRANT EXECUTE ON FUNCTION lane_pause(text, text, timestamptz, text), lane_resume(text, text),
      task_requeue_infra(bigint, text, text) TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    GRANT EXECUTE ON FUNCTION lane_pause(text, text, timestamptz, text), lane_resume(text, text),
      task_requeue_infra(bigint, text, text) TO agent_workers;
  END IF;
END $$;
