"""Weekly attachment prune (task 997, docs/ATTACHMENTS_PLAN.md section 2, "Retention and failover").

    uv run python scripts/attach_prune.py [--dry-run]

1. Calls task_attach_prune('taskdesk-prune', 180): file attachments of tasks closed more than 180 days ago get
   removed_at set (rows stay). With --dry-run the call runs in a transaction that is rolled back.
2. Deletes store files that no live row (removed_at IS NULL, any task) refers to. Only regular files named
   <2 hex>/<64 hex> whose prefix matches, never following symlinks, and not files modified in the last hour
   (an upload may be mid-way; a re-upload of stored bytes refreshes the mtime).
3. Deletes .tmp-* files in the store root older than 24 hours.
4. Prints exactly one line, "attach-prune: store <used> of 20 GB (<pct>%), <n> files, <n> rows pruned,
   <n> files deleted (<size>), <n> temp files deleted" (the weekly log review reads it from the journal).
Problems with single files go to stderr and give exit status 1 after the summary line.
"""
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ACTOR = "taskdesk-prune"
DAYS = 180
FRESH_S = 3600
TEMP_S = 24 * 3600
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
PREFIX_RE = re.compile(r"^[0-9a-f]{2}$")
GB = 1024 ** 3


def human(n: float) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


@dataclass
class Result:
    used: int = 0
    files: int = 0
    rows_pruned: int = 0
    deleted: int = 0
    deleted_bytes: int = 0
    temp_deleted: int = 0
    dry_run: bool = False
    problems: list[str] = field(default_factory=list)

    def line(self, quota: int) -> str:
        pct = round(self.used * 100 / quota) if quota else 0
        text = (f"attach-prune: store {human(self.used)} of {quota / GB:g} GB ({pct}%), {self.files} files, "
                f"{self.rows_pruned} rows pruned, {self.deleted} files deleted ({human(self.deleted_bytes)}), "
                f"{self.temp_deleted} temp files deleted")
        return text + (" [dry run: nothing changed]" if self.dry_run else "")


def store_files(root: Path):
    """(path, stat) of every regular file named <2 hex>/<64 hex> with a matching prefix; symlinks are skipped."""
    for top in sorted(os.scandir(root), key=lambda e: e.name):
        if not PREFIX_RE.fullmatch(top.name) or top.is_symlink() or not top.is_dir(follow_symlinks=False):
            continue
        for entry in sorted(os.scandir(top.path), key=lambda e: e.name):
            if entry.name[:2] != top.name or not SHA_RE.fullmatch(entry.name):
                continue
            st = entry.stat(follow_symlinks=False)
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue
            yield Path(entry.path), entry.name, st


def sweep(root: Path, live: set[str], now: float, dry_run: bool, res: Result) -> None:
    for path, sha, st in store_files(root):
        if sha not in live and now - st.st_mtime >= FRESH_S:
            try:
                st = os.lstat(path)  # look again right before deleting: an upload may have touched it meanwhile
                if time.time() - st.st_mtime >= FRESH_S:
                    if not dry_run:
                        os.unlink(path)
                    res.deleted += 1
                    res.deleted_bytes += st.st_size
                    continue
            except OSError as exc:
                res.problems.append(f"{path.name[:12]}: {exc}")
        res.used += st.st_size
        res.files += 1
    for entry in os.scandir(root):
        if entry.name.startswith(".tmp-") and not entry.is_symlink() and entry.is_file(follow_symlinks=False):
            try:
                st = entry.stat(follow_symlinks=False)
                if now - st.st_mtime >= TEMP_S:
                    if not dry_run:
                        os.unlink(entry.path)
                    res.temp_deleted += 1
            except OSError as exc:
                res.problems.append(f"{entry.name}: {exc}")


def run(settings, dry_run: bool = False, now: float | None = None) -> Result:
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row

    from taskdesk.pg import inline_service

    now = time.time() if now is None else now
    res = Result(dry_run=dry_run)
    with psycopg.connect(inline_service(settings.dsn), row_factory=dict_row, connect_timeout=10) as conn:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(settings.schema)))
        res.rows_pruned = len(conn.execute("SELECT * FROM task_attach_prune(%s, %s)", (ACTOR, DAYS)).fetchall())
        # Read after the prune, in the same transaction: a dry run sees the rows it would have removed as gone.
        live = {r["sha256"] for r in conn.execute(
            "SELECT DISTINCT sha256 FROM agent_task_attachments WHERE removed_at IS NULL AND sha256 IS NOT NULL")}
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    root = settings.attach_dir
    if root.is_dir():
        sweep(root, live, now, dry_run, res)
    return res


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if any(a not in ("--dry-run",) for a in argv):
        print("usage: attach_prune.py [--dry-run]", file=sys.stderr)
        return 2
    # Make the repo root importable: this script lives in scripts/, the package in taskdesk/.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from taskdesk.attachments import STORE_QUOTA
    from taskdesk.config import get_settings

    res = run(get_settings(), dry_run="--dry-run" in argv)
    print(res.line(STORE_QUOTA))
    for problem in res.problems:
        print(f"attach-prune: problem: {problem}", file=sys.stderr)
    return 1 if res.problems else 0


if __name__ == "__main__":
    sys.exit(main())
