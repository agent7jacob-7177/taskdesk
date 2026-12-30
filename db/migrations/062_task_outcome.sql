-- 062_task_outcome.sql (task 3141): a finished task records its outcome. "done" keeps meaning that the worker stopped;
-- outcome says what the work was worth: NULL (not judged), accepted, rejected or replaced.
-- (1) Three columns on agent_tasks. (2) task_set_outcome. (3) suggestion_results (041) and worker_efficiency (050)
-- count rejected work as trouble and leave replaced work out. NULL counts as before.
-- Safe to apply twice.

ALTER TABLE agent_tasks
    ADD COLUMN IF NOT EXISTS outcome text
        CONSTRAINT agent_tasks_outcome_check CHECK (outcome IN ('accepted', 'rejected', 'replaced')),
    ADD COLUMN IF NOT EXISTS outcome_reason text,
    ADD COLUMN IF NOT EXISTS replaced_by bigint
        CONSTRAINT agent_tasks_replaced_by_fkey REFERENCES agent_tasks(id) ON UPDATE CASCADE ON DELETE SET NULL;

COMMENT ON COLUMN agent_tasks.outcome IS
  'What the finished work was worth: NULL = not judged, accepted, rejected (reviewed, not usable) or replaced (superseded without being judged bad). Written by task_set_outcome.';
COMMENT ON COLUMN agent_tasks.outcome_reason IS 'Why the task got its outcome.';
COMMENT ON COLUMN agent_tasks.replaced_by IS 'Task that redoes this one (agent_tasks.id), for rejected or replaced.';

-- -> ok, not_found, not_done or invalid:<field>. A NULL outcome clears all three columns. updated_at is left alone:
-- rules R8 and R10 use it as their clock.
CREATE OR REPLACE FUNCTION task_set_outcome(
    p_id bigint,
    p_actor text,
    p_outcome text,
    p_reason text,
    p_replaced_by bigint
) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_status text;
  v_reason text := CASE WHEN p_outcome IS NOT NULL THEN nullif(btrim(p_reason), '') END;
  v_by     bigint := CASE WHEN p_outcome IS NOT NULL THEN p_replaced_by END;
BEGIN
  IF btrim(coalesce(p_actor, '')) = '' THEN
    RETURN 'invalid:actor';
  END IF;
  IF p_outcome NOT IN ('accepted', 'rejected', 'replaced') THEN
    RETURN 'invalid:outcome';
  END IF;
  SELECT status INTO v_status FROM agent_tasks WHERE id = p_id FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF v_status <> 'done' THEN
    RETURN 'not_done';
  END IF;
  IF p_outcome IN ('rejected', 'replaced') AND v_reason IS NULL AND v_by IS NULL THEN
    RETURN 'invalid:reason';
  END IF;
  IF v_by IS NOT NULL AND (p_outcome = 'accepted' OR v_by = p_id
                           OR NOT EXISTS (SELECT 1 FROM agent_tasks WHERE id = v_by)) THEN
    RETURN 'invalid:replaced_by';
  END IF;
  UPDATE agent_tasks SET outcome = p_outcome, outcome_reason = v_reason, replaced_by = v_by WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'outcome',
          coalesce(p_outcome, 'cleared') || coalesce(' (by task ' || v_by || ')', '') || coalesce(': ' || v_reason, ''));
  RETURN 'ok';
END $$;

COMMENT ON FUNCTION task_set_outcome(bigint, text, text, text, bigint) IS
  'Judge a done task: accepted, rejected or replaced; NULL clears. rejected and replaced need a reason or replaced_by.';

-- Same grants as task_close (033). Default privileges may have handed out more.
REVOKE ALL ON FUNCTION task_set_outcome(bigint, text, text, text, bigint) FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    REVOKE ALL ON FUNCTION task_set_outcome(bigint, text, text, text, bigint) FROM agent_workers;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION task_set_outcome(bigint, text, text, text, bigint) TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
    GRANT EXECUTE ON FUNCTION task_set_outcome(bigint, text, text, text, bigint) TO taskdesk_app;
  END IF;
END $$;

