-- 040_suggested_model.sql (task 2177): every work row carries a suggested model and thinking level.
-- (1) agent_models: the registry of model values (a registry value, not a version). A new model is a row.
-- (2) task_model_defaults (by size) and task_kind_labels (labels that move the thinking level one up or down).
--     Both are data: change a row, not code.
-- (3) agent_tasks.suggested_model, suggested_thinking, suggested_default (true while both values came from the defaults).
-- (4) BEFORE INSERT OR UPDATE trigger: fills missing values from the defaults, recomputes them when the size or
--     labels change while they are still defaults, refuses unknown values, and keeps rows for a person (assignee
--     registered as human) or a gate empty. Existing rows stay empty.
-- (5) task_plan and task_enqueue get p_model and p_thinking (defaults NULL), so an older caller works unchanged.
--     task_edit accepts suggested_model and suggested_thinking (a JSON null puts the defaults back).
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS agent_models (
    key   text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_-]*$'),
    label text NOT NULL,
    sort  integer NOT NULL DEFAULT 100
);
COMMENT ON TABLE agent_models IS 'Registry of suggested-model values (task 2177): local, haiku, sonnet, opus, gemini. Not versions. A new model is a row.';
INSERT INTO agent_models (key, label, sort) VALUES
  ('local',  'Local model',   10),
  ('haiku',  'Claude Haiku',  20),
  ('sonnet', 'Claude Sonnet', 30),
  ('opus',   'Claude Opus',   40),
  ('gemini', 'Gemini',        50)
ON CONFLICT (key) DO NOTHING;

-- Starting values from the plan page; to be corrected by what the run records show. XL is split first: none.
CREATE TABLE IF NOT EXISTS task_model_defaults (
    size     text PRIMARY KEY CHECK (size IN ('XS', 'S', 'M', 'L', 'XL')),
    model    text REFERENCES agent_models(key) ON UPDATE CASCADE,
    thinking text CHECK (thinking IN ('none', 'low', 'medium', 'high', 'xhigh')),
    CHECK ((model IS NULL) = (thinking IS NULL))
);
COMMENT ON TABLE task_model_defaults IS 'Default suggested model and thinking level by size (task 2177). A row with NULLs gives no default (XL).';
INSERT INTO task_model_defaults (size, model, thinking) VALUES
  ('XS', 'local',  'none'),
  ('S',  'local',  'low'),
  ('M',  'sonnet', 'medium'),
  ('L',  'opus',   'high'),
  ('XL', NULL,     NULL)
ON CONFLICT (size) DO NOTHING;

-- A label on the task row is the only signal for the kind of work. shift +1 = one thinking level up, -1 = one down.
CREATE TABLE IF NOT EXISTS task_kind_labels (
    label text PRIMARY KEY,
    shift integer NOT NULL CHECK (shift IN (-1, 1))
);
COMMENT ON TABLE task_kind_labels IS 'Labels that move the default thinking level (task 2177): planning, design and hard bugs +1; mechanical edits and checks -1.';
INSERT INTO task_kind_labels (label, shift) VALUES
  ('plan', 1), ('design', 1), ('bug', 1),
  ('docs', -1), ('review', -1)
ON CONFLICT (label) DO NOTHING;

ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS suggested_model text REFERENCES agent_models(key) ON UPDATE CASCADE;
ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS suggested_thinking text;
ALTER TABLE agent_tasks ADD COLUMN IF NOT EXISTS suggested_default boolean NOT NULL DEFAULT false;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                  WHERE conname = 'agent_tasks_suggested_thinking_check' AND conrelid = 'agent_tasks'::regclass) THEN
    ALTER TABLE agent_tasks ADD CONSTRAINT agent_tasks_suggested_thinking_check
      CHECK (suggested_thinking IS NULL OR suggested_thinking IN ('none', 'low', 'medium', 'high', 'xhigh'));
  END IF;
