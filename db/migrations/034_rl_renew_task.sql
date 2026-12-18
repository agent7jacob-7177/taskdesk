-- 034_rl_renew_task.sql (task 1443): worker-callable renewal for all granted
-- resource requests of a claimed/running task, returning yield_requested state.
-- Rollback: taskdesk-site/db/rollback/034_rl_renew_task_rollback.sql (in code7).

CREATE OR REPLACE FUNCTION res_renew_task(p_task_id bigint, p_actor text)
    RETURNS TABLE(request_id bigint, resource text, status text, yield_requested boolean)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  q resource_requests;
  r record;
BEGIN
  IF coalesce(p_actor, '') = '' THEN
    RAISE EXCEPTION 'res_renew_task: actor must not be empty';
  END IF;
  PERFORM 1 FROM agent_tasks
   WHERE id = p_task_id AND claimed_by = p_actor AND status IN ('claimed', 'running');
  IF NOT FOUND THEN
    RETURN;
  END IF;
  FOR q IN
    SELECT * FROM resource_requests
     WHERE task_id = p_task_id AND status = 'granted'
     ORDER BY resource, id
  LOOP
    SELECT * INTO r FROM res_renew(q.id, q.token);
    request_id := q.id;
    resource := q.resource;
    status := r.status;
    yield_requested := r.yield_requested;
    RETURN NEXT;
  END LOOP;
END $$;

REVOKE ALL ON FUNCTION res_renew_task(bigint, text) FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION res_renew_task(bigint, text) TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    GRANT EXECUTE ON FUNCTION res_renew_task(bigint, text) TO agent_workers;
  END IF;
END $$;
