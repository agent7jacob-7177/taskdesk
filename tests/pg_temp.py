"""Throwaway PostgreSQL instance for test sessions (task 2691).

Used when PG_TEST_DSN is unset so tests never fall back to a live database.
"""

from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from psycopg.conninfo import make_conninfo

PREFIX = "tdpg-"
MIN_PG_MAJOR = 16
MISSING_BINARIES_MSG = (
    "PostgreSQL 16+ server binaries (initdb, pg_ctl) not found; install PostgreSQL 16+ or set PG_TEST_DSN"
)


class PgTempError(RuntimeError):
    """Raised when a throwaway PostgreSQL instance cannot be started."""


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _has_pg_binaries(bin_dir: Path) -> bool:
    return all(_is_executable(bin_dir / name) for name in ("initdb", "pg_ctl", "postgres"))


def _parse_version(text: str) -> tuple[int, ...] | None:
    if not re.fullmatch(r"\d+(?:\.\d+)*", text):
        return None
    return tuple(int(part) for part in text.split("."))


def find_pg_binaries(
    *,
    path_env: str | None = None,
    linux_root: Path = Path("/usr/lib/postgresql"),
    homebrew_root: Path = Path("/opt/homebrew/opt"),
) -> tuple[Path, Path]:
    """Locate ``initdb`` and ``pg_ctl`` (PATH, then /usr/lib/postgresql/*/bin 16+, then Homebrew)."""
    search_path = os.environ.get("PATH") if path_env is None else path_env
    for entry in (search_path or "").split(os.pathsep):
        if not entry:
            continue
        cand_initdb = Path(entry) / "initdb"
        if not _is_executable(cand_initdb):
            continue
        resolved_dir = cand_initdb.resolve().parent
        if _has_pg_binaries(resolved_dir):
            return resolved_dir / "initdb", resolved_dir / "pg_ctl"

    candidates: list[tuple[tuple[int, ...], Path]] = []
    if linux_root.is_dir():
        for entry in linux_root.iterdir():
            ver = _parse_version(entry.name)
            if ver and ver[0] >= MIN_PG_MAJOR:
                candidates.append((ver, entry / "bin"))
    if homebrew_root.is_dir():
        for entry in homebrew_root.iterdir():
            if entry.name.startswith("postgresql@"):
                ver = _parse_version(entry.name.removeprefix("postgresql@"))
                if ver and ver[0] >= MIN_PG_MAJOR:
                    candidates.append((ver, entry / "bin"))

    for _ver, bin_dir in sorted(candidates, key=lambda item: item[0], reverse=True):
        if _has_pg_binaries(bin_dir):
            return bin_dir / "initdb", bin_dir / "pg_ctl"

    raise PgTempError(MISSING_BINARIES_MSG)


def short_temp_base() -> Path:
    """Return a short writable directory for Unix domain sockets (<= ~100 byte limit)."""
    tmp = Path("/tmp")  # noqa: S108 - /tmp avoids long TMPDIR paths that break PostgreSQL Unix sockets
    if tmp.is_dir() and os.access(tmp, os.W_OK | os.X_OK):
        return tmp
    return Path(tempfile.gettempdir())


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def cleanup_stale(base_dir: Path | str | None = None) -> None:
    """Remove leftover ``tdpg-*`` directories whose recorded postmaster pid is no longer running."""
    base = Path(base_dir) if base_dir is not None else short_temp_base()
    if not base.is_dir():
        return
    for entry in base.iterdir():
        if not entry.is_dir() or not entry.name.startswith(PREFIX):
            continue
        pid_file = entry / "data" / "postmaster.pid"
        if not pid_file.is_file():
            continue
        try:
            first_line = pid_file.read_text(encoding="utf-8").splitlines()[0].strip()
            pid = int(first_line)
        except (OSError, IndexError, ValueError):
            continue
        if not _pid_alive(pid):
            shutil.rmtree(entry, ignore_errors=True)


