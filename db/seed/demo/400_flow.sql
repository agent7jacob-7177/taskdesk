-- Demo data set, part 4: the flow events behind the Graph views of the main agent (no SQL function writes them; the
-- flow collector inserts the rows). Eight days of bursts between about 9:00 and 22:00 Eastern, quiet nights, a few
-- hand-offs that failed, and some still out. Row times in the future are left out.

-- "in" rows: what came to the main agent, and its scheduled runs.
INSERT INTO agent_flow_events (src_key, at, dir, lane, label, task_id)
SELECT 'demo-in-' || d || '-' || v.n, x.at, 'in', v.lane, v.label, t.id
  FROM generate_series(0, 8) AS d
 CROSS JOIN (VALUES
    (1,  9.2,  'desktop',  'Plan for today',                NULL),
    (2,  9.6,  'peer',     'beta: build is green',          NULL),
    (3,  10.3, 'tui',      'Look at the failed checks',     NULL),
    (4,  11.1, 'chat',     'Is the chart task done?',       NULL),
    (5,  12.9, 'taskdesk', 'Comment on a task',             'Offline sync: conflict screen'),
    (6,  13.4, 'desktop',  'Split the offline work',        NULL),
    (7,  13.8, 'peer',     'gamma: review finished',        NULL),
    (8,  14.3, 'desktop',  'Check the new menu',            NULL),
    (9,  14.9, 'taskdesk', 'Answer to a question',          'Pick the chart style for the dashboard'),
    (10, 15.6, 'tui',      'Run the tests again',           NULL),
    (11, 16.2, 'peer',     'delta: needs the station id',   NULL),
    (12, 17.1, 'chat',     'What is left for the release?', NULL),
    (13, 19.7, 'chat',     'One more idea for the guide',   NULL),
    (14, 21.3, 'desktop',  'Plan tomorrow',                 NULL),
    (15, 7.0,  'cron',     'Morning summary',               NULL),
    (16, 12.0,  'cron',    'Check the open questions',      NULL),
    (17, 18.0, 'cron',     'Evening summary',               NULL),
    (18, 3.0,  'script',   'Backup check',                  NULL),
    (19, 8.0,  'script',   'Disk space check',              NULL),
    (20, 13.0, 'script',   'Disk space check',              NULL),
    (21, 20.0, 'script',   'Disk space check',              NULL)
  ) AS v(n, hour, lane, label, task_title)
 CROSS JOIN LATERAL (
   SELECT (date_trunc('day', now() AT TIME ZONE 'America/New_York') - make_interval(days => d)
           + make_interval(mins => (v.hour * 60)::int + (d * 17 + v.n * 7) % 40)) AT TIME ZONE 'America/New_York' AS at
  ) AS x
  LEFT JOIN agent_tasks t ON t.title = v.task_title
 -- not every message arrives every day; schedules always run
 WHERE x.at <= now() AND (v.lane IN ('cron', 'script') OR (d * 5 + v.n * 3) % 7 <> 0);

-- "out" and "back" rows. task = the lane's hand-offs are tasks (one of the lane's finished rows is named).
CREATE TEMPORARY TABLE demo_handoffs AS
WITH plan(n, hour, lane, mins, label) AS (VALUES
    (1,  9.4,  'claude-code', 42,  NULL),
    (2,  9.8,  'qwen',        18,  NULL),
    (3,  10.5, 'cli',         4,   'search the code'),
    (4,  11.3, 'beta',        75,  NULL),
    (5,  11.6, 'subagent',    9,   'read the test output'),
    (6,  13.2, 'gamma',       120, NULL),
    (7,  13.5, 'claude-code', 55,  NULL),
    (8,  13.9, 'qwen',        12,  NULL),
    (9,  14.1, 'cli',         6,   'run the linter'),
    (10, 14.6, 'delta',       95,  NULL),
    (11, 15.0, 'subagent',    14,  'compare two designs'),
    (12, 15.4, 'qwen',        25,  NULL),
    (13, 15.9, 'claude-code', 80,  NULL),
    (14, 16.4, 'ask',         150, NULL),
    (15, 17.0, 'cli',         3,   'count the open rows'),
    (16, 19.9, 'beta',        48,  NULL),
    (17, 20.6, 'qwen',        15,  NULL)
),
timed AS (
  SELECT d, p.*, (date_trunc('day', now() AT TIME ZONE 'America/New_York') - make_interval(days => d)
                  + make_interval(mins => (p.hour * 60)::int + (d * 11 + p.n * 5) % 25))
                 AT TIME ZONE 'America/New_York' AS out_at
    FROM generate_series(0, 8) AS d CROSS JOIN plan p
   WHERE (d * 3 + p.n * 2) % 5 <> 0                          -- idle gaps
)
SELECT 'demo-' || d || '-' || n AS item, lane, label, out_at,
       out_at + make_interval(mins => mins + (d * 7) % 20) AS back_at,
       CASE WHEN (d * 13 + n) % 17 = 0 THEN 'failed' ELSE 'done' END AS outcome, d * 17 + n AS pick
  FROM timed WHERE out_at <= now()
