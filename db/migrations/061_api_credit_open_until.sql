-- 061_api_credit_open_until.sql (task 2981): open_until gate on api_credit_config and api_credit_set() setter.
-- Safe to apply twice.

ALTER TABLE api_credit_config
    ADD COLUMN IF NOT EXISTS open_until timestamptz,
    ADD COLUMN IF NOT EXISTS updated_at timestamptz,
    ADD COLUMN IF NOT EXISTS updated_by text;

COMMENT ON COLUMN api_credit_config.open_until IS
  'Credit is open for new runs until this time (UTC); NULL = closed.';
COMMENT ON COLUMN api_credit_config.updated_at IS
  'When api_credit_set last updated this row.';
COMMENT ON COLUMN api_credit_config.updated_by IS
  'Actor passed to api_credit_set on the last update.';

-- The current cycle. closed is also true when open_until is NULL or <= now().
CREATE OR REPLACE FUNCTION api_credit_status() RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  c        api_credit_config;
  v_cycle  record;
  v_used   numeric;
  v_from   timestamptz;
  v_to     timestamptz;
BEGIN
  SELECT * INTO c FROM api_credit_config;
  IF NOT FOUND OR c.cycle_day IS NULL THEN
    RETURN jsonb_build_object('configured', false);
  END IF;
  SELECT * INTO v_cycle FROM api_credit_cycle(c.cycle_day, (now() AT TIME ZONE 'UTC')::date);
  SELECT coalesce(sum(coalesce(r.cost_usd, r.reserved_usd)), 0) INTO v_used
    FROM api_credit_runs r WHERE r.cycle_start = v_cycle.cycle_start;
  v_from := v_cycle.cycle_start::timestamp AT TIME ZONE 'UTC';
  v_to := v_cycle.cycle_end::timestamp AT TIME ZONE 'UTC';
  RETURN jsonb_build_object(
    'configured', true,
    'cycle_start', extract(epoch FROM v_from)::bigint,
    'cycle_end', extract(epoch FROM v_to)::bigint,
    'limit_usd', c.limit_usd,
    'used_usd', v_used,
    'open_until', extract(epoch FROM c.open_until)::bigint,
    'closed', EXISTS (SELECT 1 FROM api_credit_closed x WHERE x.cycle_start = v_cycle.cycle_start)
              OR c.open_until IS NULL OR c.open_until <= now(),
    'behind', v_used < c.limit_usd * extract(epoch FROM now() - v_from) / extract(epoch FROM v_to - v_from));
END $$;

-- Reserve p_amount for a run that may take p_ttl_s seconds. -> {"id": n} or {"id": null, "why": "..."}.
CREATE OR REPLACE FUNCTION api_credit_reserve(p_actor text, p_host text, p_task bigint, p_amount numeric, p_ttl_s integer)
    RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  c       api_credit_config;
  s       jsonb;
  v_id    bigint;
  v_cycle record;
