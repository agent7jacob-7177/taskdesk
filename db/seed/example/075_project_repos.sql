-- Example seed (task 2150): repos and sponsors for the demo projects. Idempotent.
INSERT INTO agent_project_repos (project, repo, is_primary) VALUES
  ('demo-app',  'example/demo-app',     true),
  ('demo-app',  'example/demo-app-docs', false),
  ('demo-site', 'example/demo-site',    true)
ON CONFLICT DO NOTHING;

INSERT INTO agent_project_sponsors (project, person)
SELECT p.key, e.key FROM agent_projects p, entity_people e
 WHERE p.key IN ('demo-app', 'demo-site') AND e.role = 'owner'
ON CONFLICT DO NOTHING;
