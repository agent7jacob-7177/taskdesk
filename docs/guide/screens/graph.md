# Graph

The Graph tab shows three things. "Live flow" shows what every machine is doing now. "Tasks this week" is a Sankey
chart of every task worked on in the last 7 days, showing where they came from and where they ended up. The other views
track the main agent's work: the Heartbeat rail ("now"), swimlanes ("lanes"), a 24-hour dial ("clock") with its wall
view, and a bow-tie of the last 7 days ("week"). The app's
root page `/`, the logo and the Graph tab open "Live flow". On "Tasks
this week" every count and every chart part links to `/list` with the same filters, so the list shows exactly those
tasks; on the main agent's views a task's mark opens the task itself. The live parts of the main agent's views refresh
on the minute; "Live flow" follows changes within seconds.

## Live flow

![The Live flow page: counts, machine boxes with task cards, the main lane, finished work and recent facts](../shots/live.png)

Route `/live` · template `taskdesk/templates/live/page.html` · view `taskdesk/views/live.py`

**Purpose.** See what every machine is doing now, and how tasks move from the main lane to a machine, back for review
and on to finished work. The owner opens this to watch the work as it happens. The rules behind the page are in
[docs/LIVE.md](https://github.com/agent7jacob-7177/taskdesk/blob/main/docs/LIVE.md).

**What you see.**

- A line that says how long ago the page was last updated, and a color key: waiting, running, in review, blocked,
  done.
- A strip of counts: Person, Project, Task, Lane, Agent, Worker, Model, Host, Resource, Evidence and Rule. Most count
  what is busy now. Rule counts the broken working rules and names them.
- A box for each machine, with its role, its running and blocked tasks as cards, and chips for quiet cards and leased
  resources. A card shows the task number and title, and can show the model at work or "blocked".
- A box for the person: how many tasks wait for them, and the newest one.
- The main lane: tasks that wait to start and tasks that are back for review. A running or blocked task with no known
  machine also shows here.
- Finished work: tasks done in the last hour, each with the short name of its pull request or result.
- "What just happened": facts of the last hour, newest first, such as which worker picked up a task or what proves it
  is done.
- A card with no sign of life for more than 3 hours is quiet. It is counted in a "quiet" chip and not as busy.
- On a wide screen, lines join the main lane to the machines, to finished work and to the person. A line is dashed
  while its machine works. Cards glide when they move to another box.

**What you can do.** Click a count to dim the boxes it is not about. Click a card or a fact to follow that task: its
card stays bright and the fact list shows only its facts. The same click again, or Escape, clears. The task number on a
card opens the task, and the pull request name on a finished card opens the pull request. The page only reads.

**Data.** `agent_tasks`, `agent_task_events`, `agent_task_runs`, `agent_task_deps`, `agent_notes`, the entity tables,
`resource_board`, `resource_events` and `rule_violations`. Reads are in `LiveStore` (`taskdesk/live_db.py`), and
`taskdesk/live.py` builds the cards, counts and facts. The page asks `/live/version` every 2 seconds and loads
`/live/data` when the version changes, and at least every 60 seconds.

**On a phone.** One column: the person, busy machines, idle machines, the main lane, finished work, facts. A long box
shows its first cards and then "+N more". No lines are drawn.

![The Live flow page on a phone](../shots/live-phone.png)

## Tasks this week

![Sankey chart of tasks worked on this week](../shots/graph-week.png)

Route `/graph` · template `taskdesk/templates/graph/page.html` · view `taskdesk/views/graph.py`

**Purpose.** Show where every task worked on in the last 7 days ended up. The owner opens this to see the week's
flow at a glance.

**What you see.**

- A project dropdown at the top right. All projects are ticked by default; ticking a subset and pressing Show
  reloads the chart with only those projects.
- A Sankey chart spanning the full width. Sources on the left: "Carried over" and "New this week". Outcomes on
  the right: "Done", "In progress", "To do", "Needs you", "On hold", "Problem", "Cancelled". Ribbons connect
  each source to each outcome, with width proportional to the task count.
- A total at the top of the chart: the number of tasks worked on, and the project names when a subset is selected.
- A phone bar below the chart showing the same outcome counts as bars.

**What you can do.** Click any ribbon, node, or the total to open `/list` with the same filters (`week=7`,
`origin=new|carried`, `state=<outcome>`, `project=KEY`). The list shows the same tasks as removable chips. On
phones the outcomes appear as bars instead of the SVG.

**Data.** `agent_task_dash` for the current state of each task, and `agent_task_events` for state-change events.
The view calls `Database.week_flow(7)` to get tasks created in the last 7 days or with a state-change event in
that window. The Sankey geometry is computed by `graph.sankey()` in `taskdesk/views/graph.py`.

## The main agent now

![A Heartbeat rail showing the last 24 hours of the main agent's work](../shots/graph-now.png)

Route `/graph/now`, `/graph/now/live` · template `taskdesk/templates/graph/now.html` ·
view `taskdesk/views/flow.py`

**Purpose.** See what came into the main agent and what the main agent handed out over the last 24 hours, in a
single timeline. The owner opens this to track the flow of work right now.

**What you see.**

- A strip at the top: "In progress", "Problem", "Needs you" (each linked to the list's state tabs), "CLI runs
  out", and "Subagents out".
- A chart: a horizontal timeline with the main agent's line running through the middle. Above the line are dots
  for each arrival (from the owner, peer agents, Task Desk, or chat). Below the line are arcs for each hand-off,
  from out to back. Deeper arcs mean longer away. Dashed arcs end at the "now" line and are still out.
- A time axis with hour markers every 3 hours.
- A legend below the chart showing where work went today, with counts per lane and how many are still out from
  earlier.
- A task list under the chart: one row per task handed out, newest first, showing the time, lane, task ID,
  title, and status. The first 8 rows show; the rest are hidden behind "Show all".
- A collector freshness line in the header. It turns red after 5 minutes without a heartbeat.

**What you can do.** Pointing near an arc makes the nearest task arc glow and shows a small tooltip above the main
agent's line with the task ID, lane, time and title. Clicking an arc opens the task. On touch devices, the first tap
picks the arc and the second opens it. The task list rows also open the task, and hovering a row lights its arc. The
block reloads itself every 60 seconds.

**Data.** `agent_flow_events` for arrivals and scheduled runs, `agent_flow_items` for hand-offs, and
`agent_heartbeats` for the collector's heartbeat. Reads are in `FlowStore` (`events`, `items`, `collector`,
`strip`). The geometry is `rail()` in `taskdesk/flow.py`. Task arcs link to `/task/{id}` via a join with
`agent_tasks`.

**On a phone.** The chart is replaced by bars showing today's counts per lane.

## Lanes

![Swimlanes showing the last 18 hours of the main agent's work, one lane per destination](../shots/graph-lanes.png)

Route `/graph/lanes`, `/graph/lanes/live` · template `taskdesk/templates/graph/lanes.html` ·
view `taskdesk/views/flow.py`

**Purpose.** See the main agent's hand-offs as swimlanes, one per destination, over the last 18 hours. The owner
opens this to track which destinations are active right now.

**What you see.**

- Input rows at the top: "You · desktop/TUI", "chat", "Task Desk", and "peer agents", with dots for arrivals
  and a count.
- A "Scheduled runs" row with a tick for each scheduled agent run. No-model script checks are not drawn; the
  footnote gives their count.
- The main agent's heartbeat line below the input rows.
- One swimlane per destination that had work. Each hand-off is a bar from out to back. Bars packed into rows
  never overlap. Still-out bars are dashed and end in a ring at the "now" line. Bars that went out before the
  window start with a `‹` mark.
- A striped bar for work carried over from earlier ("N carried over, still out · oldest ...").
- A legend below the chart showing each lane with its count.
- A footnote with the number of no-model script checks.

**What you can do.** Clicking a task bar opens the task. The block reloads itself every 60 seconds.

**Data.** `agent_flow_events` for arrivals and scheduled runs, `agent_flow_items` for hand-offs, and
`agent_heartbeats` for the collector. Reads are in `FlowStore` (`events`, `overlapping`, `collector`,
`script_runs`). The geometry is `lanes()` in `taskdesk/flow.py`.

**On a phone.** The chart is replaced by bars showing per-lane out, back, and still out counts.

## Clock

![A 24-hour clock dial showing the main agent's work](../shots/graph-clock.png)

Route `/graph/clock`, `/graph/clock/live` · template `taskdesk/templates/graph/clock.html` ·
view `taskdesk/views/flow.py`

**Purpose.** See the main agent's work on a 24-hour dial. The owner opens this to get an overview of the day's
rhythm. The dial also has a 1-hour face (`?window=1h`).

**What you see.**

- A clock face with the hand at the current time. Marks fade with age from the hand back to "24 h ago" (or
  "1 h ago" on the 1-hour face).
- Outer rings: the owner's inputs (desktop, terminal, chat, Task Desk) and peer messages as dots.
- Rim ticks (24-hour face) or diamonds (1-hour face): scheduled agent runs.
- Hatched sectors: hours with no input from the owner (24-hour face only).
- Tracks inside the dial: one per destination that had work. Coloured bands show out-to-back flow. A thin line
  to the hand shows work still out. A dotted ring in the gap shows work still out from before the window. On the
  1-hour face a lane that was idle this hour keeps its place, empty.
- A centre disc: the main agent's label, the in/out counts, and the scheduled runs count.
- A side panel with the key (outer rings and tracks), and "Rhythm" stats: first message today, busiest hour,
  quiet hours, and the longest loop still open.
- A breathing ring just inside the centre disc, filling over the refresh period.

**What you can do.** Hover a track to see its name, or a band to see its task. Click a band to open the task. A 24 h / 1
h switch (left of the view switcher) toggles between the two faces. A "Wall view" link opens the full-screen wall view.
The block reloads itself every 60 seconds.

**Data.** `agent_flow_events` for arrivals and scheduled runs, `agent_flow_items` for hand-offs, and
`agent_heartbeats` for the collector. Reads are in `FlowStore` (`events`, `overlapping`, `collector`,
`script_runs`). The geometry is `clock()` in `taskdesk/flow.py`.

**On a phone.** The dial is replaced by bars showing the owner's inputs per hour (or per 5 minutes on the 1-hour
face). The Rhythm stats stay visible.

## Wall view

![A full-screen clock wall view for a monitor](../shots/graph-wall.png)

Route `/graph/clock/wall`, `/graph/clock/wall/live` · template `taskdesk/templates/graph/clock_wall.html` ·
view `taskdesk/views/flow.py`

**Purpose.** Display the clock on a wall-mounted monitor. The clock view's "Wall view" link opens it. This is its own
page without app chrome, dark by default unless `?theme=light|auto`.

**What you see.**

- The same dial as the clock view, scaled to fill the screen height.
- Top-left corner: the main agent's name, the window ("last 24 hours" or "last hour"), and the date.
- Top-right corner: the current time, ticking.
- Bottom-left corner: in, handed out, back, and still out counts.
- Bottom-right corner: scheduled runs, then on the 24-hour face quiet hours and the busiest hour, or on the 1-hour
  face the older work still out and the time of the owner's last input; last, the collector freshness.

**What you can do.** A 24 h / 1 h switch and a full-screen button sit at the top. The page hides the pointer, the button
and the 24 h / 1 h switch after 3 seconds without input; the F key also toggles full screen. It shifts a few pixels
every 5 minutes against screen burn-in, and reloads every 6 hours after checking that the server is healthy.

**Data.** Same as the clock view: `agent_flow_events`, `agent_flow_items`, and `agent_heartbeats`. The dial
is the template `graph/_clock_dial.html` shared with `/graph/clock`.

## Week (in and out)

![A bow-tie chart showing seven days of work flowing through the main agent](../shots/graph-inout.png)

Route `/graph/inout` · template `taskdesk/templates/graph/inout.html` ·
view `taskdesk/views/flow.py`

**Purpose.** See the last 7 days of work as a bow-tie: sources on the left, destinations on the right, with
the main agent in the middle. The owner opens this to review the week's flow.

**What you see.**

- Sources on the left: "You · desktop + TUI", "chat", "Task Desk", "peer agents", and "Scheduled agent runs".
  Each has a per-day mini bar chart and a total count. A row whose bar would be taller than 120 px is cut to fit
  and marked with a zig-zag and "bar cut to fit".
- Ribbons connecting each source to the centre, with width proportional to the count.
- A centre block: the main agent's label, the last 7 days, and the four totals (came in, handed out, came
  back, still out).
- Destinations on the right: each lane split into came back (solid bar) and still out (hatched bar), the median
  round trip, and a per-day mini bar chart. Task lanes count tasks and link to the list. CLI runs and subagents
  count runs.
- A footnote explaining ribbons, still-out hatching, task lanes, and the number of no-model script checks per
  day.

**What you can do.** Click a task lane to open `/list?handoff=<lane>&week=7`, which lists exactly the number
shown. Chat messages to peers and agent questions on projects show "+N messages" or "+N questions" under the
lane. On phones the chart is replaced by bars.

**Data.** `agent_flow_events` for arrivals, `agent_flow_items` for hand-offs, and `agent_heartbeats` for the
collector. Reads are in `FlowStore` (`events`, `items`, `task_counts`, `collector`, `script_runs`). The geometry
is `bowtie()` in `taskdesk/flow.py`. Task lanes use `HANDOFF_TASKS` in `db.py` for the list filter.
