#!/usr/bin/env bash
# Builds the documentation site into _site/. Needs uv. See docs/SITE.md.
set -euo pipefail
cd "$(dirname "$0")/.."

ZENSICAL_VERSION=0.1.7

# HOOK 1 (row T6): the schema reference, written to docs/guide/schema-reference.md.
if [ -f scripts/schema_doc.py ] && [ -n "${SITE_DSN:-}" ]; then
    uv run python scripts/schema_doc.py --dsn "$SITE_DSN" --out docs/guide/schema-reference.md
fi

# HOOK 2 (row T3): the screenshots, written to docs/guide/shots/.
if [ -f scripts/site_shots.py ] && [ -n "${SITE_DSN:-}" ]; then
    uv run python scripts/site_shots.py --dsn "$SITE_DSN" --out docs/guide/shots
fi

rm -rf _site
uv run --no-project --with "zensical==${ZENSICAL_VERSION}" zensical build --clean
