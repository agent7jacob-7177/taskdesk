-- Demo data set (task 3432): five invented services on the demo hosts. host_impact(ARRAY['demo-nfs-01']) shows all
-- three effects.
INSERT INTO entity_services (key, label, kind, description, needs_hosts, sort) VALUES
  ('database',     'Database',     'database', 'Holds the tasks; a quorum of three',  2, 10),
  ('file-share',   'File share',   'storage',  'Shared files and build outputs',      1, 20),
  ('model-server', 'Model server', 'model',    'Serves the local model',              1, 30),
  ('task-board',   'Task board',   'web',      'The web board',                       1, 40),
  ('nightly-copy', 'Nightly copy', 'backup',   'Copies the shared files every night', 1, 50)
ON CONFLICT (key) DO NOTHING;

INSERT INTO entity_service_hosts (service, host, role) VALUES
  ('database',     'demo-nfs-01',     'primary'),
  ('database',     'demo-gpu-01',     'standby'),
  ('database',     'demo-compute-01', 'standby'),
  ('file-share',   'demo-nfs-01',     'primary'),
  ('model-server', 'demo-gpu-01',     'primary'),
  ('task-board',   'demo-compute-01', 'primary'),
  ('task-board',   'demo-gpu-01',     'standby'),
  ('nightly-copy', 'demo-compute-01', 'primary')
ON CONFLICT (service, host) DO NOTHING;

INSERT INTO entity_service_deps (service, depends_on, strength, note) VALUES
  ('task-board',   'database',     'hard', 'every page reads it'),
  ('task-board',   'model-server', 'soft', 'suggestions only'),
  ('nightly-copy', 'file-share',   'hard', 'the files it copies')
ON CONFLICT (service, depends_on) DO NOTHING;
