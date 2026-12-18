-- Example seed (task 1673): two demo resources (key = kind:host, host = an entity_agents key). Idempotent.
INSERT INTO resources (key, kind, host, description, max_hold_s) VALUES
  ('gpu:alpha',        'gpu',      'alpha', 'GPU on alpha: renders vs the local model', 3600),
  ('emulator:beta',    'emulator', 'beta',  'Android emulators on beta',                3600)
ON CONFLICT (key) DO NOTHING;
