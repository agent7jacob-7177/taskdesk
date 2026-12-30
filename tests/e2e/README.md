# Looking at a change

Three tools: a Task Desk on demo data, pictures of its pages, and a check that the wall screens did not change. None
of them is part of the gate or CI, and none touches a database that already runs. The pictures and the wall check need
Chromium once: `uv run --with playwright python -m playwright install chromium`.

## Preview on demo data

```sh
uv run python tests/e2e/preview.py                # http://127.0.0.1:18790/ ; --port N for a second one
```

It starts a throwaway PostgreSQL (16 or later, `tests/conftest.py`), loads the schema and `db/seed/demo/`, makes a
wiki repository with five commits from `db/seed/demo/wiki/`, starts a made-up Prometheus and the app on 127.0.0.1,
prints the address and runs until Ctrl+C or SIGTERM, then removes all of it. No login: a loopback browser gets a
session. `PG_TEST_DSN` and `TASKDESK_*` in your environment are ignored.

The quota readings in it give one allowance window for every verdict of the Usage page (`docs/PAGES.md`). The GitHub
Actions minutes reset with the calendar month, so their verdict depends on the day. Times are relative to the start:
within the hour, finished work and recent bars start to leave Live and the clock. Start it again for fresh data.

## Page pictures

```sh
uv run --with playwright python tests/e2e/page_shots.py http://127.0.0.1:18790 /tmp/shots /live /board /wiki
```

One full-page PNG per path at 1470x923, 820x1180 and 390x844, dark and light. It prints what a picture can hide and
exits 1 on: sideways overflow, a script error (a refusal by the content security policy included), a response of 400
or more, and text cut off with neither an ellipsis nor a title. A box that scrolls cuts nothing; an ellipsis in a box
too narrow to show it does not count. Wall pages get their theme from the address (`?theme=`).

Open the pictures: the checks do not see alignment, spacing, overlap or empty areas.

## Wall check

For every change to a shared style, a Graph template or the registry (`docs/PAGES.md` "The wall keeps working"). Run
the build before the change next to yours, on the same data:

```sh
git worktree add /tmp/taskdesk-before origin/main
uv run python /tmp/taskdesk-before/tests/e2e/preview.py --port 18791 &
uv run python tests/e2e/preview.py &
uv run --with playwright python tests/e2e/wall_check.py http://127.0.0.1:18791 http://127.0.0.1:18790
```

It loads `/graph/clock/wall` (24 h and 1 h) and `/live/wall` from both, dark and light, waits until each has drawn its
data, and compares the computed style of every visible element. It exits 1 on a difference, on an element that only one
build has, on a page error, and on a wall that drew nothing. Texts, times, and what scripts or data set (an element's
own `style`, SVG geometry) are left out.

Start both previews one right after the other: with demo data of different ages, a bar or a finished card can have left
one of them, which reads as "only in new". A build from before `preview.py` has no preview; start its app by hand
(`db/seed/demo/README.md`).

# Browser walk

`walk.py`, `walk_notes.py`, `walk_wiki.py` and `walk_auth.py` (the last two have their own sections below) drive the
real app in Chromium and check what it shows against the database. CI runs all four on made-up data for every pull
request and push to main (job `e2e` in `ci.yml`). They are not part of the local gate.

## On made-up data (CI)

`run_ci.sh` takes `E2E_DSN`, an empty database of a throwaway PostgreSQL on a loopback port, and has no default. It
loads `db/seed/demo/` and `seed.sql`, makes `preview.py`'s wiki and Prometheus, starts `devapp.py` on a free port and
runs the walks on the schema `public` of that database: `walk_wiki.py` on an app of its own with `wiki_fixture/wiki`,
`walk_auth.py` with a password made for the run. It exits 1 when a check fails, when a walk skips a part or when an app
logs a Traceback, and then prints the app log. CI uploads the screenshots only when the job fails.

To run it here the way CI does (PostgreSQL 18 binaries, or Docker):

