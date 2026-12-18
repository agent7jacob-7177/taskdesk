-- 033_rl_claim_needs.sql (task 1442): task_claim / task_finish / task_reap / task_cancel / task_hold
-- resource lease acquisition and release, deadlock-free, plus lab fixes (a) and (b).
-- Rollback: taskdesk-site/db/rollback/033_rl_claim_needs_rollback.sql (in code7).
--
-- Open question decisions (phase-1 review):
-- (1) Waiters whose task goes on hold (task_hold, task_dep_add, task_schedule) are cancelled via
--     res_release_task and re-requested on the next claim. Task waiters whose dispatcher stops
--     heartbeating are NOT expired on renewed_at (preserving queue position / requested_at);
--     res_settle skips task waiters without a recent agent_heartbeats row (10 min).
-- (2) Yield is only seen on the holder's next res_renew (or future heartbeat check).
-- (3) A bare res_request re-request resets ttl_s to its default 900.
-- (4) res_release on a lapsed-but-unreaped grant returns 'released', not 'expired'.

-- Cancel only 'waiting' resource requests of a task, keeping any 'granted' leases intact.
-- Used when a running/claimed task is cancelled or blocked: grants stay until the dispatcher
-- confirms the worker stopped via res_release_stopped(). Internal.
CREATE OR REPLACE FUNCTION res_cancel_task_waiters(
    p_task_id bigint,
    p_actor text,
    p_reason text
) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  n int;
BEGIN
  WITH x AS (
    UPDATE resource_requests
       SET status = 'cancelled', ended_at = now(), end_reason = coalesce(p_reason, 'cancelled')
     WHERE task_id = p_task_id AND status = 'waiting'
    RETURNING id, resource, agent, holder, task_id, end_reason
  ), l AS (
    INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
    SELECT resource, id, agent, p_actor, 'cancel',
           jsonb_build_object('holder', holder, 'reason', end_reason, 'task_id', task_id)
      FROM x
  )
  SELECT count(*) INTO n FROM x;
  RETURN n;
END $$;

-- Check whether all resources of a task other than p_skip_resource are enabled, unlocked,
-- free (or already granted to p_task_id), and requested by the task. Internal.
CREATE OR REPLACE FUNCTION res_other_needs_available(
    p_task_id bigint,
    p_needs text[],
    p_skip_resource text
) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  k text;
BEGIN
  FOR k IN SELECT x FROM unnest(p_needs) x WHERE x <> p_skip_resource GROUP BY x ORDER BY x LOOP
    PERFORM 1 FROM resources WHERE key = k AND enabled
      FOR NO KEY UPDATE SKIP LOCKED;
    IF NOT FOUND
       OR EXISTS (SELECT 1 FROM resource_requests
                   WHERE resource = k AND status = 'granted'
                     AND task_id IS DISTINCT FROM p_task_id)
       OR NOT EXISTS (SELECT 1 FROM resource_requests
                       WHERE resource = k AND task_id = p_task_id
                         AND status IN ('waiting', 'granted')) THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN true;
END $$;

-- Grant a single waiting request (or all waiting requests of a multi-resource task),
-- log resource_events, and notify listeners. Internal.
CREATE OR REPLACE FUNCTION res_grant_waiter(p_waiter_id bigint) RETURNS integer
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  w resource_requests;
  t agent_tasks;
  o resource_requests;
  n int := 0;
BEGIN
  SELECT * INTO w FROM resource_requests WHERE id = p_waiter_id;
  IF NOT FOUND THEN
    RETURN 0;
  END IF;
  IF w.task_id IS NOT NULL THEN
    SELECT * INTO t FROM agent_tasks WHERE id = w.task_id;
  END IF;
  FOR o IN
    SELECT * FROM resource_requests
     WHERE status = 'waiting'
       AND (id = w.id OR (w.task_id IS NOT NULL AND t.needs IS NOT NULL AND task_id = w.task_id))
     ORDER BY resource, id FOR UPDATE
  LOOP
    UPDATE resource_requests
       SET status = 'granted', granted_at = now(), renewed_at = now()
     WHERE id = o.id;
    INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
    VALUES (o.resource, o.id, o.agent, 'system', 'grant',
            jsonb_build_object('holder', o.holder,
                               'effective_priority', res_effective_priority(o),
                               'task_id', o.task_id));
    n := n + 1;
  END LOOP;
  PERFORM pg_notify('resource_granted', w.agent || ':' || w.id);
  PERFORM pg_notify('resource_granted_' || w.agent, w.id::text);
  IF w.task_id IS NOT NULL AND t.needs IS NOT NULL THEN
    PERFORM pg_notify('agent_tasks_' || t.assignee, t.id::text);
  END IF;
  RETURN n;
END $$;