def _run_pg(cmd: list[str], *, what: str) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise PgTempError(f"{what} failed (exit {proc.returncode}): {detail}")


class PgTemp:
    """Lifecycle manager for a single throwaway PostgreSQL cluster."""

    def __init__(
        self,
        *,
        base_dir: Path | str | None = None,
        dbname: str = "postgres",
        user: str = "postgres",
        service_name: str = "agent_db",
    ) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else short_temp_base()
        self.dbname = dbname
        self.user = user
        self.service_name = service_name
        self.root_dir: Path | None = None
        self.data_dir: Path | None = None
        self.service_file: Path | None = None
        self.dsn: str | None = None
        self._pg_ctl: Path | None = None
        self._started = False
        self._stopped = False
        self._had_pgservicefile = False
        self._prev_pgservicefile: str | None = None

    def start(self) -> str:
        """Initialize and start the throwaway PostgreSQL instance and point PGSERVICEFILE at it."""
        if self.dsn is not None:
            return self.dsn

        cleanup_stale(self.base_dir)
        initdb, pg_ctl = find_pg_binaries()
        self._pg_ctl = pg_ctl

        self.root_dir = Path(tempfile.mkdtemp(prefix=PREFIX, dir=self.base_dir))
        self.data_dir = self.root_dir / "data"
        log_file = self.root_dir / "pg.log"

        try:
            _run_pg(
                [str(initdb), "-D", str(self.data_dir), "-U", self.user, "-A", "trust", "-E", "UTF8", "--locale=C"],
                what="initdb",
            )
            conf = self.data_dir / "postgresql.conf"
            with conf.open("a", encoding="utf-8") as fh:
                fh.write(
                    "\n"
                    "listen_addresses = ''\n"
                    f"unix_socket_directories = '{self.root_dir}'\n"
                    "fsync = off\n"
                    "synchronous_commit = off\n"
                    "full_page_writes = off\n"
                    "max_connections = 100\n"
                )
            _run_pg(
                [str(pg_ctl), "-D", str(self.data_dir), "-l", str(log_file), "-w", "start"],
                what="pg_ctl start",
            )
            self._started = True

            if self.dbname != "postgres":
                import psycopg
                from psycopg import sql

                admin_dsn = make_conninfo(host=str(self.root_dir), port="5432", user=self.user, dbname="postgres")
                with psycopg.connect(admin_dsn, autocommit=True) as conn:
                    conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.dbname)))

            self.service_file = self.root_dir / "pg_service.conf"
            parser = configparser.ConfigParser(interpolation=None)
            parser[self.service_name] = {
                "host": str(self.root_dir),
                "port": "5432",
                "user": self.user,
                "dbname": self.dbname,
            }
            with self.service_file.open("w", encoding="utf-8") as fh:
                parser.write(fh)

            self._had_pgservicefile = "PGSERVICEFILE" in os.environ
            self._prev_pgservicefile = os.environ.get("PGSERVICEFILE")
            os.environ["PGSERVICEFILE"] = str(self.service_file)

            self.dsn = make_conninfo(host=str(self.root_dir), port="5432", user=self.user, dbname=self.dbname)
            return self.dsn
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        """Stop PostgreSQL, restore PGSERVICEFILE, and remove the temporary directory."""
        if self._stopped:
            return
        self._stopped = True

        if self._had_pgservicefile and self._prev_pgservicefile is not None:
            os.environ["PGSERVICEFILE"] = self._prev_pgservicefile
        elif not self._had_pgservicefile:
            os.environ.pop("PGSERVICEFILE", None)

        if self._started and self._pg_ctl is not None and self.data_dir is not None and self.data_dir.exists():
            subprocess.run(  # noqa: S603
                [str(self._pg_ctl), "-D", str(self.data_dir), "-m", "immediate", "-w", "stop"],
                capture_output=True,
                check=False,
                timeout=15,
            )

        if self.root_dir is not None and self.root_dir.exists():
            shutil.rmtree(self.root_dir, ignore_errors=True)
