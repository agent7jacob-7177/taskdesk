-- 050_task_time_predictions.sql (task 2500): how long tasks really take, the predictions, and hand corrections.
-- (1) task_run_times: one row per finished run.
--     - A task with a finished row in agent_task_runs takes its times from there. Any other task takes them from its
--       events: one row per 'done' event, from the first claimed/started/running event to it. A requeue, a retry, a
--       reopen or a stop starts the clock again.
--     - counts is false, and excluded says why, for rows closed with --retro (progress.retro), rows with no start, rows
--       of the main agent (entity_agents.is_main) and the parent of a lane copy. Also for runs that crashed or were
--       cancelled, runs under 30 seconds (trial tasks) and event times over 8 hours (a task left open while it
--       waited). Those rows are left out of every average.
--     - A lane copy is a child task that is not a review and has a countable row of its own. Its parent is left out
--       unless the parent has its own run record, so the work counts once (the rule of the run coverage report).
--     - The main agent: a worker label that is its key or starts "<key> main"; with no worker recorded, the lane
--       "<key>" or "<key>-main". Its subagents are not the main agent.
--     - A review: the title starts with "Review", or the label 'review'.
-- (2) task_time_predictions: written by the task advisor, per task and model. Frozen once the task has started.
-- (3) time_adjustments and time_adjust(): corrections by hand, for one task or for model + size + review. Never deleted.
--     A group adjustment has no task, and agent_task_events needs one: its row is its only record.
-- (4) time_results and worker_efficiency.
-- Views use built-in functions only: a function in a view is checked against the reader's rights, not the owner's.
-- Safe to apply twice.

