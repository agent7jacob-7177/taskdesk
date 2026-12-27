-- 059_api_credit.sql (task 2938): one monthly API credit budget shared by the hosts that run `claude -p` with an API key.
-- A run reserves its upper limit before it starts (api_credit_reserve) and books what it cost after it
-- (api_credit_book). A reservation that is never booked keeps counting and is booked at its upper limit after its
-- timeout: a run that died is not free. The budget is off until somebody sets the day the billing cycle starts:
--   UPDATE api_credit_config SET cycle_day = <1..31>;            -- and limit_usd, default 95
-- Days are UTC; a day a month does not have is that month's last day. Safe to apply twice.

CREATE TABLE IF NOT EXISTS api_credit_config (
    one        boolean PRIMARY KEY DEFAULT true CHECK (one),
    limit_usd  numeric NOT NULL DEFAULT 95 CHECK (limit_usd >= 0 AND limit_usd < 'Infinity'),
    cycle_day  integer CHECK (cycle_day BETWEEN 1 AND 31)
);
INSERT INTO api_credit_config (one) VALUES (true) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS api_credit_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_start  date NOT NULL,
    actor        text NOT NULL,
    host         text,
    task_id      bigint,
    reserved_usd numeric NOT NULL CHECK (reserved_usd > 0 AND reserved_usd < 'Infinity'),
    cost_usd     numeric CHECK (cost_usd >= 0 AND cost_usd < 'Infinity'),
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    booked_at    timestamptz,
    booked_by    text CHECK (booked_by IN ('run', 'unknown', 'timeout'))
);
CREATE INDEX IF NOT EXISTS api_credit_runs_cycle_idx ON api_credit_runs (cycle_start);

CREATE TABLE IF NOT EXISTS api_credit_closed (
    cycle_start date PRIMARY KEY,
    reason      text NOT NULL,
    closed_at   timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE api_credit_config IS
  'The one row that configures the shared API credit budget (task 2938).';
COMMENT ON COLUMN api_credit_config.limit_usd IS
  'Spending per billing cycle stops here, in US dollars.';
COMMENT ON COLUMN api_credit_config.cycle_day IS
  'Day of the month the billing cycle starts (UTC); NULL = not set, the credit is not used.';
COMMENT ON TABLE api_credit_runs IS
  'One row per run paid from the API credit: reserved before it starts, booked after it. Written only by api_credit_*.';
COMMENT ON COLUMN api_credit_runs.cost_usd IS
  'Booked cost in US dollars; NULL while the reservation is open (it then counts with reserved_usd).';
COMMENT ON COLUMN api_credit_runs.booked_by IS
  'run = the real cost; unknown = the run gave no cost, booked at the upper limit; timeout = never booked.';
COMMENT ON TABLE api_credit_closed IS
  'Cycles in which the provider said the credit is used up: no further run until the next cycle.';

-- The billing cycle that holds p_on: [cycle_start, cycle_end).
CREATE OR REPLACE FUNCTION api_credit_cycle(p_day integer, p_on date, OUT cycle_start date, OUT cycle_end date)
    LANGUAGE plpgsql IMMUTABLE
    AS $$
DECLARE
  v_month date := date_trunc('month', p_on::timestamp)::date;
  v_start date;
BEGIN
  v_start := least(v_month + (p_day - 1), (v_month + interval '1 month')::date - 1);
  IF p_on < v_start THEN
    v_month := (v_month - interval '1 month')::date;
    v_start := least(v_month + (p_day - 1), (v_month + interval '1 month')::date - 1);
  END IF;
  cycle_start := v_start;
  v_month := (v_month + interval '1 month')::date;
  cycle_end := least(v_month + (p_day - 1), (v_month + interval '1 month')::date - 1);
END $$;

-- The current cycle. used_usd counts booked costs and open reservations. behind = less is used than an even pace over
-- the cycle would have used by now, so the cycle would end with credit left. configured = false: nothing else is given.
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
    'closed', EXISTS (SELECT 1 FROM api_credit_closed x WHERE x.cycle_start = v_cycle.cycle_start),
    'behind', v_used < c.limit_usd * extract(epoch FROM now() - v_from) / extract(epoch FROM v_to - v_from));
