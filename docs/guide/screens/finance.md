# Finance

The Finance views (in the More menu under Money) show the project's cost, quota usage, and the cheapest way to route
work: Spend (a financial statement), Planned (what the open work will use, and what could be cheaper), and Efficiency
(time to an accepted result per model and size). Usage (`/finance/usage`) has its own item in the navigation and no switcher.
The owner opens Spend to track spending, Planned to see
what is coming and to act on suggestions, and Usage to see how much of each allowance is
left. A projects dropdown left of the Spend | Planned | Efficiency switcher
filters the first two views; Efficiency and Usage are fleet-wide.
The figures are computed when the page loads; no model calls are made.

## Spend

The Spend view is the default page at route `/finance`. It answers what this month cost
and what is paid for: cash out, metered quota use, a single daily chart by project or by
model, the top eight projects, and monthly cash grouped into three kinds.

![Spend view: Cash out and Metered tiles, daily quota chart with by project / by model switch, top eight projects, and monthly cash in three groups](../shots/finance-spend.png)

Route `/finance` · template `taskdesk/templates/finance/spend.html` · view
`taskdesk/views/finance.py` · data `taskdesk/finance_spend.py`

**Purpose.** Show what is paid (cash) and what is used (metered) this month, where the
quota went day by day over the last four weeks, which projects used it, and what is paid
each month across subscriptions, hardware, and power.

**What you see.**

- **KPI strip** across the top:
  - Cash out: the monthly total from the ledger, with the number of ledger lines and
    whether electricity is an estimate.
  - Metered: the API-equivalent dollars for the current Eastern calendar month with a
    thin lane-mix bar, stating that it is not paid and how many times the monthly cash
    it represents.
  - Revenue: the monthly total from revenue ledger rows and its source; absent while no
    revenue is recorded.

- **Where the quota went** (stacked daily SVG): metered dollars per day over the last
  four weeks. A segmented switch toggles between **by project** and **by model**
  (`?by=model`), preserving selected projects in both directions. Each bar segment opens
  `/list` with the matching tasks.

- **Projects**: the first eight projects by this month's metered spend, each showing its
  name, bar, monthly amount (linking to `/list`), and same-month cost per task. Any
  remaining projects sit behind one closed line showing their count and combined sum.

- **What I pay a month**: three closed groups from the ledger — **Subscriptions and
  accounts**, **Hardware** (purchases spread over their months), and **Power** — whose
  sums add up to the Cash out tile. Opening a group lists its items with their basis and
  source.

**What you can do.** Switch between `by project` and `by model` on the daily chart, click
any bar segment or project amount to open `/list` with matching filters, expand the
remaining projects or any of the three cash groups, and filter by projects from the
header dropdown. The UI is read-only: no button changes a task.

**Data.** Reads `fin_task_facts` (the SQL view) and `fin_ledger` through `FinanceStore`,
plus UPS power readings through `taskdesk.quota`. The ledger is whole and not split by
the project selection. Metered figures sum `cost_usd` on done rows dated by `done_at` in
Eastern time.

**On a phone.** The tiles stack vertically and the daily chart uses a compact 4-week SVG
with the same `by project` / `by model` switch and clickable bars.

## Planned

The Planned view is at route `/finance/planned`. It answers what the open work will use and what could be cheaper.
The old addresses `/finance/risk` and `/finance/paths` lead to it.

![Planned view: one sentence, what each project's open work will use, tasks that take long, the rule by size, and suggestions](../shots/finance-planned.png)

Route `/finance/planned` · template `taskdesk/templates/finance/planned.html` · view
`taskdesk/views/finance.py` · data `taskdesk/finance_planned.py`

**Purpose.** Say what the waiting work will take from the quota, show what is stuck, and offer the changes that would
make it cheaper.

**What you see.**

- **The sentence**: how many open tasks wait for a machine, what they will probably use, the amount they will very
  likely stay under, and how many started tasks take much longer than usual.
- **What the open work will use**: one line per project with its number of tasks, the expected amount and the most it
  is likely to be (the pale end of the bar). Projects that use nothing share one line.
- **Taking longer than usual**: started tasks past the time within which nine in ten such tasks are done.
- **Who gets a task first**: one line per size with where it goes first, how often that is right first time, the
  expected cost, the cost with Sonnet alone and the open tasks now. An XL line appears while such a task is open.
- **What could be cheaper**: the suggestions that change something, each with its number, its tasks and the saving.
  Numbers can be missing: a suggestion that says to keep things as they are is not shown.
- **Note box**: the comment thread of the Finance epic.
- **How this is computed**: the definitions, closed.

**What you can do.** Click a project, a count or a task number to open it. Write `apply 1` (or `apply 5: M` for a new
size) in the note box; the main agent's ingest job carries it out. The page itself changes nothing.

**Data.** Reads `fin_task_facts` and `fin_ledger` through `FinanceStore`, and the quota readings from Prometheus. The
suggestions come from `finance_paths.compute()`, which `finance_apply` (the CLI the main agent uses) calls too, so the
numbers are the same on the page and in the CLI. With too few quota readings the page says so and forecasts nothing.

**On a phone.** The bars are left out; every number stays.

## Usage

The Usage page is at route `/finance/usage` (its own item in the navigation, titled "Usage" with no switcher and a
**Spend** button to `/finance`). It answers whether any subscription or quota window is running out early, with pace
and a 7-day sparkline per window.

Route `/finance/usage` · template `taskdesk/templates/finance/usage.html` · view
`taskdesk/views/finance.py` · data `taskdesk/usage.py` (Prometheus) and
`taskdesk/finance_usage.py` · contract `docs/PAGES.md`

**What you see.**

- **Headline sentence and key**: whether the main allowance is fine and which windows to watch (or "No reading since …"
  when readings are stale), followed by a one-line key for used, watch it, the time-gone mark, and the 7-day line.
- **Summary, the windows from 5 % up (riskiest first)**: name, account and reset time, usage bar with a vertical time-gone mark,
  7-day sparkline (hidden on phones), % used with verdict (`Used up`, `Runs out early`, `Slowing down`, `On pace`, `Just reset`,
  `Nearly full`, `Full`, `Fine`), and projected or remaining amount. Old and missing readings are listed too; when no
  window reaches 5 %, one line says so.
- **All quotas**: a table with one row for every window of every allowance, in a fixed order: quota, % used, what is
  left, when it resets and how old the reading is. Below 720 px each row is a small block.
- **Allowances**: Claude Max, ChatGPT and the Claude API credit (each only where Prometheus has its series),
  Antigravity Gemini and Claude/GPT, GitHub Actions per account, and Google Flow where switched on. A reading counts
  as old after 15 min (Claude, Antigravity), 30 min (ChatGPT), 1 h (API credit, since the quota planner's last run),
  4 h (GitHub Actions) or 2 days (Google Flow).
- **Where the week went**: finished tasks' recorded API cost since the main allowance's last reset, split into the
  six largest projects and "others"; each part links to `/list` with the matching count and sum.

**Data.** Prometheus instant and range queries through the cached reader in `taskdesk/quota.py` (60 s cache, 2 s
timeout), and `fin_task_facts` for "Where the week went". `GET /api/usage` returns the same quota and subscription
figures as JSON for desktop clients via `finance_usage.subscriptions()`; Spend displays active subscriptions under
Subscriptions and accounts in What I pay a month.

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
