"""Read-only access to the agent-notes clone (task 841, updated task 2727): safe path resolution, page
rendering, listings, file-scan search and home-page summaries (git log / newest files, pins, folders).
Nothing here writes or pulls in the wiki directory; ``recent_changes`` runs ``git log`` with fixed arguments,
``--`` before paths, no shell and a 3 s timeout (cached 60 s per folder).

Every path goes through ``resolve``: it refuses dot components (``.``, ``..``, ``.git``, dotfiles), NUL and
anything, symlinks included, that ends up outside the root.

markdown-it runs with html=False, so a page cannot inject HTML.
"""
import os
import posixpath
import re
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.token import Token

from taskdesk.ui import RenderedMarkdown

MAX_PAGE_BYTES = 2 * 1024 * 1024
FILE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".svg": "image/svg+xml", ".pdf": "application/pdf",
}
# Left out of listings and search. "?all=1" brings back SHOWN_WITH_ALL; a direct URL works for all of them.
SHOWN_WITH_ALL = frozenset({"_Archive", "00_Raw_Sources"})
HIDDEN = SHOWN_WITH_ALL | {"scripts", "services", "skills", "tests", "draft_sql", "04_Templates"}
# Ids the app shell uses (htmx targets): a heading must not take them.
_SHELL_IDS = ("main", "panel", "dialog", "toasts")
_META_KEYS = ("Status", "Updated", "Keywords", "Project", "About")
# The first line of a page header, with or without the leading "#".
_HEADER_RE = re.compile(r"#?\s*📊\s*METADATA BLOCK")


def resolve(root: Path, rel: str) -> Path | None:
    """The real path of *rel* under *root*, or None when it is missing or not allowed."""
    if "\x00" in rel:
        return None
    parts = [p for p in rel.split("/") if p]
    if any(p.startswith(".") for p in parts):
        return None
    try:
        base = root.resolve(strict=True)
        real = base.joinpath(*parts).resolve(strict=True)
        inside = real.relative_to(base)
    except (OSError, ValueError, RuntimeError):
        return None
    # a symlink must not lead into .git or a dotfile either
    if any(p.startswith(".") for p in inside.parts):
        return None
    return real


def visible(rel: str, show_all: bool = False) -> bool:
    """Whether a path belongs in listings and search results."""
    hidden = HIDDEN - SHOWN_WITH_ALL if show_all else HIDDEN
    return not any(p.startswith(".") or p in hidden for p in rel.split("/") if p)


def read_text(path: Path) -> str | None:
    """The file's text, or None when it cannot be read or is over the size cap."""
    try:
        with path.open("rb") as f:
            data = f.read(MAX_PAGE_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_PAGE_BYTES:
        return None
    return data.decode("utf-8-sig", errors="replace")


def split_metadata(text: str) -> tuple[dict[str, str], str]:
    """Take off a leading '📊 METADATA BLOCK' section, '#' or not (up to the first '---' line)."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip()), None)
    if start is None or not _HEADER_RE.match(lines[start].strip()):
        return {}, text
    meta: dict[str, str] = {}
    for i in range(start + 1, len(lines)):
        if lines[i].rstrip() == "---":
            return meta, "\n".join(lines[i + 1:])
        key, sep, value = lines[i].strip().lstrip("-* ").partition(":")
        key = key.strip("* ")
        if sep and key in _META_KEYS and value.strip("* "):
            meta[key] = value.strip("* ")
    return {}, text  # no closing line: show the page as it is


def _clean_title(heading: str) -> str:
    """A heading's text without closing '#'s, link targets, code and bold marks."""
    title = re.sub(r"\s+#+\s*$", "", heading).strip()
    return re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).replace("`", "").replace("**", "")


def hit_title(found: str, text: str, name: str) -> str:
    """The title of a search hit: *found* (QMD's) when it is a real one, else the page's own. QMD takes the
    header line of a page not converted yet, or the file name of a page without a heading: neither is a title."""
    title = _clean_title(found)
    if not title or _HEADER_RE.match(title) or title in (name, posixpath.splitext(name)[0]):
        return title_of(text, name)
    return title


