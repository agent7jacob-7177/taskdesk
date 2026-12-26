# Calendar: contract for epic 1559

The mockups were approved on 2026-12-17 (decision): the Month view is the default, rows and colours are **lanes** in the first build
(grouping by project comes later), and Claude/Gemini quota reset times appear on the calendar. Read this before working on any
of tasks 1561-1568. Mockups: the design archive (kept privately, not in this repository): month, week and day views. They are the visual
spec for layout, sizes and encodings. Data in them is a snapshot from 2026-12-17 except where the caption below says "staged".

## Rules that hold for every piece

- **Read-only.** GET routes only, no forms, no buttons that change state (Task Desk rule: interaction goes through notes and
  comments). The day view's hint "Comment on a task 'do this Fri 9am'" is text, not a control.
- **Eastern time** everywhere (`views/flow.local_tz()`); day boundaries are Eastern midnight.
- **Tokens only** (`docs/DESIGN_SYSTEM.md`): no new hex colours. Lane colours use the solid project hues
  `--pcs-*`: each lane's `colour_slot` in the registry, anything without a lane 7 (`--pcs-6` is kept for now, due and failures, so no lane uses it). In the example seed: `alpha-main` 0, `beta` 1, `gamma` 2, `alpha` 3, `owner` 4, `delta` 5.
  Status is shown by shape, never by a second colour: solid = ran, striped = running, dashed outline = planned start,
  `--pcs-6` outline + ⚑ = due date, hatched background = future.
- **Counts must match the list.** Every count and bar links to `/list` with the matching filters (lane, done-on day), built
  from the same `Filters` clause as the list (ARCHITECTURE "Drill-down counts must match").
- **View switcher stays put.** Month / Week / Day sits at the same place on every view; controls only one view has go on its
  far side (DESIGN_SYSTEM rule, checked by the walk).
- No calendar library. Jinja + htmx + plain CSS (`static/css/calendar.css`), positions computed on the server as percentages.

## Views

### Month (default, `/calendar`, `/calendar/month/2026-12`)
- **Today strip** on top (when the month holds today; also on Week and Day when they hold today): four parts — the date
  with done count and routine jobs left, running tasks (as Live counts them, excluding quiet tasks), what starts today,
  and the owner's next three due dates from open tasks.
