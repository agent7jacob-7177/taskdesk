# Browser walk

`walk.py` and `walk_notes.py` drive the real app in Chromium and check each step against the database. They are not
part of the gate or CI (they need a browser and a scratch copy of the task tables); run them before a release and
after changes to a screen.

They only ever use the schema `taskdesk_review`, a scratch copy. Never point them at `public`.
`make_review_schema.sh` loads the same SQL files as `tests/conftest.py`: both read `db/ORDER`, in one transaction.

```sh
DSN="service=agent_db"   # or e.g. "host=... dbname=agent_db user=..."

# (taskdesk_review owned by someone else? REVIEW_SCHEMA=name for step 1, TASKDESK_SCHEMA=name for the app, WALK_SCHEMA=name for the walks)
# 1. scratch copy of the live task tables (drops and recreates the schema; reads public, writes only taskdesk_review).
#    The second argument is the site's entity registry seed (a file or a directory), loaded before the data copy:
#    the walks read the owner and the main agent from it, and 031's flow-lane foreign key needs its lanes.
PG_TEST_DSN="$DSN" tests/e2e/make_review_schema.sh db <site seed>

# 2. the app on that schema, login and CSRF switched off (review server, bound to localhost)
TASKDESK_DSN="$DSN" TASKDESK_SCHEMA=taskdesk_review \
  uv run uvicorn --app-dir tests/e2e devapp:app --host 127.0.0.1 --port 8799 &

# 3. the walks; screenshots land in the directory given (once: uv run --with playwright python -m playwright install chromium)
WALK_DSN="$DSN" uv run --with playwright python tests/e2e/walk.py /tmp/taskdesk-walk
WALK_DSN="$DSN" uv run --with playwright python tests/e2e/walk_notes.py /tmp/taskdesk-walk-notes
```

The walks read `WALK_DSN` (else `TASKDESK_DSN`, else `service=agent_db`) for their own SQL checks, always with
`search_path=taskdesk_review`; `walklib.py` holds the shared helpers. Each prints PASS/FAIL per check and a summary
(`N/M passed`, then the failed checks); exit code 0 means every check passed. They pick their tasks from the copy
(a To do task with a brief and history; the newest `taskdesk` task), so run step 1 again before a fresh walk: the
walks leave comments, notes, answered questions and one row set to running behind.

Steps of `walk.py` (Calendar checks added in step 11, task 1567; count in its last line; Task Desk is read-only except notes, comments and answers since task 973):

1. board loads; the Board badge and the Needs you count equal the DB (tasks waiting on the owner, `needs owner` or before 031 `needs <owner key>`, plus open agent questions);
   no New task button on the board, list, projects, project page or graph
2. open a To do task from the board: panel with title, brief, Waits on / Blocks and every history event; no form or
   `hx-post` to `/task/.../action|edit|deps|preview`, `/new` or project edit (only the notes routes); no state buttons
3. add a comment with Ctrl+Enter: stored open, `task_id` set, by the owner, shown in the thread
4. drag the card onto On hold: it stays in To do, nothing saved, no Sortable on the page
5. agent question on that task (`note_ask_new` in SQL): question card in Needs you, badge and count up by one; the
   card opens the task, answer in the Answer box; the question is ingested with outcome `Answered in N<id>`, the
   answer is a new open note with `reply_to` = the question; card gone, badge back down
6. Graph: `svg.sankey` with ribbons and outcome labels, as wide as the content area; every outcome number, the
   total and New this week equal the `week_flow` query run in SQL; the projects dropdown lists the projects with
   work this week, all ticked; None disables Show; one project filters (`?project=`, "1 of N projects", DB total);
   a ribbon lands on `/list` with `week`, `origin`, `state` and `project` set and the same number of tasks as the
   DB; the Done node of the unfiltered graph lands on the Done tab with the DB count; <main agent> now, lanes and clock
   render and refresh every 60 s, the now strip = DB, week task lanes = list = DB; on <main agent> now, arcs without a
   task never catch the pointer, 10 px off a task arc shows its task in the tooltip above the main agent's line while the
   other arcs stay visible, and a click there opens that task (tasks 1251, 1255); the task list under the chart has
   one row per task handed out in 24 h (= DB), each tied to its arc; hovering a row lights the arc, a row opens it;
   the clock's 24 h | 1 h switch (task 1312) sits left of the view switcher, which keeps its place, and gives the
   60-minute face, polled in its window; the seam label stays clear of the hand on both faces; on the wall (1080p and
   768p) the full-screen button and the switch take clicks, the 1-hour wall keeps its corners clear of the dial and
   its numbers = the 1-hour header, and the switch hides with the button
7. theme switch (Auto default, Light kept after a reload, back to Auto)
8. a locked (running) row: notice, In progress, only the comment form
9. a list row opens the panel; no JS errors
10. phone: no horizontal overflow on board, list, projects, graph, project page and task page; bottom nav with
    Board, List, Projects, Graph and the badge; board tabs show one column; a card opens the panel; graph bars (links to the list)
11. Calendar: month, week and day at 1440 and 390 px, switcher box identical, phone overflow, week groups, a past day = /list total (see docs/CALENDAR.md)

Steps of `walk_notes.py` (35 checks): projects card to the project page (no Edit button), notes added with
Ctrl+Enter, edit, delete, the main agent's question on the owner's note answered by editing, the Ingested tray, a task chip,
Read again, a project-level agent question answered from the Answer box at the top of the notes (the "N questions
for you" heading and the Board badge update), a comment in the task panel, phone width, unknown project.

## Switchover probe

`switchover_probe.py BASE_URL TEST_TASK_ID PASSWORD_FILE SECONDS` writes once a second through a Task Desk instance
(a task comment via `POST /notes/task/{id}` with the CSRF token, as the UI does), reads `/board/columns`, and checks
`/healthz` of the running service, printing `HH:MM:SS write=... read=... prod_healthz=... took=...`. The UI cannot
delete comments, so every one starts with `[switchover probe]`; remove them afterwards in the schema the instance used:

```sql
DELETE FROM agent_task_events WHERE kind = 'commented' AND detail LIKE '[switchover probe]%'; DELETE FROM agent_notes WHERE body LIKE '[switchover probe]%';
```
