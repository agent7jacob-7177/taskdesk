"""Review attachments (task 991, docs/ATTACHMENTS_PLAN.md): allowlist, signatures, size caps, the
content-addressed store and the agent tokens. Pure functions plus file helpers; no web or database code.
The hosts that may hold an upload token are the entity registry's agents with ``uploads`` (Registry.upload_hosts),
passed in as ``hosts``.

No path on disk is ever built from a name or an id: only from a sha256 that matches SHA_RE (path_for).
"""
import hashlib
import hmac
import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

MB = 1024 * 1024
TASK_CAP = 500 * MB
STORE_QUOTA = 20 * 1024 * MB
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
TOKEN_FILE = "agent_tokens.json"  # noqa: S105 (a file name)
HEAD = 32  # bytes kept for the signature check

# Refused outright, whatever the content (plan section 3).
REFUSED_EXTENSIONS = frozenset(
    ".html .htm .xhtml .js .mjs .svg .xml .exe .dll .msi .sh .bat .cmd .ps1 .py .jar .apk .aab .ipa .dmg .pkg "
    ".app .so .dylib".split())


class Refused(Exception):
    """An upload that cannot be accepted: *status* is the HTTP status (413 too big, 415 wrong type, 400 other)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _riff(kind: bytes):
    return lambda b: b[:4] == b"RIFF" and b[8:12] == kind


def _ftyp(b: bytes) -> bool:
    return b[4:8] == b"ftyp"


def _mpeg_audio(b: bytes) -> bool:
    return b[:3] == b"ID3" or (len(b) > 1 and b[0] == 0xFF and b[1] & 0xE0 == 0xE0)


@dataclass(frozen=True)
class Kind:
    media_type: str
    group: str        # text | image | audio | video | pdf
    cap: int
    signature: object  # callable(head bytes) -> bool; None for text (decoded instead)

    @property
    def inline(self) -> bool:
        return self.group in ("image", "audio", "video", "pdf")


def _kinds() -> dict[str, Kind]:
    out: dict[str, Kind] = {}

    def add(exts: str, media_type: str, group: str, cap: int, signature) -> None:
        for ext in exts.split():
            out["." + ext] = Kind(media_type, group, cap, signature)

    add("png", "image/png", "image", 15 * MB, lambda b: b[:8] == b"\x89PNG\r\n\x1a\n")
    add("jpg jpeg", "image/jpeg", "image", 15 * MB, lambda b: b[:3] == b"\xff\xd8\xff")
    add("gif", "image/gif", "image", 15 * MB, lambda b: b[:6] in (b"GIF87a", b"GIF89a"))
    add("webp", "image/webp", "image", 15 * MB, _riff(b"WEBP"))
    add("mp4 m4v", "video/mp4", "video", 200 * MB, _ftyp)
    add("mov", "video/quicktime", "video", 200 * MB, _ftyp)
    add("webm", "video/webm", "video", 200 * MB, lambda b: b[:4] == b"\x1a\x45\xdf\xa3")
    add("mp3", "audio/mpeg", "audio", 50 * MB, _mpeg_audio)
    add("m4a", "audio/mp4", "audio", 50 * MB, _ftyp)
    add("aac", "audio/aac", "audio", 50 * MB, lambda b: len(b) > 1 and b[0] == 0xFF and b[1] & 0xF0 == 0xF0)
    add("ogg oga", "audio/ogg", "audio", 50 * MB, lambda b: b[:4] == b"OggS")
    add("wav", "audio/wav", "audio", 50 * MB, _riff(b"WAVE"))
    add("pdf", "application/pdf", "pdf", 200 * MB, lambda b: b[:5] == b"%PDF-")
    add("md", "text/markdown; charset=utf-8", "text", 2 * MB, None)
    add("txt log", "text/plain; charset=utf-8", "text", 2 * MB, None)
    add("csv", "text/csv; charset=utf-8", "text", 2 * MB, None)
    add("json", "application/json", "text", 2 * MB, None)
    add("yaml yml", "application/yaml; charset=utf-8", "text", 2 * MB, None)
    return out


ALLOWED = _kinds()


def extension(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def kind_of(name: str) -> Kind | None:
    """The allowlist entry for a file name (by extension), or None."""
    return ALLOWED.get(extension(name))


def clean_name(raw: str) -> str:
    """Display name from a client-supplied file name: last path part, no control characters. 400 when empty."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable()).strip()
    if name in ("", ".", "..") or len(name) > 255:
        raise Refused(400, "the file name is empty or longer than 255 characters")
    return name


def forbidden_signature(head: bytes) -> str | None:
    """Name of an executable or archive format the first bytes show, whatever the extension says."""
    if head[:4] == b"\x7fELF":
        return "ELF executable"
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
                    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
        return "Mach-O executable"
    if head[:2] == b"MZ":
        return "Windows (PE) executable"
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "ZIP archive"
    return None