CREATE OR REPLACE VIEW task_run_times AS
WITH main AS (
  SELECT lower(a.key) AS key FROM entity_agents a WHERE a.is_main
),
t AS (
  SELECT x.id, x.parent_id, x.size, x.assignee, x.worker,
         (x.title ~* '^\s*review\y' OR coalesce('review' = ANY (x.labels), false)) AS review,
         coalesce(x.progress->>'retro', 'false') = 'true' AS retro
    FROM agent_tasks x
   WHERE x.kind = 'task'
),
recorded AS (
  SELECT r.task_id, r.id AS run_id, r.started_at, r.ended_at, r.worker, r.used_model, r.result
    FROM agent_task_runs r
   WHERE r.ended_at IS NOT NULL
),
ev AS (
  -- seg: how many clock restarts came before this event
  SELECT e.task_id, e.at, e.kind,
         coalesce(count(*) FILTER (WHERE e.kind IN ('done', 'requeued', 'retried', 'reopened', 'stopped'))
           OVER (PARTITION BY e.task_id ORDER BY e.id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS seg
    FROM agent_task_events e
   WHERE e.kind IN ('claimed', 'started', 'running', 'done', 'requeued', 'retried', 'reopened', 'stopped')
),
from_events AS (
  SELECT ev.task_id, min(ev.at) FILTER (WHERE ev.kind IN ('claimed', 'started', 'running')) AS started_at,
         max(ev.at) FILTER (WHERE ev.kind = 'done') AS ended_at
    FROM ev
   GROUP BY ev.task_id, ev.seg
  HAVING count(*) FILTER (WHERE ev.kind = 'done') > 0
),
runs AS (
  SELECT r.task_id, r.run_id, r.started_at, r.ended_at, r.worker, r.used_model, r.result, 'runs'::text AS source
    FROM recorded r
  UNION ALL
  SELECT f.task_id, NULL, f.started_at, f.ended_at, NULL, NULL, 'done', 'events'
    FROM from_events f
   WHERE NOT EXISTS (SELECT 1 FROM recorded r WHERE r.task_id = f.task_id)
),
marked AS (
  SELECT r.task_id, r.run_id, r.source, t.parent_id, t.size, t.review, t.retro, w.worker, r.result,
         r.started_at, r.ended_at,
         -- the model really used, else the family of the worker label
         coalesce(
           CASE WHEN lower(r.used_model) LIKE '%opus%' THEN 'opus' WHEN lower(r.used_model) LIKE '%sonnet%' THEN 'sonnet'
                WHEN lower(r.used_model) LIKE '%haiku%' THEN 'haiku' WHEN lower(r.used_model) LIKE '%gemini%' THEN 'gemini'
                WHEN lower(r.used_model) LIKE '%qwen%' OR lower(r.used_model) = 'local' THEN 'local' END,
           CASE WHEN lower(w.worker) LIKE '%opus%' THEN 'opus' WHEN lower(w.worker) LIKE '%sonnet%' THEN 'sonnet'
                WHEN lower(w.worker) LIKE '%haiku%' THEN 'haiku' WHEN lower(w.worker) LIKE '%gemini%' THEN 'gemini'
                WHEN lower(w.worker) LIKE '%qwen%' THEN 'local' END) AS model,
         EXISTS (SELECT 1 FROM main m
                  WHERE EXISTS (SELECT 1 FROM regexp_split_to_table(lower(coalesce(w.worker, '')), '[,;]') AS l(label)
                                 WHERE btrim(l.label) IN (m.key, m.key || ' main')
                                    OR starts_with(btrim(l.label), m.key || ' main '))
                     OR (w.worker IS NULL AND lower(t.assignee) IN (m.key, m.key || '-main'))) AS by_main
    FROM runs r
    JOIN t ON t.id = r.task_id
   CROSS JOIN LATERAL (SELECT nullif(btrim(coalesce(r.worker, t.worker)), '') AS worker) w
),
copied AS (
  SELECT DISTINCT c.parent_id AS task_id
    FROM marked c
   WHERE c.parent_id IS NOT NULL AND NOT c.review AND NOT c.retro AND NOT c.by_main AND c.started_at IS NOT NULL
)
SELECT m.task_id, m.run_id, m.model, m.size, m.review, m.worker, m.result, m.started_at, m.ended_at,
       round((extract(epoch FROM m.ended_at - m.started_at) / 60)::numeric, 2) AS minutes,
       m.source, x.excluded IS NULL AS counts, x.excluded
  FROM marked m
 CROSS JOIN LATERAL (
   SELECT CASE WHEN m.retro THEN 'retro'
               WHEN m.started_at IS NULL THEN 'no start'
               WHEN m.by_main THEN 'main agent'
               WHEN m.source = 'events' AND m.task_id IN (SELECT c.task_id FROM copied c) THEN 'lane copy'
               WHEN m.result IN ('crashed', 'cancelled') THEN 'not finished'
               WHEN m.ended_at - m.started_at < interval '30 seconds' THEN 'too short'
               WHEN m.source = 'events' AND m.ended_at - m.started_at > interval '8 hours' THEN 'too long'
          END AS excluded) x;

CREATE TABLE IF NOT EXISTS task_time_predictions (
    task_id         bigint NOT NULL REFERENCES agent_tasks(id) ON UPDATE CASCADE ON DELETE CASCADE,
    model           text NOT NULL REFERENCES agent_models(key) ON UPDATE CASCADE,
    typical_minutes numeric NOT NULL CHECK (typical_minutes > 0),
    limit_minutes   numeric NOT NULL,
    similar_tasks   integer NOT NULL CHECK (similar_tasks >= 0),
    basis           text NOT NULL CHECK (basis IN ('model', 'table', 'default')),
    version         text NOT NULL,
    predicted_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (task_id, model),
    CHECK (limit_minutes >= typical_minutes)
);

CREATE TABLE IF NOT EXISTS time_adjustments (
    id              bigserial PRIMARY KEY,
    task_id         bigint REFERENCES agent_tasks(id) ON UPDATE CASCADE ON DELETE CASCADE,
    model           text REFERENCES agent_models(key) ON UPDATE CASCADE,
    size            text CHECK (size IN ('XS', 'S', 'M', 'L', 'XL')),
    review          boolean,
    typical_minutes numeric CHECK (typical_minutes > 0),
    limit_minutes   numeric CHECK (limit_minutes > 0),
    factor          numeric CHECK (factor > 0),
    reason          text NOT NULL CHECK (btrim(reason) <> ''),
    made_by         text NOT NULL CHECK (btrim(made_by) <> ''),
    made_at         timestamptz NOT NULL DEFAULT now(),
    from_at         timestamptz NOT NULL DEFAULT now(),
    until_at        timestamptz,
    ended_by        text,
    end_reason      text,
    CONSTRAINT time_adjustments_target_check CHECK (
        (task_id IS NOT NULL AND num_nonnulls(model, size, review) = 0)
        OR (task_id IS NULL AND num_nonnulls(model, size, review) = 3)),
    CONSTRAINT time_adjustments_value_check CHECK (
        (factor IS NULL) <> (num_nonnulls(typical_minutes, limit_minutes) = 0)),
    CONSTRAINT time_adjustments_limit_check CHECK (limit_minutes >= typical_minutes),
    CONSTRAINT time_adjustments_window_check CHECK (until_at >= from_at)
);
CREATE INDEX IF NOT EXISTS time_adjustments_task_idx ON time_adjustments (task_id) WHERE task_id IS NOT NULL;

-- A prediction is kept as it was once its task has started: no change, no delete (deleting the task still works).
CREATE OR REPLACE FUNCTION task_time_predictions_keep() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM agent_tasks t
              WHERE t.id = OLD.task_id
                AND (t.started_at IS NOT NULL OR t.status IN ('claimed', 'running', 'done', 'failed', 'blocked')
                     OR EXISTS (SELECT 1 FROM agent_task_runs r WHERE r.task_id = t.id)
                     OR EXISTS (SELECT 1 FROM agent_task_events e
                                 WHERE e.task_id = t.id AND e.kind IN ('claimed', 'started', 'running')))) THEN
    RAISE EXCEPTION 'task % has started: its time prediction is kept', OLD.task_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;
DROP TRIGGER IF EXISTS task_time_predictions_keep ON task_time_predictions;
CREATE TRIGGER task_time_predictions_keep BEFORE UPDATE OR DELETE ON task_time_predictions
  FOR EACH ROW EXECUTE FUNCTION task_time_predictions_keep();

-- An adjustment is ended, never deleted, and what it says never changes.
CREATE OR REPLACE FUNCTION time_adjustments_keep() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    -- only the cascade from a deleted task
    IF OLD.task_id IS NULL OR EXISTS (SELECT 1 FROM agent_tasks t WHERE t.id = OLD.task_id) THEN
      RAISE EXCEPTION 'time adjustment % is never deleted: end it with time_adjust', OLD.id
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN OLD;
  END IF;
  IF to_jsonb(NEW) - ARRAY['until_at', 'ended_by', 'end_reason', 'task_id', 'model']
     IS DISTINCT FROM to_jsonb(OLD) - ARRAY['until_at', 'ended_by', 'end_reason', 'task_id', 'model'] THEN
    RAISE EXCEPTION 'time adjustment % can only be ended', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS time_adjustments_keep ON time_adjustments;
CREATE TRIGGER time_adjustments_keep BEFORE UPDATE OR DELETE ON time_adjustments
  FOR EACH ROW EXECUTE FUNCTION time_adjustments_keep();

-- Add an adjustment (p_task, or p_model + p_size + p_review; p_typical / p_limit, or p_factor), or end one (p_end,
-- at p_until, default now). Returns the adjustment's id.
CREATE OR REPLACE FUNCTION time_adjust(
    p_actor text,
    p_reason text,
    p_task bigint DEFAULT NULL,
    p_model text DEFAULT NULL,
    p_size text DEFAULT NULL,
    p_review boolean DEFAULT NULL,
    p_typical numeric DEFAULT NULL,
    p_limit numeric DEFAULT NULL,
    p_factor numeric DEFAULT NULL,
    p_from timestamptz DEFAULT NULL,
    p_until timestamptz DEFAULT NULL,
    p_end bigint DEFAULT NULL
) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  a time_adjustments;
  v_until timestamptz;
BEGIN
  IF btrim(coalesce(p_actor, '')) = '' OR btrim(coalesce(p_reason, '')) = '' THEN
    RAISE EXCEPTION 'time_adjust: who and why are required' USING ERRCODE = 'check_violation';
  END IF;

  IF p_end IS NOT NULL THEN
    IF num_nonnulls(p_task, p_model, p_size, p_review, p_typical, p_limit, p_factor, p_from) > 0 THEN
      RAISE EXCEPTION 'time_adjust: ending takes only p_end and p_until' USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO a FROM time_adjustments WHERE id = p_end FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'time_adjust: no adjustment %', p_end USING ERRCODE = 'no_data_found';
    END IF;
    -- one that has not begun ends where it would have begun
    v_until := greatest(coalesce(p_until, now()), a.from_at);
    IF a.ended_by IS NOT NULL OR a.until_at <= now() THEN
      RAISE EXCEPTION 'time_adjust: adjustment % has already ended', p_end USING ERRCODE = 'check_violation';
    END IF;
    UPDATE time_adjustments SET until_at = v_until, ended_by = p_actor, end_reason = p_reason WHERE id = p_end;
    IF a.task_id IS NOT NULL THEN
      INSERT INTO agent_task_events (task_id, actor, kind, detail)
      VALUES (a.task_id, p_actor, 'time_adjust_ended', 'adjustment ' || a.id || ': ' || p_reason);
    END IF;
    RETURN p_end;
  END IF;

  INSERT INTO time_adjustments (task_id, model, size, review, typical_minutes, limit_minutes, factor, reason, made_by,
                                from_at, until_at)
  VALUES (p_task, p_model, p_size, p_review, p_typical, p_limit, p_factor, p_reason, p_actor,
          coalesce(p_from, now()), p_until)
  RETURNING * INTO a;
  IF a.task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (a.task_id, p_actor, 'time_adjusted',
            'adjustment ' || a.id || ': ' || concat_ws(', ', 'typical ' || a.typical_minutes || ' min',
                                                        'limit ' || a.limit_minutes || ' min',
                                                        'factor ' || a.factor) || '; ' || p_reason);
  END IF;
  RETURN a.id;
END $$;

-- One row per done task with a counted run. The model, the start and the prediction are those of its first counted run.
-- Adjustment: one for the task (or for the tracked task a lane copy works on) that was in force when the task finished,
-- else one for the group that was in force when it started; the newest wins.
CREATE OR REPLACE VIEW time_results AS
WITH done AS (
  SELECT r.task_id,
         (array_agg(r.model ORDER BY r.started_at, r.run_id))[1] AS model,
         (array_agg(r.minutes ORDER BY r.started_at, r.run_id))[1] AS first_run_minutes,
         sum(r.minutes) AS real_minutes, count(*)::int AS runs,
         min(r.started_at) AS started_at, max(r.ended_at) AS finished_at,
         r.size, r.review
    FROM task_run_times r
   WHERE r.counts
   GROUP BY r.task_id, r.size, r.review
)
SELECT d.task_id, d.model, d.size, d.review, d.started_at, d.finished_at, d.runs, d.first_run_minutes, d.real_minutes,
       p.typical_minutes, p.limit_minutes, p.similar_tasks, p.basis, p.version, p.predicted_at,
       a.id AS adjustment_id, v.typical AS adjusted_typical_minutes,
       CASE WHEN a.limit_minutes IS NOT NULL THEN greatest(a.limit_minutes, v.typical)
            WHEN p.limit_minutes IS NOT NULL
            THEN greatest(p.limit_minutes * coalesce(a.factor, 1), v.typical) END AS adjusted_limit_minutes
  FROM done d
  JOIN agent_tasks t ON t.id = d.task_id AND t.status = 'done'
  LEFT JOIN task_time_predictions p ON p.task_id = d.task_id AND p.model = d.model
  LEFT JOIN LATERAL (
    SELECT j.id, j.typical_minutes, j.limit_minutes, j.factor
      FROM time_adjustments j
     CROSS JOIN LATERAL (SELECT CASE WHEN j.task_id IS NULL THEN d.started_at ELSE d.finished_at END AS at) w
     WHERE (j.task_id = d.task_id OR (j.task_id = t.parent_id AND NOT d.review)
            OR (j.task_id IS NULL AND j.model = d.model AND j.size = d.size AND j.review = d.review))
       AND j.from_at <= w.at AND (j.until_at IS NULL OR j.until_at > w.at)
     ORDER BY CASE WHEN j.task_id = d.task_id THEN 0 WHEN j.task_id IS NOT NULL THEN 1 ELSE 2 END,
              j.made_at DESC, j.id DESC
     LIMIT 1
  ) a ON true
 CROSS JOIN LATERAL (SELECT coalesce(a.typical_minutes, p.typical_minutes * coalesce(a.factor, 1)) AS typical) v;

-- Per model, size and review-or-not: each finished task once, in the group of its first counted run.
-- Accepted first time: done, and never crashed, failed, blocked, retried, reopened, reworked or sent back by a review (for a
-- lane copy, what happened to the tracked task counts too).
-- typical / limit: median and 90th percentile of the first run. Time to an accepted result = typical + share not
-- accepted first time x median time of the later runs (the typical time when no later run is recorded).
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
                                           AND c.result ~* '\mVERDICT\s*:?\s*CHANGES\M')) AS accepted
    FROM task k
    JOIN agent_tasks t ON t.id = k.task_id AND t.status IN ('done', 'failed', 'blocked')
   WHERE k.model IS NOT NULL AND k.size IS NOT NULL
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