def title_of(text: str, fallback: str) -> str:
    """First '# ' heading after the metadata block (code fences skipped), else *fallback*."""
    fence = None
    for line in split_metadata(text)[1].splitlines():
        mark = re.match(r"\s{0,3}(```|~~~)", line)
        if mark:
            fence = None if fence == mark.group(1) else fence or mark.group(1)
        elif fence is None and line.startswith("# "):
            title = _clean_title(line[2:])
            if title:
                return title
    return fallback


_META_RE = re.compile(
    r"^(?:Goal|Status|Priority|Associated Skill/Workflow|Keywords|Created|Updated|Project|About):",
    re.IGNORECASE,
)
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$")


def plain(text: str) -> str:
    """A search snippet without metadata lines, table separators, heading/list/table/link/code/bold marks."""
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if (not line or line == "---" or line.startswith("# 📊") or _HEADER_RE.match(line)
                or _META_RE.match(line) or _TABLE_SEP_RE.match(line)):
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line)
        if "|" in line:
            line = " ".join(line.replace("|", " ").split())
        line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)?", r"\1", line)
        line = line.replace("`", "").replace("**", "")
        if line:
            lines.append(line)
    return " ".join(lines)


def _match_pattern(query: str) -> re.Pattern[str] | None:
    """Any searched word, at a word start. Words of one or two letters ("a", "is") count only when there is no
    longer one: they would mark the start of every other word."""
    words = sorted(set(query.split()), key=len, reverse=True)
    words = [w for w in words if len(w) > 2] or words
    if not words:
        return None
    return re.compile("|".join(r"(?<!\w)" + re.escape(w) for w in words), re.IGNORECASE)


def snippet_parts(text: str, query: str, max_len: int = 240) -> list[tuple[str, bool]]:
    """Build a snippet of at most max_len chars around the first match, cut at word ends, as (text, is_match) parts."""
    text = " ".join(text.split())
    if not text:
        return []
    pattern = _match_pattern(query)
    match = pattern.search(text) if pattern else None
    if match:
        budget = max_len - 2  # reserve space for leading/trailing "…"
        start = max(0, match.start() - 80)
        end = min(len(text), start + budget)
        if end == len(text) and end - start < budget:
            start = max(0, end - budget)
        if start > 0 and not text[start].isspace() and not text[start - 1].isspace():
            ws = text.find(" ", start, match.start())
            if ws != -1:
                start = ws + 1
        if end < len(text) and not text[end - 1].isspace() and not text[end].isspace():
            ws = text.rfind(" ", match.end(), end)
            if ws != -1:
                end = ws
        window = text[start:end].strip()
        if start > 0:
            window = "…" + window
        if end < len(text):
            window = window + "…"
    else:
        budget = max_len - 1
        end = min(len(text), budget)
        if end < len(text) and not text[end - 1].isspace() and not text[end].isspace():
            ws = text.rfind(" ", 0, end)
            if ws != -1:
                end = ws
        window = text[:end].strip() + ("…" if end < len(text) else "")

    if not pattern:
        return [(window, False)]
    parts: list[tuple[str, bool]] = []
    pos = 0
    for m in pattern.finditer(window):
        if m.start() > pos:
            parts.append((window[pos:m.start()], False))
        parts.append((m.group(0), True))
        pos = m.end()
    if pos < len(window):
        parts.append((window[pos:], False))
    return parts


# -- URLs --------------------------------------------------------------------------------------

def wiki_url(rel: str, show_all: bool = False) -> str:
    return "/wiki/" + quote(rel, safe="/") + ("?all=1" if show_all else "")


def crumbs(rel: str, show_all: bool = False) -> list[dict]:
    """Breadcrumb entries; the last one is the current page and has no link."""
    parts = [p for p in rel.split("/") if p]
    out = [{"name": "Wiki", "href": "/wiki?all=1" if show_all else "/wiki"}]
    out += [{"name": p, "href": wiki_url("/".join(parts[:i + 1]), show_all)} for i, p in enumerate(parts)]
    out[-1]["href"] = None
    return out


# -- rendering ---------------------------------------------------------------------------------

