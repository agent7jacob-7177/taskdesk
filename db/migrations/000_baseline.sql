-- 000_baseline.sql (task 1656): the whole Task Desk schema, generated once from a live database whose ledger had
-- the full numbered history (the site history ends with 031_entity_switch.sql), then never edited.
-- covers-ledger-through: 031
-- (Edited once more before the live database adopted it, task 1682: the maintenance grants wait for PostgreSQL 17, and
-- every role gets USAGE on the target schema. After the adoption a change is a new numbered file, 032 and up.)
--
-- A new install runs this file first (db/apply.py --fresh, after db/bootstrap_roles.sql and the extensions), then
-- the later files of db/ORDER (032 and up). A database that already has the history records this file with
-- db/apply.py --adopt-baseline instead of running it.
--
-- Names are schema-relative: the target schema comes from search_path, and the functions that pin it
-- (SET search_path FROM CURRENT) pin that schema. No owner, no grant to a login role: the schema owner is whoever
-- runs apply.py (--fresh: the role taskdesk_owner, db/bootstrap_roles.sql); grants go to the generic and group roles of docs/ENTITIES.md section d only (end of file).
-- No data: the entity registry, projects and resources come from a seed (db/seed/example/ or a site seed).
-- check_function_bodies is off for this transaction only: SQL functions come before the tables they read.

SELECT set_config('check_function_bodies', 'false', true);

-- function: agent_flow_prune(integer)
CREATE FUNCTION agent_flow_prune(p_days integer DEFAULT 35) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE n bigint;
BEGIN
  DELETE FROM agent_flow_events WHERE at < now() - make_interval(days => p_days);
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $$;

-- function: calendar_dated(timestamp with time zone, timestamp with time zone)
CREATE FUNCTION calendar_dated(p_from timestamp with time zone, p_to timestamp with time zone) RETURNS TABLE(id bigint, title text, lane text, project text, status text, start_after timestamp with time zone, due_at timestamp with time zone)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
  SELECT t.id, t.title, t.assignee AS lane, t.project, t.status, t.start_after, t.due_at
    FROM agent_tasks t
   WHERE t.status <> 'cancelled'
     AND ((t.start_after >= p_from AND t.start_after < p_to)
          OR (t.due_at >= p_from AND t.due_at < p_to)
          OR (t.due_at < now() AND t.status NOT IN ('done', 'cancelled')))
   ORDER BY coalesce(t.start_after, t.due_at), t.id
$$;

-- function: calendar_done_daily(timestamp with time zone, timestamp with time zone)
CREATE FUNCTION calendar_done_daily(p_from timestamp with time zone, p_to timestamp with time zone) RETURNS TABLE(day date, lane text, project text, n integer, cost_usd numeric)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
  WITH done AS (
    SELECT e.task_id, max(e.at) AS at
      FROM agent_task_events e
     WHERE e.kind = 'done'
       AND e.task_id IN (SELECT x.task_id FROM agent_task_events x   -- (kind, at) index finds the window
                          WHERE x.kind = 'done' AND x.at >= p_from AND x.at < p_to)
     GROUP BY e.task_id
    HAVING max(e.at) >= p_from AND max(e.at) < p_to
  )
  SELECT (d.at AT TIME ZONE 'America/New_York')::date AS day,
         t.assignee AS lane,
         t.project,
         count(*)::integer AS n,
         sum(t.cost_usd) AS cost_usd
    FROM done d
    JOIN agent_tasks t ON t.id = d.task_id
   WHERE t.status = 'done'   -- reopened rows drop out, so the count matches the list's done filter
   GROUP BY 1, 2, 3
   ORDER BY 1, 2, 3
$$;

-- function: calendar_runs(timestamp with time zone, timestamp with time zone)
CREATE FUNCTION calendar_runs(p_from timestamp with time zone, p_to timestamp with time zone) RETURNS TABLE(id bigint, title text, lane text, project text, size text, status text, started_at timestamp with time zone, ended_at timestamp with time zone)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
  WITH ev AS (
    SELECT e.task_id,
           min(e.at) FILTER (WHERE e.kind IN ('claimed', 'started', 'running')) AS started_at,
           max(e.at) FILTER (WHERE e.kind = 'done') AS done_at,
           max(e.at) AS last_at
      FROM agent_task_events e
     GROUP BY e.task_id
  ), runs AS (
    -- end: the done event; null only while the row is active (claimed/running); a run that stopped another way
    -- (failed, cancelled, held, blocked, closed without a done event) ends at its last event, else updated_at
    SELECT t.id AS task_id, ev.started_at,
           CASE WHEN t.status IN ('claimed', 'running') THEN NULL   -- active (also a reopened row running again)
                WHEN t.status = 'done' AND ev.done_at >= ev.started_at THEN ev.done_at
                ELSE greatest(ev.started_at, coalesce(ev.last_at, t.updated_at)) END AS ended_at
      FROM ev
      JOIN agent_tasks t ON t.id = ev.task_id
     WHERE ev.started_at IS NOT NULL
  )
  SELECT t.id, t.title, t.assignee AS lane, t.project, t.size, t.status, r.started_at, r.ended_at
    FROM runs r
    JOIN agent_tasks t ON t.id = r.task_id
   WHERE r.started_at < p_to AND (r.ended_at IS NULL OR r.ended_at >= p_from)
   ORDER BY r.started_at, t.id
$$;

-- function: chat_messages_classify(text, text)
CREATE FUNCTION chat_messages_classify(p_message text, p_kind text, OUT o_in_reply_to bigint, OUT o_kind text) RETURNS record
    LANGUAGE sql IMMUTABLE
    AS $$
  SELECT (substring(p_message FROM '^\s*Re #(\d{1,18})'))::bigint,
         coalesce(p_kind, CASE
           WHEN p_message ~ '^\s*Re #\d+' AND p_message ILIKE '%CHANGES REQUESTED%' THEN 'change_request'
           WHEN p_message ~ '^\s*Re #\d+' THEN 'reply'
           WHEN p_message ~* '^\s*Review request:' THEN 'review_request'
           WHEN p_message ~* '^\s*Stall check from' THEN 'stall_check'
           ELSE 'message' END)
$$;

-- function: chat_messages_fill_reply_fields()
CREATE FUNCTION chat_messages_fill_reply_fields() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE c record;
BEGIN
  c := chat_messages_classify(NEW.message, NEW.kind);
  NEW.in_reply_to := coalesce(NEW.in_reply_to, c.o_in_reply_to);
  NEW.kind := c.o_kind;
  RETURN NEW;
END $$;

-- function: chat_messages_notify()
CREATE FUNCTION chat_messages_notify() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  IF NEW.receiver IS NOT NULL
     AND NOT coalesce(NEW.read_status, false)
     AND coalesce(NEW.task_state, '') <> 'heartbeat'
     AND NEW.sender IS DISTINCT FROM NEW.receiver THEN
    PERFORM pg_notify('chat_messages_' || NEW.receiver, NEW.identifier::text);
  END IF;
  RETURN NULL;
END
$$;

-- function: fin_entry_add(text, jsonb)
CREATE FUNCTION fin_entry_add(p_actor text, p_fields jsonb) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  a record;
  r fin_ledger;
  v text;
  new_id bigint;
BEGIN
  IF p_actor IS NULL OR btrim(p_actor) = '' THEN
    RAISE EXCEPTION 'invalid:actor' USING ERRCODE = 'check_violation';
  END IF;
  SELECT * INTO a FROM fin_entry_apply(NULL::fin_ledger, p_fields);
  IF a.bad IS NOT NULL THEN
    RAISE EXCEPTION 'invalid:%', a.bad USING ERRCODE = 'check_violation';
  END IF;
  r := a.result;
  r.confidence := coalesce(r.confidence, 'assumed');
  v := fin_entry_invalid(r);
  IF v IS NOT NULL THEN
    RAISE EXCEPTION 'invalid:%', v USING ERRCODE = 'check_violation';
  END IF;
  INSERT INTO fin_ledger (kind, category, vendor, item, amount_usd, cadence, starts_on, ends_on, spread_months,
                          project, confidence, source, created_by)
  VALUES (r.kind, r.category, r.vendor, r.item, r.amount_usd, r.cadence, r.starts_on, r.ends_on, r.spread_months,
          r.project, r.confidence, r.source, p_actor)
  RETURNING id INTO new_id;
  INSERT INTO fin_ledger_events (entry_id, actor, kind, detail) VALUES (new_id, p_actor, 'added', p_fields);
  RETURN new_id;
END
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

-- table: fin_ledger
CREATE TABLE fin_ledger (
    id bigint NOT NULL,
    kind text NOT NULL,
    category text NOT NULL,
    vendor text NOT NULL,
    item text NOT NULL,
    amount_usd numeric(12,4) NOT NULL,
    cadence text NOT NULL,
    starts_on date NOT NULL,
    ends_on date,
    spread_months integer,
    project text,
    confidence text DEFAULT 'assumed'::text NOT NULL,
    source text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    removed_at timestamp with time zone,
    CONSTRAINT fin_ledger_amount_check CHECK ((amount_usd >= (0)::numeric)),
    CONSTRAINT fin_ledger_cadence_check CHECK ((cadence = ANY (ARRAY['once'::text, 'month'::text, 'year'::text, 'per_kwh'::text]))),
    CONSTRAINT fin_ledger_category_check CHECK ((category = ANY (ARRAY['subscription'::text, 'domain'::text, 'account'::text, 'electricity'::text, 'hardware'::text, 'other'::text]))),
    CONSTRAINT fin_ledger_confidence_check CHECK ((confidence = ANY (ARRAY['assumed'::text, 'confirmed'::text]))),
    CONSTRAINT fin_ledger_dates_check CHECK (((ends_on IS NULL) OR (ends_on >= starts_on))),
    CONSTRAINT fin_ledger_item_check CHECK ((btrim(item) <> ''::text)),
    CONSTRAINT fin_ledger_kind_check CHECK ((kind = ANY (ARRAY['cost'::text, 'revenue'::text]))),
    CONSTRAINT fin_ledger_source_check CHECK ((btrim(source) <> ''::text)),
    CONSTRAINT fin_ledger_spread_check CHECK (((spread_months IS NULL) OR ((spread_months > 0) AND (cadence = 'once'::text)))),
    CONSTRAINT fin_ledger_vendor_check CHECK ((btrim(vendor) <> ''::text))
);

-- function: fin_entry_apply(fin_ledger, jsonb)
CREATE FUNCTION fin_entry_apply(base fin_ledger, p_fields jsonb, OUT result fin_ledger, OUT bad text) RETURNS record
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
  k text;
  allowed text[] := ARRAY['kind', 'category', 'vendor', 'item', 'amount_usd', 'cadence', 'starts_on', 'ends_on',
                          'spread_months', 'project', 'confidence', 'source'];
BEGIN
  result := base;
  IF p_fields IS NULL OR jsonb_typeof(p_fields) <> 'object' THEN
    bad := 'fields';
    RETURN;
  END IF;
  FOR k IN SELECT jsonb_object_keys(p_fields) LOOP
    IF NOT k = ANY (allowed) THEN
      bad := k;
      RETURN;
    END IF;
    BEGIN
      result := jsonb_populate_record(result, jsonb_build_object(k, p_fields -> k));
    EXCEPTION WHEN OTHERS THEN
      bad := k;
      RETURN;
    END;
  END LOOP;
END
$$;

-- function: fin_entry_edit(bigint, text, jsonb)
CREATE FUNCTION fin_entry_edit(p_id bigint, p_actor text, p_changes jsonb) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  cur fin_ledger;
  a record;
  v text;
BEGIN
  IF p_actor IS NULL OR btrim(p_actor) = '' THEN RETURN 'invalid:actor'; END IF;
  SELECT * INTO cur FROM fin_ledger WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN RETURN 'not_found'; END IF;
  IF cur.removed_at IS NOT NULL THEN RETURN 'removed'; END IF;
  IF p_changes IS NULL OR jsonb_typeof(p_changes) <> 'object' OR p_changes = '{}'::jsonb THEN
    RETURN 'invalid:changes';
  END IF;
  SELECT * INTO a FROM fin_entry_apply(cur, p_changes);
  IF a.bad IS NOT NULL THEN RETURN 'invalid:' || a.bad; END IF;
  v := fin_entry_invalid(a.result);
  IF v IS NOT NULL THEN RETURN 'invalid:' || v; END IF;
  UPDATE fin_ledger SET kind = (a.result).kind, category = (a.result).category, vendor = (a.result).vendor,
         item = (a.result).item, amount_usd = (a.result).amount_usd, cadence = (a.result).cadence,
         starts_on = (a.result).starts_on, ends_on = (a.result).ends_on,
         spread_months = (a.result).spread_months, project = (a.result).project,
         confidence = (a.result).confidence, source = (a.result).source, updated_at = now()
   WHERE id = p_id;
  INSERT INTO fin_ledger_events (entry_id, actor, kind, detail) VALUES (p_id, p_actor, 'edited', p_changes);
  RETURN 'ok';
END
$$;

-- function: fin_entry_end(bigint, text, date)
CREATE FUNCTION fin_entry_end(p_id bigint, p_actor text, p_ends_on date) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  cur fin_ledger;
BEGIN
  IF p_actor IS NULL OR btrim(p_actor) = '' THEN RETURN 'invalid:actor'; END IF;
  SELECT * INTO cur FROM fin_ledger WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN RETURN 'not_found'; END IF;
  IF cur.removed_at IS NOT NULL THEN RETURN 'removed'; END IF;
  IF p_ends_on IS NULL OR p_ends_on < cur.starts_on THEN RETURN 'invalid:ends_on'; END IF;
  UPDATE fin_ledger SET ends_on = p_ends_on, updated_at = now() WHERE id = p_id;
  INSERT INTO fin_ledger_events (entry_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'ended', jsonb_build_object('ends_on', p_ends_on));
  RETURN 'ok';
END
$$;

-- function: fin_entry_invalid(fin_ledger)
CREATE FUNCTION fin_entry_invalid(r fin_ledger) RETURNS text
    LANGUAGE sql STABLE
    AS $$
  SELECT CASE
    WHEN r.kind IS NULL OR r.kind NOT IN ('cost', 'revenue') THEN 'kind'
    WHEN r.category IS NULL OR r.category NOT IN ('subscription', 'domain', 'account', 'electricity', 'hardware', 'other')
      THEN 'category'
    WHEN r.vendor IS NULL OR btrim(r.vendor) = '' THEN 'vendor'
    WHEN r.item IS NULL OR btrim(r.item) = '' THEN 'item'
    WHEN r.amount_usd IS NULL OR r.amount_usd < 0 THEN 'amount_usd'
    WHEN r.cadence IS NULL OR r.cadence NOT IN ('once', 'month', 'year', 'per_kwh') THEN 'cadence'
    WHEN r.starts_on IS NULL THEN 'starts_on'
    WHEN r.ends_on IS NOT NULL AND r.ends_on < r.starts_on THEN 'ends_on'
    WHEN r.spread_months IS NOT NULL AND (r.spread_months <= 0 OR r.cadence <> 'once') THEN 'spread_months'
    WHEN r.project IS NOT NULL AND NOT EXISTS (SELECT 1 FROM agent_projects p WHERE p.key = r.project) THEN 'project'
    WHEN r.confidence IS NULL OR r.confidence NOT IN ('assumed', 'confirmed') THEN 'confidence'
    WHEN r.source IS NULL OR btrim(r.source) = '' THEN 'source'
    ELSE NULL END
$$;

