# Pages: what each one is for

The contract for navigation, page content and look (phase "19 Reimagined"). Other documents say how a page gets its data; this one says what is on it and why. The pictures and the prototype are in the private design kit; where a picture and this text differ, this text wins.

## The rule

**Every element answers a question a person has.** Each page below names its question and lists its elements with what they tell the reader. For every change:

1. An element that is not in its page's table is added there in the same pull request, with its question, or it does not go in.
2. Two elements on one page never give the same answer. The better one stays.
3. A number says what it counts, and names the things when there are few ("1 active: Garden app", not "1").
4. A count, bar or row opens what it stands for, with the same number there (`Filters` in `db._where`).
5. A colour, mark or word the reader has to know is explained on the page, next to where it is used.
6. Nothing is there for decoration only: no lines, boxes or icons without a meaning.
7. An empty part says so in one line ("Nothing needs you") and takes one line of space. Zero columns shrink.
8. The most important thing is at the top left, and the page's answer is readable without scrolling at 1440x900.

Pages stay read-only except for notes, comments and display settings. There are no ready-made replies beside a comment box.

## Navigation

| Item | Opens | Question | `section` values it lights up for |
|---|---|---|---|
| Live | `/live` (landing page) | What is happening now? | `graph` |
| Usage | `/finance/usage` | Am I running out of anything? | `usage` |
| Calendar | `/calendar` | What is coming, and what was done? | `calendar` |
| Tasks | `/tasks` | What needs me? Badge: `needs_count`, hidden at 0 | `tasks`, `board`, `list`, `projects` |
| Wiki | `/wiki` | Where is it written down? | `wiki` |
| More | a menu | Everything used rarely | `finance`, `scheduled` |

- **More** holds three groups. Money: Spend, Planned, Efficiency. System: Scheduled jobs, Grafana (when configured). Appearance: Auto, Dark, Light; Sign out when a login is in use. It is a `<details>` menu: it works without JavaScript, closes on Escape and on a click outside, and `More` is marked current on the pages it holds.
- The phone's bottom bar has the same six items, each at least 60 px wide at 390 px. The phone's top bar has the page name and a search icon.
- The badge does not touch the icon. Screen readers hear "Tasks, 7 need you".
- **Search box:** Cmd+K, Ctrl+K or `/` opens it on every page (the wall pages excepted); there is no search entry in the sidebar. Keys 1 to 5 open the five pages, unless the focus is in a field or a modifier is held.
- Old addresses keep working. `/board`, `/list`, `/projects`, `/scheduled` and `/finance` answer as before; `/finance/risk` and `/finance/paths` lead to `/finance/planned` and keep the chosen projects.

## Names

A lane, agent or worker is shown by its label from the entity registry, never by its key. The key stays in addresses, in filters and in the `title` of the label. The two Graph views of the main agent's own work are named after its interactive lane: the registry row of kind `lane` whose `host_key` is the main agent; without one, the main agent's key. `Registry.main_name` returns that name.

An agent's key also names its machine, and the agent signs with it whichever of its lanes worked. So a machine, and whoever signed an event, a note, a file or a lease, is shown by the machine's name (`Registry.host_label`, filter `host_label`); an assignee, a lane or a worker by `Registry.label` (filter `lane_label`).

## Live (`/live`)

Question: what is happening now? The tiles, the machine map, the TV control and the switcher stay where they are. Data and state rules: `docs/LIVE.md`.

| Element | Tells the reader |
|---|---|
| Switcher | the three ways to look at the same work: what every machine does now, and the main agent's last 24 hours as a list and as a dial |
| "updated 1 s ago" | whether the page can be trusted |
| Colour key | what each state colour means; also "quiet = silent for 3 h" |
| TV control, Wall view | what the wall screen shows; opens it here |
| 11 tiles | how much of each kind is in play, and which ones: value and word on one line, the names on the next (at most two names, then "+2", all in the tooltip). A click lights up the boxes it counts |
| Machine boxes | what each machine does, for how long, and with which model |
| Person box | how much waits for the person, and the newest item |
| Main lane box | what waits to be handed out, and what is back for review |
| Finished work | what was finished in the last hour, with its evidence |
| Lines | which machine works for the main lane now; dashed and moving = work under way |
| What just happened | who did what, newest first |

Name line per tile: Person "oldest 11 d"; Project, Lane, Worker and Model their labels; Task "#12"; Agent "1 at work"; Host the busy machines; Resource "2 models, 1 sim"; Evidence the pull requests; Rule the broken rules. The server puts them in `strip[].names` (a list, full length); the page shortens them. Singular when the value is 1 ("1 PR").

## Usage (`/finance/usage`)

Question: am I running out of anything?

