# Usage: contract for the Finance > Usage view (epic 1793)

The owner asked for "a page in Task Desk (and the app) to show the usage stats": subscriptions, quota windows and
metered usage that until now were only on the Grafana dashboard. The plan was approved on 2026-12-21 (plan row 1792):
a fourth Finance view next to Spend, Risk and Paths (now Planned). Read this page before working on any of tasks 1795-1800. Where a
brief and this page differ, this page wins. If something here is impossible, stop and say so in your result.

**Status:** built and live (tasks 1794-1800, 2026-12-21).

**Decisions:**
- **D1:** a Finance view, `/finance/usage`, not a tab of its own.
- **D2:** the history chart covers the last 7 days.
- **D3:** subscriptions come from the Finance ledger; a provider with no ledger row shows "price unknown".
- **D4:** the Mac app adds a menu-bar line and View > Usage (Cmd+U); it reads `GET /api/usage`.

## Rules for every piece
- **Read-only.** GET only, no forms of our own, no state buttons. The view embeds no notes thread.
- **Fleet-wide.** Quotas and subscriptions belong to the accounts, not to projects. The Finance header keeps its
  projects dropdown on this view (the switcher must not move), and the subtitle says: "Fleet-wide: the project
  selection does not change this view." Links to other Finance views keep the selection as today.
- **Never fails.** Prometheus down or slow (2 s timeout) renders the page with the empty state per card; the ledger
  part still shows. No 500 because of a metric.
- **One reader.** Every Prometheus call goes through `quota._get` (60 s cache, settings `prometheus_url`, and
  `prometheus_fallback_url` while the first does not answer). No second HTTP client.
- **Eastern time** for every time shown (`views/flow.local_tz()`); resets as "in 3 h 10 min" under a day, else
  "Thu 14:00".
- **Tokens only** (`docs/DESIGN_SYSTEM.md`). Thresholds as the Grafana bands: used `< 70` = `--done` (green),
  `< 90` = `--needs` (amber), `>= 90` = `--prob` (red). A stale reading is drawn in `--mut` with the word "stale".
- **Public repo:** fixtures use the placeholder labels below (`host-a`, `lane-a`, `lane-b`), never real host names.
- **Class names** for this view start with `u-` (`.u-card`, `.u-bar`); never reuse `.chip`, `.kpi` or other shared
  names with different rules.

## The view (`/finance/usage`)

Top to bottom. Desktop 1440 px: sections full width. Phone 390 px: one column, tiles 2 per row, the subscriptions table as one card
per row (grid cards like `.list-tbl` under `max-width: 719.98px`), long sub-lines wrap rather than shrink.

1. **Tiles** (one row of six on desktop): Claude weekly used, Claude 5 h used, Gemini weekly used, Actions minutes
   used, Actions storage used, Subscriptions per month. Each tile: value as `73%` (coloured by threshold), one line
   under it ("resets Thu 14:00", "16 days left in the month", "$108.33 a month, 1 price unknown").
2. **Allowances**: one card per provider, in this order: Claude Max, ChatGPT, Claude API credit, Antigravity Gemini, Antigravity Claude/GPT,
   GitHub Actions (one card per GitHub account, since each has its own quota), Google Flow (where switched on). Each card: two bars (5 h and weekly; Actions: minutes and storage), the % used
   at the end of the bar, the reset line under each bar, and a footer "read 4 min ago" or "stale: no reading since
   Mon 09:12" (stale = older than 15 min, ChatGPT older than 30 min, the API credit older than 1 h, Actions older than 4 h, Google Flow older than 2 days, or `claude_max_scrape_ok == 0`, or `antigravity_signed_in == 0`, which
   reads "signed out"). Actions also shows "month: 66% gone" so minutes used can be compared with time passed, and
   "overage $0.00" from `github_actions_net_usd`. Google Flow has one bar, the month, and shows
   "106 of 1,000 credits left". A provider with no series shows the empty state "No reading".