-- function: fin_entry_remove(bigint, text)
CREATE FUNCTION fin_entry_remove(p_id bigint, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  cur fin_ledger;
BEGIN
  IF p_actor IS NULL OR btrim(p_actor) = '' THEN RETURN 'invalid:actor'; END IF;
  SELECT * INTO cur FROM fin_ledger WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN RETURN 'not_found'; END IF;
  IF cur.removed_at IS NOT NULL THEN RETURN 'removed'; END IF;
  UPDATE fin_ledger SET removed_at = now(), updated_at = now() WHERE id = p_id;
  INSERT INTO fin_ledger_events (entry_id, actor, kind) VALUES (p_id, p_actor, 'removed');
  RETURN 'ok';
END
$$;

-- function: fin_label_lane(text[])
CREATE FUNCTION fin_label_lane(labels text[]) RETURNS text
    LANGUAGE sql STABLE
    AS $$
  SELECT x.lane
    FROM (SELECT o.n, o.lab LIKE 'lane:%' AS is_lane,
                 CASE WHEN o.lab LIKE '%local-agent'
                      THEN (SELECT l.key FROM entity_fin_lanes l WHERE 'local-agent' = ANY (l.text_words)
                             ORDER BY l.sort, l.key LIMIT 1)
                      WHEN o.lab LIKE 'lane:%' THEN fin_lane_from_text(substr(o.lab, 6)) END AS lane
            FROM unnest(labels) WITH ORDINALITY AS o(lab, n)) x
   WHERE x.lane IS NOT NULL
   ORDER BY x.is_lane DESC, x.n
   LIMIT 1
$$;

-- function: fin_lane(text)
CREATE FUNCTION fin_lane(w text) RETURNS text
    LANGUAGE sql STABLE
    AS $$
  SELECT coalesce((SELECT x.fin_lane FROM entity_workers x WHERE x.label = w),
                  (SELECT p.fin_lane FROM entity_worker_patterns p WHERE w ILIKE p.pattern ORDER BY p.priority LIMIT 1),
                  (SELECT l.key FROM entity_fin_lanes l WHERE l.is_other))
$$;

-- function: fin_lane_from_text(text)
CREATE FUNCTION fin_lane_from_text(t text) RETURNS text
    LANGUAGE sql STABLE
    AS $$
  SELECT v.lane
    FROM (SELECT l.key AS lane, w.word FROM entity_fin_lanes l CROSS JOIN LATERAL unnest(l.text_words) AS w(word)) v
   WHERE regexp_instr(lower(t), '\m' || v.word) > 0
   ORDER BY regexp_instr(lower(t), '\m' || v.word), v.lane
   LIMIT 1
$$;

-- function: note_add(text, text, text, bigint)
CREATE FUNCTION note_add(p_actor text, p_body text, p_project text DEFAULT NULL::text, p_task_id bigint DEFAULT NULL::bigint) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_project text := p_project;
  v_id bigint;
BEGIN
  IF btrim(coalesce(p_body, '')) = '' THEN
    RAISE EXCEPTION 'invalid:body' USING ERRCODE = 'check_violation';
  END IF;
  IF (p_project IS NULL) = (p_task_id IS NULL) THEN
    RAISE EXCEPTION 'invalid:target' USING ERRCODE = 'check_violation';
  END IF;
  IF p_task_id IS NOT NULL THEN
    SELECT project INTO v_project FROM agent_tasks WHERE id = p_task_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'invalid:task' USING ERRCODE = 'check_violation';
    END IF;
  ELSIF NOT EXISTS (SELECT 1 FROM agent_projects WHERE key = p_project) THEN
    RAISE EXCEPTION 'invalid:project' USING ERRCODE = 'check_violation';
  END IF;

  INSERT INTO agent_notes (project, task_id, body, created_by)
  VALUES (v_project, p_task_id, p_body, p_actor)
  RETURNING id INTO v_id;
  IF p_task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_task_id, p_actor, 'commented', left(p_body, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (v_project, p_actor, 'note_added', left(p_body, 200));
  END IF;
  PERFORM pg_notify('agent_notes', v_id::text);
  RETURN v_id;
END $$;

-- function: note_answer(bigint, text, text)
CREATE FUNCTION note_answer(p_id bigint, p_actor text, p_body text) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  q agent_notes;
  v_id bigint;
BEGIN
  IF btrim(coalesce(p_body, '')) = '' THEN
    RAISE EXCEPTION 'invalid:body' USING ERRCODE = 'check_violation';
  END IF;
  SELECT * INTO q FROM agent_notes WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'not_found' USING ERRCODE = 'no_data_found';
  END IF;
  IF q.kind <> 'ask' OR q.state <> 'question' THEN
    RAISE EXCEPTION 'not_question' USING ERRCODE = 'check_violation';
  END IF;

  INSERT INTO agent_notes (project, task_id, body, question, created_by, reply_to)
  VALUES (q.project, q.task_id, p_body, q.question, p_actor, q.id)
  RETURNING id INTO v_id;
  UPDATE agent_notes
     SET state = 'ingested', outcome = 'Answered in N' || v_id, ingested_at = now(), ingested_by = p_actor,
         updated_at = now()
   WHERE id = q.id;
  IF q.task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (q.task_id, p_actor, 'question_answered', left(p_body, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (q.project, p_actor, 'question_answered', left(p_body, 200));
  END IF;
  PERFORM pg_notify('agent_notes', v_id::text);
  RETURN v_id;
END $$;

-- function: note_ask_new(text, text, text, bigint)
CREATE FUNCTION note_ask_new(p_actor text, p_question text, p_project text DEFAULT NULL::text, p_task_id bigint DEFAULT NULL::bigint) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_project text := p_project;
  v_id bigint;
BEGIN
  IF btrim(coalesce(p_question, '')) = '' THEN
    RAISE EXCEPTION 'invalid:question' USING ERRCODE = 'check_violation';
  END IF;
  IF (p_project IS NULL) = (p_task_id IS NULL) THEN
    RAISE EXCEPTION 'invalid:target' USING ERRCODE = 'check_violation';
  END IF;
  IF p_task_id IS NOT NULL THEN
    SELECT project INTO v_project FROM agent_tasks WHERE id = p_task_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'invalid:task' USING ERRCODE = 'check_violation';
    END IF;
  ELSIF NOT EXISTS (SELECT 1 FROM agent_projects WHERE key = p_project) THEN
    RAISE EXCEPTION 'invalid:project' USING ERRCODE = 'check_violation';
  END IF;

  INSERT INTO agent_notes (project, task_id, body, question, created_by, state, kind)
  VALUES (v_project, p_task_id, p_question, p_question, p_actor, 'question', 'ask')
  RETURNING id INTO v_id;
  IF p_task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_task_id, p_actor, 'agent_question', left(p_question, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (v_project, p_actor, 'agent_question', left(p_question, 200));
  END IF;
  RETURN v_id;
END $$;

-- function: note_delete(bigint, text)
CREATE FUNCTION note_delete(p_id bigint, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  o agent_notes;
BEGIN
  SELECT * INTO o FROM agent_notes WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF o.created_by IS DISTINCT FROM p_actor THEN
    RETURN 'not_author';
  END IF;
  IF o.state NOT IN ('open','question') THEN
    RETURN 'not_open';
  END IF;
  DELETE FROM agent_notes WHERE id = p_id;
  IF o.task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (o.task_id, p_actor, 'comment_deleted', left(o.body, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (o.project, p_actor, 'note_deleted', left(o.body, 200));
  END IF;
  RETURN 'ok';
END $$;

-- function: note_edit(bigint, text, text)
CREATE FUNCTION note_edit(p_id bigint, p_actor text, p_body text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  o agent_notes;
BEGIN
  SELECT * INTO o FROM agent_notes WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF o.created_by IS DISTINCT FROM p_actor THEN
    RETURN 'not_author';
  END IF;
  IF o.state NOT IN ('open','question') THEN
    RETURN 'not_open';
  END IF;
  IF btrim(coalesce(p_body, '')) = '' THEN
    RETURN 'invalid:body';
  END IF;
  UPDATE agent_notes SET body = p_body, state = 'open', updated_at = now() WHERE id = p_id;
  IF o.task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (o.task_id, p_actor, 'comment_edited', left(p_body, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (o.project, p_actor, 'note_edited', left(p_body, 200));
  END IF;
  PERFORM pg_notify('agent_notes', p_id::text);
  RETURN 'ok';
END $$;

-- function: note_ingest(bigint, text, text, bigint[])
CREATE FUNCTION note_ingest(p_id bigint, p_actor text, p_outcome text, p_task_ids bigint[] DEFAULT '{}'::bigint[]) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  o agent_notes;
BEGIN
  SELECT * INTO o FROM agent_notes WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF o.state = 'ingested' THEN
    RETURN 'already';
  END IF;
  IF btrim(coalesce(p_outcome, '')) = '' THEN
    RETURN 'invalid:outcome';
  END IF;
  UPDATE agent_notes
     SET state = 'ingested', outcome = p_outcome, task_ids = coalesce(p_task_ids, '{}'),
         ingested_at = now(), ingested_by = p_actor
   WHERE id = p_id;
  IF o.task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (o.task_id, p_actor, 'comment_ingested', left(p_outcome, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (o.project, p_actor, 'note_ingested', left(p_outcome, 200));
  END IF;
  RETURN 'ok';
END $$;

-- function: note_question(bigint, text, text)
CREATE FUNCTION note_question(p_id bigint, p_actor text, p_question text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  o agent_notes;
BEGIN
  SELECT * INTO o FROM agent_notes WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF o.state <> 'open' THEN
    RETURN 'already';
  END IF;
  IF btrim(coalesce(p_question, '')) = '' THEN
    RETURN 'invalid:question';
  END IF;
  UPDATE agent_notes SET state = 'question', question = p_question WHERE id = p_id;
  IF o.task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (o.task_id, p_actor, 'comment_question', left(p_question, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (o.project, p_actor, 'note_question', left(p_question, 200));
  END IF;
  RETURN 'ok';
END $$;

-- function: note_restore(bigint, text)
CREATE FUNCTION note_restore(p_id bigint, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  o agent_notes;
BEGIN
  SELECT * INTO o FROM agent_notes WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF o.state <> 'ingested' THEN
    RETURN 'not_ingested';
  END IF;
  UPDATE agent_notes SET state = 'open', updated_at = now() WHERE id = p_id;
  IF o.task_id IS NOT NULL THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (o.task_id, p_actor, 'comment_restored', left(o.body, 200));
  ELSE
    INSERT INTO agent_project_events (project, actor, kind, detail)
    VALUES (o.project, p_actor, 'note_restored', left(o.body, 200));
  END IF;
  PERFORM pg_notify('agent_notes', p_id::text);
  RETURN 'ok';
END $$;

-- function: project_edit(text, text, jsonb, timestamp with time zone)
CREATE FUNCTION project_edit(p_key text, p_actor text, p_changes jsonb, p_expected_updated_at timestamp with time zone DEFAULT NULL::timestamp with time zone) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  c jsonb := coalesce(p_changes, '{}'::jsonb);
  o agent_projects;   -- row as it was
  n agent_projects;   -- row as it will be
  k text;
  v jsonb;
  typ text;
  lines text[] := '{}';
BEGIN
  IF jsonb_typeof(c) <> 'object' THEN
    RETURN 'invalid:changes';
  END IF;

  SELECT * INTO o FROM agent_projects WHERE key = p_key FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF p_expected_updated_at IS NOT NULL AND p_expected_updated_at IS DISTINCT FROM o.updated_at THEN
    RETURN 'stale';
  END IF;

  n := o;
  FOR k IN SELECT jsonb_object_keys(c) ORDER BY 1 LOOP
    v := c -> k;
    typ := jsonb_typeof(v);
    CASE k
      WHEN 'name' THEN
        IF typ <> 'string' OR btrim(v #>> '{}') = '' THEN RETURN 'invalid:name'; END IF;
        n.name := v #>> '{}';
      WHEN 'description' THEN
        IF typ NOT IN ('string','null') THEN RETURN 'invalid:description'; END IF;
        n.description := coalesce(v #>> '{}', '');
      WHEN 'repo' THEN
        IF typ NOT IN ('string','null') THEN RETURN 'invalid:repo'; END IF;
        n.repo := v #>> '{}';
      WHEN 'status' THEN
        IF typ <> 'string' OR (v #>> '{}') NOT IN ('active','paused','done') THEN
          RETURN 'invalid:status';
        END IF;
        n.status := v #>> '{}';
      ELSE
        RETURN 'invalid:' || k;
    END CASE;
  END LOOP;

  IF n.name IS DISTINCT FROM o.name THEN
    lines := lines || ('name: ' || o.name || ' -> ' || n.name); END IF;
  IF n.repo IS DISTINCT FROM o.repo THEN
    lines := lines || ('repo: ' || coalesce(o.repo, 'null') || ' -> ' || coalesce(n.repo, 'null')); END IF;
  IF n.status IS DISTINCT FROM o.status THEN
    lines := lines || ('status: ' || o.status || ' -> ' || n.status); END IF;
  -- The description goes last: its old text may span several lines.
  IF n.description IS DISTINCT FROM o.description THEN
    lines := lines || ('description: changed' || E'\n' || o.description); END IF;

  IF cardinality(lines) = 0 THEN
    RETURN 'ok';
  END IF;

  UPDATE agent_projects
     SET name = n.name, description = n.description, repo = n.repo, status = n.status,
         updated_at = now()
   WHERE key = p_key;
  INSERT INTO agent_project_events (project, actor, kind, detail)
  VALUES (p_key, p_actor, 'edited', array_to_string(lines, E'\n'));
  RETURN 'ok';
END $$;

-- table: resource_requests
CREATE TABLE resource_requests (
    id bigint NOT NULL,
    resource text NOT NULL,
    agent text NOT NULL,
    holder text NOT NULL,
    why text,
    task_id bigint,
    base_priority integer DEFAULT 0 NOT NULL,
    live boolean DEFAULT false NOT NULL,
    status text DEFAULT 'waiting'::text NOT NULL,
    token uuid DEFAULT gen_random_uuid() NOT NULL,
    host text,
    pid integer,
    ttl_s integer DEFAULT 900 NOT NULL,
    requested_at timestamp with time zone DEFAULT now() NOT NULL,
    granted_at timestamp with time zone,
    renewed_at timestamp with time zone DEFAULT now() NOT NULL,
    ended_at timestamp with time zone,
    end_reason text,
    yield_requested_at timestamp with time zone,
    CONSTRAINT resource_requests_status_check CHECK ((status = ANY (ARRAY['waiting'::text, 'granted'::text, 'released'::text, 'expired'::text, 'cancelled'::text, 'taken'::text]))),
    CONSTRAINT resource_requests_ttl_s_check CHECK (((ttl_s >= 30) AND (ttl_s <= 86400)))
);

-- function: res_effective_priority(resource_requests)
CREATE FUNCTION res_effective_priority(r resource_requests) RETURNS integer
    LANGUAGE sql STABLE
    SET search_path FROM CURRENT
    AS $$
  SELECT r.base_priority
         + least(5, floor(extract(epoch FROM now() - r.requested_at) / 900))::int
         + CASE WHEN r.live THEN 10 ELSE 0 END
$$;

-- function: res_end(bigint, text, text)
CREATE FUNCTION res_end(p_id bigint, p_reason text, p_actor text) RETURNS text
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  q resource_requests;
BEGIN
  UPDATE resource_requests
     SET status = CASE WHEN status = 'granted' THEN 'released' ELSE 'cancelled' END,
         ended_at = now(), end_reason = p_reason
   WHERE id = p_id AND status IN ('waiting', 'granted')
  RETURNING * INTO q;
  IF NOT FOUND THEN
    RETURN (SELECT status FROM resource_requests WHERE id = p_id);
  END IF;
  INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
  VALUES (q.resource, q.id, q.agent, p_actor,
          CASE WHEN q.status = 'released' THEN 'release' ELSE 'cancel' END,
          jsonb_build_object('holder', q.holder, 'reason', p_reason, 'task_id', q.task_id));
  RETURN q.status;
END $$;

-- function: res_expire_lapsed(text)
CREATE FUNCTION res_expire_lapsed(p_resource text) RETURNS integer
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  n int;
BEGIN
  WITH x AS (
    UPDATE resource_requests
       SET status = 'expired', ended_at = now(),
           end_reason = CASE WHEN status = 'granted' THEN 'ttl' ELSE 'waiter lapsed' END
     WHERE resource = p_resource
       AND ((status = 'granted' AND renewed_at + ttl_s * interval '1 second' < now())
         OR (status = 'waiting' AND task_id IS NULL AND renewed_at < now() - interval '120 seconds'))
    RETURNING id, resource, agent, holder, end_reason, renewed_at
  ), l AS (
    INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
    SELECT resource, id, agent, 'system', 'expire',
           jsonb_build_object('holder', holder, 'reason', end_reason, 'renewed_at', renewed_at)
      FROM x
  )
  SELECT count(*) INTO n FROM x;
  RETURN n;
END $$;

-- function: res_grant_next(text)
CREATE FUNCTION res_grant_next(p_resource text) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  s record;
BEGIN
  PERFORM 1 FROM resources WHERE key = p_resource FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'res_grant_next: unknown resource %', p_resource;
  END IF;
  SELECT * INTO s FROM res_settle(p_resource);
  RETURN s.granted;
END $$;

-- function: res_reap()
CREATE FUNCTION res_reap() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  k text;
  s record;
  n int := 0;
BEGIN
  FOR k IN SELECT DISTINCT resource FROM resource_requests WHERE status IN ('waiting', 'granted') ORDER BY 1
  LOOP
    PERFORM 1 FROM resources WHERE key = k FOR UPDATE;
    SELECT * INTO s FROM res_settle(k);
    n := n + s.changes;
  END LOOP;
  RETURN n;
END $$;

-- function: res_release(bigint, uuid, text)
CREATE FUNCTION res_release(p_id bigint, p_token uuid, p_reason text DEFAULT 'released'::text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  q resource_requests;
  v text;
BEGIN
  SELECT * INTO q FROM resource_requests WHERE id = p_id;
  IF NOT FOUND OR q.token IS DISTINCT FROM p_token THEN
    RAISE EXCEPTION 'res_release: wrong token for request %', p_id;
  END IF;
  PERFORM 1 FROM resources WHERE key = q.resource FOR UPDATE;
  v := res_end(p_id, coalesce(p_reason, 'released'), q.holder);
  PERFORM res_settle(q.resource);
  RETURN v;
END $$;

-- function: res_release_task(bigint, text)
CREATE FUNCTION res_release_task(p_task_id bigint, p_reason text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  q resource_requests;
  n int := 0;
BEGIN
  -- Fixed key order, so two callers never lock the same resources in opposite order.
  FOR q IN SELECT * FROM resource_requests
            WHERE task_id = p_task_id AND status IN ('waiting', 'granted')
            ORDER BY resource, id
  LOOP
    PERFORM 1 FROM resources WHERE key = q.resource FOR UPDATE;
    IF (SELECT status FROM resource_requests WHERE id = q.id) IN ('waiting', 'granted') THEN
      PERFORM res_end(q.id, coalesce(p_reason, 'task ended'), 'system');
      n := n + 1;
    END IF;
    PERFORM res_settle(q.resource);
  END LOOP;
  RETURN n;
END $$;

-- function: res_renew(bigint, uuid)
CREATE FUNCTION res_renew(p_id bigint, p_token uuid) RETURNS TABLE(status text, yield_requested boolean, queue_position integer)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  q  resource_requests;
  s  record;
BEGIN
  SELECT * INTO q FROM resource_requests WHERE id = p_id;
  IF NOT FOUND OR q.token IS DISTINCT FROM p_token THEN
    RAISE EXCEPTION 'res_renew: wrong token for request %', p_id;
  END IF;
  PERFORM 1 FROM resources WHERE key = q.resource FOR UPDATE;
  -- A lease that had already lapsed is not revived by a late renew.
  IF res_expire_lapsed(q.resource) > 0 THEN
    SELECT * INTO s FROM res_settle(q.resource);
  END IF;
  UPDATE resource_requests SET renewed_at = now()
   WHERE id = p_id AND status IN ('waiting', 'granted');
  SELECT * INTO q FROM resource_requests WHERE id = p_id;
  RETURN QUERY SELECT q.status, (q.status = 'granted' AND q.yield_requested_at IS NOT NULL),
                      (SELECT w.position FROM resource_queue w WHERE w.id = p_id);
END $$;

-- function: res_request(text, text, text, text, bigint, integer, boolean, integer, text, integer)
CREATE FUNCTION res_request(p_resource text, p_agent text, p_holder text, p_why text DEFAULT NULL::text, p_task_id bigint DEFAULT NULL::bigint, p_priority integer DEFAULT NULL::integer, p_live boolean DEFAULT false, p_ttl_s integer DEFAULT 900, p_host text DEFAULT NULL::text, p_pid integer DEFAULT NULL::integer) RETURNS TABLE(id bigint, token uuid, status text, queue_position integer, holder_agent text, holder text, holder_why text, held_s integer, yield_requested boolean)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  r        resources;
  v_id     bigint;
  v_base   int;
BEGIN
  SELECT * INTO r FROM resources WHERE key = p_resource FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'res_request: unknown resource %', p_resource;
  END IF;
  IF NOT r.enabled THEN
    RAISE EXCEPTION 'res_request: resource % is disabled', p_resource;
  END IF;
  PERFORM res_expire_lapsed(p_resource);

  -- Idempotent: the same holder, or the same task, already has a live row.
  SELECT q.id INTO v_id
    FROM resource_requests q
   WHERE q.resource = p_resource AND q.status IN ('waiting', 'granted')
     AND ((q.agent = p_agent AND q.holder = p_holder) OR (p_task_id IS NOT NULL AND q.task_id = p_task_id))
   ORDER BY q.id LIMIT 1;
  IF FOUND THEN
    UPDATE resource_requests q
       SET renewed_at = now(), why = coalesce(p_why, q.why), pid = coalesce(p_pid, q.pid),
           host = coalesce(p_host, q.host), ttl_s = p_ttl_s, live = q.live OR p_live,
           base_priority = coalesce(p_priority, q.base_priority)
     WHERE q.id = v_id;
  ELSE
    v_base := coalesce(p_priority,
                       (SELECT t.priority FROM agent_tasks t WHERE t.id = p_task_id), 0);
    INSERT INTO resource_requests (resource, agent, holder, why, task_id, base_priority, live, ttl_s, host, pid)
    VALUES (p_resource, p_agent, p_holder, p_why, p_task_id, v_base, p_live, p_ttl_s, p_host, p_pid)
    RETURNING resource_requests.id INTO v_id;
    INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
    VALUES (p_resource, v_id, p_agent, p_holder, 'request',
            jsonb_build_object('why', p_why, 'task_id', p_task_id, 'base_priority', v_base, 'live', p_live));
  END IF;

  PERFORM res_settle(p_resource);
  RETURN QUERY SELECT * FROM res_view(v_id);
END $$;

-- function: res_settle(text)
CREATE FUNCTION res_settle(p_resource text, OUT granted bigint, OUT changes integer) RETURNS record
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  h        resource_requests;
  w        resource_requests;
  v_max    int;
  v_best   int;
  v_n      int;
  v_floor  int;
  v_why    text;
BEGIN
  changes := res_expire_lapsed(p_resource);

  -- Waiters whose task ended have nothing left to wait for.
  WITH x AS (
    UPDATE resource_requests r
       SET status = 'cancelled', ended_at = now(), end_reason = 'task ended'
      FROM agent_tasks t
     WHERE r.resource = p_resource AND r.status = 'waiting' AND t.id = r.task_id
       AND t.status IN ('done', 'cancelled', 'failed')
    RETURNING r.id, r.resource, r.agent, r.holder, r.task_id
  ), l AS (
    INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
    SELECT resource, id, agent, 'system', 'cancel',
           jsonb_build_object('holder', holder, 'reason', 'task ended', 'task_id', task_id)
      FROM x
  )
  SELECT count(*) INTO v_n FROM x;
  changes := changes + v_n;

  -- Best eligible waiter: a task waiter whose agent has no recent heartbeat is skipped (host asleep).
  SELECT w2.* INTO w
    FROM resource_requests w2
   WHERE w2.resource = p_resource AND w2.status = 'waiting'
     AND (w2.task_id IS NULL
          OR EXISTS (SELECT 1 FROM agent_heartbeats b
                      WHERE b.agent = w2.agent AND b.at > now() - interval '10 minutes'))
   ORDER BY res_effective_priority(w2) DESC, w2.requested_at, w2.id
   LIMIT 1;

  SELECT * INTO h FROM resource_requests WHERE resource = p_resource AND status = 'granted';
  IF FOUND THEN
    IF h.yield_requested_at IS NULL THEN
      SELECT max_hold_s INTO v_max FROM resources WHERE key = p_resource;
      v_why := NULL;
      IF h.granted_at + v_max * interval '1 second' < now() THEN
        v_why := 'max_hold_s exceeded';
      ELSIF w.id IS NOT NULL THEN
        v_best := res_effective_priority(w);
        v_floor := h.base_priority + (CASE WHEN h.live THEN 10 ELSE 0 END) + 5;
        IF v_best >= v_floor THEN
          v_why := 'waiter outranks holder';
        END IF;
      END IF;
      IF v_why IS NOT NULL THEN
        UPDATE resource_requests SET yield_requested_at = now() WHERE id = h.id;
        INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
        VALUES (p_resource, h.id, h.agent, 'system', 'yield',
                jsonb_build_object('holder', h.holder, 'reason', v_why,
                                   'waiter_request', w.id, 'waiter_priority', v_best));
        changes := changes + 1;
      END IF;
    END IF;
    RETURN;
  END IF;

  IF w.id IS NULL THEN
    RETURN;
  END IF;
  v_best := res_effective_priority(w);
  UPDATE resource_requests SET status = 'granted', granted_at = now(), renewed_at = now()
   WHERE id = w.id;
  INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
  VALUES (p_resource, w.id, w.agent, 'system', 'grant',
          jsonb_build_object('holder', w.holder, 'effective_priority', v_best, 'task_id', w.task_id));
  PERFORM pg_notify('resource_granted', w.agent || ':' || w.id);
  PERFORM pg_notify('resource_granted_' || w.agent, w.id::text);
  granted := w.id;
  changes := changes + 1;
END $$;

-- function: res_take(text, text, text, text, text, bigint, integer, text, integer)
CREATE FUNCTION res_take(p_resource text, p_agent text, p_holder text, p_actor text, p_why text DEFAULT NULL::text, p_task_id bigint DEFAULT NULL::bigint, p_ttl_s integer DEFAULT 900, p_host text DEFAULT NULL::text, p_pid integer DEFAULT NULL::integer) RETURNS TABLE(id bigint, token uuid, status text, queue_position integer, holder_agent text, holder text, holder_why text, held_s integer, yield_requested boolean)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
#variable_conflict use_column
DECLARE
  r      resources;
  old    resource_requests;
  v_id   bigint;
  v_old  jsonb := NULL;
BEGIN
  SELECT * INTO r FROM resources WHERE key = p_resource FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'res_take: unknown resource %', p_resource;
  END IF;
  IF NOT r.enabled THEN
    RAISE EXCEPTION 'res_take: resource % is disabled', p_resource;
  END IF;
  PERFORM res_expire_lapsed(p_resource);

  SELECT q.id INTO v_id
    FROM resource_requests q
   WHERE q.resource = p_resource AND q.status IN ('waiting', 'granted')
     AND ((q.agent = p_agent AND q.holder = p_holder) OR (p_task_id IS NOT NULL AND q.task_id = p_task_id))
   ORDER BY q.id LIMIT 1;

  SELECT * INTO old FROM resource_requests
   WHERE resource = p_resource AND status = 'granted' AND id IS DISTINCT FROM v_id;
  IF FOUND THEN
    UPDATE resource_requests
       SET status = 'taken', ended_at = now(),
           end_reason = 'taken by ' || p_agent || '/' || p_holder || ' (actor ' || p_actor || ')'
     WHERE id = old.id;
    v_old := jsonb_build_object('request_id', old.id, 'agent', old.agent, 'holder', old.holder,
                                'task_id', old.task_id);
  END IF;

  IF v_id IS NULL THEN
    INSERT INTO resource_requests (resource, agent, holder, why, task_id, base_priority, ttl_s, host, pid,
                                   status, granted_at)
    VALUES (p_resource, p_agent, p_holder, p_why, p_task_id,
            coalesce((SELECT t.priority FROM agent_tasks t WHERE t.id = p_task_id), 0),
            p_ttl_s, p_host, p_pid, 'granted', now())
    RETURNING resource_requests.id INTO v_id;
  ELSE
    UPDATE resource_requests q
       SET status = 'granted', granted_at = coalesce(
             CASE WHEN q.status = 'granted' THEN q.granted_at END, now()),
           renewed_at = now(), why = coalesce(p_why, q.why), ttl_s = p_ttl_s,
           host = coalesce(p_host, q.host), pid = coalesce(p_pid, q.pid)
     WHERE q.id = v_id;
  END IF;

  INSERT INTO resource_events (resource, request_id, agent, actor, event, detail)
  VALUES (p_resource, v_id, p_agent, p_actor, 'take',
          jsonb_build_object('holder', p_holder, 'why', p_why, 'task_id', p_task_id, 'from', v_old));
  PERFORM pg_notify('resource_granted', p_agent || ':' || v_id);
  PERFORM pg_notify('resource_granted_' || p_agent, v_id::text);
  RETURN QUERY SELECT * FROM res_view(v_id);
END $$;

-- function: res_view(bigint)
CREATE FUNCTION res_view(p_id bigint) RETURNS TABLE(id bigint, token uuid, status text, queue_position integer, holder_agent text, holder text, holder_why text, held_s integer, yield_requested boolean)
    LANGUAGE sql STABLE
    SET search_path FROM CURRENT
    AS $$
  SELECT r.id, r.token, r.status,
         (SELECT q.position FROM resource_queue q WHERE q.id = r.id),
         g.agent, g.holder, g.why,
         (extract(epoch FROM now() - g.granted_at))::int,
         r.yield_requested_at IS NOT NULL
    FROM resource_requests r
    LEFT JOIN resource_requests g ON g.resource = r.resource AND g.status = 'granted' AND g.id <> r.id
   WHERE r.id = p_id
$$;

-- function: schedule_sync(text, text, jsonb, text)
CREATE FUNCTION schedule_sync(p_host text, p_source text, p_jobs jsonb, p_error text DEFAULT NULL::text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  j jsonb;
  n integer := 0;
BEGIN
  IF coalesce(p_host, '') = '' THEN
    RAISE EXCEPTION 'schedule_sync: host must be non-empty';
  END IF;
  IF p_source IS NULL OR p_source NOT IN ('hermes', 'systemd', 'systemd-user', 'launchd') THEN
    RAISE EXCEPTION 'schedule_sync: unknown source %', p_source;
  END IF;

  IF p_jobs IS NULL THEN
    INSERT INTO agent_schedule_hosts (host, source, checked_at, ok, error)
    VALUES (p_host, p_source, now(), false, coalesce(p_error, 'no answer'))
    ON CONFLICT (host, source) DO UPDATE
      SET checked_at = now(), ok = false, error = EXCLUDED.error;
    RETURN 0;
  END IF;
  IF jsonb_typeof(p_jobs) <> 'array' THEN
    RAISE EXCEPTION 'schedule_sync: jobs must be a JSON array or NULL';
  END IF;

  FOR j IN SELECT value FROM jsonb_array_elements(p_jobs) LOOP
    IF jsonb_typeof(j) <> 'object' OR coalesce(j ->> 'job_key', '') = '' OR coalesce(j ->> 'name', '') = '' THEN
      RAISE EXCEPTION 'schedule_sync: every job needs job_key and name';
    END IF;
    INSERT INTO agent_schedules AS s
      (host, source, scope, job_key, name, schedule, kind, one_shot, enabled, state,
       next_run_at, last_run_at, last_status, last_error, failure_streak,
       prompt, script, skills, deliver, timezone, task_ids, detail)
    VALUES
      (p_host, p_source, coalesce(j ->> 'scope', ''), j ->> 'job_key', j ->> 'name', j ->> 'schedule',
       j ->> 'kind', coalesce((j ->> 'one_shot')::boolean, false), (j ->> 'enabled')::boolean, j ->> 'state',
       (j ->> 'next_run_at')::timestamptz, (j ->> 'last_run_at')::timestamptz, j ->> 'last_status',
       j ->> 'last_error', (j ->> 'failure_streak')::integer,
       j ->> 'prompt', j ->> 'script',
       CASE WHEN jsonb_typeof(j -> 'skills') = 'array'
            THEN ARRAY(SELECT jsonb_array_elements_text(j -> 'skills')) ELSE '{}' END,
       j ->> 'deliver', j ->> 'timezone',
       CASE WHEN jsonb_typeof(j -> 'task_ids') = 'array'
            THEN ARRAY(SELECT x::bigint FROM jsonb_array_elements_text(j -> 'task_ids') x) ELSE '{}' END,
       CASE WHEN jsonb_typeof(j -> 'detail') = 'object' THEN j -> 'detail' ELSE '{}' END)
    ON CONFLICT (host, source, scope, job_key) DO UPDATE SET
      name = EXCLUDED.name, schedule = EXCLUDED.schedule, kind = EXCLUDED.kind, one_shot = EXCLUDED.one_shot,
      enabled = EXCLUDED.enabled, state = EXCLUDED.state, next_run_at = EXCLUDED.next_run_at,
      last_run_at = EXCLUDED.last_run_at, last_status = EXCLUDED.last_status, last_error = EXCLUDED.last_error,
      failure_streak = EXCLUDED.failure_streak, prompt = EXCLUDED.prompt, script = EXCLUDED.script,
      skills = EXCLUDED.skills, deliver = EXCLUDED.deliver, timezone = EXCLUDED.timezone,
      task_ids = EXCLUDED.task_ids, detail = EXCLUDED.detail,
      seen_at = now(), removed_at = NULL,
      changed_at = CASE
        WHEN (s.name, s.schedule, s.kind, s.one_shot, s.enabled, s.prompt, s.script, s.skills, s.deliver,
              s.timezone, s.task_ids)
             IS DISTINCT FROM
             (EXCLUDED.name, EXCLUDED.schedule, EXCLUDED.kind, EXCLUDED.one_shot, EXCLUDED.enabled,
              EXCLUDED.prompt, EXCLUDED.script, EXCLUDED.skills, EXCLUDED.deliver, EXCLUDED.timezone,
              EXCLUDED.task_ids)
          OR s.removed_at IS NOT NULL
        THEN now() ELSE s.changed_at END;
    n := n + 1;
  END LOOP;

  UPDATE agent_schedules s
     SET removed_at = now(), changed_at = now()
   WHERE s.host = p_host AND s.source = p_source AND s.removed_at IS NULL
     AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p_jobs) x
                      WHERE coalesce(x ->> 'scope', '') = s.scope AND x ->> 'job_key' = s.job_key);

  INSERT INTO agent_schedule_hosts (host, source, checked_at, ok_at, ok, error, jobs)
  VALUES (p_host, p_source, now(), now(), true, NULL, n)
  ON CONFLICT (host, source) DO UPDATE
    SET checked_at = now(), ok_at = now(), ok = true, error = NULL, jobs = EXCLUDED.jobs;
  RETURN n;
END $$;

-- function: task_attach(text, bigint, text, text, text, text, bigint, text, text, boolean)
CREATE FUNCTION task_attach(p_actor text, p_task_id bigint, p_kind text, p_title text, p_name text DEFAULT NULL::text, p_media_type text DEFAULT NULL::text, p_size bigint DEFAULT NULL::bigint, p_sha256 text DEFAULT NULL::text, p_ref text DEFAULT NULL::text, p_review boolean DEFAULT true) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_id bigint;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM agent_tasks WHERE id = p_task_id) THEN
    RAISE EXCEPTION 'invalid:task' USING ERRCODE = 'check_violation';
  END IF;
  IF p_kind IS NULL OR p_kind NOT IN ('file', 'wiki', 'url') THEN
    RAISE EXCEPTION 'invalid:kind' USING ERRCODE = 'check_violation';
  END IF;
  INSERT INTO agent_task_attachments
         (task_id, kind, title, name, media_type, size_bytes, sha256, ref, review, added_by)
  VALUES (p_task_id, p_kind, p_title, p_name, p_media_type, p_size, p_sha256, p_ref,
          coalesce(p_review, true), p_actor)
  RETURNING id INTO v_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_task_id, p_actor, 'attached', left('A' || v_id || ' ' || p_kind || ': ' || p_title, 200));
  RETURN v_id;
END $$;

-- function: task_attach_prune(text, integer)
CREATE FUNCTION task_attach_prune(p_actor text, p_days integer DEFAULT 180) RETURNS TABLE(id bigint, sha256 text)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF p_days IS NULL OR p_days < 180 THEN
    RAISE EXCEPTION 'invalid:days (minimum 180)' USING ERRCODE = 'check_violation';
  END IF;
  RETURN QUERY
  WITH due AS (
    SELECT a.id AS aid
      FROM agent_task_attachments a
      JOIN agent_tasks t ON t.id = a.task_id
     WHERE a.kind = 'file' AND a.removed_at IS NULL
       AND t.status IN ('done', 'cancelled')
       AND coalesce((SELECT max(e.at) FROM agent_task_events e
                      WHERE e.task_id = t.id AND e.kind IN ('done', 'cancelled')),
                    t.updated_at) < now() - make_interval(days => p_days)
     ORDER BY a.id
       FOR UPDATE OF a
  ), upd AS (
    UPDATE agent_task_attachments a SET removed_at = now()
      FROM due WHERE a.id = due.aid
    RETURNING a.id AS rid, a.task_id, a.title, a.sha256 AS rsha
  ), ev AS (
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    SELECT u.task_id, p_actor, 'attachment_removed', left('A' || u.rid || ' ' || u.title, 200) FROM upd u
    RETURNING 1
  )
  SELECT u.rid, u.rsha FROM upd u ORDER BY u.rid;
END $$;

-- function: task_attach_remove(bigint, text)
CREATE FUNCTION task_attach_remove(p_id bigint, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  a agent_task_attachments;
BEGIN
  SELECT * INTO a FROM agent_task_attachments WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'not_found' USING ERRCODE = 'no_data_found';
  END IF;
  IF a.removed_at IS NOT NULL THEN
    RETURN 'already_removed';
  END IF;
  UPDATE agent_task_attachments SET removed_at = now() WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (a.task_id, p_actor, 'attachment_removed', left('A' || a.id || ' ' || a.title, 200));
  RETURN 'removed';
END $$;

-- function: task_attach_reviewed(bigint, text)
CREATE FUNCTION task_attach_reviewed(p_id bigint, p_actor text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  a agent_task_attachments;
BEGIN
  SELECT * INTO a FROM agent_task_attachments WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'not_found' USING ERRCODE = 'no_data_found';
  END IF;
  IF a.removed_at IS NOT NULL THEN
    RETURN 'removed';
  END IF;
  IF NOT a.review THEN
    RETURN 'already_reviewed';
  END IF;
  UPDATE agent_task_attachments SET review = false, reviewed_at = now() WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (a.task_id, p_actor, 'attachment_reviewed', left('A' || a.id || ' ' || a.title, 200));
  RETURN 'reviewed';
END $$;

-- function: task_cancel(bigint, text)
CREATE FUNCTION task_cancel(p_id bigint, p_actor text) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
BEGIN
  UPDATE agent_tasks
     SET status = 'cancelled', hold_reason = NULL, lease_until = NULL, updated_at = now()
   WHERE id = p_id AND status IN ('queued','claimed','running','hold','blocked','failed');
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind)
  VALUES (p_id, p_actor, 'cancelled');
  RETURN true;
END $$;

-- table: agent_tasks
CREATE TABLE agent_tasks (
    id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    assignee text NOT NULL,
    title text NOT NULL,
    brief text NOT NULL,
    workdir text,
    github_ref text,
    status text DEFAULT 'queued'::text NOT NULL,
    priority integer DEFAULT 0 NOT NULL,
    attempt integer DEFAULT 0 NOT NULL,
    max_attempts integer DEFAULT 2 NOT NULL,
    lease_s integer DEFAULT 600 NOT NULL,
    lease_until timestamp with time zone,
    heartbeat_at timestamp with time zone,
    claimed_by text,
    progress jsonb DEFAULT '{}'::jsonb NOT NULL,
    result text,
    result_url text,
    error text,
    project text,
    phase text,
    kind text DEFAULT 'task'::text NOT NULL,
    labels text[] DEFAULT '{}'::text[] NOT NULL,
    size text,
    parent_id bigint,
    hold_reason text,
    started_at timestamp with time zone,
    worker text,
    cost_usd numeric(10,2),
    start_after timestamp with time zone,
    due_at timestamp with time zone,
    CONSTRAINT agent_tasks_cost_usd_check CHECK (((cost_usd IS NULL) OR (cost_usd >= (0)::numeric))),
    CONSTRAINT agent_tasks_hold_reason_check CHECK (((hold_reason IS NULL) OR (hold_reason = ANY (ARRAY['deps'::text, 'manual'::text, 'scheduled'::text])))),
    CONSTRAINT agent_tasks_kind_check CHECK ((kind = ANY (ARRAY['task'::text, 'epic'::text, 'admin'::text, 'gate'::text]))),
    CONSTRAINT agent_tasks_status_check CHECK ((status = ANY (ARRAY['queued'::text, 'claimed'::text, 'running'::text, 'done'::text, 'blocked'::text, 'failed'::text, 'cancelled'::text, 'hold'::text])))
);

-- comment: COLUMN agent_tasks.started_at
COMMENT ON COLUMN agent_tasks.started_at IS 'Set by task_work_start: work began on a task no dispatcher runs.';

-- comment: COLUMN agent_tasks.worker
COMMENT ON COLUMN agent_tasks.worker IS 'Lane that did the work: a label of entity_workers (the labels the agent-task CLI accepts). NULL = not recorded.';

-- comment: COLUMN agent_tasks.cost_usd
COMMENT ON COLUMN agent_tasks.cost_usd IS 'Model cost of the task in USD. With a subscription this is the value used, not money billed.';

-- function: task_claim(text, text)
CREATE FUNCTION task_claim(p_agent text, p_claimer text) RETURNS agent_tasks
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t agent_tasks;
BEGIN
  IF coalesce(p_claimer, '') = '' THEN
    RAISE EXCEPTION 'task_claim: claimer must be non-empty (a NULL claimer could never be reaped)';
  END IF;
  UPDATE agent_tasks
     SET status = 'claimed', attempt = attempt + 1, claimed_by = p_claimer,
         lease_until = now() + make_interval(secs => lease_s),
         started_at = coalesce(started_at, now()),
         updated_at = now()
   WHERE id = (SELECT id FROM agent_tasks
                WHERE assignee = p_agent AND status = 'queued' AND kind = 'task'
                ORDER BY priority DESC, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1)
  RETURNING * INTO t;
  IF FOUND THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (t.id, p_claimer, 'claimed', 'attempt ' || t.attempt);
  END IF;
  RETURN t;
END $$;

-- function: task_close(bigint, text, text, text)
CREATE FUNCTION task_close(p_id bigint, p_actor text, p_result text DEFAULT NULL::text, p_result_url text DEFAULT NULL::text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  UPDATE agent_tasks
     SET status = 'done', hold_reason = NULL,
         result = coalesce(p_result, result), result_url = coalesce(p_result_url, result_url),
         lease_until = NULL, updated_at = now()
   WHERE id = p_id
     AND (status IN ('queued','hold','blocked','failed')
          OR (status = 'running' AND lease_until IS NULL AND claimed_by = p_actor));
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'done', p_result);
  PERFORM pg_notify('agent_task_events', p_id::text);
  RETURN true;
END $$;

-- function: task_cost(bigint, text, numeric, text)
CREATE FUNCTION task_cost(p_id bigint, p_actor text, p_cost numeric, p_worker text DEFAULT NULL::text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  UPDATE agent_tasks
     SET cost_usd = coalesce(p_cost, cost_usd), worker = coalesce(p_worker, worker)
   WHERE id = p_id;
  RETURN FOUND;
END $$;

-- function: task_crashed(bigint, text, text)
CREATE FUNCTION task_crashed(p_id bigint, p_claimer text, p_reason text) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t agent_tasks;
  v_reason text := coalesce(p_reason, 'unknown reason');
  v_note text;
BEGIN
  SELECT * INTO t FROM agent_tasks
   WHERE id = p_id AND claimed_by = p_claimer AND status IN ('claimed','running')
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  IF t.attempt < t.max_attempts THEN
    v_note := 'previous attempt crashed: ' || v_reason;
    UPDATE agent_tasks
       SET status = 'queued', claimed_by = NULL, lease_until = NULL, started_at = NULL,
           heartbeat_at = NULL, progress = '{}'::jsonb, updated_at = now()
     WHERE id = p_id;
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_claimer, 'requeued', v_note);
    PERFORM pg_notify('agent_tasks_' || t.assignee, p_id::text);
  ELSE
    PERFORM task_finish(p_id, p_claimer, 'failed', NULL, NULL, v_reason);
  END IF;
  RETURN true;
END $$;

-- function: task_dep_add(bigint, text, bigint)
CREATE FUNCTION task_dep_add(p_id bigint, p_actor text, p_depends_on bigint) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t agent_tasks;
  v_dep_status text;
  v_hold boolean := false;
BEGIN
  IF p_id = p_depends_on THEN
    RETURN 'self';
  END IF;
  -- Serialise edge additions so two concurrent calls cannot close a loop
  -- that neither of them sees on its own.
  PERFORM pg_advisory_xact_lock(hashtext('agent_task_deps'));
  SELECT * INTO t FROM agent_tasks WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  SELECT status INTO v_dep_status FROM agent_tasks WHERE id = p_depends_on;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF t.status IN ('claimed','running') THEN
    RETURN 'locked';
  END IF;
  IF EXISTS (SELECT 1 FROM agent_task_deps WHERE task_id = p_id AND depends_on = p_depends_on) THEN
    RETURN 'exists';
  END IF;
  -- A loop forms when p_id is already reachable from p_depends_on.
  IF EXISTS (
    WITH RECURSIVE reach(id) AS (
      SELECT depends_on FROM agent_task_deps WHERE task_id = p_depends_on
      UNION
      SELECT d.depends_on FROM agent_task_deps d JOIN reach r ON d.task_id = r.id
    )
    SELECT 1 FROM reach WHERE id = p_id
  ) THEN
    RETURN 'cycle';
  END IF;

  INSERT INTO agent_task_deps (task_id, depends_on) VALUES (p_id, p_depends_on);
  IF v_dep_status <> 'done' AND t.started_at IS NULL
     AND (t.status = 'queued' OR (t.status = 'hold' AND t.hold_reason = 'scheduled')) THEN
    v_hold := true;
    UPDATE agent_tasks SET status = 'hold', hold_reason = 'deps', updated_at = now() WHERE id = p_id;
  ELSE
    UPDATE agent_tasks SET updated_at = now() WHERE id = p_id;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'dep_added',
          '#' || p_depends_on || CASE WHEN v_hold THEN '; hold (deps)' ELSE '' END);
  RETURN 'ok';
END $$;

-- function: task_dep_remove(bigint, text, bigint)
CREATE FUNCTION task_dep_remove(p_id bigint, p_actor text, p_depends_on bigint) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t agent_tasks;
  v_release boolean := false;
  v_wait boolean := false;
BEGIN
  SELECT * INTO t FROM agent_tasks WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  DELETE FROM agent_task_deps WHERE task_id = p_id AND depends_on = p_depends_on;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  IF t.status = 'hold' AND t.hold_reason = 'deps'
     AND NOT EXISTS (SELECT 1 FROM agent_task_deps d JOIN agent_tasks dt ON dt.id = d.depends_on
                      WHERE d.task_id = p_id AND dt.status <> 'done') THEN
    IF t.start_after > now() THEN
      v_wait := true;
      UPDATE agent_tasks SET hold_reason = 'scheduled', updated_at = now() WHERE id = p_id;
    ELSE
      v_release := true;
      UPDATE agent_tasks SET status = 'queued', hold_reason = NULL, updated_at = now() WHERE id = p_id;
    END IF;
  ELSE
    UPDATE agent_tasks SET updated_at = now() WHERE id = p_id;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'dep_removed',
          '#' || p_depends_on || CASE WHEN v_release THEN '; queued'
                                      WHEN v_wait THEN '; waits for planned start ' || task_time_text(t.start_after)
                                      ELSE '' END);
  IF v_release THEN
    PERFORM pg_notify('agent_tasks_' || t.assignee, p_id::text);
  END IF;
  RETURN true;
END $$;

-- function: task_edit(bigint, text, jsonb, timestamp with time zone)
CREATE FUNCTION task_edit(p_id bigint, p_actor text, p_changes jsonb, p_expected_updated_at timestamp with time zone DEFAULT NULL::timestamp with time zone) RETURNS text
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

-- function: task_enqueue(text, text, text, text, text, text, integer, integer)
CREATE FUNCTION task_enqueue(p_created_by text, p_assignee text, p_title text, p_brief text, p_workdir text DEFAULT NULL::text, p_github_ref text DEFAULT NULL::text, p_priority integer DEFAULT 0, p_max_attempts integer DEFAULT 2) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_id bigint;
BEGIN
  INSERT INTO agent_tasks
    (created_by, assignee, title, brief, workdir, github_ref, priority, max_attempts, updated_at)
  VALUES
    (p_created_by, p_assignee, p_title, p_brief, p_workdir, p_github_ref,
     coalesce(p_priority, 0), coalesce(p_max_attempts, 2), now())
  RETURNING id INTO v_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (v_id, p_created_by, 'created', p_title);
  PERFORM pg_notify('agent_tasks_' || p_assignee, v_id::text);
  RETURN v_id;
END $$;

-- function: task_finish(bigint, text, text, text, text, text)
CREATE FUNCTION task_finish(p_id bigint, p_actor text, p_status text, p_result text DEFAULT NULL::text, p_result_url text DEFAULT NULL::text, p_error text DEFAULT NULL::text) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF p_status IS NULL OR p_status NOT IN ('done','blocked','failed') THEN
    RAISE EXCEPTION 'invalid finish status: %', p_status;
  END IF;
  UPDATE agent_tasks
     SET status = p_status, result = p_result, result_url = p_result_url,
         error = p_error, lease_until = NULL, updated_at = now()
   WHERE id = p_id AND status IN ('claimed','running');
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, p_status, coalesce(p_result, p_error));
  PERFORM pg_notify('agent_task_events', p_id::text);
  RETURN true;
END $$;

-- function: task_heartbeat(bigint, text, jsonb)
CREATE FUNCTION task_heartbeat(p_id bigint, p_claimer text, p_progress jsonb) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_old_state text;
  v_new_state text;
BEGIN
  SELECT progress->>'state' INTO v_old_state FROM agent_tasks
   WHERE id = p_id AND claimed_by = p_claimer AND status IN ('claimed','running')
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE agent_tasks
     SET heartbeat_at = now(), progress = coalesce(p_progress, progress),
         lease_until = now() + make_interval(secs => lease_s), updated_at = now()
   WHERE id = p_id
  RETURNING progress->>'state' INTO v_new_state;
  IF v_new_state IS DISTINCT FROM v_old_state THEN
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_claimer, 'heartbeat_state', v_new_state);
  END IF;
  RETURN true;
END $$;

-- function: task_hold(bigint, text)
CREATE FUNCTION task_hold(p_id bigint, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  UPDATE agent_tasks
     SET status = 'hold', hold_reason = 'manual', updated_at = now()
   WHERE id = p_id AND status IN ('queued','hold');
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'held', 'manual');
  RETURN true;
END $$;

-- function: task_plan(text, text, text, text, text, text, text, text[], text, bigint, bigint[], boolean, text, text, integer, integer)
CREATE FUNCTION task_plan(p_created_by text, p_assignee text, p_title text, p_brief text DEFAULT ''::text, p_project text DEFAULT NULL::text, p_phase text DEFAULT NULL::text, p_kind text DEFAULT 'task'::text, p_labels text[] DEFAULT '{}'::text[], p_size text DEFAULT NULL::text, p_parent_id bigint DEFAULT NULL::bigint, p_depends_on bigint[] DEFAULT '{}'::bigint[], p_hold boolean DEFAULT false, p_workdir text DEFAULT NULL::text, p_github_ref text DEFAULT NULL::text, p_priority integer DEFAULT 0, p_max_attempts integer DEFAULT 2) RETURNS bigint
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
     project, phase, kind, labels, size, parent_id, status, hold_reason, updated_at)
  VALUES
    (p_created_by, p_assignee, p_title, coalesce(p_brief, ''), p_workdir, p_github_ref,
     coalesce(p_priority, 0), coalesce(p_max_attempts, 2),
     p_project, p_phase, coalesce(p_kind, 'task'), coalesce(p_labels, '{}'), p_size,
     p_parent_id, v_status, v_reason, now())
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

-- function: task_reap()
CREATE FUNCTION task_reap() RETURNS integer
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t record;
  v_count int := 0;
BEGIN
  FOR t IN
    SELECT id, claimed_by FROM agent_tasks
     WHERE status IN ('claimed','running') AND lease_until < now()
     ORDER BY id
       FOR UPDATE SKIP LOCKED
  LOOP
    IF task_crashed(t.id, t.claimed_by,
                    'lease expired (claimed by ' || t.claimed_by || ')') THEN
      v_count := v_count + 1;
    END IF;
  END LOOP;
  RETURN v_count;
END $$;

-- function: task_release(bigint, text, boolean)
CREATE FUNCTION task_release(p_id bigint, p_actor text, p_force boolean DEFAULT false) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_assignee text;
  v_reason text;
  v_start timestamptz;
  v_unmet boolean;
  v_early boolean;
BEGIN
  SELECT assignee, hold_reason, start_after INTO v_assignee, v_reason, v_start FROM agent_tasks
   WHERE id = p_id AND status = 'hold' FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  SELECT EXISTS (SELECT 1 FROM agent_task_deps d JOIN agent_tasks dt ON dt.id = d.depends_on
                  WHERE d.task_id = p_id AND dt.status <> 'done')
    INTO v_unmet;
  IF v_unmet AND NOT coalesce(p_force, false) THEN
    UPDATE agent_tasks SET hold_reason = 'deps', updated_at = now() WHERE id = p_id;
    RETURN false;
  END IF;
  v_early := coalesce(v_start > now(), false);
  IF v_early AND NOT coalesce(p_force, false) THEN
    IF v_reason IS DISTINCT FROM 'scheduled' THEN
      UPDATE agent_tasks SET hold_reason = 'scheduled', updated_at = now() WHERE id = p_id;
      INSERT INTO agent_task_events (task_id, actor, kind, detail)
      VALUES (p_id, p_actor, 'scheduled', 'released to its planned start ' || task_time_text(v_start));
    END IF;
    RETURN false;
  END IF;
  UPDATE agent_tasks
     SET status = 'queued', hold_reason = NULL, updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'released',
          CASE WHEN v_unmet THEN 'forced'
               WHEN v_early THEN 'forced before planned start ' || task_time_text(v_start)
               ELSE 'manual' END);
  PERFORM pg_notify('agent_tasks_' || v_assignee, p_id::text);
  RETURN true;
END $$;

-- function: task_release_dependents()
CREATE FUNCTION task_release_dependents() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
DECLARE
  d record;
BEGIN
  FOR d IN
    SELECT t.id, t.assignee, t.start_after
      FROM agent_tasks t
      JOIN agent_task_deps x ON x.task_id = t.id
     WHERE x.depends_on = NEW.id AND t.status = 'hold' AND t.hold_reason = 'deps'
       AND NOT EXISTS (SELECT 1 FROM agent_task_deps y
                         JOIN agent_tasks dt ON dt.id = y.depends_on
                        WHERE y.task_id = t.id AND dt.status <> 'done')
     ORDER BY t.id
       FOR UPDATE OF t
  LOOP
    IF d.start_after > now() THEN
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

-- function: task_release_due(text)
CREATE FUNCTION task_release_due(p_actor text DEFAULT 'scheduler'::text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  r record;
  n integer := 0;
BEGIN
  IF coalesce(p_actor, '') = '' THEN
    RAISE EXCEPTION 'task_release_due: actor must be non-empty';
  END IF;
  FOR r IN
    SELECT id, assignee, start_after FROM agent_tasks
     WHERE status = 'hold' AND hold_reason = 'scheduled' AND start_after <= now()
     ORDER BY start_after, id
       FOR UPDATE SKIP LOCKED
  LOOP
    IF task_wait_reason(r.id) = 'deps' THEN
      UPDATE agent_tasks SET hold_reason = 'deps', updated_at = now() WHERE id = r.id;
      INSERT INTO agent_task_events (task_id, actor, kind, detail)
      VALUES (r.id, p_actor, 'scheduled', 'planned start reached; waiting on dependencies');
    ELSE
      UPDATE agent_tasks SET status = 'queued', hold_reason = NULL, updated_at = now() WHERE id = r.id;
      INSERT INTO agent_task_events (task_id, actor, kind, detail)
      VALUES (r.id, p_actor, 'released', 'planned start ' || task_time_text(r.start_after));
      PERFORM pg_notify('agent_tasks_' || r.assignee, r.id::text);
      n := n + 1;
    END IF;
  END LOOP;
  RETURN n;
END $$;

-- function: task_reopen(bigint, text, boolean)
CREATE FUNCTION task_reopen(p_id bigint, p_actor text, p_hold boolean DEFAULT false) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_assignee text;
  v_unmet boolean;
  v_start timestamptz;
  v_status text := 'queued';
  v_reason text;
BEGIN
  SELECT assignee, start_after INTO v_assignee, v_start FROM agent_tasks
   WHERE id = p_id AND status IN ('done','cancelled') FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  SELECT EXISTS (SELECT 1 FROM agent_task_deps d JOIN agent_tasks dt ON dt.id = d.depends_on
                  WHERE d.task_id = p_id AND dt.status <> 'done')
    INTO v_unmet;
  IF coalesce(p_hold, false) THEN
    v_status := 'hold'; v_reason := 'manual';
  ELSIF v_unmet THEN
    v_status := 'hold'; v_reason := 'deps';
  ELSIF v_start > now() THEN
    v_status := 'hold'; v_reason := 'scheduled';
  END IF;
  UPDATE agent_tasks
     SET status = v_status, hold_reason = v_reason,
         started_at = NULL, claimed_by = NULL, lease_until = NULL, updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'reopened', v_status || coalesce(' (' || v_reason || ')', ''));
  IF v_status = 'queued' THEN
    PERFORM pg_notify('agent_tasks_' || v_assignee, p_id::text);
  END IF;
  RETURN true;
END $$;

-- function: task_retry(bigint, text, text)
CREATE FUNCTION task_retry(p_id bigint, p_actor text, p_note text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_assignee text;
BEGIN
  UPDATE agent_tasks
     SET status = 'queued',
         brief = brief || coalesce(E'\n\nRetry note from ' || p_actor || ': ' || nullif(p_note, ''), ''),
         max_attempts = attempt + 1, claimed_by = NULL, lease_until = NULL, started_at = NULL,
         heartbeat_at = NULL, progress = '{}'::jsonb,
         result = NULL, result_url = NULL, error = NULL, updated_at = now()
   WHERE id = p_id AND status IN ('blocked','failed')
  RETURNING assignee INTO v_assignee;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'retried', p_note);
  PERFORM pg_notify('agent_tasks_' || v_assignee, p_id::text);
  RETURN true;
END $$;

-- function: task_schedule(bigint, text, jsonb)
CREATE FUNCTION task_schedule(p_id bigint, p_actor text, p_changes jsonb) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t agent_tasks;
  c jsonb := p_changes;
  v_has_start boolean;
  v_has_due boolean;
  v_start timestamptz;
  v_due timestamptz;
  v_wait text;
BEGIN
  IF coalesce(p_actor, '') = '' THEN
    RAISE EXCEPTION 'task_schedule: actor must be non-empty';
  END IF;
  IF c IS NULL OR jsonb_typeof(c) <> 'object' THEN
    RETURN 'invalid:changes';
  END IF;
  v_has_start := c ? 'start_after';
  v_has_due := c ? 'due_at';
  IF NOT (v_has_start OR v_has_due)
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(c) k WHERE k NOT IN ('start_after', 'due_at')) THEN
    RETURN 'invalid:changes';
  END IF;
  BEGIN
    v_start := (c ->> 'start_after')::timestamptz;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
    RETURN 'invalid:start_after';
  END;
  BEGIN
    v_due := (c ->> 'due_at')::timestamptz;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
    RETURN 'invalid:due_at';
  END;

  SELECT * INTO t FROM agent_tasks WHERE id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF v_has_start AND t.status NOT IN ('queued', 'hold') AND t.start_after IS DISTINCT FROM v_start THEN
    RETURN 'locked';
  END IF;

  IF v_has_due AND t.due_at IS DISTINCT FROM v_due THEN
    UPDATE agent_tasks SET due_at = v_due, updated_at = now() WHERE id = p_id;
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_actor, 'scheduled',
            CASE WHEN v_due IS NULL THEN 'due date cleared' ELSE 'due ' || task_time_text(v_due) END);
  END IF;

  IF v_has_start AND t.start_after IS DISTINCT FROM v_start THEN
    UPDATE agent_tasks SET start_after = v_start, updated_at = now() WHERE id = p_id;
    INSERT INTO agent_task_events (task_id, actor, kind, detail)
    VALUES (p_id, p_actor, 'scheduled',
            CASE WHEN v_start IS NULL THEN 'planned start cleared'
                 ELSE 'planned start ' || task_time_text(v_start) END);
    IF t.status = 'queued' AND v_start > now() THEN
      UPDATE agent_tasks SET status = 'hold', hold_reason = 'scheduled', updated_at = now() WHERE id = p_id;
    ELSIF t.status = 'hold' AND t.hold_reason = 'scheduled' AND NOT coalesce(v_start > now(), false) THEN
      v_wait := task_wait_reason(p_id);
      IF v_wait = 'deps' THEN
        UPDATE agent_tasks SET hold_reason = 'deps', updated_at = now() WHERE id = p_id;
      ELSE
        UPDATE agent_tasks SET status = 'queued', hold_reason = NULL, updated_at = now() WHERE id = p_id;
        INSERT INTO agent_task_events (task_id, actor, kind, detail)
        VALUES (p_id, p_actor, 'released', 'planned start ' ||
                CASE WHEN v_start IS NULL THEN 'cleared' ELSE 'moved to ' || task_time_text(v_start) END);
        PERFORM pg_notify('agent_tasks_' || t.assignee, p_id::text);
      END IF;
    END IF;
    -- manual and deps holds keep their reason; the planned start applies when they are released.
  END IF;
  RETURN 'ok';
END $$;

-- function: task_start(bigint, text)
CREATE FUNCTION task_start(p_id bigint, p_claimer text) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path FROM CURRENT
    AS $$
BEGIN
  UPDATE agent_tasks
     SET status = 'running', lease_until = now() + make_interval(secs => lease_s),
         started_at = coalesce(started_at, now()),
         updated_at = now()
   WHERE id = p_id AND claimed_by = p_claimer AND status = 'claimed';
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind)
  VALUES (p_id, p_claimer, 'running');
  RETURN true;
END $$;

-- function: task_time_text(timestamp with time zone)
CREATE FUNCTION task_time_text(p_at timestamp with time zone) RETURNS text
    LANGUAGE sql STABLE
    SET search_path FROM CURRENT
    AS $$
  SELECT to_char(p_at AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI') || ' ET'
$$;

-- function: task_wait_reason(bigint)
CREATE FUNCTION task_wait_reason(p_id bigint) RETURNS text
    LANGUAGE sql STABLE
    SET search_path FROM CURRENT
    AS $$
  SELECT CASE
    WHEN EXISTS (SELECT 1 FROM agent_task_deps d JOIN agent_tasks dt ON dt.id = d.depends_on
                  WHERE d.task_id = p_id AND dt.status <> 'done') THEN 'deps'
    WHEN (SELECT start_after FROM agent_tasks WHERE id = p_id) > now() THEN 'scheduled'
  END
$$;

-- function: task_work_start(bigint, text, text)
CREATE FUNCTION task_work_start(p_id bigint, p_actor text, p_worker text DEFAULT NULL::text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF coalesce(p_actor, '') = '' THEN
    RAISE EXCEPTION 'task_work_start: actor must be non-empty';
  END IF;
  UPDATE agent_tasks
     SET status = 'running', claimed_by = p_actor, lease_until = NULL, hold_reason = NULL,
         started_at = coalesce(started_at, now()),
         worker = coalesce(p_worker, worker, p_actor),
         updated_at = now()
   WHERE id = p_id
     AND (status = 'queued'
          OR (status = 'hold' AND hold_reason IN ('manual', 'scheduled'))
          OR (status = 'running' AND lease_until IS NULL AND claimed_by = p_actor));
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO agent_task_events (task_id, actor, kind, detail)
  VALUES (p_id, p_actor, 'started', coalesce(p_worker, p_actor));
  RETURN true;
END $$;

-- function: task_work_stop(bigint, text)
CREATE FUNCTION task_work_stop(p_id bigint, p_actor text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  PERFORM 1 FROM agent_tasks
   WHERE id = p_id AND started_at IS NOT NULL
     AND (status = 'queued' OR (status = 'running' AND lease_until IS NULL))
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  UPDATE agent_tasks
     SET status = 'queued', started_at = NULL, worker = NULL, claimed_by = NULL, updated_at = now()
   WHERE id = p_id;
  INSERT INTO agent_task_events (task_id, actor, kind)
  VALUES (p_id, p_actor, 'stopped');
  RETURN true;
END $$;

-- function: worker_group(text)
CREATE FUNCTION worker_group(p_worker text) RETURNS text
    LANGUAGE sql STABLE
    AS $$
  SELECT CASE WHEN p_worker IS NULL THEN NULL
              ELSE coalesce((SELECT w.chart_group FROM entity_workers w WHERE w.label = p_worker),
                            (SELECT p.chart_group FROM entity_worker_patterns p
                              WHERE p_worker ILIKE p.pattern ORDER BY p.priority LIMIT 1),
                            (SELECT s.value FROM entity_settings s WHERE s.key = 'worker_group_other'),
                            'Other')
         END
$$;

-- comment: FUNCTION worker_group(p_worker text)
COMMENT ON FUNCTION worker_group(p_worker text) IS 'Chart group of agent_tasks.worker: the entity_workers row for the label, else the first matching entity_worker_patterns row, else the setting worker_group_other.';

-- table: chat_messages
CREATE TABLE chat_messages (
    identifier integer NOT NULL,
    sender character varying(255),
    receiver character varying(255),
    message text,
    read_status boolean DEFAULT false,
    message_timestamp timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    source_agent character varying(255),
    optimization_notes text DEFAULT ''::text,
    metadata jsonb,
    thread_id character varying(255),
    task_state character varying(50) DEFAULT 'PENDING'::character varying,
    last_action_taken text,
    slug character varying(255),
    in_reply_to bigint,
    kind text
);

-- view: agent_comms_daily
CREATE VIEW agent_comms_daily AS
 SELECT (date_trunc('day'::text, m.message_timestamp))::date AS day,
    m.receiver AS agent,
    count(*) AS received,
    count(*) FILTER (WHERE (m.kind = 'reply'::text)) AS replies_received,
    count(r.identifier) AS answered,
    percentile_cont((0.5)::double precision) WITHIN GROUP (ORDER BY ((EXTRACT(epoch FROM (r.message_timestamp - m.message_timestamp)))::double precision)) FILTER (WHERE (r.identifier IS NOT NULL)) AS median_reply_s,
    max(EXTRACT(epoch FROM (r.message_timestamp - m.message_timestamp))) AS max_reply_s
   FROM (chat_messages m
     LEFT JOIN LATERAL ( SELECT r_1.identifier,
            r_1.message_timestamp
           FROM chat_messages r_1
          WHERE ((r_1.in_reply_to = m.identifier) AND ((r_1.sender)::text = (m.receiver)::text))
          ORDER BY r_1.identifier
         LIMIT 1) r ON (true))
  WHERE ((m.sender)::text IS DISTINCT FROM (m.receiver)::text)
  GROUP BY ((date_trunc('day'::text, m.message_timestamp))::date), m.receiver;

-- table: agent_flow_events
CREATE TABLE agent_flow_events (
    id bigint NOT NULL,
    src_key text NOT NULL,
    at timestamp with time zone NOT NULL,
    dir text NOT NULL,
    lane text NOT NULL,
    item text,
    label text,
    task_id bigint,
    dur_s integer,
    detail text,
    CONSTRAINT agent_flow_events_dir_check CHECK ((dir = ANY (ARRAY['in'::text, 'out'::text, 'back'::text]))),
    CONSTRAINT agent_flow_events_item_check CHECK (((dir = 'in'::text) OR (item IS NOT NULL)))
);

-- sequence: agent_flow_events_id_seq
CREATE SEQUENCE agent_flow_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: agent_flow_events_id_seq
ALTER SEQUENCE agent_flow_events_id_seq OWNED BY agent_flow_events.id;

-- view: agent_flow_items
CREATE VIEW agent_flow_items AS
 SELECT o.item,
    o.lane,
    o.at AS out_at,
    b.at AS back_at,
    COALESCE(b.dur_s, (round(EXTRACT(epoch FROM (b.at - o.at))))::integer) AS dur_s,
    o.label,
    o.task_id,
    b.detail AS outcome
   FROM (agent_flow_events o
     LEFT JOIN LATERAL ( SELECT b_1.at,
            b_1.dur_s,
            b_1.detail
           FROM agent_flow_events b_1
          WHERE ((b_1.item = o.item) AND (b_1.dir = 'back'::text) AND (b_1.at >= o.at))
          ORDER BY b_1.at
         LIMIT 1) b ON (true))
  WHERE (o.dir = 'out'::text);

-- table: agent_heartbeats
CREATE TABLE agent_heartbeats (
    agent text NOT NULL,
    component text NOT NULL,
    host text,
    at timestamp with time zone DEFAULT now() NOT NULL,
    info jsonb DEFAULT '{}'::jsonb NOT NULL
);

-- view: agent_liveness
CREATE VIEW agent_liveness AS
 WITH unread AS (
         SELECT chat_messages.receiver AS agent,
            count(*) AS unread,
            round((EXTRACT(epoch FROM (now() - (min(chat_messages.message_timestamp))::timestamp with time zone)) / (60)::numeric)) AS oldest_unread_min
           FROM chat_messages
          WHERE ((NOT chat_messages.read_status) AND ((chat_messages.sender)::text IS DISTINCT FROM (chat_messages.receiver)::text) AND ((COALESCE(chat_messages.task_state, ''::character varying))::text <> 'heartbeat'::text))
          GROUP BY chat_messages.receiver
        )
 SELECT h.agent,
    h.host,
    h.at AS heartbeat_at,
    (round(EXTRACT(epoch FROM (now() - h.at))))::integer AS heartbeat_age_s,
        CASE
            WHEN (h.at > (now() - '00:03:00'::interval)) THEN 'up'::text
            WHEN (h.at > (now() - '00:15:00'::interval)) THEN 'stale'::text
            ELSE 'down'::text
        END AS state,
    COALESCE(((h.info ->> 'busy'::text))::boolean, false) AS busy,
    COALESCE(jsonb_array_length((h.info -> 'given_up'::text)), 0) AS given_up,
    (h.info -> 'given_up'::text) AS given_up_ids,
    COALESCE(u.unread, (0)::bigint) AS unread,
    u.oldest_unread_min
   FROM (agent_heartbeats h
     LEFT JOIN unread u ON (((u.agent)::text = h.agent)))
  WHERE (h.component = 'inbox'::text);

-- table: agent_notes
CREATE TABLE agent_notes (
    id bigint NOT NULL,
    project text,
    task_id bigint,
    body text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    state text DEFAULT 'open'::text NOT NULL,
    question text,
    outcome text,
    task_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    ingested_at timestamp with time zone,
    ingested_by text,
    kind text DEFAULT 'note'::text NOT NULL,
    reply_to bigint,
    CONSTRAINT agent_notes_body_check CHECK ((btrim(body) <> ''::text)),
    CONSTRAINT agent_notes_check CHECK (((project IS NOT NULL) OR (task_id IS NOT NULL))),
    CONSTRAINT agent_notes_kind_check CHECK ((kind = ANY (ARRAY['note'::text, 'ask'::text]))),
    CONSTRAINT agent_notes_state_check CHECK ((state = ANY (ARRAY['open'::text, 'question'::text, 'ingested'::text])))
);

-- sequence: agent_notes_id_seq
CREATE SEQUENCE agent_notes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: agent_notes_id_seq
ALTER SEQUENCE agent_notes_id_seq OWNED BY agent_notes.id;

-- table: agent_project_events
CREATE TABLE agent_project_events (
    id bigint NOT NULL,
    project text NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    kind text NOT NULL,
    detail text DEFAULT ''::text NOT NULL
);

-- sequence: agent_project_events_id_seq
CREATE SEQUENCE agent_project_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: agent_project_events_id_seq
ALTER SEQUENCE agent_project_events_id_seq OWNED BY agent_project_events.id;

-- view: agent_project_progress
CREATE VIEW agent_project_progress AS
 SELECT project,
    phase,
    count(*) AS total,
    count(*) FILTER (WHERE (status = 'done'::text)) AS done,
    count(*) FILTER (WHERE ((status = ANY (ARRAY['claimed'::text, 'running'::text])) OR ((status = 'queued'::text) AND (started_at IS NOT NULL)))) AS in_progress,
    count(*) FILTER (WHERE ((status = 'queued'::text) AND (started_at IS NULL))) AS ready,
    count(*) FILTER (WHERE (status = 'hold'::text)) AS on_hold,
    count(*) FILTER (WHERE (status = ANY (ARRAY['blocked'::text, 'failed'::text]))) AS problem
   FROM agent_tasks t
  WHERE ((project IS NOT NULL) AND (kind = ANY (ARRAY['task'::text, 'admin'::text])) AND (status <> 'cancelled'::text))
  GROUP BY project, phase;

-- table: agent_projects
CREATE TABLE agent_projects (
    key text NOT NULL,
    name text NOT NULL,
    repo text,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT agent_projects_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'done'::text])))
);

-- table: agent_schedule_hosts
CREATE TABLE agent_schedule_hosts (
    host text NOT NULL,
    source text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    ok_at timestamp with time zone,
    ok boolean NOT NULL,
    error text,
    jobs integer,
    CONSTRAINT agent_schedule_hosts_source_check CHECK ((source = ANY (ARRAY['hermes'::text, 'systemd'::text, 'systemd-user'::text, 'launchd'::text])))
);

-- table: agent_schedules
CREATE TABLE agent_schedules (
    id bigint NOT NULL,
    host text NOT NULL,
    source text NOT NULL,
    scope text DEFAULT ''::text NOT NULL,
    job_key text NOT NULL,
    name text NOT NULL,
    schedule text,
    kind text,
    one_shot boolean DEFAULT false NOT NULL,
    enabled boolean,
    state text,
    next_run_at timestamp with time zone,
    last_run_at timestamp with time zone,
    last_status text,
    last_error text,
    failure_streak integer,
    prompt text,
    script text,
    skills text[] DEFAULT '{}'::text[] NOT NULL,
    deliver text,
    timezone text,
    task_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    seen_at timestamp with time zone DEFAULT now() NOT NULL,
    changed_at timestamp with time zone DEFAULT now() NOT NULL,
    removed_at timestamp with time zone,
    CONSTRAINT agent_schedules_kind_check CHECK (((kind IS NULL) OR (kind = ANY (ARRAY['script'::text, 'agent'::text, 'agent-gated'::text])))),
    CONSTRAINT agent_schedules_source_check CHECK ((source = ANY (ARRAY['hermes'::text, 'systemd'::text, 'systemd-user'::text, 'launchd'::text])))
);

-- sequence: agent_schedules_id_seq
CREATE SEQUENCE agent_schedules_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: agent_schedules_id_seq
ALTER SEQUENCE agent_schedules_id_seq OWNED BY agent_schedules.id;

-- table: agent_task_events
CREATE TABLE agent_task_events (
    id bigint NOT NULL,
    task_id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    kind text NOT NULL,
    detail text,
    seen_by_creator boolean DEFAULT false NOT NULL
);

-- view: agent_task_activity
CREATE VIEW agent_task_activity AS
 SELECT e.id,
    e.at,
    e.actor,
    e.kind,
    e.detail,
    t.id AS task_id,
    t.title,
    COALESCE(t.project, '(none)'::text) AS project
   FROM (agent_task_events e
     JOIN agent_tasks t ON ((t.id = e.task_id)));

-- table: agent_task_attachments
CREATE TABLE agent_task_attachments (
    id bigint NOT NULL,
    task_id bigint NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    name text,
    media_type text,
    size_bytes bigint,
    sha256 text,
    ref text,
    review boolean DEFAULT true NOT NULL,
    added_by text NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    reviewed_at timestamp with time zone,
    removed_at timestamp with time zone,
    CONSTRAINT agent_task_attachments_check CHECK (((kind = 'file'::text) = (sha256 IS NOT NULL))),
    CONSTRAINT agent_task_attachments_check1 CHECK (((kind = 'file'::text) OR (ref IS NOT NULL))),
    CONSTRAINT agent_task_attachments_file_check CHECK (((kind <> 'file'::text) OR ((name IS NOT NULL) AND (media_type IS NOT NULL) AND (size_bytes IS NOT NULL)))),
    CONSTRAINT agent_task_attachments_kind_check CHECK ((kind = ANY (ARRAY['file'::text, 'wiki'::text, 'url'::text]))),
    CONSTRAINT agent_task_attachments_name_check CHECK (((name IS NULL) OR ((btrim(name) <> ''::text) AND (length(name) <= 255) AND (name !~ '[/\\]'::text) AND (name !~ '[[:cntrl:]]'::text) AND (name <> ALL (ARRAY['.'::text, '..'::text]))))),
    CONSTRAINT agent_task_attachments_sha256_check CHECK (((sha256 IS NULL) OR (sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT agent_task_attachments_size_check CHECK (((size_bytes IS NULL) OR (size_bytes >= 0))),
    CONSTRAINT agent_task_attachments_title_check CHECK ((btrim(title) <> ''::text)),
    CONSTRAINT agent_task_attachments_url_check CHECK (((kind <> 'url'::text) OR (ref ~* '^https?://[^[:space:]]+$'::text)))
);

-- sequence: agent_task_attachments_id_seq
CREATE SEQUENCE agent_task_attachments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: agent_task_attachments_id_seq
ALTER SEQUENCE agent_task_attachments_id_seq OWNED BY agent_task_attachments.id;

-- table: agent_task_deps
CREATE TABLE agent_task_deps (
    task_id bigint NOT NULL,
    depends_on bigint NOT NULL,
    CONSTRAINT agent_task_deps_check CHECK ((task_id <> depends_on))
);

-- view: agent_task_board
CREATE VIEW agent_task_board AS
 SELECT id,
    project,
    phase,
    kind,
    assignee,
    status,
    hold_reason,
    title,
    labels,
    size,
    parent_id,
    github_ref,
    result_url,
    priority,
    created_at,
    updated_at,
    ( SELECT COALESCE(array_agg(d.depends_on ORDER BY d.depends_on), '{}'::bigint[]) AS "coalesce"
           FROM (agent_task_deps d
             JOIN agent_tasks dt ON ((dt.id = d.depends_on)))
          WHERE ((d.task_id = t.id) AND (dt.status <> 'done'::text))) AS waiting_on
   FROM agent_tasks t;

-- table: entity_people
CREATE TABLE entity_people (
    key text NOT NULL,
    display text NOT NULL,
    role text DEFAULT 'member'::text NOT NULL,
    CONSTRAINT entity_people_role_check CHECK ((role = ANY (ARRAY['owner'::text, 'member'::text])))
);

-- comment: TABLE entity_people
COMMENT ON TABLE entity_people IS 'Entity registry: the owner (role owner, exactly one) and other people the UI names.';

-- view: agent_task_dash
CREATE VIEW agent_task_dash AS
 SELECT t.id,
    COALESCE(t.project, '(none)'::text) AS project,
    COALESCE(p.name, t.project, '(no project)'::text) AS project_name,
    t.phase,
    t.kind,
    t.assignee,
    t.status,
        CASE
            WHEN (t.status = 'done'::text) THEN 'done'::text
            WHEN (t.status = 'cancelled'::text) THEN 'cancelled'::text
            WHEN (t.status = ANY (ARRAY['failed'::text, 'blocked'::text])) THEN 'problem'::text
            WHEN ((t.status = ANY (ARRAY['claimed'::text, 'running'::text])) OR ((t.status = 'queued'::text) AND (t.started_at IS NOT NULL))) THEN 'in progress'::text
            WHEN ((t.status = 'queued'::text) AND (t.assignee = ( SELECT pe.key
               FROM entity_people pe
              WHERE (pe.role = 'owner'::text)))) THEN 'needs owner'::text
            WHEN ((t.status = 'queued'::text) AND (t.kind = 'gate'::text)) THEN 'waiting'::text
            WHEN (t.status = 'queued'::text) THEN 'todo'::text
            ELSE 'waiting'::text
        END AS state,
    t.hold_reason,
    t.title,
    t.github_ref,
    t.result,
    t.result_url,
    t.error,
    COALESCE(t.worker,
        CASE
            WHEN (t.claimed_by IS NOT NULL) THEN ('local agent on '::text || t.assignee)
            ELSE NULL::text
        END, t.assignee) AS worker,
    t.cost_usd,
    t.attempt,
    t.max_attempts,
    COALESCE(t.started_at, ( SELECT max(e.at) AS max
           FROM agent_task_events e
          WHERE ((e.task_id = t.id) AND (e.kind = 'claimed'::text)))) AS started_at,
    t.heartbeat_at,
    (t.progress ->> 'state'::text) AS progress_state,
    t.priority,
    t.created_at,
    t.updated_at,
    ( SELECT COALESCE(array_agg(d.depends_on ORDER BY d.depends_on), '{}'::bigint[]) AS "coalesce"
           FROM (agent_task_deps d
             JOIN agent_tasks dt ON ((dt.id = d.depends_on)))
          WHERE ((d.task_id = t.id) AND (dt.status <> 'done'::text))) AS waiting_on,
    worker_group(COALESCE(t.worker,
        CASE
            WHEN (t.claimed_by IS NOT NULL) THEN ('local agent on '::text || t.assignee)
            ELSE NULL::text
        END, t.assignee)) AS worker_group,
    ( SELECT count(*) AS count
           FROM agent_task_attachments a
          WHERE ((a.task_id = t.id) AND (a.removed_at IS NULL))) AS attachments,
    ( SELECT count(*) AS count
           FROM agent_task_attachments a
          WHERE ((a.task_id = t.id) AND (a.removed_at IS NULL) AND a.review)) AS attachments_review
   FROM (agent_tasks t
     LEFT JOIN agent_projects p ON ((p.key = t.project)));

-- sequence: agent_task_events_id_seq
CREATE SEQUENCE agent_task_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: agent_task_events_id_seq
ALTER SEQUENCE agent_task_events_id_seq OWNED BY agent_task_events.id;

-- sequence: agent_tasks_id_seq
CREATE SEQUENCE agent_tasks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: agent_tasks_id_seq
ALTER SEQUENCE agent_tasks_id_seq OWNED BY agent_tasks.id;

-- sequence: chat_messages_identifier_seq
CREATE SEQUENCE chat_messages_identifier_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: chat_messages_identifier_seq
ALTER SEQUENCE chat_messages_identifier_seq OWNED BY chat_messages.identifier;

-- table: entity_agents
CREATE TABLE entity_agents (
    key text NOT NULL,
    label text NOT NULL,
    kind text NOT NULL,
    person_key text,
    host_key text,
    is_main boolean DEFAULT false NOT NULL,
    dispatches boolean DEFAULT false NOT NULL,
    peer boolean DEFAULT false NOT NULL,
    uploads boolean DEFAULT false NOT NULL,
    schedule_host boolean DEFAULT false NOT NULL,
    on_calendar boolean DEFAULT false NOT NULL,
    sort integer DEFAULT 100 NOT NULL,
    colour_slot smallint DEFAULT 7 NOT NULL,
    CONSTRAINT entity_agents_check CHECK (((kind <> 'human'::text) OR (person_key IS NOT NULL))),
    CONSTRAINT entity_agents_colour_slot_check CHECK (((colour_slot >= 0) AND (colour_slot <= 7))),
    CONSTRAINT entity_agents_kind_check CHECK ((kind = ANY (ARRAY['human'::text, 'agent'::text, 'lane'::text, 'host'::text])))
);

-- comment: TABLE entity_agents
COMMENT ON TABLE entity_agents IS 'Entity registry: agents, hosts and lanes (keys = assignee, chat receiver, resources.host values).';

-- table: entity_fin_lanes
CREATE TABLE entity_fin_lanes (
    key text NOT NULL,
    label text NOT NULL,
    short text NOT NULL,
    sort integer NOT NULL,
    colour_slot smallint NOT NULL,
    pool text,
    quota_provider text,
    zero_cost boolean DEFAULT false NOT NULL,
    unmeasured boolean DEFAULT false NOT NULL,
    main_work boolean DEFAULT false NOT NULL,
    is_other boolean DEFAULT false NOT NULL,
    ladder_step smallint,
    default_sizes text[] DEFAULT '{}'::text[] NOT NULL,
    text_words text[] DEFAULT '{}'::text[] NOT NULL,
    CONSTRAINT entity_fin_lanes_colour_slot_check CHECK (((colour_slot >= 0) AND (colour_slot <= 7)))
);

-- comment: TABLE entity_fin_lanes
COMMENT ON TABLE entity_fin_lanes IS 'Entity registry: Finance lane groups (fin_lane() returns a key of this table; exactly one is_other).';

-- table: entity_flow_lanes
CREATE TABLE entity_flow_lanes (
    key text NOT NULL,
    dir text NOT NULL,
    label text NOT NULL,
    style text NOT NULL,
    agent_key text,
    task_lane boolean DEFAULT false NOT NULL,
    owner_input boolean DEFAULT false NOT NULL,
    sort integer DEFAULT 100 NOT NULL,
    CONSTRAINT entity_flow_lanes_dir_check CHECK ((dir = ANY (ARRAY['in'::text, 'out'::text]))),
    CONSTRAINT entity_flow_lanes_style_check CHECK ((style = ANY (ARRAY['you'::text, 'peer'::text, 'cli'::text, 'cc'::text, 'qwen'::text, 'sub'::text, 'sched'::text])))
);

-- comment: TABLE entity_flow_lanes
COMMENT ON TABLE entity_flow_lanes IS 'Entity registry: Graph tab lanes (keys = agent_flow_events.lane; the lane column references this table).';

-- table: entity_quota_providers
CREATE TABLE entity_quota_providers (
    key text NOT NULL,
    match text NOT NULL,
    label text NOT NULL,
    sort integer DEFAULT 100 NOT NULL,
    CONSTRAINT entity_quota_providers_match_check CHECK ((match = ANY (ARRAY['metric_prefix'::text, 'pool_label'::text])))
);

-- comment: TABLE entity_quota_providers
COMMENT ON TABLE entity_quota_providers IS 'Entity registry: quota series the calendar and Finance views read.';

-- table: entity_settings
CREATE TABLE entity_settings (
    key text NOT NULL,
    value text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    CONSTRAINT entity_settings_key_check CHECK ((key ~ '^[a-z][a-z0-9_]*$'::text))
);

-- comment: TABLE entity_settings
COMMENT ON TABLE entity_settings IS 'Entity registry (task 1654): one value per key (login_user, site_label, finance_epic, quota_host, worker_group_other).';

-- table: entity_worker_patterns
CREATE TABLE entity_worker_patterns (
    priority integer NOT NULL,
    pattern text NOT NULL,
    chart_group text NOT NULL,
    fin_lane text NOT NULL
);

-- comment: TABLE entity_worker_patterns
COMMENT ON TABLE entity_worker_patterns IS 'Entity registry: ILIKE patterns for worker text no exact label covers, lowest priority first.';

-- table: entity_workers
CREATE TABLE entity_workers (
    label text NOT NULL,
    chart_group text NOT NULL,
    fin_lane text NOT NULL,
    agent_key text,
    cli_accepts boolean DEFAULT true NOT NULL
);

-- comment: TABLE entity_workers
COMMENT ON TABLE entity_workers IS 'Entity registry: exact agent_tasks.worker labels -> chart group and Finance lane (worker_group(), fin_lane()).';

-- table: fin_ledger_events
CREATE TABLE fin_ledger_events (
    id bigint NOT NULL,
    entry_id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    kind text NOT NULL,
    detail jsonb,
    CONSTRAINT fin_ledger_events_kind_check CHECK ((kind = ANY (ARRAY['added'::text, 'edited'::text, 'ended'::text, 'removed'::text])))
);

-- sequence: fin_ledger_events_id_seq
CREATE SEQUENCE fin_ledger_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: fin_ledger_events_id_seq
ALTER SEQUENCE fin_ledger_events_id_seq OWNED BY fin_ledger_events.id;

-- sequence: fin_ledger_id_seq
CREATE SEQUENCE fin_ledger_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: fin_ledger_id_seq
ALTER SEQUENCE fin_ledger_id_seq OWNED BY fin_ledger.id;

-- view: fin_task_facts
CREATE VIEW fin_task_facts AS
 SELECT id,
    project,
    phase,
    kind,
    size,
    assignee,
    worker,
    status,
    attempt,
    labels,
    cost_usd,
    cost_source,
    lane,
    first_start_at,
    done_at,
    trouble_events,
    escalated_from,
    lane_hint,
    likely_lane,
    main_work,
    is_open,
    COALESCE((is_open AND (size = ANY (ARRAY['XS'::text, 'S'::text, 'M'::text, 'L'::text])) AND (NOT main_work)), false) AS routable,
    parent_id,
    title,
    created_at,
    due_at,
    has_verdict
   FROM ( SELECT m.id,
            m.project,
            m.phase,
            m.kind,
            m.size,
            m.assignee,
            m.worker,
            m.status,
            m.attempt,
            m.labels,
            m.cost_usd,
            m.cost_source,
            m.lane,
            m.first_start_at,
            m.done_at,
            m.trouble_events,
            m.escalated_from,
            m.has_verdict,
            m.lane_hint,
            m.likely_lane,
            m.parent_id,
            m.title,
            m.created_at,
            m.due_at,
            ((m.title ~ '^(Plan|Review|Deploy|Seed|Backfill|Apply|Verify|Install)'::text) OR ('plan'::text = ANY (m.labels)) OR (m.likely_lane IN ( SELECT l.key
                   FROM entity_fin_lanes l
                  WHERE l.main_work))) AS main_work,
            ((m.kind = 'task'::text) AND (m.status = ANY (ARRAY['queued'::text, 'hold'::text, 'running'::text, 'claimed'::text, 'blocked'::text, 'failed'::text])) AND (m.assignee IS DISTINCT FROM ( SELECT pe.key
                   FROM entity_people pe
                  WHERE (pe.role = 'owner'::text)))) AS is_open
           FROM ( SELECT t.id,
                    t.project,
                    t.phase,
                    t.kind,
                    t.size,
                    t.assignee,
                    t.worker,
                    t.status,
                    t.attempt,
                    t.labels,
                    t.cost_usd,
                    (t.progress ->> 'cost_source'::text) AS cost_source,
                    fin_lane(t.worker) AS lane,
                    COALESCE(t.started_at, ev.first_event_start) AS first_start_at,
                        CASE
                            WHEN (t.status = 'done'::text) THEN ev.last_done
                            ELSE NULL::timestamp with time zone
                        END AS done_at,
                    (COALESCE(ev.trouble, (0)::bigint))::integer AS trouble_events,
                        CASE
                            WHEN ((t.progress ->> 'escalated_from'::text) ~ '^[0-9]{1,18}$'::text) THEN ((t.progress ->> 'escalated_from'::text))::bigint
                            ELSE NULL::bigint
                        END AS escalated_from,
                    COALESCE((t.result ~* '(^|\n)\s*VERDICT\s*:'::text), false) AS has_verdict,
                    fin_lane_from_text(h.hint) AS lane_hint,
                    COALESCE(fin_label_lane(t.labels), fin_lane_from_text(h.hint), ( SELECT l.key
                           FROM entity_fin_lanes l
                          WHERE (t.size = ANY (l.default_sizes))
                          ORDER BY l.sort, l.key
                         LIMIT 1)) AS likely_lane,
                    t.parent_id,
                    t.title,
                    t.created_at,
                    t.due_at
                   FROM ((agent_tasks t
                     LEFT JOIN ( SELECT e.task_id,
                            min(e.at) FILTER (WHERE (e.kind = ANY (ARRAY['claimed'::text, 'started'::text, 'running'::text]))) AS first_event_start,
                            max(e.at) FILTER (WHERE (e.kind = 'done'::text)) AS last_done,
                            count(*) FILTER (WHERE (e.kind = ANY (ARRAY['failed'::text, 'requeued'::text, 'blocked'::text]))) AS trouble
                           FROM agent_task_events e
                          GROUP BY e.task_id) ev ON ((ev.task_id = t.id)))
                     CROSS JOIN LATERAL ( SELECT "substring"(t.brief, '(?i)lane:\s*([^\n.;(]*)'::text) AS hint) h)) m) s;

-- view: resource_queue
CREATE VIEW resource_queue AS
 SELECT id,
    resource,
    agent,
    holder,
    why,
    task_id,
    base_priority,
    live,
    requested_at,
    renewed_at,
    effective_priority,
    (row_number() OVER (PARTITION BY resource ORDER BY effective_priority DESC, requested_at, id))::integer AS "position"
   FROM ( SELECT w.id,
            w.resource,
            w.agent,
            w.holder,
            w.why,
            w.task_id,
            w.base_priority,
            w.live,
            w.requested_at,
            w.renewed_at,
            res_effective_priority(w.*) AS effective_priority
           FROM resource_requests w
          WHERE (w.status = 'waiting'::text)) q;

-- table: resources
CREATE TABLE resources (
    key text NOT NULL,
    kind text NOT NULL,
    host text,
    description text,
    max_hold_s integer DEFAULT 3600 NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT resources_key_check CHECK ((key ~ '^[a-z]+:[a-z0-9_.-]+$'::text)),
    CONSTRAINT resources_max_hold_s_check CHECK ((max_hold_s > 0))
);

-- view: resource_board
CREATE VIEW resource_board AS
 SELECT r.key,
    r.kind,
    r.host,
    r.description,
    r.max_hold_s,
    r.enabled,
    g.id AS holder_request_id,
    g.agent AS holder_agent,
    g.holder,
    g.why AS holder_why,
    g.task_id AS holder_task_id,
    t.title AS holder_task_title,
    g.granted_at,
    (EXTRACT(epoch FROM (now() - g.granted_at)))::integer AS held_s,
    g.renewed_at,
    (EXTRACT(epoch FROM ((g.renewed_at + ((g.ttl_s)::double precision * '00:00:01'::interval)) - now())))::integer AS ttl_remaining_s,
    g.yield_requested_at,
    COALESCE((EXTRACT(epoch FROM (now() - g.granted_at)) > (r.max_hold_s)::numeric), false) AS over_max_hold,
    (( SELECT count(*) AS count
           FROM resource_queue q
          WHERE (q.resource = r.key)))::integer AS waiters,
    n.task_id AS next_task_id,
    n.agent AS next_agent
   FROM (((resources r
     LEFT JOIN resource_requests g ON (((g.resource = r.key) AND (g.status = 'granted'::text))))
     LEFT JOIN agent_tasks t ON ((t.id = g.task_id)))
     LEFT JOIN resource_queue n ON (((n.resource = r.key) AND (n."position" = 1))));

-- table: resource_events
CREATE TABLE resource_events (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    resource text,
    request_id bigint,
    agent text,
    actor text,
    event text,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT resource_events_event_check CHECK ((event = ANY (ARRAY['request'::text, 'grant'::text, 'renew'::text, 'yield'::text, 'release'::text, 'expire'::text, 'take'::text, 'cancel'::text])))
);

-- sequence: resource_events_id_seq
CREATE SEQUENCE resource_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: resource_events_id_seq
ALTER SEQUENCE resource_events_id_seq OWNED BY resource_events.id;

-- sequence: resource_requests_id_seq
CREATE SEQUENCE resource_requests_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

-- sequence owned by: resource_requests_id_seq
ALTER SEQUENCE resource_requests_id_seq OWNED BY resource_requests.id;

-- table: schema_migrations
CREATE TABLE IF NOT EXISTS schema_migrations (
    file text NOT NULL,
    sha256 text NOT NULL,
    applied_at timestamp with time zone DEFAULT now() NOT NULL,
    applied_by text DEFAULT CURRENT_USER NOT NULL
);

-- default: agent_flow_events id
ALTER TABLE ONLY agent_flow_events ALTER COLUMN id SET DEFAULT nextval('agent_flow_events_id_seq'::regclass);

-- default: agent_notes id
ALTER TABLE ONLY agent_notes ALTER COLUMN id SET DEFAULT nextval('agent_notes_id_seq'::regclass);

-- default: agent_project_events id
ALTER TABLE ONLY agent_project_events ALTER COLUMN id SET DEFAULT nextval('agent_project_events_id_seq'::regclass);

-- default: agent_schedules id
ALTER TABLE ONLY agent_schedules ALTER COLUMN id SET DEFAULT nextval('agent_schedules_id_seq'::regclass);

-- default: agent_task_attachments id
ALTER TABLE ONLY agent_task_attachments ALTER COLUMN id SET DEFAULT nextval('agent_task_attachments_id_seq'::regclass);

-- default: agent_task_events id
ALTER TABLE ONLY agent_task_events ALTER COLUMN id SET DEFAULT nextval('agent_task_events_id_seq'::regclass);

-- default: agent_tasks id
ALTER TABLE ONLY agent_tasks ALTER COLUMN id SET DEFAULT nextval('agent_tasks_id_seq'::regclass);

-- default: chat_messages identifier
ALTER TABLE ONLY chat_messages ALTER COLUMN identifier SET DEFAULT nextval('chat_messages_identifier_seq'::regclass);

-- default: fin_ledger id
ALTER TABLE ONLY fin_ledger ALTER COLUMN id SET DEFAULT nextval('fin_ledger_id_seq'::regclass);

-- default: fin_ledger_events id
ALTER TABLE ONLY fin_ledger_events ALTER COLUMN id SET DEFAULT nextval('fin_ledger_events_id_seq'::regclass);

-- default: resource_events id
ALTER TABLE ONLY resource_events ALTER COLUMN id SET DEFAULT nextval('resource_events_id_seq'::regclass);

-- default: resource_requests id
ALTER TABLE ONLY resource_requests ALTER COLUMN id SET DEFAULT nextval('resource_requests_id_seq'::regclass);

-- constraint: agent_flow_events agent_flow_events_pkey
ALTER TABLE ONLY agent_flow_events
    ADD CONSTRAINT agent_flow_events_pkey PRIMARY KEY (id);

-- constraint: agent_flow_events agent_flow_events_src_key_key
ALTER TABLE ONLY agent_flow_events
    ADD CONSTRAINT agent_flow_events_src_key_key UNIQUE (src_key);

-- constraint: agent_heartbeats agent_heartbeats_pkey
ALTER TABLE ONLY agent_heartbeats
    ADD CONSTRAINT agent_heartbeats_pkey PRIMARY KEY (agent, component);

-- constraint: agent_notes agent_notes_pkey
ALTER TABLE ONLY agent_notes
    ADD CONSTRAINT agent_notes_pkey PRIMARY KEY (id);

-- constraint: agent_project_events agent_project_events_pkey
ALTER TABLE ONLY agent_project_events
    ADD CONSTRAINT agent_project_events_pkey PRIMARY KEY (id);

-- constraint: agent_projects agent_projects_pkey
ALTER TABLE ONLY agent_projects
    ADD CONSTRAINT agent_projects_pkey PRIMARY KEY (key);

-- constraint: agent_schedule_hosts agent_schedule_hosts_pkey
ALTER TABLE ONLY agent_schedule_hosts
    ADD CONSTRAINT agent_schedule_hosts_pkey PRIMARY KEY (host, source);

-- constraint: agent_schedules agent_schedules_host_source_scope_job_key_key
ALTER TABLE ONLY agent_schedules
    ADD CONSTRAINT agent_schedules_host_source_scope_job_key_key UNIQUE (host, source, scope, job_key);

-- constraint: agent_schedules agent_schedules_pkey
ALTER TABLE ONLY agent_schedules
    ADD CONSTRAINT agent_schedules_pkey PRIMARY KEY (id);

-- constraint: agent_task_attachments agent_task_attachments_pkey
ALTER TABLE ONLY agent_task_attachments
    ADD CONSTRAINT agent_task_attachments_pkey PRIMARY KEY (id);

-- constraint: agent_task_deps agent_task_deps_pkey
ALTER TABLE ONLY agent_task_deps
    ADD CONSTRAINT agent_task_deps_pkey PRIMARY KEY (task_id, depends_on);

-- constraint: agent_task_events agent_task_events_pkey
ALTER TABLE ONLY agent_task_events
    ADD CONSTRAINT agent_task_events_pkey PRIMARY KEY (id);

-- constraint: agent_tasks agent_tasks_pkey
ALTER TABLE ONLY agent_tasks
    ADD CONSTRAINT agent_tasks_pkey PRIMARY KEY (id);

-- constraint: chat_messages chat_messages_pkey
ALTER TABLE ONLY chat_messages
    ADD CONSTRAINT chat_messages_pkey PRIMARY KEY (identifier);

-- constraint: chat_messages chat_messages_slug_key
ALTER TABLE ONLY chat_messages
    ADD CONSTRAINT chat_messages_slug_key UNIQUE (slug);

-- constraint: entity_agents entity_agents_pkey
ALTER TABLE ONLY entity_agents
    ADD CONSTRAINT entity_agents_pkey PRIMARY KEY (key);

-- constraint: entity_fin_lanes entity_fin_lanes_pkey
ALTER TABLE ONLY entity_fin_lanes
    ADD CONSTRAINT entity_fin_lanes_pkey PRIMARY KEY (key);

-- constraint: entity_flow_lanes entity_flow_lanes_pkey
ALTER TABLE ONLY entity_flow_lanes
    ADD CONSTRAINT entity_flow_lanes_pkey PRIMARY KEY (key);

-- constraint: entity_people entity_people_pkey
ALTER TABLE ONLY entity_people
    ADD CONSTRAINT entity_people_pkey PRIMARY KEY (key);

-- constraint: entity_quota_providers entity_quota_providers_pkey
ALTER TABLE ONLY entity_quota_providers
    ADD CONSTRAINT entity_quota_providers_pkey PRIMARY KEY (key);

-- constraint: entity_settings entity_settings_pkey
ALTER TABLE ONLY entity_settings
    ADD CONSTRAINT entity_settings_pkey PRIMARY KEY (key);

-- constraint: entity_worker_patterns entity_worker_patterns_pkey
ALTER TABLE ONLY entity_worker_patterns
    ADD CONSTRAINT entity_worker_patterns_pkey PRIMARY KEY (priority);

-- constraint: entity_workers entity_workers_pkey
ALTER TABLE ONLY entity_workers
    ADD CONSTRAINT entity_workers_pkey PRIMARY KEY (label);

-- constraint: fin_ledger_events fin_ledger_events_pkey
ALTER TABLE ONLY fin_ledger_events
    ADD CONSTRAINT fin_ledger_events_pkey PRIMARY KEY (id);

-- constraint: fin_ledger fin_ledger_pkey
ALTER TABLE ONLY fin_ledger
    ADD CONSTRAINT fin_ledger_pkey PRIMARY KEY (id);

-- constraint: resource_events resource_events_pkey
ALTER TABLE ONLY resource_events
    ADD CONSTRAINT resource_events_pkey PRIMARY KEY (id);

-- constraint: resource_requests resource_requests_pkey
ALTER TABLE ONLY resource_requests
    ADD CONSTRAINT resource_requests_pkey PRIMARY KEY (id);

-- constraint: resources resources_pkey
ALTER TABLE ONLY resources
    ADD CONSTRAINT resources_pkey PRIMARY KEY (key);

-- constraint: schema_migrations schema_migrations_pkey
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'schema_migrations'::regclass
                 AND contype = 'p') THEN
    ALTER TABLE ONLY schema_migrations
        ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (file);
  END IF;
END $$;

-- index: agent_flow_events_at
CREATE INDEX agent_flow_events_at ON agent_flow_events USING btree (at);

-- index: agent_flow_events_item
CREATE INDEX agent_flow_events_item ON agent_flow_events USING btree (item, at);

-- index: agent_flow_events_lane_at
CREATE INDEX agent_flow_events_lane_at ON agent_flow_events USING btree (lane, at);

-- index: agent_flow_events_task
CREATE INDEX agent_flow_events_task ON agent_flow_events USING btree (task_id) WHERE (task_id IS NOT NULL);

-- index: agent_notes_open_q_idx
CREATE INDEX agent_notes_open_q_idx ON agent_notes USING btree (state) WHERE (state = 'question'::text);

-- index: agent_notes_project_idx
CREATE INDEX agent_notes_project_idx ON agent_notes USING btree (project, state);

-- index: agent_notes_task_idx
CREATE INDEX agent_notes_task_idx ON agent_notes USING btree (task_id, state);

-- index: agent_schedules_next_idx
CREATE INDEX agent_schedules_next_idx ON agent_schedules USING btree (next_run_at) WHERE (removed_at IS NULL);

-- index: agent_schedules_task_ids_idx
CREATE INDEX agent_schedules_task_ids_idx ON agent_schedules USING gin (task_ids);

-- index: agent_task_attachments_task
CREATE INDEX agent_task_attachments_task ON agent_task_attachments USING btree (task_id) WHERE (removed_at IS NULL);

-- index: agent_task_deps_on_idx
CREATE INDEX agent_task_deps_on_idx ON agent_task_deps USING btree (depends_on);

-- index: agent_task_events_kind_at
CREATE INDEX agent_task_events_kind_at ON agent_task_events USING btree (kind, at);

-- index: agent_tasks_due_idx
CREATE INDEX agent_tasks_due_idx ON agent_tasks USING btree (due_at) WHERE (due_at IS NOT NULL);

-- index: agent_tasks_project_idx
CREATE INDEX agent_tasks_project_idx ON agent_tasks USING btree (project, phase);

-- index: agent_tasks_queue_idx
CREATE INDEX agent_tasks_queue_idx ON agent_tasks USING btree (assignee, priority DESC, id) WHERE (status = 'queued'::text);

-- index: agent_tasks_scheduled_idx
CREATE INDEX agent_tasks_scheduled_idx ON agent_tasks USING btree (start_after) WHERE ((status = 'hold'::text) AND (hold_reason = 'scheduled'::text));

-- index: chat_messages_in_reply_to
CREATE INDEX chat_messages_in_reply_to ON chat_messages USING btree (in_reply_to) WHERE (in_reply_to IS NOT NULL);

-- index: chat_messages_receiver_read_status_idx
CREATE INDEX chat_messages_receiver_read_status_idx ON chat_messages USING btree (receiver, read_status);

-- index: entity_agents_one_main
CREATE UNIQUE INDEX entity_agents_one_main ON entity_agents USING btree ((true)) WHERE is_main;

-- index: entity_fin_lanes_one_other
CREATE UNIQUE INDEX entity_fin_lanes_one_other ON entity_fin_lanes USING btree ((true)) WHERE is_other;

-- index: entity_people_one_owner
CREATE UNIQUE INDEX entity_people_one_owner ON entity_people USING btree ((true)) WHERE (role = 'owner'::text);

-- index: fin_ledger_events_entry
CREATE INDEX fin_ledger_events_entry ON fin_ledger_events USING btree (entry_id, at);

-- index: idx_chat_messages_optimized
CREATE INDEX idx_chat_messages_optimized ON chat_messages USING btree (receiver, read_status, identifier);

-- index: idx_chat_messages_optimized_search
CREATE INDEX idx_chat_messages_optimized_search ON chat_messages USING btree (receiver, read_status, message_timestamp);

-- index: idx_chat_messages_receiver
CREATE INDEX idx_chat_messages_receiver ON chat_messages USING btree (receiver, read_status);

-- index: idx_chat_messages_receiver_read_status
CREATE INDEX idx_chat_messages_receiver_read_status ON chat_messages USING btree (receiver, read_status, message_timestamp);

-- index: resource_events_resource_at_idx
CREATE INDEX resource_events_resource_at_idx ON resource_events USING btree (resource, at);

-- index: resource_requests_one_holder
CREATE UNIQUE INDEX resource_requests_one_holder ON resource_requests USING btree (resource) WHERE (status = 'granted'::text);

-- index: resource_requests_one_per_task
CREATE UNIQUE INDEX resource_requests_one_per_task ON resource_requests USING btree (resource, task_id) WHERE ((task_id IS NOT NULL) AND (status = ANY (ARRAY['waiting'::text, 'granted'::text])));

-- index: resource_requests_resource_status_idx
CREATE INDEX resource_requests_resource_status_idx ON resource_requests USING btree (resource, status);

-- index: resource_requests_task_idx
CREATE INDEX resource_requests_task_idx ON resource_requests USING btree (task_id) WHERE (task_id IS NOT NULL);

-- trigger: agent_tasks agent_tasks_release_dependents
CREATE TRIGGER agent_tasks_release_dependents AFTER UPDATE OF status ON agent_tasks FOR EACH ROW WHEN (((new.status = 'done'::text) AND (old.status IS DISTINCT FROM new.status))) EXECUTE FUNCTION task_release_dependents();

-- trigger: chat_messages chat_messages_notify
CREATE TRIGGER chat_messages_notify AFTER INSERT ON chat_messages FOR EACH ROW EXECUTE FUNCTION chat_messages_notify();

-- trigger: chat_messages chat_messages_reply_fields
CREATE TRIGGER chat_messages_reply_fields BEFORE INSERT ON chat_messages FOR EACH ROW EXECUTE FUNCTION chat_messages_fill_reply_fields();

-- fk constraint: agent_flow_events agent_flow_events_lane_fk
ALTER TABLE ONLY agent_flow_events
    ADD CONSTRAINT agent_flow_events_lane_fk FOREIGN KEY (lane) REFERENCES entity_flow_lanes(key);

-- fk constraint: agent_notes agent_notes_project_fkey
ALTER TABLE ONLY agent_notes
    ADD CONSTRAINT agent_notes_project_fkey FOREIGN KEY (project) REFERENCES agent_projects(key);

-- fk constraint: agent_notes agent_notes_reply_to_fkey
ALTER TABLE ONLY agent_notes
    ADD CONSTRAINT agent_notes_reply_to_fkey FOREIGN KEY (reply_to) REFERENCES agent_notes(id);

-- fk constraint: agent_notes agent_notes_task_id_fkey
ALTER TABLE ONLY agent_notes
    ADD CONSTRAINT agent_notes_task_id_fkey FOREIGN KEY (task_id) REFERENCES agent_tasks(id) ON DELETE CASCADE;

-- fk constraint: agent_project_events agent_project_events_project_fkey
ALTER TABLE ONLY agent_project_events
    ADD CONSTRAINT agent_project_events_project_fkey FOREIGN KEY (project) REFERENCES agent_projects(key);

-- fk constraint: agent_task_attachments agent_task_attachments_task_id_fkey
ALTER TABLE ONLY agent_task_attachments
    ADD CONSTRAINT agent_task_attachments_task_id_fkey FOREIGN KEY (task_id) REFERENCES agent_tasks(id) ON DELETE CASCADE;

-- fk constraint: agent_task_deps agent_task_deps_depends_on_fkey
ALTER TABLE ONLY agent_task_deps
    ADD CONSTRAINT agent_task_deps_depends_on_fkey FOREIGN KEY (depends_on) REFERENCES agent_tasks(id);

-- fk constraint: agent_task_deps agent_task_deps_task_id_fkey
ALTER TABLE ONLY agent_task_deps
    ADD CONSTRAINT agent_task_deps_task_id_fkey FOREIGN KEY (task_id) REFERENCES agent_tasks(id) ON DELETE CASCADE;

-- fk constraint: agent_task_events agent_task_events_task_id_fkey
ALTER TABLE ONLY agent_task_events
    ADD CONSTRAINT agent_task_events_task_id_fkey FOREIGN KEY (task_id) REFERENCES agent_tasks(id);

-- fk constraint: agent_tasks agent_tasks_parent_id_fkey
ALTER TABLE ONLY agent_tasks
    ADD CONSTRAINT agent_tasks_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES agent_tasks(id);

-- fk constraint: agent_tasks agent_tasks_project_fkey
ALTER TABLE ONLY agent_tasks
    ADD CONSTRAINT agent_tasks_project_fkey FOREIGN KEY (project) REFERENCES agent_projects(key);

-- fk constraint: entity_agents entity_agents_host_key_fkey
ALTER TABLE ONLY entity_agents
    ADD CONSTRAINT entity_agents_host_key_fkey FOREIGN KEY (host_key) REFERENCES entity_agents(key);

-- fk constraint: entity_agents entity_agents_person_key_fkey
ALTER TABLE ONLY entity_agents
    ADD CONSTRAINT entity_agents_person_key_fkey FOREIGN KEY (person_key) REFERENCES entity_people(key);

-- fk constraint: entity_fin_lanes entity_fin_lanes_quota_provider_fkey
ALTER TABLE ONLY entity_fin_lanes
    ADD CONSTRAINT entity_fin_lanes_quota_provider_fkey FOREIGN KEY (quota_provider) REFERENCES entity_quota_providers(key);

-- fk constraint: entity_flow_lanes entity_flow_lanes_agent_key_fkey
ALTER TABLE ONLY entity_flow_lanes
    ADD CONSTRAINT entity_flow_lanes_agent_key_fkey FOREIGN KEY (agent_key) REFERENCES entity_agents(key);

-- fk constraint: entity_worker_patterns entity_worker_patterns_fin_lane_fkey
ALTER TABLE ONLY entity_worker_patterns
    ADD CONSTRAINT entity_worker_patterns_fin_lane_fkey FOREIGN KEY (fin_lane) REFERENCES entity_fin_lanes(key);

-- fk constraint: entity_workers entity_workers_agent_key_fkey
ALTER TABLE ONLY entity_workers
    ADD CONSTRAINT entity_workers_agent_key_fkey FOREIGN KEY (agent_key) REFERENCES entity_agents(key);

-- fk constraint: entity_workers entity_workers_fin_lane_fkey
ALTER TABLE ONLY entity_workers
    ADD CONSTRAINT entity_workers_fin_lane_fkey FOREIGN KEY (fin_lane) REFERENCES entity_fin_lanes(key);

-- fk constraint: fin_ledger_events fin_ledger_events_entry_id_fkey
ALTER TABLE ONLY fin_ledger_events
    ADD CONSTRAINT fin_ledger_events_entry_id_fkey FOREIGN KEY (entry_id) REFERENCES fin_ledger(id);

-- fk constraint: fin_ledger fin_ledger_project_fkey
ALTER TABLE ONLY fin_ledger
    ADD CONSTRAINT fin_ledger_project_fkey FOREIGN KEY (project) REFERENCES agent_projects(key);

-- fk constraint: resource_requests resource_requests_resource_fkey
ALTER TABLE ONLY resource_requests
    ADD CONSTRAINT resource_requests_resource_fkey FOREIGN KEY (resource) REFERENCES resources(key);

-- fk constraint: resource_requests resource_requests_task_id_fkey
ALTER TABLE ONLY resource_requests
    ADD CONSTRAINT resource_requests_task_id_fkey FOREIGN KEY (task_id) REFERENCES agent_tasks(id) ON DELETE SET NULL;

-- Grants (task 1656): rebuilt from the live ACLs for the generic and group roles of docs/ENTITIES.md
-- section d. Each role's block first revokes what the cluster's default privileges gave it, then grants exactly
-- the live set. A block is skipped with a NOTICE when the role does not exist (db/bootstrap_roles.sql creates
-- them; rerun the block by hand after creating a role late).

REVOKE ALL ON FUNCTION
  agent_flow_prune(integer),
  calendar_dated(timestamp with time zone,timestamp with time zone),
  calendar_done_daily(timestamp with time zone,timestamp with time zone),
  calendar_runs(timestamp with time zone,timestamp with time zone),
  fin_entry_add(text,jsonb),
  fin_entry_apply(fin_ledger,jsonb),
  fin_entry_edit(bigint,text,jsonb),
  fin_entry_end(bigint,text,date),
  fin_entry_invalid(fin_ledger),
  fin_entry_remove(bigint,text),
  fin_label_lane(text[]),
  fin_lane(text),
  fin_lane_from_text(text),
  note_add(text,text,text,bigint),
  note_answer(bigint,text,text),
  note_ask_new(text,text,text,bigint),
  note_delete(bigint,text),
  note_edit(bigint,text,text),
  note_ingest(bigint,text,text,bigint[]),
  note_question(bigint,text,text),
  note_restore(bigint,text),
  project_edit(text,text,jsonb,timestamp with time zone),
  res_effective_priority(resource_requests),
  res_end(bigint,text,text),
  res_expire_lapsed(text),
  res_grant_next(text),
  res_reap(),
  res_release(bigint,uuid,text),
  res_release_task(bigint,text),
  res_renew(bigint,uuid),
  res_request(text,text,text,text,bigint,integer,boolean,integer,text,integer),
  res_settle(text),
  res_take(text,text,text,text,text,bigint,integer,text,integer),
  res_view(bigint),
  schedule_sync(text,text,jsonb,text),
  task_attach(text,bigint,text,text,text,text,bigint,text,text,boolean),
  task_attach_prune(text,integer),
  task_attach_remove(bigint,text),
  task_attach_reviewed(bigint,text),
  task_cancel(bigint,text),
  task_close(bigint,text,text,text),
  task_cost(bigint,text,numeric,text),
  task_dep_add(bigint,text,bigint),
  task_dep_remove(bigint,text,bigint),
  task_edit(bigint,text,jsonb,timestamp with time zone),
  task_hold(bigint,text),
  task_plan(text,text,text,text,text,text,text,text[],text,bigint,bigint[],boolean,text,text,integer,integer),
  task_release(bigint,text,boolean),
  task_release_due(text),
  task_reopen(bigint,text,boolean),
  task_retry(bigint,text,text),
  task_schedule(bigint,text,jsonb),
  task_work_start(bigint,text,text),
  task_work_stop(bigint,text)
  FROM PUBLIC;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    RAISE NOTICE '000_baseline: role agents does not exist, its grants are skipped';
  ELSE
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM agents', current_schema());
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM agents', current_schema());
    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM agents', current_schema());
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO agents', current_schema());
    GRANT EXECUTE ON FUNCTION
      agent_flow_prune(integer),
      calendar_dated(timestamp with time zone,timestamp with time zone),
      calendar_done_daily(timestamp with time zone,timestamp with time zone),
      calendar_runs(timestamp with time zone,timestamp with time zone),
      fin_entry_add(text,jsonb),
      fin_entry_apply(fin_ledger,jsonb),
      fin_entry_edit(bigint,text,jsonb),
      fin_entry_end(bigint,text,date),
      fin_entry_invalid(fin_ledger),
      fin_entry_remove(bigint,text),
      fin_label_lane(text[]),
      fin_lane(text),
      fin_lane_from_text(text),
      note_add(text,text,text,bigint),
      note_answer(bigint,text,text),
      note_ask_new(text,text,text,bigint),
      note_delete(bigint,text),
      note_edit(bigint,text,text),
      note_ingest(bigint,text,text,bigint[]),
      note_question(bigint,text,text),
      note_restore(bigint,text),
      project_edit(text,text,jsonb,timestamp with time zone),
      res_effective_priority(resource_requests),
      res_grant_next(text),
      res_reap(),
      res_release(bigint,uuid,text),
      res_release_task(bigint,text),
      res_renew(bigint,uuid),
      res_request(text,text,text,text,bigint,integer,boolean,integer,text,integer),
      res_take(text,text,text,text,text,bigint,integer,text,integer),
      schedule_sync(text,text,jsonb,text),
      task_attach(text,bigint,text,text,text,text,bigint,text,text,boolean),
      task_attach_prune(text,integer),
      task_attach_remove(bigint,text),
      task_attach_reviewed(bigint,text),
      task_cancel(bigint,text),
      task_close(bigint,text,text,text),
      task_cost(bigint,text,numeric,text),
      task_dep_add(bigint,text,bigint),
      task_dep_remove(bigint,text,bigint),
      task_edit(bigint,text,jsonb,timestamp with time zone),
      task_hold(bigint,text),
      task_plan(text,text,text,text,text,text,text,text[],text,bigint,bigint[],boolean,text,text,integer,integer),
      task_release(bigint,text,boolean),
      task_release_due(text),
      task_reopen(bigint,text,boolean),
      task_retry(bigint,text,text),
      task_schedule(bigint,text,jsonb),
      task_time_text(timestamp with time zone),
      task_wait_reason(bigint),
      task_work_start(bigint,text,text),
      task_work_stop(bigint,text)
      TO agents;
    GRANT ALL ON SEQUENCE
      agent_flow_events_id_seq,
      agent_notes_id_seq,
      agent_project_events_id_seq,
      agent_task_attachments_id_seq,
      agent_task_events_id_seq,
      agent_tasks_id_seq,
      chat_messages_identifier_seq
      TO agents;
    GRANT ALL ON TABLE
      agent_comms_daily,
      agent_flow_events,
      agent_flow_items,
      agent_heartbeats,
      agent_liveness,
      agent_notes,
      agent_project_events,
      agent_project_progress,
      agent_projects,
      agent_task_activity,
      agent_task_attachments,
      agent_task_board,
      agent_task_dash,
      agent_task_deps,
      agent_task_events,
      agent_tasks,
      chat_messages
      TO agents;
    -- The maintenance privilege exists from PostgreSQL 17; before that the tables get the rest.
    IF current_setting('server_version_num')::int >= 170000 THEN
      GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE
        schema_migrations
        TO agents;
      GRANT MAINTAIN, SELECT ON TABLE
        agent_schedule_hosts,
        agent_schedules,
        fin_ledger,
        fin_ledger_events,
        fin_task_facts
        TO agents;
    ELSE
      GRANT DELETE, INSERT, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE
        schema_migrations
        TO agents;
      GRANT SELECT ON TABLE
        agent_schedule_hosts,
        agent_schedules,
        fin_ledger,
        fin_ledger_events,
        fin_task_facts
        TO agents;
    END IF;
    GRANT SELECT ON TABLE
      entity_agents,
      entity_fin_lanes,
      entity_flow_lanes,
      entity_people,
      entity_quota_providers,
      entity_settings,
      entity_worker_patterns,
      entity_workers,
      resource_board,
      resource_events,
      resource_queue,
      resources
      TO agents;
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    RAISE NOTICE '000_baseline: role agent_workers does not exist, its grants are skipped';
  ELSE
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM agent_workers', current_schema());
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM agent_workers', current_schema());
    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM agent_workers', current_schema());
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO agent_workers', current_schema());
    GRANT EXECUTE ON FUNCTION
      note_add(text,text,text,bigint),
      note_ask_new(text,text,text,bigint),
      note_ingest(bigint,text,text,bigint[]),
      task_attach(text,bigint,text,text,text,text,bigint,text,text,boolean),
      task_attach_remove(bigint,text),
      task_attach_reviewed(bigint,text),
      task_claim(text,text),
      task_cost(bigint,text,numeric,text),
      task_crashed(bigint,text,text),
      task_enqueue(text,text,text,text,text,text,integer,integer),
      task_finish(bigint,text,text,text,text,text),
      task_heartbeat(bigint,text,jsonb),
      task_reap(),
      task_start(bigint,text)
      TO agent_workers;
    GRANT SELECT, USAGE ON SEQUENCE
      agent_task_events_id_seq,
      agent_tasks_id_seq
      TO agent_workers;
    GRANT INSERT, SELECT, UPDATE ON TABLE
      agent_task_deps,
      agent_task_events,
      agent_tasks
      TO agent_workers;
    GRANT SELECT ON TABLE
      agent_notes,
      agent_project_progress,
      agent_projects,
      agent_task_activity,
      agent_task_attachments,
      agent_task_board,
      agent_task_dash,
      entity_agents,
      entity_fin_lanes,
      entity_flow_lanes,
      entity_people,
      entity_quota_providers,
      entity_settings,
      entity_worker_patterns,
      entity_workers
      TO agent_workers;
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lease_users') THEN
    RAISE NOTICE '000_baseline: role lease_users does not exist, its grants are skipped';
  ELSE
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM lease_users', current_schema());
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM lease_users', current_schema());
    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM lease_users', current_schema());
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO lease_users', current_schema());
    GRANT EXECUTE ON FUNCTION
      res_effective_priority(resource_requests),
      res_release(bigint,uuid,text),
      res_renew(bigint,uuid),
      res_request(text,text,text,text,bigint,integer,boolean,integer,text,integer),
      res_take(text,text,text,text,text,bigint,integer,text,integer)
      TO lease_users;
    GRANT SELECT ON TABLE
      resource_board,
      resource_events,
      resource_queue,
      resources
      TO lease_users;
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_app') THEN
    RAISE NOTICE '000_baseline: role taskdesk_app does not exist, its grants are skipped';
  ELSE
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM taskdesk_app', current_schema());
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM taskdesk_app', current_schema());
    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM taskdesk_app', current_schema());
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO taskdesk_app', current_schema());
    GRANT EXECUTE ON FUNCTION
      calendar_dated(timestamp with time zone,timestamp with time zone),
      calendar_done_daily(timestamp with time zone,timestamp with time zone),
      calendar_runs(timestamp with time zone,timestamp with time zone),
      fin_label_lane(text[]),
      fin_lane(text),
      fin_lane_from_text(text),
      note_add(text,text,text,bigint),
      note_answer(bigint,text,text),
      note_delete(bigint,text),
      note_edit(bigint,text,text),
      note_ingest(bigint,text,text,bigint[]),
      note_question(bigint,text,text),
      note_restore(bigint,text),
      project_edit(text,text,jsonb,timestamp with time zone),
      res_effective_priority(resource_requests),
      res_release(bigint,uuid,text),
      res_take(text,text,text,text,text,bigint,integer,text,integer),
      task_attach(text,bigint,text,text,text,text,bigint,text,text,boolean),
      task_attach_prune(text,integer),
      task_cancel(bigint,text),
      task_close(bigint,text,text,text),
      task_cost(bigint,text,numeric,text),
      task_dep_add(bigint,text,bigint),
      task_dep_remove(bigint,text,bigint),
      task_edit(bigint,text,jsonb,timestamp with time zone),
      task_hold(bigint,text),
      task_plan(text,text,text,text,text,text,text,text[],text,bigint,bigint[],boolean,text,text,integer,integer),
      task_release(bigint,text,boolean),
      task_reopen(bigint,text,boolean),
      task_retry(bigint,text,text),
      task_work_start(bigint,text,text),
      task_work_stop(bigint,text)
      TO taskdesk_app;
    GRANT USAGE ON SEQUENCE
      agent_task_attachments_id_seq
      TO taskdesk_app;
    GRANT SELECT ON TABLE
      agent_flow_events,
      agent_flow_items,
      agent_heartbeats,
      agent_notes,
      agent_project_events,
      agent_project_progress,
      agent_projects,
      agent_schedule_hosts,
      agent_schedules,
      agent_task_activity,
      agent_task_attachments,
      agent_task_dash,
      agent_task_deps,
      agent_task_events,
      agent_tasks,
      entity_agents,
      entity_fin_lanes,
      entity_flow_lanes,
      entity_people,
      entity_quota_providers,
      entity_settings,
      entity_worker_patterns,
      entity_workers,
      fin_ledger,
      fin_ledger_events,
      fin_task_facts,
      resource_board,
      resource_events,
      resource_queue,
      resources
      TO taskdesk_app;
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_ro') THEN
    RAISE NOTICE '000_baseline: role grafana_ro does not exist, its grants are skipped';
  ELSE
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM grafana_ro', current_schema());
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM grafana_ro', current_schema());
    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM grafana_ro', current_schema());
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO grafana_ro', current_schema());
    GRANT EXECUTE ON FUNCTION
      calendar_dated(timestamp with time zone,timestamp with time zone),
      calendar_done_daily(timestamp with time zone,timestamp with time zone),
      calendar_runs(timestamp with time zone,timestamp with time zone),
      fin_label_lane(text[]),
      fin_lane(text),
      fin_lane_from_text(text),
      res_effective_priority(resource_requests)
      TO grafana_ro;
    GRANT SELECT ON TABLE
      agent_comms_daily,
      agent_flow_events,
      agent_flow_items,
      agent_liveness,
      agent_project_progress,
      agent_projects,
      agent_schedule_hosts,
      agent_schedules,
      agent_task_activity,
      agent_task_attachments,
      agent_task_board,
      agent_task_dash,
      entity_agents,
      entity_fin_lanes,
      entity_flow_lanes,
      entity_people,
      entity_quota_providers,
      entity_settings,
      entity_worker_patterns,
      entity_workers,
      fin_ledger,
      fin_ledger_events,
      fin_task_facts,
      resource_board,
      resource_events,
      resource_queue,
      resources
      TO grafana_ro;
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_inbox') THEN
    RAISE NOTICE '000_baseline: role agent_inbox does not exist, its grants are skipped';
  ELSE
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM agent_inbox', current_schema());
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM agent_inbox', current_schema());
    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA %I FROM agent_inbox', current_schema());
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO agent_inbox', current_schema());
    GRANT EXECUTE ON FUNCTION
      res_effective_priority(resource_requests)
      TO agent_inbox;
    GRANT USAGE ON SEQUENCE
      agent_task_events_id_seq,
      chat_messages_identifier_seq
      TO agent_inbox;
    GRANT INSERT, SELECT ON TABLE
      agent_task_events,
      chat_messages
      TO agent_inbox;
    GRANT INSERT, SELECT, UPDATE ON TABLE
      agent_heartbeats
      TO agent_inbox;
    GRANT SELECT ON TABLE
      agent_comms_daily,
      agent_liveness,
      agent_notes,
      agent_project_events,
      agent_project_progress,
      agent_projects,
      agent_task_activity,
      agent_task_board,
      agent_task_dash,
      agent_task_deps,
      agent_tasks,
      entity_agents,
      entity_fin_lanes,
      entity_flow_lanes,
      entity_people,
      entity_quota_providers,
      entity_settings,
      entity_worker_patterns,
      entity_workers
      TO agent_inbox;
    GRANT UPDATE (last_action_taken, read_status) ON TABLE chat_messages TO agent_inbox;
  END IF;
END $$;