-- True when a waiting request is eligible to be granted right now by res_settle. Internal.
CREATE OR REPLACE FUNCTION res_waiter_eligible(
    p_waiter_id bigint,
    p_check_all_needs boolean DEFAULT true
) RETURNS boolean
    LANGUAGE plpgsql STABLE
    SET search_path FROM CURRENT
    AS $$
DECLARE
  w resource_requests;
  t agent_tasks;
BEGIN
  SELECT * INTO w FROM resource_requests WHERE id = p_waiter_id;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  IF w.task_id IS NULL THEN
    RETURN w.renewed_at >= now() - interval '120 seconds';
  END IF;
  SELECT * INTO t FROM agent_tasks WHERE id = w.task_id;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  IF t.needs IS NULL THEN
    IF t.status NOT IN ('queued', 'claimed', 'running') THEN
      RETURN false;
    END IF;
  ELSE
    IF t.status <> 'queued' OR t.kind <> 'task' THEN
      RETURN false;
    END IF;
    IF p_check_all_needs AND EXISTS (
      SELECT 1 FROM unnest(t.needs) nx
      JOIN resource_requests gx
        ON gx.resource = nx AND gx.status = 'granted' AND gx.task_id IS DISTINCT FROM t.id
    ) THEN
      RETURN false;
    END IF;
  END IF;
  RETURN EXISTS (
    SELECT 1 FROM agent_heartbeats b
     WHERE b.agent = w.agent AND b.at > now() - interval '10 minutes'
  );
END $$;

-- Settle one resource (caller holds its resources row lock): expire lapsed rows, cancel waiters
-- of ended or held tasks, request yield if needed, or grant the best eligible waiter (all-or-nothing
-- for multi-resource tasks).
CREATE OR REPLACE FUNCTION res_settle(p_resource text, OUT granted bigint, OUT changes integer) RETURNS record
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  h         resource_requests;
  w         resource_requests;
  t         agent_tasks;
  v_enabled boolean;
  v_max     int;
  v_best    int;
  v_n       int;
  v_floor   int;
  v_why     text;
BEGIN
  changes := res_expire_lapsed(p_resource);

  -- Waiters whose task ended or went on hold have nothing left to wait for.
  WITH x AS (
    UPDATE resource_requests r
       SET status = 'cancelled', ended_at = now(),
           end_reason = CASE WHEN t.status IN ('hold', 'blocked') THEN 'task ' || t.status ELSE 'task ended' END
      FROM agent_tasks t
     WHERE r.resource = p_resource AND r.status = 'waiting' AND t.id = r.task_id
       AND t.status IN ('done', 'cancelled', 'failed', 'blocked', 'hold')
    RETURNING r.id, r.resource, r.agent, r.holder, r.task_id, r.end_reason
  ), l AS (
    INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
    SELECT resource, id, agent, 'system', 'cancel',
           jsonb_build_object('holder', holder, 'reason', end_reason, 'task_id', task_id)
      FROM x
  )
  SELECT count(*) INTO v_n FROM x;
  changes := changes + v_n;

  SELECT * INTO h FROM resource_requests WHERE resource = p_resource AND status = 'granted';
  IF FOUND THEN
    IF h.yield_requested_at IS NULL THEN
      SELECT w2.* INTO w
        FROM resource_requests w2
        LEFT JOIN agent_tasks t2 ON t2.id = w2.task_id
       WHERE w2.resource = p_resource AND w2.status = 'waiting'
         AND (w2.task_id IS NULL
              OR (((t2.needs IS NULL AND t2.status IN ('queued', 'claimed', 'running'))
                   OR (t2.needs IS NOT NULL AND t2.status = 'queued' AND t2.kind = 'task'))
                  AND EXISTS (SELECT 1 FROM agent_heartbeats b
                               WHERE b.agent = w2.agent AND b.at > now() - interval '10 minutes')))
       ORDER BY res_effective_priority(w2) DESC, w2.requested_at, w2.id
       LIMIT 1;
      SELECT max_hold_s INTO v_max FROM resources WHERE key = p_resource;
      v_why := NULL;
      IF h.granted_at + v_max * interval '1 second' < now() THEN
        v_why := 'max_hold_s exceeded';
      ELSIF w.id IS NOT NULL THEN
        v_best := res_effective_priority(w);
        v_floor := h.base_priority + (CASE WHEN h.live THEN 10 ELSE 0 END) + 5;
        IF v_best >= v_floor THEN
          v_why := 'waiter outranks holder';
        END IF;
      END IF;
      IF v_why IS NOT NULL THEN
        UPDATE resource_requests SET yield_requested_at = now() WHERE id = h.id;
        INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
        VALUES (p_resource, h.id, h.agent, 'system', 'yield',
                jsonb_build_object('holder', h.holder, 'reason', v_why,
                                   'waiter_request', w.id, 'waiter_priority', v_best));
        changes := changes + 1;
      END IF;
    END IF;
    RETURN;
  END IF;

  SELECT enabled INTO v_enabled FROM resources WHERE key = p_resource;
  IF NOT coalesce(v_enabled, false) THEN
    RETURN;
  END IF;

  FOR w IN
    SELECT w2.*
      FROM resource_requests w2
     WHERE w2.resource = p_resource AND w2.status = 'waiting'
     ORDER BY res_effective_priority(w2) DESC, w2.requested_at, w2.id
  LOOP
    CONTINUE WHEN NOT res_waiter_eligible(w.id, false);
    IF w.task_id IS NOT NULL THEN
      SELECT * INTO t FROM agent_tasks WHERE id = w.task_id;
      IF t.needs IS NOT NULL AND NOT res_other_needs_available(t.id, t.needs, p_resource) THEN
        CONTINUE;
      END IF;
    END IF;
    v_n := res_grant_waiter(w.id);
    granted := w.id;
    changes := changes + v_n;
    RETURN;
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION res_grant_next(p_resource text) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  s record;
BEGIN
  PERFORM 1 FROM resources WHERE key = p_resource FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'res_grant_next: unknown resource %', p_resource;
  END IF;
  SELECT * INTO s FROM res_settle(p_resource);
  RETURN s.granted;