3. **History** (task 1797): % used over the last 7 days, one SVG at full content width; series Claude 5 h, Claude
   weekly, Gemini weekly, Claude/GPT weekly, Actions minutes. End labels are pushed apart (at least 14 px) so
   they never overlap; series colours are `--pcs-*` tokens, distinct per series. Phone: a bar per series with its
   value now and its 7-day maximum.
4. **Subscriptions**: table of ledger rows with `category in ('subscription','account')` and no `removed_at`, ended
   rows left out (`ends_on` before today). Columns: vendor, item, price (`amount_usd` + cadence), since (`starts_on`),
   next renewal (month: same day next month; year: same date next year; once: "paid"), a month (`fin_db.monthly_usd`
   for the current month). Total row = sum of "a month". Providers shown in Allowances that have no row (Google AI
   Pro today) get a row "price unknown" with no amount, and the total says "+ 1 price unknown". Each vendor links to
   `/finance` (Spend).
5. **Activity today**: Antigravity runs (sum of all `antigravity_runs_today` series), Qwen fallbacks (sum of
   `antigravity_fallbacks_today`), Antigravity tokens (sum of `antigravity_tokens_today`), and Claude metered dollars
   in the current 7-day window (`FinanceStore.metered_daily(since=resets_at - 7 days)` summed; link to `/finance`).
   The day is the exporter's day; the label says "today".
6. **Links** line at the bottom: "Same numbers in Grafana" (`grafana_url`), "Resets on the Calendar" (`/calendar`).

Empty states: Prometheus down = Tiles and Allowances each show "No reading: Prometheus did not answer"; History is
hidden; Subscriptions and the ledger part of the tiles still show.

## Data

### Prometheus metrics (task 1795, `taskdesk/usage.py`)
All instant queries (`/api/v1/query`), except History (`/api/v1/query_range`, `start = now - 7 d`, `step = 900`).
Prometheus keeps old label sets for some metrics: per provider and window, keep the series with the newest sample.

| Metric | Labels used | Meaning |
|---|---|---|
| `claude_max_utilization_percent` | `window` = `5h` \| `7d` | % used (already a percent) |
| `claude_max_resets_at_seconds` | `window` | next reset, unix s; an idle window slides forward on each scrape |
| `claude_max_scrape_ok` | - | 1 = last scrape worked |
| `claude_max_scrape_timestamp_seconds` | - | last scrape, unix s |
| `antigravity_allowance_remaining_percent` | `pool` = `gemini` \| `claude_gpt`, `window` = `five_hour` \| `weekly` | % LEFT: used = 100 - value |
| `antigravity_allowance_resets_at_seconds` | `pool`, `window` | next reset, unix s |
| `antigravity_allowance_read_at_seconds` | - | last read, unix s |
| `antigravity_signed_in` | - | 1 = signed in (several series: all must be 1) |
| `antigravity_runs_today` | `agent`, `kind`, `status` | runs today; sum all |
| `antigravity_fallbacks_today` | `agent`, `kind`, `reason` | fallbacks to local Qwen today; sum all |
| `antigravity_tokens_today` | `agent`, `kind`, `direction` | tokens today; sum all |
| `github_actions_private_quota_minutes_used` / `github_actions_private_quota_minutes` | `owner` (GitHub account; optional) | minutes used / included this month |
| `github_actions_private_storage_gb` / `github_actions_private_storage_quota_gb` | `owner` | storage used / included |
| `github_actions_month_hours_elapsed` / `github_actions_month_hours_total` | `owner` | how much of the billing month has gone |
| `github_actions_net_usd` | `owner` | overage billed this month |
| `github_actions_usage_last_success_timestamp_seconds` | - | last good read, unix s |
| `chatgpt_used_percent` | `window` = `5h` \| `7d`, `plan` (optional) | % used (already a percent); no series = no ChatGPT card |
| `chatgpt_resets_at_seconds` | `window`, `plan` | next reset, unix s; one that has passed reads "not known" |
| `chatgpt_read_at_seconds` | - | last good reading, unix s; old after 30 min (the exporter runs every 10 min and keeps the old numbers when a reading fails) |
| `quota_planner_api_credit_used_usd` / `quota_planner_api_credit_limit_usd` | - | Claude API credit of the month; no series or a limit of 0 = no card |
| `quota_planner_api_credit_cycle_end_seconds` | - | end of the credit's month, unix s; one that has passed reads "not known" |
| `quota_planner_api_credit_closed` | - | 1 = agents may not spend it now ("closed for agents"; a state, not a fault) |
| `quota_planner_last_run_timestamp_seconds` | - | the planner's last run, unix s: the credit's read time, old after 1 h |
| `flow_credits_remaining` | - | Google Flow credits left of the month's 1,000; daily extras can lift it above that |
| `flow_credits_reset_timestamp_seconds` | - | next monthly reset, unix s |
| `flow_credits_read_at_seconds` | - | last good read, unix s (once a day) |

