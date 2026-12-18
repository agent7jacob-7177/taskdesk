"""Attachments API and file route (task 991, docs/ATTACHMENTS_PLAN.md sections 2 and 3).

POST /api/tasks/{id}/attachments   agent upload, Bearer token only (cookies are ignored, no CSRF)
GET  /attachment/{id}              the stored file, behind the login
GET  /attachment/{id}/{name}       same; the name must equal the stored name, else redirect
"""
import html
import logging
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from python_multipart.exceptions import ParseError
from python_multipart.multipart import MultipartParser, parse_options_header

from taskdesk import attachments as store
from taskdesk import deps, wiki

log = logging.getLogger("taskdesk.attachments")
router = APIRouter()

MAX_FIELD = 4096  # title and review are short
MAX_PARTS = 8  # file, title, review and a little slack (review of task 991: bounds memory per request)
MAX_HEADER = 8192  # bytes of headers per part
CSP = ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox")
BIGINT = 2 ** 63 - 1
TRUE = ("1", "true", "yes", "on")
FALSE = ("0", "false", "no", "off")


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _bearer(request: Request) -> str | None:
    value = request.headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


class _Form:
    """Receives a multipart body part by part: the field ``file`` streams to the store, others stay in memory."""

    def __init__(self, root: Path, usage: dict):
        self.root, self.usage = root, usage
        self.fields: dict[str, bytes] = {}
        self.file: store.Incoming | None = None
        self.file_name: str | None = None
        self.file_done: tuple[str, int, bool] | None = None
        self.sent_files = 0
        self.parts = 0
        self._name = self._filename = None
        self._hfield = self._hvalue = b""
        self._headers: dict[bytes, bytes] = {}
        self._field = None
        self._current: store.Incoming | None = None

    # parser callbacks
    def on_part_begin(self):
        self.parts += 1
        if self.parts > MAX_PARTS:
            raise store.Refused(400, f"at most {MAX_PARTS} form parts")
        self._headers, self._hfield, self._hvalue = {}, b"", b""
        self._header_bytes = 0
        self._name = self._filename = None
        self._field = None

    def _count_header(self, n: int) -> None:
        self._header_bytes += n
        if self._header_bytes > MAX_HEADER:
            raise store.Refused(400, "form part headers are too long")

    def on_header_field(self, data, start, end):
        self._count_header(end - start)
        self._hfield += data[start:end]

    def on_header_value(self, data, start, end):
        self._count_header(end - start)
        self._hvalue += data[start:end]

    def on_header_end(self):
        self._headers[self._hfield.lower()] = self._hvalue
        self._hfield = self._hvalue = b""

    def on_headers_finished(self):
        _, params = parse_options_header(self._headers.get(b"content-disposition", b""))
        self._name = params.get(b"name", b"").decode("utf-8", "replace")
        raw = params.get(b"filename")
        if self._name != "file" or raw is None:
            self._field = bytearray()
            return
        self.sent_files += 1
        if self.sent_files > 1:
            raise store.Refused(400, "send exactly one file")
        name = store.clean_name(raw.decode("utf-8", "replace"))
        kind = store.start_check(name)
        task_left = store.TASK_CAP - self.usage["task_bytes"]
        quota_left = store.STORE_QUOTA - self.usage["store_bytes"]
        if task_left <= quota_left:
            limit, reason = task_left, f"the task already holds {self.usage['task_bytes'] // store.MB} MB of " \
                                       f"its {store.TASK_CAP // store.MB} MB"
        else:
            limit, reason = quota_left, "the attachment store is full (20 GB quota)"
        self.file_name = name
        self._current = self.file = store.Incoming(self.root, name, kind, max(limit, 0), reason)

    def on_part_data(self, data, start, end):
        if self._field is not None:
            self._field += data[start:end]
            if len(self._field) > MAX_FIELD:
                raise store.Refused(400, f"field {self._name!r} is too long")
        elif self._current is not None:
            self._current.write(data[start:end])

    def on_part_end(self):
        if self._field is not None:
            self.fields[self._name] = bytes(self._field)
        elif self._current is not None:
            self.file_done = self._current.finish()
            self._current = None


def _boolean(raw: bytes | None) -> bool:
    text = (raw or b"").decode("utf-8", "replace").strip().lower()
    if text in ("", *TRUE):
        return True
    if text in FALSE:
        return False
    raise store.Refused(400, "review must be true or false")


async def _receive(request: Request, form: _Form, boundary: bytes) -> None:
    parser = MultipartParser(boundary, {
        "on_part_begin": form.on_part_begin, "on_header_field": form.on_header_field,
        "on_header_value": form.on_header_value, "on_header_end": form.on_header_end,
        "on_headers_finished": form.on_headers_finished, "on_part_data": form.on_part_data,
        "on_part_end": form.on_part_end})
    async for chunk in request.stream():
        parser.write(chunk)
    parser.finalize()