END $$;

-- Reap lapsed leases/waiters, ended/held task waiters, yield triggers, and free resources with
-- eligible waiters. Locks ONLY the resources that need work (and skips already-locked ones),
-- so task_claim is never blocked by an idle reap.
CREATE OR REPLACE FUNCTION res_reap() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  k text;
  s record;
  v_keys text[];
  n int := 0;
BEGIN
  SELECT array_agg(DISTINCT q.resource) INTO v_keys
    FROM resource_requests q
    JOIN resources r ON r.key = q.resource
    LEFT JOIN agent_tasks t ON t.id = q.task_id
   WHERE q.status IN ('granted', 'waiting')
     AND (
       (q.status = 'granted' AND q.renewed_at + q.ttl_s * interval '1 second' < now())
       OR (q.status = 'waiting' AND q.task_id IS NULL AND q.renewed_at < now() - interval '120 seconds')
       OR (q.status = 'waiting' AND t.status IN ('done', 'cancelled', 'failed', 'blocked', 'hold'))
       OR (q.status = 'granted' AND q.yield_requested_at IS NULL AND (
             q.granted_at + r.max_hold_s * interval '1 second' < now()
             OR EXISTS (
               SELECT 1
                 FROM resource_requests w
                 LEFT JOIN agent_tasks wt ON wt.id = w.task_id
                WHERE w.resource = q.resource AND w.status = 'waiting'
                  AND (w.task_id IS NULL
                       OR (((wt.needs IS NULL AND wt.status IN ('queued', 'claimed', 'running'))
                            OR (wt.needs IS NOT NULL AND wt.status = 'queued' AND wt.kind = 'task'))
                           AND EXISTS (SELECT 1 FROM agent_heartbeats b
                                        WHERE b.agent = w.agent AND b.at > now() - interval '10 minutes')))
                  AND res_effective_priority(w) >= q.base_priority + (CASE WHEN q.live THEN 10 ELSE 0 END) + 5
             )
           ))
       OR (q.status = 'waiting'
           AND r.enabled
           AND NOT EXISTS (SELECT 1 FROM resource_requests h
                            WHERE h.resource = q.resource AND h.status = 'granted')
           AND res_waiter_eligible(q.id, true))
     );
  IF v_keys IS NULL THEN
    RETURN 0;
  END IF;
  SELECT array_agg(key ORDER BY key) INTO v_keys FROM (
    SELECT key FROM resources WHERE key = ANY (v_keys) ORDER BY key
      FOR NO KEY UPDATE SKIP LOCKED
  ) locked;
  IF v_keys IS NULL THEN
    RETURN 0;
  END IF;
  FOREACH k IN ARRAY v_keys LOOP
    SELECT * INTO s FROM res_settle(k);
    n := n + s.changes;
  END LOOP;
  RETURN n;
END $$;

-- Renew a request without locking resources when the lease/waiter is still live; only lock and
-- settle if it has already lapsed (or ended).
CREATE OR REPLACE FUNCTION res_renew(p_id bigint, p_token uuid)
    RETURNS TABLE(status text, yield_requested boolean, queue_position integer)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  q resource_requests;
  s record;
