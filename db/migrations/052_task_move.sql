-- 052_task_move.sql (task 2592): move a waiting task to another lane, with a record, and list overdue running tasks.
-- (1) task_moves: one row per move, applied or only proposed. Never updated or deleted.
-- (2) task_move: the only way to move a waiting task. Every check runs under a lock on the task row.
-- (3) task_overdue: running tasks past the upper limit of their predicted time (050).
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS task_moves (
    id            bigserial PRIMARY KEY,
    task_id       bigint NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
    at            timestamptz NOT NULL DEFAULT now(),
    actor         text NOT NULL CHECK (btrim(actor) <> ''),
    from_lane     text NOT NULL,
    to_lane       text NOT NULL,
    reason        text NOT NULL CHECK (btrim(reason) <> ''),
    saved_minutes numeric,
    applied       boolean NOT NULL
);
CREATE INDEX IF NOT EXISTS task_moves_task_idx ON task_moves (task_id);

CREATE OR REPLACE FUNCTION task_moves_keep() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  -- only the cascade from a deleted task may remove a row
  IF TG_OP = 'DELETE' AND NOT EXISTS (SELECT 1 FROM agent_tasks t WHERE t.id = OLD.task_id) THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'task move % is never updated or deleted', OLD.id USING ERRCODE = 'check_violation';
END $$;
DROP TRIGGER IF EXISTS task_moves_keep ON task_moves;
CREATE TRIGGER task_moves_keep BEFORE UPDATE OR DELETE ON task_moves
  FOR EACH ROW EXECUTE FUNCTION task_moves_keep();

-- One word: moved, logged, not_found, not_waiting, not_task, pinned, same, unknown_lane, limit or host_path.
-- p_apply false runs every check and writes only the task_moves row. A task of a person counts as pinned.
CREATE OR REPLACE FUNCTION task_move(
    p_id bigint,
    p_actor text,
    p_to text,
    p_reason text,
    p_saved numeric DEFAULT NULL,
    p_apply boolean DEFAULT true
) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t       agent_tasks;
  v_apply boolean := p_apply IS TRUE;  -- NULL never moves a task
BEGIN
  IF btrim(coalesce(p_actor, '')) = '' OR btrim(coalesce(p_reason, '')) = '' THEN
    RAISE EXCEPTION 'task_move: who and why are required' USING ERRCODE = 'check_violation';
  END IF;
  SELECT * INTO t FROM agent_tasks WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF t.status <> 'queued' OR t.attempt > 0 THEN
    RETURN 'not_waiting';
  END IF;
  IF t.kind <> 'task' THEN
    RETURN 'not_task';
  END IF;
  IF t.labels && ARRAY['pin', 'pinned', 'manual', 'hold', 'lane:pinned']
     OR EXISTS (SELECT 1 FROM entity_agents a
                 WHERE a.key = t.assignee AND (a.kind = 'human' OR a.person_key IS NOT NULL))
     OR EXISTS (SELECT 1 FROM entity_people e WHERE e.key = t.assignee) THEN
    RETURN 'pinned';
  END IF;
  IF t.assignee = p_to THEN
    RETURN 'same';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM entity_agents a
                  WHERE a.key = p_to AND a.kind IN ('agent', 'lane') AND a.person_key IS NULL) THEN
    RETURN 'unknown_lane';
  END IF;
  IF (SELECT count(*) FROM task_moves m WHERE m.task_id = p_id AND m.applied) >= 2 THEN
    RETURN 'limit';
  END IF;
  IF NOT starts_with(t.workdir, '~') OR t.brief ~ '/(home|Users)/' THEN
    RETURN 'host_path';
  END IF;

  INSERT INTO task_moves (task_id, actor, from_lane, to_lane, reason, saved_minutes, applied)
  VALUES (p_id, p_actor, t.assignee, p_to, p_reason, p_saved, v_apply);
  IF NOT v_apply THEN
    RETURN 'logged';
  END IF;
  UPDATE agent_tasks SET assignee = p_to, updated_at = now() WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'moved', t.assignee || ' -> ' || p_to || ': ' || p_reason);
  PERFORM pg_notify('agent_tasks_' || p_to, p_id::text);
  RETURN 'moved';