END $$;
COMMENT ON COLUMN agent_tasks.suggested_model IS 'Suggested model (agent_models.key). NULL for a person, a gate, and rows made before task 2177.';
COMMENT ON COLUMN agent_tasks.suggested_thinking IS 'Suggested thinking level: none, low, medium, high or xhigh.';
COMMENT ON COLUMN agent_tasks.suggested_default IS 'true while both values came from the defaults (size and labels); false for a deliberate choice or no values.';

-- Does no worker run this row: a person's, a gate or an epic? People come from the registry, never from names.
CREATE OR REPLACE FUNCTION task_row_is_unworked(p_kind text, p_assignee text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
  SELECT p_kind IN ('gate', 'epic')
      OR EXISTS (SELECT 1 FROM entity_agents a WHERE a.key = p_assignee AND (a.kind = 'human' OR a.person_key IS NOT NULL))
      OR EXISTS (SELECT 1 FROM entity_people e WHERE e.key = p_assignee)
$$;

-- The default (model, thinking) for a size and labels; NULLs when the size has none.
CREATE OR REPLACE FUNCTION task_model_default(p_size text, p_labels text[], OUT model text, OUT thinking text)
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  levels constant text[] := ARRAY['none', 'low', 'medium', 'high', 'xhigh'];
  v_shift integer;
  v_pos integer;
BEGIN
  SELECT d.model, d.thinking INTO model, thinking FROM task_model_defaults d WHERE d.size = p_size;
  IF model IS NULL THEN
    thinking := NULL;
    RETURN;
  END IF;
  SELECT coalesce(sum(k.shift), 0) INTO v_shift FROM task_kind_labels k WHERE k.label = ANY (coalesce(p_labels, '{}'));
  v_pos := array_position(levels, thinking) + greatest(-1, least(1, v_shift));
  thinking := levels[greatest(1, least(array_length(levels, 1), v_pos))];
END $$;

CREATE OR REPLACE FUNCTION agent_tasks_suggested() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  d record;
  v_ins boolean := TG_OP = 'INSERT';
  v_explicit boolean;
  v_recompute boolean;
BEGIN
  IF NEW.suggested_thinking IS NOT NULL AND NEW.suggested_thinking NOT IN ('none', 'low', 'medium', 'high', 'xhigh') THEN
    RAISE EXCEPTION 'unknown thinking level %: use none, low, medium, high or xhigh', NEW.suggested_thinking
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.suggested_model IS NOT NULL AND NOT EXISTS (SELECT 1 FROM agent_models WHERE key = NEW.suggested_model) THEN
    RAISE EXCEPTION 'unknown model %: not in agent_models', NEW.suggested_model USING ERRCODE = 'foreign_key_violation';
  END IF;

  v_explicit := CASE WHEN v_ins THEN NEW.suggested_model IS NOT NULL OR NEW.suggested_thinking IS NOT NULL
                     ELSE NEW.suggested_model IS DISTINCT FROM OLD.suggested_model
                       OR NEW.suggested_thinking IS DISTINCT FROM OLD.suggested_thinking END;

  IF task_row_is_unworked(NEW.kind, NEW.assignee) THEN
    IF v_explicit AND (v_ins OR NEW.suggested_model IS NOT NULL OR NEW.suggested_thinking IS NOT NULL) THEN
      RAISE EXCEPTION 'a row for a person or a gate, or an epic, has no suggested model or thinking level'
        USING ERRCODE = 'check_violation';
    END IF;
    NEW.suggested_model := NULL; NEW.suggested_thinking := NULL; NEW.suggested_default := false;
    RETURN NEW;
  END IF;

  IF NOT v_ins AND v_explicit AND NEW.suggested_model IS NULL AND NEW.suggested_thinking IS NULL THEN
    -- both cleared by the caller: back to the defaults
    v_explicit := false;
    NEW.suggested_default := false;
    v_recompute := true;
  ELSE
    v_recompute := NOT v_explicit AND NOT v_ins
      AND (NEW.suggested_default
           OR (NEW.suggested_model IS NULL AND NEW.suggested_thinking IS NULL
               -- it had no default before (no size, XL, a person's row); rows from before this migration stay empty
               AND ((SELECT m.model FROM task_model_default(OLD.size, OLD.labels) m) IS NULL
                    OR task_row_is_unworked(OLD.kind, OLD.assignee)))
          )
      AND (NEW.size IS DISTINCT FROM OLD.size OR NEW.labels IS DISTINCT FROM OLD.labels
           OR NEW.kind IS DISTINCT FROM OLD.kind OR NEW.assignee IS DISTINCT FROM OLD.assignee);
  END IF;

  IF v_ins AND NOT v_explicit THEN
    v_recompute := true;
  END IF;

  IF v_recompute THEN
    SELECT * INTO d FROM task_model_default(NEW.size, NEW.labels);
    NEW.suggested_model := d.model;
    NEW.suggested_thinking := d.thinking;
    NEW.suggested_default := d.model IS NOT NULL;
  ELSIF v_explicit THEN
    -- A deliberate choice: the other value, if missing, comes from the defaults, but the row is no longer a default.
    IF NEW.suggested_model IS NULL OR NEW.suggested_thinking IS NULL THEN
      SELECT * INTO d FROM task_model_default(NEW.size, NEW.labels);
      NEW.suggested_model := coalesce(NEW.suggested_model, d.model);
      NEW.suggested_thinking := coalesce(NEW.suggested_thinking, d.thinking);
    END IF;
    NEW.suggested_default := false;
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS agent_tasks_suggested ON agent_tasks;
CREATE TRIGGER agent_tasks_suggested
  BEFORE INSERT OR UPDATE OF size, labels, kind, assignee, suggested_model, suggested_thinking ON agent_tasks
  FOR EACH ROW
  EXECUTE FUNCTION agent_tasks_suggested();

-- task_enqueue: 037's 10-argument form gains p_model, p_thinking. The old form is dropped so a call stays unambiguous.
DROP FUNCTION IF EXISTS task_enqueue(text, text, text, text, text, text, integer, integer, text[], text);
CREATE OR REPLACE FUNCTION task_enqueue(
    p_created_by text,
    p_assignee text,
    p_title text,
    p_brief text,
    p_workdir text DEFAULT NULL,
    p_github_ref text DEFAULT NULL,
    p_priority integer DEFAULT 0,
    p_max_attempts integer DEFAULT 2,
    p_needs text[] DEFAULT NULL,
    p_size text DEFAULT NULL,
    p_model text DEFAULT NULL,
    p_thinking text DEFAULT NULL
) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_id bigint;
BEGIN
  INSERT INTO agent_tasks
    (created_by, assignee, title, brief, workdir, github_ref, priority, max_attempts, needs, size,
     suggested_model, suggested_thinking, updated_at)
  VALUES
    (p_created_by, p_assignee, p_title, p_brief, p_workdir, p_github_ref,
     coalesce(p_priority, 0), coalesce(p_max_attempts, 2), task_validate_needs(p_needs), p_size,
     p_model, p_thinking, now())
  RETURNING id INTO v_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (v_id, p_created_by, 'created', p_title);
  PERFORM pg_notify('agent_tasks_' || p_assignee, v_id::text);
  RETURN v_id;
END $$;

-- task_plan: 032's 17-argument form and the baseline's 16-argument form are replaced by one function with the
-- baseline's defaults and p_needs, p_model, p_thinking at the end. One function remains, so a call with fewer
-- arguments (an older caller) can never be ambiguous.
DROP FUNCTION IF EXISTS task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer, text[]);
DROP FUNCTION IF EXISTS task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer);
CREATE OR REPLACE FUNCTION task_plan(
    p_created_by text,
    p_assignee text,
    p_title text,
    p_brief text DEFAULT '',
    p_project text DEFAULT NULL,
    p_phase text DEFAULT NULL,
    p_kind text DEFAULT 'task',
    p_labels text[] DEFAULT '{}',
    p_size text DEFAULT NULL,
    p_parent_id bigint DEFAULT NULL,
    p_depends_on bigint[] DEFAULT '{}',
    p_hold boolean DEFAULT false,
    p_workdir text DEFAULT NULL,
    p_github_ref text DEFAULT NULL,
    p_priority integer DEFAULT 0,
    p_max_attempts integer DEFAULT 2,
    p_needs text[] DEFAULT NULL,
    p_model text DEFAULT NULL,
    p_thinking text DEFAULT NULL
) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_id bigint;
  v_deps bigint[] := coalesce(p_depends_on, '{}');
  v_unmet boolean;
  v_status text := 'queued';
  v_reason text;