COMMENT ON VIEW task_run_times IS
  'One row per finished run of a task, from agent_task_runs, else from task events (task 2500). Rows with counts false are left out of every average.';
COMMENT ON COLUMN task_run_times.task_id IS 'Task that ran (agent_tasks.id).';
COMMENT ON COLUMN task_run_times.run_id IS 'Run record (agent_task_runs.id), or NULL when the times come from events.';
COMMENT ON COLUMN task_run_times.model IS 'Model (agent_models.key) used, else read from the worker label. NULL = not known.';
COMMENT ON COLUMN task_run_times.size IS 'Size of the task.';
COMMENT ON COLUMN task_run_times.review IS 'true for a review task.';
COMMENT ON COLUMN task_run_times.worker IS 'Worker label of the run, else of the task.';
COMMENT ON COLUMN task_run_times.result IS 'Run outcome; done for a row from events.';
COMMENT ON COLUMN task_run_times.started_at IS 'When the run began. NULL = not known.';
COMMENT ON COLUMN task_run_times.ended_at IS 'When the run ended.';
COMMENT ON COLUMN task_run_times.minutes IS 'Run time in minutes, NULL with no start.';
COMMENT ON COLUMN task_run_times.source IS 'Where the times come from: runs or events. Event times can include waiting.';
COMMENT ON COLUMN task_run_times.counts IS 'true when the row may be used in an average.';
COMMENT ON COLUMN task_run_times.excluded IS 'Why it does not count: retro, no start, main agent, lane copy, not finished, too short or too long.';

