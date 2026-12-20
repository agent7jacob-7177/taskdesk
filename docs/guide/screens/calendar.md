# Calendar and Scheduled

The Calendar and Scheduled pages give the owner a time-based view of all
agent work: what finished, what is running, what is planned, and what
scheduled jobs are active. The owner uses the Month view as the default
overview, drills into Week or Day for the timeline, and consults the
Scheduled page for a full list of planned starts, due dates, and the
read-only mirror of scheduled jobs across all hosts.

The UI is read-only. The owner writes notes and comments; the agents make
changes. All times are in Eastern time.

## Month

![Month view showing a grid of days with done counts, chips for due dates
and scheduled jobs, and a Week column](../shots/calendar-month.png)

Route `/calendar`, `/calendar/month/{yyyy-mm}` · template
`taskdesk/templates/calendar/month.html` · view
`taskdesk/views/calendar.py`

**Purpose.** The Month view is the default overview. It shows finished work
as done counts and heat shading, today's running and queued tasks, and
future chips for due dates, planned starts, scheduled jobs, and quota
resets.

**What you see.**

- **Month header.** Previous / Today / Next buttons, the month name, and
  the Month | Week | Day view switcher.
- **Week column.** A column on the far right showing that week's summary:
  past weeks display a total done count; the current week shows "N done
  so far" plus any dated items ahead; future weeks show the count of
  dated items. The total links to the Week view for that Sunday.
- **Weekday header row.** The day abbreviations (Sun through Sat). Weeks
  run Sunday to Saturday.
- **Day cells.** Past days display a large done count, a 6 px lane-colored
  bar (widths proportional to each lane's share), and the top two
  projects by done count. The count links to
  `/list?done_on={date}&assignee={lane}`. A heat shade (up to 20%)
  indicates relative busyness. Today's cell is outlined and shows "N
  done so far", "N running · N queued", and chips for the day. Future
  days show chips sorted by time.
- **Chips.** Up to three per cell, then "+N more" (links to the day view):
  due date (red flag), planned start (triangle), one-off job (diamond),
  weekly job (recirculate), and quota reset (circular arrow).
- **Lane legend.** "Lane colours in the bar under each count", one swatch per lane.
- **Footer.** Notes on hidden high-frequency jobs, quota data status.

**What you can do.**

- Click a day's number to open the Day view. Click the Week column to
  open the Week view.
- Use the Month | Week | Day switcher to change views.
- Toggle filters: Done, Running, Planned start, Due, Jobs: notable, Jobs:
  every run, Quota resets. Toggles are links that preserve the current
  month.
- Use the Lane menu to filter to one lane.
- Navigate to previous / next month or jump to Today.
- The "+N more" link on a day cell opens the Day view.
- The lane-colored segments under a done count each link to `/list` with
  the same day and lane filters.

**Data.** `calendar_done_daily()` for done counts by day, lane and project;
`agent_task_dash` for today's running and queued counts; `calendar_dated()`
for planned starts and due dates; `agent_schedules` for job occurrences; quota data from
Prometheus.

**On a phone.** Below 720 pixels the month becomes a list of week groups.
Each group starts with its total line. Every day cell is kept with its
weekday. Empty future days are muted lines. Out-of-month days are shaded
differently. Chips use the same two-line clamp as desktop.

## Week

![Week view showing lane swimlanes with task run bars, markers for planned
starts and due dates, and scheduled job rows](../shots/calendar-week.png)

Route `/calendar/week/{day}` · template
`taskdesk/templates/calendar/timeline.html` · view
`taskdesk/views/calendar.py`

**Purpose.** The Week view shows task runs as bars on a lane timeline,
Sunday through Saturday. It gives a detailed look at how work flows
across lanes during a specific week.

**What you see.**

- **Week header.** Previous / Today / Next buttons, the week date range,
  and the Month | Week | Day switcher.
- **Summary cards.** Five cards across the top: finished this week, median
  run time, running now, dated items ahead, and API cost recorded.
- **Lane swimlanes.** One row per lane. Each task run is a bar from start
  to end. Overlapping runs pack greedily into tracks, at most 7 per lane.
  Bars shorter than 2 pixels are drawn 2 pixels wide. Running bars end at
  the current time and are striped. Bars that started before the window
  get a dark left edge.
- **Markers.** Planned starts and due dates appear as 10 px markers with
  labels. Due markers sit on the lane's second track so they never cover
  planned labels.
- **Now line.** A vertical line at the current time with a "now HH:MM"
  pill below the grid.
- **Future area.** A hatched area to the right of the now line.
- **Scheduled jobs rows.** High-frequency jobs show one gray band with the
  day's run count and status. Hourly and daily jobs show ticks (solid
  for past runs, dotted for future, red for failures). Weekly and one-off
  jobs show labelled chips.
