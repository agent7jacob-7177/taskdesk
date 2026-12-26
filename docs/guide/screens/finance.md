# Finance

The Finance views (in the More menu under Money) show the project's cost, quota usage, and the cheapest way to route
work: Spend (a financial statement), Risk (how likely work finishes
on time and within budget), Paths (numbered suggestions to save money), and Efficiency (time to an accepted result per
model and size). Usage (`/finance/usage`) has its own item in the navigation and no switcher.
The owner opens Spend to track spending, Risk to
plan capacity, Paths to act on suggestions, and Usage to see how much of each allowance is
left. A projects dropdown left of the Spend | Risk | Paths | Efficiency switcher
filters the first three views; Efficiency and Usage are fleet-wide.
The figures are computed when the page loads; no model calls are made.

## Spend

The Spend view is the default page at route `/finance`. It presents a financial
statement: cash out, metered quota use, per-project and per-lane breakdowns, and the
ledger.

![Spend view showing KPIs, daily charts, project and lane tables, and the cash ledger](../shots/finance-spend.png)

Route `/finance` · template `taskdesk/templates/finance/spend.html` · view
`taskdesk/views/finance.py`

**Purpose.** Show what is paid (cash) and what is used (metered) each month, broken
down by project and by lane, with the committed cost of open work and the full cash
ledger.

**What you see.**

- **KPI strip** across the top:
  - Cash out: the monthly total from the ledger, with the number of ledger lines and
    whether electricity is an estimate.
  - Metered: the API-equivalent dollars for the current Eastern calendar month, plus
    the to-date total since the first costed row. A small bar chart shows the split by
    lane.
  - Metered divided by cash: how many times the monthly cash is spent on quota.
  - Claude Max 7-day window: the current usage percentage, the window start, and the
    reset time. A warning tone appears when usage exceeds 80%.
  - Revenue: the monthly total from revenue ledger rows, or "None" if no revenue is
    recorded.

- **Daily metered chart** (stacked SVG): metered dollars per day, broken down by
  project. A line shows the 7-day quota usage (right axis). Coloured bands mark quota
  windows. The chart shows at most four weeks; a note says when the range is clipped.
  A second stacked chart shows the same dollars by lane.

- **Projects table**: for each project, the month total, the to-date total, the per-row
  cost, the share of the to-date total, the committed expected cost (average and P90
  from 1,000 simulations), and the cash charged to it. A "No project" row appears when
  some rows have no project, and a "Shared" row carries the cash not charged to one
  project (subscription, power). The totals row sums the averages; the simulated-together row
  gives P50 and P90 for the whole portfolio.

- **Lanes table**: the same columns as the projects table, but grouped by lane (way of
  working). Cash is the subscription split by metered share on the Claude lanes, plus
  power on Local Qwen. A "No lane" row shows domains and developer accounts.

- **Cash ledger**: every cost and revenue item in the ledger, with its basis (how the
  monthly amount is calculated), the monthly figure, the confidence tag, and the source
  note. The hardware line shows no amount and says the
  home-lab purchases are not imported yet, until the owner confirms them.

**What you can do.** Every dollar figure and count is a link to `/list` with filters
that reproduce exactly that number. The project dropdown filters all three views. The
UI is read-only: no button changes a task. The owner writes notes and comments, and the
agents make the changes.

**Data.** Reads `fin_task_facts` (the SQL view) and `fin_ledger` through `FinanceStore`.
The ledger is whole and not split by the project selection. The
metered period is `cost_usd` on done rows dated by `done_at` in Eastern time.

**On a phone.** The daily charts are replaced by simple percentage bars.

## Risk

The Risk view is at route `/finance/risk`. It answers questions about how likely work
finishes on time and within budget.

![Risk view: rate manual, committed bars, quota risk, time to done, sizing check](../shots/finance-risk.png)

Route `/finance/risk` · template `taskdesk/templates/finance/risk.html` · view
`taskdesk/views/finance.py`

**Purpose.** Give the owner a rate manual for every lane and size, the expected cost of
committed work, the quota risk projection, how long work takes per lane, and a sizing
check.

**What you see.**