BEGIN
  SELECT * INTO q FROM resource_requests WHERE id = p_id;
  IF NOT FOUND OR q.token IS DISTINCT FROM p_token THEN
    RAISE EXCEPTION 'res_renew: wrong token for request %', p_id;
  END IF;
  UPDATE resource_requests
     SET renewed_at = now()
   WHERE id = p_id
     AND ((status = 'granted' AND renewed_at + ttl_s * interval '1 second' >= now())
          OR (status = 'waiting' AND (task_id IS NOT NULL OR renewed_at >= now() - interval '120 seconds')));
  IF NOT FOUND AND q.status IN ('waiting', 'granted') THEN
    PERFORM 1 FROM resources WHERE key = q.resource FOR NO KEY UPDATE;
    IF res_expire_lapsed(q.resource) > 0 THEN
      SELECT * INTO s FROM res_settle(q.resource);
    END IF;
    UPDATE resource_requests SET renewed_at = now()
     WHERE id = p_id AND status IN ('waiting', 'granted');
  END IF;
  SELECT * INTO q FROM resource_requests WHERE id = p_id;
  RETURN QUERY SELECT q.status, (q.status = 'granted' AND q.yield_requested_at IS NOT NULL),
                      (SELECT w.position FROM resource_queue w WHERE w.id = p_id);
END $$;

