#!/bin/bash
# Scratch copy of the task tables in schema ${REVIEW_SCHEMA}, for the browser walks.
# Usage: make_review_schema.sh [DB_DIR [SEED]]
# Only touches ${REVIEW_SCHEMA} (reads public). DSN: PG_TEST_DSN, default service=agent_db.
# SEED: an entity registry seed (a .sql file, or a directory whose *.sql files run in name order) loaded after the
# migrations and before the data copy: the flow-lane foreign key of 031_entity_switch.sql needs the registry rows
# before agent_flow_events is copied. Use the site seed for live data (its lanes and names); no default.
set -euo pipefail
REVIEW_SCHEMA=${REVIEW_SCHEMA:-taskdesk_review}   # another name when the default belongs to someone else
DB_DIR=$(cd "${1:-$(dirname "$0")/../../db}" && pwd)   # the repo's db/ (migrations + ORDER); absolute, the script cds below
SEED=${2:-}
if [ -d "$SEED" ]; then
  SEEDS=$(ls "$SEED"/*.sql | sed 's/^/\\i /')
elif [ -n "$SEED" ]; then
  SEEDS="\\i $(cd "$(dirname "$SEED")" && pwd)/$(basename "$SEED")"
else
  SEEDS=""
fi
cd "$DB_DIR/migrations"
FILES=$(grep -v _role "$DB_DIR/ORDER" | sed 's/^/\\i /')
# One transaction (-1): 000_baseline.sql turns check_function_bodies off for its own transaction only (its SQL functions
# come before the tables they read), and a failure leaves the previous copy in place instead of an empty schema.
psql -X -w -q -1 -v ON_ERROR_STOP=1 -d "${PG_TEST_DSN:-service=agent_db}" -f - <<EOF
DROP SCHEMA IF EXISTS ${REVIEW_SCHEMA} CASCADE;
CREATE SCHEMA ${REVIEW_SCHEMA};
SET search_path TO ${REVIEW_SCHEMA};
$FILES
$SEEDS
INSERT INTO agent_projects SELECT * FROM public.agent_projects;
-- rows older than the size rule (037) have no size; the guard is off for this copy only, in ${REVIEW_SCHEMA}
ALTER TABLE ${REVIEW_SCHEMA}.agent_tasks DISABLE TRIGGER agent_tasks_size_guard;
INSERT INTO agent_tasks SELECT * FROM public.agent_tasks;
ALTER TABLE ${REVIEW_SCHEMA}.agent_tasks ENABLE TRIGGER agent_tasks_size_guard;
INSERT INTO agent_task_deps SELECT * FROM public.agent_task_deps;
INSERT INTO agent_task_events SELECT * FROM public.agent_task_events;
-- columns listed: the copy gets them in migration order (008, then 014), public may differ
INSERT INTO agent_notes (id, project, task_id, body, created_by, created_at, updated_at, state, question, outcome,
                         task_ids, ingested_at, ingested_by, kind, reply_to)
  SELECT id, project, task_id, body, created_by, created_at, updated_at, state, question, outcome,
         task_ids, ingested_at, ingested_by, kind, reply_to FROM public.agent_notes;
INSERT INTO agent_project_events SELECT * FROM public.agent_project_events;
-- the main agent's flow views (task 1032): the last 8 days of flow rows and the collector heartbeat
INSERT INTO agent_flow_events SELECT * FROM public.agent_flow_events WHERE at > now() - interval '8 days';
INSERT INTO agent_heartbeats SELECT * FROM public.agent_heartbeats WHERE component = 'flow-collector';
-- Finance (tasks 1587, 1597): the cash ledger, so the walk sees Spend's cash parts as they are live (task 1596 review)
INSERT INTO fin_ledger SELECT * FROM public.fin_ledger;
INSERT INTO fin_ledger_events SELECT * FROM public.fin_ledger_events;
-- Live flow (task 2457): task runs and resource leases
INSERT INTO agent_task_runs SELECT * FROM public.agent_task_runs;
-- Finance, Efficiency (task 2507): predictions and their changes
INSERT INTO task_time_predictions SELECT * FROM public.task_time_predictions;
INSERT INTO time_adjustments SELECT * FROM public.time_adjustments;
INSERT INTO resources SELECT * FROM public.resources ON CONFLICT DO NOTHING;  -- a seed may have filled some
INSERT INTO resource_events SELECT * FROM public.resource_events;
SELECT setval(pg_get_serial_sequence('${REVIEW_SCHEMA}.fin_ledger', 'id'), (SELECT coalesce(max(id), 0) + 1 FROM fin_ledger), false);
SELECT setval(pg_get_serial_sequence('${REVIEW_SCHEMA}.fin_ledger_events', 'id'), (SELECT coalesce(max(id), 0) + 1 FROM fin_ledger_events), false);
SELECT setval(pg_get_serial_sequence('${REVIEW_SCHEMA}.agent_tasks', 'id'), (SELECT max(id) FROM agent_tasks));
SELECT setval(pg_get_serial_sequence('${REVIEW_SCHEMA}.agent_task_events', 'id'), (SELECT max(id) FROM agent_task_events));
SELECT setval(pg_get_serial_sequence('${REVIEW_SCHEMA}.agent_notes', 'id'), (SELECT coalesce(max(id), 0) + 1 FROM agent_notes), false);
SELECT setval(pg_get_serial_sequence('${REVIEW_SCHEMA}.agent_project_events', 'id'), (SELECT coalesce(max(id), 0) + 1 FROM agent_project_events), false);
EOF
echo "${REVIEW_SCHEMA} ready"
