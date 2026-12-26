-- 053_task_indexes.sql (task 2693): add task-lookup indexes on agent_task_events and agent_tasks, and drop unused
-- indexes on agent_schedules.
-- agent_task_events had only (id) and (kind, at), so every lookup by task read all events of a kind;
-- agent_tasks_parent_idx speeds up parent_id lookups; the two agent_schedules indexes had no scans on the primary or
-- on the replicas checked. Plain CREATE INDEX is right: the tables are small and apply.py runs each file in a
-- transaction. Safe to apply twice.

CREATE INDEX IF NOT EXISTS agent_task_events_task_kind_at ON agent_task_events (task_id, kind, at);
CREATE INDEX IF NOT EXISTS agent_tasks_parent_idx ON agent_tasks (parent_id) WHERE parent_id IS NOT NULL;
DROP INDEX IF EXISTS agent_schedules_next_idx;
DROP INDEX IF EXISTS agent_schedules_task_ids_idx;