-- As in 041, plus: rejected is trouble; a replaced task has no row (readers count a NULL had_trouble as success).
CREATE OR REPLACE VIEW suggestion_results AS
WITH first_run AS (
  SELECT DISTINCT ON (r.task_id) r.task_id, r.worker
    FROM agent_task_runs r
   WHERE nullif(btrim(r.worker), '') IS NOT NULL
   ORDER BY r.task_id, r.started_at, r.id
)
SELECT s.task_id,
       t.status,
       t.size AS final_size,
       s.size AS suggested_size,
       s.size_confidence,
       s.model AS suggested_model,
       s.assignee AS suggested_assignee,
       f.worker AS first_run_worker,
       (s.size = t.size) AS size_agrees,
       (s.model = CASE
                    WHEN lower(f.worker) LIKE '%opus%'   THEN 'opus'
                    WHEN lower(f.worker) LIKE '%sonnet%' THEN 'sonnet'
                    WHEN lower(f.worker) LIKE '%haiku%'  THEN 'haiku'
                    WHEN lower(f.worker) LIKE '%gemini%' THEN 'gemini'
                    WHEN lower(f.worker) LIKE '%qwen%'   THEN 'local'
                  END) AS worker_agrees,
       (t.status IN ('failed', 'blocked')
        OR t.outcome IS NOT DISTINCT FROM 'rejected'
        OR EXISTS (SELECT 1 FROM agent_task_events e
                    WHERE e.task_id = s.task_id AND e.kind IN ('failed', 'blocked', 'retried'))
        OR EXISTS (SELECT 1 FROM agent_task_runs r WHERE r.task_id = s.task_id AND r.rework IS TRUE)) AS had_trouble,
       s.created_at AS suggested_at,
       s.model_version
  FROM task_suggestions s
  JOIN agent_tasks t ON t.id = s.task_id
  LEFT JOIN first_run f ON f.task_id = s.task_id
 WHERE t.outcome IS DISTINCT FROM 'replaced';

COMMENT ON VIEW suggestion_results IS
  'Each task suggestion beside the outcome (task 2237): size_agrees, worker_agrees (suggested model = family of the first real run''s worker, NULL when unknown), had_trouble (failed, blocked, retried, rework or rejected). Replaced tasks are left out.';

-- As in 050, plus: a rejected task is not accepted; a replaced one is not counted. The same holds for a lane copy whose
-- tracked task was judged so. db.py (Finance drill-downs) repeats these rules.
CREATE OR REPLACE VIEW worker_efficiency AS
WITH task AS (
  SELECT r.task_id, r.size, r.review,
         (array_agg(r.model ORDER BY r.started_at, r.run_id))[1] AS model,
         (array_agg(r.minutes ORDER BY r.started_at, r.run_id))[1] AS first_minutes,
         CASE WHEN count(*) > 1
              THEN sum(r.minutes) - (array_agg(r.minutes ORDER BY r.started_at, r.run_id))[1] END AS redo_minutes
    FROM task_run_times r
   WHERE r.counts
   GROUP BY r.task_id, r.size, r.review
),
judged AS (
  SELECT k.*,
         t.status = 'done'
         AND NOT EXISTS (SELECT 1 FROM unnest(ARRAY[t.id, CASE WHEN NOT k.review THEN t.parent_id END]) AS s(id)
                          WHERE EXISTS (SELECT 1 FROM agent_task_events e
                                         WHERE e.task_id = s.id
                                           AND e.kind IN ('failed', 'blocked', 'retried', 'reopened'))
                             OR EXISTS (SELECT 1 FROM agent_task_runs r WHERE r.task_id = s.id AND (r.rework OR r.result = 'crashed'))
                             OR EXISTS (SELECT 1 FROM agent_tasks c
                                         WHERE c.parent_id = s.id
                                           AND c.result ~* '\mVERDICT\s*:?\s*CHANGES\M')
                             OR EXISTS (SELECT 1 FROM agent_tasks o
                                         WHERE o.id = s.id AND o.outcome = 'rejected'
                                           AND (o.id = t.id OR o.kind <> 'epic'))) AS accepted
    FROM task k
    JOIN agent_tasks t ON t.id = k.task_id AND t.status IN ('done', 'failed', 'blocked')
   WHERE k.model IS NOT NULL AND k.size IS NOT NULL
     -- replaced work counts neither way; an epic's outcome says nothing about its children
     AND NOT EXISTS (SELECT 1 FROM agent_tasks o
                      WHERE (o.id = t.id OR (NOT k.review AND o.id = t.parent_id AND o.kind <> 'epic'))
                        AND o.outcome = 'replaced')
),
grouped AS (
  SELECT j.model, j.size, j.review, count(*)::int AS tasks,
         (count(*) FILTER (WHERE j.accepted))::int AS accepted_first_time,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY j.first_minutes)::numeric AS typical,
         percentile_cont(0.9) WITHIN GROUP (ORDER BY j.first_minutes)::numeric AS upper,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY j.redo_minutes)::numeric AS redo
    FROM judged j
   GROUP BY j.model, j.size, j.review
)
SELECT g.model, g.size, g.review, g.tasks, g.accepted_first_time,
       round(g.accepted_first_time::numeric / g.tasks, 3) AS accepted_share,
       round(g.typical, 2) AS typical_minutes, round(g.upper, 2) AS limit_minutes,
       round(g.typical + (1 - g.accepted_first_time::numeric / g.tasks) * coalesce(g.redo, g.typical), 2)
         AS accepted_minutes,
       g.tasks < 20 AS thin
  FROM grouped g;

COMMENT ON VIEW worker_efficiency IS
  'Success and time per model, size and review-or-not (task 2500). Rejected work is not accepted; replaced work is left out. Compare only within one size and review value.';
