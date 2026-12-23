-- 038_agent_task_runs.sql (task 2171): one row per run of a task, written by run_begin / run_end.
-- A run is one attempt by one worker on one machine. Unknown values stay NULL: nothing is guessed or defaulted.
-- Writers (code7): the dispatcher, the Antigravity worker, the Claude Code launch scripts, through `agent-task run-begin|run-end`.
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS agent_task_runs (
    id                 bigserial PRIMARY KEY,
    task_id            bigint NOT NULL REFERENCES agent_tasks(id) ON UPDATE CASCADE ON DELETE CASCADE,
    attempt            integer,                 -- agent_tasks.attempt when the run began
    worker             text,                    -- entity_workers label that did the run
    machine            text,                    -- host the run was on
    started_at         timestamptz NOT NULL DEFAULT now(),
    ended_at           timestamptz,
    result             text,                    -- done, blocked, failed, crashed, ... as the writer saw it; NULL while running
    worker_reason      text,                    -- why this worker (agent_tasks.progress.lane_reason when the writer gave none)
    load_cpu_pct       numeric(5,1),            -- machine load at start
    load_mem_pct       numeric(5,1),
    load_gpu_pct       numeric(5,1),
    other_work         jsonb,                   -- other things running on the machine at start (list)
    suggested_model    text,                    -- from the task row (task 2177), only when it has them
    suggested_thinking text,
    used_model         text,
    used_thinking      text,
    tokens_input       bigint,
    tokens_output      bigint,
    tokens_cache_read  bigint,
    tokens_cache_write bigint,
    quota_pool         text,                    -- the subscription pool the run draws on (quota planner pool name)
    quota_before       jsonb,                   -- {pool: used %} when the run began
    quota_after        jsonb,                   -- {pool: used %} when it ended
    quota_shared       boolean,                 -- another run on quota_pool overlapped: the change is not this run's alone
    rework             boolean,                 -- NULL until the run ended
    rework_kind        text,                    -- changes_requested, escalated, retry
    recorded_by        text,
    CONSTRAINT agent_task_runs_rework_kind_check
        CHECK (rework_kind IS NULL OR rework_kind IN ('changes_requested', 'escalated', 'retry')),
    CONSTRAINT agent_task_runs_pct_check
        CHECK ((load_cpu_pct IS NULL OR load_cpu_pct BETWEEN 0 AND 100)
           AND (load_mem_pct IS NULL OR load_mem_pct BETWEEN 0 AND 100)
           AND (load_gpu_pct IS NULL OR load_gpu_pct BETWEEN 0 AND 100)),
    CONSTRAINT agent_task_runs_tokens_check
        CHECK (coalesce(tokens_input, 0) >= 0 AND coalesce(tokens_output, 0) >= 0
           AND coalesce(tokens_cache_read, 0) >= 0 AND coalesce(tokens_cache_write, 0) >= 0)
);

CREATE INDEX IF NOT EXISTS agent_task_runs_task_idx ON agent_task_runs (task_id, started_at);
CREATE INDEX IF NOT EXISTS agent_task_runs_open_idx ON agent_task_runs (quota_pool) WHERE ended_at IS NULL;

COMMENT ON TABLE agent_task_runs IS
  'One row per run of a task (task 2171). NULL = not known. Written only by run_begin / run_end.';
COMMENT ON COLUMN agent_task_runs.quota_shared IS
  'true when another run on the same quota_pool overlapped this one: the tokens are this run''s own, the quota change is shared.';
COMMENT ON COLUMN agent_task_runs.rework IS
  'true when the task needed rework: a child review row with VERDICT: CHANGES, an escalated_from link, or attempt > 1.';

-- The kind of rework the task row shows right now, or NULL. Review verdicts arrive after the run ends,
-- so run_rework_refresh re-evaluates later.
CREATE OR REPLACE FUNCTION run_rework_kind(p_task bigint, p_attempt integer) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
  SELECT CASE
    WHEN EXISTS (SELECT 1 FROM agent_tasks c
                  WHERE c.parent_id = p_task AND c.result ~* '\mVERDICT\s*:?\s*CHANGES\M') THEN 'changes_requested'
    WHEN (SELECT t.progress->>'escalated_from' ~ '^[0-9]{1,18}$' FROM agent_tasks t WHERE t.id = p_task) THEN 'escalated'
    WHEN coalesce(p_attempt, 0) > 1 THEN 'retry'
  END
$$;

CREATE OR REPLACE FUNCTION run_begin(p_task bigint, p_actor text, p_worker text, p_machine text,
                                     p_facts jsonb DEFAULT '{}'::jsonb) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  t agent_tasks;
  tj jsonb;
  f jsonb := coalesce(p_facts, '{}'::jsonb);
  v_id bigint;
