-- 070_entity_pages.sql (task 3429): which wiki pages exist, what they are about and which tasks name them.
-- agent_db stays the only store: the header of a page is the source for its links, these tables are a copy that the
-- loader rewrites with entity_pages_replace and task_pages_replace. Safe to apply twice.

CREATE TABLE IF NOT EXISTS entity_pages (
    path      text PRIMARY KEY CHECK (path <> ''),
    title     text,
    goal      text,
    status    text,
    created   date,
    updated   date,
    keywords  text[] NOT NULL DEFAULT '{}',
    loaded_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS entity_page_links (
    path text NOT NULL REFERENCES entity_pages(path) ON UPDATE CASCADE ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('project', 'host', 'service', 'agent')),
    key  text NOT NULL,
    PRIMARY KEY (path, kind, key)
);
CREATE INDEX IF NOT EXISTS entity_page_links_about ON entity_page_links (kind, key);

CREATE TABLE IF NOT EXISTS task_page_links (
    task_id bigint NOT NULL REFERENCES agent_tasks(id) ON UPDATE CASCADE ON DELETE CASCADE,
    path    text NOT NULL CHECK (path <> ''),
    source  text NOT NULL CHECK (source IN ('brief', 'result', 'result_url', 'attachment')),
    PRIMARY KEY (task_id, path, source)
);
CREATE INDEX IF NOT EXISTS task_page_links_path ON task_page_links (path);

CREATE OR REPLACE VIEW entity_about AS
SELECT l.kind, l.key, p.path, p.title, p.status, p.updated
  FROM entity_page_links l
  JOIN entity_pages p ON p.path = l.path;

COMMENT ON TABLE entity_pages IS
  'Wiki pages (task 3429): a copy of the page headers, rewritten by entity_pages_replace. Do not edit by hand.';
COMMENT ON COLUMN entity_pages.path IS 'The page file, relative to the wiki root.';
COMMENT ON COLUMN entity_pages.title IS 'The title of the page.';
COMMENT ON COLUMN entity_pages.goal IS 'The Goal line of the page header.';
COMMENT ON COLUMN entity_pages.status IS 'The Status line of the page header.';
COMMENT ON COLUMN entity_pages.created IS 'The day the page was created, from its header.';
COMMENT ON COLUMN entity_pages.updated IS 'The day the page was last updated, from its header.';
COMMENT ON COLUMN entity_pages.keywords IS 'The Keywords of the page header.';
COMMENT ON COLUMN entity_pages.loaded_at IS 'When the loader last wrote this row.';

COMMENT ON TABLE entity_page_links IS
  'What each wiki page is about (task 3429), from the Project and About lines of its header. Rewritten by entity_pages_replace.';
COMMENT ON COLUMN entity_page_links.path IS 'The page (entity_pages.path).';
COMMENT ON COLUMN entity_page_links.kind IS 'project, host, service or agent.';
COMMENT ON COLUMN entity_page_links.key IS
  'Key in agent_projects, entity_hosts, entity_services or entity_agents (kind agent), by kind. No foreign key: the loader function leaves unknown keys out.';

COMMENT ON TABLE task_page_links IS
  'Which tasks name which wiki page (task 3429). Rewritten by task_pages_replace.';
COMMENT ON COLUMN task_page_links.task_id IS 'The task (agent_tasks.id).';
COMMENT ON COLUMN task_page_links.path IS
  'The page, relative to the wiki root. No foreign key: a page can be renamed later.';
COMMENT ON COLUMN task_page_links.source IS 'Where the task names the page: brief, result, result_url or attachment.';

COMMENT ON VIEW entity_about IS
  'The wiki pages about one thing (task 3429), for all kinds: filter by kind and key. Read-only.';
COMMENT ON COLUMN entity_about.kind IS 'project, host, service or agent.';
COMMENT ON COLUMN entity_about.key IS 'Key of the thing, by kind.';
COMMENT ON COLUMN entity_about.path IS 'The page (entity_pages.path).';
COMMENT ON COLUMN entity_about.title IS 'The title of the page.';
COMMENT ON COLUMN entity_about.status IS 'The status of the page.';
COMMENT ON COLUMN entity_about.updated IS 'The day the page was last updated.';

