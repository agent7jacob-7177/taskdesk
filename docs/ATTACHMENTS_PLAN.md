# Plan: review attachments in Task Desk (task 524)

Status: historical plan. Built since; the as-built contract is ARCHITECTURE.md, "Attachments API".
Source: the owner's note N37 (2026-12-05):

> Add an option to add visual elements for items that I need to review. 1. markdown loader … 2. images or
> photos inline … 3. render videos inline … 4. audio … 5. file download options … Bring things online, or
> provide clickable links.

This plan follows [ARCHITECTURE.md](./ARCHITECTURE.md): server-rendered Jinja + htmx, nothing loaded from
the internet, no build step, the app's database role writes only through `SECURITY DEFINER` functions, and
The owner's only input is comments and notes (task 973). The wiki section (`taskdesk/wiki.py`, `/wiki-file/`)
already solves path safety and safe markdown rendering; attachments reuse both.

## 1. What an attachment is

One row per item on a task, of three kinds:

| Kind | Stored where | Example | How it shows |
|---|---|---|---|
| `file` | On the Task Desk host's disk (section 2) | a screenshot, a 20 s screen recording, a voice-over MP3, a draft `.md`, a CSV | Inline viewer by type (section 4) or download |
| `wiki` | Already in the wiki folder (`TASKDESK_WIKI_DIR`, optional) | `guides/Release_Process.md` | Link to `/wiki/<path>`; images through `/wiki-file/` inline |
| `url` | Nowhere (a link) | a GitHub PR, a Play Console page, a file in a public repo | Clickable link only (`http(s)` only, `rel="noopener noreferrer"`); never embedded, so no page loads anything from the internet |

Files in a repo are attached as `url` (GitHub blob link) or, when the owner should see them inline, copied as a
`file` by the agent. Task Desk never fetches remote content.

## 2. Storage

**Recommended (A): files on the Task Desk host, metadata in `agent_db`, uploaded through a small agent-only
API in Task Desk.**

- Directory: `~/.local/share/taskdesk-attachments/` on the Task Desk host, outside the app
  directory and the wiki clone, mode 700, owned by the service user. Setting `TASKDESK_ATTACH_DIR`.
- File name on disk: `<sha256[:2]>/<sha256>` (content-addressed, so the same file attached twice is stored once).
  The original name is only metadata. **No path on disk is ever built from user or agent input.**
- Upload: `POST /api/tasks/{id}/attachments` (multipart: `file`, `title`, `review`), authenticated with
  `Authorization: Bearer <token>`. One token per upload host (the registry's agents with `uploads`), stored
  **hashed** in `TASKDESK_CONFIG_DIR/agent_tokens.json` and created with `scripts/agent_token.py <host>`;
  the plain token sits only in `~/.config/agent-task/taskdesk-token` (mode 600) on that host. The route
  ignores cookies, so the open-LAN auto session (task 947) cannot be used to upload, and CSRF does not apply
  (no cookie auth). Plain HTTP on the home network, like the rest of Task Desk.
- The route streams to a temp file in the same directory, stops at the size limit, checks type (section 3),
  hashes, renames into place, then calls `task_attach(...)`.

Alternatives considered:

| Option | For | Against |
|---|---|---|
| B: `bytea` in `agent_db` | Works from every host with the existing CLI and DB login; no token | the database is small, is replicated to every cluster member and dumped nightly; a few videos would multiply all of that |
| C: links only (`wiki`/`url` kinds) | Nothing to store | Images and videos in a public repo would have to load from GitHub, which breaks the "nothing from the internet" rule, so no inline viewing |
| D: the main agent copies files over ssh | No new API | Only the main agent has ssh to the Task Desk host, so peer agents could not attach |

`wiki` and `url` kinds are part of option A as well; they cost nothing.

### Size limits

| Type | Per file |
|---|---|
| Markdown, text | 2 MB (same cap as wiki pages) |
| Images | 15 MB |
| Audio | 50 MB |
| Video, PDF, other downloads | 200 MB |
| Per task | 500 MB |
| Whole store | 20 GB soft quota: uploads refused above it; a weekly log review reads the usage line |

Agents trim or re-encode long recordings before attaching (`ffmpeg -crf 28 -vf scale=-2:720`, H.264/AAC MP4).

### Retention and failover
- Files of tasks that have been `done` or `cancelled` for 180 days are deleted by a weekly user timer on
  the Task Desk host (`taskdesk-attach-prune`); the row stays with `removed_at` set and the panel says "file removed".
- Attachments are review material, reproducible from repos and build output, so they are **not** in the
  nightly backup. A cold copy of Task Desk has no files and shows "file not on this host".

## 3. Security

- **Logged-in only.** Every attachment route depends on `deps.require_login` (open-LAN mode = home network
  only); the upload route needs an agent token instead.
- **No path traversal.** Files are fetched by attachment id: `GET /attachment/{id}` and
  `GET /attachment/{id}/{name}` (the name is cosmetic, for the browser's save dialog, and must equal the
  stored name or the route redirects). The disk path comes only from the stored `sha256` (validated
  `^[0-9a-f]{64}$`) under `TASKDESK_ATTACH_DIR`, then `resolve()` + `relative_to()` as in `wiki.resolve`.
  `wiki` kind paths go through the existing `wiki.resolve`.
- **Type allowlist, checked twice**: the extension must be in the table below **and** the first bytes must
  match that type's signature (PNG, JPEG, GIF, WebP, MP4/MOV `ftyp`, WebM/Matroska, MP3/ID3, Ogg, WAV/RIFF,
  M4A `ftyp`, PDF `%PDF-`; text types must decode as UTF-8 and contain no NUL). Anything else is refused at
  upload with `415`.
