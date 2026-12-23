-- 041_task_suggestions.sql (task 2237): the task advisor's tables and one read-only view.
-- (1) suggestion_models: one row per trained size model. At most one row has in_use = true.
-- (2) task_suggestions: one suggestion per task, written once and never rewritten. Deleting the task deletes it.
-- (3) suggestion_results: each suggestion beside what happened to the task. Named columns, never x.*, so a later column
--     drop on agent_tasks is not blocked.
--
-- "Worker agrees": the suggested model equals the family of the first real run's worker. A real run is the first row of
-- agent_task_runs (by started_at, id) that names a worker. The family is read the way run_record.family() reads it: the
-- first of opus, sonnet, haiku, gemini found in the lower-cased worker label; a local Qwen worker is the model 'local'
-- (the key in agent_models). A worker that matches none gives NULL, not false.
-- "Trouble": the task failed or was blocked, was retried (agent_task_events kind failed, blocked, retried), or a run of
-- it has rework = true.
-- No functions. Safe to apply twice.

CREATE TABLE IF NOT EXISTS suggestion_models (
    version           text PRIMARY KEY,
    trained_at        timestamptz NOT NULL DEFAULT now(),
    rows_trained      integer CHECK (rows_trained >= 0),
    rows_tested       integer CHECK (rows_tested >= 0),
    accuracy          numeric CHECK (accuracy BETWEEN 0 AND 1),
    accuracy_sure     numeric CHECK (accuracy_sure BETWEEN 0 AND 1),
    within_one        numeric CHECK (within_one BETWEEN 0 AND 1),
    baseline_accuracy numeric CHECK (baseline_accuracy BETWEEN 0 AND 1),
    in_use            boolean NOT NULL DEFAULT false,
    detail            jsonb
);
CREATE UNIQUE INDEX IF NOT EXISTS suggestion_models_one_in_use ON suggestion_models ((true)) WHERE in_use;
COMMENT ON TABLE suggestion_models IS
  'Trained size models of the task advisor (task 2237). At most one row is in_use.';

CREATE TABLE IF NOT EXISTS task_suggestions (
    task_id          bigint PRIMARY KEY REFERENCES agent_tasks(id) ON UPDATE CASCADE ON DELETE CASCADE,
    created_at       timestamptz NOT NULL DEFAULT now(),
    model_version    text REFERENCES suggestion_models(version) ON UPDATE CASCADE,
    size             text NOT NULL CHECK (size IN ('XS', 'S', 'M', 'L')),
    size_confidence  numeric CHECK (size_confidence BETWEEN 0 AND 1),
    size_probs       jsonb,
    model            text REFERENCES agent_models(key) ON UPDATE CASCADE,
    assignee         text,
    worker_reason    text,
    trouble_rate     numeric CHECK (trouble_rate BETWEEN 0 AND 1),
    trouble_rows     integer CHECK (trouble_rows >= 0),
    chosen_size      text,    -- the size the task had when the suggestion was made
    chosen_assignee  text     -- the lane (assignee) it had then
);
COMMENT ON TABLE task_suggestions IS
  'One suggestion per task (task 2237), written once. chosen_size and chosen_assignee are what the task had at that moment.';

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
        OR EXISTS (SELECT 1 FROM agent_task_events e
                    WHERE e.task_id = s.task_id AND e.kind IN ('failed', 'blocked', 'retried'))
        OR EXISTS (SELECT 1 FROM agent_task_runs r WHERE r.task_id = s.task_id AND r.rework IS TRUE)) AS had_trouble,
       s.created_at AS suggested_at,
       s.model_version
  FROM task_suggestions s
  JOIN agent_tasks t ON t.id = s.task_id
  LEFT JOIN first_run f ON f.task_id = s.task_id;

COMMENT ON VIEW suggestion_results IS
  'Each task suggestion beside the outcome (task 2237): size_agrees, worker_agrees (suggested model = family of the first real run''s worker, NULL when unknown), had_trouble (failed, blocked, retried or rework).';

-- Same SELECT grants as 036 and 039; a role that does not exist is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      -- default privileges may have handed out more than reading
      EXECUTE format('REVOKE ALL ON TABLE suggestion_models, task_suggestions, suggestion_results FROM %I', r);
      EXECUTE format('GRANT SELECT ON TABLE suggestion_models, task_suggestions, suggestion_results TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
