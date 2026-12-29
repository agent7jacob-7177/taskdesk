# Live flow

One page that shows what every machine is doing (and a full-screen version of it for a TV, see Wall view): tasks as cards that move from the main lane to a machine, back for
review and on to finished work, under a strip of counts, beside a list of facts. It only reads.

This page is the contract between the read layer (`taskdesk/live.py`, `taskdesk/live_db.py`,
`taskdesk/views/live.py`) and the page built on it.

## Routes

All are behind the login like every page. The two data routes send `Cache-Control: no-store`.

| Route | Returns |
|---|---|
| `GET /live/data` | the document below |
| `GET /live/version` | `{"version": "<string>"}` |
| `GET /live/wall` | the wall view (`?theme=light\|auto`, dark by default) |

**How the page stays current:** ask for `/live/version` every 2 seconds and load `/live/data` when the string
differs from the last document's `version`. Compare for equality only. Also load the data every 60 seconds: a card
goes quiet and a finished card leaves by the clock alone, which changes no version.

The version is the highest task event id, run id and resource event id, and the newest task update. The server reads
it at most once a second, rebuilds the data when it moved or the copy is 30 seconds old, and reads the broken rules
every 10 minutes. All open tabs share these copies.

## Cards

A card is one piece of work: a row of kind `task` that is not on a person's lane.

**Folding.** A *lane copy* is a child row of kind `task` on another lane, one that an agent takes work from
(`entity_agents` kind `agent`, or `dispatches`). It is folded into its parent (the *main task*), so the two rows are
one card with the main task's id and title. Not folded: children of an epic or an XL task, a child on the parent's own
lane, and an open child of a done or cancelled task (that work must stay visible). With several children the card
follows one that is not cancelled: the newest running one, else the newest that is blocked, queued or done, else the
newest held one.

**State.** "Running" below means status `claimed` or `running`, or `queued` with `started_at` set. "Blocked" means
`blocked` or `failed`. The first line that fits wins:

| Main task | Lane copy | State |
|---|---|---|
| cancelled | any | no card |
| done | any | `done`, for one hour after its `done` event; no card after that |
| any open | running | `running` |
| any open | blocked | `blocked` |
| blocked | any other | `blocked` |
| any open | done | `review` |
| any open | queued | `waiting` |
| running | held or none | `running` |
| any open | held | the hold rule, on the copy |
| queued | none | `waiting` |
| held | none | the hold rule, on the main task |

**Hold rule.** A held row is `waiting` when it is held for dependencies, its planned start is not in the future, and
every dependency that is not done is `running` or in `review`. Every other held row is left out.

**Machine.** `agent_task_runs.machine` of the working row's open run, else the worker's host, else the lane's host.
`null` when none of the three is known. The working row is the lane copy when there is one that decides the state.

**Quiet.** A `running` or `review` card with no task update, heartbeat, event or comment on either row for more than 3 hours.
Its state stays as it is, `quiet` is true, and no count treats it as busy or in review.

## Expected time

A running card carries the typical time of its working row and the limit that 9 in 10 similar tasks stay within
(migration 050), read as the task panel reads them: the prediction for the row's suggested model, else its newest one,
with the adjustment that applies now. One query reads all running rows. No prediction and no adjustment, or a failed
read: `null`.

- Both pages: a running card past its `limit_minutes` (60 minutes when `null`) shows its time as a solid label.
- Wall: a full card is 60 minutes whatever the prediction, so cards stay comparable. A small mark on the card's lower
  edge is its `typical_minutes`, when that is under 60.

## `GET /live/data`

A made-up example (lists shortened):

