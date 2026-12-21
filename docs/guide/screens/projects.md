# Projects, notes and wiki

The Projects screen shows a summary of every project with a progress ring, phase
breakdowns, and summary tiles. From there you open a project page to see its open
tasks and the notes thread. The Wiki is a read-only view of a folder of markdown
notes with search.

## Projects

![Project summary page with tiles and cards](../shots/projects.png)

Route `/projects` · template `taskdesk/templates/projects/page.html` · view
`taskdesk/views/projects.py`

**Purpose.** Give the owner a quick view of every project's progress and the
current task distribution across board columns.

**What you see.**

- A header bar with the page title "Projects" and a search box that links to
  `/list` with the entered query.
- A row of summary tiles (`<ul class="ptiles">`): "N waiting on you" (tasks in
  the `needs owner` state), "N in progress", "N ready to start" (queued, not
  started), "N on hold", and "N done in 7 days".
- A grid of project cards. Each card shows:
  - The project name (short name when available, full name below) and a link to
    the project page (`/project/{key}`).
  - A progress ring with the percentage of tasks done.
  - Counts for done, in progress, and open tasks.
  - A list of phases, each with a progress bar showing done and in-progress
    shares, and the fraction done/total. Each phase row links to the board
    filtered by that project and phase.
- An empty state when there are no projects, or "No tasks yet" when a project
  has no tasks.

**What you can do.** Click a project card to open the project page. Click a phase
row to open the board filtered to that project and phase. Use the search box to
search tasks across all projects.

**Data.** Reads `db.projects()` (returns key, name, repo, and phases with
per-phase totals, done, and in-progress counts) and `db.counts(Filters())` for
the summary tiles.

## Project page

![Project page with header, progress, open tasks, and notes thread](../shots/project.png)

Route `/project/{key}` · template `taskdesk/templates/project/page.html` · view
`taskdesk/views/project.py`

**Purpose.** See all open work for a single project, its phase progress, and the
notes thread where the owner communicates with the agents.

**What you see.**

- A header with the project name, a status pill (Active, Paused, or Done), and
  a link to the project's repository (when set). The breadcrumb links back to
  `/projects`.
- A description rendered as markdown (or "No description" when empty).
- A Progress section with a percentage ring, done/in-progress/open counts, and
  a phase breakdown with bars and done/total fractions. Each phase links to the
  board filtered by that project and phase.
- An Open tasks section with tasks grouped by board column (Needs you, To do,
  In progress, On hold, Problem). Each group shows a count and a list of task
  rows with the task number, title, phase, size badge, and assignee avatar.
  Clicking a task opens its panel. A "Done tasks" link goes to the list
  filtered to the project with `state=done`.
- A Notes section with the open question count (when there are agent questions
  for the owner on this project). The notes thread loads via htmx and includes
  a write box, open notes, and a collapsed Ingested tray.

**What you can do.** Click task rows to open the task panel. Write notes on the
project page. Edit or delete your own open notes. Answer agent questions.
Restore ingested notes from the tray. The UI is read-only: no button changes a
task; the owner writes notes, comments and answers, and the agents make the
changes.

**Data.** Reads `NotesStore.project(key)` for the project row,
`NotesStore.open_questions(key)` for the question count, `db.board(
Filters(project=key))` for the open tasks grouped by column, and
`NotesStore.thread(project=key)` for the notes thread (open items and ingested
tray).

**On a phone.** The project page uses the same two-column layout but the
sidebar notes section stacks below the main content on narrow screens.

## Notes and comments

Notes go on project pages; comments go on task pages. An agent reads open notes
and comments, acts on them, and marks each one ingested with a one-line outcome,
which moves it to a collapsed tray. The owner can edit, delete or restore their
own notes (routes `POST /note/{id}/edit`, `/note/{id}/delete`,
`/note/{id}/restore`).

Route `/notes/project/{key}`, `/notes/task/{id}` · template
`taskdesk/templates/notes/_thread.html` · view
`taskdesk/views/notes.py`

**Purpose.** A threaded conversation between the owner and the agents on a
project or a specific task.

**What you see.**

- A write box with a textarea, an "Add note" or "Add comment" button, and a
  hint that the main agent reads new notes about 10 minutes after you stop
  writing.
- Open notes listed in order, oldest first. Each note shows the author, time,
  and body as plain text with line breaks preserved.
- An agent question (created by an agent with `kind='ask'`) appears at the top
  of the open list with an amber "agent asks" block and an answer box. The
  owner's answer becomes their own open note.