def _make_md() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": True, "typographer": False})
    md.enable(["table", "strikethrough", "linkify"])
    # Without this "README.md" or "git_sync.sh" in prose would become links to .md and .sh domains.
    md.linkify.set({"fuzzy_link": False, "fuzzy_email": False})

    def table_open(self, tokens, idx, options, env):
        return '<div class="wtable">' + self.renderToken(tokens, idx, options, env)

    def table_close(self, tokens, idx, options, env):
        return self.renderToken(tokens, idx, options, env) + "</div>"

    md.add_render_rule("table_open", table_open)
    md.add_render_rule("table_close", table_close)

    default_fence = md.renderer.fence

    def fence(self, tokens, idx, options, env):
        token = tokens[idx]
        if token.info.strip() == "mermaid":
            env["has_mermaid"] = True
            return f'<pre class="mermaid">{escapeHtml(token.content)}</pre>\n'
        return default_fence(tokens, idx, options, env)

    md.add_render_rule("fence", fence)
    return md


_md = _make_md()


def _rewrite(root: Path, folder: str, target: str, image: bool) -> str | None:
    """The URL for a link or image found in a page of *folder*; None when the app cannot show the target.
    External links and bare #anchors come back unchanged."""
    try:
        parts = urlsplit(target)
    except ValueError:
        return None
    if parts.scheme or parts.netloc or not parts.path:
        return target
    path = unquote(parts.path)
    rel = posixpath.normpath(path.lstrip("/") if path.startswith("/") else posixpath.join(folder, path))
    if rel == ".":
        rel = ""
    if rel == ".." or rel.startswith("../"):
        return None
    suffix = posixpath.splitext(rel)[1].lower()
    anchor = "#" + parts.fragment if parts.fragment else ""
    if suffix in FILE_TYPES:
        return "/wiki-file/" + quote(rel, safe="/") + anchor
    if image:
        return None
    real = resolve(root, rel)
    if suffix == ".md" or (real is not None and real.is_dir()):
        return wiki_url(rel) + anchor
    return None


def _link_images(root: Path, folder: str, children: list[Token]) -> list[Token]:
    """Point links and images at the wiki routes. A link the app cannot serve becomes plain text; an image
    from another site becomes a link, so reading a page loads nothing from the internet."""
    out: list[Token] = []
    dropped: list[bool] = []  # one entry per open link
    for token in children:
        if token.type == "link_open":
            url = _rewrite(root, folder, str(token.attrGet("href") or ""), image=False)
            dropped.append(url is None)
            if url is None:
                continue
            token.attrSet("href", url)
        elif token.type == "link_close":
            if dropped and dropped.pop():
                continue
        elif token.type == "image":
            src = str(token.attrGet("src") or "")
            url = _rewrite(root, folder, src, image=True)
            if url and url.startswith(("http://", "https://", "//")):
                label = Token("text", "", 0)
                label.content = token.content or url
                if dropped:  # already inside a link: only the text
                    out.append(label)
                else:
                    out += [Token("link_open", "a", 1, attrs={"href": url}), label, Token("link_close", "a", -1)]
                continue
            if url is None:
                label = Token("text", "", 0)
                label.content = token.content
                out.append(label)
                continue
            token.attrSet("src", url)
        out.append(token)
    return out


def _slug(text: str, seen: set[str]) -> str:
    """GitHub-style heading anchor, so the #links already written in the wiki work."""
    base = re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-") or "section"
    slug, n = base, 0
    while slug in seen:
        n += 1
        slug = f"{base}-{n}"
    seen.add(slug)
    return slug


def render(root: Path, rel: str, text: str) -> dict:
    """A page: {meta, title, html}. *rel* is the file's path under the root (for relative links)."""
    meta, body = split_metadata(text)
    folder = posixpath.dirname(rel)
    env: dict = {}
    tokens = _md.parse(body, env)
    seen = set(_SHELL_IDS)
    for i, token in enumerate(tokens):
        if token.type == "inline" and token.children:
            if i and tokens[i - 1].type == "heading_open":
                words = "".join(c.content for c in token.children if c.type in ("text", "code_inline", "image"))
                tokens[i - 1].attrSet("id", _slug(words, seen))
            token.children = _link_images(root, folder, token.children)
    return {
        "meta": meta,
        "title": title_of(text, posixpath.basename(rel)),
        "html": RenderedMarkdown(_md.renderer.render(tokens, _md.options, env)),
        "has_mermaid": bool(env.get("has_mermaid")),
    }


