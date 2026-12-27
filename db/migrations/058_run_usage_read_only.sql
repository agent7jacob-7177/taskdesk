-- 058_run_usage_read_only.sql (task 2905): agent_task_run_usage is written only through run_usage_set.
-- Where default privileges give the group `agents` every right on a new table, 057 left those in place.
-- It also turns agent_tasks_validate_needs (032) back on, in case it was switched off by hand: without it a
-- task can ask for a resource that does not exist and then waits for ever. Safe to apply twice.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    REVOKE ALL ON TABLE agent_task_run_usage FROM agents;
    GRANT SELECT ON TABLE agent_task_run_usage TO agents;
  END IF;
END $$;

ALTER TABLE agent_tasks ENABLE TRIGGER agent_tasks_validate_needs;
