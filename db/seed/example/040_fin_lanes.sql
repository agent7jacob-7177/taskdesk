-- Example seed (task 1673): the Finance lane groups. Colour slot 3 is the cash colour and is not used. Exactly one
-- lane is the catch-all (is_other). Idempotent.
INSERT INTO entity_fin_lanes (key, label, short, sort, colour_slot, pool, quota_provider, zero_cost, unmeasured,
                              main_work, is_other, ladder_step, default_sizes, text_words) VALUES
  ('Claude Code Opus',      'Claude Code Opus',      'Opus',          10, 0, 'claude', 'claude_max', false, false, false, false, 3, '{L}',      '{opus}'),
  ('Claude Code Sonnet',    'Claude Code Sonnet',    'Sonnet',        20, 1, 'claude', 'claude_max', false, false, false, false, 2, '{M}',      '{sonnet}'),
  ('Local Qwen',            'Local Qwen',            'Qwen',          30, 4, 'local',  NULL,         true,  false, false, false, 1, '{XS,S}',   '{local-agent,qwen,local}'),
  ('alpha main (Opus)',     'alpha main (Opus)',     'main Opus',     40, 5, 'main',   NULL,         false, true,  true,  false, NULL, '{}',    '{"alpha main"}'),
  ('alpha subagent (Opus)', 'alpha subagent (Opus)', 'subagent Opus', 50, 2, 'main',   NULL,         false, true,  false, false, NULL, '{}',    '{}'),
  ('Gemini (Antigravity)',  'Gemini (Antigravity)',  'Gemini',        60, 6, 'gemini', 'gemini',     true,  false, false, false, NULL, '{}',    '{}'),
  ('Other / unattributed',  'Other / unattributed',  'Other / unattributed', 99, 7, NULL, NULL,      false, false, false, true,  NULL, '{}',    '{}')
ON CONFLICT (key) DO NOTHING;