def _attachment_rewriter(task_attachments: dict[str, int]):
    """Rewrite inline links and images for attachment markdown.

    *task_attachments* maps a file name -> attachment id (for the same task).
    """
    def rewrite(children: list[Token]) -> list[Token]:
        out: list[Token] = []
        dropped: list[bool] = []
        for token in children:
            if token.type == "link_open":
                href = str(token.attrGet("href") or "")
                try:
                    parts = urlsplit(href)
                except ValueError:
                    dropped.append(True)
                    continue
                scheme = parts.scheme.lower()
                if scheme in ("javascript", "data") or href.lstrip().lower().startswith(("javascript:", "data:")):
                    dropped.append(True)
                    continue
                if scheme in ("http", "https"):
                    token.attrSet("target", "_blank")
                    token.attrSet("rel", "noopener noreferrer")
                elif not parts.scheme and not parts.netloc and parts.path:
                    base_name = posixpath.basename(unquote(parts.path))
                    aid = task_attachments.get(base_name)
                    if aid is not None:
                        token.attrSet("href", f"/attachment/{aid}/{quote(base_name, safe='')}")
                dropped.append(False)
            elif token.type == "link_close":
                if dropped and dropped.pop():
                    continue
            elif token.type == "image":
                src = str(token.attrGet("src") or "")
                try:
                    parts = urlsplit(src)
                except ValueError:
                    label = Token("text", "", 0)
                    label.content = token.content
                    out.append(label)
                    continue
                scheme = parts.scheme.lower()
                if scheme in ("http", "https") or src.startswith("//"):
                    label = Token("text", "", 0)
                    label.content = token.content or src
                    if dropped:
                        out.append(label)
                    else:
                        attrs: dict[str, str | int | float] = {
                            "href": src, "target": "_blank", "rel": "noopener noreferrer",
                        }
                        out += [
                            Token("link_open", "a", 1, attrs=attrs),
                            label,
                            Token("link_close", "a", -1),
                        ]
                    continue
                if not parts.scheme and not parts.netloc and parts.path:
                    base_name = posixpath.basename(unquote(parts.path))
                    aid = task_attachments.get(base_name)
                    if aid is not None:
                        token.attrSet("src", f"/attachment/{aid}/{quote(base_name, safe='')}")
                        out.append(token)
                        continue
                label = Token("text", "", 0)
                label.content = token.content
                out.append(label)
                continue
            out.append(token)
        return out

    return rewrite


def view_markdown(task_attachments: dict[str, int], text: str) -> str:
    """Render markdown for an attachment viewer using the wiki MarkdownIt setup.

    *task_attachments* maps file name -> attachment id for the same task.
    Returns the rendered HTML string.
    """
    env: dict = {}
    tokens = _md.parse(text, env)
    seen: set[str] = set(_SHELL_IDS)
    rewriter = _attachment_rewriter(task_attachments)
    for i, token in enumerate(tokens):
        if token.type == "inline" and token.children:
            if i and tokens[i - 1].type == "heading_open":
                words = "".join(c.content for c in token.children if c.type in ("text", "code_inline", "image"))
                tokens[i - 1].attrSet("id", _slug(words, seen))
            token.children = rewriter(token.children)
    return _md.renderer.render(tokens, _md.options, env)


# -- listings and scan -------------------------------------------------------------------------

def listing(root: Path, rel: str, show_all: bool = False) -> dict:
    """The .md pages (README.md excepted) and subfolders of a folder, hidden ones left out."""
    folder = resolve(root, rel)
    pages, folders = [], []
    try:
        names = sorted(os.listdir(folder), key=str.casefold) if folder else []
    except OSError:
        names = []
    for name in names:
        child = f"{rel}/{name}" if rel else name
        real = resolve(root, child)
        if real is None or not visible(name, show_all):
            continue
        if real.is_dir():
            folders.append({"name": name, "href": wiki_url(child, show_all)})
        elif name != "README.md" and name.lower().endswith(".md") and real.suffix.lower() == ".md":
            text = read_text(real)
            pages.append({"name": name, "title": title_of(text, name) if text else name,
                          "href": wiki_url(child)})
    return {"pages": pages, "folders": folders}


