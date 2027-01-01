-- 071_entity_services.sql (task 3432): the services, the hosts they run on, what they depend on, and host_impact(),
-- which answers "what stops if these hosts go down?" from those tables alone. A site fills them from its own seed.
-- entity_pages_replace (070) already looks service keys up in entity_services once the table exists. Safe to apply twice.

CREATE TABLE IF NOT EXISTS entity_services (
    key         text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_-]*$'),
    label       text NOT NULL,
    kind        text NOT NULL,
    description text NOT NULL DEFAULT '',
    needs_hosts integer NOT NULL DEFAULT 1 CHECK (needs_hosts >= 1),
    sort        integer NOT NULL DEFAULT 100
);

CREATE TABLE IF NOT EXISTS entity_service_hosts (
    service text NOT NULL REFERENCES entity_services(key) ON UPDATE CASCADE ON DELETE CASCADE,
    host    text NOT NULL REFERENCES entity_hosts(key) ON UPDATE CASCADE,
    role    text NOT NULL CHECK (role IN ('primary', 'standby')),
    PRIMARY KEY (service, host)
);

CREATE TABLE IF NOT EXISTS entity_service_deps (
    service    text NOT NULL REFERENCES entity_services(key) ON UPDATE CASCADE ON DELETE CASCADE,
    depends_on text NOT NULL REFERENCES entity_services(key) ON UPDATE CASCADE ON DELETE CASCADE,
    strength   text NOT NULL CHECK (strength IN ('hard', 'soft')),
    note       text NOT NULL DEFAULT '',
    PRIMARY KEY (service, depends_on),
    CONSTRAINT entity_service_deps_not_itself CHECK (service <> depends_on)
);

COMMENT ON TABLE entity_services IS
  'Services (task 3432): what runs all the time and other things rely on. Filled by the site seed.';
COMMENT ON COLUMN entity_services.key IS 'Short name, as in service:<key> on a wiki page.';
COMMENT ON COLUMN entity_services.label IS 'The name to show.';
COMMENT ON COLUMN entity_services.kind IS 'What sort of service, in a word.';
COMMENT ON COLUMN entity_services.description IS 'What the service does.';
COMMENT ON COLUMN entity_services.needs_hosts IS
  'How many of its hosts must be up: 1, or for example 2 for a quorum of 3.';
COMMENT ON COLUMN entity_services.sort IS 'Order in lists.';

COMMENT ON TABLE entity_service_hosts IS 'The hosts each service runs on (task 3432).';
COMMENT ON COLUMN entity_service_hosts.service IS 'The service (entity_services.key).';
COMMENT ON COLUMN entity_service_hosts.host IS 'The host (entity_hosts.key).';
COMMENT ON COLUMN entity_service_hosts.role IS 'primary, or standby (ready to take over).';

COMMENT ON TABLE entity_service_deps IS 'What each service depends on (task 3432).';
COMMENT ON COLUMN entity_service_deps.service IS 'The service that depends (entity_services.key).';
COMMENT ON COLUMN entity_service_deps.depends_on IS 'The service it depends on (entity_services.key).';
COMMENT ON COLUMN entity_service_deps.strength IS 'hard: it does not work without it. soft: it works with less.';
COMMENT ON COLUMN entity_service_deps.note IS 'What the dependency is for.';

