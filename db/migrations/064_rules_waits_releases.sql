-- 064_rules_waits_releases.sql (task 3145): rule_violations sees waits, outcomes and releases. Starts from 054.
--   R1   a lane_reason that only says "suggested model" is no reason (rules_v2_since).
--   R2   counts tasks FINISHED since rules_since (last done event, else updated_at); a check-only task with a result
--        of 20 characters or more has its evidence there.
--   R8   counts tasks finished since rules_since; hidden while the task waits and for outcome rejected or replaced;
--        a broken pull request link, and a pull request still unknown 24 hours after the finish, are violations.
--   R9   a release is also recognised by its link or text, see release_text (rules_v2_since).
--   R10  hidden while the task waits.
-- rules_v2_since (entity_settings, YYYY-MM-DD): the R1 and R9 changes apply to tasks finished from that day; while
-- it is missing both rules behave as in 054. Safe to apply twice; CREATE OR REPLACE keeps the grants of the view.

-- Does a result text say that a build went to TestFlight, Play internal or closed testing, App Review or a store?
-- Each clause is read alone, without what follows "not", "will" and the like up to the next comma.
CREATE OR REPLACE FUNCTION release_text(p_text text) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE
    AS $$
BEGIN
  -- most texts name no destination at all: answer those without splitting them
  IF coalesce(p_text, '') !~* '(flight|review|store|google play|play (internal|closed)|testing|closed (test|track)|internal (test|track)|IN_BETA)' THEN
    RETURN false;
  END IF;
  RETURN (
  WITH word AS (
    SELECT '(test ?flight|app review|app ?store|play ?store|google play|play (internal|closed)|'
        || '(internal|closed) (test|testing|track)|stores?)\y' AS dest
  ),
  clause AS (
    SELECT regexp_replace(c,
             '\y(not|never|nothing|without|no build|didn.t|wasn.t|hasn.t|couldn.t|cannot|will|would|should|must|'
             || 'to be|before|until|ready to|ready for)\y[^,]*', '', 'gi') AS c
      FROM regexp_split_to_table(coalesce(p_text, ''), '[;\n]+|[.!?]+(?=\s)') AS s(c)
  )
  SELECT EXISTS (
    SELECT 1 FROM clause, word
     WHERE
        -- "submitted to App Review", "uploaded build 7 to the App Store"
        (c ~* ('\y(submitted|uploaded|released|published|shipped|pushed|sent|promoted|rolled out|delivered|deployed|'
               || 'distributed)\y[^,]{0,60}\y(to|for|on|in|into)\y (the |a |both )?' || dest)
         AND c !~* '\y(screenshots?|metadata|listing|description|release notes|icon)\y')
        -- "1.0.1 (10001) is available to the closed test's testers", "the build is on TestFlight"
        OR c ~* ('\y(is|are)( now)? (live|available) (on|in|to) (the )?' || dest)
        OR c ~* ('\y(build|version)\y[^,]{0,30}\y(is|are)( now)? (on|in) (the )?' || dest)
        -- "TestFlight 1.1.1 (12) IN_BETA_TESTING": a destination beside a build number, unless only read
        OR (c ~* ('\y' || dest) AND c ~* '(\d+\.\d+(\.\d+)? ?\(\d+\)|\yIN_BETA_TESTING\y)'
            AND c !~* '^\W*(read|checked|looked)\y')
  )
  );
END $$;

COMMENT ON FUNCTION release_text(text) IS
  'True when a result text says that a build went to TestFlight, Play testing, App Review or a store (rule R9).';

