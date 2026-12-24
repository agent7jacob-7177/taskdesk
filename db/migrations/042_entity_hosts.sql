-- 042_entity_hosts.sql (task 2307): machines get a table of their own, and an agent says where it runs and with what.
-- Additions only: entity_agents keeps its rows, kinds and host_key. Safe to apply twice.

CREATE TABLE IF NOT EXISTS entity_hosts (
    key   text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_-]*$'),
    label text NOT NULL,
    os    text NOT NULL,
    role  text NOT NULL,                      -- what the machine is for, in a few words
    power text NOT NULL DEFAULT 'always_on' CHECK (power IN ('always_on', 'on_demand')),
    sort  integer NOT NULL DEFAULT 100
);

COMMENT ON TABLE entity_hosts IS 'Machines, with or without an agent (entity_agents.runs_on). No addresses.';

ALTER TABLE entity_agents
    ADD COLUMN IF NOT EXISTS runs_on text REFERENCES entity_hosts(key) ON UPDATE CASCADE,
    ADD COLUMN IF NOT EXISTS program text;

COMMENT ON COLUMN entity_agents.runs_on IS 'The machine this agent runs on (entity_hosts.key).';
COMMENT ON COLUMN entity_agents.program IS 'The agent program, for example hermes.';

-- Same SELECT grants as entity_agents; a role that does not exist is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE entity_hosts TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
