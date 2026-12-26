# Contributing

Pull requests are welcome. Keep each one to one topic. Setting up a development install is described in the README.

## Before you push
- `uv run ruff check . && uv run pytest -q` passes. When `PG_TEST_DSN` is unset, the tests start a throwaway local PostgreSQL 16+ instance for the session (`tests/pg_temp.py`). When `PG_TEST_DSN` is set, they create and drop their own schemas in that database (see `tests/conftest.py`) and never write to `public`.
- `python3 scripts/privacy_check.py tree . HEAD --no-denylist` reports no hits. It needs gitleaks 8.x; CI runs the same check on every pull request.

## Documentation site
The site is built from `docs/` with Zensical (config `mkdocs.yml`) and deployed to GitHub Pages by `.github/workflows/pages.yml`. Preview it with `bash scripts/site_build.sh && python3 -m http.server -d _site 8000`. Page layout and the writing rules (plain CommonMark, no live data in screenshots) are in `docs/SITE.md`.

## No live data
This repository holds code, the schema and made-up example data only:
- No database dumps or exports, and no rows copied from a real install: task titles, notes, finance figures, calendar entries.
- No screenshots or recordings of a real install, and no mockups built from a snapshot of real data. Use the example seed in `db/seed/example` instead.
- No personal or site details: people's names, host names, private IP addresses, home directory paths or personal e-mail addresses. In examples, use reserved names (`example.com`, `*.example`, `*.test`) and the names from the example seed.

Your own people, agents, lanes and hosts live in your database (the `entity_*` tables, see `docs/ENTITIES.md`) and in your environment file, never in this repository.

A binary file (an image, a font) needs a line in `.privacy-binaries`, and its pull request should say what the file shows.
