-- Example seed (task 2308): model access for the demo agents. Idempotent.
-- alpha (main agent): local model locally, opus via Claude Code.
-- beta: gemini via Antigravity.
-- gamma: local model locally.
INSERT INTO agent_model_access (agent, model, via, model_name, is_default) VALUES
  ('alpha', 'local',  'local',     'qwen3.5-32b',        false),
  ('alpha', 'opus',   'Claude Code', 'claude-opus-4-20250514', true),
  ('beta',  'gemini', 'Antigravity', 'gemini-2.0-flash',   true),
  ('gamma', 'local',  'local',     'qwen3.5-32b',        true)
ON CONFLICT (agent, model, via) DO UPDATE SET
    model_name  = EXCLUDED.model_name,
    is_default  = EXCLUDED.is_default;
