-- 065_rule_violation_days.sql (task 3148): a daily record of rule violations. rule_violations only shows what is
-- wrong now; this keeps what was wrong on each day.
-- (1) rule_violation_days: what a day's runs saw. (2) rule_violation_runs: the days that had a run, so a day with no
-- violations differs from a day with no run. (3) rule_violations_snapshot(). (4) View rule_violation_history.
-- Safe to apply twice.

CREATE TABLE IF NOT EXISTS rule_violation_days (
    day          date NOT NULL,
    rule         text NOT NULL,
    subject_type text NOT NULL,
    subject_id   text NOT NULL,
    project      text,
    detail       text,
    PRIMARY KEY (day, rule, subject_type, subject_id)
);

CREATE TABLE IF NOT EXISTS rule_violation_runs (
    day          date PRIMARY KEY,
    first_run_at timestamptz NOT NULL DEFAULT now(),
    last_run_at  timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE rule_violation_days IS
  'Rows of rule_violations as seen on each day (America/New_York), written by rule_violations_snapshot(). A later run on the same day adds and never removes, so a violation fixed during the day stays.';
COMMENT ON TABLE rule_violation_runs IS
  'One row per day (America/New_York) on which rule_violations_snapshot() ran, also when it found nothing.';

-- -> the number of rows this call added. rule_violations can list one subject twice under a rule (R6: the assignee and
-- a worker label): the details are joined into one row. A row already recorded today keeps its first detail.
CREATE OR REPLACE FUNCTION rule_violations_snapshot() RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
DECLARE
  v_day   date := (now() AT TIME ZONE 'America/New_York')::date;
  v_added integer;
BEGIN
  INSERT INTO rule_violation_runs (day) VALUES (v_day)
  ON CONFLICT (day) DO UPDATE SET last_run_at = now();
  INSERT INTO rule_violation_days (day, rule, subject_type, subject_id, project, detail)
  SELECT v_day, v.rule, v.subject_type, v.subject_id, min(v.project), string_agg(v.detail, '; ' ORDER BY v.detail)
    FROM rule_violations v
   GROUP BY v.rule, v.subject_type, v.subject_id
  ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS v_added = ROW_COUNT;
  RETURN v_added;
END $$;

COMMENT ON FUNCTION rule_violations_snapshot() IS
  'Record today''s rows of rule_violations in rule_violation_days and the run in rule_violation_runs. Returns the number of rows added by this call.';

-- Every recorded day has a row for each of R1 to R10 (and any other rule ever recorded), with zeros when clean.
CREATE OR REPLACE VIEW rule_violation_history AS
WITH run AS (
  SELECT r.day, lag(r.day) OVER (ORDER BY r.day) AS before FROM rule_violation_runs r
),
rules AS (
  SELECT 'R' || n AS rule FROM generate_series(1, 10) AS n
  UNION
  SELECT d.rule FROM rule_violation_days d
)
SELECT run.day, rules.rule,
       (SELECT count(*) FROM rule_violation_days d
         WHERE d.day = run.day AND d.rule = rules.rule)::int AS open,
       CASE WHEN run.before IS NOT NULL THEN
         (SELECT count(*) FROM rule_violation_days d
           WHERE d.day = run.day AND d.rule = rules.rule
             AND NOT EXISTS (SELECT 1 FROM rule_violation_days p
                              WHERE p.day = run.before AND p.rule = d.rule
                                AND p.subject_type = d.subject_type AND p.subject_id = d.subject_id))::int
       END AS new,
       CASE WHEN run.before IS NOT NULL THEN
         (SELECT count(*) FROM rule_violation_days p
           WHERE p.day = run.before AND p.rule = rules.rule
             AND NOT EXISTS (SELECT 1 FROM rule_violation_days d
                              WHERE d.day = run.day AND d.rule = p.rule
                                AND d.subject_type = p.subject_type AND d.subject_id = p.subject_id))::int
       END AS gone
  FROM run CROSS JOIN rules;

COMMENT ON VIEW rule_violation_history IS
  'Per recorded day and rule: open (recorded that day), new (not on the recorded day before) and gone (on that day, not on this one). new and gone are NULL on the first recorded day. A day with no run has no rows.';

-- Readers as for rule_violations (046). Default privileges may have handed out more: take it back first (as 059).
REVOKE ALL ON TABLE rule_violation_days, rule_violation_runs, rule_violation_history FROM PUBLIC;
REVOKE ALL ON FUNCTION rule_violations_snapshot() FROM PUBLIC;

DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['agents', 'agent_workers', 'taskdesk_app', 'grafana_ro', 'agent_inbox'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON TABLE rule_violation_days, rule_violation_runs, rule_violation_history FROM %I', r);
      EXECUTE format('REVOKE ALL ON FUNCTION rule_violations_snapshot() FROM %I', r);
      EXECUTE format('GRANT SELECT ON TABLE rule_violation_days, rule_violation_runs, rule_violation_history TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    GRANT EXECUTE ON FUNCTION rule_violations_snapshot() TO agents;
  END IF;
END $$;