- **Subscriptions row.** Quota reset markers with labels.
- **Legend.** Solid means ran, striped means still running, dashed means
  planned start, red outline with flag means due date, hatched means
  future, dark left edge means started before this window.

**What you can do.**

- Use the Month | Week | Day switcher to change views.
- Toggle filters: Done, Running, Planned start, Due, Jobs: notable, Jobs:
  every run, Quota resets.
- Use the Lane dropdown to filter to one lane.
- Click a bar to open the task panel. Click a marker to open the linked
  task. Click a job chip or tick to open the Scheduled job page.
- Navigate to the previous / next week or jump to the current week.
- The lane name links to the list filtered by that lane.
- "+N stacked" indicates bars that overflowed the track cap; use the list
  to find them.

**Data.** `calendar_runs()` for task runs overlapping the week;
`calendar_dated()` for planned starts and due dates; `agent_schedules`
for job occurrences; `agent_task_dash` for running and queued counts.

## Day

![Day view showing a timeline of the last 12 hours and next 24 hours with
lane swimlanes and a Coming up agenda panel](../shots/calendar-day.png)

Route `/calendar/day/{day}` · template
`taskdesk/templates/calendar/timeline.html` · view
`taskdesk/views/calendar.py`

**Purpose.** The Day view zooms in on a single day (or today's rolling
window of the last 12 hours and next 24 hours) with a lane timeline and
a Coming Up agenda panel.

**What you see.**

- **Day header.** Previous / Today / Next buttons, the date, and the
  Month | Week | Day switcher.
- **Timeline.** Same timeline component as the Week view but at hour
  granularity. Three-hour axis labels with the final label at the window
  end. Bars are labelled with task number and title when wider than
  70 pixels. At most 6 tracks per lane.
- **Coming Up agenda.** A panel on the right showing the next 8 days of
  planned starts, due dates, one-off jobs, weekly jobs, and quota resets,
  grouped by day. Each entry shows the time and a glyph. Entries with a
  task or job link open that page.
- **Footer hint.** Text only: "Comment on a task 'do this Fri 9am' to put
  it here."

**What you can do.**

- Use the Month | Week | Day switcher to change views.
- Toggle filters: Done, Running, Planned start, Due, Jobs: notable, Jobs:
  every run, Quota resets.
- Use the Lane dropdown to filter to one lane.
- Click a bar to open the task panel. Click an agenda entry to open the
  linked task or job.
- Navigate to the previous / next day or jump to Today.

**Data.** `calendar_runs()` for the window; `calendar_dated()` for dated
items; `agent_schedules` for job occurrences; quota data from Prometheus.

**On a phone.** The timeline scrolls horizontally inside its own box with
sticky lane names. The Day agenda appears below the timeline.

## Scheduled

![Scheduled page showing the next 14 days grouped by date and recurring
job tables per host](../shots/scheduled.png)

Route `/scheduled` · template
`taskdesk/templates/scheduled/page.html` · view
`taskdesk/views/scheduled.py`

**Purpose.** The Scheduled page is a read-only mirror of everything with
a date: planned starts, due dates, and the scheduled jobs running across
all hosts. It lists the next 14 days of items and tables of recurring
jobs organized by host.

**What you see.**

- **Header.** Title "Scheduled" with the subtitle "planned starts, due
  dates and scheduled jobs" and the current time in Eastern.