| Element | Tells the reader |
|---|---|
| Sentence | the answer: "<main allowance> is fine. C is used up, back Tue 08:09. Watch A and B." or "All fine." When the reading is old: "No reading since 14:05" |
| Key, one line | bar = used, amber bar = watch it, vertical mark = how much of the period is gone, small line = last 7 days |
| Summary: one row per allowance window from 5 % up (old and missing readings too), riskiest first | name; account and reset time; bar with mark; 7-day line; percentage with verdict; what it means at the reset, and the amount |
| "No window has reached 5 %" line | only then: the summary is empty on purpose |
| "All quotas" table, with the number of windows | every window of every allowance, also at 0 %, old or without a reading, always at the same place (provider order, 5 h before weekly): quota and GitHub account, % used ("<1%" under 1 %) in the state's colour, what is left, the reset, and how old the reading is |
| Where the week went | one bar split by project with a key: cost of finished tasks since the main allowance's last reset, each part opening the list. One sentence says it is the API price of the work, not money paid |
| "Spend" button | where the money is |

**Verdict.** `elapsed` is the part of the period that is gone; `even = used / elapsed`; `recent` = used now plus the last 48 hours' rate for the time left (not for windows shorter than 48 h).

| Verdict | When | Colour |
|---|---|---|
| Used up | used is 99.5 % or more (shown as 100 %); without a reset the word is "Full" | red, no projection |
| Runs out early | `even` and `recent` are both over 100 % (`even` alone where there is no `recent`) | amber; red once used is 90 % or more |
| Slowing down | `even` is over 100 %, `recent` is not | green |
| On pace | `even` is at most 100 % | green |
| Just reset | under 10 % of the period is gone and used is under 50 % | grey, no projection |
| Nearly full | no reset (a level) and used is 80 % or more | amber; red from 95 % |
| Fine | no reset and used is under 80 % | green |

Order: used up, red, amber, then the rest by the higher of `even` and used. The large history chart, the "At a glance" tiles, the Activity tiles and the Subscriptions table leave this page. Subscriptions move to Spend, below its cash figures. The page's title is "Usage" and it has no Finance switcher; that one keeps Spend, Planned and Efficiency. No JSON route changes.

## Calendar (`/calendar`)

Question: what is coming, and what was done? Data: `docs/CALENDAR.md`. Week and Day keep their content.

| Element | Tells the reader |
|---|---|
| Views Month, Week, Day, Agenda; month arrows | which span is shown |
| Show menu | which kinds are drawn: planned starts and due dates (on), weekly quota resets (on), routine jobs, 5-hour resets, the lane. It replaces the row of toggles; the query parameters stay |
| Today strip, on the page that holds today | the date, how many are done and how many routine jobs are left; what runs now; what starts today; the owner's next three due dates |
| Past day | how much was finished (number, stronger colour = more) and by which lanes (bar). The month's highest day says so |
| Today's cell | only "3 start, 23 jobs", because the strip has the rest |
| Coming day | its planned starts, due dates and weekly resets, at most three, then "+2 more"; routine jobs as a count. A task that starts and is due on one day is one entry |
| Key under the grid | lane colours, "stronger colour = more finished", and the colours for starts, due and resets |

On a phone the page opens with the Today strip, then the next seven days as cards, then the month. **Agenda** (`/calendar/agenda`) is the dated part of the Scheduled page: the next 14 days, one entry per task and day. The page `/scheduled` keeps the recurring jobs per host and links to Agenda.

## Tasks (`/tasks`)

Question: what needs me? One switcher on all four: Needs you (`/tasks`), Board (`/board`), List (`/list`), Projects (`/projects`).

**Needs you**

| Element | Tells the reader |
|---|---|
| "Work waits for these" | items that hold up other open tasks, and agent questions; longest waiting first |
| "When you have time" | the other items, longest waiting first |
| "Coming up for you" | the next three of the owner's tasks that are not yet due to start, with their date |
| Row | title; which tasks wait for it, by number (and who asks, for a question); project; how long it has waited |
| Open item (right; its own screen on a phone) | number, project, size, waiting time; title; what it unblocks; attachments; the brief; the thread; the note box |
| Note box | the existing comment form (`/notes/task/{id}`), or the answer form for a question. Below it: who reads the note, and when |

The first item is open when the page loads. `/tasks/{id}` opens the page on that item. With nothing waiting, the page says "Nothing needs you" and shows what is coming up. `GET /api/summary` returns the same items (at most 20) in `waiting`.

**Board:** the six columns stay. Needs you, In progress and On hold are always columns; To do and Problem shrink to a narrow strip with their name when empty; Done is always a strip with its count, opening the list. In progress shows moving tasks as cards with their running time, then the quiet ones as lines. On hold shows three counts instead of cards: held by hand, waiting for another task, waiting for a date; each opens the list (new filter `hold=manual|deps|scheduled`). Filters sit in one line and show only what is set.

**List, Projects:** content as today, with the switcher.

## Wiki (`/wiki`)

Question: where is it written down?

| Element | Tells the reader |
|---|---|
| Search field, large, first | that everything can be searched; same results page as today |
| What changed | one entry per change, not per file: when, what (first line of the commit, without task and pull request numbers), and links to its pages, at most four, then "+3 pages" |
| Pinned | the pages someone wants at hand: setting `wiki_pins`, one path per line; the part is absent without it |
| Folders | each top folder with one line on what is inside: the `Goal:` line of its README, else its first sentence |
| "About this wiki" | the README, which used to be the front page |