def _markdown_files(root: Path, show_all: bool):
    """(relative path, real path) of every visible .md file. Linked folders are not walked."""
    for current, dirs, files in os.walk(root):
        base = os.path.relpath(current, root)
        base = "" if base == "." else base.replace(os.sep, "/")
        dirs[:] = sorted((d for d in dirs if visible(d, show_all)), key=str.casefold)
        for name in sorted(files, key=str.casefold):
            if not name.lower().endswith(".md") or not visible(name, show_all):
                continue
            rel = f"{base}/{name}" if base else name
            real = resolve(root, rel)
            if real is not None and real.is_file() and real.suffix.lower() == ".md":
                yield rel, real


def scan(root: Path, query: str, show_all: bool = False, limit: int = 50) -> list[dict]:
    """Case-insensitive substring search: title and first matching line of each file that has one."""
    needle = query.casefold()
    found = []
    for rel, real in _markdown_files(root, show_all):
        text = read_text(real)
        if text is None:
            continue
        line = next((ln.strip() for ln in text.splitlines() if needle in ln.casefold()), None)
        if line is None:
            continue
        shown = plain(line)
        if not shown:  # a header line: take the snippet from the page itself
            line = plain(text)
        elif needle in shown.casefold():  # else the match sits in a link target: show the line as it is
            line = shown
        found.append({"path": rel, "title": title_of(text, posixpath.basename(rel)),
                      "snippet": snippet_parts(line, query), "href": wiki_url(rel)})
        if len(found) >= limit:
            break
    return found


# -- home page: recent changes, pinned pages, top folders (task 2727) -------------------------

CHANGES_TTL_S = 60.0
GIT_TIMEOUT_S = 3.0
GIT_LOG_LIMIT = 50
MAX_CHANGES = 7
MAX_CHANGE_PAGES = 4
FOLDER_DESC_MAX = 90
EXCLUDED_CHANGE_FILES = frozenset({"readme.md", "index.md", "log.md"})