-- End every open request of a task atomically across all its resources: lock all resources in sorted
-- key order first, end all requests, then settle each resource so multi-resource waiters can take
-- the released set together.
CREATE OR REPLACE FUNCTION res_release_task(p_task_id bigint, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  q      resource_requests;
  v_keys text[];
  k      text;
  n      int := 0;
BEGIN
  SELECT array_agg(DISTINCT resource ORDER BY resource) INTO v_keys
    FROM resource_requests
   WHERE task_id = p_task_id AND status IN ('waiting', 'granted');
  IF v_keys IS NULL THEN
    RETURN 0;
  END IF;
  PERFORM 1 FROM resources WHERE key = ANY (v_keys) ORDER BY key
    FOR NO KEY UPDATE;
  FOR q IN
    SELECT * FROM resource_requests
     WHERE task_id = p_task_id AND status IN ('waiting', 'granted')
     ORDER BY resource, id FOR UPDATE
  LOOP
    PERFORM res_end(q.id, coalesce(p_reason, 'task ended'), 'system');
    n := n + 1;
  END LOOP;
  FOREACH k IN ARRAY v_keys LOOP
    PERFORM res_settle(k);
  END LOOP;
  RETURN n;
END $$;

-- Worker-callable release after the dispatcher confirms a cancelled/blocked/held task's process
-- actually stopped (lab finding a). Only releases granted requests when the task is no longer
-- queued/claimed/running and still belonged to p_actor (or claimed_by was cleared).
CREATE OR REPLACE FUNCTION res_release_stopped(p_task_id bigint, p_actor text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  q      resource_requests;
  t      agent_tasks;
  v_keys text[];
  k      text;
  n      int := 0;
BEGIN
  IF coalesce(p_actor, '') = '' THEN
    RAISE EXCEPTION 'res_release_stopped: actor must not be empty';
  END IF;
  SELECT array_agg(DISTINCT resource ORDER BY resource) INTO v_keys
    FROM resource_requests
   WHERE task_id = p_task_id AND status = 'granted';
  IF v_keys IS NULL THEN
    RETURN 0;
  END IF;
  PERFORM 1 FROM resources WHERE key = ANY (v_keys) ORDER BY key
    FOR NO KEY UPDATE;
  -- Plain SELECT after acquiring resource locks: no lock on agent_tasks, no deadlock.
  SELECT * INTO t FROM agent_tasks WHERE id = p_task_id;
  IF NOT FOUND THEN
    RETURN 0;
  END IF;
  IF t.status IN ('queued', 'claimed', 'running')
     OR (t.claimed_by IS NOT NULL AND t.claimed_by <> p_actor) THEN
    RETURN 0;
  END IF;
  FOR q IN
    SELECT * FROM resource_requests
     WHERE task_id = p_task_id AND status = 'granted'
     ORDER BY resource, id FOR UPDATE
  LOOP
    PERFORM res_end(q.id, 'stopped (' || t.status || ')', p_actor);
    n := n + 1;
  END LOOP;
  FOREACH k IN ARRAY v_keys LOOP
    PERFORM res_settle(k);
  END LOOP;
  RETURN n;
END $$;

-- Try to grant all of a task's needs (all-or-nothing, in sorted key order). Always ensures one
-- idempotent waiting/granted request per (task, resource) first. Uses SKIP LOCKED on resources so
-- a claim never waits or deadlocks. Internal.
CREATE OR REPLACE FUNCTION res_acquire(t agent_tasks, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  k        text;
  r        resource_requests;
  v_my     resource_requests;
  v_req_id bigint;
  v_ttl    int := greatest(30, least(86400, t.lease_s));
  v_better boolean;
BEGIN
  FOR k IN SELECT x FROM unnest(t.needs) x GROUP BY x ORDER BY x LOOP
    INSERT INTO resource_requests (resource, agent, holder, why, task_id, base_priority, ttl_s)
    VALUES (k, t.assignee, 'task ' || t.id, left(t.title, 120), t.id, t.priority, v_ttl)
    ON CONFLICT (resource, task_id)
      WHERE task_id IS NOT NULL AND status IN ('waiting', 'granted')
      DO NOTHING
    RETURNING id INTO v_req_id;
    IF v_req_id IS NOT NULL THEN
      INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
      VALUES (k, v_req_id, t.assignee, p_actor, 'request',
              jsonb_build_object('why', left(t.title, 120), 'task_id', t.id,
                                 'base_priority', t.priority, 'live', false));
    END IF;
  END LOOP;

  FOR k IN SELECT x FROM unnest(t.needs) x GROUP BY x ORDER BY x LOOP
    PERFORM 1 FROM resources WHERE key = k AND enabled
      FOR NO KEY UPDATE SKIP LOCKED;
    IF NOT FOUND OR EXISTS (
      SELECT 1 FROM resource_requests
       WHERE resource = k AND status = 'granted' AND task_id IS DISTINCT FROM t.id
    ) THEN
      RETURN false;
    END IF;
    SELECT * INTO v_my FROM resource_requests
     WHERE resource = k AND task_id = t.id AND status IN ('waiting', 'granted');
    IF v_my.status = 'waiting' THEN
      SELECT EXISTS (
        SELECT 1
          FROM resource_requests w
         WHERE w.resource = k AND w.status = 'waiting' AND w.task_id IS DISTINCT FROM t.id
           AND res_waiter_eligible(w.id, true)
           AND (res_effective_priority(w) > res_effective_priority(v_my)
                OR (res_effective_priority(w) = res_effective_priority(v_my)
                    AND (w.requested_at, w.id) < (v_my.requested_at, v_my.id)))
      ) INTO v_better;
      IF v_better THEN
        RETURN false;
      END IF;
    END IF;
  END LOOP;

  FOR r IN
    SELECT * FROM resource_requests
     WHERE task_id = t.id AND status IN ('waiting', 'granted')
     ORDER BY resource, id FOR UPDATE
  LOOP
    UPDATE resource_requests
       SET status = 'granted',
           granted_at = coalesce(granted_at, now()),
           renewed_at = now(),
           ttl_s = v_ttl
     WHERE id = r.id;
    IF r.status = 'waiting' THEN
      INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
      VALUES (r.resource, r.id, r.agent, p_actor, 'grant',
              jsonb_build_object('holder', r.holder,
                                 'effective_priority', res_effective_priority(r),
                                 'task_id', t.id));
    END IF;
  END LOOP;
  RETURN true;
END $$;

-- Claim the highest-priority queued task whose needs are all granted to it or free with no
-- better waiter; skip tasks whose resource is busy (leaving one waiting request per need) so the
-- lane is never blocked. Tasks with needs IS NULL behave identically to baseline.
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

-- Heartbeat also renews the task's granted resource leases; returns false if any needed grant
-- was taken or lost so the dispatcher stops the worker.
CREATE OR REPLACE FUNCTION task_heartbeat(p_id bigint, p_claimer text, p_progress jsonb) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_old_state text;
  v_new_state text;
  v_needs     text[];
  v_held      int;
BEGIN
  SELECT progress->>'state', needs INTO v_old_state, v_needs FROM agent_tasks
   WHERE id = p_id AND claimed_by = p_claimer AND status IN ('claimed','running')
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE agent_tasks
     SET heartbeat_at = now(), progress = coalesce(p_progress, progress),
         lease_until = now() + make_interval(secs => lease_s), updated_at = now()
   WHERE id = p_id
  RETURNING progress->>'state' INTO v_new_state;
  IF v_new_state IS DISTINCT FROM v_old_state THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_claimer, 'heartbeat_state', v_new_state);
  END IF;
  IF v_needs IS NOT NULL THEN
    UPDATE resource_requests SET renewed_at = now()
     WHERE task_id = p_id AND status = 'granted';
    GET DIAGNOSTICS v_held = ROW_COUNT;
    IF v_held < cardinality(v_needs) THEN
      RETURN false;
    END IF;
  END IF;
  RETURN true;
END $$;

-- Finish a claimed/running task. 'done' and 'failed' release requests at once; 'blocked' cancels
-- waiting requests only and keeps grants until res_release_stopped() confirms the worker stopped.
CREATE OR REPLACE FUNCTION task_finish(
    p_id bigint,
    p_actor text,
    p_status text,
    p_result text DEFAULT NULL::text,
    p_result_url text DEFAULT NULL::text,
    p_error text DEFAULT NULL::text
) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF p_status IS NULL OR p_status NOT IN ('done','blocked','failed') THEN
    RAISE EXCEPTION 'invalid finish status: %', p_status;
  END IF;
  UPDATE agent_tasks
     SET status = p_status, result = p_result, result_url = p_result_url,
         error = p_error, lease_until = NULL, updated_at = now()
   WHERE id = p_id AND status IN ('claimed','running');
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, p_status, coalesce(p_result, p_error));
  PERFORM pg_notify('agent_task_events', p_id::text);
  IF p_status = 'blocked' THEN
    PERFORM res_cancel_task_waiters(p_id, p_actor, 'blocked');
  ELSE
    PERFORM res_release_task(p_id, p_status);
  END IF;
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION task_crashed(p_id bigint, p_claimer text, p_reason text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t        agent_tasks;
  v_reason text := coalesce(p_reason, 'unknown reason');
  v_note   text;
BEGIN
  SELECT * INTO t FROM agent_tasks
   WHERE id = p_id AND claimed_by = p_claimer AND status IN ('claimed','running')
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  IF t.attempt < t.max_attempts THEN
    v_note := 'previous attempt crashed: ' || v_reason;
    UPDATE agent_tasks
       SET status = 'queued', claimed_by = NULL, lease_until = NULL, started_at = NULL,
           heartbeat_at = NULL, progress = '{}'::jsonb, updated_at = now()
     WHERE id = p_id;
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_claimer, 'requeued', v_note);
    PERFORM pg_notify('agent_tasks_' || t.assignee, p_id::text);
    PERFORM res_release_task(p_id, 'crashed');
  ELSE
    PERFORM task_finish(p_id, p_claimer, 'failed', NULL, NULL, v_reason);
  END IF;
  RETURN true;
END $$;

-- Reap expired leases: lock task rows first (SKIP LOCKED), then lock all needed resources in
-- sorted key order before releasing each task so multi-task reaps never deadlock.
CREATE OR REPLACE FUNCTION task_reap() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t       record;
  v_ids   bigint[];
  v_count int := 0;
BEGIN
  SELECT array_agg(id ORDER BY id) INTO v_ids FROM (
    SELECT id FROM agent_tasks
     WHERE status IN ('claimed','running') AND lease_until < now()
     ORDER BY id
       FOR UPDATE SKIP LOCKED
  ) s;
  IF v_ids IS NULL THEN
    RETURN 0;
  END IF;
  PERFORM 1 FROM resources
   WHERE key IN (
     SELECT unnest(needs) FROM agent_tasks WHERE id = ANY (v_ids) AND needs IS NOT NULL
     UNION
     SELECT resource FROM resource_requests WHERE task_id = ANY (v_ids) AND status IN ('waiting', 'granted')
   )
   ORDER BY key FOR NO KEY UPDATE;
  FOR t IN SELECT id, claimed_by FROM agent_tasks WHERE id = ANY (v_ids) ORDER BY id LOOP
    IF task_crashed(t.id, t.claimed_by,
                    'lease expired (claimed by ' || t.claimed_by || ')') THEN
      v_count := v_count + 1;
    END IF;
  END LOOP;
  RETURN v_count;
END $$;

-- Cancel a task: queued/hold/blocked/failed release all requests; claimed/running cancel only waiting
-- requests and keep grants until res_release_stopped() confirms the worker process stopped.
CREATE OR REPLACE FUNCTION task_cancel(p_id bigint, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_was text;
BEGIN
  SELECT status INTO v_was FROM agent_tasks
   WHERE id = p_id AND status IN ('queued','claimed','running','hold','blocked','failed')
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE agent_tasks
     SET status = 'cancelled', hold_reason = NULL, lease_until = NULL, updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind)
  VALUES (p_id, p_actor, 'cancelled');
  IF v_was IN ('claimed', 'running') THEN
    PERFORM res_cancel_task_waiters(p_id, p_actor, 'cancelled');
  ELSE
    PERFORM res_release_task(p_id, 'cancelled');
  END IF;
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION task_hold(p_id bigint, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  UPDATE agent_tasks
     SET status = 'hold', hold_reason = 'manual', updated_at = now()
   WHERE id = p_id AND status IN ('queued','hold');
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'held', 'manual');
  PERFORM res_release_task(p_id, 'held');
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION task_dep_add(p_id bigint, p_actor text, p_depends_on bigint) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t            agent_tasks;
  v_dep_status text;
  v_hold       boolean := false;
BEGIN
  IF p_id = p_depends_on THEN
    RETURN 'self';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtext('agent_task_deps'));
  SELECT * INTO t FROM agent_tasks WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  SELECT status INTO v_dep_status FROM agent_tasks WHERE id = p_depends_on;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF t.status IN ('claimed','running') THEN
    RETURN 'locked';
  END IF;
  IF EXISTS (SELECT 1 FROM agent_task_deps WHERE task_id = p_id AND depends_on = p_depends_on) THEN
    RETURN 'exists';
  END IF;
  IF EXISTS (
    WITH RECURSIVE reach(id) AS (
      SELECT depends_on FROM agent_task_deps WHERE task_id = p_depends_on
      UNION
      SELECT d.depends_on FROM agent_task_deps d JOIN reach r ON d.task_id = r.id
    )
    SELECT 1 FROM reach WHERE id = p_id
  ) THEN
    RETURN 'cycle';
  END IF;

  INSERT INTO agent_task_deps (task_id, depends_on) VALUES (p_id, p_depends_on);
  IF v_dep_status <> 'done' AND t.started_at IS NULL
     AND (t.status = 'queued' OR (t.status = 'hold' AND t.hold_reason = 'scheduled')) THEN
    v_hold := true;
    UPDATE agent_tasks SET status = 'hold', hold_reason = 'deps', updated_at = now() WHERE id = p_id;
    PERFORM res_release_task(p_id, 'held (deps)');
  ELSE
    UPDATE agent_tasks SET updated_at = now() WHERE id = p_id;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'dep_added',
          '#' || p_depends_on || CASE WHEN v_hold THEN '; hold (deps)' ELSE '' END);
  RETURN 'ok';
