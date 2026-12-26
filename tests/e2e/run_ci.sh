#!/usr/bin/env bash
# The browser walks on made-up data, as CI's job e2e runs them (task 888; README.md here).
#   E2E_DSN=postgresql://...@127.0.0.1:PORT/DB tests/e2e/run_ci.sh [SCREENSHOT_DIR]
# E2E_DSN is an EMPTY database of a throwaway PostgreSQL (.github/pg-start.sh). There is no default.
# Once per machine: uv run --with playwright python -m playwright install chromium
set -euo pipefail
if [ -z "${E2E_DSN:-}" ]; then
  echo "run_ci.sh: set E2E_DSN to an empty database of a throwaway PostgreSQL" >&2
  exit 2
fi
out=$(realpath -m "${1:-$(mktemp -d -t taskdesk-e2e-shots.XXXXXX)}")
cd "$(dirname "$0")/../.."
exec uv run --with playwright python tests/e2e/run_ci.py "$out"