- **Rate manual**: a heat map grid with lanes as rows and sizes (XS, S, M, L, XL) as
  columns. Each cell shows the average cost per row, the first-pass percentage, the
  chance of rework, and the number of done rows. A full rate table below gives the same
  data in tabular form with P90 cost and median time. Main-agent lanes show "not
  measured" with the share of rows that have a cost.

- **Committed cost**: a horizontal bar chart per project showing the expected cost of
  open routable rows. The bar is the average; the whisker reaches the P90 from 1,000
  simulations. A totals row gives the plain sum of averages and the simulated-together
  P50 and P90.

- **Quota risk**: a gauge showing the percentage of simulated paths that reach 100%
  before the reset. A fan chart shows the 7-day quota projection: the solid line is
  actual usage, the shaded band is the middle 80% of 4,000 simulated paths, and the
  dashed line is the median. Labels show P10, median, and P90 at the reset.

- **Time to done**: a table showing median and P90 hours to done per lane, based on a
  Kaplan-Meier survival curve. A second table lists started rows that have been open
  longer than their lane's P90.

- **Sizing check**: for each size, the average cost, P90 cost, median time, and P90
  time. A bar shows the all-lane average; a tick shows the P90. Far-off rows (above
  the cost P90) are listed by newest.

- **Practice change**: a comparison of cost per row before and after one practice
  change on one project, both named in the code. Both bars share one scale.

**What you can do.** Every count links to `/list` with the appropriate filters. The
project dropdown filters the committed bars and the far-off rows but not the rate
manual, quota risk, or lane curves (those are fleet-wide). The UI is read-only: no
button changes a task.

**Data.** Reads `fin_task_facts` and `fin_ledger` through `FinanceStore`. The rate
manual and lane curves use every done row (fleet-wide). The quota readings come from
Prometheus. Simulations use a fixed random seed, so the same inputs give the same numbers.

## Paths

The Paths view is at route `/finance/paths`. It shows numbered suggestions for how to
spend less or stay inside the quota.

![Paths view: summary KPIs, ladder, numbered suggestions, scorecard, subscription](../shots/finance-paths.png)

Route `/finance/paths` · template `taskdesk/templates/finance/paths.html` · view
`taskdesk/views/finance.py`

**Purpose.** Present actionable suggestions and the data that supports them, so the
owner can pick which paths to follow.

**What you see.**

- **Summary KPIs**: the number of open routable rows, how many have a suggestion, the
  expected total saving, and the monthly revenue.

- **The ladder, per size**: for each size (XS, S, M, L, XL), the three-rung ladder (Local
  Qwen, Claude Code Sonnet, Claude Code Opus). Each rung shows the first-pass rate, the
  average cost, the number of done rows, the share of rows that reach it, and the share
  that finish there. The head shows the cheapest qualifying path. A step with under 20
  done rows or under 85% first-pass is not a route target.

- **Numbered suggestions**: cards for each suggestion, showing its number and key, the
  title, the explanation text, the expected saving, the confidence level (high, medium,
  or low), and the number of rows affected. Each card shows how to apply it: comment
  `apply N` (or `apply N: M` for a re-size) in the comment thread of the task that owns
  the Finance page. That thread is shown at the end of the page and links to the task. The
  agents then make the change through their ingest job; nothing else applies a suggestion.

  The kinds of suggestions are:

  1. **Route**: move rows from their likely lane to a cheaper qualifying lane or the
     ladder starting lower. The apply text sets a `lane:` label.
  2. **Tier**: decide whether to upgrade from Max 5x to Max 20x. No automatic action.
  3. **Order**: order projects by cost against the quota left. The apply text sets
     priorities on open rows.
  4. **Review**: rows that carry no VERDICT line and cannot be counted. No automatic
     action.
  5. **Resize**: done rows that cost more than their size's P90. The owner gives the size in the comment
     (`apply N: M`).

  A route suggestion has high confidence when every cell used has 50 or more done rows and
  medium when 20 or more; with less evidence the row gets no suggestion. Moving an M or L
  row down the ladder lowers confidence by one step (selection bias: local lanes got the
  small, well-specified rows). Order cards are low confidence; the other kinds are medium.

- **Practice scorecard**: a table with five rows evaluating current practices:
  Local first for XS and S, Opus only for L or with a reason, agent review of every
  PR, plan first, and row sizing. Each row shows what the data says, a verdict
  (keep, tune, or not measurable), and how to apply the suggestion by number.

