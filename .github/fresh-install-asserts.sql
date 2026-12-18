-- Run by the CI job fresh-install as the postgres superuser, after deploy/setup.sh built the database as a
-- non-superuser administrator (task 1682). Any failed check raises: psql -v ON_ERROR_STOP=1 exits non-zero.
DO $$
DECLARE bad text; n int;
BEGIN
  -- every relation and function of the schema belongs to taskdesk_owner (extension members left out)
  SELECT string_agg(c.relname || ' (' || pg_get_userbyid(c.relowner) || ')', ', ') INTO bad
    FROM pg_class c
   WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f', 'i')
     AND pg_get_userbyid(c.relowner) <> 'taskdesk_owner'
     AND NOT EXISTS (SELECT 1 FROM pg_depend d
                      WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e');
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'relations not owned by taskdesk_owner: %', bad; END IF;

  SELECT string_agg(p.proname || ' (' || pg_get_userbyid(p.proowner) || ')', ', ') INTO bad
    FROM pg_proc p
   WHERE p.pronamespace = 'public'::regnamespace AND pg_get_userbyid(p.proowner) <> 'taskdesk_owner'
     AND NOT EXISTS (SELECT 1 FROM pg_depend d
                      WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e');
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'functions not owned by taskdesk_owner: %', bad; END IF;

  -- no SECURITY DEFINER function belongs to a superuser, and there are some to check
  SELECT string_agg(p.proname, ', ') INTO bad
    FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
   WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef AND r.rolsuper;
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'SECURITY DEFINER functions owned by a superuser: %', bad; END IF;
  SELECT count(*) INTO n FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef;
  IF n < 10 THEN RAISE EXCEPTION 'only % SECURITY DEFINER functions in the schema', n; END IF;

  -- the owner role cannot log in and has no other attribute
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_owner'
                AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)) THEN
    RAISE EXCEPTION 'taskdesk_owner has attributes it should not have';
  END IF;

  -- the app's password is stored as a SCRAM verifier made on the client
  IF NOT EXISTS (SELECT 1 FROM pg_authid WHERE rolname = 'taskdesk_app' AND rolpassword LIKE 'SCRAM-SHA-256$%') THEN
    RAISE EXCEPTION 'taskdesk_app has no SCRAM-SHA-256 verifier';
  END IF;
  RAISE NOTICE 'fresh-install asserts ok (% SECURITY DEFINER functions, all owned by taskdesk_owner)', n;
END $$;