Changes come from `git log` in the wiki folder (fixed arguments, no shell, 3 s limit, 60 s cache). In a folder that is not a git clone, the part lists the newest files by date. Files named `README.md`, `index.md` and `log.md`, and folders hidden from the listing, are left out.

## Spend (`/finance`)

Question: what did this month cost, and what do I pay for? How full an allowance is stands on Usage only. Definitions: `docs/FINANCE.md`.

| Element | Tells the reader |
|---|---|
| Cash out | what was paid this month |
| Metered | what the quota used this month is worth at API prices, that it is not paid, and how many times the cash it is |
| Revenue | what came in; the tile is absent while there is none |
| Where the quota went | dollars a day at API prices for the last four weeks. A switch says "by project" or "by model"; it is an address (`?by=model`), so back, reload and links keep it. A part opens its tasks. No quota line, no second axis, no window bands |
| Projects | name, bar, amount, cost per task; the first eight, the rest behind one line with its sum |
| What I pay a month | three lines with their sums: Subscriptions and accounts, Hardware (purchases spread over their months), Power. A line opens its items; the source of a price is on the item. The three sums are the page's cash figure for a month |

Gone: the tile of the 7-day window, the second chart (now the switch), the table of ways of working, the subscriptions table (the same lines as in the ledger).

## Planned (`/finance/planned`)

Question: what will the open work use, and what could be cheaper? One page in place of Risk and Paths.

| Element | Tells the reader |
|---|---|
| Sentence | how many open tasks there are, what they will probably use, the amount they will very likely stay under, and how many started tasks take much longer than usual |
| What the open work will use | per project the expected amount and the most it is likely to be (the pale end of the bar), and its number of tasks. Projects that use nothing share one line |
| Taking longer than usual | started tasks past the time nine in ten such tasks need: number, title, time so far, usual limit. "Nothing takes longer than usual" when empty |
| Who gets a task first | the rule by size, one line each: where it goes first, right first time, expected cost, the cost with the next model alone, open tasks now. "few tasks so far" where the numbers are thin. XL has a line only while such a task is open |
| What could be cheaper | only suggestions that change something: number, what to do, the tasks, what it saves. The number is the one `finance_apply` uses, so gaps are right. With no usable quota readings, one line says "not enough readings to tell"; with projects picked, one sentence says a suggestion acts on all |
| Note box | how to take a suggestion (`apply 1`), and what was said before |
| How this is computed | closed; the definitions |

Gone: the rate table, the quota forecast (Usage), time per lane (Efficiency), the sizing check, the practice comparison, the four tiles, the drawn ladders, the scorecard, the plan comparison, the route of every row, the portfolio.

`finance_paths.compute()`, `finance_risk._quota()` and all of `finance.py` stay: `finance_apply` carries out suggestions with them. What goes is what only the two pages drew.

## Efficiency (`/finance/efficiency`)

Question: how long does a result take, and are the predictions right? Its two charts stay as they are.

## Scheduled jobs (`/scheduled`)

Question: does everything that repeats still work?

| Element | Tells the reader |
|---|---|
| Sentence | how many jobs on how many machines, how many failed in their last run (or that all worked), and that dated tasks are in the Agenda |
| A machine that does not report | the lines that are there today, above the lists |
| Failed | each job whose last run failed: name, machine, schedule, when and how often in a row, next run. Absent when nothing failed |
| By machine | one line per machine: name, jobs, next run; how many failed or are paused, when there are any. A line opens its jobs: name, schedule, last run, next run. All closed at first, except when there is only one |
| Removed jobs | the link that is there today |

The source and the kind of a job are on its own page. A paused job is not a failed one.

## Project page (`/project/<key>`)

Question: how far is it, and what is open?

| Element | Tells the reader |
|---|---|
| Ring and three numbers | how far it is: the ring, "done" and "in progress" count finished and in-progress `task`/`admin` work (`agent_project_progress`); "open" counts every non-done, non-cancelled row in the five open board columns (including in-progress work, epics and gates), the same rows as the Open tasks list below it |
| Phases | the unfinished ones with their progress; finished ones are one line ("17 finished phases") that opens them |
| Open tasks | what is next, in the order of the board; of the tasks on hold the first eight, then "show 12 more" |
| Notes | what was said, and the box to say something |

The Projects page draws its cards with the same helper (`views/projects._card`) and does not change.

## Task panel and task page (`/task/<id>`)

Question: what is it, how does it stand, and what do I say?

