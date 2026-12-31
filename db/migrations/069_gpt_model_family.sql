-- Recognize ChatGPT-plan runs without reclassifying any existing family. Safe to apply twice.

INSERT INTO agent_models (key, label, sort) VALUES ('gpt', 'GPT (ChatGPT)', 60)
ON CONFLICT (key) DO NOTHING;
COMMENT ON TABLE agent_models IS 'Registry of suggested-model values (task 2177): local, haiku, sonnet, opus, gemini, gpt. Not versions. A new model is a row.';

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
         -- preserve existing families (model first, then worker) before matching GPT
         coalesce(
           CASE WHEN lower(r.used_model) LIKE '%opus%' THEN 'opus' WHEN lower(r.used_model) LIKE '%sonnet%' THEN 'sonnet'
                WHEN lower(r.used_model) LIKE '%haiku%' THEN 'haiku' WHEN lower(r.used_model) LIKE '%gemini%' THEN 'gemini'
                WHEN lower(r.used_model) LIKE '%qwen%' OR lower(r.used_model) = 'local' THEN 'local' END,
           CASE WHEN lower(w.worker) LIKE '%opus%' THEN 'opus' WHEN lower(w.worker) LIKE '%sonnet%' THEN 'sonnet'
                WHEN lower(w.worker) LIKE '%haiku%' THEN 'haiku' WHEN lower(w.worker) LIKE '%gemini%' THEN 'gemini'
                WHEN lower(w.worker) LIKE '%qwen%' THEN 'local' END,
           CASE WHEN lower(r.used_model) = 'gpt' OR lower(r.used_model) LIKE 'gpt-%'
                  OR lower(w.worker) LIKE 'gpt (%' THEN 'gpt' END) AS model,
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
                    WHEN lower(f.worker) LIKE 'gpt (%'   THEN 'gpt'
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
