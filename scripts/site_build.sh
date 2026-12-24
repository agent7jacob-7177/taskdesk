#!/usr/bin/env bash
# Builds the documentation site into _site/. Needs uv. See docs/SITE.md.
set -euo pipefail
cd "$(dirname "$0")/.."

ZENSICAL_VERSION=0.1.7

PLAYWRIGHT_VERSION=1.66.1

if [ -n "${SITE_DSN:-}" ]; then
    export TZ=America/New_York PGTZ=America/New_York
    # HOOK 2 (row T3): the screenshots, written to docs/guide/shots/. It builds the schema and the demo data in the
    # throwaway database SITE_DSN, so it runs before the schema reference. SITE_DENYLIST: an optional names list.
    uv run --with "playwright==${PLAYWRIGHT_VERSION}" python scripts/site_shots.py --dsn "$SITE_DSN" \
        --out docs/guide/shots ${SITE_DENYLIST:+--denylist "$SITE_DENYLIST"}

    # HOOK 1 (row T6): the schema reference, written to docs/guide/schema-reference.md.
    if [ -f scripts/schema_doc.py ]; then
        uv run python scripts/schema_doc.py --dsn "$SITE_DSN" --out docs/guide/schema-reference.md
    else
        echo "site_build: scripts/schema_doc.py is not there, no schema reference" >&2
    fi
fi

# Strict (a broken link or a missing picture fails the build) whenever the generated pages and pictures are there.
strict=()
[ -n "${SITE_DSN:-}" ] && strict=(--strict)

rm -rf _site
uv run --no-project --with "zensical==${ZENSICAL_VERSION}" zensical build --clean "${strict[@]}"
