-- Extensions the live agent_db has installed in schema public (task 1453). Nothing in db/migrations uses them
-- (gen_random_uuid() is built in since PG 13), so they are optional; apply.py --fresh runs this file only for
-- --schema public and without --skip-roles. Never run it against a scratch schema: dropping that schema
-- would drop the extension from the whole database.
-- pg_stat_statements is installed live too but needs shared_preload_libraries; add it by hand if wanted.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
