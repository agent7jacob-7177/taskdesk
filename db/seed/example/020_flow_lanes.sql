-- Example seed (task 1673): the Graph tab lanes (agent_flow_events.lane). Idempotent.
INSERT INTO entity_flow_lanes (key, dir, label, style, agent_key, task_lane, owner_input, sort) VALUES
  ('desktop',     'in',  'You · desktop',      'you',   NULL,    false, true,  10),
  ('tui',         'in',  'You · TUI',          'you',   NULL,    false, true,  20),
  ('chat',        'in',  'You · chat',         'you',   NULL,    false, true,  30),
  ('taskdesk',    'in',  'Task Desk',          'you',   NULL,    false, true,  40),
  ('peer',        'in',  'Peer agents',        'peer',  NULL,    false, false, 50),
  ('cron',        'in',  '(schedule)',         'sched', NULL,    false, false, 60),
  ('script',      'in',  '(schedule)',         'sched', NULL,    false, false, 70),
  ('cli',         'out', 'CLI runs',           'cli',   NULL,    false, false, 110),
  ('claude-code', 'out', 'Claude Code',        'cc',    NULL,    true,  false, 120),
  ('qwen',        'out', 'Local Qwen',         'qwen',  NULL,    true,  false, 130),
  ('beta',        'out', 'beta',               'peer',  'beta',  true,  false, 140),
  ('gamma',       'out', 'gamma',              'peer',  'gamma', true,  false, 150),
  ('delta',       'out', 'delta',              'peer',  'delta', true,  false, 160),
  ('subagent',    'out', 'Subagents',          'sub',   NULL,    false, false, 170),
  ('ask',         'out', 'Asks to the owner',  'you',   NULL,    true,  false, 180)
ON CONFLICT (key) DO NOTHING;
