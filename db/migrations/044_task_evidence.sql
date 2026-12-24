-- 044_task_evidence.sql (task 2312): the read-only view task_evidence, one row per finished task (status done, kind
-- task), saying what shows that it is finished. No new column and no function: everything comes from result_url and
-- progress.no_url.
--
--   pull request       a GitHub /pull/N link
--   commit             a link with /commit/
--   test run           a link with /actions/runs/
--   page               any other http(s) link
--   file               a result_url without http
--   none, with reason  no link, and progress.no_url holds a reason
--   unknown            neither
--
-- A link wins over a reason. What counts as nothing is what R2 of rule_violations (039) counts as nothing: a blank
-- result_url; no progress.no_url, or JSON null, false or "". So "unknown and in_scope" is exactly the R2 rows.
-- in_scope: R2 applies, the task was created on or after entity_settings rules_since. A missing or malformed setting
-- (also a date that does not exist, such as 2026-13-45) puts no task in scope.
-- Safe to apply twice (CREATE OR REPLACE VIEW; grants are repeatable).

CREATE OR REPLACE VIEW task_evidence AS
WITH since AS (
  SELECT (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND pg_input_is_valid(s.value, 'date')
                      THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_since') AS d
),
t AS (
  -- named columns, never x.*: the view would depend on every column of agent_tasks and block dropping any of them
  SELECT x.id, x.project, x.title, x.worker, x.size, x.updated_at, x.created_at,
         nullif(btrim(x.result_url), '') AS link,
         CASE WHEN coalesce(x.progress->'no_url', 'null'::jsonb) NOT IN ('null'::jsonb, 'false'::jsonb, '""'::jsonb)
              THEN x.progress->>'no_url' END AS reason
    FROM agent_tasks x
   WHERE x.status = 'done' AND x.kind = 'task'
)
SELECT t.id, t.project, t.title, t.worker, t.size, t.updated_at AS finished,
       CASE WHEN t.link ~* '^https?://(www\.)?github\.com/[^/]+/[^/]+/pull/[0-9]+([/?#]|$)' THEN 'pull request'
            WHEN t.link ~* '^https?://.*/commit/' THEN 'commit'
            WHEN t.link ~* '^https?://.*/actions/runs/' THEN 'test run'
            WHEN t.link ~* '^https?://' THEN 'page'
            WHEN t.link IS NOT NULL THEN 'file'
            WHEN t.reason IS NOT NULL THEN 'none, with reason'
            ELSE 'unknown' END AS evidence,
       coalesce(t.link, t.reason) AS detail,
       coalesce(t.created_at >= (SELECT d FROM since), false) AS in_scope
  FROM t;

COMMENT ON VIEW task_evidence IS
  'One row per finished task (status done, kind task) with its evidence (task 2312). in_scope: rule R2 applies (entity_settings rules_since). Read-only.';

-- Same SELECT grants as rule_violations (039); a role that does not exist is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE task_evidence TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