```sh
uv run --with playwright python -m playwright install chromium   # once
export RUNNER_TEMP=$(mktemp -d) GITHUB_ENV=$(mktemp)
.github/pg-start.sh 18
. <(grep -E '^PG_(BASE|PORT)=' "$GITHUB_ENV")
E2E_DSN="$PG_BASE/postgres" tests/e2e/run_ci.sh /tmp/taskdesk-e2e
eval "$(sed -n 's/^PG_STOP=//p' "$GITHUB_ENV")"
```

A second run needs a new PostgreSQL: the database is no longer empty.

## On a copy of live data

Run this before a release and after changes to a screen: live data has shapes the made-up data lacks. Keep its
screenshots and logs private. Here the walks use the schema `taskdesk_review`, a scratch copy. Never point them at the
live `public`.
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
OUT=$(mktemp -d)
WALK_DSN="$DSN" uv run --with playwright python tests/e2e/walk.py "$OUT/walk"
WALK_DSN="$DSN" uv run --with playwright python tests/e2e/walk_notes.py "$OUT/notes"
```

Both walks take `--desktop WxH` (default 1440x900) and `--phone WxH` (default 390x844) for their windows. The wall
screens and the 360 px phone check of the calendar keep their own sizes.

The walks read `WALK_DSN` (else `TASKDESK_DSN`, else `service=agent_db`) for their own SQL checks, always with
`search_path=taskdesk_review`; `walklib.py` holds the shared helpers. Each prints PASS/FAIL per check and a summary
(`N/M passed`, then the failed and the skipped checks). The exit code is 0 only when every check that ran passed;
a failed check, a crash or a run without checks is not 0. `walk.py` skips the Usage drill-downs without a Prometheus
reading and the wiki without `TASKDESK_WIKI_DIR`; the summary names what it skipped. They pick their tasks from the copy
(a To do task with a brief and history; the newest `taskdesk` task), so run step 1 again before a fresh walk: the
walks leave comments, notes, answered questions and one row set to running behind.
When no To do task fits (an empty queue), `walk.py` queues a task on hold in the scratch schema and walks that one.

`seed.sql` holds what the walks need and the demo data lacks: the project `taskdesk`, a To do task that another one
waits for, and finished tasks last month. Loaded once after `db/seed/demo/` on a throwaway database (`WALK_SCHEMA=public`),
both walks pass without any live data. The preview and the site's pictures leave it out.

Steps of `walk.py` (Calendar checks added in step 11, task 1567; count in its last line; Task Desk is read-only except notes, comments and answers since task 973):

1. board loads; the Board badge and the Needs you count equal the DB (tasks waiting on the owner, `needs owner` or before 031 `needs <owner key>`, plus open agent questions);
   no New task button on the board, list, projects, project page or live
2. open a To do task from the board: panel with title, brief, Waits on / Blocks and every history event; no form or
   `hx-post` to `/task/.../action|edit|deps|preview`, `/new` or project edit (only the notes routes); no state buttons
3. add a comment with Ctrl+Enter: stored open, `task_id` set, by the owner, shown in the thread
4. drag the card onto On hold: it stays in To do, nothing saved, no Sortable on the page
5. agent question on that task (`note_ask_new` in SQL): question card in Needs you, badge and count up by one; the
   card opens the task, answer in the Answer box; the question is ingested with outcome `Answered in N<id>`, the
   answer is a new open note with `reply_to` = the question; card gone, badge back down
6. Live & flow: `<main agent> now` and `clock` render and refresh every 60 s, the now strip = DB; on `<main agent> now`, arcs without a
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
10. phone: no horizontal overflow on board, list, projects, live, flow views, project page and task page; bottom nav with
    Live, Usage, Calendar, Tasks, Wiki, More and the badge; board tabs show one column; a card opens the panel; flow lane/input bars
11. Calendar: month, week and day at 1440 and 390 px, switcher box identical, phone overflow, week groups, a past day = /list total (see docs/CALENDAR.md)

Steps of `walk_notes.py` (35 checks): projects card to the project page (no Edit button), notes added with
Ctrl+Enter, edit, delete, the main agent's question on the owner's note answered by editing, the Ingested tray, a task chip,
Read again, a project-level agent question answered from the Answer box at the top of the notes (the "N questions
for you" heading and the Board badge update), a comment in the task panel, phone width, unknown project.

## Wiki and task search walk

`walk_wiki.py` needs the app on the demo data plus `seed.sql` in a throwaway database (schema `public`), with
`wiki_fixture/wiki` as its wiki folder. Not a copy of that folder: the traversal checks ask for `outside.md` and
`outside.svg`, which lie next to it. `TASKDESK_QMD_URL` points at a closed port, so that search scans the files and no
real search server answers.

```sh
DSN="postgresql://...throwaway..."   # an empty database: never service=agent_db
python3 db/apply.py --dsn "$DSN" --fresh --seed db/seed/demo      # uv run python if psycopg is not installed
psql -X -v ON_ERROR_STOP=1 -d "$DSN" -f tests/e2e/seed.sql
TASKDESK_DSN="$DSN" TASKDESK_SCHEMA=public TASKDESK_WIKI_DIR="$PWD/tests/e2e/wiki_fixture/wiki" \
  TASKDESK_QMD_URL=http://127.0.0.1:9/mcp uv run uvicorn --app-dir tests/e2e devapp:app --host 127.0.0.1 --port 8799 &