END $$;

CREATE OR REPLACE FUNCTION task_schedule(p_id bigint, p_actor text, p_changes jsonb) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t           agent_tasks;
  c           jsonb := p_changes;
  v_has_start boolean;
  v_has_due   boolean;
  v_start     timestamptz;
  v_due       timestamptz;
  v_wait      text;
BEGIN
  IF coalesce(p_actor, '') = '' THEN
    RAISE EXCEPTION 'task_schedule: actor must be non-empty';
  END IF;
  IF c IS NULL OR jsonb_typeof(c) <> 'object' THEN
    RETURN 'invalid:changes';
  END IF;
  v_has_start := c ? 'start_after';
  v_has_due := c ? 'due_at';
  IF NOT (v_has_start OR v_has_due)
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(c) k WHERE k NOT IN ('start_after', 'due_at')) THEN
    RETURN 'invalid:changes';
  END IF;
  BEGIN
    v_start := (c ->> 'start_after')::timestamptz;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
    RETURN 'invalid:start_after';
  END;
  BEGIN
    v_due := (c ->> 'due_at')::timestamptz;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
    RETURN 'invalid:due_at';
  END;

  SELECT * INTO t FROM agent_tasks WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF v_has_start AND t.status NOT IN ('queued', 'hold') AND t.start_after IS DISTINCT FROM v_start THEN
    RETURN 'locked';
  END IF;

  IF v_has_due AND t.due_at IS DISTINCT FROM v_due THEN
    UPDATE agent_tasks SET due_at = v_due, updated_at = now() WHERE id = p_id;
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_actor, 'scheduled',
            CASE WHEN v_due IS NULL THEN 'due date cleared' ELSE 'due ' || task_time_text(v_due) END);
  END IF;

  IF v_has_start AND t.start_after IS DISTINCT FROM v_start THEN
    UPDATE agent_tasks SET start_after = v_start, updated_at = now() WHERE id = p_id;
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_actor, 'scheduled',
            CASE WHEN v_start IS NULL THEN 'planned start cleared'
                 ELSE 'planned start ' || task_time_text(v_start) END);
    IF t.status = 'queued' AND v_start > now() THEN
      UPDATE agent_tasks SET status = 'hold', hold_reason = 'scheduled', updated_at = now() WHERE id = p_id;
      PERFORM res_release_task(p_id, 'held (scheduled)');
    ELSIF t.status = 'hold' AND t.hold_reason = 'scheduled' AND NOT coalesce(v_start > now(), false) THEN
      v_wait := task_wait_reason(p_id);
      IF v_wait = 'deps' THEN
        UPDATE agent_tasks SET hold_reason = 'deps', updated_at = now() WHERE id = p_id;
      ELSE
        UPDATE agent_tasks SET status = 'queued', hold_reason = NULL, updated_at = now() WHERE id = p_id;
        INSERT INTO agent_task_events (task_id, actor, kind, detail)
        VALUES (p_id, p_actor, 'released', 'planned start ' ||
                CASE WHEN v_start IS NULL THEN 'cleared' ELSE 'moved to ' || task_time_text(v_start) END);
        PERFORM pg_notify('agent_tasks_' || t.assignee, p_id::text);
      END IF;
    END IF;
  END IF;
  RETURN 'ok';