CREATE OR REPLACE FUNCTION host_impact(p_hosts text[]) RETURNS TABLE (service text, effect text, because text)
    LANGUAGE plpgsql STABLE
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  v_unknown text;
BEGIN
  IF p_hosts IS NULL THEN
    RAISE EXCEPTION 'host_impact needs a list of host keys, not NULL' USING ERRCODE = '22023';
  END IF;
  SELECT string_agg(DISTINCT coalesce(x, 'NULL'), ', ') INTO v_unknown
    FROM unnest(p_hosts) x
   WHERE NOT EXISTS (SELECT 1 FROM entity_hosts h WHERE h.key = x);
  IF v_unknown IS NOT NULL THEN
    RAISE EXCEPTION 'host_impact: unknown host: %', v_unknown
      USING ERRCODE = '22023', HINT = 'Host keys are in entity_hosts.';
  END IF;

  RETURN QUERY
  WITH RECURSIVE per_service AS (
    SELECT s.key, s.needs_hosts, count(*) AS total,
           count(*) FILTER (WHERE h.host = ANY (p_hosts)) AS lost,
           string_agg(h.host, ', ' ORDER BY h.host) FILTER (WHERE h.host = ANY (p_hosts)) AS lost_hosts,
           string_agg(h.host, ', ' ORDER BY h.host)
             FILTER (WHERE h.host = ANY (p_hosts) AND h.role = 'primary') AS lost_primary
      FROM entity_services s
      JOIN entity_service_hosts h ON h.service = s.key
     GROUP BY s.key
  ),
  short AS (  -- too few hosts left, by this loss
    SELECT p.key, format('%s of %s hosts left, needs %s (lost: %s)',
                         p.total - p.lost, p.total, p.needs_hosts, p.lost_hosts) AS why
      FROM per_service p
     WHERE p.lost > 0 AND p.total - p.lost < p.needs_hosts
  ),
  down (key) AS (  -- UNION drops a service seen before, so a dependency cycle ends
    SELECT s.key FROM short s
    UNION
    SELECT d.service FROM down x JOIN entity_service_deps d ON d.depends_on = x.key AND d.strength = 'hard'
  ),
  by_dep AS (
    SELECT d.service AS key, d.strength, string_agg(d.depends_on, ', ' ORDER BY d.depends_on) AS names
      FROM entity_service_deps d
     WHERE d.depends_on IN (SELECT x.key FROM down x)
     GROUP BY d.service, d.strength
  ),
  found (key, rank, effect, why) AS (
    SELECT s.key, 1, 'down', s.why FROM short s
    UNION ALL
    SELECT b.key, 2, 'down', 'hard dependency down: ' || b.names FROM by_dep b WHERE b.strength = 'hard'
    UNION ALL
    SELECT b.key, 3, 'degraded', 'soft dependency down: ' || b.names FROM by_dep b WHERE b.strength = 'soft'
    UNION ALL
    SELECT p.key, 4, 'failover', 'primary lost: ' || p.lost_primary FROM per_service p WHERE p.lost_primary IS NOT NULL
  ),
  worst AS (
    SELECT DISTINCT ON (f.key) f.key, f.effect, f.why, f.rank FROM found f ORDER BY f.key, f.rank
  )
  SELECT w.key, w.effect, w.why
    FROM worst w
    JOIN entity_services s ON s.key = w.key
   ORDER BY CASE w.effect WHEN 'down' THEN 1 WHEN 'degraded' THEN 2 ELSE 3 END, s.sort, s.key;
END $$;

COMMENT ON FUNCTION host_impact(text[]) IS
  'What stops if these hosts go down (task 3432): one row per affected service with its worst effect. down: fewer than needs_hosts hosts are left, or a hard dependency is down (through any number of steps). degraded: a soft dependency is down. failover: a primary host is lost, but the service is neither down nor degraded. because: the reason for that effect. Reads the registry only, not what is running. An unknown host is an error.';

REVOKE ALL ON FUNCTION host_impact(text[]) FROM PUBLIC;

-- Read grants as waits_on_person (067). Default privileges may give `agents` write rights on a new table: take them
-- back first (as 065), so that only the schema owner writes. A missing role is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON TABLE entity_services, entity_service_hosts, entity_service_deps FROM %I', r);
      EXECUTE format('GRANT SELECT ON TABLE entity_services, entity_service_hosts, entity_service_deps TO %I', r);
      EXECUTE format('GRANT EXECUTE ON FUNCTION host_impact(text[]) TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