- A collapsed Ingested tray (summary "Ingested (N)") showing previously ingested
  notes with their outcome, who ingested them, when, and chips for any tasks
  created or changed by the ingestion. Each tray item has a "Read again" button
  that restores it to open.

**What you can do.** Write a new note or comment. Edit or delete your own open
notes and comments. Answer agent questions by editing the question note. Restore
ingested notes with "Read again". The agent side is not in this repo, so the
main agent reads new notes and comments about 10 minutes after the newest one
was written, acts on them, and marks each one ingested with a one-line outcome.

**Data.** Reads `NotesStore.thread(project=key)` or `NotesStore.thread(
task_id=id)` which returns open items (state open or question, oldest first) and
tray items (state ingested, newest first), each with associated task information.

## Wiki

![Wiki index page listing folders and markdown files](../shots/wiki.png)

Route `/wiki` · template `taskdesk/templates/wiki/page.html` · view
`taskdesk/views/wiki.py`

**Purpose.** Browse a folder of markdown notes as a read-only wiki.

**What you see.**

- A header bar with the title "Wiki", a subtitle "notes, read only", and a
  search box that links to `/wiki/search`.
- A breadcrumb trail showing the current folder path.
- When a wiki folder is configured (`TASKDESK_WIKI_DIR`), the index page shows
  `index.md` (or the folder's `README.md`), a listing of markdown pages and
  subfolders, and a toggle to show or hide archive and raw source folders.
- When a wiki page is open, its rendered markdown content with a metadata line
  (Status, Updated, Keywords) when the file includes a metadata block.
- A search results page listing files by title, path, and a text snippet, with
  the search backend shown (QMD or file scan).

**What you can do.** Browse folders and pages by clicking links. Search through
the wiki files. Toggle `?all=1` to include hidden folders.

**Data.** The wiki reads files from `TASKDESK_WIKI_DIR`. Rendering uses
markdown-it with CommonMark, tables, strikethrough, and linkify enabled. Search
uses a QMD server (`TASKDESK_QMD_URL`) with a file-scan fallback (substring
search, 50 results at most).

![A wiki page with rendered markdown and breadcrumb navigation](../shots/wiki-page.png)

Route `/wiki/{path}` · template `taskdesk/templates/wiki/page.html` · view
`taskdesk/views/wiki.py`

**What you see.** A single rendered markdown page with its metadata, title, and
content. Relative links in the page resolve to other wiki pages. Images from
other sites become plain links so reading a page loads nothing from the internet.
Pages over 2 MB are not shown.

**What you can do.** Click links to navigate to other pages. Use the breadcrumb
to go up folders. Pages over 2 MB are not shown.

![Wiki search results page](../shots/wiki-search.png)

Route `/wiki/search?q=<term>` · template `taskdesk/templates/wiki/search.html`
· view `taskdesk/views/wiki.py`

**What you see.** Search results with a count, the search term, and the backend
that answered (QMD or file scan). Each result shows the page title, path, and a
snippet.

**What you can do.** Click results to open the page. Adjust `?all=1` to include
hidden folders. On failure, `wiki.scan()` does a case-insensitive substring
search across all visible markdown files, returning at most 50 results.

## Signing in

![The login page with a password field and sign-in button](../shots/login.png)

Route `/login` (GET), `/logout` (POST) · template
`taskdesk/templates/login.html` · view `taskdesk/auth.py`

**Purpose.** Authenticate the owner so they can access the task interface.

**What you see.** A simple page with the Task Desk logo, the site label (from
the registry setting), a password field, a "Sign in" button, and a note that the
login locks for 5 minutes after 5 wrong tries.

**What you can do.** Enter the password to sign in. A signed session cookie
(`taskdesk_session`) is set for 30 days, signed and `HttpOnly`. The login page
follows the same theme setting as the rest of the app.

**On a phone.** The login page is the same on all screen sizes.

**Open LAN mode.** When `TASKDESK_OPEN_LAN=1` is set, requests from private or
loopback addresses are signed in automatically without a password. A normal
signed session is minted and the cookie is set, so CSRF works as before.
`GET /login` redirects to the home page, and the Sign out button is hidden. Any
other address still gets the password login page. When open LAN mode is off
(`TASKDESK_OPEN_LAN=0` or unset), every request requires the password.

**Lockout.** Five wrong passwords lock login for five minutes. The lockout state
is stored in `TASKDESK_CONFIG_DIR/lockout.json`.

**Data.** The password hash is stored in `TASKDESK_CONFIG_DIR/password.hash` as
a scrypt string. The session secret is in `TASKDESK_CONFIG_DIR/session.key`.
