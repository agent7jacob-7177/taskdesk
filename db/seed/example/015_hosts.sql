-- Example seed (task 2307): demo hosts. Idempotent. Generic names only.
INSERT INTO entity_hosts (key, label, os, role, power, sort) VALUES
  ('demo-gpu-01', 'demo-gpu-01', 'linux',    'gpu',     'always_on',  10),
  ('demo-nfs-01', 'demo-nfs-01', 'linux',    'storage', 'always_on',  20),
  ('demo-compute-01', 'demo-compute-01', 'linux', 'compute', 'on_demand', 30)
ON CONFLICT (key) DO NOTHING;
