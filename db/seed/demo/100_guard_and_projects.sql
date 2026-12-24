-- Demo data set (task 1709), part 1: guard, registry extras and projects. Invented data only.
-- The files of this directory run once, on a fresh database (README.md). Every time is relative to now().
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM agent_tasks) OR EXISTS (SELECT 1 FROM agent_flow_events) THEN
    RAISE EXCEPTION 'the demo seed needs a fresh database (tasks or flow events exist already)';
  END IF;
END $$;

-- Where the demo agents run and with what program (no screen reads this yet).
UPDATE entity_agents SET runs_on = v.host, program = v.program
  FROM (VALUES ('alpha', 'demo-gpu-01', 'hermes'), ('beta', 'demo-compute-01', 'hermes'),
               ('gamma', 'demo-compute-01', 'antigravity'), ('delta', 'demo-nfs-01', 'hermes'))
       AS v(key, host, program)
 WHERE entity_agents.key = v.key;

-- "books" is the key the Finance Risk "Practice change" section reads (taskdesk/finance_risk.py).
INSERT INTO agent_projects (key, name, repo, status, description, created_at, updated_at)
SELECT v.key, v.name, 'example/' || v.key, v.status, v.description,
       now() - make_interval(days => v.age), now() - make_interval(days => 2)
  FROM (VALUES
    ('orchard-app', 'Orchard app',     'active', 40, 'A phone app for keeping notes on fruit trees: what was planted, pruned and picked. This fortnight it learns to work offline.'),
    ('books',       'Field guide',     'active', 35, 'A printed and web field guide to orchard insects, written chapter by chapter.'),
    ('weather',     'Weather station', 'active', 28, 'A garden weather station: sensor readings, a small dashboard and frost warnings.'),
    ('website',     'Website refresh', 'active', 21, 'A new look and faster pages for the project website.')
  ) AS v(key, name, status, age, description);

UPDATE agent_projects SET description = v.description
  FROM (VALUES
    ('demo-app',  'The demo application that the other examples build on.'),
    ('demo-site', 'The public pages of the demo application.'),
    ('demo-ops',  'Backups, updates and the tools the agents use.')
  ) AS v(key, description)
 WHERE agent_projects.key = v.key;

INSERT INTO agent_project_repos (project, repo, is_primary) VALUES
  ('orchard-app', 'example/orchard-app', true),
  ('books',       'example/books',       true),
  ('weather',     'example/weather',     true),
  ('website',     'example/website',     true),
  ('demo-ops',    'example/demo-ops',    true)
ON CONFLICT DO NOTHING;

INSERT INTO agent_project_sponsors (project, person)
SELECT p.key, e.key FROM agent_projects p, entity_people e
 WHERE p.key IN ('orchard-app', 'books', 'weather', 'website', 'demo-ops') AND e.role = 'owner'
ON CONFLICT DO NOTHING;