END $$;

CREATE OR REPLACE FUNCTION task_close(
    p_id bigint,
    p_actor text,
    p_result text DEFAULT NULL::text,
    p_result_url text DEFAULT NULL::text
) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  UPDATE agent_tasks
     SET status = 'done', hold_reason = NULL,
         result = coalesce(p_result, result), result_url = coalesce(p_result_url, result_url),
         lease_until = NULL, updated_at = now()
   WHERE id = p_id
     AND (status IN ('queued','hold','blocked','failed')
          OR (status = 'running' AND lease_until IS NULL AND claimed_by = p_actor));
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'done', p_result);
  PERFORM pg_notify('agent_task_events', p_id::text);
  PERFORM res_release_task(p_id, 'done');
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION task_retry(p_id bigint, p_actor text, p_note text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_assignee text;
BEGIN
  UPDATE agent_tasks
     SET status = 'queued',
         brief = brief || coalesce(E'\n\nRetry note from ' || p_actor || ': ' || nullif(p_note, ''), ''),
         max_attempts = attempt + 1, claimed_by = NULL, lease_until = NULL, started_at = NULL,
         heartbeat_at = NULL, progress = '{}'::jsonb,
         result = NULL, result_url = NULL, error = NULL, updated_at = now()
   WHERE id = p_id AND status IN ('blocked','failed')
  RETURNING assignee INTO v_assignee;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'retried', p_note);
  PERFORM pg_notify('agent_tasks_' || v_assignee, p_id::text);
  PERFORM res_release_task(p_id, 'retried');
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION task_reopen(
    p_id bigint,
    p_actor text,
    p_hold boolean DEFAULT false
) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_assignee text;
  v_unmet    boolean;
  v_start    timestamptz;
  v_status   text := 'queued';
  v_reason   text;