BEGIN
  SELECT EXISTS (SELECT 1 FROM agent_tasks WHERE id = ANY(v_deps) AND status <> 'done')
    INTO v_unmet;
  IF coalesce(p_hold, false) THEN
    v_status := 'hold'; v_reason := 'manual';
  ELSIF v_unmet THEN
    v_status := 'hold'; v_reason := 'deps';
  END IF;
  INSERT INTO agent_tasks
    (created_by, assignee, title, brief, workdir, github_ref, priority, max_attempts,
     project, phase, kind, labels, size, parent_id, status, hold_reason, needs,
     suggested_model, suggested_thinking, updated_at)
  VALUES
    (p_created_by, p_assignee, p_title, coalesce(p_brief, ''), p_workdir, p_github_ref,
     coalesce(p_priority, 0), coalesce(p_max_attempts, 2),
     p_project, p_phase, coalesce(p_kind, 'task'), coalesce(p_labels, '{}'), p_size,
     p_parent_id, v_status, v_reason, task_validate_needs(p_needs),
     p_model, p_thinking, now())
  RETURNING id INTO v_id;
  INSERT INTO agent_task_deps (task_id, depends_on)
  SELECT DISTINCT v_id, d FROM unnest(v_deps) AS d;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (v_id, p_created_by, 'created', p_title);
  IF v_status = 'hold' THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (v_id, p_created_by, 'held', v_reason);
  ELSE
    PERFORM pg_notify('agent_tasks_' || p_assignee, v_id::text);
  END IF;
  RETURN v_id;
