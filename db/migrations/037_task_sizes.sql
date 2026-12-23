-- 037_task_sizes.sql (task 2161): every task or admin row has a size, XS to XL.
-- (1) CHECK: size is XS, S, M, L, XL or NULL.
-- (2) Trigger: a new row of kind task or admin needs a size, and a size cannot be cleared; an epic or gate
--     that becomes a task or admin row needs one too. Epics and gates need
--     none (they group or wait; they are not work). No NOT NULL: old closed rows without a size stay editable.
-- (3) task_enqueue gets p_size. The 8- and 9-argument overloads are dropped so one function remains and a call
--     with fewer arguments can never be ambiguous.
-- (4) task_claim skips XL rows: an XL row is split into child tasks before any work starts.
-- Safe to apply twice.

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                  WHERE conname = 'agent_tasks_size_check' AND conrelid = 'agent_tasks'::regclass) THEN
    ALTER TABLE agent_tasks
      ADD CONSTRAINT agent_tasks_size_check CHECK (size IS NULL OR size IN ('XS', 'S', 'M', 'L', 'XL'));
  END IF;
END $$;

CREATE OR REPLACE FUNCTION agent_tasks_size_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.size IS NULL AND NEW.kind IN ('task', 'admin') THEN
      RAISE EXCEPTION 'a % row needs a size: XS, S, M, L or XL (XL is split into child tasks before it starts)', NEW.kind
        USING ERRCODE = 'check_violation';
    END IF;
  ELSIF NEW.size IS NULL AND OLD.size IS NOT NULL THEN
    RAISE EXCEPTION 'task %: a size cannot be cleared', OLD.id USING ERRCODE = 'check_violation';
  ELSIF NEW.size IS NULL AND NEW.kind IN ('task', 'admin') AND OLD.kind NOT IN ('task', 'admin') THEN
    RAISE EXCEPTION 'task %: becoming a % row needs a size: XS, S, M, L or XL', OLD.id, NEW.kind
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS agent_tasks_size_guard ON agent_tasks;
CREATE TRIGGER agent_tasks_size_guard
  BEFORE INSERT OR UPDATE OF size, kind ON agent_tasks
  FOR EACH ROW
  EXECUTE FUNCTION agent_tasks_size_guard();

DROP FUNCTION IF EXISTS task_enqueue(text, text, text, text, text, text, integer, integer);
DROP FUNCTION IF EXISTS task_enqueue(text, text, text, text, text, text, integer, integer, text[]);

CREATE OR REPLACE FUNCTION task_enqueue(
    p_created_by text,
    p_assignee text,
    p_title text,
    p_brief text,
    p_workdir text DEFAULT NULL,
    p_github_ref text DEFAULT NULL,
    p_priority integer DEFAULT 0,
    p_max_attempts integer DEFAULT 2,
    p_needs text[] DEFAULT NULL,
    p_size text DEFAULT NULL
) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_id bigint;
BEGIN
  INSERT INTO agent_tasks
    (created_by, assignee, title, brief, workdir, github_ref, priority, max_attempts, needs, size, updated_at)
  VALUES
    (p_created_by, p_assignee, p_title, p_brief, p_workdir, p_github_ref,
     coalesce(p_priority, 0), coalesce(p_max_attempts, 2), task_validate_needs(p_needs), p_size, now())
  RETURNING id INTO v_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (v_id, p_created_by, 'created', p_title);
  PERFORM pg_notify('agent_tasks_' || p_assignee, v_id::text);
  RETURN v_id;
END $$;

-- task_claim as in 033, plus: XL rows are never claimed.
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

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION task_enqueue(text, text, text, text, text, text, integer, integer, text[], text) TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    GRANT EXECUTE ON FUNCTION task_enqueue(text, text, text, text, text, text, integer, integer, text[], text) TO agent_workers;
  END IF;
END $$;