BEGIN
  SELECT * INTO t FROM agent_tasks WHERE id = p_task;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'run_begin: task % does not exist', p_task;
  END IF;
  tj := to_jsonb(t);  -- suggested_model / suggested_thinking arrive with task 2177: read when present, else NULL
  INSERT INTO agent_task_runs (task_id, attempt, worker, machine, worker_reason,
                               load_cpu_pct, load_mem_pct, load_gpu_pct, other_work,
                               suggested_model, suggested_thinking, used_model, used_thinking,
                               quota_pool, quota_before, recorded_by)
  VALUES (p_task, t.attempt, coalesce(p_worker, t.worker), p_machine,
          coalesce(nullif(f->>'worker_reason', ''), nullif(t.progress->>'lane_reason', '')),
          (f->>'load_cpu_pct')::numeric, (f->>'load_mem_pct')::numeric, (f->>'load_gpu_pct')::numeric,
          f->'other_work',
          nullif(tj->>'suggested_model', ''), nullif(tj->>'suggested_thinking', ''),
          nullif(f->>'used_model', ''), nullif(f->>'used_thinking', ''),
          nullif(f->>'quota_pool', ''), f->'quota_before', p_actor)
  RETURNING id INTO v_id;
  -- a retry or a follow-up run on the same task may now show rework for the earlier runs too
  PERFORM run_rework_refresh(p_task);
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION run_end(p_run bigint, p_actor text, p_result text,
                                   p_facts jsonb DEFAULT '{}'::jsonb) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  r agent_task_runs;
  f jsonb := coalesce(p_facts, '{}'::jsonb);
  v_end timestamptz := now();
  v_shared boolean;
  v_kind text;
BEGIN
  SELECT * INTO r FROM agent_task_runs WHERE id = p_run AND ended_at IS NULL FOR UPDATE;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  -- Overlap on one subscription: another run on the same pool that started before this one ended and has
  -- not ended before this one began. Stale open rows (over a day old) are crashed writers, not overlap.
  IF f ? 'quota_pool' THEN
    r.quota_pool := nullif(f->>'quota_pool', '');  -- the pool really used (a lane may have fallen back to a local model)
  END IF;
  IF r.quota_pool IS NOT NULL THEN
    SELECT EXISTS (SELECT 1 FROM agent_task_runs o
                    WHERE o.quota_pool = r.quota_pool AND o.id <> r.id
                      AND o.started_at < v_end AND coalesce(o.ended_at, v_end) > r.started_at
                      AND (o.ended_at IS NOT NULL OR o.started_at > v_end - interval '1 day'))
      INTO v_shared;
  END IF;
  v_kind := run_rework_kind(r.task_id, r.attempt);
  UPDATE agent_task_runs SET
      ended_at = v_end,
      result = p_result,
      worker = coalesce(nullif(f->>'worker', ''), worker),
      quota_pool = CASE WHEN f ? 'quota_pool' THEN nullif(f->>'quota_pool', '') ELSE quota_pool END,
      used_model = coalesce(nullif(f->>'used_model', ''), used_model),
      used_thinking = coalesce(nullif(f->>'used_thinking', ''), used_thinking),
      tokens_input = coalesce((f->>'tokens_input')::bigint, tokens_input),
      tokens_output = coalesce((f->>'tokens_output')::bigint, tokens_output),
      tokens_cache_read = coalesce((f->>'tokens_cache_read')::bigint, tokens_cache_read),
      tokens_cache_write = coalesce((f->>'tokens_cache_write')::bigint, tokens_cache_write),
      quota_after = coalesce(f->'quota_after', quota_after),
      quota_shared = v_shared,
      rework = (v_kind IS NOT NULL),
      rework_kind = v_kind,
      recorded_by = coalesce(p_actor, recorded_by)
    WHERE id = p_run;
  -- the overlapping runs share the quota change too
  IF v_shared THEN
    UPDATE agent_task_runs o SET quota_shared = true
     WHERE o.quota_pool = r.quota_pool AND o.id <> r.id
       AND o.started_at < v_end AND coalesce(o.ended_at, v_end) > r.started_at
       AND (o.ended_at IS NOT NULL OR o.started_at > v_end - interval '1 day')
       AND o.quota_shared IS DISTINCT FROM true;
  END IF;
  -- this run may be the review of its parent task: its verdict decides whether the parent's runs needed rework
  PERFORM run_rework_refresh(t.parent_id) FROM agent_tasks t WHERE t.id = r.task_id AND t.parent_id IS NOT NULL;
  RETURN true;
END $$;

-- Re-evaluate rework for the finished runs of a task (a review that asks for changes arrives after the run).
CREATE OR REPLACE FUNCTION run_rework_refresh(p_task bigint) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  n integer := 0;
  r record;
  k text;
BEGIN
  FOR r IN SELECT id, attempt, rework_kind FROM agent_task_runs WHERE task_id = p_task AND ended_at IS NOT NULL LOOP
    k := run_rework_kind(p_task, r.attempt);
    IF k IS DISTINCT FROM r.rework_kind THEN
      UPDATE agent_task_runs SET rework_kind = k, rework = (k IS NOT NULL) WHERE id = r.id;
      n := n + 1;
    END IF;
  END LOOP;
  RETURN n;
END $$;

REVOKE ALL ON FUNCTION run_begin(bigint, text, text, text, jsonb), run_end(bigint, text, text, jsonb),
  run_rework_refresh(bigint), run_rework_kind(bigint, integer) FROM PUBLIC;

-- Writers use the functions; the table is read-only to everyone else. A role that does not exist is skipped.
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE agent_task_runs TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION run_begin(bigint, text, text, text, jsonb), '
                     'run_end(bigint, text, text, jsonb), run_rework_refresh(bigint), run_rework_kind(bigint, integer) TO %I', r);
    END IF;
  END LOOP;
END $$;
