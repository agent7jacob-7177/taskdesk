-- Example seed (task 1673): settings. finance_epic 0 = no epic (the Paths view then hides the apply section).
-- worker_group_other is what worker_group() returns for a label nothing matches. Idempotent.
INSERT INTO entity_settings (key, value, note) VALUES
  ('login_user',         'owner',               'the web login name (an entity_people key)'),
  ('site_label',         'demo · home network', 'login page footer'),
  ('finance_epic',       '0',                   'task id where "apply N" comments land; 0 = no epic'),
  ('worker_group_other', 'Other',               'worker_group() for a label no row or pattern matches')
ON CONFLICT (key) DO NOTHING;
