-- 039_rule_violations.sql (task 2154): one read-only view that lists violations of the working-model rules R1 to R7.
-- It raises no alerts and writes nothing. A view needs no SECURITY DEFINER and there are no functions here.
--
--   R1  done task (kind task, any size) by a Claude worker with neither progress.lane_reason nor progress.escalated_from.
--       A lane_reason such as 'size M', 'size L', 'quota available' counts: any non-empty text is a recorded reason.
--   R2  done task (kind task) with no result_url and no progress.no_url.
--   R3  open row of kind task or admin with no size.
--   R4  active project with no row in agent_project_repos.
--   R5  active project with no row in agent_project_sponsors.
--   R6  assignee or worker not registered (entity_agents, entity_people, entity_workers).
--   R7  XL task (kind task) that is being worked on, or has no child tasks (open, started or done). A split XL row may
--       be closed once its parts are done: that is no violation.
--
-- R1, R2 and R6 (for done rows) count only tasks created on or after the date in entity_settings key rules_since
-- (YYYY-MM-DD). With the key missing or not a date they report no done rows: the rules have not been rolled out.
--
-- A Claude worker is read from the registry, not from names: a worker label whose Finance lane (fin_lane(), exact label,
-- then patterns) is in the pool 'claude' of entity_fin_lanes.
-- agent_tasks.worker is one label, or several separated by comma or semicolon, or empty/NULL (= not recorded). Each
-- label is checked; an empty one is skipped. A label is registered when it is an entity_workers label or the key of an
-- entity_agents / entity_people row (task_work_start falls back to the actor's key). An assignee is registered when it
-- is an entity_agents or entity_people key. Cancelled rows are not checked.
-- Safe to apply twice (CREATE OR REPLACE VIEW; grants are repeatable).

CREATE OR REPLACE VIEW rule_violations AS
WITH since AS (
  SELECT (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_since') AS d
),
t AS (
  -- named columns, never x.*: the view would depend on every column of agent_tasks and block dropping any of them
  SELECT x.id, x.kind, x.status, x.project, x.title, x.assignee, x.worker, x.size, x.progress, x.result_url,
         x.created_at, x.updated_at, x.started_at,
         (x.status NOT IN ('done', 'cancelled')) AS is_open,
         (x.status = 'done' AND x.created_at >= (SELECT d FROM since LIMIT 1)) AS done_in_scope
    FROM agent_tasks x
),
labels AS (
  SELECT x.id, btrim(l.label) AS label
    FROM agent_tasks x
   CROSS JOIN LATERAL regexp_split_to_table(coalesce(x.worker, ''), '[,;]') AS l(label)
   WHERE btrim(l.label) <> ''
)
SELECT 'R1'::text AS rule, 'task'::text AS subject_type, t.id::text AS subject_id, t.project, t.title,
       'done by a Claude worker (' || t.worker || ') with no lane_reason and no escalated_from' AS detail,
       t.updated_at AS since
  FROM t
 WHERE t.done_in_scope AND t.kind = 'task'
   AND EXISTS (SELECT 1 FROM labels b
                 JOIN entity_fin_lanes fl ON fl.key = fin_lane(b.label)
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
        OR NOT EXISTS (SELECT 1 FROM agent_tasks c WHERE c.parent_id = t.id));

COMMENT ON VIEW rule_violations IS
  'Violations of working-model rules R1 to R7 (task 2154), one row each. R1, R2 and done rows of R6 count only tasks created on or after entity_settings rules_since. Read-only; raises no alerts.';

-- Same SELECT grants as agent_task_dash; a role that does not exist is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE rule_violations TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
