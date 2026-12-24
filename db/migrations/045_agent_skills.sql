-- 045_agent_skills.sql (task 2315): agent_skills and agent_toolsets – which skills and toolsets each agent has, and
-- the view agent_skill_spread (which agents share a skill, and whether their copies are equal).
-- A daily read-only collector writes the two tables: names and versions only, never the content of a skill or memory.
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS agent_skills (
    agent       text NOT NULL REFERENCES entity_agents(key) ON UPDATE CASCADE,
    program     text NOT NULL,                      -- hermes, claude, antigravity
    skill       text NOT NULL,
    category    text NOT NULL DEFAULT '',
    version     text,                               -- from the skill's own header; may be empty
    fingerprint text NOT NULL,                      -- first 12 hex characters of the SHA-256 of SKILL.md
    first_seen  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (agent, program, category, skill)
);

CREATE TABLE IF NOT EXISTS agent_toolsets (
    agent     text NOT NULL REFERENCES entity_agents(key) ON UPDATE CASCADE,
    program   text NOT NULL,
    toolset   text NOT NULL,
    enabled   boolean NOT NULL,
    last_seen timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (agent, program, toolset)
);

COMMENT ON TABLE agent_skills IS
    'Which skills each agent has (task 2315), written by a daily collector: names and versions only, never content.';
COMMENT ON COLUMN agent_skills.fingerprint IS
    'First 12 hex characters of the SHA-256 of SKILL.md: tells whether two copies are equal.';
COMMENT ON TABLE agent_toolsets IS 'Which toolsets each agent has, and whether they are enabled (task 2315).';

CREATE OR REPLACE VIEW agent_skill_spread AS
SELECT s.program,
       s.skill,
       array_agg(DISTINCT s.agent ORDER BY s.agent) AS agents,
       count(DISTINCT s.agent)                      AS agent_count,
       count(DISTINCT s.fingerprint)                AS versions,
       count(DISTINCT s.fingerprint) = 1            AS equal
  FROM agent_skills s
 GROUP BY s.program, s.skill;

COMMENT ON VIEW agent_skill_spread IS
    'One row per program and skill: which agents have it, how many different copies, and whether all are equal.';

-- Grants: the same readers as agent_model_access (043); only the group agents writes. A missing role is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE agent_skills, agent_toolsets, agent_skill_spread TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT INSERT, UPDATE, DELETE ON TABLE agent_skills, agent_toolsets TO agents;
  END IF;
END $$;