@router.post("/api/tasks/{task_id}/attachments")
async def upload(request: Request, task_id: int = PathParam(ge=1, le=BIGINT)):
    settings = request.app.state.settings
    # No upload hosts in the registry (an empty registry): every token is refused.
    hosts = await run_in_threadpool(lambda: deps.get_registry(request).upload_hosts)
    host = store.host_for_token(settings.config_dir, _bearer(request), hosts)
    if host is None:
        return JSONResponse({"error": "a valid agent token is required"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
    db = deps.get_db(request)
    if not await run_in_threadpool(db.task_exists, task_id):
        return _error(404, "no such task")
    content_type, params = parse_options_header(request.headers.get("content-type", "").encode("latin-1"))
    boundary = params.get(b"boundary")
    if content_type != b"multipart/form-data" or not boundary:
        return _error(400, "send multipart/form-data with the fields file, title and review")
    usage = await run_in_threadpool(db.attachment_usage, task_id)
    form = _Form(settings.attach_dir, usage)
    try:
        try:
            await _receive(request, form, boundary)
            if form.file_done is None:
                raise store.Refused(400, "no file part named 'file'")
            review = _boolean(form.fields.get("review"))
            title = form.fields.get("title", b"").decode("utf-8", "replace").strip() or form.file_name
        except Exception:
            if form.file is not None and form.file_done is None:
                form.file.abort()
            raise
        sha, size, _new = form.file_done
        kind = store.kind_of(form.file_name)
        try:
            new_id = await run_in_threadpool(
                db.attach_file, host, task_id, title, form.file_name, kind.media_type, size, sha, review)
        except Exception:
            log.exception("task_attach failed for task %s", task_id)
            return _error(500, "the file was stored but the database refused the row")
    except store.Refused as exc:
        return _error(exc.status, exc.message)
    except ParseError:  # malformed multipart from the parser (module python_multipart since 0.0.13)
        return _error(400, "malformed multipart body")
    return JSONResponse({"id": new_id, "sha256": sha, "size": size, "name": form.file_name}, status_code=201)


def _canonical(attachment_id: int, name: str) -> str:
    return f"/attachment/{attachment_id}/{quote(name, safe='')}"


def _serve(request: Request, attachment_id: int, name: str | None):
    row = deps.get_db(request).attachment(attachment_id)
    if row is None or row["kind"] != "file" or row["removed_at"] is not None:
        raise HTTPException(status_code=404, detail="No such attachment")
    if name is not None and name != row["name"]:
        return RedirectResponse(_canonical(attachment_id, row["name"]), status_code=307)
    path = store.path_for(request.app.state.settings.attach_dir, row["sha256"])
    if path is None or not path.is_file():
        return PlainTextResponse("file not on this host", status_code=404)
    kind = store.kind_of(row["name"])  # the type comes from the allowlist, never from the upload
    if kind is None:
        media_type, inline = "application/octet-stream", False
    else:
        media_type, inline = kind.media_type, kind.inline
    if request.query_params.get("download") == "1":
        inline = False
    return FileResponse(
        path, media_type=media_type, filename=row["name"],
        content_disposition_type="inline" if inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600",
                 "Content-Security-Policy": CSP})


@router.api_route("/attachment/{attachment_id}", methods=["GET", "HEAD"])
def attachment(request: Request, attachment_id: int = PathParam(ge=1, le=BIGINT),
               _user: str = Depends(deps.require_login)):
    return _serve(request, attachment_id, None)


# -- viewer routes (task 993) --------------------------------------------------

MAX_TEXT_LINES = 2_000
MAX_VIEW_BYTES = 2 * 1024 * 1024


def _attachment_task_files(db, task_id: int) -> dict[str, int]:
    """Map file name -> attachment id for all live file attachments of a task."""
    rows = db.task_attachments(task_id)
    return {r["name"]: r["id"] for r in rows if r["kind"] == "file" and r["removed_at"] is None}


@router.get("/attachment/{attachment_id}/view")
def attachment_view(request: Request, attachment_id: int = PathParam(ge=1, le=BIGINT),
                    _user: str = Depends(deps.require_login)):
    db = deps.get_db(request)
    row = db.attachment(attachment_id)
    if row is None or row["kind"] != "file" or row["removed_at"] is not None:
        return PlainTextResponse("No such attachment", status_code=404)
    kind = store.kind_of(row["name"] or "")
    if kind is None or kind.group != "text":
        return PlainTextResponse("Not a viewer type", status_code=404)
    path = store.path_for(request.app.state.settings.attach_dir, row["sha256"])
    if path is None or not path.is_file():
        return PlainTextResponse("file not on this host", status_code=404)
    try:
        if path.stat().st_size > MAX_VIEW_BYTES:
            return PlainTextResponse("file too large", status_code=404)
        raw = path.read_bytes()
    except OSError:
        return PlainTextResponse("file not on this host", status_code=404)
    text = raw.decode("utf-8-sig", errors="replace")
    if store.extension(row["name"] or "") == ".md":
        task_files = _attachment_task_files(db, row["task_id"])
        rendered = wiki.view_markdown(task_files, text)
        return HTMLResponse(f'<div class="md">{rendered}</div>')
    lines = text.splitlines()
    total = len(lines)
    shown = lines[:MAX_TEXT_LINES]
    escaped = html.escape("\n".join(shown))
    extra = ""
    if total > MAX_TEXT_LINES:
        dl = f"/attachment/{attachment_id}?download=1"
        msg = f"Showing {MAX_TEXT_LINES:,} of {total:,} lines"
        extra = f'\n<p class="att-cut">{msg} — <a href="{dl}" download>Download the rest</a></p>'
    return HTMLResponse(f"<pre>{escaped}</pre>{extra}")


@router.api_route("/attachment/{attachment_id}/{name}", methods=["GET", "HEAD"])
def attachment_named(request: Request, name: str, attachment_id: int = PathParam(ge=1, le=BIGINT),
                     _user: str = Depends(deps.require_login)):
    return _serve(request, attachment_id, name)
