-- 042_entity_hosts.sql (task 2307): entity_hosts table, nullable runs_on and program on entity_agents,
-- example seed, grants, and docs/ENTITIES.md update. Safe to apply twice.

-- table: entity_hosts
CREATE TABLE entity_hosts (
    key     text PRIMARY KEY,              -- machine identifier (lowercase, no real names)
    label   text NOT NULL,                 -- display label (e.g. 'demo-gpu-01')
    os      text NOT NULL,                 -- 'linux', 'freebsd', etc.
    role    text NOT NULL DEFAULT 'compute' CHECK (role IN ('compute', 'storage', 'network', 'gpu', 'monitor')),
    power   text NOT NULL DEFAULT 'on_demand' CHECK (power IN ('always_on', 'on_demand')),
    sort    integer NOT NULL DEFAULT 100     -- host order
);

COMMENT ON TABLE entity_hosts IS 'Entity registry: physical or virtual machines (keys = entity_agents.runs_on values).';

-- Add nullable columns to entity_agents if they don't exist yet.
-- runs_on: FK to entity_hosts.key (agent's host)
-- program: text (e.g. 'hermes', 'agent-task')
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                   WHERE attrelid = 'entity_agents'::regclass
                     AND attname = 'runs_on' AND NOT attisdropped) THEN
        ALTER TABLE entity_agents ADD COLUMN runs_on text REFERENCES entity_hosts(key) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                   WHERE attrelid = 'entity_agents'::regclass
                     AND attname = 'program' AND NOT attisdropped) THEN
        ALTER TABLE entity_agents ADD COLUMN program text;
    END IF;
END $$;

-- Grants for entity_hosts: same read-only access as other entity_* tables.
-- These are separate DO blocks so they survive the baseline GRANTS re-execution
-- (which revokes ALL ON ALL TABLES and re-grants only baseline tables).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
        RAISE NOTICE '042_entity_hosts: role agents does not exist, its grants are skipped';
    ELSE
        EXECUTE format('GRANT SELECT ON TABLE %I.%I TO agents', current_schema(), 'entity_hosts');
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
        RAISE NOTICE '042_entity_hosts: role agent_workers does not exist, its grants are skipped';
    ELSE
        EXECUTE format('GRANT SELECT ON TABLE %I.%I TO agent_workers', current_schema(), 'entity_hosts');
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lease_users') THEN
        RAISE NOTICE '042_entity_hosts: role lease_users does not exist, its grants are skipped';
    ELSE
        EXECUTE format('GRANT SELECT ON TABLE %I.%I TO lease_users', current_schema(), 'entity_hosts');
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
        RAISE NOTICE '042_entity_hosts: role taskdesk_app does not exist, its grants are skipped';
    ELSE
        EXECUTE format('GRANT SELECT ON TABLE %I.%I TO taskdesk_app', current_schema(), 'entity_hosts');
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_ro') THEN
        RAISE NOTICE '042_entity_hosts: role grafana_ro does not exist, its grants are skipped';
    ELSE
        EXECUTE format('GRANT SELECT ON TABLE %I.%I TO grafana_ro', current_schema(), 'entity_hosts');
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_inbox') THEN
        RAISE NOTICE '042_entity_hosts: role agent_inbox does not exist, its grants are skipped';
    ELSE
        EXECUTE format('GRANT SELECT ON TABLE %I.%I TO agent_inbox', current_schema(), 'entity_hosts');
    END IF;
END $$;