-- p_pages: every page of the wiki, as [{"path", "title", "goal", "status", "created", "updated", "keywords": [..],
-- "projects": ["<project key>", ..], "about": ["<kind>:<key>", ..]}, ..]. All but path may be left out.
-- -> {"pages": n, "links": n, "removed": n, "unknown": ["<kind>:<key>", ..]}
CREATE OR REPLACE FUNCTION entity_pages_replace(p_pages jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_services text[] := '{}';
  v_pages    int;
  v_links    int;
  v_removed  int;
  v_unknown  jsonb;
BEGIN
  IF jsonb_typeof(p_pages) IS DISTINCT FROM 'array' OR p_pages = '[]'::jsonb THEN
    RAISE EXCEPTION 'entity_pages_replace needs a list of pages that is not empty' USING ERRCODE = '22023';
  END IF;
  -- one load at a time: two that overlap would leave the pages of both. Readers are not held up.
  LOCK TABLE entity_pages IN SHARE ROW EXCLUSIVE MODE;
  -- entity_services comes with a later migration: until then no service key is known
  IF to_regclass('entity_services') IS NOT NULL THEN
    EXECUTE 'SELECT coalesce(array_agg(key), ''{}'') FROM entity_services' INTO v_services;
  END IF;

  DELETE FROM entity_pages o
   WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p_pages) e WHERE e->>'path' = o.path);
  GET DIAGNOSTICS v_removed = ROW_COUNT;
  DELETE FROM entity_page_links;

  INSERT INTO entity_pages AS o (path, title, goal, status, created, updated, keywords, loaded_at)
  SELECT r.path, r.title, r.goal, r.status, r.created, r.updated, coalesce(r.keywords, '{}'), now()
    FROM jsonb_to_recordset(p_pages)
         AS r(path text, title text, goal text, status text, created date, updated date, keywords text[])
  ON CONFLICT (path) DO UPDATE
     SET title = EXCLUDED.title, goal = EXCLUDED.goal, status = EXCLUDED.status, created = EXCLUDED.created,
         updated = EXCLUDED.updated, keywords = EXCLUDED.keywords, loaded_at = EXCLUDED.loaded_at;
  GET DIAGNOSTICS v_pages = ROW_COUNT;

  WITH named AS (
    SELECT e->>'path' AS path, btrim(l.pair) AS pair
      FROM jsonb_array_elements(p_pages) e
     CROSS JOIN LATERAL (
           SELECT 'project:' || btrim(x) AS pair
             FROM jsonb_array_elements_text(coalesce(nullif(e->'projects', 'null'), '[]')) x
           UNION ALL
           SELECT x FROM jsonb_array_elements_text(coalesce(nullif(e->'about', 'null'), '[]')) x) l
  ),
  link AS (
    SELECT DISTINCT path, pair, btrim(split_part(pair, ':', 1)) AS kind,
           btrim(substr(pair, nullif(strpos(pair, ':'), 0) + 1)) AS key
      FROM named
  ),
  checked AS (
    SELECT l.*, coalesce(CASE l.kind
             WHEN 'project' THEN EXISTS (SELECT 1 FROM agent_projects p WHERE p.key = l.key)
             WHEN 'host' THEN EXISTS (SELECT 1 FROM entity_hosts h WHERE h.key = l.key)
             WHEN 'service' THEN l.key = ANY (v_services)
             WHEN 'agent' THEN EXISTS (SELECT 1 FROM entity_agents a WHERE a.key = l.key AND a.kind = 'agent')
           END, false) AS known
      FROM link l
  ),
  stored AS (
    INSERT INTO entity_page_links (path, kind, key)
    SELECT DISTINCT path, kind, key FROM checked WHERE known
    RETURNING 1
  )
  SELECT (SELECT count(*) FROM stored),
         coalesce((SELECT jsonb_agg(DISTINCT c.pair ORDER BY c.pair) FROM checked c WHERE NOT c.known), '[]')
    INTO v_links, v_unknown;

  RETURN jsonb_build_object('pages', v_pages, 'links', v_links, 'removed', v_removed, 'unknown', v_unknown);