CREATE OR REPLACE VIEW rule_violations AS
WITH since AS (
  SELECT (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_since') AS d,
         (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_v2_since') AS v2
),
done_events AS MATERIALIZED (
  SELECT e.task_id, max(e.at) AS at FROM agent_task_events e WHERE e.kind = 'done' GROUP BY e.task_id
),
t AS (
  -- named columns, never x.*: the view would depend on every column of agent_tasks and block dropping any of them
  SELECT x.id, x.kind, x.status, x.project, x.title, x.assignee, x.worker, x.size, x.progress, x.result_url,
         x.created_at, x.updated_at, x.started_at, x.heartbeat_at, x.result, x.outcome,
         coalesce(x.recheck_at > now(), false) AS is_waiting,
         coalesce(e.at, x.updated_at) AS finished_at,
         (x.status NOT IN ('done', 'cancelled')) AS is_open,
         (x.status = 'done' AND x.created_at >= (SELECT d FROM since LIMIT 1)) AS done_in_scope,
         (x.status = 'done' AND coalesce(e.at, x.updated_at) >= (SELECT d FROM since LIMIT 1)) AS finished_in_scope,
         -- false while rules_v2_since is missing: R1 and R9 then behave as before
         coalesce(x.status = 'done' AND coalesce(e.at, x.updated_at) >= (SELECT v2 FROM since LIMIT 1), false) AS v2
    FROM agent_tasks x
    LEFT JOIN done_events e ON e.task_id = x.id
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
   AND (nullif(btrim(t.progress->>'lane_reason'), '') IS NULL
        OR (t.v2 AND t.progress->>'lane_reason' ~* '^\s*suggested model[\s.!]*$'))
   AND nullif(btrim(t.progress->>'escalated_from'), '') IS NULL
UNION ALL
SELECT 'R2', 'task', t.id::text, t.project, t.title,
       'done with no result_url and no progress.no_url', t.finished_at
  FROM t
 WHERE t.finished_in_scope AND t.kind = 'task'
   AND nullif(btrim(t.result_url), '') IS NULL
   AND coalesce(t.progress->'no_url', 'null'::jsonb) IN ('null'::jsonb, 'false'::jsonb, '""'::jsonb)
   AND NOT (coalesce(length(btrim(t.result, E' \t\r\n')), 0) >= 20
            AND EXISTS (SELECT 1 FROM agent_tasks x WHERE x.id = t.id AND to_jsonb(x)->'labels' ? 'check-only'))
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
       CASE WHEN l.broken THEN 'pull request link is broken'
            WHEN p.state = 'OPEN' THEN 'pull request is open'
            WHEN p.state = 'CLOSED' THEN 'pull request was closed without merging'
            ELSE 'pull request not found' END,
       t.finished_at
  FROM t
 CROSS JOIN LATERAL (SELECT btrim(t.result_url) AS url) u  -- the key the hourly collector stores
 CROSS JOIN LATERAL (
   -- the forms the collector reads: /files, a slash or a # part may follow the number
   SELECT u.url ~ ('^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/pull/[0-9]{1,9}'
                   || '(/files)?/?(#\S*)?\s*$') AS well_formed) w
 CROSS JOIN LATERAL (
   SELECT u.url ~* '^\s*(https?://)?(www\.)?github\.com/.*/pull/' AND NOT w.well_formed AS broken) l
  LEFT JOIN task_pull_requests p ON p.url = u.url
 WHERE t.finished_in_scope AND t.kind = 'task' AND NOT t.is_waiting
   AND coalesce(t.outcome, '') NOT IN ('rejected', 'replaced')
   AND (l.broken
        OR (t.finished_at < now() - interval '24 hours'
            AND (p.state IN ('OPEN', 'CLOSED') OR (w.well_formed AND p.url IS NULL))))
   AND (coalesce(t.progress->'not_merged', 'null'::jsonb) IN ('null'::jsonb, 'false'::jsonb)
        OR btrim(t.progress->>'not_merged') = '')
UNION ALL
SELECT 'R9', 'task', t.id::text, t.project, t.title,
       'app release done with no progress.regression', t.updated_at
  FROM t
 WHERE t.done_in_scope AND t.kind IN ('task', 'admin')
   AND coalesce(t.progress->'regression', 'null'::jsonb) IN ('null'::jsonb, 'false'::jsonb, '""'::jsonb)
   -- to_jsonb, not x.labels: see 046. NULL labels match nothing. The CASE keeps release_text off older rows.
   AND CASE WHEN NOT t.v2 THEN
         EXISTS (SELECT 1 FROM agent_tasks x WHERE x.id = t.id AND to_jsonb(x)->'labels' ? 'app-release')
       ELSE
         (coalesce(t.progress->'not_release', 'null'::jsonb) IN ('null'::jsonb, 'false'::jsonb)
          OR btrim(t.progress->>'not_release') = '')
         AND t.title !~* '^\s*review\y'
         AND EXISTS (SELECT 1 FROM agent_tasks x
                      WHERE x.id = t.id AND NOT coalesce(to_jsonb(x)->'labels' ? 'review', false)
                        AND (coalesce(to_jsonb(x)->'labels' ? 'app-release', false)
                             OR t.result_url ~* '^\s*https?://(apps\.apple\.com/([a-z]{2}/)?app/|play\.google\.com/store/apps/details\?)'
                             OR release_text(concat_ws(E'\n', t.result, t.progress->>'no_url'))))
       END
UNION ALL
SELECT 'R10', 'task', t.id::text, t.project, t.title,
       t.status || CASE WHEN t.status IN ('claimed', 'running') THEN ', no update, heartbeat or comment for '
                        ELSE ', no update or comment for ' END
         || floor(extract(epoch FROM now() - a.at) / 86400)::int || ' day(s)',
       a.at
  FROM t
 CROSS JOIN LATERAL (SELECT greatest(t.updated_at, CASE WHEN t.status IN ('claimed', 'running') THEN t.heartbeat_at END,
                                       (SELECT max(n.created_at) FROM agent_notes n WHERE n.task_id = t.id)) AS at) a
 WHERE t.kind = 'task' AND NOT t.is_waiting
   AND ((t.status IN ('claimed', 'running') AND a.at < now() - interval '24 hours')
        OR (t.status IN ('failed', 'blocked') AND a.at < now() - interval '72 hours'));

COMMENT ON VIEW rule_violations IS
  'Violations of working-model rules R1 to R10 (tasks 2154, 2313, 3145), one row each. R2 and R8 count tasks finished on or after entity_settings rules_since; R1, R9 and done rows of R6 count tasks created on or after it. R2: the label check-only puts the evidence in a result of 20 characters or more. R9: progress.not_release (a reason) says the task is no release. rules_v2_since turns on the newer R1 and R9 checks. R8 and R10 are hidden while the task waits. Read-only; raises no alerts.';

-- The view runs release_text as its reader: the same readers as the view (046). A missing role is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION release_text(text) TO %I', r);
    END IF;
  END LOOP;
END $$;

-- in_scope of task_evidence (044) still goes by the creation date: its comment no longer promises the R2 rows.
COMMENT ON VIEW task_evidence IS
  'One row per finished task (status done, kind task) with its evidence (task 2312). in_scope: created on or after entity_settings rules_since. Rule R2 of rule_violations goes by the finish time and knows check-only. Read-only.';