COMMENT ON TABLE task_time_predictions IS
  'Predicted run time of a task per model (task 2500), written by the task advisor. Unchanged once the task has started.';
COMMENT ON COLUMN task_time_predictions.task_id IS 'Task predicted (agent_tasks.id).';
COMMENT ON COLUMN task_time_predictions.model IS 'Model the prediction is for (agent_models.key).';
COMMENT ON COLUMN task_time_predictions.typical_minutes IS 'Typical time in minutes.';
COMMENT ON COLUMN task_time_predictions.limit_minutes IS 'Time that 9 in 10 similar tasks stay within, in minutes.';
COMMENT ON COLUMN task_time_predictions.similar_tasks IS 'Number of similar tasks behind the prediction.';
COMMENT ON COLUMN task_time_predictions.basis IS 'What it rests on: model, table or default.';
COMMENT ON COLUMN task_time_predictions.version IS 'Version of what made the prediction.';
COMMENT ON COLUMN task_time_predictions.predicted_at IS 'When the prediction was made.';

COMMENT ON TABLE time_adjustments IS
  'Corrections of predicted times, for one task or for model, size and review-or-not (task 2500). Ended, never deleted; written by time_adjust.';
COMMENT ON COLUMN time_adjustments.id IS 'Number of the adjustment.';
COMMENT ON COLUMN time_adjustments.task_id IS 'Task adjusted (agent_tasks.id); NULL for a group.';
COMMENT ON COLUMN time_adjustments.model IS 'Model of the group (agent_models.key).';
COMMENT ON COLUMN time_adjustments.size IS 'Size of the group.';
COMMENT ON COLUMN time_adjustments.review IS 'Review-or-not of the group.';
COMMENT ON COLUMN time_adjustments.typical_minutes IS 'New typical time in minutes.';
COMMENT ON COLUMN time_adjustments.limit_minutes IS 'New limit in minutes.';
COMMENT ON COLUMN time_adjustments.factor IS 'Multiplier of the predicted times, instead of minutes.';
COMMENT ON COLUMN time_adjustments.reason IS 'Why it was made.';
COMMENT ON COLUMN time_adjustments.made_by IS 'Who made it.';
COMMENT ON COLUMN time_adjustments.made_at IS 'When it was made.';
COMMENT ON COLUMN time_adjustments.from_at IS 'Start of the time it is in force.';
COMMENT ON COLUMN time_adjustments.until_at IS 'End of the time it is in force; NULL = open.';
COMMENT ON COLUMN time_adjustments.ended_by IS 'Who ended it.';
COMMENT ON COLUMN time_adjustments.end_reason IS 'Why it was ended.';