| Element | Tells the reader |
|---|---|
| State, project, title | which task this is |
| Assignee, size, worker, cost; planned start and due when set | who does it, what it cost, which dates matter |
| "9 more details" | closed: kind, priority, model, thinking, phase, labels, repository, created, updated, folder |
| Expected time | how long it will take; absent when the task is done |
| Error or result | what went wrong, or what came out; first below the facts |
| Attachments | the files, before the comments that speak about them |
| Brief | what was asked: open while the task is open, closed when it is done or cancelled |
| Comments | what was said, and the box to say something. A done task has them right after result and attachments, an open one after the brief |
| Dependencies, parent, children, scheduled jobs | what hangs on it |
| History | closed, with its number of events |

Folded parts are `<details>`: they work without JavaScript, and a link or a search inside the page (`#brief-12`, `#history-12`) opens the part it points at. The panel's refresh keeps what the reader opened. The item beside the list on Tasks keeps its own short form.

## The look

| Part | Rule |
|---|---|
| Type | Atkinson Hyperlegible Next and Mono (OFL), served from `static/fonts/` as WOFF2 with their licence; it keeps similar names apart. Text sizes one step larger than before. Numbers that line up use tabular figures |
| Colour | the palettes of the design kit's `look.css`, in `tokens.css`. State colours keep their meaning everywhere. `--g-0` to `--g-7` are fills for charts; text never sits on them |
| Surfaces | tone and one soft shadow. No outline around every box; an outline means "selected" or "problem" |
| Working | something at work has a faint glow in its state colour; idle things are plain |
| Charts | one shared set of colours, rounded ends, thin quiet lines that come forward under the pointer, no outlines on filled shapes. On number pages a chart is a small line in its row |
| Motion | pages and bars ease in once, under 0.7 s. None with `prefers-reduced-motion` |
| Contrast | text at least 4.5:1 on every surface it is used on, both themes, checked by the test over `tokens.css` |

## The wall keeps working

