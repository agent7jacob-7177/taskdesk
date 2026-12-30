-- 067_waits_on_person.sql (task 3181): the view waits_on_person, what has waited on a person for more than 7 days.
-- It informs only: no rule, no message, no alert. Safe to apply twice; CREATE OR REPLACE keeps the grants.

CREATE OR REPLACE VIEW waits_on_person AS
WITH RECURSIVE item AS (
  SELECT 'task'::text AS kind, t.id, t.assignee AS person, t.project, t.title,
         coalesce((SELECT max(e.at) FROM agent_task_events e
                    WHERE e.task_id = t.id
                      -- the events after which a row is queued
                      AND (e.kind IN ('created', 'released', 'requeued', 'retried', 'reopened', 'stopped')
                           OR (e.kind = 'dep_removed' AND e.detail LIKE '%; queued'))),
                  t.created_at) AS since,
         t.due_at, t.id AS task_id
    FROM agent_tasks t
   WHERE t.status = 'queued' AND EXISTS (SELECT 1 FROM entity_people p WHERE p.key = t.assignee)
  UNION ALL
  SELECT 'question', n.id,
         -- one row per question: of several sponsors the owner first, then by key
         (SELECT p.key FROM agent_project_sponsors s JOIN entity_people p ON p.key = s.person
           WHERE s.project = coalesce(n.project, t.project)
           ORDER BY p.role <> 'owner', p.key LIMIT 1),
         coalesce(n.project, t.project), left(coalesce(n.question, n.body), 200), n.created_at, t.due_at, n.task_id
    FROM agent_notes n
    LEFT JOIN agent_tasks t ON t.id = n.task_id
   WHERE n.state = 'question'
),
due AS MATERIALIZED (
  SELECT i.* FROM item i WHERE i.since < now() - interval '7 days'
),
-- every open task behind a listed one, through open tasks only: nothing waits behind a finished one. UNION drops
-- pairs seen before, so a dependency cycle ends
behind (root, task_id) AS (
  SELECT t.id, t.id FROM agent_tasks t
   WHERE t.id IN (SELECT task_id FROM due) AND t.status NOT IN ('done', 'cancelled')
  UNION
  SELECT b.root, t.id
    FROM behind b
    JOIN agent_task_deps d ON d.depends_on = b.task_id
    JOIN agent_tasks t ON t.id = d.task_id AND t.status NOT IN ('done', 'cancelled')
),
held AS (
  SELECT b.root, count(*) AS n FROM behind b WHERE b.task_id <> b.root GROUP BY b.root
)
SELECT d.kind, d.id, d.person, d.project, d.title, d.since,
       floor(extract(epoch FROM now() - d.since) / 86400)::int AS days,
       d.due_at, coalesce(h.n, 0) AS holds_up
  FROM due d
  LEFT JOIN held h ON h.root = d.task_id;

COMMENT ON VIEW waits_on_person IS
  'What has waited on a person for more than 7 days (task 3181), one row each. kind task: a queued task assigned to a person (entity_people); since = when it last became queued by its events, else created_at; rows on hold are left out. kind question: a row of agent_notes in state question; since = its created_at, person = the project''s sponsor (the owner first of several) or NULL, title = its first 200 characters, due_at = that of its task. days: whole days since then. holds_up: open tasks that wait for the task (for a question, for its task), directly or through other open tasks; 0 without a task. Informs only: no rule, no message, no alert. Read-only.';

-- Same grants as rule_violations (046). A missing role is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE waits_on_person TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
