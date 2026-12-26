-- 056_rl_dead_pid.sql (task 1634): store holder pid_start, add same-host dead-pid release
-- (res_host_requests, res_release_dead), and index resource_events (request_id).

ALTER TABLE resource_requests ADD COLUMN IF NOT EXISTS pid_start text;

CREATE INDEX IF NOT EXISTS resource_events_request_id_idx ON resource_events (request_id);

-- DROP FUNCTION also drops the grants. Remember who may call the two functions that get one more argument (a site gives
-- its own login roles rights this file does not know) and grant the new versions to the same roles below.
CREATE TEMP TABLE rl_old_grants AS
SELECT p.proname::text AS fn, a.grantee::regrole::text AS role
  FROM pg_proc p, aclexplode(p.proacl) a
 WHERE p.oid IN (to_regprocedure('res_request(text,text,text,text,bigint,integer,boolean,integer,text,integer)'),
                 to_regprocedure('res_take(text,text,text,text,text,bigint,integer,text,integer)'))
   AND a.privilege_type = 'EXECUTE' AND a.grantee <> 0 AND a.grantee <> p.proowner;

DROP FUNCTION IF EXISTS res_request(text, text, text, text, bigint, integer, boolean, integer, text, integer);
CREATE OR REPLACE FUNCTION res_request(
  p_resource text, p_agent text, p_holder text, p_why text DEFAULT NULL, p_task_id bigint DEFAULT NULL,
  p_priority int DEFAULT NULL, p_live boolean DEFAULT false, p_ttl_s int DEFAULT 900,
  p_host text DEFAULT NULL, p_pid int DEFAULT NULL, p_pid_start text DEFAULT NULL
) RETURNS TABLE(id bigint, token uuid, status text, queue_position int, holder_agent text, holder text,
                holder_why text, held_s int, yield_requested boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
#variable_conflict use_column
DECLARE
  r        resources;
  v_id     bigint;
  v_base   int;
BEGIN
  SELECT * INTO r FROM resources WHERE key = p_resource FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'res_request: unknown resource %', p_resource;
  END IF;
  IF NOT r.enabled THEN
    RAISE EXCEPTION 'res_request: resource % is disabled', p_resource;
  END IF;
  PERFORM res_expire_lapsed(p_resource);

  -- Idempotent: the same holder, or the same task, already has a live row.
  SELECT q.id INTO v_id
    FROM resource_requests q
   WHERE q.resource = p_resource AND q.status IN ('waiting', 'granted')
     AND ((q.agent = p_agent AND q.holder = p_holder) OR (p_task_id IS NOT NULL AND q.task_id = p_task_id))
   ORDER BY q.id LIMIT 1;
  IF FOUND THEN
    UPDATE resource_requests q
       SET renewed_at = now(), why = coalesce(p_why, q.why), pid = coalesce(p_pid, q.pid),
           pid_start = CASE WHEN p_pid IS NOT NULL THEN p_pid_start ELSE q.pid_start END,
           host = coalesce(p_host, q.host), ttl_s = p_ttl_s, live = q.live OR p_live,
           base_priority = coalesce(p_priority, q.base_priority)
     WHERE q.id = v_id;
  ELSE
    v_base := coalesce(p_priority,
                       (SELECT t.priority FROM agent_tasks t WHERE t.id = p_task_id), 0);
    INSERT INTO resource_requests (resource, agent, holder, why, task_id, base_priority, live, ttl_s,
                                   host, pid, pid_start)
    VALUES (p_resource, p_agent, p_holder, p_why, p_task_id, v_base, p_live, p_ttl_s,
            p_host, p_pid, p_pid_start)
    RETURNING resource_requests.id INTO v_id;
    INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
    VALUES (p_resource, v_id, p_agent, p_holder, 'request',
            jsonb_build_object('why', p_why, 'task_id', p_task_id, 'base_priority', v_base, 'live', p_live));
  END IF;

  PERFORM res_settle(p_resource);
  RETURN QUERY SELECT * FROM res_view(v_id);
END $$;

DROP FUNCTION IF EXISTS res_take(text, text, text, text, text, bigint, integer, text, integer);
CREATE OR REPLACE FUNCTION res_take(
  p_resource text, p_agent text, p_holder text, p_actor text, p_why text DEFAULT NULL,
  p_task_id bigint DEFAULT NULL, p_ttl_s int DEFAULT 900, p_host text DEFAULT NULL,
  p_pid int DEFAULT NULL, p_pid_start text DEFAULT NULL
) RETURNS TABLE(id bigint, token uuid, status text, queue_position int, holder_agent text, holder text,
                holder_why text, held_s int, yield_requested boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
#variable_conflict use_column
DECLARE
  r      resources;
  old    resource_requests;
  v_id   bigint;
  v_old  jsonb := NULL;
BEGIN
  SELECT * INTO r FROM resources WHERE key = p_resource FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'res_take: unknown resource %', p_resource;
  END IF;
  IF NOT r.enabled THEN
    RAISE EXCEPTION 'res_take: resource % is disabled', p_resource;
  END IF;
  PERFORM res_expire_lapsed(p_resource);

  SELECT q.id INTO v_id
    FROM resource_requests q
   WHERE q.resource = p_resource AND q.status IN ('waiting', 'granted')
     AND ((q.agent = p_agent AND q.holder = p_holder) OR (p_task_id IS NOT NULL AND q.task_id = p_task_id))
   ORDER BY q.id LIMIT 1;

  SELECT * INTO old FROM resource_requests
   WHERE resource = p_resource AND status = 'granted' AND id IS DISTINCT FROM v_id;
  IF FOUND THEN
    UPDATE resource_requests
       SET status = 'taken', ended_at = now(),
           end_reason = 'taken by ' || p_agent || '/' || p_holder || ' (actor ' || p_actor || ')'
     WHERE id = old.id;
    v_old := jsonb_build_object('request_id', old.id, 'agent', old.agent, 'holder', old.holder,
                                'task_id', old.task_id);
  END IF;

  IF v_id IS NULL THEN
    INSERT INTO resource_requests (resource, agent, holder, why, task_id, base_priority, ttl_s,
                                   host, pid, pid_start, status, granted_at)
    VALUES (p_resource, p_agent, p_holder, p_why, p_task_id,
            coalesce((SELECT t.priority FROM agent_tasks t WHERE t.id = p_task_id), 0),
            p_ttl_s, p_host, p_pid, p_pid_start, 'granted', now())
    RETURNING resource_requests.id INTO v_id;
  ELSE
    UPDATE resource_requests q
       SET status = 'granted', granted_at = coalesce(
             CASE WHEN q.status = 'granted' THEN q.granted_at END, now()),
           renewed_at = now(), why = coalesce(p_why, q.why), ttl_s = p_ttl_s,
           host = coalesce(p_host, q.host), pid = coalesce(p_pid, q.pid),
           pid_start = CASE WHEN p_pid IS NOT NULL THEN p_pid_start ELSE q.pid_start END
     WHERE q.id = v_id;
  END IF;

  INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
  VALUES (p_resource, v_id, p_agent, p_actor, 'take',
          jsonb_build_object('holder', p_holder, 'why', p_why, 'task_id', p_task_id, 'from', v_old));
  PERFORM pg_notify('resource_granted', p_agent || ':' || v_id);
  PERFORM pg_notify('resource_granted_' || p_agent, v_id::text);
  RETURN QUERY SELECT * FROM res_view(v_id);
END $$;

-- Live requests on a host that carry a pid, so clients on that host can detect dead holders/waiters
-- without direct SELECT on resource_requests.
CREATE OR REPLACE FUNCTION res_host_requests(p_host text)
RETURNS TABLE(id bigint, resource text, status text, pid int, pid_start text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
  SELECT r.id, r.resource, r.status, r.pid, r.pid_start
    FROM resource_requests r
   WHERE r.host = p_host
     AND r.status IN ('waiting', 'granted')
     AND r.pid IS NOT NULL AND r.pid > 0
   ORDER BY r.resource, r.id
$$;

-- End a request whose host and pid match (caller confirmed the pid is gone or reused), log as
-- 'expire' with reason 'holder pid gone', and settle the resource so the next waiter is granted.
CREATE OR REPLACE FUNCTION res_release_dead(p_id bigint, p_host text, p_pid int)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  q resource_requests;
BEGIN
  IF coalesce(p_host, '') = '' OR p_pid IS NULL OR p_pid <= 0 THEN
    RETURN false;
  END IF;
  SELECT * INTO q FROM resource_requests WHERE id = p_id;
  IF NOT FOUND OR q.status NOT IN ('waiting', 'granted')
     OR q.host IS DISTINCT FROM p_host OR q.pid IS DISTINCT FROM p_pid THEN
    RETURN false;
  END IF;

  PERFORM 1 FROM resources WHERE key = q.resource FOR UPDATE;
  SELECT * INTO q FROM resource_requests
   WHERE id = p_id AND status IN ('waiting', 'granted') AND host = p_host AND pid = p_pid;
  IF NOT FOUND THEN
    RETURN false;
  END IF;

  UPDATE resource_requests
     SET status = 'expired',
         ended_at = now(),
         end_reason = 'holder pid gone'
   WHERE id = q.id;
  INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
  VALUES (q.resource, q.id, q.agent, 'system', 'expire',
          jsonb_build_object('holder', q.holder, 'reason', 'holder pid gone',
                             'host', q.host, 'pid', q.pid));
  PERFORM res_settle(q.resource);
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION
  res_request(text, text, text, text, bigint, integer, boolean, integer, text, integer, text),
  res_take(text, text, text, text, text, bigint, integer, text, integer, text),
  res_host_requests(text),
  res_release_dead(bigint, text, integer)
  FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION
      res_request(text, text, text, text, bigint, integer, boolean, integer, text, integer, text),
      res_take(text, text, text, text, text, bigint, integer, text, integer, text),
      res_host_requests(text),
      res_release_dead(bigint, text, integer)
      TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lease_users') THEN
    GRANT EXECUTE ON FUNCTION
      res_request(text, text, text, text, bigint, integer, boolean, integer, text, integer, text),
      res_take(text, text, text, text, text, bigint, integer, text, integer, text),
      res_host_requests(text),
      res_release_dead(bigint, text, integer)
      TO lease_users;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
    GRANT EXECUTE ON FUNCTION
      res_take(text, text, text, text, text, bigint, integer, text, integer, text)
      TO taskdesk_app;
  END IF;
END $$;

DO $$
DECLARE g record;
BEGIN
  FOR g IN SELECT * FROM rl_old_grants LOOP
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %s',
                   CASE g.fn
                     WHEN 'res_request' THEN 'res_request(text,text,text,text,bigint,integer,boolean,integer,text,integer,text)'
                     ELSE 'res_take(text,text,text,text,text,bigint,integer,text,integer,text)'
                   END, g.role);
  END LOOP;
END $$;
DROP TABLE rl_old_grants;