WALK_DSN="$DSN" WALK_SCHEMA=public uv run --with playwright python tests/e2e/walk_wiki.py "$(mktemp -d)"
```

It takes `--desktop` and `--phone` as the other walks do, and exits 0 only when every check passed. It covers:

1. the Wiki index, a folder, a page with headings, a code block and a table, an internal link and Back, an image and a
   file link through `/wiki-file`;
2. `/wiki/search`: a known page found and opened, an empty search, a search without a match;
3. the task search of the search box (Ctrl+K; the search button on a phone): a known task found and opened. There is
   no `/tasks/search` page and no dependency picker, as Task Desk does not create tasks;
4. `../` (also percent-encoded) under `/wiki/` and `/wiki-file/` answers 404;
5. phone window: no horizontal overflow, no script errors.

## Switchover probe

`switchover_probe.py BASE_URL TEST_TASK_ID PASSWORD_FILE SECONDS` writes once a second through a Task Desk instance
(a task comment via `POST /notes/task/{id}` with the CSRF token, as the UI does), reads `/board/columns`, and checks
`/healthz` of the running service, printing `HH:MM:SS write=... read=... prod_healthz=... took=...`. The UI cannot
delete comments, so every one starts with `[switchover probe]`; remove them afterwards in the schema the instance used:

```sql
DELETE FROM agent_task_events WHERE kind = 'commented' AND detail LIKE '[switchover probe]%'; DELETE FROM agent_notes WHERE body LIKE '[switchover probe]%';
```

## Login and CSRF

`walk.py` and `walk_notes.py` run through `devapp.py`, which switches both off. `walk_auth.py` checks them: it starts
the real app (`taskdesk.app`) itself on a free loopback port, with open LAN mode off and a temporary config directory
that holds the hash of `WALK_PASSWORD`, so nothing has to run first and no password file of an install is read or
written. Give it a made-up, throw-away password, never a real one, and do not commit it.

```sh
# data: step 1 above, or a throwaway database with db/seed/demo/ and seed.sql (WALK_SCHEMA=public)
WALK_PASSWORD=$(openssl rand -hex 12) WALK_DSN="$DSN" \
  uv run --with playwright python tests/e2e/walk_auth.py "$(mktemp -d)"
```

It checks: `/healthz` answers without a login; `/board` leads to `/login?next=`; a wrong password shows the error and
sets no session; the right one lands on the page asked for; a task comment from the page is stored; the same POST
without the CSRF token or with a wrong one gets 403 and stores nothing; Sign out leads to `/login` and `/board`
redirects again; login and Sign out on a phone. The write is a comment because the web UI cannot change a task's state.
It leaves two comments behind, uses one of the five wrong passwords of its own temporary lockout, and writes the
screenshots and the app log to the directory given. It takes `--desktop WxH` (default 1440x900) and `--phone WxH`
(default 390x844).
