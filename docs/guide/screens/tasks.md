# Tasks

The Tasks section shows the owner's work in three views: a Board with columns, a List table with
filters and sorting, and a Task panel that opens when you click any card or list row. You use the
Board to scan status and answer agent questions, the List to drill into specific tasks, and the
panel to read details, attach files, and comment.

## Board

![Board columns with project filter](../shots/board.png)

Route `/board` · template `taskdesk/templates/board/page.html` ·
view `taskdesk/views/board.py`

**Purpose.** The Board gives the owner a quick overview of all tasks grouped into six columns by
status. (The app's landing page, `/`, is the "Live flow" view under Live.)

**What you see.** At the top, the page title, the project count, and a search box, and
the switcher between Needs you, Board, List and Projects. Below that, a Filter menu with Project, Phase,
Assignee, Kind and Quiet only, and beside it a chip for each filter that is set. The Quiet filter shows
only interactive tasks with no recent activity. A line above the columns names the lanes that are paused
or down, until when and why; it is absent while all lanes are up.

The main area has six columns: Needs you, To do, In progress, On hold, Problem, and Done, 7 days.
To do and Problem shrink to a narrow strip when they are empty, and Done is always a strip that opens
the list of the tasks it counts. On hold shows three counts instead of cards (held by hand, waiting for
another task, waiting for a date), and each opens its list. Each column header shows its label and a count. The Needs you column shows open agent questions
above the task cards. Question cards display the agent's key, the first 120 characters of the
question, and a link to the task or project thread.

Each task card shows the task ID, title, project pill, phase, assignee, size badge, and a state
pill with colour. Cards in the In progress column show how long the task has been running;
below them, tasks with no recent activity are listed as quiet lines. A paperclip icon with a count appears when the task has attachments.

**What you can do.** Open the Filter menu to filter by project, phase, assignee, or kind; click a
chip to remove that filter. Click a card to open the
task panel. Click "show all in the list" when a column has more than 50 tasks to open the List
view with that column's state filter. The search box filters by task ID and title text.

**Data.** The page reads `agent_task_dash` through `db.board()` and `db.questions()`. Options
(phases, assignees, projects) come from `db.options()`.

**On a phone.** The columns stand one below the other, and an empty one is a single line. A tab bar at the bottom holds the same six items as the desktop sidebar (Live, Usage, Calendar, Tasks, Wiki, and More).

![Board in dark theme](../shots/board-dark.png)

Route `/board` · template `taskdesk/templates/board/page.html` ·
view `taskdesk/views/board.py`

The dark theme uses the same layout. Tokens for dark sit on `:root`, light tokens on
`[data-theme="light"]`. The theme switch is inside the More menu in both the sidebar and the phone bottom bar.

![Board on a phone](../shots/board-phone.png)

Route `/board` · template `taskdesk/templates/board/page.html` ·
view `taskdesk/views/board.py`

On a phone the sidebar collapses to a top bar with the logo and page title, and the bottom nav
replaces the sidebar. The board columns stack vertically.

## List

![The List table with all tabs visible](../shots/list.png)

Route `/list` · template `taskdesk/templates/list/page.html` ·
view `taskdesk/views/list.py`

**Purpose.** The List shows every task in a sortable table with many filters. It is the target when
you click most counts or drill down from the Graph, Calendar, or Finance pages.

**What you see.** A search box at the top. Below, a row of project filter chips and a series of
filter menus: Phase, Assignee, Due (Overdue and Due in 7 days), Scheduled, and many more. Active
filters appear as removable chips above the table.

Five tabs span the width: All, Open, Needs you, Done, Cancelled. Each tab shows a count. The Open
tab merges the five open state columns (Needs you, To do, In progress, On hold, Problem).

The table has nine columns: ID, Status, Due, Title, Project, Phase, Assignee, Size, and Updated.
Column headers are clickable to sort. The Status column shows a state pill and, when relevant,
extra context like "Waits on #123" or "Running".

**What you can do.** Click project chips to filter. Use the dropdown menus for Phase and Assignee.
Click a tab to change the state filter. Click any column header to sort ascending or descending.
Click a task row or ID to open the task panel. The pager at the bottom shows the current range and
Previous/Next buttons. Each page holds 50 tasks.

**Data.** The page reads `agent_task_dash` through `db.tasks()`, `db.counts()`, and `db.date_counts()`.
Options come from `db.options()`.

![List with filter chips from a drill-down](../shots/list-filtered.png)

Route `/list?<filters>` · template `taskdesk/templates/list/page.html` ·
view `taskdesk/views/list.py`

When you drill down from the Graph, Calendar, or Finance pages, the List opens with filter chips
pre-filled. The chips show the filter name and value, and each has an X to remove it. The chip
labels include context such as "Worked on in the last 7 days" or "Lane: omega".

## Task panel

![A task panel with dependencies, history, comments, and attachments](../shots/task.png)

Route `/task/{id}` · template `taskdesk/templates/task/page.html` ·
view `taskdesk/views/task.py`

**Purpose.** The task panel shows one task in full detail. It opens as a slide-in panel from any
card or list row, or as a standalone page at the URL path.

**What you see.** The panel header shows the task ID, a state pill, the project pill, and a
paperclip badge. Below, a title, and a top facts row with Assignee, Size, Worker (when different
from assignee), Cost, and Planned start / Due when set, followed by a folded `N more details`
section with Kind, Priority, Model, Thinking, Phase, Labels, Repo, Created, Updated, and Workdir.

The panel continues with Error (when failed or blocked) or Result (when done) first below the
facts, Expected time (while open), Attachments (when any exist), Brief (open while the task is open,
folded when done or cancelled), Comments (right after Result and Attachments when done, after Brief
when open), Dependencies, Parent epic, Children, Scheduled jobs, and a folded History section with
its event count.

The Dependencies section shows two groups: "Waits on" (tasks this task depends on) and "Blocks"
(tasks blocked by this one). Each dependency is a clickable chip linking to that task.

The History section is a folded `<details>` timeline of events. Each event shows who performed it,
when, and a description. Edit events show the old and new values. Done events show the result
note.

The Comments section loads the note thread from `/notes/task/{id}`.

**What you can do.** Open folded `<details>` sections (or jump to `#brief-{id}` or `#history-{id}`
to open them directly); opened sections and half-written comments stay across panel refreshes.
Click dependency chips to open other task panels. Click the project pill to open the project page.
Write a comment in the text box and press Ctrl+Enter. Click the Close button or press Escape to
dismiss the panel. Click Back to return to the Board.

**Data.** The panel reads the task from `db.task()`, events from `agent_task_events`, dependencies
from `agent_task_deps`, scheduled jobs from `ScheduledStore`, and attachments from
`agent_task_attachments`.

![Task panel on a phone](../shots/task-phone.png)

Route `/task/{id}` · template `taskdesk/templates/task/page.html` ·
view `taskdesk/views/task.py`

On a phone the panel fills the viewport. The back button and close button both appear at the top.
Sections stack vertically.

![An open agent question with its Answer box](../shots/task-question.png)

Route `/task/{id}` · template `taskdesk/templates/task/page.html` ·
view `taskdesk/views/task.py`

When the task has an open agent question, the question appears at the top of the comments thread
with the agent's key, the question text, and an Answer text box. The owner writes an answer and
submits it. The answer becomes the owner's own open note, and the question moves to the Ingested
tray.

## Comments and agent questions

The comments thread loads from the route `/notes/task/{id}` with a GET request. It shows a write
box at the top, then any open notes, then the Ingested tray.

The owner writes a comment in the text box and submits. The note goes to the Ingested tray about
ten minutes after the owner stops writing. The hint text shows the main agent's name.

An agent question (kind `ask`, state `question`) shows at the top of the thread with an Answer box.
The question displays the agent's key and the question text. The owner types an answer and submits.
The answer becomes the owner's own open note with a `reply_to` pointer to the question. The
question moves to the Ingested tray with the answer displayed.

Agent questions also appear in the Needs you column on the Board as question cards, and in the
nav badge as a count of open questions. On the project page, a question count appears next to the
Notes heading.

## Attachments

![The Attachments section of a task with a markdown file open in the viewer](../shots/attachment.png)

Routes `/task/{id}/attachments` and `/attachment/{id}/view` ·
template `taskdesk/templates/task/_attachments.html` ·
view `taskdesk/views/attachments.py`

**Purpose.** Attachments let the owner review files, images, videos, audio, and text attached to
tasks. They are displayed inline in the task panel.

**What you see.** The Attachments section in the task panel lists each attachment with its title,
type icon, size, who added it, and when. Items marked for review show an amber "for review" label.

File attachments show a thumbnail grid for images, a video player for video, an audio player for
audio, a collapsible rendered block for markdown, and a collapsible pre block for text files. PDF
attachments show an Open link. All file types show a Download link.

Three attachment kinds exist:
- `file`: stored on the Task Desk host, served from `/attachment/{id}`
- `wiki`: a link to a wiki page at `/wiki/<path>`
- `url`: a clickable external link

**What you can do.** Click an image thumbnail to open it in a lightbox overlay. Click Download to
save any file type. Click an external link to open it in a new tab. The paperclip badge on board
and list cards shows the attachment count and turns amber when any attachment is for review.

**Data.** Attachments are read from `agent_task_attachments`. The upload route accepts POST to
`/api/tasks/{id}/attachments` with a Bearer token. The file route serves from `/attachment/{id}`.
The viewer route for markdown and text files is at `/attachment/{id}/view`.