- **No executable content.** Refused outright: `.html .htm .xhtml .js .mjs .svg .xml .exe .dll .msi .sh .bat
  .cmd .ps1 .py .jar .apk .aab .ipa .dmg .pkg .app .so .dylib` and any file whose signature is ELF, Mach-O, PE
  or a ZIP (ZIP-based containers such as `.apk` and `.docx` can carry code; builds go through Play/TestFlight,
  not Task Desk). SVG stays excluded because it can carry script; agents attach a PNG instead.
- **Response headers on every file**: `X-Content-Type-Options: nosniff`, `Content-Type` from the allowlist
  (never from the upload), `Cache-Control: private, max-age=3600`,
  `Content-Security-Policy: default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox`,
  and `Content-Disposition: inline` only for images, audio, video and PDF; `attachment` for everything else
  (text and markdown are rendered by the app, not served raw inline).
- **Markdown** is rendered with markdown-it `html=False` (the wiki renderer with its link rewriting):
  relative image links resolve to other attachments of the same task by name; remote images become links;
  `javascript:`/`data:` links are dropped by `validateLink`.
- **App-wide CSP** (new, separate row): Task Desk sends no CSP today. Add
  `default-src 'self'; img-src 'self'; media-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`
  plus `style-src 'self' 'unsafe-inline'` (several templates set `style=` attributes, e.g. progress bars in
  `projects/page.html` and `components/macros.html`), as middleware. The theme script and htmx are already
  files and no template has an inline `<script>`, so scripts need no `unsafe-inline`.
- Upload titles and names are escaped by Jinja autoescape like every other text.

## 4. Rendering in the task panel

A new **Attachments** section in `task/_panel.html` between the fields and the Brief, loaded with
`hx-get="/task/{id}/attachments" hx-trigger="load"` (like Comments), newest first:

Every item also has a **Download** link (`/attachment/{id}?download=1`, always `Content-Disposition: attachment`), so any allowed type can be saved.