BEGIN
  SELECT assignee, start_after INTO v_assignee, v_start FROM agent_tasks
   WHERE id = p_id AND status IN ('done','cancelled') FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  SELECT EXISTS (SELECT 1 FROM agent_task_deps d JOIN agent_tasks dt ON dt.id = d.depends_on
                  WHERE d.task_id = p_id AND dt.status <> 'done')
    INTO v_unmet;
  IF coalesce(p_hold, false) THEN
    v_status := 'hold'; v_reason := 'manual';
  ELSIF v_unmet THEN
    v_status := 'hold'; v_reason := 'deps';
  ELSIF v_start > now() THEN
    v_status := 'hold'; v_reason := 'scheduled';
  END IF;
  UPDATE agent_tasks
     SET status = v_status, hold_reason = v_reason,
         started_at = NULL, claimed_by = NULL, lease_until = NULL, updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'reopened', v_status || coalesce(' (' || v_reason || ')', ''));
  PERFORM res_release_task(p_id, 'reopened');
  IF v_status = 'queued' THEN
    PERFORM pg_notify('agent_tasks_' || v_assignee, p_id::text);
  END IF;
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION
  res_cancel_task_waiters(bigint, text, text),
  res_other_needs_available(bigint, text[], text),
  res_grant_waiter(bigint),
  res_waiter_eligible(bigint, boolean),
  res_settle(text),
  res_grant_next(text),
  res_reap(),
  res_renew(bigint, uuid),
  res_release_task(bigint, text),
  res_release_stopped(bigint, text),
  res_acquire(agent_tasks, text),
  task_claim(text, text),
  task_heartbeat(bigint, text, jsonb),
  task_finish(bigint, text, text, text, text, text),
  task_crashed(bigint, text, text),
  task_reap(),
  task_cancel(bigint, text),
  task_hold(bigint, text),
  task_dep_add(bigint, text, bigint),
  task_schedule(bigint, text, jsonb),
  task_close(bigint, text, text, text),
  task_retry(bigint, text, text),
  task_reopen(bigint, text, boolean)
  FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION
      res_grant_next(text),
      res_reap(),
      res_renew(bigint, uuid),
      res_release_task(bigint, text),
      res_release_stopped(bigint, text),
      task_claim(text, text),
      task_heartbeat(bigint, text, jsonb),
      task_finish(bigint, text, text, text, text, text),
      task_crashed(bigint, text, text),
      task_reap(),
      task_cancel(bigint, text),
      task_hold(bigint, text),
      task_dep_add(bigint, text, bigint),
      task_schedule(bigint, text, jsonb),
      task_close(bigint, text, text, text),
      task_retry(bigint, text, text),
      task_reopen(bigint, text, boolean)
      TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    GRANT EXECUTE ON FUNCTION
      res_reap(),
      res_release_stopped(bigint, text),
      task_claim(text, text),
      task_heartbeat(bigint, text, jsonb),
      task_finish(bigint, text, text, text, text, text),
      task_crashed(bigint, text, text),
      task_reap()
      TO agent_workers;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lease_users') THEN
    GRANT EXECUTE ON FUNCTION
      res_renew(bigint, uuid)
      TO lease_users;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
    GRANT EXECUTE ON FUNCTION
      task_cancel(bigint, text),
      task_hold(bigint, text),
      task_dep_add(bigint, text, bigint),
      task_close(bigint, text, text, text),
      task_retry(bigint, text, text),
      task_reopen(bigint, text, boolean)
      TO taskdesk_app;
  END IF;
END $$;
