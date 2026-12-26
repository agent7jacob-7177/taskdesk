-- 054_rule_violations_speed.sql (task 2693): precompute fin_lane(label) once per distinct label in rule_violations.
-- Rule R1 previously joined entity_fin_lanes on fin_lane(b.label), calling fin_lane() for every label and lane pair.
-- Materializing label_lanes computes fin_lane() once per distinct label while keeping every rule, column, type,
-- and column order identical to 047_rule_r10_comments.sql. Safe to apply twice; CREATE OR REPLACE keeps the grants.

CREATE OR REPLACE VIEW rule_violations AS
WITH since AS (
  SELECT (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_since') AS d
),
t AS (
  -- named columns, never x.*: the view would depend on every column of agent_tasks and block dropping any of them
  SELECT x.id, x.kind, x.status, x.project, x.title, x.assignee, x.worker, x.size, x.progress, x.result_url,
         x.created_at, x.updated_at, x.started_at, x.heartbeat_at,
         (x.status NOT IN ('done', 'cancelled')) AS is_open,
         (x.status = 'done' AND x.created_at >= (SELECT d FROM since LIMIT 1)) AS done_in_scope
    FROM agent_tasks x
),
labels AS (
  SELECT x.id, btrim(l.label) AS label
    FROM agent_tasks x
   CROSS JOIN LATERAL regexp_split_to_table(coalesce(x.worker, ''), '[,;]') AS l(label)
   WHERE btrim(l.label) <> ''
),
label_lanes AS MATERIALIZED (
  SELECT d.label, fin_lane(d.label) AS lane FROM (SELECT DISTINCT label FROM labels) d
)
SELECT 'R1'::text AS rule, 'task'::text AS subject_type, t.id::text AS subject_id, t.project, t.title,
       'done by a Claude worker (' || t.worker || ') with no lane_reason and no escalated_from' AS detail,
       t.updated_at AS since
  FROM t
 WHERE t.done_in_scope AND t.kind = 'task'
   AND EXISTS (SELECT 1 FROM labels b
                 JOIN label_lanes ll ON ll.label = b.label
                 JOIN entity_fin_lanes fl ON fl.key = ll.lane
                WHERE b.id = t.id AND fl.pool = 'claude')
   AND nullif(btrim(t.progress->>'lane_reason'), '') IS NULL
   AND nullif(btrim(t.progress->>'escalated_from'), '') IS NULL
UNION ALL
SELECT 'R2', 'task', t.id::text, t.project, t.title,
       'done with no result_url and no progress.no_url', t.updated_at
  FROM t
 WHERE t.done_in_scope AND t.kind = 'task'
   AND nullif(btrim(t.result_url), '') IS NULL
   AND coalesce(t.progress->'no_url', 'null'::jsonb) IN ('null'::jsonb, 'false'::jsonb, '""'::jsonb)
UNION ALL
SELECT 'R3', 'task', t.id::text, t.project, t.title,
       'open ' || t.kind || ' row with no size', t.created_at
  FROM t
 WHERE t.is_open AND t.kind IN ('task', 'admin') AND t.size IS NULL
UNION ALL
SELECT 'R4', 'project', p.key, p.key, p.name,
       'active project with no repo in agent_project_repos', p.created_at
  FROM agent_projects p
 WHERE p.status = 'active'
   AND NOT EXISTS (SELECT 1 FROM agent_project_repos r WHERE r.project = p.key)
UNION ALL
SELECT 'R5', 'project', p.key, p.key, p.name,
       'active project with no sponsor in agent_project_sponsors', p.created_at
  FROM agent_projects p
 WHERE p.status = 'active'
   AND NOT EXISTS (SELECT 1 FROM agent_project_sponsors s WHERE s.project = p.key)
UNION ALL
SELECT 'R6', 'task', t.id::text, t.project, t.title,
       'assignee ' || t.assignee || ' is not registered', t.created_at
  FROM t
 WHERE (t.is_open OR t.done_in_scope)
   AND NOT EXISTS (SELECT 1 FROM entity_agents a WHERE a.key = t.assignee)
   AND NOT EXISTS (SELECT 1 FROM entity_people e WHERE e.key = t.assignee)
UNION ALL
SELECT 'R6', 'task', t.id::text, t.project, t.title,
       'worker ' || b.label || ' is not registered', t.created_at
  FROM t
  JOIN labels b ON b.id = t.id
 WHERE (t.is_open OR t.done_in_scope)
   AND NOT EXISTS (SELECT 1 FROM entity_workers w WHERE w.label = b.label)
   AND NOT EXISTS (SELECT 1 FROM entity_agents a WHERE a.key = b.label)
   AND NOT EXISTS (SELECT 1 FROM entity_people e WHERE e.key = b.label)
UNION ALL
SELECT 'R7', 'task', t.id::text, t.project, t.title,
       CASE WHEN t.status = 'done' THEN 'XL task done without being split'
            WHEN t.status IN ('claimed', 'running') OR t.started_at IS NOT NULL THEN 'XL task started without being split'
            ELSE 'open XL task with no child tasks' END,
       CASE WHEN t.is_open AND t.started_at IS NULL AND t.status NOT IN ('claimed', 'running')
            THEN t.created_at ELSE t.updated_at END
  FROM t
 WHERE t.kind = 'task' AND t.size = 'XL' AND t.status <> 'cancelled'
   AND (t.status IN ('claimed', 'running')
        OR NOT EXISTS (SELECT 1 FROM agent_tasks c WHERE c.parent_id = t.id))
UNION ALL
SELECT 'R8', 'task', t.id::text, t.project, t.title,
       CASE p.state WHEN 'OPEN' THEN 'pull request is open' ELSE 'pull request was closed without merging' END,
       t.updated_at
  FROM t
  JOIN task_pull_requests p ON p.url = btrim(t.result_url)
 WHERE t.done_in_scope AND t.kind = 'task' AND p.state IN ('OPEN', 'CLOSED')
   AND t.updated_at < now() - interval '24 hours'
   AND (coalesce(t.progress->'not_merged', 'null'::jsonb) IN ('null'::jsonb, 'false'::jsonb)
        OR btrim(t.progress->>'not_merged') = '')
UNION ALL
SELECT 'R9', 'task', t.id::text, t.project, t.title,
       'app release done with no progress.regression', t.updated_at
  FROM t
 WHERE t.done_in_scope AND t.kind IN ('task', 'admin')
   AND coalesce(t.progress->'regression', 'null'::jsonb) IN ('null'::jsonb, 'false'::jsonb, '""'::jsonb)
   -- to_jsonb, not x.labels: see the header. NULL labels match nothing.
   AND EXISTS (SELECT 1 FROM agent_tasks x WHERE x.id = t.id AND to_jsonb(x)->'labels' ? 'app-release')
UNION ALL
SELECT 'R10', 'task', t.id::text, t.project, t.title,
       t.status || CASE WHEN t.status IN ('claimed', 'running') THEN ', no update, heartbeat or comment for '
                        ELSE ', no update or comment for ' END
         || floor(extract(epoch FROM now() - a.at) / 86400)::int || ' day(s)',
       a.at
  FROM t
 CROSS JOIN LATERAL (SELECT greatest(t.updated_at, CASE WHEN t.status IN ('claimed', 'running') THEN t.heartbeat_at END,
                                       (SELECT max(n.created_at) FROM agent_notes n WHERE n.task_id = t.id)) AS at) a
 WHERE t.kind = 'task'
   AND ((t.status IN ('claimed', 'running') AND a.at < now() - interval '24 hours')
        OR (t.status IN ('failed', 'blocked') AND a.at < now() - interval '72 hours'));

COMMENT ON VIEW rule_violations IS
  'Violations of working-model rules R1 to R10 (tasks 2154, 2313), one row each. R1, R2, R8, R9 and done rows of R6 count only tasks created on or after entity_settings rules_since. Read-only; raises no alerts.';
