-- 032_rl_task_needs.sql (task 1441): agent_tasks.needs column + validation against enabled resources,
-- and p_needs overloads on task_enqueue and task_plan.
-- Rollback: taskdesk-site/db/rollback/032_rl_task_needs_rollback.sql (in code7).

ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS needs text[];

COMMENT ON COLUMN agent_tasks.needs IS
  'Resource keys (resources.key) the task needs while running. NULL = none.';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conname = 'agent_tasks_needs_check'
       AND conrelid = 'agent_tasks'::regclass
  ) THEN
    ALTER TABLE agent_tasks
      ADD CONSTRAINT agent_tasks_needs_check CHECK (needs IS NULL OR cardinality(needs) > 0);
  END IF;
END $$;

-- Normalize a list of resource keys (sorted, unique, empty -> NULL) and verify
-- every key names an enabled row in resources.
CREATE OR REPLACE FUNCTION task_validate_needs(p_needs text[]) RETURNS text[]
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_needs text[];
  v_bad text;
BEGIN
  IF p_needs IS NULL THEN
    RETURN NULL;
  END IF;
  SELECT array_agg(DISTINCT k ORDER BY k) INTO v_needs
    FROM unnest(p_needs) AS k
   WHERE k IS NOT NULL;
  IF v_needs IS NULL THEN
    RETURN NULL;
  END IF;
  SELECT k INTO v_bad
    FROM unnest(v_needs) AS k
   WHERE NOT EXISTS (SELECT 1 FROM resources r WHERE r.key = k)
   LIMIT 1;
  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'task_validate_needs: unknown resource %', v_bad;
  END IF;
  SELECT k INTO v_bad
    FROM unnest(v_needs) AS k
   WHERE EXISTS (SELECT 1 FROM resources r WHERE r.key = k AND NOT r.enabled)
   LIMIT 1;
  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'task_validate_needs: resource % is disabled', v_bad;
  END IF;
  RETURN v_needs;
END $$;

CREATE OR REPLACE FUNCTION agent_tasks_validate_needs() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF NEW.needs IS NOT NULL THEN
    NEW.needs := task_validate_needs(NEW.needs);
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS agent_tasks_validate_needs ON agent_tasks;
CREATE TRIGGER agent_tasks_validate_needs
  BEFORE INSERT OR UPDATE OF needs ON agent_tasks
  FOR EACH ROW
  EXECUTE FUNCTION agent_tasks_validate_needs();

-- Overload with p_needs (the 8-arg baseline signature stays for existing callers and role-grant scripts).
CREATE OR REPLACE FUNCTION task_enqueue(
    p_created_by text,
    p_assignee text,
    p_title text,
    p_brief text,
    p_workdir text,
    p_github_ref text,
    p_priority integer,
    p_max_attempts integer,
    p_needs text[]
) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_id bigint;
BEGIN
  INSERT INTO agent_tasks
    (created_by, assignee, title, brief, workdir, github_ref, priority, max_attempts, needs, updated_at)
  VALUES
    (p_created_by, p_assignee, p_title, p_brief, p_workdir, p_github_ref,
     coalesce(p_priority, 0), coalesce(p_max_attempts, 2), task_validate_needs(p_needs), now())
  RETURNING id INTO v_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (v_id, p_created_by, 'created', p_title);
  PERFORM pg_notify('agent_tasks_' || p_assignee, v_id::text);
  RETURN v_id;
END $$;

-- Overload with p_needs (the 16-arg baseline signature stays for existing callers and role-grant scripts).
CREATE OR REPLACE FUNCTION task_plan(
    p_created_by text,
    p_assignee text,
    p_title text,
    p_brief text,
    p_project text,
    p_phase text,
    p_kind text,
    p_labels text[],
    p_size text,
    p_parent_id bigint,
    p_depends_on bigint[],
    p_hold boolean,
    p_workdir text,
    p_github_ref text,
    p_priority integer,
    p_max_attempts integer,
    p_needs text[]
) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_id bigint;
  v_deps bigint[] := coalesce(p_depends_on, '{}');
  v_unmet boolean;
  v_status text := 'queued';
  v_reason text;
BEGIN
  SELECT EXISTS (SELECT 1 FROM agent_tasks WHERE id = ANY(v_deps) AND status <> 'done')
    INTO v_unmet;
  IF coalesce(p_hold, false) THEN
    v_status := 'hold'; v_reason := 'manual';
  ELSIF v_unmet THEN
    v_status := 'hold'; v_reason := 'deps';
  END IF;
  INSERT INTO agent_tasks
    (created_by, assignee, title, brief, workdir, github_ref, priority, max_attempts,
     project, phase, kind, labels, size, parent_id, status, hold_reason, needs, updated_at)
  VALUES
    (p_created_by, p_assignee, p_title, coalesce(p_brief, ''), p_workdir, p_github_ref,
     coalesce(p_priority, 0), coalesce(p_max_attempts, 2),
     p_project, p_phase, coalesce(p_kind, 'task'), coalesce(p_labels, '{}'), p_size,
     p_parent_id, v_status, v_reason, task_validate_needs(p_needs), now())
  RETURNING id INTO v_id;
  INSERT INTO agent_task_deps (task_id, depends_on)
  SELECT DISTINCT v_id, d FROM unnest(v_deps) AS d;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (v_id, p_created_by, 'created', p_title);
  IF v_status = 'hold' THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (v_id, p_created_by, 'held', v_reason);
  ELSE
    PERFORM pg_notify('agent_tasks_' || p_assignee, v_id::text);
  END IF;
  RETURN v_id;
END $$;

REVOKE ALL ON FUNCTION task_validate_needs(text[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION agent_tasks_validate_needs() FROM PUBLIC;
REVOKE ALL ON FUNCTION task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer, text[]) FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION
      task_validate_needs(text[]),
      task_enqueue(text, text, text, text, text, text, integer, integer, text[]),
      task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer, text[])
      TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    GRANT EXECUTE ON FUNCTION
      task_validate_needs(text[]),
      task_enqueue(text, text, text, text, text, text, integer, integer, text[])
      TO agent_workers;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
    GRANT EXECUTE ON FUNCTION
      task_validate_needs(text[]),
      task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer, text[])
      TO taskdesk_app;
  END IF;
END $$;
