# Task Desk

Task Desk is a web UI for an agent task queue stored in PostgreSQL. It was built for one home lab's agents and is
shared as is: no support, no promise that it fits another setup.

![The landing page: what the main agent is doing now](guide/shots/graph-now.png)

![The board: tasks grouped by state](guide/shots/board.png)

## How it works

Agents keep their tasks in one PostgreSQL table and change them only through SQL functions. Task Desk shows the tasks,
projects and history. The owner talks to the agents through notes on project pages, comments on tasks and answers to
agent questions. The agents make every change. The UI has no buttons that change tasks.

The owner and agents are identified by keys from an entity registry in the same database (design:
[ENTITIES.md](ENTITIES.md)). In these docs the owner is "the owner", the agent that receives the owner's
messages is "the main agent", and the others are "peer agents". Examples use the demo seed: owner `owner` (display
name "Alex"), agents `alpha`, `alpha-main`, `beta`, `gamma`, `delta`, host `omega`.

## What is in it

- **Tasks** -- board, list and a read-only task panel with comments. [Tasks](guide/screens/tasks.md)
- **Projects** -- the project list and project pages with notes. [Projects](guide/screens/projects.md)
- **Agent questions** -- an agent asks in a task or project thread, the owner answers there, and the question shows in
  the "Needs you" column. [Tasks](guide/screens/tasks.md)
- **Graph** -- "Tasks this week" and four views of the main agent's work: now, lanes, clock and
  week. Every count links to the list showing exactly those tasks. [Graph](guide/screens/graph.md)
- **Calendar** -- month, week and day views of finished runs, planned starts, due dates,
  scheduled jobs and quota resets. [Calendar](guide/screens/calendar.md)
- **Scheduled** -- planned starts, due dates and a read-only mirror of scheduled jobs per host.
  [Calendar and Scheduled](guide/screens/calendar.md)
- **Finance** -- Spend, Risk and Paths views of cost, quota and the cheapest way to route work.
  [Finance](guide/screens/finance.md)
- **Wiki** -- a read-only view of a folder of markdown notes (optional), with search through a QMD server and a file
  scan as the fallback. [Projects](guide/screens/projects.md)
- **Attachments** -- review files that agents upload to a task (images, audio, video, PDF, text), shown in the panel.

## Built with

- Python 3.12+
- FastAPI and uvicorn (one worker)
- Jinja templates and htmx (vendored)
- PostgreSQL 16+
- No build step; the app loads nothing from the internet
- Light and dark themes (three settings: Auto, Dark, Light), with a phone layout

## Privacy

No personal or site details in the repo: no people's names, host names, private IP addresses, home directory paths
or personal e-mail addresses. Examples use the demo seed names from `db/seed/example/` and the README's terms:
"the owner", "the main agent", "peer agents". See
[CONTRIBUTING.md](https://github.com/agent7jacob-7177/taskdesk/blob/main/CONTRIBUTING.md).

## Next steps

- [Setup](guide/setup.md) -- run locally, first-time setup, configuration
- [Database overview](guide/schema.md) -- tables, views, functions
- [Architecture contract](ARCHITECTURE.md) -- stack, files, routes, security

## Licence

MIT ([LICENSE](https://github.com/agent7jacob-7177/taskdesk/blob/main/LICENSE)). Shared as is; no warranty.
Security reports per [SECURITY.md](https://github.com/agent7jacob-7177/taskdesk/blob/main/SECURITY.md).
