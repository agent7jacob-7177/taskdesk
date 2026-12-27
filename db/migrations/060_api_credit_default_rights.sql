-- 060_api_credit_default_rights.sql (task 2939): the last rights that default privileges gave on the objects of 059.
-- Where they give the group `agents` every right on new sequences and functions, 059 left two behind: the id sequence of
-- api_credit_runs (rows are written only through api_credit_reserve) and api_credit_cycle, a date calculation that
-- everyone may run anyway. A fresh build has neither. Safe to apply twice.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agents') THEN
    REVOKE ALL ON SEQUENCE api_credit_runs_id_seq FROM agents;
    REVOKE ALL ON FUNCTION api_credit_cycle(integer, date) FROM agents;
  END IF;
END $$;