END $$;

-- Reserve p_amount for a run that may take p_ttl_s seconds. -> {"id": n} or {"id": null, "why": "..."}.
-- The lock on the config row makes hosts that ask at the same moment take their turns.
CREATE OR REPLACE FUNCTION api_credit_reserve(p_actor text, p_host text, p_task bigint, p_amount numeric, p_ttl_s integer)
    RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  c     api_credit_config;
  s     jsonb;
  v_id  bigint;
  v_day date;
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
  IF (s->>'closed')::boolean THEN
    RETURN jsonb_build_object('id', NULL, 'why', 'the credit is used up for this cycle');
  END IF;
  IF (s->>'used_usd')::numeric + p_amount > c.limit_usd THEN
    RETURN jsonb_build_object('id', NULL, 'why', format('budget: %s of %s USD used or reserved, a run needs %s',
                              s->>'used_usd', c.limit_usd, p_amount));
  END IF;
  SELECT cycle_start INTO v_day FROM api_credit_cycle(c.cycle_day, (now() AT TIME ZONE 'UTC')::date);
  INSERT INTO api_credit_runs (cycle_start, actor, host, task_id, reserved_usd, expires_at)
  VALUES (v_day, p_actor, p_host, p_task, p_amount, now() + make_interval(secs => p_ttl_s))
  RETURNING id INTO v_id;
  RETURN jsonb_build_object('id', v_id);
END $$;

-- Book what a run cost. p_cost NULL = not known: the upper limit is booked. A real cost that arrives after the
-- timeout replaces the upper limit; anything else booked twice is left alone (false).
CREATE OR REPLACE FUNCTION api_credit_book(p_id bigint, p_cost numeric) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF p_cost IS NOT NULL AND NOT (p_cost >= 0 AND p_cost < 'Infinity') THEN
    RAISE EXCEPTION 'api_credit_book: not a cost: %', p_cost;
  END IF;
  PERFORM 1 FROM api_credit_config FOR UPDATE;
  UPDATE api_credit_runs
     SET cost_usd = coalesce(p_cost, reserved_usd), booked_at = now(),
         booked_by = CASE WHEN p_cost IS NULL THEN 'unknown' ELSE 'run' END
   WHERE id = p_id AND (booked_at IS NULL OR (booked_by = 'timeout' AND p_cost IS NOT NULL));
  RETURN FOUND;
END $$;

-- The provider said the credit is used up: close the cycle of this run.
CREATE OR REPLACE FUNCTION api_credit_close(p_id bigint, p_reason text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  PERFORM 1 FROM api_credit_config FOR UPDATE;
  INSERT INTO api_credit_closed (cycle_start, reason)
  SELECT cycle_start, coalesce(p_reason, 'used up') FROM api_credit_runs WHERE id = p_id
  ON CONFLICT (cycle_start) DO NOTHING;
  RETURN EXISTS (SELECT 1 FROM api_credit_closed x JOIN api_credit_runs r USING (cycle_start) WHERE r.id = p_id);
END $$;

REVOKE ALL ON FUNCTION api_credit_status() FROM PUBLIC;
REVOKE ALL ON FUNCTION api_credit_reserve(text, text, bigint, numeric, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION api_credit_book(bigint, numeric) FROM PUBLIC;
REVOKE ALL ON FUNCTION api_credit_close(bigint, text) FROM PUBLIC;

-- Writers use the functions; the tables are read-only to everyone else.
DO $$
DECLARE
  r text;
BEGIN
  -- where default privileges give a group every right on a new table, take them back (as 058)
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON TABLE api_credit_config, api_credit_runs, api_credit_closed FROM %I', r);
    END IF;
  END LOOP;
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT SELECT ON TABLE api_credit_config, api_credit_runs, api_credit_closed TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION api_credit_status(), '
                     'api_credit_reserve(text, text, bigint, numeric, integer), api_credit_book(bigint, numeric), '
                     'api_credit_close(bigint, text) TO %I', r);
    END IF;
  END LOOP;
END $$;