UNION ALL
-- the last hours, so "now" and the 1-hour clock face always have something, open hand-offs included. None within
-- 20 minutes of the hour's edge, so that two previews started one after the other draw the same kinds of bar
SELECT 'demo-recent-' || n, lane, label, now() - make_interval(mins => ago),
       CASE WHEN mins IS NOT NULL THEN now() - make_interval(mins => ago - mins) END, 'done', n * 3
  FROM (VALUES
    (1, 'claude-code', 190, 70,        NULL),
    (2, 'cli',         40,  5,         'search the docs'),
    (3, 'qwen',        38,  16,        NULL),
    (4, 'subagent',    33,  11,        'check the sync tests'),
    (5, 'beta',        26,  NULL::int, NULL),
    (6, 'claude-code', 19,  NULL,      NULL),
    (7, 'gamma',       12,  NULL,      NULL),
    (8, 'cli',         4,   NULL,      'build the site')
  ) AS r(n, lane, ago, mins, label);

-- Which task a hand-off names: rows of the lane's kind of worker, in turn.
ALTER TABLE demo_handoffs ADD COLUMN task_id bigint;
UPDATE demo_handoffs h SET task_id = x.id
  FROM (SELECT lane, id, row_number() OVER (PARTITION BY lane ORDER BY id) - 1 AS k,
               count(*) OVER (PARTITION BY lane) AS total
          FROM (SELECT CASE WHEN worker LIKE 'Claude Code%' THEN 'claude-code' WHEN worker LIKE 'local Qwen%' THEN 'qwen' END
                       AS lane, id FROM agent_tasks WHERE status IN ('done', 'running')
                UNION ALL
                SELECT assignee, id FROM agent_tasks
                 WHERE assignee IN ('beta', 'gamma', 'delta') AND status IN ('done', 'running', 'failed', 'blocked')
                UNION ALL
                SELECT 'ask', id FROM agent_tasks WHERE assignee = 'owner') s
         WHERE lane IS NOT NULL) x
 WHERE h.lane = x.lane AND x.k = h.pick % x.total;

INSERT INTO agent_flow_events (src_key, at, dir, lane, item, label, task_id)
SELECT h.item || '-out', h.out_at, 'out', h.lane, h.item,
       coalesce('#' || h.task_id || ' ' || t.title, h.label), h.task_id
  FROM demo_handoffs h LEFT JOIN agent_tasks t ON t.id = h.task_id;

INSERT INTO agent_flow_events (src_key, at, dir, lane, item, dur_s, detail, task_id)
SELECT item || '-back', back_at, 'back', lane, item, extract(epoch FROM back_at - out_at)::int, outcome, task_id
  FROM demo_handoffs WHERE back_at <= now();

DROP TABLE demo_handoffs;

-- The flow collector's last run; the views say "not live" when it is more than 5 minutes old.
INSERT INTO agent_heartbeats (agent, component, host, at, info)
VALUES ('alpha', 'flow-collector', 'omega', now(), '{"rows": 40, "new": 3, "ms": 210}')
ON CONFLICT (agent, component) DO UPDATE SET at = now(), info = EXCLUDED.info;
