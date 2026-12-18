-- Example seed (task 1673): three demo projects. Idempotent: an existing key is left alone.
INSERT INTO agent_projects (key, name, repo, status) VALUES
  ('demo-app',   'Demo app',            'example/demo-app',   'active'),
  ('demo-site',  'Demo website',        'example/demo-site',  'active'),
  ('demo-ops',   'Demo ops and tooling', NULL,                'active')
ON CONFLICT (key) DO NOTHING;