`/wall`, `/live/wall` and `/graph/clock/wall` run on a screen nobody can reach. They load their own copy of the colours, sizes and chart rules (`static/css/wall_tokens.css` and the wall's own files), not the page's. A pull request that touches a shared style, a Graph template or the registry runs `tests/e2e/wall_check.py BASE NEW` against the build before it and reports the result. Only a change meant for the wall may change it.

## Files and owners

| Piece | Files |
|---|---|
| L1 wall | `static/css/wall_tokens.css`, the wall templates' `<link>`s, `tests/e2e/wall_check.py`, `tests/e2e/page_shots.py`, a test that no wall template links `tokens.css` or `flow.css` |
| N1 names | `registry.py`, `ui.py` (filter `lane_label`), the templates that print an assignee, lane or worker |
| L2 look | `tokens.css`, `static/fonts/`, `base.css` (type, surfaces), `components.css`, `graph.css`, `flow.css`, `live.css`, `docs/DESIGN_SYSTEM.md` |
| A2 navigation | `base.html`, `base.css` (sidebar, bars, menu), `ui.page_context`, `views/tasks.py` as a redirect to `/board` until B5 |
| A3 search box | `views/find.py` (`GET /find?q=`, JSON), `static/js/find.js`, `static/css/find.css` |
| B1 Live tiles | `live.py` (`strip[].names`), `static/js/live.js`, `live.css`, the key in `templates/live/page.html`, `docs/LIVE.md` |
| B2 Usage | `finance_usage.py`, `usage.py` (storage history), `templates/finance/usage.html`, `finance_usage.css`, `docs/USAGE.md`; Subscriptions into `templates/finance/spend.html` |
| B3 Calendar | `views/calendar.py`, `templates/calendar/`, `calendar.css`, `docs/CALENDAR.md` |
| B4 Agenda | `views/scheduled.py`, `templates/calendar/agenda.html`, `templates/scheduled/`, `docs/SCHEDULED.md` |
| B5 Needs you | `views/tasks.py`, `templates/tasks/`, `static/css/tasks.css`, `static/js/tasks.js` |
| B6 Board, List, Projects | `views/board.py`, `templates/board/`, `board.css`, `board.js`, the header of `templates/list/` and `templates/projects/`, `db.py` (`Filters.hold`) |
| B7 Wiki | `views/wiki.py`, `wiki.py`, `templates/wiki/home.html`, `wiki.css` |
| D2 Spend | `finance_spend.py`, `templates/finance/spend.html`, `templates/finance/_spend_*.html`, `finance_spend.css` |
| D3 Planned | `finance_planned.py`, `finance_risk.py`, `finance_paths.py`, `templates/finance/planned.html` with its parts, `finance_planned.css`, `views/finance.py` (routes), `templates/finance/_header.html`, `ui.py` (`MORE_GROUPS`); the files only Risk and Paths used go away |
| D4 Scheduled jobs | `views/scheduled.py`, `templates/scheduled/page.html`, `scheduled.css`, `docs/SCHEDULED.md` |
| D5 Project page | `views/project.py`, `templates/project/`, `project.css` |
| D6 Task panel | `views/task.py`, `templates/task/_panel.html`, `task.css`, `task.js` |

Each piece updates the tests, `tests/e2e/walk.py`, `deploy/smoke.sh` (a new page may answer 404 on an older build) and the documents that name what it changed.

## Done means

For every piece, in both themes, at 1470x923, 820x1180 and 390x844:

1. No sideways scrolling, no cut words, no script errors, no overlapping parts.
2. Every element is in its page's table above, and everything in the table is on the page.
3. Counts equal the lists they open.
4. It works with the keyboard, and the focus is visible.
5. The page's first byte takes under 0.2 s on real data.
6. The wall check reports no difference.

## Built differently, gaps

Each piece adds what it did differently, and why.

### T0 (task 2703): preview, pictures, wall check

- `tests/e2e/page_shots.py` and `tests/e2e/wall_check.py`, listed under L1 in "Files and owners", are made here with
  `tests/e2e/preview.py`, because every later piece needs them. L1 changes them where it has to.
- `wall_check.py` compares computed values (not used ones), so that texts and times may differ. It also loads the 1-hour
  clock face and the light theme.
- `page_shots.py` finds, on the pages as they are before the redesign: the "$ a day" axis label on Spend; at 820 px its
  month column header and ledger tags; on the live wall the model names of a busy machine, squeezed to one letter.

### N1 (task 2705): names

- Graph lane names come from `entity_flow_lanes.label`, the lane's own label: renaming an agent does not rename its flow lane.
- Free text written by people and agents (titles, briefs, notes, result texts, rule details, resource keys such as `gpu:<host>`) is shown as written, so a key in it stays.
- A worker's name is its own label (`entity_workers.label`); only the agents named in it are replaced, and a worker that is also a Finance lane's key shows that lane's label.
- An avatar's tooltip is "label · key"; its colour still follows the key.
- Changed beyond the named files, for the same rule: the finance, flow and live text builders, event history, notes and attachments.

### L1 (task 2707): the wall's own style sheets

- The clock wall's copy of the dial rules is `static/css/wall_clock.css`. A change to the dial in `flow.css` now reaches
  `/graph/clock` only; a mark added to `_clock_dial.html` needs a rule in both (`tests/test_wall_css.py` says so).
- The walls loaded no `base.css`, `components.css`, `graph.css` or `live.css`, so there was nothing else to cut.
- `wall_tokens.css` holds only the values the walls read, not all of `tokens.css`.
- `tests/e2e/wall_check.py` and `page_shots.py` are unchanged.
- "Last from you" on the 1-hour clock wall gets a smaller font when it names a day ("Fri 21:53"), so the line stays
  in its corner; `walk.py` checks it at any hour.

### L2 (task 2709): the new look

- One line outside its files in `base.html` (A2's) and in `login.html`: the preload of the text face.
- Box outlines in the page sheets of other pieces are taken off by one block at the end of `components.css`. Their
  sheets are unchanged and still declare the old borders, so each piece deletes them when it rewrites its sheet. A
  class a piece adds for a new box needs no outline of its own.
- `--fs-3xl` (login title) is not in `look.css`; it is one step larger, 27px.
- Where the larger text wrapped or cut: the first and last rows of a task card may wrap; the Live board is 19px
  shorter than the window allowed before and its boxes and tiles have a little less padding; a job's facts are wider;
  stamps in field grids, the handed-out list under the Graph, job schedules and a few small labels are set one step
  smaller. Sentences, agenda titles and small notes run one line longer in places and are left so.
- The calendar's month grid has no box around it: the days are the tiles.
- Unchanged colours: the charts on Spend take their colours from Python and keep the project text hues; calendar bars
  keep `--pcs-*`, because white text sits on them. `--g-*` fill the bars and rings that the style sheets colour.
- The fonts hold Latin, digits and punctuation; arrows and ⚑ ◆ ▷ come from the fallback font.
- Gaps there before and left as they were: at 820px the Recurring table on `/scheduled` squeezes each name to one
  letter a line (B4 owns that sheet and fixes it); on `/finance` and `/finance/paths` a few chart and column labels are
  cut. On real data the sums on Spend were cut at 820px too, so Finance tables have narrower cell padding there.

### B1 (task 2711): Live tiles

- `Rule` moves its broken rule ids into `strip[].names` and drops `strip[].broken`, so all eleven tiles use the same
  field; `live_wall.js` does not read `strip`.
- `static/css/graph.css` changes the phone Graph view switcher from 3 columns to a 2 x 2 grid so the fourth label no
  longer sits alone on a second row.
- `static/css/live.css` sets `.lv-board` height to `calc(100vh - 248px)` (from `224px`) so the taller strip with two
  name lines still fits at `1470x923` without scrolling.
- `tests/e2e/live_motion.py` selects newer visible facts (`#104`, `#102`) for the fact-follow checks because older
  facts fall under `+N more` at `1440x900` after the L2 font-size and board-height changes.

### B7 (task 2727): Wiki

- "About this wiki" opens `/wiki/README.md` and is left out when the wiki folder has no `README.md`. On desktop and
  tablet it sits at the top right; on a phone it moves below Folders so search, what changed, pinned and folders stack
  at the top.
- Each top folder shows the `# ` heading of its `README.md`, falling back to its directory name when none is present.
  Its summary is cut at a word boundary to at most 90 characters.
- `Pinned` supports an optional `"path | name"` label per line in `entity_settings` (`wiki_pins`) and drops missing or
  unsafe paths.
- `What changed` shows up to 7 commits (or newest files when `git log` is unavailable or times out); commits touching
  only `README.md`, `index.md`, `log.md` or hidden folders are skipped.

### A2 (task 2713): navigation

- **More** has a fourth group, Tasks (List, Projects), because nothing else links to those two pages until B6 puts them
  in the Tasks switcher. B6 removes the group (`MORE_GROUPS` in `ui.py`, `.more-g:first-child` in `base.css`).
- Appearance spans the width of the menu, so that Auto, Dark and Light fit in one row on a phone.
- `GET /tasks` redirects to `/board` until B5. The search box and the keys 1 to 5 come with A3.

### B3 (task 2719): Calendar

- `Agenda` in the view switcher waits for task B4.
- `Show` menu pairs `Planned starts and due dates` into one menu toggle, adds `5-hour quota resets` (`5h`, off by
  default on Month), and keeps all existing `show=` and `lane=` query parameters working; the button reads `Show · N`
  when N menu choices differ from default.
- Week and Day keep their existing content (including 5-hour resets in Subscriptions when `quota` is on) and gain the
  Today strip when they hold today.
- Month lane-split bars and legend swatches use `--g-*` (no text sits on them); Week/Day timeline bars keep `--pcs-*`.
- `static/js/calendar.js` is removed (`tests/e2e/walk.py` updated for the new phone and month layout, `deploy/smoke.sh`
  adds `/calendar`).

### B5 (task 2723): Tasks: Needs you

- `tasks_views` macro lives in `templates/components/macros.html` with `.tviews` styles in `static/css/components.css`,
  so B6 can add it to Board, List and Projects without importing `tasks.css`.
- `GET /tasks/q/{note_id}` opens an open agent question directly (needed for project-level questions without a `task_id`
  or a task that is also queued on the owner, so the list count always equals `db.needs_count()`).
- Row shows `<asker> asks` next to the project so an agent question without dependent tasks explains why it is in
  "Work waits for these".
- On `/tasks` when nothing needs you (`needs_count == 0`), the empty right column is hidden so "Nothing needs you" and
  "Coming up for you" stay compact.
- `tasks.js` keeps unsaved note/answer drafts in memory across item switches and updates `.nhint` to `"Saved. <main>
  reads it 10 minutes after your last edit."` on `notes-changed`.

### A3 (task 2715): search box

- Touches `taskdesk/app.py` (`ROUTER_MODULES`), `taskdesk/templates/base.html` (`find.css`, `find.js`, `.mbar` search
  icon, `#find` dialog), `taskdesk/static/css/base.css` (`.mbar-find`), `taskdesk/static/js/app.js` (drops the old `/`
  shortcut) and `taskdesk/db.py` (`search_tasks` updated for multi-word search, open-first ordering and direct
  `agent_tasks` lookup under 100 ms on 3,000 tasks).
- In `GET /find?q=`, each entry uses `{text, sub, href}`; empty `q` returns the five primary navigation pages and the
  five most recently changed tasks.
- The last line of `#find` in `find.js` offers `"Search the wiki for ..."` (`/wiki/search` or `/wiki/search?q=...`)
  whether or not `q` is empty.
- The "/" hint is gone from the search fields of Board, List, Projects and Wiki: the key opens the search box now, not
  the field it stood in.
- Enter pressed before the results of the typed words are there waits for them and opens the first one.

### B2 (task 2717): Usage

- Changed beyond the named files for the contract: `views/finance.py` and `templates/finance/_header.html` drop the
  non-working projects dropdown on `/finance/usage` and put the **Spend** button in the header; `finance_spend.py`
  and `static/css/finance_spend.css` load and style Subscriptions on Spend; `db.py` (`Filters.done_since`),
  `views/list.py` and `templates/list/_table.html` filter finished tasks since the main allowance's last reset;
  `tests/test_usage.py`, `tests/test_usage_accounts.py`, `tests/test_finance_usage.py` and `tests/fixtures/usage/`
  cover the new rules.
- `Just reset` windows have no projection, so ordering sorts them by `used` rather than their unprojected `even` ratio
  (otherwise a window at 12% just after reset would sort above steady 70% windows).
- The key adds an "over 90%" red swatch whenever any window is red, so red bars are explained beside where they appear.
- Contract vs brief: `docs/PAGES.md` names the verdicts (`Runs out early`, `Slowing down`, `On pace`, `Just reset`,
  `Nearly full`, `Fine`), the `"Spend"` button, and `"Where the week went"` (over the design mockup's `"Ahead of pace"`
  and `"Spend and finance"`), and was followed.

### B6 (task 2725): Board, List and Projects

- Changed beyond the named files: `views/project.py` (`_groups`) loads its `hold` rows through `db.tasks()` because
  `db.board()` no longer loads On hold or Done cards; `templates/components/macros.html` (`task_card`) renders
  `running_for` when provided for moving In progress cards; `static/css/components.css` aligns `.topbar:has(> .tviews)`
  across all four Tasks pages and drops the old `section.col` / `.lane-pause` rules; `views/list.py` and
  `templates/list/_table.html` support the `hold=manual|deps|scheduled` filter and chip.
- Removed the temporary `Tasks` group (`MORE_GROUPS` in `ui.py`, `.more-g:first-child` in `base.css`) as planned in A2.
- The Board header keeps its `Board` / `List` / `Projects` `<h1>` and search field (A3 keeps search on Board and List),
  with the Tasks switcher pinned at the same top-right spot across all four views.
- Filters sit in one line (`Filter` menu + removable chips for only the active filters), and the one-line `.lanes` alert
  bar appears only when a lane is paused or down (cleaning raw pause-file paths and `"pause file: ..."` markers).
- `Done, 7 days` opens `/list?state=done&done_days=7`: a second new filter (`Filters.done_days`), so that the list holds
  the number on the strip. The board, the Projects tile (`db.done_count()`) and the list share one rule: done, and last
  changed within 7 days.

### B8 (task 2776): remove Tasks this week

- `static/js/graph.js` and the `.gpmenu`/`.gpop` rules in `static/css/graph.css` were still shared by the Finance
  project dropdown (`templates/finance/_header.html`), so the dropdown script moved to `static/js/finance.js` (loaded
  from `templates/finance/page.html` instead of `finance/_how.html`) and the dropdown styles moved to
  `static/css/finance.css`.
- `GET /graph` (with any query) and `GET /graph/inout` return a 303 redirect directly to `/live` in `taskdesk/views/flow.py`,
  allowing `taskdesk/views/graph.py` to be deleted without editing `taskdesk/app.py`.
- `Filters.week`, `Filters.origin` and `FLOW_EVENT_KINDS` stay in `taskdesk/db.py` and `taskdesk/views/list.py`
  because the `handoff` filter and the `list-filtered` docs shot still use them; only `Database.week_flow` was
  removed.
- On phones (`max-width: 719.98px`), the entries of `.gviews` share one row, each as wide as its name needs, so that
  Live's three and Finance's four entries keep one line whichever is chosen.

### B4 (task 2721 / 2722): Calendar: Agenda

- Changed beyond the named files: `views/calendar.py` (`agenda_url` and the fourth switcher item in `chrome()`),
  `templates/calendar/_head.html` (omit prev/next arrows when unset so Agenda shows `Next 14 days` without arrows),
  `static/css/calendar.css` (4-column phone switcher, fixed `.calnav` width so `.cviews` stays put, Agenda row and
  2-line phone clamp rules), `static/css/scheduled.css` (remove old card borders, fix tablet column widths at 820 px
  so job names do not squeeze to one letter a line), and `docs/CALENDAR.md`.
- Agenda includes weekly quota resets (`quota`) and 5-hour resets (`5h`) from `quota.quota_events`, plus non-sparse
  jobs when `Routine jobs, every run` (`every`) is turned on, so every toggle in the shared Show menu works on Agenda.
- On a phone (`< 720 px`), `.ag-meta` (lane/host) and job task chips are hidden so each entry stays a single row with
  its title cut at two lines.

### E1 (task 2787): `/api/summary` `waiting`

- `GET /api/summary` adds `waiting` (at most 20 items) from `tasks.needs_items`, preserving the Tasks page's groups
  (`"work waits"`, `"when you have time"`) and order, while keeping `needs_you`, `questions`, `build` and `server_time`
  unchanged.

### C2 (task 2730): the whole app

- The three views under Live are titled "Live", as the menu names them; they said "Graph".
- Live's Person tile and box also count agents' open questions, so they show the number of the Tasks badge.
- Calendar: a task and its lane copy with the same date are one entry (`Database.lane_copies`, the rule of Live's
  fold); the week's "running now" is the number of tasks the Today strip lists, without the quiet ones; a person's lane
  whose label is its key shows the person's name.
- The task page keeps to its column at 820 px (a long title under "Blocks" widened it).
- Answers from Prometheus leave the cache after their 60 s. Those of range queries used to stay for good.
- iPad: the menu is as high as the visible page (`100dvh`), so "More" stays in view under Safari's tab strip; on a
  narrow Board column a long project name wraps in its chip.
- The walk's limit for the arcs beside a picked one is the look's own value (0.14 in dark), which L2 set along with
  the thinner arcs.
- Gaps: the first `/finance/usage` or `/finance` after a quiet minute takes 0.6 s, because the view `fin_task_facts`
  takes 0.5 s to read; at 820 px Spend and Paths cut a few labels.

### D2 (task 2795): Spend

- Changed beyond the named files: `views/finance.py`, `templates/finance/_header.html` and `static/js/finance.js` pass
  and preserve `?by=model` when choosing projects (including re-selecting all projects); `finance_view.py` adds
  optional `fill=True` (`--g-*` chart fills) to `project_series` and `compact=True` (380 px phone SVG without right
  axis or bands) to `stacked_chart`; `docs/FINANCE.md` and `docs/guide/screens/finance.md` are updated; `finance_spend._chart_series`
  stays for `tests/test_finance_view.py`.
- `Where the quota went` renders a compact 4-week daily bar SVG on phones (`< 720 px`) with the `by project` /
  `by model` switch and clickable bars instead of duplicating the Projects list with `pbars`, and drops `Per quota
  window`.
- `Projects` computes cost per task from the same month as the row's amount (not to date) and includes `No project` in
  the ranked list so the top 8 rows plus the closed rest row always equal `Metered, <Month>`.
- `What I pay a month` starts all three `<details>` groups closed (whereas `spend_desk.webp` showed the first one open)
  and groups `fin_ledger` cost rows by `category` / `cadence` (`electricity` / `per_kwh` -> Power, `hardware` ->
  Hardware, the rest -> Subscriptions and accounts).
- `tests/test_finance_usage.py` updates its Spend assertions to check the new `What I pay a month` groups in place of
  the removed Subscriptions table (`finance_usage.subscriptions()` and `/api/usage` are unchanged).

### D4 (task 2799): Scheduled jobs

- `Failed` selects live, non-paused recurring jobs with `failure_streak > 0` (the same field `.sfail` uses); paused and
  removed jobs are excluded from `Failed` and from each machine's failed count.
- Schedules keep the data's words as stored; 5-field cron expressions keep their English description in `title` on both
  `/scheduled` and `/scheduled/<id>`.
- On a phone (`< 720 px`), an opened machine job row wraps its schedule and last run on a second meta line so all four
  fields (name, schedule, last run, next run) stay visible without horizontal overflow.

### D6 (task 2803): task panel

- Kept `Dependencies, parent, children, scheduled jobs` grouped after `Comments` (done) / `Comments` (open) as
  written in the contract table above, rather than splitting `Dependencies` before `Brief` as `propose.py` did.
- `Expected time` is omitted and `Brief` is folded for both `done` and `cancelled` tasks; `N more details` counts the
  rendered hidden fields (9 without a working directory, 10 with one).
- Fragment identifiers `#brief-<id>` and `#history-<id>` stay on the inner elements inside their `<details>` so
  opening a link to them unfolds the section even without JavaScript, while `task.js` preserves opened `<details>` and
  unsaved comment/answer drafts across panel refreshes.

### D5 (task 2801): Project page

- Why "open" differed (24 vs 31): `views/projects._card` (`agent_project_progress`) counts `total - done - in_progress`
  over `kind IN ('task', 'admin')` and `status <> 'cancelled'`, whereas `views/project._groups` lists all non-done,
  non-cancelled rows across the five open board columns (`needs`, `todo`, `prog`, `hold`, `prob`), including
  in-progress tasks, epics and gates. On `/project/<key>`, the ring's `"open"` count now uses `open_count` so it
  always equals the Open tasks list below it, while `views/projects._card` and `/projects` remain unchanged.
- Finished phases (`total > 0` and `done >= total`) fold into `<details id="pphases-done">` (`"N finished phases"`)
  when two or more phases are finished; with one or none finished, all phases stay visible, and a project with only
  finished phases shows that line without an empty phase list.
- On hold tasks show the first 8 rows in priority order, with the rest inside `<details id="pgroup-hold-more">`
  (`"show N more"`).
- `static/css/project.css` drops the old `border: 1px solid var(--bd)` rules on `.pdesc` and `.psec` in favour of
  `box-shadow: var(--shadow-card)` (matching L2) and styles the folded `<details>` summaries.

### D3 (task 2797): Planned

- The sentence's amount is the expected one, the sum of the project lines, not the middle outcome of the simulation:
  with one project picked the two differed visibly. "Very likely less than" is nine in ten outcomes of all together.
- The phone keeps "at most", "usually under" and the "Sonnet only" column, which the picture leaves out; only the bars
  go.
- Where no lane qualifies for a size, "Goes first to" is the registry's default lane for that size.
- `finance_risk.py` is down to the quota forecast `_quota()`, without what only the fan chart drew. `finance_paths.py`
  is down to `compute()` and `finance_epic()`. A dry run of `finance_apply` prints the same before and after.
- Changed beyond the named files: `finance_apply.py` (two sentences of help text), `finance_view.py` (`lane_colour`
  and `fmt_when` removed), `templates/finance/_macros.html`, `_how.html`, `page.html` and `static/css/finance.css`
  (what only Risk and Paths used), and the comments of the demo seed.
- The `/list` filters `timed`, `has_cost`, `done_after` and `done_before` stay in `db.py`; no page links to them now.
- Gap, there before: `tier` and `order` exist only with quota readings, so without them the later suggestion numbers
  move up. `finance_apply N` therefore refuses a number when no reading was found (exit 2); the key still works
  (task 2838).