- **Host warnings.** Warning lines for hosts that did not answer during
  the last read. Each line shows the host name, the source type (Hermes,
  systemd, systemd user, launchd), the error message, and when the host
  last answered. A part-time host that is off keeps its rows as last seen.
- **Next 14 days.** Items grouped by day: Overdue first, then Today,
  Tomorrow, and subsequent days. Each group contains planned starts
  ("Starts HH:MM"), due dates ("Due HH:MM" or "was due {Mon DD}"),
  one-shot jobs, and recurring jobs (runs at least 36 hours apart).
  Items show the task number, title, assignee, or job name and host.
- **Recurring jobs table.** One table per host with every job that is
  not one-shot. Each table shows host name with
  "as of HH:MM" when stale, and columns for Name (links to job page),
  Source, Schedule, Kind (script, agent, or agent wakes on change),
  Last run, and Next run. Paused jobs show a "paused" badge. Removed
  jobs show "removed {Mon DD}". A failure streak indicator shows
  "N failed in a row".
- **Show removed jobs.** A link to toggle visibility of removed jobs.

**What you can do.**

- Click a task in the Next 14 days section to open the task panel.
- Click a job to open the Scheduled job page. Click a task chip on a job
  to open that task.
- Use the "Show removed jobs" link to see jobs that the host no longer
  reports.
- Click the "Overdue" heading to filter the task list to overdue items.

**Data.** `agent_tasks` for planned starts and due dates;
`agent_schedules` for the job mirror; `agent_schedule_hosts` for host
reachability; `agent_task_dash` for linked task display state.

## Scheduled job

![Single scheduled job page showing fields like host, schedule, next run,
last run, prompt, and linked tasks](../shots/scheduled-job.png)

Route `/scheduled/{id}` · template
`taskdesk/templates/scheduled/job.html` · view
`taskdesk/views/scheduled.py`

**Purpose.** The Scheduled job page shows the full details of one scheduled
job: its schedule, run history, the command or prompt it runs, and the
tasks it is linked to.

**What you see.**

- **Header.** The job name with the host name and a link back to the
  Scheduled page.
- **Fields.** A list of properties:
  - Host, Source (Hermes, systemd, systemd user, launchd).
  - Profile (Hermes only), Domain (launchd only), Unit/User (systemd
    only).
  - Schedule (with "(one-shot)" for one-shot jobs), Kind (script, agent,
    or agent wakes on change), State (with "paused" badge if disabled).
  - Next run (relative time; "not recorded" for launchd; "now" if within
    10 minutes).
  - Last run (relative time; "never", "not since boot", or "not
    recorded" depending on source).
  - Last status, Last error (if any), Failure streak (Hermes only).
  - Monitor last changed (Hermes agent-gated only).
  - Skills, Script (Hermes only), Deliver (Hermes only).
  - Command (systemd/launchd only). Secret-like values in prompts and
    scripts are redacted as `[redacted]`.
  - First seen, Last seen, Changed, Removed timestamps.
- **Linked tasks.** A list of tasks named in the job's name or prompt,
  with task number, title, and state.
- **Prompt.** The full prompt text (Hermes jobs only). Secret-like values
  are redacted as `[redacted]`.

**What you can do.**

- Click a linked task to open the task panel.
- Click the "Scheduled" link to return to the Scheduled page.

**Data.** `agent_schedules` for the job's fields, prompt, and script;
`agent_task_dash` for the linked task display state.

## Quota resets

Quota reset data comes from Prometheus and is optional. If Prometheus is
unreachable or the scrape is stale, that provider gives no reset events, and
the page shows "quota data unavailable" in the Subscriptions row of the Week
and Day views and in the Month view footer. No error is displayed; the rest of
the calendar works normally.

The Month view shows chips for weekly resets (for example "Claude weekly
reset 20:00 · 33% used") and the current day or tomorrow's 5-hour resets.
The Week and Day views show Subscriptions row markers with the provider,
window, and usage percentage.

Without a Prometheus that serves these metrics, the same rule applies: no quota
chips or markers appear, and "quota data unavailable" shows as above. The Quota
resets toggle is on by default; turning it off hides the Subscriptions row.