END $$;

COMMENT ON FUNCTION entity_pages_replace(jsonb) IS
  'Replace all wiki pages and page links in one transaction (task 3429). Unknown kind:key pairs are returned, not stored. An empty list is refused.';

-- p_links: every link, as [{"task_id", "path", "source"}, ..].
-- -> {"links": n, "removed": n, "unknown": [<task id>, ..]}
CREATE OR REPLACE FUNCTION task_pages_replace(p_links jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_links   int;
  v_removed int;
  v_unknown jsonb;
BEGIN
  IF jsonb_typeof(p_links) IS DISTINCT FROM 'array' OR p_links = '[]'::jsonb THEN
    RAISE EXCEPTION 'task_pages_replace needs a list of links that is not empty' USING ERRCODE = '22023';
  END IF;
  -- also for a task that does not exist, whose link the INSERT below never sees
  IF EXISTS (SELECT 1 FROM jsonb_to_recordset(p_links) AS r(path text, source text)
              WHERE coalesce(r.path, '') = ''
                 OR coalesce(r.source, '') NOT IN ('brief', 'result', 'result_url', 'attachment')) THEN
    RAISE EXCEPTION 'task_pages_replace: every link needs a path and a source (brief, result, result_url or attachment)'
      USING ERRCODE = '23514';
  END IF;
  LOCK TABLE task_page_links IN SHARE ROW EXCLUSIVE MODE;  -- one load at a time, as in entity_pages_replace

  DELETE FROM task_page_links o
   WHERE NOT EXISTS (SELECT 1 FROM jsonb_to_recordset(p_links) AS r(task_id bigint, path text, source text)
                      WHERE r.task_id = o.task_id AND r.path = o.path AND r.source = o.source);
  GET DIAGNOSTICS v_removed = ROW_COUNT;

  -- a task that does not exist is reported, not stored; a link without a task id fails the whole call
  INSERT INTO task_page_links (task_id, path, source)
  SELECT r.task_id, r.path, r.source
    FROM jsonb_to_recordset(p_links) AS r(task_id bigint, path text, source text)
   WHERE r.task_id IS NULL OR EXISTS (SELECT 1 FROM agent_tasks t WHERE t.id = r.task_id)
  ON CONFLICT DO NOTHING;

  SELECT count(*) INTO v_links FROM task_page_links;
  SELECT coalesce(jsonb_agg(DISTINCT r.task_id ORDER BY r.task_id), '[]') INTO v_unknown
    FROM jsonb_to_recordset(p_links) AS r(task_id bigint)
   WHERE r.task_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM agent_tasks t WHERE t.id = r.task_id);

  RETURN jsonb_build_object('links', v_links, 'removed', v_removed, 'unknown', v_unknown);
END $$;

COMMENT ON FUNCTION task_pages_replace(jsonb) IS
  'Replace all task-to-page links in one transaction (task 3429). Unknown task ids are returned, not stored. An empty list is refused.';

-- Default privileges may have handed out more. The loader runs on an agent host.
REVOKE ALL ON FUNCTION entity_pages_replace(jsonb), task_pages_replace(jsonb) FROM PUBLIC;

-- Read grants as waits_on_person (067). Default privileges may give `agents` write rights on a new table: take them
-- back first (as 065), so that only the two functions write. A missing role is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON TABLE entity_pages, entity_page_links, task_page_links, entity_about FROM %I', r);
      EXECUTE format('GRANT SELECT ON TABLE entity_pages, entity_page_links, task_page_links, entity_about TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    REVOKE ALL ON FUNCTION entity_pages_replace(jsonb), task_pages_replace(jsonb) FROM agent_workers;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION entity_pages_replace(jsonb), task_pages_replace(jsonb) TO agents;
  END IF;
END $$;
