-- Example seed (task 1673): the quota series the calendar and Finance read. Idempotent.
INSERT INTO entity_quota_providers (key, match, label, sort) VALUES
  ('claude_max', 'metric_prefix', 'Claude Max',               10),
  ('gemini',     'pool_label',    'Gemini (Antigravity)',     20),
  ('claude_gpt', 'pool_label',    'Claude/GPT (Antigravity)', 30)
ON CONFLICT (key) DO NOTHING;
