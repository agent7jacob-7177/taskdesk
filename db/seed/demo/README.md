# Demo data set

A made-up fortnight of a small team of agents, so that every Task Desk screen has something to show. The docs site's
screenshots are taken from it, and a browser walk can start from it. All names are the demo names of
`db/seed/example/`; nothing comes from a real installation.

## Load it

One command, on an empty database of PostgreSQL 16 or later:

```sh
uv run python db/apply.py --dsn "$DSN" --fresh --seed db/seed/demo
```

This directory is a complete seed: the files `010` to `090` are links to `db/seed/example/` (a test fails when an
example file has no link here), the files `100` and up are the demo data. They load once: the first one stops on a
database that already has tasks. Run them through `db/apply.py`, which uses one session for all files (the files share
temporary helper functions).

## Start the app

`uv run python tests/e2e/preview.py` does all of this on a throwaway database, with made-up quota readings and the
wiki below (`tests/e2e/README.md`). By hand:

```sh
export TZ=America/New_York PGTZ=America/New_York     # see "Time"
export TASKDESK_DSN="$DSN" TASKDESK_ATTACH_DIR="$(mktemp -d)" TASKDESK_CONFIG_DIR="$(mktemp -d)"
export TASKDESK_OPEN_LAN=1                            # a loopback browser needs no password
export TASKDESK_PROMETHEUS_URL=http://127.0.0.1:9 # nothing listens there: the default (localhost:9090) could show real readings
for f in db/seed/demo/attachments/*; do
  h=$(sha256sum "$f" | cut -d' ' -f1)
  mkdir -p "$TASKDESK_ATTACH_DIR/${h:0:2}" && cp "$f" "$TASKDESK_ATTACH_DIR/${h:0:2}/$h"
done
uv run uvicorn taskdesk.app:app --host 127.0.0.1 --port 8790
```

The database holds only the attachment rows. The loop above puts the three files where the app looks for them
(`<first two characters of the sha256>/<sha256>`). Without it the task panel says the files are missing.

Take the pictures right after loading: the Graph views call the flow collector stale 5 minutes after the load.

## Anchors

Fixed ids, for the screenshot script:

```
anchor: task = 102
anchor: question task = 105
anchor: project = orchard-app
anchor: job = 100
anchor: attachment = 500
```

| Anchor | What it shows |
| --- | --- |
| `task` | "Add offline sync to the Orchard app", running: a dependency chain, two blocked rows, a parent epic, history, comments (one taken in), two attachments, a scheduled job |
| `question task` | "Choose how long queued changes are kept": an open agent question |
| `project` | Orchard app: phases, open tasks, open and ingested notes |
| `job` | "Nightly task digest": prompt and linked tasks |
| `attachment` | "Offline sync plan" (markdown, for review) |

## What is in it

| File | Content |
| --- | --- |
| `100_guard_and_projects.sql` | four more projects (7 in all), repos, sponsors, the hosts the agents run on |
| `200_tasks.sql` | 133 rows: 92 done, 6 running, 13 queued, 12 on hold (by hand, on dependencies, scheduled), 3 failed, 3 blocked, 4 cancelled; 2 epics; due dates, one overdue; 50 run records |
| `300_notes_attachments.sql` | task comments, project notes, one open and one answered agent question, the attachments |
| `400_flow.sql` | 8 days of flow events and the collector's heartbeat (Graph) |
| `500_schedules.sql` | 14 jobs on the demo agents and host, one failing, one host that did not answer |
| `600_finance.sql` | the ledger: subscriptions, a domain, electricity, hardware, one revenue line |
| `700_live.sql` | the last hour (Live flow): two tasks finished, one back for review, with their run records |
| `800_pages.sql` | what `docs/PAGES.md` needs on top (24 rows): owner items that hold up work and ones not yet due to start, starts and due dates in the next 14 days, quiet and review cards on every host, three leases, one broken rule, the pinned wiki pages |
| `840_services.sql` | five services on the demo hosts and what they depend on (`host_impact`); no screen reads them yet |
| `850_entity_pages.sql` | three wiki pages and what they are about (`entity_pages`, `entity_page_links`); no screen reads them yet |
| `wiki/` | the wiki's pages. `tests/e2e/preview.py` makes a git repository of them with five commits |

Run records and the agents' hosts are filled although no screen reads them yet.

## Time

Every time is relative to the moment of loading, so the screens look current. Days and hours of day are Eastern time,
like the Calendar. The app formats a few times in the time zone of the server (task history) or of the database session
(the hand-off list of `/graph/now`), so set both `TZ` and `PGTZ` as above.

One exception: the five "before" rows of the project `books` are never dated after 2026-12-13, so their age grows as
time passes. They fed a before-and-after comparison that no page shows any more (task 2797).

On the first days of a month the current month's figures and the month view are thin.

## What SQL cannot give

The quota readings and power use come from Prometheus. Without it, these say that there is no reading, and no data is
faked for them: the quota suggestions of Finance Planned (it says "not enough readings to tell"), Finance Usage, and the quota resets on the Calendar. `tests/e2e/preview.py` answers for Prometheus with
invented readings. The Wiki page needs a folder of notes (`TASKDESK_WIKI_DIR`), for example a copy of `wiki/`.