def start_check(name: str) -> Kind:
    """Before any byte is stored: the extension must be allowed. 415 otherwise."""
    ext = extension(name)
    if ext in REFUSED_EXTENSIONS:
        raise Refused(415, f"{ext} files are not accepted")
    kind = ALLOWED.get(ext)
    if kind is None:
        raise Refused(415, f"{ext or 'a file without an extension'} is not an accepted type")
    return kind


def check_head(kind: Kind, head: bytes) -> None:
    """The first bytes must match the type. 415 otherwise."""
    bad = forbidden_signature(head)
    if bad:
        raise Refused(415, f"the content is a {bad}")
    if kind.signature is not None and not kind.signature(head):
        raise Refused(415, "the content does not match the file extension")


def check_text(path: Path) -> None:
    """Text types: valid UTF-8 and no NUL (the file is at most 2 MB)."""
    data = path.read_bytes()
    if b"\x00" in data:
        raise Refused(415, "text files must not contain NUL bytes")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(415, "text files must be UTF-8") from None


# -- the store ---------------------------------------------------------------------------------------

def ensure_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    return root


def path_for(root: Path, sha: str, must_exist: bool = True) -> Path | None:
    """Disk path of the file with this sha256, or None for a bad sha, a missing file or an escape.

    Same idea as wiki.resolve: resolve, then relative_to the resolved root.
    """
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        return None
    try:
        base = root.resolve(strict=True)
        real = (base / sha[:2] / sha).resolve(strict=must_exist)
        real.relative_to(base)
    except (OSError, ValueError, RuntimeError):
        return None
    return real


class Incoming:
    """One file being received: streams to a temp file in the store directory and stops at *limit* bytes."""

    def __init__(self, root: Path, name: str, kind: Kind, limit: int, limit_reason: str):
        self.root, self.name, self.kind = ensure_dir(root), name, kind
        self.limit, self.limit_reason = min(limit, kind.cap), limit_reason
        if kind.cap <= limit:
            self.limit_reason = f"a {kind.group} file may be at most {kind.cap // MB} MB"
        self.size = 0
        self.head = b""
        self.checked = False
        self.hash = hashlib.sha256()
        self.tmp = self.root / f".tmp-{secrets.token_hex(8)}"
        fd = os.open(self.tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self.fh = os.fdopen(fd, "wb")

    def write(self, data: bytes) -> None:
        self.size += len(data)
        if self.size > self.limit:
            raise Refused(413, f"too large: {self.limit_reason}")
        if len(self.head) < HEAD:
            self.head += data[:HEAD - len(self.head)]
        if not self.checked and len(self.head) >= HEAD:
            check_head(self.kind, self.head)
            self.checked = True
        self.hash.update(data)
        self.fh.write(data)

    def finish(self) -> tuple[str, int, bool]:
        """Check, then move into place. Returns (sha256, size, newly stored)."""
        self.fh.close()
        if self.size == 0:
            raise Refused(400, "the file is empty")
        if not self.checked:
            check_head(self.kind, self.head)
        if self.kind.group == "text":
            check_text(self.tmp)
        sha = self.hash.hexdigest()
        dest = self.root.resolve(strict=True) / sha[:2] / sha
        if dest.exists():
            self.tmp.unlink(missing_ok=True)
            os.utime(dest)  # the weekly prune keeps files touched in the last hour: a reused file is not mid-delete
            return sha, self.size, False
        dest.parent.mkdir(exist_ok=True, mode=0o700)
        os.chmod(self.tmp, 0o600)
        os.replace(self.tmp, dest)
        return sha, self.size, True

    def abort(self) -> None:
        try:
            self.fh.close()
        finally:
            self.tmp.unlink(missing_ok=True)


# -- agent tokens ------------------------------------------------------------------------------------

def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load_tokens(config_dir: Path) -> dict[str, str]:
    try:
        data = json.loads((config_dir / TOKEN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {h: d for h, d in data.items() if isinstance(d, str)}


def create_token(config_dir: Path, host: str, hosts: tuple[str, ...]) -> str:
    """New random token for *host*, one of *hosts*; only its hash is stored (replacing any earlier token of that
    host)."""
    if host not in hosts:
        raise ValueError(f"unknown host {host!r}; use one of {', '.join(hosts) or '(none: no upload hosts)'}")
    config_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(config_dir, 0o700)
    tokens = _load_tokens(config_dir)
    token = secrets.token_urlsafe(32)
    tokens[host] = _digest(token)
    path = config_dir / TOKEN_FILE
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=2, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return token


def host_for_token(config_dir: Path, token: str | None, hosts: tuple[str, ...]) -> str | None:
    """The host a bearer token belongs to, or None (also when the host is not one of *hosts* any more). Compares
    every stored hash in constant time."""
    if not token:
        return None
    given = _digest(token)
    found = None
    for host, digest in _load_tokens(config_dir).items():
        if hmac.compare_digest(given, digest) and host in hosts:
            found = host
    return found
