-- 057_run_usage.sql (task 2905): usage of every attempt under the account that paid for it.
-- One row per attempt that reached a model, written through run_usage_set. agent_task_runs keeps describing
-- the attempt that counted. Unknown values stay NULL: nothing is guessed or defaulted. Safe to apply twice.

CREATE TABLE IF NOT EXISTS agent_task_run_usage (
    run_id               bigint NOT NULL REFERENCES agent_task_runs(id) ON DELETE CASCADE,
    seq                  integer NOT NULL CHECK (seq >= 1),
    way                  text,
    model                text,
    thinking             text,
    quota_pool           text,
    status               text,
    secs                 bigint,
    tokens_input         bigint,
    tokens_output        bigint,
    tokens_cache_read    bigint,
    tokens_cache_write   bigint,
    cost_usd             numeric,
    CONSTRAINT agent_task_run_usage_pk PRIMARY KEY (run_id, seq),
    CONSTRAINT agent_task_run_usage_tokens_check
        CHECK (coalesce(tokens_input, 0) >= 0
           AND coalesce(tokens_output, 0) >= 0
           AND coalesce(tokens_cache_read, 0) >= 0
           AND coalesce(tokens_cache_write, 0) >= 0)
);

COMMENT ON TABLE agent_task_run_usage IS
  'One row per attempt of a run that reached a model (task 2905). NULL = not known. Written only by run_usage_set.';
COMMENT ON COLUMN agent_task_run_usage.run_id IS
  'The agent_task_runs row this attempt belongs to.';
COMMENT ON COLUMN agent_task_run_usage.seq IS
  'Order in which the attempts ran, from 1.';
COMMENT ON COLUMN agent_task_run_usage.way IS
  'claude-code, antigravity or hermes (local model); NULL when not known.';
COMMENT ON COLUMN agent_task_run_usage.model IS
  'The model used, or NULL when not known.';
COMMENT ON COLUMN agent_task_run_usage.thinking IS
  'Thinking level of the attempt, or NULL.';
COMMENT ON COLUMN agent_task_run_usage.quota_pool IS
  'The subscription pool that paid (quota planner pool name); NULL for a local model or when not known.';
COMMENT ON COLUMN agent_task_run_usage.status IS
  'How the attempt ended, as the writer saw it (free text, like agent_task_runs.result).';
COMMENT ON COLUMN agent_task_run_usage.secs IS
  'Seconds the attempt ran, or NULL.';
COMMENT ON COLUMN agent_task_run_usage.tokens_input IS
  'Input tokens, or NULL when not known. Never negative.';
COMMENT ON COLUMN agent_task_run_usage.tokens_output IS
  'Output tokens, or NULL when not known. Never negative.';
COMMENT ON COLUMN agent_task_run_usage.tokens_cache_read IS
  'Cache read tokens, or NULL when not known. Never negative.';
COMMENT ON COLUMN agent_task_run_usage.tokens_cache_write IS
  'Cache write tokens, or NULL when not known. Never negative.';
COMMENT ON COLUMN agent_task_run_usage.cost_usd IS
  'Cost in US dollars, or NULL when not known.';

-- Replace all usage rows of a run: a second call with the same list gives no duplicates, a bad row keeps the old list.
-- p_rows is an array of {way, model, thinking, quota_pool, status, secs,
--   tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, cost_usd}.
-- Returns the count of rows inserted. Raises if the run does not exist.
CREATE OR REPLACE FUNCTION run_usage_set(p_run bigint, p_actor text, p_rows jsonb) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_count integer;
BEGIN
  -- the lock keeps two writers of one run from colliding on the primary key
  PERFORM 1 FROM agent_task_runs WHERE id = p_run FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'run_usage_set: run % does not exist', p_run;
  END IF;

  DELETE FROM agent_task_run_usage WHERE run_id = p_run;
  INSERT INTO agent_task_run_usage
    (run_id, seq, way, model, thinking, quota_pool, status, secs,
     tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, cost_usd)
  SELECT p_run, e.seq,
         nullif(e.r->>'way', ''), nullif(e.r->>'model', ''), nullif(e.r->>'thinking', ''),
         nullif(e.r->>'quota_pool', ''), nullif(e.r->>'status', ''), (e.r->>'secs')::bigint,
         (e.r->>'tokens_input')::bigint, (e.r->>'tokens_output')::bigint,
         (e.r->>'tokens_cache_read')::bigint, (e.r->>'tokens_cache_write')::bigint, (e.r->>'cost_usd')::numeric
    FROM jsonb_array_elements(p_rows) WITH ORDINALITY AS e(r, seq);
  GET DIAGNOSTICS v_count = ROW_COUNT;
  RETURN v_count;
END $$;

REVOKE ALL ON FUNCTION run_usage_set(bigint, text, jsonb) FROM PUBLIC;

-- Writers use the function; the table is read-only to everyone else.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE agent_task_run_usage TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION run_usage_set(bigint,text,jsonb) TO %I', r);
    END IF;
  END LOOP;
END $$;
