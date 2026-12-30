-- 066_rule_reviews.sql (task 3179): rule R11, a finished pull request has a review by another agent. Starts from 064.
-- (1) pr_key(). (2) rule_violations gets the branch R11. (3) task_set_review.
-- rules_v3_since (entity_settings, YYYY-MM-DD): R11 counts tasks finished from that day; while it is missing R11 lists
-- nothing. Safe to apply twice; CREATE OR REPLACE keeps the grants of the view.

-- 'owner/name#number' (lower case) of a well-formed pull request link (the forms R8 reads), else NULL.
CREATE OR REPLACE FUNCTION pr_key(p_url text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$
  -- one plain expression, no FROM: the planner inlines it into the view
  SELECT CASE WHEN btrim(p_url) ~ '^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/pull/[0-9]{1,9}(/files)?/?(#\S*)?\s*$'
              THEN lower(split_part(btrim(p_url), '/', 4) || '/' || split_part(btrim(p_url), '/', 5)) || '#'
                   || substring(btrim(p_url) FROM '/pull/([0-9]+)')::int END
$$;

COMMENT ON FUNCTION pr_key(text) IS
  'The pull request of a link as owner/name#number in lower case, NULL when the link is not a well-formed one (R11).';

CREATE OR REPLACE VIEW rule_violations AS
WITH since AS (
  SELECT (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_since') AS d,
         (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_v2_since') AS v2,
         (SELECT CASE WHEN s.value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN s.value::date END
            FROM entity_settings s WHERE s.key = 'rules_v3_since') AS v3
),
done_events AS MATERIALIZED (
  SELECT e.task_id, max(e.at) AS at FROM agent_task_events e WHERE e.kind = 'done' GROUP BY e.task_id
),
t AS (
  -- named columns, never x.*: the view would depend on every column of agent_tasks and block dropping any of them
  SELECT x.id, x.kind, x.status, x.project, x.title, x.assignee, x.worker, x.size, x.progress, x.result_url,
         x.created_at, x.updated_at, x.started_at, x.heartbeat_at, x.result, x.outcome,
         x.parent_id, x.github_ref,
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
),
-- R11. All of these are empty while rules_v3_since is missing.
agent_of AS (  -- an agent key and its machine: a lane (the main agent's interactive one) counts as its host
  SELECT a.key, a.kind, CASE WHEN a.kind = 'lane' THEN coalesce(a.host_key, a.key) ELSE a.key END AS machine
    FROM entity_agents a
   WHERE a.kind IN ('agent', 'lane')
),
pr_task AS MATERIALIZED (  -- every row with a well-formed pull request link; pr = 'owner/name#number'
  SELECT t.id, t.parent_id, t.kind, t.status, t.project, t.title, t.assignee, t.outcome, t.progress, t.finished_at,
         k.pr, coalesce(g.state = 'MERGED', false) AS merged,
         (coalesce(t.progress->'no_review', 'null'::jsonb) NOT IN ('null'::jsonb, 'false'::jsonb)
          AND btrim(t.progress->>'no_review') <> '') IS TRUE AS waived,
         (t.title ~* '^\s*review\s+[A-Za-z0-9._/-]+\s*#[0-9]{1,9}\s*:'
          OR EXISTS (SELECT 1 FROM agent_tasks x WHERE x.id = t.id AND to_jsonb(x)->'labels' ? 'review')) AS is_review
    FROM t
   CROSS JOIN LATERAL (SELECT pr_key(t.result_url) AS pr) k
    LEFT JOIN task_pull_requests g ON g.url = btrim(t.result_url)
   WHERE (SELECT v3 FROM since LIMIT 1) IS NOT NULL AND t.result_url LIKE '%github.com/%/pull/%' AND k.pr IS NOT NULL
),
pr_listed AS (  -- one row per pull request: the tracked (parent) task before its lane copy
  SELECT DISTINCT ON (d.pr) d.*
    FROM (SELECT p.*, array_agg(p.id) FILTER (WHERE p.status = 'done' AND p.kind = 'task' AND NOT p.is_review)
                        OVER w AS ids,
                 bool_or(p.merged) OVER w AS pr_merged, bool_or(p.waived) OVER w AS pr_waived
            FROM pr_task p
          WINDOW w AS (PARTITION BY p.pr)) d
   WHERE d.status = 'done' AND d.kind = 'task' AND NOT d.is_review
   ORDER BY d.pr, coalesce(d.parent_id = ANY (d.ids), false), d.id
),
pr_due AS MATERIALIZED (
  SELECT l.* FROM pr_listed l
   WHERE l.finished_at >= (SELECT v3 FROM since LIMIT 1) AND l.finished_at < now() - interval '24 hours'
     AND coalesce(l.outcome, '') NOT IN ('rejected', 'replaced')
     AND l.pr_merged AND NOT l.pr_waived
),
lane_built AS MATERIALIZED (  -- the machines that have a machine-lane task with the pull request
  SELECT p.pr, a.machine
    FROM pr_task p
    JOIN agent_of a ON a.key = p.assignee AND a.kind = 'agent'
   WHERE p.kind = 'task' AND p.status <> 'cancelled' AND NOT p.is_review
),
builder AS (  -- without a lane task: the assignee of the listed task
  SELECT b.pr, b.machine FROM lane_built b
  UNION ALL
  SELECT d.pr, coalesce(a.machine, d.assignee)
    FROM pr_due d
    LEFT JOIN agent_of a ON a.key = d.assignee
   WHERE d.pr NOT IN (SELECT b.pr FROM lane_built b)
),
review_task AS (  -- done tasks "Review <repo name> #<number>: ..."; github_ref, when set, names the repository
  SELECT lower(m.m[1]) AS name, m.m[2]::int AS number, lower(nullif(btrim(t.github_ref), '')) AS ref, t.assignee
    FROM t
   CROSS JOIN LATERAL (
     SELECT regexp_match(t.title, '^\s*review\s+([A-Za-z0-9._/-]+)\s*#([0-9]{1,9})\s*:', 'i') AS m) m
   WHERE (SELECT v3 FROM since LIMIT 1) IS NOT NULL AND t.status = 'done' AND m.m IS NOT NULL
),
review AS (
  SELECT d.pr, a.machine
    FROM pr_due d
   CROSS JOIN LATERAL (SELECT split_part(d.pr, '#', 1) AS repo, split_part(d.pr, '#', 2)::int AS number) k
    JOIN review_task r ON r.number = k.number
     AND r.name IN (k.repo, split_part(k.repo, '/', 2))
     AND coalesce(r.ref, k.repo) = k.repo
    JOIN agent_of a ON a.key = r.assignee
  UNION ALL
  SELECT p.pr, a.machine
    FROM pr_task p
    JOIN agent_of a ON a.key = btrim(p.progress->>'reviewed_by')
   WHERE NOT p.is_review
),
verdict AS (  -- another: some reviewer is none of the builders
  SELECT r.pr, bool_or(b.machine IS NULL) AS another
    FROM review r
    LEFT JOIN builder b ON b.pr = r.pr AND b.machine = r.machine
   GROUP BY r.pr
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
        OR (t.status IN ('failed', 'blocked') AND a.at < now() - interval '72 hours'))
UNION ALL
SELECT 'R11', 'task', d.id::text, d.project, d.title,
       CASE WHEN v.pr IS NULL THEN 'no review by another agent' ELSE 'reviewed only by the agent that built it' END,
       d.finished_at
  FROM pr_due d
  LEFT JOIN verdict v ON v.pr = d.pr
 WHERE v.another IS NOT TRUE;

COMMENT ON VIEW rule_violations IS
  'Violations of working-model rules R1 to R11 (tasks 2154, 2313, 3145, 3179), one row each. R2 and R8 count tasks finished on or after entity_settings rules_since; R1, R9 and done rows of R6 count tasks created on or after it. R2: the label check-only puts the evidence in a result of 20 characters or more. R9: progress.not_release (a reason) says the task is no release. rules_v2_since turns on the newer R1 and R9 checks. R8 and R10 are hidden while the task waits. R11: a finished task with a merged pull request has a review by another agent, listed once per pull request 24 hours after the finish: a done task "Review <repo name> #<number>: ..." of another agent, or progress.reviewed_by (another agent''s key). progress.no_review (a reason) says none was needed. R11 counts tasks finished on or after entity_settings rules_v3_since and lists nothing while that key is missing. Read-only; raises no alerts.';

-- -> ok, not_found, not_done or invalid:<field>. Both NULL clears. updated_at is left alone: rules R8 and R10 use it
-- as their clock. The builder is found as in R11 of rule_violations.
CREATE OR REPLACE FUNCTION task_set_review(
    p_id bigint,
    p_actor text,
    p_reviewed_by text,
    p_no_review text
) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_task     record;
  v_by       text := btrim(p_reviewed_by);
  v_no       text := btrim(p_no_review);
  v_machine  text;
  v_builders text[];
BEGIN
  IF btrim(coalesce(p_actor, '')) = '' THEN
    RETURN 'invalid:actor';
  END IF;
  IF v_by = '' THEN
    RETURN 'invalid:reviewed_by';
  END IF;
  IF v_no = '' OR (v_no IS NOT NULL AND v_by IS NOT NULL) THEN
    RETURN 'invalid:no_review';
  END IF;
  SELECT status, assignee, result_url INTO v_task FROM agent_tasks WHERE id = p_id FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF v_task.status <> 'done' THEN
    RETURN 'not_done';
  END IF;
  IF v_by IS NOT NULL THEN
    SELECT CASE WHEN a.kind = 'lane' THEN coalesce(a.host_key, a.key) ELSE a.key END INTO v_machine
      FROM entity_agents a WHERE a.key = v_by AND a.kind IN ('agent', 'lane');
    IF NOT FOUND THEN
      RETURN 'invalid:reviewed_by';
    END IF;
    SELECT array_agg(a.key) INTO v_builders
      FROM agent_tasks x
      JOIN entity_agents a ON a.key = x.assignee AND a.kind = 'agent'
     WHERE x.kind = 'task' AND x.status <> 'cancelled'
       AND (x.id = p_id OR pr_key(x.result_url) = pr_key(v_task.result_url))
       AND x.title !~* '^\s*review\s+[A-Za-z0-9._/-]+\s*#[0-9]{1,9}\s*:'
       AND NOT coalesce(to_jsonb(x)->'labels' ? 'review', false);
    IF v_builders IS NULL THEN
      v_builders := ARRAY[coalesce((SELECT coalesce(a.host_key, a.key) FROM entity_agents a
                                     WHERE a.key = v_task.assignee AND a.kind = 'lane'), v_task.assignee)];
    END IF;
    IF v_machine = ANY (v_builders) THEN
      RETURN 'invalid:reviewed_by';
    END IF;
  END IF;
  UPDATE agent_tasks
     SET progress = (coalesce(progress, '{}'::jsonb) - 'reviewed_by' - 'no_review')
                    || jsonb_strip_nulls(jsonb_build_object('reviewed_by', v_by, 'no_review', v_no))
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'review',
          coalesce('reviewed by ' || v_by, 'no review needed: ' || v_no, 'cleared'));
  RETURN 'ok';
END $$;

COMMENT ON FUNCTION task_set_review(bigint, text, text, text) IS
  'Record the review of a done task: progress.reviewed_by (a registered agent, not the builder) or progress.no_review (why none was needed). Both NULL clears.';

-- The view runs pr_key as its reader: the same readers as the view (046). A missing role is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION pr_key(text) TO %I', r);
    END IF;
  END LOOP;
END $$;

-- Same grants as task_set_outcome (062). Default privileges may have handed out more.
REVOKE ALL ON FUNCTION task_set_review(bigint, text, text, text) FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    REVOKE ALL ON FUNCTION task_set_review(bigint, text, text, text) FROM agent_workers;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION task_set_review(bigint, text, text, text) TO agents;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
    GRANT EXECUTE ON FUNCTION task_set_review(bigint, text, text, text) TO taskdesk_app;
  END IF;
END $$;
