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
- A row of summary tiles across all projects: "waiting on you" (the board's Needs
  you column), "in progress", "ready to start" (the To do column), "on hold", and
  "done in 7 days".
- A grid of project cards. Each card shows:
  - The project name (short name when available, full name below) and a link to
    the project page (`/project/{key}`).
  - A progress ring with the percentage of tasks done.
  - Counts for done, in progress, and open tasks.
  - A list of phases, each with a progress bar showing done and in-progress
    shares, and the fraction done/total. Each named phase links to the board
    filtered by that project and phase.
- "No projects yet" when there are no projects, or "No tasks yet" on a card
  whose project has no tasks.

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
- A Progress section with a percentage ring, done/in-progress/open counts (where
  "open" matches the Open tasks count below it), and a phase breakdown with
  bars and done/total fractions. Each phase links to the board filtered by that
  project and phase. When two or more phases are finished, they fold into a
  closed `"N finished phases"` line that opens them.
- An Open tasks section with tasks grouped by board column (Needs you, To do,
  In progress, On hold, Problem). Each group shows a count and a list of task
  rows with the task number, title, phase, size badge, and assignee avatar. On
  hold shows the first eight rows and folds the rest behind `"show N more"`.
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

- A write box with a textarea, an "Add note" (project) or "Add comment" (task)
  button, and a hint that the main agent reads new notes about 10 minutes after
  you stop writing.
- Open notes listed in order, oldest first. Each note shows the author, time,
  and body as plain text with line breaks preserved.
- An agent question appears at the top of the open list with a "(agent) asks"
  block and an Answer box. The owner's answer goes back to the agent as the
  owner's own note.
- When an agent asks about one of the owner's notes instead, that note shows the
  question and an "Edit to answer" button: the edited note is the answer.
- A collapsed Ingested tray (summary "Ingested (N)") showing previously ingested
  notes with their outcome, who ingested them, when, and chips for any tasks
  created or changed by the ingestion. Each tray item has a "Read again" button
  that restores it to open.

**What you can do.** Write a new note or comment. Edit or delete your own open
notes and comments (an answer note can be edited but not deleted). Answer agent
questions in the Answer box (`POST /note/{id}/answer`). Restore ingested notes
with "Read again". The agent that reads the notes is not part of this repo.

**Data.** Reads `NotesStore.thread(project=key)` or `NotesStore.thread(
task_id=id)` which returns open items (state open or question, oldest first) and
tray items (state ingested, newest first), each with associated task information.

## Wiki

![Wiki index page listing folders and markdown files](../shots/wiki.png)

Route `/wiki` · template `taskdesk/templates/wiki/page.html` · view
`taskdesk/views/wiki.py`

**Purpose.** Browse a folder of markdown notes as a read-only wiki.

**What you see.**

- The front page `/wiki` (`taskdesk/templates/wiki/home.html`): a large search
  field that opens `/wiki/search`, **What changed** (one entry per commit with
  its pages, or the newest files when the folder is not a git clone), **Pinned**
  (setting `wiki_pins`, absent without it), **Folders** with one line each, and
  "About this wiki" (the `README.md`). `index.md` stays at `/wiki/index.md`.
- On the other pages, a header bar with the title "Wiki", a search box and a
  breadcrumb trail showing the current folder path.
- A folder page shows the
  folder's `README.md`, a listing of markdown pages and subfolders, and a chip to
  show or hide the archive and raw source folders.
- When a wiki page is open, its rendered markdown content with a metadata line
  (Status, Updated, Keywords, and Project and About when they are not `none`)
  when the page has a header: a first line `📊 METADATA BLOCK` (older pages have
  a `#` before it), `Key: value` lines and a closing `---`.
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
to go up folders. Images and PDFs inside the folder are served by
`/wiki-file/{path}`; a link the app cannot serve becomes plain text.

![Wiki search results page](../shots/wiki-search.png)

Route `/wiki/search?q=<term>` · template `taskdesk/templates/wiki/search.html`
· view `taskdesk/views/wiki.py`

**What you see.** Search results with a count, the search term, and the backend
that answered (QMD or file scan). Each result shows the page title, path, and a
snippet.

**What you can do.** Click results to open the page. The "Include archive and
raw sources" chip adds `?all=1`. When no QMD server answers, `wiki.scan()`
searches the visible markdown files for the text and returns at most 50 results.

## Signing in

![The login page with a password field and sign-in button](../shots/login.png)

Route `/login` (GET, POST), `/logout` (POST) · template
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
(`TASKDESK_OPEN_LAN=0`), every request requires the password.

**Lockout.** Five wrong passwords lock login for five minutes. The lockout state
is stored in `TASKDESK_CONFIG_DIR/lockout.json`.

**Data.** The password hash is stored in `TASKDESK_CONFIG_DIR/password.hash` as
a scrypt string. The session secret is in `TASKDESK_CONFIG_DIR/session.key`.