COMMENT ON VIEW time_results IS
  'Raw prediction, adjusted prediction and real time of each done task with a counted run (task 2500).';
COMMENT ON COLUMN time_results.task_id IS 'Done task (agent_tasks.id).';
COMMENT ON COLUMN time_results.model IS 'Model of the first counted run.';
COMMENT ON COLUMN time_results.size IS 'Size of the task.';
COMMENT ON COLUMN time_results.review IS 'true for a review task.';
COMMENT ON COLUMN time_results.started_at IS 'Start of the first counted run.';
COMMENT ON COLUMN time_results.finished_at IS 'End of the last counted run.';
COMMENT ON COLUMN time_results.runs IS 'Number of counted runs.';
COMMENT ON COLUMN time_results.first_run_minutes IS 'Real time of the first counted run.';
COMMENT ON COLUMN time_results.real_minutes IS 'Real time of all counted runs together.';
COMMENT ON COLUMN time_results.typical_minutes IS 'Raw predicted typical time.';
COMMENT ON COLUMN time_results.limit_minutes IS 'Raw predicted limit.';
COMMENT ON COLUMN time_results.similar_tasks IS 'Number of similar tasks behind the prediction.';
COMMENT ON COLUMN time_results.basis IS 'What the prediction rests on.';
COMMENT ON COLUMN time_results.version IS 'Version of what made the prediction.';
COMMENT ON COLUMN time_results.predicted_at IS 'When the prediction was made.';
COMMENT ON COLUMN time_results.adjustment_id IS 'Adjustment applied (time_adjustments.id), if any.';
COMMENT ON COLUMN time_results.adjusted_typical_minutes IS 'Typical time after the adjustment.';
COMMENT ON COLUMN time_results.adjusted_limit_minutes IS 'Limit after the adjustment.';

