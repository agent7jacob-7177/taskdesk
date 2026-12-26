# Finance: contract for epic 1584

The owner asked for "a finance view and an actuarial view of projects and practices", to show the best paths to take from a
financial standpoint. The plan was approved on 2026-12-17 (the Finance plan note in the wiki,
task 1572) and the concepts were picked the same day (task 1585, PR #70).
Read this page before working on any of tasks 1587-1601. Where a task brief and this page differ, this page wins.
If something here is impossible, stop and say so in your result rather than working around it.

**Decisions:**
- **D1:** "practices" are ways of working: the lanes and the routing ladder, agent review, plan-first, and row sizes.
- **D2:** cost is cash plus metered. Cash covers the subscription, domains, developer accounts, electricity and
  home-lab hardware spread over 3 years. Metered is Claude quota use, shown as API-equivalent dollars.
- **D3:** revenue shows only once it is real, recorded from the owner's notes.
- **D4:** the Paths view only suggests. The owner applies a suggestion with a comment, and the main agent's ingest job carries it out.
- **D5:** open on the home network like the rest of Task Desk (when open LAN mode is on). The ledger holds amounts and vendors only, never account or card
  numbers.

**Visual spec:** the picked concepts in the design archive (kept privately, not in this repository).

| View | Route | Concept | Screenshots | `concepts.html` |
|---|---|---|---|---|
| Spend | `/finance` | A "Statement" | `spend_a.jpg`, `-light`, `-phone` | `?only=0` |
| Risk | `/finance/risk` | A "Rate manual" | `risk_a.jpg`, `-light`, `-phone` | `?only=2` |
| Paths | `/finance/paths` | B "Ladder" | `paths_b.jpg`, `-light`, `-phone` | `?only=5` |

**Reference implementation:** The design archive's `build.py` computed every number in the concepts from a live
snapshot. Port its rules rather than reinventing them. The rules below restate it, fix the review findings
listed at the end, and move the rules that drill-downs need into SQL (see "One rule, one place").

## Rules for every piece
- **Read-only.**
  - GET pages only: no forms of our own, and no buttons that change state.
  - **One exception: comments.** The owner's standing rule allows notes and comments. The Paths page embeds the existing
    notes panel of the Finance epic (`/notes/task/<epic id>`, loaded by htmx like the task page's comments). It is the
    only form on the Finance pages; its comments land on the Finance epic task (the `finance_epic` setting), where the main agent's ingest job reads them.
  - A suggestion shows how to apply it as text ("comment `apply 2` below").
- **Eastern time** (`views/flow.local_tz()`). "December" means the Eastern calendar month.
- **Tokens only** (`docs/DESIGN_SYSTEM.md`): no new hex colours.
  - Lanes use the colours in `build.py` `LANE_COL`.
  - Cash items use `--pc-3`.
  - Within one chart, no two series share a colour; group the smallest into "Other".
- **Drill-down counts must match.** Every count and bar links to `/list` through `Filters` fields that `db._where` handles
  (see Routes). Followed, a link lists exactly the number shown.
- **Header:**
  - The title "Finance" and one subtitle sentence, stating each count once.
  - The projects dropdown sits left of the **Spend | Risk | Paths** switcher. Reserve the bold label width, and keep the
    header bar top-aligned.
  - The switcher sits at the same x/y/width on all three views (the walk measures it).
- **Layout:**
  - Charts take the full content width.
  - On phones, secondary tables go in `<details>`, closed by default.
- **Deterministic.**
  - No model calls.
  - Every simulation uses `random.Random(1584)`, so the same inputs give the same numbers and the same suggestion
    numbering.
  - Page data is cached 60 s.
- **Speed:** a page builds in under 1.5 s on live data (about 1,600 rows). Measure it in the PR.

## Definitions
| Term | Rule |
|---|---|
| Done row | `kind = 'task'` and `status = 'done'` |
| Open row | `kind = 'task'`, `status` in queued, hold, running, claimed, blocked, failed, and `assignee <> <owner key>`. Sized = size in XS, S, M, L, XL (XL is never routable) |
| Lane | From `worker`: `Claude Code Opus`, `Claude Code Sonnet`, `Local Qwen` (`local Qwen on *`), `Gemini (Antigravity)` (`Gemini*`), `main agent (Opus)`, `main agent subagent (Opus)`; anything else (Haiku, script, the owner, none) is `Other / unattributed` |
| Start / done time | `started_at`, else the first claimed/started/running event / the last `done` event while the row is done. Hours to done = done minus start, when both exist and done > start |
| Trouble | Any `failed`, `requeued` or `blocked` event on the row |
| First-pass % | Done rows without trouble ÷ done rows. **Chance of rework = 100 − first-pass**. There is no separate rework measure |
| Row cost | `cost_usd`. A Local Qwen or Gemini row with none counts as $0. Any other lane with none is **unknown**: it is left out of means and is not $0 |
| Not measured | `main agent (Opus)` and `main agent subagent (Opus)` record cost on few rows, so they show "not measured · N% have a cost" instead of dollars and never enter savings. This changes when `cost_source` is set on most rows (tasks 1467 and 1598): a cell with at least 70% of its rows costed shows its mean |
| Metered | Sum of `cost_usd` on done rows, dated by done time. Always shown with its period: "December", "to date", or "this quota window" |
| Cell | Lane × size, over done rows: n, nc (rows with a known cost), first-pass, mean cost, P90 cost (nearest rank), median and P90 hours |
| Thin | n < 5. Values are blended, Z = n/(n+5): first-pass and hours towards the size's all-lane mean, cost towards the size's mean over the two Claude Code lanes. Blended values are shown in italics, with the "thin data" chip in its own narrow column. **n = 0 shows "–"** in every column |
| Expected cost (lane, size) | The blended mean cost; $0 for Local Qwen and Gemini |
| Main-agent work | An open row labelled `plan`, or whose title starts with Plan, Review, Deploy, Seed, Backfill, Apply, Verify or Install, or whose likely lane is `main agent (Opus)`. It is neither routed nor committed, and is shown as a count |
| Likely lane | 1. a `lane:<x>` label (an explicit routing decision, e.g. an applied suggestion; it wins over `local-agent` whatever the label order). 2. label `local-agent`: Local Qwen. 3. the first lane named after `Lane:` in the brief (lane words match at a word start, so "global" is not "local"). 4. standing rule (task 814): XS/S Local Qwen, M Claude Code Sonnet, L Claude Code Opus. A `lane:` label naming no lane falls through to 3 |
| Routable rows | Open sized rows that are not main-agent work. **One set** for committed, the Risk bars, the Paths groups and the portfolio |
| Ladder (Paths B) | Rungs Local Qwen, then Claude Code Sonnet, then Claude Code Opus. Reached-by(rung i) = Π over earlier rungs of (1 − first-pass). Fails = 100 − first-pass. Expected = Σ reached-by(i) × cost(i) |
| Route target | A rung qualifies only with n ≥ 20 done rows of that size and blended first-pass ≥ 85% |
| Suggestion for a row | The cheapest qualifying path (a single lane, or the ladder starting lower) against its likely lane. Saving = expected(likely) − expected(path); shown only if > 0. Confidence: **high** when every cell used has n ≥ 50, **medium** when n ≥ 20, otherwise no suggestion. Moving an M or L row down the ladder lowers confidence by one step (selection bias: local lanes got the small, well-specified rows) |
| Committed | Per project, over routable rows: **average** = Σ expected(likely lane, size). P50/P90 come from 1,000 joint draws, each row drawing from its cell's known costs when nc ≥ 5, else from the size's Claude Code costs. The total row is labelled "simulated together", with the note "percentiles of a total are not sums of percentiles", beside the plain sum of averages |
| Quota windows | Hourly `claude_max_utilization_percent{window="7d"}`. A window ends where the value drops more than 20 points between two readings. The current window ends at `claude_max_resets_at_seconds{window="7d"}` and **starts 7 days earlier** (one source for both). Cap hours = readings ≥ 99.5 |
| Burn | Points per day since the window start, and the mean of the positive day-over-day increments over the last 7 days. Show both |
| Quota risk | 4,000 paths from the current use to the reset, each day's burn drawn from the daily increments of the last 14 days (the last day prorated). Risk = share of paths reaching 100. Also give the median path's crossing time, and P10/P50/P90 at the reset (the axis goes above 100) |
| Dollars per quota point | **Estimate**: metered dollars in the last complete window ÷ its peak points. It is labelled "estimate (main-agent use not metered)" wherever it is used, including the headroom and the portfolio "fits this week" |
| Cash per month | Ledger row by cadence: `month` = amount; `year` = amount / 12; `once` = in its month, or amount / spread_months for spread_months months from starts_on; `per_kwh` = rate × kWh that month. kWh = Σ over every UPS of `ups_load_percent` / 100 × `ups_realpower_nominal_watts` × hours. Rows with removed_at, or ended before the month, don't count |
| Cash charged | A ledger row's `project`; null = "Shared" (its own row in the projects table). Revenue rows (kind `revenue`) show in the Revenue tile and table, "No revenue recorded" when there are none |
| Sizing check | Per size: average and P90 of row cost over the size's done rows with a known cost, and median/P90 hours. "Far off" = done rows above the size's cost P90. The same row set as the rate table |
| Practice change | Per row **with a recorded cost** on both sides of the date: dollars ÷ rows with cost, shown as "n with cost / n rows", plus first-pass. Bars share one scale. Built in: one project and date set in `finance_risk.py` (`PRACTICE_PROJECT`, `PRACTICE_ON`; example: 2026-12-14, Opus to Sonnet) |

## One rule, one place
- **Rules that drill-downs need live in SQL** in the view `fin_task_facts`: lane, likely lane, main-agent work, trouble,
  done time, and open/routable flags.
- `finance.py` reads those columns. It never recomputes them.
- Tests check the view against the Python reference rules on fixture rows.

## Data (task 1587, migration 027)
- **Migration files:**
  - the finance view, tables and functions, now in `db/migrations/000_baseline.sql` with their grants.
  - Additive and re-runnable.
  - Functions are `SECURITY DEFINER SET search_path FROM CURRENT`.
- **`fin_ledger` columns:**
  - `id bigserial`;
  - `kind` (`cost` | `revenue`);
  - `category` (`subscription` | `domain` | `account` | `electricity` | `hardware` | `other`);
  - `vendor`, `item` (non-empty);
  - `amount_usd numeric(12,4) >= 0` (4 decimals so a per-kWh rate fits);
  - `cadence` (`once` | `month` | `year` | `per_kwh`);
  - `starts_on date not null`, `ends_on date`;
  - `spread_months int` (> 0, only with `once`);
  - `project` (references `agent_projects`, null = shared);
  - `confidence` (`assumed` | `confirmed`);
  - `source text not null`;
  - `created_by`, `created_at`, `updated_at`, `removed_at`.
- **`fin_ledger_events`:** `id`, `entry_id`, `at`, `actor`, `kind` (`added` | `edited` | `ended` | `removed`), `detail`.
- **Functions:**
  - `fin_entry_add(p_actor text, p_fields jsonb) -> bigint`: raises `check_violation 'invalid:<key>'`.
  - `fin_entry_edit(p_id, p_actor, p_changes jsonb) -> text`: returns `ok`, `not_found`, `removed` or `invalid:<key>`.
  - `fin_entry_end(p_id, p_actor, p_ends_on date) -> text`.
  - `fin_entry_remove(p_id, p_actor) -> text`: sets `removed_at`.
  - Each change writes one event.
- **View `fin_task_facts`**, one row per `agent_tasks` row:
  - `id, project, phase, kind, size, assignee, worker, status, attempt, labels, cost_usd`;
  - `cost_source` (`progress->>'cost_source'`);
  - `lane` (the lane rule as a CASE);
  - `first_start_at`, `done_at`, `trouble_events` (count);
  - `escalated_from` (`(progress->>'escalated_from')::bigint`);
  - `lane_hint`: `substring(brief from '(?i)lane:\s*([^\n.;(]*)')`, mapped to a lane by the first of: `local`/`qwen`, then
    `sonnet`, then `opus`, then `main agent`, in text order;
  - `has_verdict boolean`: `result ~* '(^|\n)\s*VERDICT\s*:'`. The view never exposes result text; review rows are
    counted from this flag;
  - `likely_lane`, `main_work boolean`, `is_open boolean`, `routable boolean`;
  - `parent_id, title, created_at, due_at`.
- **Grants:**
  - SELECT on the two tables and the view: `taskdesk_app`, `grafana_ro`.
  - EXECUTE on the functions: the agent roles only. Task Desk never writes the ledger.
  - REVOKE everything from PUBLIC.

## Python modules
- **`taskdesk/finance.py`:** pure functions, no I/O.
  - Part 1 (task 1589):
    - `cells(rows)`, `size_stats(rows)`, `blend(...)`, `rate_table(rows) -> dict[(lane, size), Rate]`;
    - `ladder(size, rates) -> Ladder` (rungs with first-pass, cost, n, reached_by, thin, target_ok; expected);
    - `route(row, rates) -> Suggestion | None`;
    - `suggestions(routable, rates, quota, cash) -> list[Suggestion]`.
  - Part 2 (task 1590), appended below part 1:
    - `committed(routable, rates, samples, draws=1000) -> Committed`;
    - `survival(done_rows, open_rows) -> dict[lane, Curve]` and `at_risk(open_rows, curves)`;
    - `quota_windows(series)`, `quota_risk(now_pct, reset_at, now, increments, sims=4000) -> QuotaRisk`;
    - `sizing_check(rows)`, `practice_change(rows, project, on)`.
  - The development triangle and chain ladder are **not** in the picked Risk A, so they are not built.
  - Types are frozen dataclasses with the fields the templates read. `Rate` also carries `first_pass_used` and
    `cost_used`: the values the ladder and routing compute with. They equal the shown values, except that n = 0 falls
    back to the size mean, while the shown value is None ("–").
  - As built (task 1589): `suggestions(routable_rows, rates, quota=None, cash=None, done_rows=())`.
    - `done_rows` feeds the `review` and `resize` kinds.
    - `quota` keys: `windows` (windows that ended), `cap_windows`, `risk` (% of paths reaching 100), `extra_per_month`
      (default 100), `headroom_usd`, `committed_usd`.
    - `cash` keys: `total_month`.
    - `tier` always has the key `tier-5x`. Its title turns to "Consider Max 20x" when at least half the ended windows
      hit the cap, or the risk is at least 50%.
  - **Apply actions:**
    - `order`: `apply.value` is the project keys, cheapest expected cost first. Applying raises the priorities of the listed
      open rows with `task_edit`, inside the dispatcher's normal scale. The dispatcher claims by `priority DESC`; open rows
      use 0-4, and 4 stays for urgent work. The first third of the projects go to 3, the next third to 2, the rest to 1.
      A row already at or above its band keeps its priority (never lowered).
    - `resize`: covers all done rows above their size's cost P90. `apply.value` is None, because the size is the owner's
      call. His comment names it ("apply 5: M"), and `finance_apply` refuses a `size` apply without one.
    - `route`: sets the label `lane:local`, `lane:sonnet` or `lane:opus` on the rows. The view maps it back through
      the same words.
  - **As built (task 1590), part 2:**
    - **`committed(routable, rates, done_rows, draws=1000)`:**
      - A not-measured lane draws from the size pool even when its cell has nc ≥ 5, because its average is unknown.
      - Local and Gemini rows draw $0.
    - **`survival(done_rows, open_rows, now)` and `at_risk(open_rows, curves, now)`:**
      - "Started" means running, claimed, or queued with `first_start_at`.
      - A lane flags rows only once it has at least 5 timed done rows.
    - **`quota_windows(series, current_start=None)`:** the current window runs from `current_start` for 7 days.
    - **`daily_increments(series, windows, since=None)`:** takes the last reading of each day (pass Eastern times) and
      counts a change only between two days in the same window.
    - **`burn_since(series, start)`** gives `burn_window`.
    - **`quota_risk(now_pct, now, reset_at, increments, sims=4000, burn_window=None)`:**
      - The median crossing is interpolated between day boundaries.
      - Percentiles are nearest rank.
    - **`sizing_check`:** far-off rows have no recency limit.
    - **`practice_change(rows, project, on, tz)`:** `drop_pct` is None when the before side has no costed rows.
- **`taskdesk/fin_db.py`** (task 1591): `FinanceStore(db)`.
  - Methods: `facts(filters)`, `ledger()`, `cash_month(month)`, `metered_daily(since)`.
  - Prometheus readings go through `taskdesk/quota.py`. Add `quota_history(start, end)` and `power_kwh(start, end)` there,
    additively (cached 60 s, 2 s timeout, `stale=True` on failure, so the page shows "no reading" instead of an error).
- **Suggestions:**
  - **Kinds:** `route` (one per size and target), `tier`, `order`, `review`, `resize`.
  - **Identity:** each has a stable `key`, for example `route-S-local`. Its number is its position in a fixed order
    (kind rank, then key). The page shows both ("1 · route-S-local").
  - **Payload:** `apply` is a machine-readable dict: the action plus row ids and values, rendered as text under the card
    ("apply sets label lane:local on #1441, #1443 …").
  - **Applying** (task 1595, `taskdesk/finance_apply.py`, run by the main agent with its own DB role, never by the web app):
    - Usage: `python -m taskdesk.finance_apply <number|key> [--apply]`. A dry run is the default.
    - It recomputes the suggestions, prints what it would change, and with `--apply` performs it through `task_edit` /
      `note_add` with the main agent's key as actor. Started rows are skipped and named.
    - `tier` and `review` have no automatic action. Their text says what needs the owner or the main agent.

## Routes, filters and files
- **Routes:** `GET /finance` (Spend), `GET /finance/risk`, `GET /finance/paths`; later `GET /finance/usage`
  (`docs/USAGE.md`) and `GET /finance/efficiency` (see "Efficiency view").
- **New `Filters` fields** (in `db._where`; the list joins `fin_task_facts f` when any is set):
  - `lane`: `f.lane`;
  - `likely`: `f.likely_lane`;
  - `size`;
  - `costed` (bool): `cost_usd > 0`;
  - `routable` (bool);
  - `done_month` (YYYY-MM, Eastern, by `done_at`).
- Each new field gets a removable chip on the list.
- **Nav item "Finance"**, after Scheduled and before Wiki, in the sidebar and the phone nav. Update the nav-order tests and
  `walk.py`.

| Task | Files (only these) |
|---|---|
| 1587 SQL | the finance SQL in `db/migrations/000_baseline.sql`, `tests/test_finance_sql.py` |
| 1588 CLI | the `agent-task` CLI (`add --escalated-from N`) and its tests (a separate component) |
| 1589, 1590 | `taskdesk/finance.py`, `tests/test_finance.py` (1589), `tests/test_finance_risk.py` (1590) |
| 1591 | `taskdesk/fin_db.py`, `taskdesk/quota.py` (additive), `tests/test_fin_db.py`, `tests/test_quota.py` (additive) |
| 1592 skeleton | `taskdesk/views/finance.py`, `templates/finance/page.html`, `templates/finance/_header.html`, `static/css/finance.css`, stub modules `taskdesk/finance_spend.py`, `finance_risk.py`, `finance_paths.py` (each `context(store, filters) -> dict`), `app.py` (one `ROUTER_MODULES` line), `templates/base.html` (nav item), `taskdesk/db.py` (Filters + `_where`), `views/list.py` (chips), `tests/test_view_finance.py`, `tests/e2e/walk.py` (nav) |
| 1593 Spend | `taskdesk/finance_spend.py`, `templates/finance/spend.html` + `_spend_*.html`, `static/css/finance_spend.css`, `tests/test_finance_spend.py` |
| 1594 Risk | `taskdesk/finance_risk.py`, `templates/finance/risk.html` + `_risk_*.html`, `static/css/finance_risk.css`, `tests/test_finance_risk_view.py` |
| 1595 Paths | `taskdesk/finance_paths.py`, `templates/finance/paths.html` + `_paths_*.html`, `static/css/finance_paths.css`, `taskdesk/finance_apply.py`, `tests/test_finance_paths.py` |
| 1596 polish | the files of 1593-1595 (phone and dark fixes), `tests/e2e/walk.py` (finance checks), the as-built screenshots (design archive) |
| 1599 docs | `docs/ARCHITECTURE.md`, the wiki's Task Desk page |
| 1600 deploy | `deploy/smoke.sh` (the three pages, a 404 counts as "not in this build"), skills |

**Gate:** `uv run ruff check . && uv run pytest -q -p no:cacheprovider tests --ignore=tests/e2e`.
Database tests run in the throwaway schema built from `db/ORDER`.

## Review findings the build must not repeat (from the concept review)
- State each count once in the subtitle.
- Start the quota window from the reset time minus 7 days.
- Give the projects table a "No project" row so the rows add up to the total.
- A legend's "Other projects (N)" counts only projects with spend in the window.
- Compute per-row figures from the same period as their numerator.
- The sizing cards and the rate table use the same row set.
- Stacked group tables share one `colgroup` (`table-layout: fixed`).
- One thin rule (n < 5), the same in the grid, the table and the ladder.
- Survival P90 ticks within 0.2 h of each other are offset.
- Spell out the plural ("1 row").

## Spend view and the shared view layer (task 1593), as built
Risk (1594) and Paths (1595) reuse these; do not fork them.
- **`taskdesk/finance_view.py`** (pure helpers):
  - formatting: `fmt_money`, `fmt_pct`, `plural`, `fmt_day`, `fmt_when`, `eastern_month`, `month_days`;
  - colours: `lane_colour`, `project_series(spend, names, top_n, colour_of)`. Project colours follow `ui.project_colour` unless two series would collide; slot 3 is cash and slot 7 is Other;
  - the daily stacked chart: `stacked_chart(...)`, drawn by the `stacked_svg` macro (with `axis_ticks`, `day_fraction`, `svg_path`);
  - `how_context(...)`: the numbers for the "How this is computed" note that all three views include.
- **Daily charts show four weeks at most** (`CHART_DAYS = 28`, `chart_first`). The totals and tables keep every day, and the page says so once the range is cut. Quota windows that ended before the first day shown are left out, both in the bands and in the phone's "Per quota window" list. The chart legend counts only projects with bars on the days shown (`finance_spend._chart_series`).
- **Band labels** are placed right to left, so the current window always shows: at its band's start when it fits, otherwise ending at the plot's right edge. An earlier label is drawn only inside its own band and clear of the label to its right. Every band has a `<title>` with its whole label.
- **Templates:**
  - `finance/_macros.html`: `sec`, `more`, `kpi`, `fig`, `money`, `pct`, `pill_project`, `pill_lane(lane, colour)`, `tag`, `none_v`, `legend`, `stackbar`, `colgroup` (the one shared colgroup for stacked tables), `stacked_svg`, `pbars`;
  - `finance/_how.html`: the definitions note; `finance/page.html` loads `static/js/finance.js`, which opens `more` blocks on desktop and handles the projects dropdown (the CSP blocks inline scripts).
- **CSS:** shared styles are in `finance.css` and the Spend-only ones in `finance_spend.css`, tokens only. Ledger sources are clamped to two lines, with the whole note on hover.
- **`fin_db.cash_month`** rows also carry `amount_usd`, `cadence`, `spread_months` and `starts_on`, for the ledger's Basis column.
- **Pills in the tables** take the chart's colour, so a pill matches its bars. A project inside "Other" shows grey.
- **Subset selection:** cash, the cash KPI and lane cash always use the whole ledger and fleet-wide metered shares (cash is not split by project). The page says so.
- **`project=none`** (task 1621) selects rows without a project (`agent_task_dash` shows a NULL project as `(none)`); `project=none,<project key>` lists both. With it the list shows an on "No project" chip that drops only `none`. Every view links its "No project" figures with it: Spend's cells and chart segments, Risk's committed bar, and Paths' route group and portfolio row (Risk and Paths added in the main agent's review; they landed after the brief).
- **Rows with a cost but no done event** (a few rows on the live data) count in "to date", matching `costed=1&state=done`, but cannot be placed on a day. The chart says so.

## Risk view (task 1594), as built
- `taskdesk/finance_risk.py` `context(store, sel)`. Fleet-wide whatever is selected: the rate manual, quota risk, lane curves, size stats. Filtered to the selection: committed bars, started rows past P90, far-off rows. The page says so.
- **`QuotaRisk.fan`** (additive): `(time, p10, p50, p90)` at now, each day boundary and the reset. The fan chart draws it.
- **New `Filters` fields** (all in the `fin_task_facts` clause, each with a list chip): `timed` (`done_at > first_start_at`, the rule behind hours to done), `has_cost` (`cost_usd IS NOT NULL`, unlike `costed` which is above $0), `done_after` (done at or after Eastern midnight of the date), `done_before`.
- **Done-row links carry `kind=task`.** The list's Done tab also counts done epics and admin rows, so a link for "done rows" without it lists more than the figure.
- P90 ticks: one row per lane (labels in the gutter), so ticks closer than 0.2 h never overlap.
- **Counts with no link** (no `Filters` field expresses them): rows with a known cost in the sizing cards (includes Local/Gemini $0 rows), "sized" rows, the open rows past their lane's P90 in the lane table, open sized main-agent rows. Each is listed as text next to rows that do link.
- Practice change constants: `PRACTICE_PROJECT`, `PRACTICE_ON`, `PRACTICE_NOTE` in `finance_risk.py`.
- `.pbars` styles moved from `finance_spend.css` to `finance.css` (Risk uses them on phones).

## Paths view and `finance_apply` (task 1595), as built
- **`finance_paths.compute(store, now, sel=None) -> Paths`** is the one source of the suggestion numbers: it builds the `quota` input (ended windows, cap windows, risk %, `extra_per_month=100`, headroom, committed dollars) and the `cash` input from the stores. The page and `finance_apply` both call it. The page passes the selection, so its route and order cards list only the selected rows, but every card keeps its number for all projects, which is what `apply N` acts on. `review` and `resize` are always fleet-wide.
- **Comments:** the Paths page loads `/notes/task/<epic id>` into a div with htmx (`FINANCE_TASK` in `finance_paths.py`). It is the only form on the Finance pages.
- **`finance_apply`:** `python -m taskdesk.finance_apply <number|key> [value] [--apply] [--dsn DSN]`, default role `service=agent_db` (refuses `taskdesk_app`). Writes with `task_edit` and `note_add` with the main agent's key as actor. `route` replaces any `lane:*` label with the target's; `order` raises rows to 3/2/1 by thirds of the project order and never lowers one (main-agent review). `finance.Sizing.n_far` (additive) counts every done row above its size's cost P90; `far_off` lists only the newest 8, so counts use `n_far`. The scorecard and the resize card agree; `resize` needs the size. Started rows are skipped and named. Exit codes: 0 ok, 1 a change refused by the database, 2 unknown suggestion or bad value, 3 nothing to apply (tier and review have no automatic action).
- **Counts with no link** (no `Filters` field expresses them): rows with a suggestion and the saving (a suggestion is a rate rule, not a row property), main-agent and unsized open rows, sums of two sizes or lanes in the scorecard (Local XS+S, Opus non-L), costed rows of the scorecard, review and plan rows (the list's `q` is a substring match, not "starts with"), rows above their size's P90.
- **Not built:** the concept's Antigravity allowances line (not in the brief), and the portfolio's "next phase" column.

## Efficiency view (task 2507), as built
`GET /finance/efficiency[?kind=reviews]`, the tab after Usage. Files: `taskdesk/finance_efficiency.py`,
`templates/finance/efficiency.html`, `static/css/finance_efficiency.css`, `tests/test_finance_efficiency.py`. Read only;
server-rendered, bars and chart as SVG, no script and no inline style.

**Data.** The views `worker_efficiency` and `time_results` (migration 050, task 2500) and the model labels of
`agent_models`, read by `FinanceStore.efficiency()` and `time_results()` (cached 60 s).

**Rules.**
- Work (default) and reviews are shown apart; `kind=reviews` switches the whole page. Anything else is work.
- One panel per size in the order S, M, XS, L (XL is split before work starts).
- A model gets a row with 3 or more tasks. Under 20 (`thin`) it is pale and sorts after the others; each part is
  ordered by time to an accepted result.
- The header names the quickest such time only when two or more models of the size have 20 tasks; else "Too few tasks
  per model to compare yet".
- Bar: typical time, then the expected redo (`accepted_minutes` − `typical_minutes`) hatched, a tick at the limit. The
  scale is each panel's own.
- Predicted against real: tasks of `time_results` with a prediction (`limit_minutes` set), by the **raw** prediction.
  Real time is the first run (`first_run_minutes`), which is what the prediction is for. Within the limit = real ≤
  limit (goal 80 to 95 %). Close = typical / 2 ≤ real ≤ typical × 2. Below 20 tasks there is one line and no chart.
  Both axes are logarithmic from 1 minute.
- Tasks whose prediction was changed (`adjustment_id` set) get one extra line with the same two shares by the changed
  values.
- Not split by project (the views have none): a project selection changes nothing here, and the page says so.

**Drill-downs.** `Filters.efficiency` = `<model>.<size>.<work|review>` lists a group; with `accepted=1` only those
accepted the first time. `Filters.predicted` = `work` or `review` lists the finished predicted tasks; `pred_part` narrows
them (`within`, `close`, `changed`, `changed_within`, `changed_close`). The group and acceptance rules in `db.py` repeat
those of `worker_efficiency` (the view has no task ids): change both together. `tests/test_finance_efficiency.py`
compares every group's list with the view.

- **Not in this build**
- Spend B (Sankey), Risk B (curves), Paths A (decision list): not picked. Their code stays in `build.py` as reference only.
- Development triangle and chain ladder: not in the picked Risk A.
- The hardware line shows "import pending" until task 1601 imports the items the owner confirms.

## Spend view (task 2795, phase "19 Reimagined"), as built
Updated Spend (`/finance`) per `docs/PAGES.md` "Spend":
- **KPI strip:** Cash out (monthly cash total and ledger line count), Metered (monthly API-equivalent quota with
  lane-mix bar, stating it is not paid and how many times the cash it is), and Revenue (shown only when recorded
  monthly revenue > 0). The 7-day quota window tile and separate `Metered ÷ cash` tile are removed.
- **One chart ("Where the quota went"):** 4-week daily stacked bars (`--g-*` fills, rounded bars, no outlines), with a
  `by project` / `by model` (`?by=model`) switch. Choosing projects keeps `?by=model` (via hidden input in
  `_header.html` and `static/js/finance.js`) and switching keeps the chosen projects. No quota line, no second axis,
  and no window bands (on desktop or phone; phones render a compact 4-week daily bar SVG).
- **Projects:** top 8 projects by this month's metered spend (name, bar, monthly amount linking to `/list`, and
  same-period cost per task), with any remaining projects collapsed in one closed `<details>` line showing their sum.
  The old 7-column Projects table and Ways of working table are removed.
- **What I pay a month:** three closed `<details>` groups from `fin_ledger` (`Subscriptions and accounts`, `Hardware`,
  `Power`), grouped by `category` / `cadence` (never by item or vendor name), whose sums equal the page's monthly cash
  figure. Each opened item retains its basis and `source`. The separate flat Cash ledger and Subscriptions tables are
  removed from Spend; `finance_usage.subscriptions()` stays unchanged for `/api/usage`.