END $$;

-- task_edit as in the baseline, plus suggested_model and suggested_thinking (null = back to the defaults).
CREATE OR REPLACE FUNCTION task_edit(p_id bigint, p_actor text, p_changes jsonb, p_expected_updated_at timestamp with time zone DEFAULT NULL::timestamp with time zone) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $_$
DECLARE
  c jsonb := coalesce(p_changes, '{}'::jsonb);
  o agent_tasks;   -- row as it was
  n agent_tasks;   -- row as it will be
  k text;
  v jsonb;
  typ text;
  lines text[] := '{}';
  brief_changed boolean := false;
BEGIN
  IF jsonb_typeof(c) <> 'object' THEN
    RETURN 'invalid:changes';
  END IF;

  SELECT * INTO o FROM agent_tasks WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF p_expected_updated_at IS NOT NULL AND p_expected_updated_at IS DISTINCT FROM o.updated_at THEN
    RETURN 'stale';
  END IF;
  IF o.status IN ('claimed','running') THEN
    RETURN 'locked';
  END IF;

  -- Validate every key and build the new row; nothing is written yet.
  n := o;
  FOR k IN SELECT jsonb_object_keys(c) ORDER BY 1 LOOP
    v := c -> k;
    typ := jsonb_typeof(v);
    CASE k
      WHEN 'title' THEN
        IF typ <> 'string' OR btrim(v #>> '{}') = '' THEN RETURN 'invalid:title'; END IF;
        n.title := v #>> '{}';
      WHEN 'brief' THEN
        IF typ = 'null' THEN n.brief := '';
        ELSIF typ = 'string' THEN n.brief := v #>> '{}';
        ELSE RETURN 'invalid:brief';
        END IF;
      WHEN 'project' THEN
        IF typ = 'null' THEN n.project := NULL;
        ELSIF typ = 'string' AND EXISTS (SELECT 1 FROM agent_projects WHERE key = v #>> '{}') THEN
          n.project := v #>> '{}';
        ELSE RETURN 'invalid:project';
        END IF;
      WHEN 'kind' THEN
        IF typ <> 'string' OR (v #>> '{}') NOT IN ('task','epic','admin','gate') THEN
          RETURN 'invalid:kind';
        END IF;
        n.kind := v #>> '{}';
      WHEN 'assignee' THEN
        IF typ <> 'string' OR btrim(v #>> '{}') = '' THEN RETURN 'invalid:assignee'; END IF;
        n.assignee := v #>> '{}';
      WHEN 'priority' THEN
        IF typ <> 'number' OR (v #>> '{}') !~ '^-?[0-9]{1,9}$' THEN RETURN 'invalid:priority'; END IF;
        n.priority := (v #>> '{}')::int;
      WHEN 'labels' THEN
        IF typ = 'null' THEN n.labels := '{}';
        ELSIF typ = 'array'
              AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v) e WHERE jsonb_typeof(e) <> 'string') THEN
          n.labels := ARRAY(SELECT jsonb_array_elements_text(v));
        ELSE RETURN 'invalid:labels';
        END IF;
      WHEN 'parent_id' THEN
        IF typ = 'null' THEN n.parent_id := NULL;
        ELSIF typ = 'number' AND (v #>> '{}') ~ '^[0-9]{1,18}$'
              AND (v #>> '{}')::bigint <> p_id
              AND EXISTS (SELECT 1 FROM agent_tasks WHERE id = (v #>> '{}')::bigint) THEN
          n.parent_id := (v #>> '{}')::bigint;
        ELSE RETURN 'invalid:parent_id';
        END IF;
      WHEN 'phase', 'size', 'github_ref', 'workdir', 'result', 'result_url' THEN
        IF typ NOT IN ('string','null') THEN RETURN 'invalid:' || k; END IF;
        CASE k
          WHEN 'phase'      THEN n.phase      := v #>> '{}';
          WHEN 'size'       THEN n.size       := v #>> '{}';
          WHEN 'github_ref' THEN n.github_ref := v #>> '{}';
          WHEN 'workdir'    THEN n.workdir    := v #>> '{}';
          WHEN 'result'     THEN n.result     := v #>> '{}';
          WHEN 'result_url' THEN n.result_url := v #>> '{}';
        END CASE;
      WHEN 'suggested_model' THEN
        IF typ = 'null' THEN n.suggested_model := NULL;
        ELSIF typ = 'string' AND EXISTS (SELECT 1 FROM agent_models WHERE key = v #>> '{}') THEN
          n.suggested_model := v #>> '{}';
        ELSE RETURN 'invalid:suggested_model';
        END IF;
      WHEN 'suggested_thinking' THEN
        IF typ = 'null' THEN n.suggested_thinking := NULL;
        ELSIF typ = 'string' AND (v #>> '{}') IN ('none', 'low', 'medium', 'high', 'xhigh') THEN
          n.suggested_thinking := v #>> '{}';
        ELSE RETURN 'invalid:suggested_thinking';
        END IF;
      ELSE
        RETURN 'invalid:' || k;
    END CASE;
  END LOOP;

  -- Describe what really changed, in a fixed order; the brief goes last.
  IF n.title IS DISTINCT FROM o.title THEN
    lines := lines || ('title: ' || o.title || ' -> ' || n.title); END IF;
  IF n.project IS DISTINCT FROM o.project THEN
    lines := lines || ('project: ' || coalesce(o.project, 'null') || ' -> ' || coalesce(n.project, 'null')); END IF;
  IF n.phase IS DISTINCT FROM o.phase THEN
    lines := lines || ('phase: ' || coalesce(o.phase, 'null') || ' -> ' || coalesce(n.phase, 'null')); END IF;
  IF n.kind IS DISTINCT FROM o.kind THEN
    lines := lines || ('kind: ' || o.kind || ' -> ' || n.kind); END IF;
  IF n.assignee IS DISTINCT FROM o.assignee THEN
    lines := lines || ('assignee: ' || o.assignee || ' -> ' || n.assignee); END IF;
  IF n.priority IS DISTINCT FROM o.priority THEN
    lines := lines || ('priority: ' || o.priority || ' -> ' || n.priority); END IF;
  IF n.labels IS DISTINCT FROM o.labels THEN
    lines := lines || ('labels: ' || o.labels::text || ' -> ' || n.labels::text); END IF;
  IF n.size IS DISTINCT FROM o.size THEN
    lines := lines || ('size: ' || coalesce(o.size, 'null') || ' -> ' || coalesce(n.size, 'null')); END IF;
  IF n.parent_id IS DISTINCT FROM o.parent_id THEN
    lines := lines || ('parent_id: ' || coalesce(o.parent_id::text, 'null') || ' -> ' || coalesce(n.parent_id::text, 'null')); END IF;
  IF n.github_ref IS DISTINCT FROM o.github_ref THEN
    lines := lines || ('github_ref: ' || coalesce(o.github_ref, 'null') || ' -> ' || coalesce(n.github_ref, 'null')); END IF;
  IF n.workdir IS DISTINCT FROM o.workdir THEN
    lines := lines || ('workdir: ' || coalesce(o.workdir, 'null') || ' -> ' || coalesce(n.workdir, 'null')); END IF;
  IF n.result IS DISTINCT FROM o.result THEN
    lines := lines || ('result: ' || coalesce(o.result, 'null') || ' -> ' || coalesce(n.result, 'null')); END IF;
  IF n.result_url IS DISTINCT FROM o.result_url THEN
    lines := lines || ('result_url: ' || coalesce(o.result_url, 'null') || ' -> ' || coalesce(n.result_url, 'null')); END IF;
  IF n.suggested_model IS DISTINCT FROM o.suggested_model THEN
    lines := lines || ('suggested_model: ' || coalesce(o.suggested_model, 'null') || ' -> ' || coalesce(n.suggested_model, 'default')); END IF;
  IF n.suggested_thinking IS DISTINCT FROM o.suggested_thinking THEN
    lines := lines || ('suggested_thinking: ' || coalesce(o.suggested_thinking, 'null') || ' -> ' || coalesce(n.suggested_thinking, 'default')); END IF;
  brief_changed := n.brief IS DISTINCT FROM o.brief;

  IF cardinality(lines) = 0 AND NOT brief_changed THEN
    RETURN 'ok';
  END IF;
  IF brief_changed THEN
    lines := lines || ('brief: changed' || E'\n' || o.brief);
  END IF;

  UPDATE agent_tasks
     SET title = n.title, brief = n.brief, project = n.project, phase = n.phase,
         kind = n.kind, assignee = n.assignee, priority = n.priority, labels = n.labels,
         size = n.size, parent_id = n.parent_id, github_ref = n.github_ref,
         workdir = n.workdir, result = n.result, result_url = n.result_url,
         suggested_model = n.suggested_model, suggested_thinking = n.suggested_thinking,
         updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'edited', array_to_string(lines, E'\n'));
  -- A queued row handed to another assignee is new work for that assignee.
  IF o.status = 'queued' AND n.assignee IS DISTINCT FROM o.assignee THEN
    PERFORM pg_notify('agent_tasks_' || n.assignee, p_id::text);
  END IF;
  RETURN 'ok';
END $_$;

REVOKE ALL ON FUNCTION task_row_is_unworked(text, text), task_model_default(text, text[]), agent_tasks_suggested() FROM PUBLIC;
REVOKE ALL ON FUNCTION task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer, text[], text, text) FROM PUBLIC;

-- Readers see the registry and the defaults; callers use the functions. A role that does not exist is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      -- default privileges of the site may have handed out more: readers only read
      EXECUTE format('REVOKE ALL ON TABLE agent_models, task_model_defaults, task_kind_labels FROM %I', r);
      EXECUTE format('GRANT SELECT ON TABLE agent_models, task_model_defaults, task_kind_labels TO %I', r);
      EXECUTE format('REVOKE ALL ON FUNCTION task_row_is_unworked(text, text), task_model_default(text, text[]), agent_tasks_suggested() FROM %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION task_enqueue(text, text, text, text, text, text, integer, integer, text[], text, text, text) TO %I', r);
    END IF;
  END LOOP;
  FOREACH r IN ARRAY ARRAY['agents', 'taskdesk_app'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer, text[], text, text) TO %I', r);
    END IF;
  END LOOP;
END $$;
