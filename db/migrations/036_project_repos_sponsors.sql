-- 036_project_repos_sponsors.sql (task 2150): several repos per project and project sponsors.
-- agent_projects.repo stays as it is: Task Desk and project_hubs.py read it.
-- Safe to apply twice: tables and indexes use IF NOT EXISTS, grants are repeatable.

CREATE TABLE IF NOT EXISTS agent_project_repos (
    project    text    NOT NULL REFERENCES agent_projects(key) ON UPDATE CASCADE ON DELETE CASCADE,
    repo       text    NOT NULL,
    is_primary boolean NOT NULL DEFAULT false,
    CONSTRAINT agent_project_repos_pkey PRIMARY KEY (project, repo),
    CONSTRAINT agent_project_repos_repo_check
        CHECK (repo ~ '^[A-Za-z0-9](?:[A-Za-z0-9._-]*)/[A-Za-z0-9._-]+$')
);

-- At most one primary repo per project.
CREATE UNIQUE INDEX IF NOT EXISTS agent_project_repos_one_primary
    ON agent_project_repos (project) WHERE is_primary;

COMMENT ON TABLE agent_project_repos IS
  'Git repos a project''s code lives in (owner/name). At most one is_primary per project; agent_projects.repo is unchanged.';

CREATE TABLE IF NOT EXISTS agent_project_sponsors (
    project text NOT NULL REFERENCES agent_projects(key) ON UPDATE CASCADE ON DELETE CASCADE,
    person  text NOT NULL REFERENCES entity_people(key) ON UPDATE CASCADE ON DELETE CASCADE,
    CONSTRAINT agent_project_sponsors_pkey PRIMARY KEY (project, person)
);

COMMENT ON TABLE agent_project_sponsors IS
  'People who sponsor a project (entity_people.key).';

-- Same SELECT grants as entity_people; a role that does not exist is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE agent_project_repos, agent_project_sponsors TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
