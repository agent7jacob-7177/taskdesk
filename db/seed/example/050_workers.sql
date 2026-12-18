-- Example seed (task 1673): worker labels (agent_tasks.worker) and the patterns for legacy free text.
-- worker_group() and fin_lane() use an exact label first, then the first matching pattern (lowest priority number).
-- Idempotent.
INSERT INTO entity_workers (label, chart_group, fin_lane, agent_key, cli_accepts) VALUES
  ('Claude Code Opus',                 'Claude Opus',          'Claude Code Opus',      NULL,    true),
  ('Claude Code Sonnet',               'Claude Sonnet',        'Claude Code Sonnet',    NULL,    true),
  ('Claude Code Haiku',                'Claude Haiku',         'Other / unattributed',  NULL,    true),
  ('alpha main (Opus)',                'alpha (main agent)',   'alpha main (Opus)',     'alpha', true),
  ('alpha subagent (Opus)',            'alpha (main agent)',   'alpha subagent (Opus)', 'alpha', true),
  ('local Qwen on alpha',              'Local Qwen',           'Local Qwen',            'alpha', true),
  ('local Qwen on beta',               'Local Qwen',           'Local Qwen',            'beta',  true),
  ('local Qwen on gamma',              'Local Qwen',           'Local Qwen',            'gamma', true),
  ('local Qwen on delta',              'Local Qwen',           'Local Qwen',            'delta', true),
  ('Gemini on gamma',                  'Gemini',               'Gemini (Antigravity)',  'gamma', true),
  ('Gemini (Antigravity) on gamma',    'Gemini',               'Gemini (Antigravity)',  'gamma', false),
  ('owner',                            'Alex',                 'Other / unattributed',  NULL,    true),
  ('script',                           'Other',                'Other / unattributed',  NULL,    true)
ON CONFLICT (label) DO NOTHING;

INSERT INTO entity_worker_patterns (priority, pattern, chart_group, fin_lane) VALUES
  (10,  'alpha main%',       'alpha (main agent)', 'Other / unattributed'),
  (20,  'alpha subagent%',   'alpha (main agent)', 'Other / unattributed'),
  (30,  '%opus%',            'Claude Opus',        'Other / unattributed'),
  (40,  '%sonnet%',          'Claude Sonnet',      'Other / unattributed'),
  (50,  '%haiku%',           'Claude Haiku',       'Other / unattributed'),
  (60,  '%gemini%',          'Gemini',             'Gemini (Antigravity)'),
  (70,  'alpha%',            'alpha (main agent)', 'Other / unattributed'),
  (80,  '%qwen%',            'Local Qwen',         'Local Qwen'),
  (90,  'local agent on %',  'Local Qwen',         'Other / unattributed'),
  (100, 'local model on %',  'Local Qwen',         'Other / unattributed'),
  (110, 'owner%',            'Alex',               'Other / unattributed')
ON CONFLICT (priority) DO NOTHING;