```json
{
  "version": "5012.310.877.1893456000.123456",
  "at": "2030-01-10T12:00:00+00:00",
  "strip": [
    {"kind": "Person", "value": 1, "names": ["oldest 3 h"]},
    {"kind": "Project", "value": 1, "names": ["demo-app"]},
    {"kind": "Task", "value": 1, "names": ["#41"]},
    {"kind": "Lane", "value": 1, "names": ["beta"]},
    {"kind": "Agent", "value": 3, "names": ["1 at work"]},
    {"kind": "Worker", "value": 1, "names": ["local Qwen on beta"]},
    {"kind": "Model", "value": 1, "names": ["Local model"]},
    {"kind": "Host", "value": 1, "names": ["box-b"], "of": 3},
    {"kind": "Resource", "value": 1, "names": ["1 gpu"]},
    {"kind": "Evidence", "value": 0, "names": []},
    {"kind": "Rule", "value": 1, "names": ["R8"]}
  ],
  "counts": {"waiting": 0, "running": 1, "blocked": 0, "review": 0, "done": 0, "quiet": 0},
  "cards": [
    {"id": 41, "copy_id": 42, "title": "Add a search box", "project": "demo-app", "size": "S",
     "state": "running", "quiet": false, "lane": "beta", "main_lane": "alpha-main", "machine": "box-b",
     "worker": "local Qwen on beta", "model": "local", "active_at": "2030-01-10T11:58:00+00:00",
     "since": "2030-01-10T11:45:00+00:00", "typical_minutes": 8, "limit_minutes": 30, "done_at": null, "url": null, "evidence": null}
  ],
  "people": [
    {"id": 40, "title": "Pick a name", "project": "demo-app", "person": "Alex",
     "since": "2030-01-10T09:00:00+00:00"}
  ],
  "hosts": [
    {"key": "box-b", "label": "box-b", "role": "task lane", "power": "on_demand", "agents": ["beta"],
     "running": 1, "quiet": 0,
     "leased": [{"resource": "gpu:box-b", "kind": "gpu", "agent": "beta", "task": 42,
                 "since": "2030-01-10T11:50:00+00:00", "work": "Graphics card in use"}]}
  ],
  "agents": [
    {"key": "beta", "label": "beta", "kind": "agent", "main": false, "machine": "box-b"}
  ],
  "facts": [
    {"at": "2030-01-10T11:45:00+00:00", "subject": "Task 41", "link": "picked up by",
     "object": "Local model on box-b", "task": 41, "state": "running", "machine": "box-b",
     "kinds": ["Task", "Worker", "Model", "Host", "Agent"]}
  ],
  "rules": [
    {"rule": "R8", "subject_type": "task", "subject_id": "12", "title": "Fix the login page",
     "detail": "pull request is open"}
  ]
}
```

All times are ISO 8601 in UTC. Titles and other text come from the database: put them on the page as text, never as
HTML.

### Top level

| Field | Meaning |
|---|---|
| `version` | as `/live/version` had it when this document was built |
| `at` | when it was built |
| `strip` | always these eleven entries, in this order |
| `counts` | cards per state; a quiet card counts under `quiet` only |
| `cards` | ordered waiting, running, blocked, review, done; done newest first, the others by id |
| `people` | agents' open questions to the owner, oldest first, then queued rows on a person's lane, by id: the number of the Tasks badge |
| `hosts` | every `entity_hosts` row, in its sort order |
| `agents` | agents and their extra lanes |
| `facts` | what happened in the last hour, newest first, at most 50 |
| `rules` | the open rows of `rule_violations` |

### `strip[]`

`kind`, `value`, `names` (full list of what the tile counts, or ready-made texts where there is no name), and for `Host` one more field. *Busy* means a `running` card that is not quiet.

| `kind` | `value` | `names` | Extra |
|---|---|---|---|
| Person | rows in `people` | `["oldest <age>"]` when any, else `[]` | |
| Project | projects with a busy card | project names | |
| Task | busy cards | `"#<id>"` | |
| Lane | lanes with a busy card | lane labels | |
| Agent | registered agents | `["<n> at work"]` when any, else `[]` | |
| Worker | worker and machine pairs on busy cards | worker labels; of the Finance lane where the worker is one | |
| Model | models on busy cards | model labels | |
| Host | machines with a busy card or a leased resource; a loaded local model alone does not count | machine labels | `of`: machines |
| Resource | leased resources | `"<n> <kind>"` per held kind, most held first | |
| Evidence | pull requests behind the `done` cards | pull request labels, newest finished card first | |
| Rule | open rule violations | broken rule ids | |

### `cards[]`

