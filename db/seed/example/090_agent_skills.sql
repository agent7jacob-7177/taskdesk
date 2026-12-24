-- Example seed (task 2315): skills and toolsets of the demo agents. Idempotent. Made-up names and fingerprints.
-- note-taking: alpha and beta have equal copies; code-review: their copies differ.
INSERT INTO agent_skills (agent, program, skill, category, version, fingerprint) VALUES
  ('alpha', 'hermes', 'note-taking', 'writing',     '1.0', 'a1b2c3d4e5f6'),
  ('beta',  'hermes', 'note-taking', 'writing',     '1.0', 'a1b2c3d4e5f6'),
  ('alpha', 'claude', 'code-review', 'development', '1.1', '0123456789ab'),
  ('beta',  'claude', 'code-review', 'development', '1.0', 'ba9876543210'),
  ('gamma', 'antigravity', 'web-search', '',        NULL,  'c0ffee123456')
ON CONFLICT DO NOTHING;

INSERT INTO agent_toolsets (agent, program, toolset, enabled) VALUES
  ('alpha', 'hermes', 'terminal', true),
  ('alpha', 'hermes', 'browser',  false),
  ('beta',  'hermes', 'terminal', true)
ON CONFLICT DO NOTHING;