BEGIN
  IF p_amount IS NULL OR NOT (p_amount > 0 AND p_amount < 'Infinity') OR p_ttl_s IS NULL OR p_ttl_s <= 0 THEN
    RAISE EXCEPTION 'api_credit_reserve: amount and timeout must be positive numbers';
  END IF;
  SELECT * INTO c FROM api_credit_config FOR UPDATE;
  UPDATE api_credit_runs SET cost_usd = reserved_usd, booked_at = now(), booked_by = 'timeout'
   WHERE booked_at IS NULL AND expires_at <= now();
  s := api_credit_status();
  IF NOT (s->>'configured')::boolean THEN
    RETURN jsonb_build_object('id', NULL, 'why', 'the billing cycle start day is not set');
  END IF;
  SELECT * INTO v_cycle FROM api_credit_cycle(c.cycle_day, (now() AT TIME ZONE 'UTC')::date);
  IF EXISTS (SELECT 1 FROM api_credit_closed x WHERE x.cycle_start = v_cycle.cycle_start) THEN
    RETURN jsonb_build_object('id', NULL, 'why', 'the credit is used up for this cycle');
  END IF;
  IF c.open_until IS NULL THEN
    RETURN jsonb_build_object('id', NULL, 'why', 'the credit is not open');
  END IF;
  IF now() + make_interval(secs => p_ttl_s) > c.open_until THEN
    RETURN jsonb_build_object('id', NULL, 'why', format('the run could go on after the credit closes at %s',
                              to_char(c.open_until AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS" UTC"')));
  END IF;
  IF (s->>'used_usd')::numeric + p_amount > c.limit_usd THEN
    RETURN jsonb_build_object('id', NULL, 'why', format('budget: %s of %s USD used or reserved, a run needs %s',
                              s->>'used_usd', c.limit_usd, p_amount));
  END IF;
  INSERT INTO api_credit_runs (cycle_start, actor, host, task_id, reserved_usd, expires_at)
  VALUES (v_cycle.cycle_start, p_actor, p_host, p_task, p_amount, now() + make_interval(secs => p_ttl_s))
  RETURNING id INTO v_id;
  RETURN jsonb_build_object('id', v_id);
END $$;

-- Update api_credit_config safely. Keys: cycle_day, limit_usd, open_until.
CREATE OR REPLACE FUNCTION api_credit_set(p_actor text, p_set jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  c            api_credit_config;
  v_key        text;
  v_cycle_day  integer;
  v_limit_usd  numeric;
  v_open_until timestamptz;
  v_cycle      record;
  v_cycle_end  timestamptz;
BEGIN
  IF p_set IS NULL OR jsonb_typeof(p_set) <> 'object' THEN
    RAISE EXCEPTION 'api_credit_set: p_set must be a jsonb object';
  END IF;
  FOR v_key IN SELECT jsonb_object_keys(p_set) LOOP
    IF v_key NOT IN ('cycle_day', 'limit_usd', 'open_until') THEN
      RAISE EXCEPTION 'api_credit_set: unknown key: %', v_key;
    END IF;
  END LOOP;

  SELECT * INTO c FROM api_credit_config FOR UPDATE;

  IF p_set ? 'cycle_day' THEN
    IF p_set->'cycle_day' = 'null'::jsonb THEN
      v_cycle_day := NULL;
    ELSE
      v_cycle_day := (p_set->>'cycle_day')::integer;
    END IF;
  ELSE
    v_cycle_day := c.cycle_day;
  END IF;

  IF p_set ? 'limit_usd' THEN
    IF p_set->'limit_usd' = 'null'::jsonb THEN
      RAISE EXCEPTION 'api_credit_set: limit_usd cannot be null';
    ELSE
      v_limit_usd := (p_set->>'limit_usd')::numeric;
    END IF;
  ELSE
    v_limit_usd := c.limit_usd;
  END IF;

  IF v_limit_usd IS NULL OR NOT (v_limit_usd >= 0 AND v_limit_usd <= 95) THEN
    RAISE EXCEPTION 'api_credit_set: limit_usd must be between 0 and 95';
  END IF;

  IF p_set ? 'open_until' THEN
    IF p_set->'open_until' = 'null'::jsonb THEN
      v_open_until := NULL;
    ELSE
      v_open_until := (p_set->>'open_until')::timestamptz;
    END IF;
  ELSE
    v_open_until := c.open_until;
  END IF;

  IF v_open_until IS NOT NULL THEN
    IF v_cycle_day IS NULL THEN
      RAISE EXCEPTION 'api_credit_set: cannot set open_until without cycle_day';
    END IF;
    SELECT * INTO v_cycle FROM api_credit_cycle(v_cycle_day, (now() AT TIME ZONE 'UTC')::date);
    v_cycle_end := v_cycle.cycle_end::timestamp AT TIME ZONE 'UTC';
    IF v_open_until > v_cycle_end THEN
      RAISE EXCEPTION 'api_credit_set: open_until (%) is past the end of the current cycle (%)',
        v_open_until, v_cycle_end;
    END IF;
  END IF;

  UPDATE api_credit_config
     SET cycle_day  = v_cycle_day,
         limit_usd  = v_limit_usd,
         open_until = v_open_until,
         updated_at = now(),
         updated_by = p_actor;

  RETURN api_credit_status();
END $$;

REVOKE ALL ON FUNCTION api_credit_set(text, jsonb) FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_workers') THEN
    REVOKE ALL ON FUNCTION api_credit_set(text, jsonb) FROM agent_workers;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION api_credit_set(text, jsonb) TO agents;
  ELSE
    RAISE NOTICE 'role agents does not exist; grant skipped';
  END IF;
END $$;
