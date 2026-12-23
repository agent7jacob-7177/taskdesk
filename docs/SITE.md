# Documentation site

This file is the contract of the documentation site and a record of how it is built. It is not part of the site.

## Contract

Decisions (epic #1707):

- Screenshots come from a synthetic demo dataset rendered in CI, never from live data and never as redacted live
  screenshots.
- GitHub Pages deployed by GitHub Actions (artifact upload, no gh-pages branch): no built page or image enters git
  history.
- Generator: Zensical (pinned), the successor of Material for MkDocs, which reaches end of life on 2027-05-05; fallback
  MkDocs NG with the Material theme. The site makes no external requests (no web fonts, no CDN scripts), like the app.
- The contract docs appear unchanged as a Reference section.
- Nothing is published until every page is in: the deploy job stays off until the publish row sets `PAGES_DEPLOY`.

Files:

| Path | What | Row |
|---|---|---|
| `mkdocs.yml` (read by Zensical) | site config, nav, theme | T1 |
| `.github/workflows/pages.yml` | build on PRs and main; deploy only when the repo variable `PAGES_DEPLOY` is `true` | T1 (T3 adds the shots step) |
| `scripts/site_build.sh` | one command for a local or CI build: schema reference, shots, site into `_site/` | T1 (T3 extends) |
| `docs/SITE.md` | this contract, plus how it was built | T1 |
| `docs/index.md` | Home: intro | T4 |
| `docs/guide/setup.md` | Setup | T5 |
| `scripts/schema_doc.py` | writes `docs/guide/schema-reference.md` from a database at build time (gitignored) | T6 |
| `docs/guide/schema.md` | Database overview | T7 |
| `docs/guide/screens/tasks.md`, `projects.md`, `graph.md`, `calendar.md`, `finance.md` | one page per tab | T8-T12 |
| `db/seed/demo/` | synthetic demo dataset, with a README listing the anchor rows | T2 |
| `docs/guide/shots.toml`, `scripts/site_shots.py` | shot list; screenshots into `docs/guide/shots/` at build time (gitignored) | T3 |

Nav: Home (`index.md`) · Setup (`guide/setup.md`) · Database: Overview (`guide/schema.md`), Reference
(`guide/schema-reference.md`) · Screens: Tasks (`guide/screens/tasks.md`), Projects and notes
(`guide/screens/projects.md`), Graph (`guide/screens/graph.md`), Calendar and Scheduled (`guide/screens/calendar.md`),
Finance (`guide/screens/finance.md`) · Reference: Architecture (`ARCHITECTURE.md`), Design system
(`DESIGN_SYSTEM.md`), Entities (`ENTITIES.md`), Scheduled items (`SCHEDULED.md`), Calendar (`CALENDAR.md`), Finance
(`FINANCE.md`). Not in the site: `docs/ATTACHMENTS_PLAN.md`, `docs/SITE.md`.

### Writing rules for every page of the site

- Plain CommonMark only: headings, paragraphs, lists, tables, fenced code blocks, images. No HTML, no
  generator-specific syntax (no admonitions, tabs or attribute lists), no emoji. Wrap lines at 120 characters. Short,
  plain sentences in the present tense, American English.
- The site's source is the repo's `docs/` folder. Its pages: `docs/index.md` (Home), `docs/guide/setup.md`,
  `docs/guide/schema.md` (Database overview), `docs/guide/schema-reference.md` (generated at build time),
  `docs/guide/screens/tasks.md`, `projects.md`, `graph.md`, `calendar.md`, `finance.md`, and the existing contract docs
  `docs/ARCHITECTURE.md`, `DESIGN_SYSTEM.md`, `ENTITIES.md`, `SCHEDULED.md`, `CALENDAR.md`, `FINANCE.md` as the
  Reference section.
- Links between pages are relative `.md` links: from `docs/guide/setup.md` to the schema page is `schema.md`, to a
  screen page `screens/tasks.md`, to a contract doc `../ARCHITECTURE.md`; from `docs/guide/screens/*.md` to the setup
  page `../setup.md`, to a contract doc `../../ARCHITECTURE.md`; from `docs/index.md`: `guide/setup.md`,
  `ARCHITECTURE.md`. Links to source files use `https://github.com/agent7jacob-7177/taskdesk/blob/main/<path>`.
- Screenshots are made later by CI from a synthetic demo dataset (no live data), so you will not see them. Write
  `![<one line saying what it shows>](<path>)` where the path is `../shots/<id>.png` from `docs/guide/screens/`, and
  `guide/shots/<id>.png` from `docs/index.md`. Use only the shot ids your brief lists. Describe the screen from its
  template and view code, never from a guess about the picture.

### Page template for a screen page (one `##` section per view)

    # <Tab name>

    <2-4 sentences: what this tab is for and when the owner opens it.>

    ## <View name>

    ![<what it shows>](../shots/<id>.png)

    Route `<path>` · template `taskdesk/templates/<file>` · view `taskdesk/views/<file>.py`

    **Purpose.** <1-3 sentences.>

    **What you see.** <a list, top to bottom: each part of the screen and what it means.>

    **What you can do.** <filters, view switchers, links and where each leads (most counts open /list with the same
    filters), comments or answers where they exist. The UI is read-only: no button changes a task; the owner writes
    notes, comments and answers, and the agents make the changes.>

    **Data.** <the tables, views or functions it reads, named as in docs/ARCHITECTURE.md or the view module.>

    **On a phone.** <only when the phone layout differs; leave the line out otherwise.>

### Shot list

T3 implements it; ids are fixed, paths with `{anchor ...}` are resolved from `db/seed/demo/README.md`.

| Shot id | Path | Notes |
|---|---|---|
| `board` | `/board` | desktop, light |
| `board-dark` | `/board` | desktop, dark theme |
| `board-phone` | `/board` | phone 390x844 |
| `list` | `/list` | desktop |
| `list-filtered` | `/list?<filters from a chart drill-down>` | desktop, with filter chips |
| `task` | `/task/{anchor task}` | desktop, panel with dependencies, history, comments, attachments |
| `task-phone` | `/task/{anchor task}` | phone |
| `task-question` | `/task/{anchor question task}` | desktop, open agent question with its Answer box |
| `attachment` | `/attachment/{anchor attachment}/view` | desktop |
| `projects` | `/projects` | desktop |
| `project` | `/project/{anchor project}` | desktop, project page with notes |
| `wiki` | `/wiki` | desktop (the demo wiki folder is the repo's docs/) |
| `wiki-page` | `/wiki/<a page>` | desktop |
| `wiki-search` | `/wiki/search?q=<term>` | desktop |
| `login` | `/login` | desktop |
| `graph-week` | `/graph` | desktop, Tasks this week |
| `graph-now` | `/graph/now` | desktop, the landing page |
| `graph-lanes` | `/graph/lanes` | desktop |
| `graph-clock` | `/graph/clock` | desktop |
| `graph-wall` | `/graph/clock/wall` | desktop |
| `graph-inout` | `/graph/inout` | desktop |
| `calendar-month` | `/calendar` | desktop |
| `calendar-week` | `/calendar/week/{today}` | desktop |
| `calendar-day` | `/calendar/day/{today}` | desktop |
| `calendar-phone` | `/calendar` | phone |
| `scheduled` | `/scheduled` | desktop |
| `scheduled-job` | `/scheduled/{anchor job}` | desktop |
| `finance-spend` | `/finance` | desktop |
| `finance-risk` | `/finance/risk` | desktop |
| `finance-paths` | `/finance/paths` | desktop |

Viewports: desktop 1440x900, phone 390x844; light theme unless the id ends in `-dark`.

## What was built (row T1)

- Generator: Zensical 0.1.7, pinned in `scripts/site_build.sh` (`ZENSICAL_VERSION`). It reads `mkdocs.yml`.
- Pinning: `uv run --no-project --with zensical==0.1.7 zensical build`, not a `docs` dependency group. The app's
  `uv.lock` and the CI `uv sync --frozen` stay free of a site-only toolchain, and one line holds the version. The cost:
  the generator's own dependencies are not locked, only Zensical itself.
- Build: `bash scripts/site_build.sh` writes `_site/`. On a fresh clone it needs only uv.
- Preview: `bash scripts/site_build.sh && python3 -m http.server -d _site 8000`.
- Hooks in `site_build.sh`: `scripts/schema_doc.py` (row T6) and `scripts/site_shots.py` (row T3) run only when the
  script exists and `SITE_DSN` (a libpq connection string) is set. Both are called as
  `<script> --dsn "$SITE_DSN" --out <path>`.
- Workflow `.github/workflows/pages.yml`: `build` on pull requests, on main (path filtered) and on manual dispatch;
  on main or dispatch it uploads the Pages artifact. `deploy` runs only on main or dispatch and only when the repo
  variable `PAGES_DEPLOY` is `true`; only that job has `pages: write` and `id-token: write`.
  `build` uses the repo variable `CI_RUNNER` (the self-hosted runner) except for pull requests from forks, which
  run on `ubuntu-latest` so fork code never reaches the self-hosted runner. `deploy` never runs on pull requests.
- Theme: Material look of Zensical, light and dark with a toggle (default: system), search on, `font: false`; logo
  and favicon `docs/assets/logo.svg` (a copy of `taskdesk/static/img/logo.svg`).
- Excluded from the build: `ATTACHMENTS_PLAN.md`, `SITE.md`, and `USAGE.md` (it is not in the contract nav).
- Missing nav pages and images are warnings (14 at the time of writing). The publish row turns on strict mode.

## Built differently / gaps

- No `repo_url`: with it, the theme's header fetches stars and forks from api.github.com in the browser, which breaks
  "no external requests". The repository is the last nav entry ("Source code") instead.
- The theme bundle still names unpkg and jsdelivr URLs, but only for features that are off (Mermaid, lightbox,
  Pyodide). The built HTML has no off-site `src`, `link` or font URL.
- `docs/USAGE.md` exists but is in neither the nav nor the contract. It is excluded here; the contract should say so.
- The generator's transitive dependencies are not locked (see Pinning).
