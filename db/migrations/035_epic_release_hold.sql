-- function: task_release_dependents() — epic exemption (task 1777)
CREATE OR REPLACE FUNCTION task_release_dependents() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  d record;
BEGIN
  FOR d IN
    SELECT t.id, t.assignee, t.start_after, t.kind
      FROM agent_tasks t
      JOIN agent_task_deps x ON x.task_id = t.id
     WHERE x.depends_on = NEW.id AND t.status = 'hold' AND t.hold_reason = 'deps'
       AND NOT EXISTS (SELECT 1 FROM agent_task_deps y
                         JOIN agent_tasks dt ON dt.id = y.depends_on
                        WHERE y.task_id = t.id AND dt.status <> 'done')
     ORDER BY t.id
       FOR UPDATE OF t
  LOOP
    IF d.kind = 'epic' THEN
      UPDATE agent_tasks SET status = 'hold', hold_reason = 'manual', updated_at = now()
       WHERE id = d.id;
      INSERT INTO agent_task_events (task_id, actor, kind, detail)
      VALUES (d.id, 'deps', 'released',
              'dependency #' || NEW.id || ' done; epic stays on hold');
    ELSIF d.start_after > now() THEN
      UPDATE agent_tasks SET hold_reason = 'scheduled', updated_at = now() WHERE id = d.id;
      INSERT INTO agent_task_events (task_id, actor, kind, detail)
      VALUES (d.id, 'deps', 'scheduled',
              'dependency #' || NEW.id || ' done; waits for planned start ' || task_time_text(d.start_after));
    ELSE
      UPDATE agent_tasks
         SET status = 'queued', hold_reason = NULL, updated_at = now()
       WHERE id = d.id;
      INSERT INTO agent_task_events (task_id, actor, kind, detail)
      VALUES (d.id, 'deps', 'released', 'dependency #' || NEW.id || ' done');
      PERFORM pg_notify('agent_tasks_' || d.assignee, d.id::text);
    END IF;
  END LOOP;
  RETURN NULL;
END $$;
