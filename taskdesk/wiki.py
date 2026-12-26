"""Read-only access to the agent-notes clone (task 841): safe path resolution, page rendering, listings
and the file-scan search. Nothing here writes, pulls or runs git in the wiki directory.

Every path goes through ``resolve``: it refuses dot components (``.``, ``..``, ``.git``, dotfiles), NUL and
anything, symlinks included, that ends up outside the root.

markdown-it runs with html=False, so a page cannot inject HTML.
"""
import os
import posixpath
import re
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
_META_KEYS = ("Status", "Updated", "Keywords")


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
    """Take off a leading '# 📊 METADATA BLOCK' section (up to the first '---' line)."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip()), None)
    if start is None or not re.match(r"#\s*📊\s*METADATA BLOCK", lines[start].strip()):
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


def title_of(text: str, fallback: str) -> str:
    """First '# ' heading after the metadata block (code fences skipped), else *fallback*."""
    fence = None
    for line in split_metadata(text)[1].splitlines():
        mark = re.match(r"\s{0,3}(```|~~~)", line)
        if mark:
            fence = None if fence == mark.group(1) else fence or mark.group(1)
        elif fence is None and line.startswith("# "):
            title = re.sub(r"\s+#+\s*$", "", line[2:]).strip()
            title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).replace("`", "").replace("**", "")
            if title:
                return title
    return fallback


_META_RE = re.compile(
    r"^(?:Goal|Status|Priority|Associated Skill/Workflow|Keywords|Created|Updated):",
    re.IGNORECASE,
)
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$")


def plain(text: str) -> str:
    """A search snippet without metadata lines, table separators, heading/list/table/link/code/bold marks."""
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line == "---" or line.startswith("# 📊") or _META_RE.match(line) or _TABLE_SEP_RE.match(line):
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
        line = shown if needle in shown.casefold() else line  # the match may sit in a link target
        found.append({"path": rel, "title": title_of(text, posixpath.basename(rel)),
                      "snippet": snippet_parts(line, query), "href": wiki_url(rel)})
        if len(found) >= limit:
            break
    return found