END $$;

-- The limit is the adjusted prediction for the task's suggested model (else the default of its size), by the rules of
-- the view time_results: an adjustment of the task (or of the tracked task a lane copy works on) in force now, else one
-- of the group in force when the run started; the newest wins. A task with no limit is not listed.
CREATE OR REPLACE FUNCTION task_overdue()
    RETURNS TABLE (task_id bigint, lane text, minutes_running numeric, limit_minutes numeric)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
  SELECT t.id, t.assignee, round(r.minutes, 2), l.minutes
    FROM agent_tasks t
   CROSS JOIN LATERAL (
     SELECT coalesce(t.suggested_model, (task_model_default(t.size, t.labels)).model) AS model,
            (t.title ~* '^\s*review\y' OR coalesce('review' = ANY (t.labels), false)) AS review,
            (extract(epoch FROM now() - t.started_at) / 60)::numeric AS minutes) r
    LEFT JOIN task_time_predictions p ON p.task_id = t.id AND p.model = r.model
    LEFT JOIN LATERAL (
      SELECT j.typical_minutes, j.limit_minutes, j.factor
        FROM time_adjustments j
       CROSS JOIN LATERAL (SELECT CASE WHEN j.task_id IS NULL THEN t.started_at ELSE now() END AS at) w
       WHERE (j.task_id = t.id OR (j.task_id = t.parent_id AND NOT r.review)
              OR (j.task_id IS NULL AND j.model = r.model AND j.size = t.size AND j.review = r.review))
         AND j.from_at <= w.at AND (j.until_at IS NULL OR j.until_at > w.at)
       ORDER BY CASE WHEN j.task_id = t.id THEN 0 WHEN j.task_id IS NOT NULL THEN 1 ELSE 2 END,
                j.made_at DESC, j.id DESC
       LIMIT 1
    ) a ON true
   CROSS JOIN LATERAL (SELECT coalesce(a.typical_minutes, p.typical_minutes * coalesce(a.factor, 1)) AS typical) v
   CROSS JOIN LATERAL (
     SELECT CASE WHEN a.limit_minutes IS NOT NULL THEN greatest(a.limit_minutes, v.typical)
                 WHEN p.limit_minutes IS NOT NULL
                 THEN greatest(p.limit_minutes * coalesce(a.factor, 1), v.typical) END AS minutes) l
   WHERE t.kind = 'task' AND t.status = 'running' AND r.minutes > l.minutes
   ORDER BY t.id
$$;

COMMENT ON TABLE task_moves IS
  'Moves of waiting tasks between lanes (task 2592), applied or only proposed. Written by task_move; never changed.';
COMMENT ON COLUMN task_moves.id IS 'Number of the move.';
COMMENT ON COLUMN task_moves.task_id IS 'Task moved (agent_tasks.id).';
COMMENT ON COLUMN task_moves.at IS 'When.';
COMMENT ON COLUMN task_moves.actor IS 'Who moved or proposed it.';
COMMENT ON COLUMN task_moves.from_lane IS 'Assignee before.';
COMMENT ON COLUMN task_moves.to_lane IS 'Assignee after, or proposed.';
COMMENT ON COLUMN task_moves.reason IS 'Why.';
COMMENT ON COLUMN task_moves.saved_minutes IS 'Predicted minutes by which the task starts earlier; NULL = not given.';
COMMENT ON COLUMN task_moves.applied IS 'true when the task was moved, false for a proposal.';

-- Rights. Moves are written only through task_move. A role that does not exist is skipped.
REVOKE ALL ON FUNCTION task_move(bigint, text, text, text, numeric, boolean), task_overdue(), task_moves_keep()
  FROM PUBLIC;

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE task_moves TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION task_move(bigint, text, text, text, numeric, boolean), task_overdue() TO agents;
  END IF;
END $$;