COMMENT ON VIEW worker_efficiency IS
  'Success and time per model, size and review-or-not (task 2500). Compare only within one size and review value.';
COMMENT ON COLUMN worker_efficiency.model IS 'Model (agent_models.key).';
COMMENT ON COLUMN worker_efficiency.size IS 'Task size.';
COMMENT ON COLUMN worker_efficiency.review IS 'true for review tasks.';
COMMENT ON COLUMN worker_efficiency.tasks IS 'Finished tasks in the group.';
COMMENT ON COLUMN worker_efficiency.accepted_first_time IS 'Tasks accepted the first time.';
COMMENT ON COLUMN worker_efficiency.accepted_share IS 'accepted_first_time / tasks.';
COMMENT ON COLUMN worker_efficiency.typical_minutes IS 'Median time of the first run.';
COMMENT ON COLUMN worker_efficiency.limit_minutes IS '90th percentile of the first run.';
COMMENT ON COLUMN worker_efficiency.accepted_minutes IS 'Expected time to an accepted result, redo included.';
COMMENT ON COLUMN worker_efficiency.thin IS 'true under 20 tasks: too few to choose by.';

-- Rights. Adjustments are written only through time_adjust. A role that does not exist is skipped.
REVOKE ALL ON FUNCTION
  time_adjust(text, text, bigint, text, text, boolean, numeric, numeric, numeric, timestamptz, timestamptz, bigint),
  task_time_predictions_keep(), time_adjustments_keep() FROM PUBLIC;

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['task_advisor', 'taskdesk_app', 'agents', 'agent_workers'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE task_run_times, task_time_predictions, time_adjustments, time_results, '
                     'worker_efficiency TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'task_advisor') THEN
    GRANT INSERT, UPDATE ON TABLE task_time_predictions TO task_advisor;
  END IF;
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION time_adjust(text, text, bigint, text, text, boolean, numeric, numeric, '
                     'numeric, timestamptz, timestamptz, bigint) TO %I', r);
    END IF;
  END LOOP;
END $$;