Recorded response (instant query, labels replaced by placeholders; the real one also carries `host`, `instance`,
`job`):

```json
{"status":"success","data":{"resultType":"vector","result":[
 {"metric":{"__name__":"claude_max_utilization_percent","host":"host-a","window":"5h"},"value":[1797861065.482,"3.6"]},
 {"metric":{"__name__":"claude_max_utilization_percent","host":"host-a","window":"7d"},"value":[1797861065.482,"73.1"]}]}}
```

```json
{"status":"success","data":{"resultType":"vector","result":[
 {"metric":{"__name__":"antigravity_allowance_remaining_percent","host":"host-a","pool":"gemini","window":"weekly"},"value":[1797861065.490,"35"]},
 {"metric":{"__name__":"antigravity_runs_today","agent":"lane-a","host":"host-a","kind":"task","status":"SUCCESS"},"value":[1797861065.497,"0"]}]}}
```

A range query puts its points in `data.result[].values` (a list of `[ts, "value"]`), not `value`.

`usage.py` exposes:

```python
@dataclass
class Window:          # one bar
    label: str         # "5 h", "Weekly", "Minutes", "Storage", "Monthly"
    used_pct: float | None
    resets_at: datetime | None   # None for Actions (month end instead)
    detail: str = ""   # "1,381 of 2,000 min", "0.51 of 0.50 GB"
    left: str = ""     # "619 of 2,000 min": the page's "Left" column; not in the API

@dataclass
class Allowance:       # one card
    key: str           # "claude", "chatgpt", "claude_api", "gemini", "claude_gpt", "actions", "flow"
    name: str          # "Claude Max", "ChatGPT Plus", "Claude API credit", "Antigravity Gemini", "Antigravity Claude/GPT", "GitHub Actions (private repos)", "Google Flow"
    windows: list[Window]
    read_at: datetime | None
    stale: bool
    note: str = ""     # "signed out", "month: 66% gone · overage $0.00"

@dataclass
class Usage:
    ok: bool           # False = Prometheus did not answer
    allowances: list[Allowance]
    today: dict[str, int]   # runs, fallbacks, tokens
    read: datetime     # when this was computed

def usage(now: datetime | None = None, fetch=None) -> Usage: ...
def history(now: datetime | None = None, fetch=None) -> dict[str, list[tuple[datetime, float]]]: ...   # task 1797
```

### Ledger (task 1796)
`FinanceStore.ledger()` (exists), filtered as in View 4, and `fin_db.monthly_usd(row, first_of_month, kwh=None)`.
No new SQL, no migration.

### `GET /api/usage` (task 1798, `taskdesk/views/usage_api.py`)
Same login rules as every route (`APIRouter(dependencies=[Depends(deps.require_login)])`). Shape:

