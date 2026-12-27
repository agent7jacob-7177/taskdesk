-- 057_run_usage.sql (task 2905): usage of every attempt under the account that paid for it.
-- Stores one row per way (claude-code, antigravity, hermes) that reached a model.
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS agent_task_run_usage (
    run_id               bigint NOT NULL REFERENCES agent_task_runs(id) ON DELETE CASCADE,
    seq                  integer NOT NULL CHECK (seq >= 1),
    way                  text NOT NULL,
    model                text,
    thinking             text,
    quota_pool           text,
    status               text NOT NULL,
    secs                 bigint,
    tokens_input         bigint,
    tokens_output        bigint,
    tokens_cache_read    bigint,
    tokens_cache_write   bigint,
    cost_usd             numeric(10,6),
    CONSTRAINT agent_task_run_usage_pk PRIMARY KEY (run_id, seq),
    CONSTRAINT agent_task_run_usage_tokens_check
        CHECK (coalesce(tokens_input, 0) >= 0
           AND coalesce(tokens_output, 0) >= 0
           AND coalesce(tokens_cache_read, 0) >= 0
           AND coalesce(tokens_cache_write, 0) >= 0),
    CONSTRAINT agent_task_run_usage_status_check
        CHECK (status IN ('started', 'skipped', 'ERROR', 'SUCCESS', 'cancelled', 'timeout', 'crashed'))
);

COMMENT ON TABLE agent_task_run_usage IS
  'One row per attempt of a run, from the worker ledger (task 2905). NULL = not known. The counted run is the last seq.';
COMMENT ON COLUMN agent_task_run_usage.run_id IS
  'The agent_task_runs row this attempt belongs to.';
COMMENT ON COLUMN agent_task_run_usage.seq IS
  'Order of attempts: 1 = first model call, 2 = second, etc.';
COMMENT ON COLUMN agent_task_run_usage.way IS
  'claude-code, antigravity, or hermes.';
COMMENT ON COLUMN agent_task_run_usage.model IS
  'The model used, or NULL when not known.';
COMMENT ON COLUMN agent_task_run_usage.thinking IS
  'Thinking level (none, low, medium, high, xhigh), or NULL.';
COMMENT ON COLUMN agent_task_run_usage.quota_pool IS
  'The subscription pool (claude_max, antigravity_claude_gpt, antigravity_gemini), or NULL for local.';
COMMENT ON COLUMN agent_task_run_usage.status IS
  'started, skipped, ERROR, SUCCESS, cancelled, timeout, crashed.';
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

-- Replace all usage rows for a run in one atomic block.
-- p_rows is an array of {way, model, thinking, quota_pool, status, secs,
--   tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, cost_usd}.
-- Returns the count of rows inserted. Raises if the run does not exist.
CREATE OR REPLACE FUNCTION run_usage_set(p_run bigint, p_actor text, p_rows jsonb) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_count integer := 0;
  v_row jsonb;
  v_seq integer;
BEGIN
  -- Verify the run exists
  IF NOT EXISTS (SELECT 1 FROM agent_task_runs WHERE id = p_run) THEN
    RAISE EXCEPTION 'run_usage_set: run % does not exist', p_run;
  END IF;

  -- Delete existing rows for this run (if any)
  DELETE FROM agent_task_run_usage WHERE run_id = p_run;

  -- Insert new rows in order
  FOR i IN 0 .. jsonb_array_length(p_rows) - 1 LOOP
    v_row := p_rows->i;
    v_seq := i + 1;
    INSERT INTO agent_task_run_usage
      (run_id, seq, way, model, thinking, quota_pool, status, secs,
       tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, cost_usd)
    VALUES
      (p_run, v_seq,
       v_row->>'way',
       nullif(v_row->>'model', ''),
       nullif(v_row->>'thinking', ''),
       nullif(v_row->>'quota_pool', ''),
       v_row->>'status',
       (v_row->>'secs')::bigint,
       (v_row->>'tokens_input')::bigint,
       (v_row->>'tokens_output')::bigint,
       (v_row->>'tokens_cache_read')::bigint,
       (v_row->>'tokens_cache_write')::bigint,
       (v_row->>'cost_usd')::numeric);
    v_count := v_count + 1;
  END LOOP;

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