| Type (extension) | Viewer |
|---|---|
| Images `.png .jpg .jpeg .gif .webp` | Thumbnail grid (`<img loading="lazy">`, max 240 px high); click opens the full image in a lightbox overlay; "Download" link |
| Video `.mp4 .m4v .mov .webm` | `<video controls preload="metadata" playsinline>`; seeking works through HTTP range requests (Starlette `FileResponse` handles `Range`); `.mov` must be H.264 to play outside Safari, so agents prefer MP4 |
| Audio `.mp3 .m4a .aac .ogg .oga .wav` | `<audio controls preload="metadata">` |
| Markdown `.md` | Rendered inline in a collapsible block (`<details open>` for the first one), max 2 MB |
| Text `.txt .log .csv .json .yaml .yml` | Collapsible `<pre>` with the first 2,000 lines, then "Download the rest" |
| PDF `.pdf` | "Open" (new tab, browser's own viewer under the sandbox CSP) and "Download"; no embedded `<iframe>` |
| `wiki` | Page title with a link to `/wiki/<path>`; if the page is missing, plain text "not in the wiki clone" |
| `url` | Title with an external-link icon, opens in a new tab |
| File missing on disk | Title, "file not available", the row's `added_by` and time |

Each item shows title, type icon, size, who added it and when, and a **"for review"** marker while
`review` is true. Board and list cards get a paperclip with the count (`📎 3`), amber when any is for review.

**How the owner spots items waiting for him:** the agent that attaches review material creates (or already has)
an admin row assigned to the owner — those already sit in **Needs you**. The paperclip badge marks which of
them carry files. When the owner comments ("approved", "change X"), the normal ingest job clears the `review`
flag through `task_attach_reviewed()` and acts on the comment. No new buttons: the comments-only rule holds.

## 5. Data model (in `db/migrations/000_baseline.sql`, with its grants)

```sql
CREATE TABLE IF NOT EXISTS agent_task_attachments (
  id          bigserial PRIMARY KEY,
  task_id     bigint NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
  kind        text   NOT NULL CHECK (kind IN ('file','wiki','url')),
  title       text   NOT NULL CHECK (btrim(title) <> ''),
  name        text,                 -- original file name (display only)
  media_type  text,                 -- from the allowlist, file kind only
  size_bytes  bigint,
  sha256      text CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'),
  ref         text,                 -- wiki path or http(s) URL
  review      boolean NOT NULL DEFAULT true,
  added_by    text   NOT NULL,
  added_at    timestamptz NOT NULL DEFAULT now(),
  reviewed_at timestamptz,
  removed_at  timestamptz,
  CHECK ((kind = 'file') = (sha256 IS NOT NULL)),
  CHECK (kind = 'file' OR ref IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS agent_task_attachments_task ON agent_task_attachments (task_id) WHERE removed_at IS NULL;
```

Functions (same style as 008/014, each writes one `agent_task_events` row):
`task_attach(p_actor, p_task_id, p_kind, p_title, p_name, p_media_type, p_size, p_sha256, p_ref, p_review) -> bigint`
(event `attached`), `task_attach_remove(p_id, p_actor) -> text` (`attachment_removed`),
`task_attach_reviewed(p_id, p_actor) -> text` (`attachment_reviewed`). `taskdesk_app` gets `SELECT` on the
table and `EXECUTE` on `task_attach` only (the upload API); agents get all three. The `agent_task_dash` view
gains `attachments` and `attachments_review` counts.

## 6. agent-task CLI

```sh
agent-task attach 812 build/out/flow.mp4 --title "Onboarding flow"   # file, for review
agent-task attach 812 docs/report.md --no-review                                     # file, information only
agent-task attach 812 --wiki guides/Release_Process.md
agent-task attach 812 --url https://github.com/<owner>/<repo>/pull/30 --title "PR"
agent-task attachments 812          # list: id, kind, title, size, review, added_by
agent-task detach 57                # remove (file stays until the prune job if another row uses the hash)
```

`file` uploads go to `TASKDESK_URL` (the Task Desk base URL) with the host's token; `wiki`
and `url` call `task_attach` directly over the existing DB connection. The CLI checks size and extension
before uploading, so most refusals happen locally with a clear message.

## 7. Build rows (project `taskdesk`, phase `7 Attachments`, all held until the owner approves)

| # | Row | Size | Lane | Depends on |
|---|---|---|---|---|
| 1 | SQL 019: table, three functions, role grants, dash view counts, rollback; tests load it | S | Claude Code Sonnet | The owner's approval |
| 2 | Storage + upload API: `taskdesk/attachments.py` (allowlist, signatures, streaming size cap, content-addressed store), `views/attachments.py` `POST /api/tasks/{id}/attachments`, agent tokens (`scripts/agent_token.py`), `GET /attachment/{id}` with headers; tests for traversal, wrong type, oversize, bad token | M | Claude Code Sonnet, Opus review | 1 |
| 3 | Panel section + images: `/task/{id}/attachments` partial, thumbnail grid, lightbox, download fallback, missing-file state | S | Claude Code Sonnet | 2 |
| 4 | Markdown and text viewers (reuse the wiki renderer, same-task relative images) | S | local model, main-agent review | 3 |
| 5 | Video and audio players; range-request test; check on the owner's phone browser and the desktop | S | Claude Code Sonnet | 3 |
| 6 | CLI `attach / attachments / detach` + token file, deployed to every upload host | S | local model, main-agent review | 2 |
| 7 | Paperclip badge on board/list cards, ingest clears `review`, docs (ARCHITECTURE.md, the wiki's Task Desk page and the agent-task queue guide) | S | Claude Code Sonnet | 3, 6 |
| 8 | App-wide CSP middleware + weekly prune timer + store usage line in the log review | S | Claude Code Sonnet | 2 |
| 9 | Deploy and walk: attach each type from the main agent and a peer agent, view on phone and desktop, refusals checked | S | main agent | 4, 5, 7, 8 |

## 8. Decisions for the owner
1. Storage: **A** (files on the Task Desk host + agent upload API, recommended), B (in the database) or C (links only)?
2. Limits: 200 MB per file / 20 GB total and deletion 180 days after a task closes, or other numbers?
3. Is "admin row in Needs you + paperclip badge" enough to spot review items, or do you also want a
   "For review" filter tab on the list?
