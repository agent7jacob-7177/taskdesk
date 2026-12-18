-- Example seed (task 1673): the demo registry. Generic names only: the owner "Alex" (key owner), the main agent alpha
-- and its interactive lane alpha-main, peer agents beta, gamma and delta, and the schedule host omega.
-- Idempotent: an existing key is left alone. Names are unqualified: the target schema comes from search_path.
INSERT INTO entity_people (key, display, role) VALUES
  ('owner', 'Alex', 'owner')
ON CONFLICT (key) DO NOTHING;

INSERT INTO entity_agents (key, label, kind, person_key, host_key, is_main, dispatches, peer, uploads,
                           schedule_host, on_calendar, sort, colour_slot) VALUES
  ('alpha',      'alpha',        'agent', NULL,    NULL,    true,  true,  false, true,  true,  false, 20, 3),
  ('alpha-main', 'alpha · main', 'lane',  NULL,    'alpha', false, false, false, false, false, true,  10, 0),
  ('beta',       'beta',         'agent', NULL,    NULL,    false, true,  true,  true,  true,  true,  30, 1),
  ('gamma',      'gamma',        'agent', NULL,    NULL,    false, true,  true,  true,  true,  true,  40, 5),
  ('delta',      'delta',        'agent', NULL,    NULL,    false, true,  true,  true,  true,  true,  50, 2),
  ('omega',      'omega',        'host',  NULL,    NULL,    false, false, false, false, true,  false, 60, 7),
  ('owner',      'Alex',         'human', 'owner', NULL,    false, false, false, false, false, true,  70, 4)
ON CONFLICT (key) DO NOTHING;