| Field | Meaning |
|---|---|
| `id` | the main task; the card's key on the page |
| `copy_id` | the folded lane copy (also when the main row does the work), or `null` |
| `title`, `project`, `size` | the main task's; `project` and `size` can be `null` |
| `state` | `waiting`, `running`, `blocked`, `review` or `done` |
| `quiet` | see Quiet |
| `lane` | the working row's lane |
| `main_lane` | the main task's lane |
| `machine` | a host key, or `null` |
| `worker` | the open run's worker, else the last label of the working row, or `null` |
| `model` | an `agent_models` key, or `null` when unknown |
| `active_at` | newest sign of life (the Quiet rule's) |
| `since` | when the card got its current state, or `null` when unknown |
| `typical_minutes`, `limit_minutes` | for `running` cards: the expected time of the working row, adjustments applied (see Expected time), else `null` |
| `done_at` | for `done` cards, else `null` |
| `url`, `evidence` | the result link (main task's, else the copy's) and its short name, or `null`. Link it only when it starts with `http://` or `https://` |

### `people[]`

`id`, `title`, `project`, `person` (display name) and `since` (last update). For a question: its task (`null` when it is
about a project), its text and when it was asked.

### `hosts[]`

`key`, `label`, `role`, `power` from `entity_hosts`; `agents`: agent keys running there; `running`, `quiet`: running
cards there; `leased[]`: `resource`, `kind`, `agent`, `task` (or `null`), `since`, `work`:
what the machine does with it in words ("Building Demo", from the repository a build slot is held for; "Simulator in
use"), or `null` for a loaded local model. Builds have no task, so `running` and the counts leave them out; a machine
with `work` is not idle: both pages show the lease held longest, its minutes and "+N" for the others (the wall only when
the machine has no running card, task 2556).

### `agents[]`

`key`, `label`, `kind` (`agent` or `lane`), `main` (true for the main agent), `machine` (host key or `null`).

### `facts[]`

| Field | Meaning |
|---|---|
| `at` | when |
| `subject`, `link`, `object` | the sentence, for example "Task 41", "picked up by", "Local model on box-b". `object` names lanes, agents, workers and machines by their labels |
| `task` | the card id to follow, or `null` for a lease. The card may be gone from `cards` |
| `state` | colour: `waiting`, `running`, `blocked`, `review`, `done`, or `needs` (a person or a lease) |
| `machine` | where the row's last run was, else the worker's or lane's host, or `null` |
| `kinds` | the strip entries this fact lights up |

Links: `picked up by` (a run began, or the row was claimed or started), `blocked on`, `handed back to` (the lane copy
is done), `proven by` (the task is done), `queued on` (released or requeued), `assigned to` and `decided by` (a
person), `leased by`, `taken over by` (a resource, its newest lease only; local models are left out). A repeat of a
task's previous fact is dropped, and a main task and its lane copy started within 2 minutes are one pick-up, the copy's.

### `rules[]`

`rule`, `subject_type`, `subject_id` (a string), `title`, `detail`.

## Files of the later pieces

| Task | Piece | Files it owns |
|---|---|---|
| 2455 | read layer (this) | `taskdesk/live.py`, `live_db.py`, `views/live.py`, `tests/test_live.py`, `docs/LIVE.md` |
| 2456 | desktop page, live counts and boxes | `templates/live/`, `static/css/live.css`, `static/js/live.js`, the `GET /live` route added to `views/live.py`, the entry in `templates/graph/_views.html`, `tests/test_view_live.py` |
| 2459 | motion, lines, click-to-follow | `static/js/live_motion.js`, `static/css/live_motion.css`, `tests/e2e/live_motion.py`; hooks and clicks in `static/js/live.js` |
| 2457 | phone layout, browser walk, smoke check | the phone rules in `live.css`, its section of `tests/e2e/walk.py` |
| 2458 | deploy, check against live data, docs | the as-built notes in this page |
| 2496 | wall view, without motion | `templates/live/wall.html`, `static/css/live_wall.css`, `static/js/live_wall.js`, the `GET /live/wall` route in `views/live.py`, `tests/test_view_live_wall.py`, `tests/e2e/live_wall.py` |
| 2497 | wall motion, lines, wall-screen behaviour | `static/js/live_wall_motion.js`, `tests/e2e/live_wall_motion.py`; hooks in `live_wall.js`, the link in `templates/live/page.html` and `live.css`, its lines in `tests/e2e/walk.py` and `deploy/smoke.sh` |

## Motion and clicks

- A card whose box changed glides there in about 1 s (a copy in a layer above the board, Web Animations API), also out
  of and into "+N more". Cards of one update start one after the other and swing apart. No glide on first load, after a
  hidden tab returns, on resize, or with `prefers-reduced-motion`.
- A line joins the main lane's box to each machine, to finished work and to the person. It is dashed and coloured while
  its machine is working, and for 5 s after a card or a new fact moved along it. No lines below 1100 px.
- A count lights for 5 s when a new fact names it. Clicking it dims the boxes it is not about; clicking a card or a
  fact follows that task. The same click again, or Escape, clears.
- While a card is hovered a waiting update is held, for 3 polls at most.

**Phones (820 px and narrower).** One column in this order: the person, busy machines, idle machines (one line, plus
their quiet count), the main lane, finished work, facts. A box is as high as its cards: at most 4 per machine, 3 waiting,
3 in review, 5 finished and 6 facts, then "+N more".

`uv run --with playwright python tests/e2e/live_motion.py [screenshot dir]` checks this in Chromium with made-up
documents (no server or database).

## Wall view

`GET /live/wall` (tasks 2496, 2497) is the page for a TV: no app chrome, and nothing to click but its two buttons. It
reads the same two
routes on the same timing, and shows "not live" in red after 30 s without an answer. Its clock and times are in the
server's time zone. It loads `wall_tokens.css` and `live_wall.css`, no sheet of the pages.

- Top: name, date, `counts` (running, waiting, to review, blocked, done in the last hour) and a clock. Left: the first
  half of the machines (those `/live` has boxes for, in the data's order). Middle: back for review, waiting, and "No
  machine" when a busy card has none. Right: the other machines and finished work. Finished shows the newest 8. Bottom: the newest fact.
- A machine without a drawn card is one line; while it builds or its simulator is in use the line says so. Running and blocked cards: longest in that state first (`since`). A
  running card fills from the left, full at 60 minutes; past that its time gets a solid label. Review and blocked cards
  show the time without a fill. Models and "N quiet" go in the heading (blocked ones before quiet ones when there is no room for both); quiet cards are not drawn.
- Cards shrink before anything leaves the screen, then "+N more". With very many machines, "+N more machines".
- A card whose box changed (a machine, back for review, waiting, no machine, finished) glides there in about 1.5 s, also
  out of and into "+N more"; cards of one update start one after the other. No glide on first load, after a hidden tab
  returns, on resize (a glide under way ends at once), with `prefers-reduced-motion`, or in a browser without the Web
  Animations API. A card that had no box before (new, or quiet until now) just appears.
- A line joins the main lane's box to each machine and to finished work. It is dashed and coloured while its machine has
  a running card, and for 5 s after a card moved along it. Its dashes have the length and pace of `/live` on a laptop,
  and scale with the screen.
- As on the clock wall, by the same script (`static/js/wall.js`): full-screen button and F key; the pointer and the
  buttons (full screen, back to Live flow) hide after 3 s without input; a shift of a few pixels every 5 minutes against
  burn-in; a reload every 6 hours, only once `/healthz` answers.
- `/live` links here ("Wall view", not on phones). `/wall` shows it in turn with the clock wall, or pinned:
  "TV shows" on `/live` and the buttons on the wall choose (`docs/ARCHITECTURE.md`).
- Everything scales with the height, and with the width on a window narrower than 16:9.
- TV browsers can be years old: the scripts and styles avoid optional chaining, `??`, `async`, `AbortSignal`,
  flex `gap` and `color-mix()`. So the wall has its own small `live_wall_motion.js`, not `live_motion.js`.

`uv run --with playwright python tests/e2e/live_wall.py [screenshot dir]` checks it in Chromium at four TV sizes, a
laptop and a tablet with made-up documents; `tests/e2e/live_wall_motion.py` checks the motion, the lines and the wall-screen behaviour.

No inline script and nothing loaded from the internet (`docs/ARCHITECTURE.md`, CSP).