_PREFIX_TASK_RE = re.compile(
    r"^\s*(?:\(\s*(?:tasks?|epics?)\b[^)]*\)\s*|tasks?\s+#?\d+(?:\s*,\s*#?\d+)*\s*:\s*"
    r"|epics?\s+#?\d+(?:\s*,\s*#?\d+)*\s*:\s*)",
    re.IGNORECASE,
)
_PAREN_NUM_RE = re.compile(
    r"\s*\(\s*(?:(?:tasks?|epics?)\b[^)]*|PR\s*#\d+|#\d+)\s*\)",
    re.IGNORECASE,
)
_TRAILING_PR_RE = re.compile(r"(?:\s*,)?\s*\bPR\s*#\d+\b\s*$", re.IGNORECASE)
_GOAL_LINE_RE = re.compile(r"^\s*(?:[-*>]\s+)?(?:\*\*)?Goal(?:\*\*)?\s*:\s*(.+)$", re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s{0,3}(```|~~~)")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")

_changes_lock = threading.Lock()
_changes_cache: dict[str, tuple[float, dict]] = {}


def clear_changes_cache() -> None:
    """Drop the cached recent-changes entries (used by tests)."""
    with _changes_lock:
        _changes_cache.clear()


def _inline_plain(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)?", r"\1", text)
    text = text.replace("`", "").replace("**", "").replace("__", "")
    return " ".join(text.split())


def _truncate_words(text: str, max_len: int = FOLDER_DESC_MAX) -> str:
    text = " ".join(text.split())
    if len(text) <= max_len:
        return text
    cut = text[: max_len - 1]
    if not text[max_len - 1].isspace():
        ws = cut.rfind(" ")
        if ws > 0:
            cut = cut[:ws]
    trimmed = cut.rstrip(" ,;:") or cut
    return trimmed + "…"


def folder_summary(text: str, max_len: int = FOLDER_DESC_MAX) -> str:
    """One-line description of a folder from its README: the Goal: line, else its first sentence (<= 90 chars)."""
    fence = None
    for line in text.splitlines():
        mark = _FENCE_RE.match(line)
        if mark:
            fence = None if fence == mark.group(1) else fence or mark.group(1)
            continue
        if fence is not None:
            continue
        match = _GOAL_LINE_RE.match(line)
        if match:
            val = _inline_plain(match.group(1).strip().strip("*"))
            if val:
                return _truncate_words(val, max_len)

    _, body = split_metadata(text)
    para_lines: list[str] = []
    fence = None
    for line in body.splitlines():
        mark = _FENCE_RE.match(line)
        if mark:
            if para_lines:
                break
            fence = None if fence == mark.group(1) else fence or mark.group(1)
            continue
        if fence is not None:
            continue
        stripped = line.strip()
        if not stripped:
            if para_lines:
                break
            continue
        if (stripped.startswith("#") or _HEADER_RE.match(stripped) or _HR_RE.match(stripped) or _META_RE.match(stripped)
                or stripped.startswith("|") or re.match(r"^(?:[-*+]|\d+[.)])\s+", stripped)):
            if para_lines:
                break
            continue
        para_lines.append(stripped)
    if not para_lines:
        return ""
    cleaned = _inline_plain(" ".join(para_lines))
    if not cleaned:
        return ""
    sentence = re.split(r"(?<=[.!?])\s+", cleaned, maxsplit=1)[0]
    return _truncate_words(sentence, max_len)


def top_folders(root: Path) -> list[dict]:
    """Visible top-level folders with their README title and one-line summary."""
    base = resolve(root, "")
    if base is None:
        return []
    try:
        names = sorted(os.listdir(base), key=str.casefold)
    except OSError:
        return []
    folders = []
    for name in names:
        if not visible(name, show_all=False):
            continue
        real = resolve(root, name)
        if real is None or not real.is_dir():
            continue
        readme = resolve(root, f"{name}/README.md")
        text = read_text(readme) if readme is not None and readme.is_file() else None
        title = title_of(text, name) if text is not None else name
        desc = folder_summary(text) if text is not None else ""
        folders.append({"name": title, "dir_name": name, "desc": desc, "href": wiki_url(name)})
    return folders


def pinned_pages(root: Path, raw_pins: str | None) -> list[dict]:
    """Resolve entity_settings wiki_pins ('path' or 'path | name' per line); missing or unsafe pages are left out."""
    if not raw_pins:
        return []
    pins = []
    seen: set[str] = set()
    for line in raw_pins.splitlines():
        if not line.strip():
            continue
        path_part, sep, label_part = line.partition("|")
        rel = "/".join(p for p in path_part.strip().split("/") if p)
        if not rel or rel in seen:
            continue
        real = resolve(root, rel)
        if real is None:
            continue
        custom = label_part.strip() if sep else ""
        if real.is_file() and rel.lower().endswith(".md") and real.suffix.lower() == ".md":
            text = read_text(real)
            if text is None:
                continue
            title = custom or title_of(text, posixpath.basename(rel))
        elif real.is_dir():
            readme = resolve(root, f"{rel}/README.md")
            text = read_text(readme) if readme is not None and readme.is_file() else None
            title = custom or (title_of(text, real.name) if text is not None else real.name)
        else:
            continue
        seen.add(rel)
        pins.append({"path": rel, "title": title, "href": wiki_url(rel)})
    return pins


def clean_commit_subject(raw: str) -> str:
    """First line of a commit message without task and pull-request numbers; keep original when nothing is left."""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return ""
    first = lines[0]
    cleaned = _PREFIX_TASK_RE.sub("", first)
    cleaned = _PAREN_NUM_RE.sub("", cleaned)
    cleaned = _TRAILING_PR_RE.sub("", cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return first
    return cleaned[0].upper() + cleaned[1:]


def _git_log_raw(root: Path) -> bytes | None:
    """Run git log with fixed arguments, -- before paths, no shell and a 3 s timeout."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    cmd = [
        "git", "-C", str(root), "log",
        "-n", str(GIT_LOG_LIMIT),
        "--relative", "--no-renames", "--name-only", "-z",
        "--format=%x00%H%x00%ct%x00%s",
        "--", ".",
    ]
    try:
        done = subprocess.run(  # noqa: S603
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def _parse_git_log(raw: bytes) -> list[dict]:
    """Parse NUL-delimited ``git log -z --name-only --format=%x00%H%x00%ct%x00%s`` output."""
    if not raw or not raw.startswith(b"\x00"):
        return []
    parts = raw.split(b"\x00")
    commits = []
    i = 0
    n = len(parts)
    while i < n:
        if parts[i] != b"":
            i += 1
            continue
        if i + 3 >= n:
            break
        ts_raw = parts[i + 2].decode("ascii", errors="replace")
        subj = parts[i + 3].decode("utf-8", errors="replace")
        i += 4
        paths: list[str] = []
        first_file = True
        while i < n and parts[i] != b"":
            p_bytes = parts[i]
            if first_file and p_bytes.startswith(b"\n"):
                p_bytes = p_bytes[1:]
            first_file = False
            path = p_bytes.decode("utf-8", errors="replace")
            if path:
                paths.append(path)
            i += 1
        try:
            ts = int(ts_raw)
        except ValueError:
            ts = 0
        commits.append({"ts": ts, "subject": subj, "paths": paths})
    return commits


def _is_change_page(rel: str) -> bool:
    return (rel.lower().endswith(".md")
            and posixpath.basename(rel).lower() not in EXCLUDED_CHANGE_FILES
            and visible(rel, show_all=False))


def _newest_files(root: Path, limit: int = MAX_CHANGES) -> list[dict]:
    """Newest visible .md files by modification time, leaving out README.md, index.md and log.md."""
    candidates: list[tuple[float, str, Path]] = []
    for rel, real in _markdown_files(root, show_all=False):
        if posixpath.basename(rel).lower() in EXCLUDED_CHANGE_FILES:
            continue
        try:
            mtime = real.stat().st_mtime
        except OSError:
            continue
        candidates.append((mtime, rel, real))
    candidates.sort(key=lambda item: (-item[0], item[1].casefold()))
    items = []
    for mtime, rel, real in candidates[:limit]:
        text = read_text(real)
        title = title_of(text, posixpath.basename(rel)) if text is not None else posixpath.basename(rel)
        items.append({"ts": int(mtime), "path": rel, "title": title, "href": wiki_url(rel)})
    return items


def _load_recent_changes(root: Path) -> dict:
    raw = _git_log_raw(root)
    if raw is None:
        return {"source": "files", "items": _newest_files(root)}
    items = []
    for commit in _parse_git_log(raw):
        pages = []
        seen_paths: set[str] = set()
        for rel in commit["paths"]:
            if rel in seen_paths or not _is_change_page(rel):
                continue
            real = resolve(root, rel)
            if real is None or not real.is_file() or real.suffix.lower() != ".md":
                continue
            seen_paths.add(rel)
            text = read_text(real)
            title = title_of(text, posixpath.basename(rel)) if text is not None else posixpath.basename(rel)
            pages.append({"path": rel, "title": title, "href": wiki_url(rel)})
        if not pages:
            continue
        more = max(0, len(pages) - MAX_CHANGE_PAGES)
        items.append({
            "ts": commit["ts"],
            "summary": clean_commit_subject(commit["subject"]) or "Updated wiki pages",
            "pages": pages[:MAX_CHANGE_PAGES],
            "more": more,
            "more_titles": [p["title"] for p in pages[MAX_CHANGE_PAGES:]],
        })
        if len(items) >= MAX_CHANGES:
            break
    return {"source": "git", "items": items}


def recent_changes(root: Path, *, ttl: float = CHANGES_TTL_S, clock=time.monotonic) -> dict:
    """Recent changes from git log (cached 60 s per folder), falling back to newest files by date."""
    try:
        key = str(root.resolve(strict=True))
    except OSError:
        return {"source": "files", "items": []}
    now = clock()
    with _changes_lock:
        hit = _changes_cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    data = _load_recent_changes(root)
    with _changes_lock:
        _changes_cache[key] = (clock(), data)
    return data


def format_when(ts: int, now: datetime) -> dict[str, str]:
    """Human timestamp in *now*'s time zone: '14:05', 'Yesterday 23:53', 'Dec 21, 14:30', or 'Nov 3, 2025'."""
    at = datetime.fromtimestamp(ts, tz=UTC).astimezone(now.tzinfo)
    today = now.date()
    if at.date() == today:
        short = f"{at:%H:%M}"
    elif at.date() == today - timedelta(days=1):
        short = f"Yesterday {at:%H:%M}"
    elif at.year == today.year:
        short = f"{at:%b} {at.day}, {at:%H:%M}"
    else:
        short = f"{at:%b} {at.day}, {at:%Y}"
    return {"short": short, "iso": at.isoformat(), "full": f"{at:%Y-%m-%d %H:%M}"}