- Grid Sun-Sat (weeks run Sunday to Saturday, task 1622), 5 or 6 weeks (no Week column: its totals sit on the Week view).
- **Past day:** day number, done count (`N done`, or `N done, a <Month> high` on the month's highest day) linking to
  `/list?done_on=...`, cell shaded by `n / max(n)` of the visible month (`color-mix` of `--pcs-0`, 0-20 %), and a 5 px
  bar split by lane (`--g-*`, widths = counts, each segment linking to `/list?done_on=...&assignee=...`).
- **Today:** outlined with `--acc`; only `N start, M jobs` (when non-zero), because the Today strip has the rest.
- **Coming day:** routine jobs (`daily` + `weekly`) as a count (`N jobs`); planned starts, due dates, one-off jobs and
  weekly quota resets sorted by time (at most 3, then `+N more` linking to the day view; a task starting and due on one
  day is one entry).
- **Show menu** (`<details>` with links, no JS required): Planned starts and due dates (on), Weekly quota resets (on),
  Routine jobs, every run (off), 5-hour quota resets (off), and Lane (all). Marks non-default choices as `Show · N`.
  Query parameters (`show=`, `lane=`) stay unchanged.
- **Key under the grid:** only the lanes that appear in the month (`--g-*`), "Stronger colour = more finished", and the
  colours for starts, due and quota resets.
- **Phone (< 720 px):** Today strip, then the next seven days as cards, then the month as a compact 7-column grid with
  day numbers only. Clicking a cell opens the day view for that date.

### Week (`/calendar/week/2026-12-13`, Sunday to Saturday)
- One row per lane. Each task run is a bar from start to end; overlapping runs pack greedily into tracks, at most 7 tracks
  per lane, the rest counted as "+N stacked" under the lane name. Bars shorter than 2 px are drawn 2 px wide.
- Running bars end at now and are striped. Bars that started before the window get a dark left edge (`.clip`).
- Now line `--pcs-6` with its "now HH:MM" pill **below** the grid (never over the axis labels); future area hatched.
- Planned starts and due dates in the future: a 10 px marker with the label beside it, flipped to the left side when the
  marker is within 260 px of the right edge; due markers on the lane's second track so they never cover a planned label.
- **Scheduled jobs** rows: `high` = one grey band with the day's run count and status ("≈ 1,250 runs/day · all ok");
  `hourly`/`daily` = ticks (solid past, dotted future, `--pcs-6` for a failed run); `weekly`/`once` = labelled chips.
- **Subscriptions** row: quota reset markers (see Quota).
- Summary cards above: finished this week, median run time, running now, dated items ahead, recorded API cost
  (`sum(cost_usd)` of runs finished this week).

### Day (`/calendar/day/2026-12-17`)
- Window = the last 12 h and the next 24 h around now for today; 00:00-24:00 for any other date. Same timeline component as
  the week at hour granularity (3 h axis labels, last label at the window end), bars labelled `#id title` when wider than
  70 px, at most 6 tracks per lane.
- Agenda panel on the right: the next 8 days of planned starts, due dates, one-off jobs, weekly jobs and quota resets,
  grouped by day.

## Data

### Task runs, done counts, dated items (task 1561, in `db/migrations/000_baseline.sql`)
SECURITY DEFINER read functions (granted to `taskdesk_app`, `agents`, `grafana_ro`), all taking `timestamptz` bounds:
- `calendar_done_daily(p_from, p_to)` → `day date, lane text, project text, n int, cost_usd numeric`. Done time = the
  latest `agent_task_events` row with `kind='done'`, counted only while the row's status is `done` (matches the list);
  `day` in the configured zone (America/New_York today).
- `calendar_runs(p_from, p_to)` → `id, title, lane, project, size, status, started_at, ended_at` for every run that overlaps
  the window: start = first event of kind `claimed`, `started` or `running`; end = the `done` event, null only while the
  row is `claimed`/`running`; a run that stopped another way (failed, cancelled, held) ends at its last event.
  Rows with no start event are skipped.
- `calendar_dated(p_from, p_to)` → `id, title, lane, project, status, start_after, due_at` for rows not cancelled with either
  date in the window, plus open rows whose due date has passed (overdue).
- Lane = `assignee`; the main agent's interactive lane (`alpha-main`) and the main agent's own lane (`alpha`) stay separate lanes (labelled from the registry, e.g. "alpha · main").
- Built: `agent_task_events_kind_at` index on `(kind, at)` (added in 026). On a small table EXPLAIN shows a seq scan; the index starts to matter as the table ages. A reopened row is one run from its
  first start: open while it is active again, ended at its last event when it stopped another way.

### Job occurrences (task 1562)
The collector adds to each job's `detail` JSON:
- `freq`: `high` (runs every 15 min or more often), `hourly`, `daily`, `weekly`, `monthly`, `once`.
- `occurrences`: ISO timestamps of the runs in the next 14 days, at most 60; omitted for `high`.
- `runs_per_day`: number, for `high` jobs.

Sources: Hermes cron via croniter (or the job's `every Nm` / `once at` form), systemd via
`systemd-analyze calendar --iterations=N`, launchd from `StartCalendarInterval` / `StartInterval`. The page never parses the
human `schedule` text. Past runs use `last_run_at` / `last_status` only (no run history in the first build).

### Quota resets (task 1563, `taskdesk/quota.py`)
Read from Prometheus (`TASKDESK_PROMETHEUS_URL`, default `http://localhost:9090`), cached 60 s, 2 s timeout:

| Metric | Labels | Meaning |
| --- | --- | --- |
| `claude_max_resets_at_seconds` | `window` = `5h`, `7d` | next reset, Unix seconds |
| `claude_max_utilization_percent` | `window` | % used |
| `claude_max_scrape_ok` | | 0 = numbers are stale |
| `antigravity_allowance_resets_at_seconds` | `pool` = `gemini`, `claude_gpt`; `window` = `five_hour`, `weekly` | next reset |
| `antigravity_allowance_remaining_percent` | `pool`, `window` | % left |

`quota_events(from, to)` returns `{at, provider ('Claude Max' | 'Gemini (Antigravity)' | 'Claude/GPT (Antigravity)'), window
('5h' | 'weekly'), used_pct}`:
- next reset of each window as read; weekly resets repeated every 7 days through the range (`used_pct` only on the first);
- 5 h resets only within the next 24 h (later ones are not known);
- past resets in the range from `query_range` points where the `resets_at` value moved on after the old value had
  come (an idle window's reset time slides forward every scrape; that is not a reset); one event per provider, window
  and minute (Prometheus keeps several series per metric);
- Prometheus unreachable or `claude_max_scrape_ok == 0`: no events for that provider and `stale=True`; the page shows
  "quota data unavailable" in the Subscriptions row, never an error.

Display: month = chips for weekly resets ("⟳ Claude weekly reset 20:00 · 33 % used") and today/tomorrow's 5 h resets;
week/day = Subscriptions row with a marker per reset, labelled provider + window + used %.

### Endpoint (task 1564, `taskdesk/views/calendar.py`, `taskdesk/calendar_db.py`)
`GET /api/calendar?from=ISO&to=ISO&granularity=day|hour&lane=...` returns JSON:
```
{"now": ISO, "tz": "America/New_York",
 "days":   [{"day": "2026-12-16", "done": 127, "by_lane": {"alpha-main": 80, ...}, "top_projects": ["ops", "demo"]}],
 "runs":   [{"id": 1477, "title": "...", "lane": "alpha", "start": ISO, "end": ISO|null, "running": true}],   // hour only
 "events": [{"at": ISO, "kind": "due|plan|once|weekly|daily|hourly|quota", "label": "...", "task_id": 1477|null,
             "job_id": 13|null, "lane": "alpha"|null}],
 "jobs":   [{"host": "alpha", "freq": "high", "runs_per_day": 1250, "ok": true}],
 "quota":  {"stale": false}}
```
The HTML views render from the same functions the endpoint uses (one code path).

## Files and owners

| Task | Files |
| --- | --- |
| 1560 | `docs/CALENDAR.md`, the design archive |
| 1561 | the calendar functions in `db/migrations/000_baseline.sql`, `tests/test_calendar_db.py` |
| 1562 | the schedules collector (a separate component), its tests and README |
| 1563 | `taskdesk/quota.py`, `taskdesk/config.py` (one setting), `tests/test_quota.py` |
| 1564 | `taskdesk/calendar_db.py`, `taskdesk/views/calendar.py`, `templates/calendar/`, `static/css/calendar.css`, nav entry in `base.html`, `app.py` ROUTER_MODULES line, `tests/test_calendar.py` |
| 1565, 1566 | `templates/calendar/` timeline + agenda partials, `calendar.css`, `views/calendar.py`, tests |
| 1567 | phone CSS, `tests/e2e/walk.py`, `docs/ARCHITECTURE.md`, the wiki's Task Desk page |
| 1568 | deploy, `deploy/smoke.sh` (404 = page not in this build), as-built screenshots in the design archive |

## Staged in the mockups
Two planned starts were staged: no row had a future planned start that day. The
API cost card ($0.00) is a placeholder until the cost column is filled for Claude Code runs.

## Built differently / gaps (task 1564)
- `/api/calendar` also returns `"live": {"running", "queued"}` (today's cell). `days` lists only days with done work. Rows with a
  planned start or due date that are `done` are left out of `events`; overdue open rows appear only on their own due day.
- Jobs without a `freq` in `detail` (older collector) are skipped, not guessed. `monthly` jobs get the weekly chip. `runs_per_day` of
  `hourly`/`daily` jobs is 24/1 when the collector gives none. "Jobs: every run" counts only runs known from `occurrences`
  (14 days, at most 60 per job) plus `runs_per_day` of `high` jobs.
- Filters: toggles are links (`show=`), the Lane dropdown is a `<details>` of links at the start of the filter row (in the top bar its changing width moved the buttons and the switcher); the range has a fixed width; the
  mockup's Project and Group-by dropdowns are not built (lanes only in this build). Cell height is a minimum (grows for a busy today).
- Day and Week were added by tasks 1565/1566 (see below). The phone month layout is described under task 1567.
- Screenshots: in the design archive (task 1564, desktop and phone).

## Built differently / gaps (tasks 1565, 1566)
- One timeline partial serves week and day. Track widths used for packing are nominal (week 960 px, day 720 px, also the track's
  min-width), so on a phone the timeline scrolls horizontally inside its own box with sticky lane names; the page itself does not.
- Label widths for markers are estimated from text length (about 5.8 px per character), not measured.
- Hourly/daily ticks: past ones come from `last_run_at` (one per job), future ones from `occurrences`. Quota labels of past resets may run
  under the now line. Overflow beyond the track cap is counted ("+N stacked") but not reachable from the timeline; use the list.
- Day agenda for a past/future date starts at now (or that date when later) and shows 8 days; the footer hint is text only.
- Screenshots: in the design archive (tasks 1565 and 1566).

## Built differently / gaps (task 1567)
- **Phone month (< 720 px):** a list of week groups (`.mweek`, `display: contents` on desktop so the 8-column grid is unchanged). Each
  group starts with its total ("370 done", "341 done so far + 1 dated ahead", "3 dated + weekly jobs"); a total that is switched off
  (Done toggle off) is not drawn at all, so there are no orphan lines. Every day of the grid is kept, with its weekday; an empty future day is one
  muted line; out-of-month days are a fainter tile (`--surf` 45 %, not faded with opacity, which broke contrast). Today is outlined only (a tint under the heat took text below 4.5:1). Chips use the
  same inner `.ct` 2-line clamp as desktop.
- Month "Jobs: every run" line (`.mc .bg`) is in the flow, pushed to the bottom of the cell (`margin-top: auto`), no longer absolute.
- **Phone week/day:** the timeline scrolls inside `.tl-scroll` with sticky lane names (`--lw` 104 px); the page itself does not scroll sideways
  (checked at 360 and 390 px by the walk). The Day agenda is below the timeline.
- **Dark-theme contrast** (`scripts/calendar_contrast.py`, asserted by `tests/test_calendar_contrast.py`): text uses the text-safe `--pc-N`
  tokens, never the solid `--pcs-N` fills (they are 3:1 or less on dark surfaces); "+N more" and today's number use `--tx` (`--acc` measured 4.48:1 on the busiest cell in light).
  Changes to get there, all with existing tokens: month heat cap 50 % -> 20 % (muted text on the busiest cell was 4.3 dark / 2.8 light);
  due and one-off chips tint over `--surf` instead of over transparent; bars no longer use `opacity: .9` (white on `--pcs-5` was 4.4 light);
  marker labels use `--tx`; past quota labels use `--mut` unfaded; the failed job band is tinted `--pcs-6` 12 % over `--surf`.
  Not covered: text drawn over the striped running bars other than their label chip (solid lane colour), and the faint axis grid lines.

| Pair | Text token | Dark | Light |
| --- | --- | --- | --- |
| muted text on surf | `--mut` | 7.3 | 6.7 |
| muted text on surf2 | `--mut` | 6.7 | 6.2 |
| muted text on busiest month cell | `--mut` | 6.3 | 4.9 |
| text on busiest month cell | `--tx` | 12.2 | 11.6 |
| text on surface | `--tx` | 14.3 | 15.6 |
| today's day number | `--tx` | 14.3 | 15.6 |
| today's day number on busiest cell | `--tx` | 12.2 | 11.6 |
| '+N more' link | `--tx` | 14.3 | 15.6 |
| '+N more' link on busiest cell | `--tx` | 12.2 | 11.6 |
| Month \| Week \| Day, current | `--tx` | 11.6 | 13.0 |
| Show button | `--tx` | 14.3 | 15.6 |
| Show button, active | `--tx` | 10.0 | 11.9 |
| Show menu item | `--tx` | 14.3 | 15.6 |
| Today strip, muted | `--mut` | 7.3 | 6.7 |
| Today strip, text | `--tx` | 14.3 | 15.6 |
| Today strip, link | `--acc` | 8.0 | 6.4 |
| planned chip | `--tx` | 10.7 | 12.5 |
| due chip | `--tx` | 10.9 | 12.3 |
| one-off chip | `--tx` | 10.3 | 12.5 |
| quota chip | `--tx` | 11.0 | 12.6 |
| planned chip on busiest cell | `--tx` | 9.0 | 9.5 |
| due chip on busiest cell | `--tx` | 9.3 | 9.3 |
| out-of-month day | `--mut` | 7.7 | 6.3 |
| legend on bg | `--mut` | 8.0 | 6.0 |
| timeline bar label, lane colour pcs-0 | `--on-acc` | 6.0 | 6.0 |
| timeline bar label, lane colour pcs-1 | `--on-acc` | 5.8 | 5.8 |
| timeline bar label, lane colour pcs-2 | `--on-acc` | 5.9 | 5.9 |
| timeline bar label, lane colour pcs-3 | `--on-acc` | 5.4 | 5.4 |
| timeline bar label, lane colour pcs-4 | `--on-acc` | 5.6 | 5.6 |
| timeline bar label, lane colour pcs-5 | `--on-acc` | 5.3 | 5.3 |
| timeline bar label, lane colour pcs-6 | `--on-acc` | 5.8 | 5.8 |
| timeline bar label, lane colour pcs-7 | `--on-acc` | 6.4 | 6.4 |
| now pill | `--on-acc` | 5.8 | 5.8 |
| marker label (planned, quota) | `--tx` | 14.3 | 15.6 |
| marker label, due | `--pc-6` | 8.6 | 6.0 |
| past quota marker label | `--mut` | 7.3 | 6.7 |
| lane name, sub-line | `--mut` | 7.3 | 6.7 |
| '+N stacked' | `--pc-6` | 8.6 | 6.0 |
| axis tick labels | `--mut` | 7.3 | 6.7 |
| job band (≈ runs/day) | `--mut` | 4.8 | 4.8 |
| job band, failed | `--pc-6` | 8.0 | 5.0 |
| job chip | `--mut` | 6.7 | 6.2 |
| one-off job chip | `--pc-4` | 9.7 | 4.7 |
| agenda: due | `--pc-6` | 8.0 | 5.0 |
| agenda: due, time | `--mut` | 6.8 | 5.5 |
| agenda: one-off | `--pc-4` | 10.1 | 5.0 |
| agenda: one-off, time | `--mut` | 6.7 | 5.7 |
| agenda: planned | `--pc-1` | 8.3 | 6.1 |
| agenda: weekly job | `--tx` | 11.6 | 13.0 |
| agenda: weekly job, time | `--mut` | 6.0 | 5.5 |
| agenda: quota | `--mut` | 6.0 | 5.5 |

- **Review schema:** when `taskdesk_review` belongs to another role, `make_review_schema.sh` reads `REVIEW_SCHEMA` and
  `walklib.py` reads `WALK_SCHEMA` (default unchanged).
- Screenshots: in the design archive (task 1567, desktop and phone, light and dark).

## Changed after the build (task 1622)
- **Weeks run Sunday to Saturday** (decision, 2026-12-17), in the month grid and the week view. One helper,
  `views/calendar.week_start(day)`, gives the Sunday on or before a date: `/calendar/week/{date}` opens the week holding that date
  under its Sunday's address, the month grid starts on the Sunday on or before the 1st and ends on the Saturday on or after
  the last day, and the month header row is built from the first grid row's weekday names, so it cannot disagree with the
  cells. The mockups and the as-built screenshots still show Monday-start weeks. Out of scope: the Graph's
  "Tasks this week" and the list's "Worked on in the last 7 days" are rolling 7-day windows, not calendar weeks.

## Built differently / gaps (B3, task 2719 / 2720)
- `calendar.js` is removed: on a phone, the Today strip sits at the top of the page, followed by the next seven days as
  cards and the compact numbers-only month grid.
- Month lane-split bars and legend swatches use `--g-*` (no text on them), while Week/Day timeline bars keep `--pcs-*`
  under `--on-acc` text.
- 5-hour quota resets are off by default on Month (`?show=...,5h` turns them on); Week and Day still show all quota
  resets in the Subscriptions row when `quota` is on.
- Month header omits the `Today` button and subtitle (`Calendar` + `Month | Week | Day` + `‹ range ›` + `Show`); the
  `Agenda` switcher entry waits for task B4.