```json
{"ok": true, "read": "2026-12-21T15:31:05-05:00",
 "allowances": [
  {"key": "claude", "name": "Claude Max", "stale": false, "read_at": "2026-12-21T15:26:00-05:00", "note": "",
   "windows": [{"label": "5 h", "used_pct": 3.6, "resets_at": "2026-12-21T18:00:00-05:00", "detail": ""},
               {"label": "Weekly", "used_pct": 73.1, "resets_at": "2026-12-24T14:00:00-05:00", "detail": ""}]}],
 "today": {"runs": 0, "fallbacks": 0, "tokens": 0},
 "subscriptions_month_usd": 108.33, "subscriptions_unknown": 1,
 "url": "/finance/usage"}
```

Times are ISO 8601 with offset, Eastern. `ok: false` returns 200 with empty `allowances`.

## Files and owners

| Task | Files |
|---|---|
| 1794 | `docs/USAGE.md` (this page) |
| 1795 | `taskdesk/usage.py`, `tests/test_usage.py`, `tests/fixtures/usage/*.json` |
| 1796 | `taskdesk/views/finance.py` (VIEWS entry + route), `taskdesk/finance_usage.py` (`context(store, sel, lanes)`), `taskdesk/templates/finance/usage.html` + `_usage_*.html`, `taskdesk/templates/finance/_header.html` (switcher entry only), `taskdesk/static/css/finance_usage.css`, `deploy/smoke.sh`, `tests/e2e/walk.py`, `tests/test_finance_usage.py` |
| 1797 | `taskdesk/usage.py` (`history`, additive), `taskdesk/templates/finance/_usage_history.html`, `finance_usage.css` (additive), `tests/test_usage.py` (additive) |
| 1798 | `taskdesk/views/usage_api.py`, `taskdesk/app.py` (`ROUTER_MODULES` line), `tests/test_usage_api.py`, `docs/ARCHITECTURE.md` (route table line) |
| 1799 | private Mac app repo (not here) |
| 1800 | docs site Finance screens page, this page's "Built differently" |
| 2910 | `taskdesk/config.py` (setting), `taskdesk/usage.py` (reader), `taskdesk/finance_usage.py` (month window), `tests/test_usage_flow.py` |

Views are wired the way the other Finance views are: `VIEWS["usage"] = ("/finance/usage", finance_usage, 1796)` and
`finance_usage.context(store, sel, now=None, *, lanes)` returns `ready: True`, `subtitle` plus the view's data, like
the other three. `page.html` then renders `finance/usage.html` and links `/static/css/finance_usage.css`; it does not
change.

## Staged in the mockups
Mockups (desktop and phone, dark and light) are in the private design archive, `usage/`. They use the live values of
2026-12-21: Claude weekly 73 %, Gemini weekly 65 %, Actions 1,381 of 2,000 min and storage 0.51 of 0.50 GB (red).

## Built differently / gaps
(Workers add a section per task here.)

### Task 1795
- Actions is stale only after 4 h, not 15 min: its collector runs every 3 h (`ACTIONS_STALE_DELTA`). Claude and
  Antigravity keep the 15 min rule.
- `usage()` reads one metric per request (19 instant queries, cached 60 s by `quota._get`); a cold read took 0.02 s on
  the home network.

### Task 1796
- Border token: the contract says `--line`; the token set has `--bd` (and no `--line`), so cards, bar tracks and table
  rules use `--bd`.
- `grafana_url` is not in `context(...)`: it has no settings access, and `page_context` already puts `grafana_url`
  (with the standby fallback, task 565) into every page, so the Links line reads that.
- Smoke: no other finance path was listed in `deploy/smoke.sh`, so `/finance/usage` is added to the page list on its
  own (title "Finance"). `tests/test_view_finance.py` now expects four switcher links and lists Usage.
- The Claude metered-dollars tile is left out when the weekly reset is unknown. Actions bars show "resets <month
  start>" for the end of the billing month.
- The `usage.py` "Actions stale" comment now says 4 h.

### Task 1796 review
- Resets more than 6 days out read "Fri 1 Jan" (a bare weekday read as this week); Actions storage has no reset line
  (it is a level, not a monthly counter).
- Read ages over 2 h read "1 h 19 min ago" style; dates in the subscriptions table are "1 Dec 2026" in both columns;
  a `once` row says "once, spread over N months" and renews "one-time".