- **Subscription**: Max 5x against Max 20x. Shows the number of windows that hit the
  cap, hours at 100%, the current window's risk, the monthly cost of 20x, and the
  verdict (Stay on 5x or Consider 20x).

- **Route the open rows**: open routable rows grouped by project, each showing its size,
  likely lane, the suggested route, the saving, and the confidence. A link opens the
  full list.

- **Portfolio**: which projects fit into the quota left this week. Each project shows
  its committed average, P50, P90, running total, and whether it fits. Projects are
  taken smallest committed average first.

**What you can do.** Click a suggestion number to jump to its card. Click any count to
open `/list` with the matching filters. Comment `apply N` in the thread on the page to
take a suggestion; the main agent's ingest job carries it out. The UI is read-only: no
button changes a task.

**Data.** Reads `fin_task_facts` and `fin_ledger` through `FinanceStore`. The
suggestions are computed by `finance_paths.compute()`, which is also called by
`finance_apply` (the CLI the main agent uses to apply suggestions), so the numbers and
keys are stable across the page and the CLI.

## Usage

The Usage page is at route `/finance/usage` (its own item in the navigation, titled "Usage" with no switcher). It shows the quota windows of the
subscriptions the agents run on, what the subscriptions cost, and today's metered use, in
one page. The same numbers are on the Grafana dashboard; this view needs no second tab.

Route `/finance/usage` · template `taskdesk/templates/finance/usage.html` · view
`taskdesk/views/finance.py` · data `taskdesk/usage.py` (Prometheus) and
`taskdesk/finance_usage.py` · contract `docs/USAGE.md`

**Purpose.** Answer "how much of each allowance is used, when does it reset, and what do
I pay for" without opening Grafana.

**What you see.**

- **At a glance**: six tiles: Claude weekly and 5-hour % used, Gemini weekly % used,
  GitHub Actions minutes and storage % used, and subscriptions per month. Each % is green
  under 70, amber under 90 and red from 90.
- **Allowances**: one card per provider (Claude Max, Antigravity Gemini, Antigravity
  Claude/GPT, GitHub Actions for private repos), two bars each with the reset time, and how
  old the reading is. A reading older than 15 minutes (4 hours for Actions, whose collector
  runs every 3 hours) or a signed-out account shows as stale.
- **Last 7 days**: % used per window every 15 minutes, one line per window. On a phone each
  window is a bar with its value now and its 7-day maximum.
- **Subscriptions**: the running subscription and account rows of the Finance ledger with
  price, start, next renewal and this month's share, plus the monthly total. A provider
  that has an allowance but no ledger row shows "price unknown".
- **Activity**: Antigravity runs, local-model fallbacks and tokens today, and Claude's
  metered (API-equivalent) dollars in the current 7-day window.

**Data.** Prometheus instant and range queries through the cached reader in
`taskdesk/quota.py` (60 s cache, 2 s timeout), and the `fin_ledger` table. When
Prometheus does not answer, the tiles and cards say so and the subscriptions still show.
`GET /api/usage` returns the same numbers as JSON for desktop clients.

## Efficiency

The Efficiency view is at route `/finance/efficiency`. It shows success and time together:
how long each model takes to an accepted result, per task size.

Route `/finance/efficiency` · template `taskdesk/templates/finance/efficiency.html` · view
`taskdesk/views/finance.py` · data `taskdesk/finance_efficiency.py`

**What you see.**

- **Work | Reviews**: work and review tasks are never compared with each other. Work is
  shown first.
- **One panel per size** (S, M, XS, L). The header names the quickest model to an accepted
  result, once two or more models have 20 tasks of that size.
- **One row per model** with 3 or more tasks: a bar for the typical time, the expected redo
  hatched after it, and a tick at the limit (9 in 10 are done by then). Then the time to an
  accepted result, the limit, the share accepted the first time and the number of tasks.
  Rows under 20 tasks are pale.
- **Predicted against real**: one dot per finished task that had a prediction, the
  predicted limit across and the real time up. Beside it: the share within the limit, the
  share of typical times within half to double, and the number of tasks. It shows from 20
  such tasks.

Every number opens the task list with the tasks behind it.
