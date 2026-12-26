-- 055_fin_task_facts_speed.sql (task 2814): precompute lane lookups once per distinct value in fin_task_facts.
-- Previously, subquery flattening inlined fin_lane_from_text(), fin_label_lane(), and the size-default
-- entity_fin_lanes lookup multiple times per row (for lane_hint, likely_lane, main_work, and routable),
-- and called fin_lane(t.worker) per row. Materializing base and the distinct-value lookup CTEs computes
-- each lane function once per distinct value and materializes likely_lane once per row while keeping
-- column names, order, types, and grants identical to 000_baseline.sql. Safe to apply twice;
-- CREATE OR REPLACE VIEW keeps the grants.

CREATE OR REPLACE VIEW fin_task_facts AS
WITH base AS MATERIALIZED (
  SELECT t.id,
         t.project,
         t.phase,
         t.kind,
         t.size,
         t.assignee,
         t.worker,
         t.status,
         t.attempt,
         t.labels,
         t.cost_usd,
         (t.progress ->> 'cost_source'::text) AS cost_source,
         COALESCE(t.started_at, ev.first_event_start) AS first_start_at,
         CASE
           WHEN t.status = 'done'::text THEN ev.last_done
           ELSE NULL::timestamp with time zone
         END AS done_at,
         (COALESCE(ev.trouble, (0)::bigint))::integer AS trouble_events,
         CASE
           WHEN (t.progress ->> 'escalated_from'::text) ~ '^[0-9]{1,18}$'::text
             THEN (t.progress ->> 'escalated_from'::text)::bigint
           ELSE NULL::bigint
         END AS escalated_from,
         COALESCE((t.result ~* '(^|\n)\s*VERDICT\s*:'::text), false) AS has_verdict,
         "substring"(t.brief, '(?i)lane:\s*([^\n.;(]*)'::text) AS hint,
         t.parent_id,
         t.title,
         t.created_at,
         t.due_at
    FROM agent_tasks t
    LEFT JOIN (
      SELECT e.task_id,
             min(e.at) FILTER (WHERE e.kind = ANY (ARRAY['claimed'::text, 'started'::text, 'running'::text])) AS first_event_start,
             max(e.at) FILTER (WHERE e.kind = 'done'::text) AS last_done,
             count(*) FILTER (WHERE e.kind = ANY (ARRAY['failed'::text, 'requeued'::text, 'blocked'::text])) AS trouble
        FROM agent_task_events e
       GROUP BY e.task_id
    ) ev ON ev.task_id = t.id
),
worker_lanes AS MATERIALIZED (
  SELECT d.worker, fin_lane(d.worker) AS lane
    FROM (SELECT DISTINCT worker FROM base WHERE worker IS NOT NULL) d
),
null_worker_lane AS MATERIALIZED (
  SELECT fin_lane(NULL::text) AS lane
),
hint_lanes AS MATERIALIZED (
  SELECT d.hint, fin_lane_from_text(d.hint) AS lane_hint
    FROM (SELECT DISTINCT hint FROM base WHERE hint IS NOT NULL) d
),
label_lanes AS MATERIALIZED (
  SELECT d.labels, fin_label_lane(d.labels) AS label_lane
    FROM (SELECT DISTINCT labels FROM base WHERE labels IS NOT NULL AND cardinality(labels) > 0) d
),
size_lanes AS MATERIALIZED (
  SELECT d.size,
         (SELECT l.key
            FROM entity_fin_lanes l
           WHERE d.size = ANY (l.default_sizes)
           ORDER BY l.sort, l.key
           LIMIT 1) AS size_lane
    FROM (SELECT DISTINCT size FROM base WHERE size IS NOT NULL) d
),
m AS MATERIALIZED (
  SELECT b.id,
         b.project,
         b.phase,
         b.kind,
         b.size,
         b.assignee,
         b.worker,
         b.status,
         b.attempt,
         b.labels,
         b.cost_usd,
         b.cost_source,
         CASE WHEN b.worker IS NULL THEN nwl.lane ELSE wl.lane END AS lane,
         b.first_start_at,
         b.done_at,
         b.trouble_events,
         b.escalated_from,
         b.has_verdict,
         hl.lane_hint,
         COALESCE(ll.label_lane, hl.lane_hint, sl.size_lane) AS likely_lane,
         b.parent_id,
         b.title,
         b.created_at,
         b.due_at
    FROM base b
    CROSS JOIN null_worker_lane nwl
    LEFT JOIN worker_lanes wl ON wl.worker = b.worker
    LEFT JOIN hint_lanes hl ON hl.hint = b.hint
    LEFT JOIN label_lanes ll ON ll.labels = b.labels
    LEFT JOIN size_lanes sl ON sl.size = b.size
),
s AS (
  SELECT m.id,
         m.project,
         m.phase,
         m.kind,
         m.size,
         m.assignee,
         m.worker,
         m.status,
         m.attempt,
         m.labels,
         m.cost_usd,
         m.cost_source,
         m.lane,
         m.first_start_at,
         m.done_at,
         m.trouble_events,
         m.escalated_from,
         m.has_verdict,
         m.lane_hint,
         m.likely_lane,
         m.parent_id,
         m.title,
         m.created_at,
         m.due_at,
         ((m.title ~ '^(Plan|Review|Deploy|Seed|Backfill|Apply|Verify|Install)'::text)
          OR ('plan'::text = ANY (m.labels))
          OR (m.likely_lane IN (SELECT l.key FROM entity_fin_lanes l WHERE l.main_work))) AS main_work,
         ((m.kind = 'task'::text)
          AND (m.status = ANY (ARRAY['queued'::text, 'hold'::text, 'running'::text, 'claimed'::text, 'blocked'::text, 'failed'::text]))
          AND (m.assignee IS DISTINCT FROM (SELECT pe.key FROM entity_people pe WHERE pe.role = 'owner'::text))) AS is_open
    FROM m
)
SELECT id,
       project,
       phase,
       kind,
       size,
       assignee,
       worker,
       status,
       attempt,
       labels,
       cost_usd,
       cost_source,
       lane,
       first_start_at,
       done_at,
       trouble_events,
       escalated_from,
       lane_hint,
       likely_lane,
       main_work,
       is_open,
       COALESCE((is_open AND (size = ANY (ARRAY['XS'::text, 'S'::text, 'M'::text, 'L'::text])) AND (NOT main_work)), false) AS routable,
       parent_id,
       title,
       created_at,
       due_at,
       has_verdict
  FROM s;