- Section names: "At a glance" (was "Tiles"), "Activity" with one line saying which counts are today and which are the
  7-day window. Column "Per month", total "Total per month".
- Phone: the Finance switcher is one row of four (`finance.css`).

### Task 1797
- Prometheus does the arithmetic: Antigravity used is `100 - remaining` and Actions minutes % is
  `100 * used / quota` in the range query itself (`usage.HISTORY_SERIES`), so the series line up on Prometheus'
  own 15-minute steps. One query per series; a failing one is left out.
- The chart geometry (x by time over the 7 days, Eastern day ticks, end labels pushed 14 px apart) is computed in
  `finance_usage.history_chart`; the template only draws it. (Chart removed by task 2717.)

### Task 1800
- The subscriptions rows and total come from one helper, `finance_usage.subscriptions(store, today)`, used by the
  view and by `GET /api/usage`.

### Task 2143
- The Actions exporter labels its series with `owner`, the GitHub account. Each account gets its own card (key
  `actions:<owner>`) and history line (`Actions, <owner>`), in name order. Without the label there is one card with
  key `actions`, as before; an unlabelled series next to labelled ones is a leftover and is ignored.
- The two Actions tiles show the account closest to its limit and name it.

### Task 2717 (B2 Usage)
- Replaced `/finance/usage` with the verdict-first layout (`docs/PAGES.md` "Usage"): headline sentence, one-line key,
  one row per window ordered riskiest first (red, amber, then by higher of `even` and `used`, with `Just reset`
  without projection sorted by `used`), 7-day sparklines (including GitHub Actions storage), "Hardly used" under 5%,
  and "Where the week went" since the main allowance's last reset with `/list` drill-downs (`Filters.done_since`).
- Removed "At a glance", the large 7-day history chart (`_usage_history.html`), and "Activity" from `/finance/usage`.
- Moved Subscriptions unchanged to `templates/finance/spend.html` (below Cash ledger) with styles in `finance_spend.css`.
- `usage.history` now includes `"Actions storage"` and wraps each series in its own `try`.
- `GET /api/usage` keeps its response unchanged.

### Task 2910 (Google Flow credits)
- Off by default: `TASKDESK_FLOW_CREDITS=1` adds the row and the three `flow_credits_*` queries. Without it nothing
  changes, neither on the page nor in `GET /api/usage`. With it, the API has one more card, key `flow`, window
  `Monthly`.
- The plan's 1,000 credits are the constant `usage.FLOW_MONTHLY`, since no metric carries them. Used is 1,000 minus
  the balance, never below 0. As long as credits are left it shows at most 99 %, so "Used up" always means a real 0.
- The month runs from the same New York day and time one month before the reset (`finance_usage.month_before`; a reset
  on March 31 starts on the last day of February). The verdicts are the ones of every other window.
- No balance in Prometheus gives "no reading". A reading counts as old after 2 days, and also once its reset has
  passed: the balance is then last month's, and the row says "reset time not known" until the next reading.
- No 7-day line and so no 48-hour rate: "Runs out early" follows from the month's average alone.

### Task 3418 (ChatGPT, Claude API credit, "All quotas")
- Two more allowances after Claude Max: `chatgpt` ("ChatGPT" and the plan; windows `5 h` and `Weekly`, both with a
  7-day line) and `claude_api` ("Claude API credit", window `Monthly`). Their queries run apart from the others: a
  failing or unreadable one leaves its own card out or old, never another card. `GET /api/usage` has them in the same
  shape.
- The page has an "All quotas" table under the summary with every window; the "Hardly used" line is gone
  (`docs/PAGES.md` "Usage").
- "Left" is the remaining amount ("619 of 2,000 min"), not `detail`, which counts what is used for Actions and the
  credit.
- A ChatGPT reset that has passed reads "not known", as the credit's and Google Flow's do.
- The headline sentence looks at all windows, so fresh readings under 5 % no longer read as "No reading since".
