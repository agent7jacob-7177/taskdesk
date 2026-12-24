-- 043_model_access.sql (task 2308): agent_model_access – which agent reaches which model
-- and how (local, Claude Code, Antigravity, …). Like agent_models grants.
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS agent_model_access (
    agent      text NOT NULL REFERENCES entity_agents(key) ON UPDATE CASCADE,
    model      text NOT NULL REFERENCES agent_models(key) ON UPDATE CASCADE,
    via        text NOT NULL,                       -- how the agent reaches the model, e.g. 'local', 'Claude Code', 'Antigravity'
    model_name text,                                -- exact model string; may be empty
    is_default boolean NOT NULL DEFAULT false,       -- at most one default per agent
    PRIMARY KEY (agent, model, via)
);

COMMENT ON TABLE agent_model_access IS
    'Agent-model reachability: how an agent reaches a model (task 2308). At most one default per agent.';

-- Enforce at most one default per agent via a partial unique index.
CREATE UNIQUE INDEX IF NOT EXISTS agent_model_access_one_default
    ON agent_model_access (agent) INCLUDE (is_default)
    WHERE is_default;

-- Grants: same readers as agent_models (040) and entity_hosts (042).
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE agent_model_access TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
