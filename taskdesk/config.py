"""Settings, read once from the environment. Owned by the skeleton task; add a field, do not rename one."""
import os
from dataclasses import dataclass, field
from pathlib import Path


def _list(name: str, default: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in os.environ.get(name, default).split(",") if x.strip())


def _hours(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value >= 0 else default


@dataclass(frozen=True)
class Settings:
    # libpq connection string. "service=NAME" is expanded by taskdesk.pg.inline_service.
    dsn: str = field(default_factory=lambda: os.environ.get("TASKDESK_DSN", "service=agent_db"))
    # Schema holding agent_tasks and the task_* functions (a throwaway schema in tests).
    schema: str = field(default_factory=lambda: os.environ.get("TASKDESK_SCHEMA", "public"))
    # Actor written to agent_task_events for every change made in the UI. Unset (None): the owner's key from the
    # entity registry, else "owner" (Database.actor, docs/ENTITIES.md f).
    actor: str | None = field(default_factory=lambda: os.environ.get("TASKDESK_ACTOR") or None)
    # Assignees with a dispatcher: a queued kind=task row for one of them starts running at once. Unset (None):
    # the registry's agents with dispatches (Database.dispatchers).
    dispatchers: tuple[str, ...] | None = field(
        default_factory=lambda: _list("TASKDESK_DISPATCHERS", "") or None)
    # Password hash, session secret and lockout state live here (mode 700).
    config_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("TASKDESK_CONFIG_DIR", "~/.config/taskdesk")).expanduser())
    grafana_url: str = field(
        default_factory=lambda: os.environ.get("TASKDESK_GRAFANA_URL", "http://localhost:3000/d/projects"))
    # Standby monitoring copy (task 565): the Grafana link points here while the primary does not answer.
    # Empty disables the fallback.
    grafana_fallback_url: str = field(
        default_factory=lambda: os.environ.get("TASKDESK_GRAFANA_FALLBACK_URL", ""))
    # Read-only folder of markdown notes shown under /wiki (task 841). Another timer may pull it; Task Desk never
    # writes there. No default (task 1682): unset, /wiki says so and wiki search and attachments stay quiet.
    wiki_dir: Path | None = field(
        default_factory=lambda: Path(os.environ["TASKDESK_WIKI_DIR"]).expanduser()
        if os.environ.get("TASKDESK_WIKI_DIR", "").strip() else None)
    # QMD MCP endpoint behind the wiki search; when it does not answer, the files are scanned instead.
    qmd_url: str = field(default_factory=lambda: os.environ.get("TASKDESK_QMD_URL", "http://127.0.0.1:8181/mcp"))
    # Task 960: the QMD server searches only the active layer by default (collection agent-notes); _Archive and
    # 00_Raw_Sources are its collection "archive", searched only when named. "Show all" names these.
    qmd_all_collections: tuple[str, ...] = field(default_factory=lambda: tuple(
        c.strip() for c in os.environ.get("TASKDESK_QMD_ALL_COLLECTIONS", "agent-notes,archive").split(",")
        if c.strip()))
    # Task 947: no password for the home network. When on, a request from a private or loopback address
    # gets a signed session automatically (CSRF still applies); any other address still sees the login.
    open_lan: bool = field(
        default_factory=lambda: os.environ.get("TASKDESK_OPEN_LAN", "0").strip().lower() in ("1", "true", "yes", "on"))
    # Task 1563: Prometheus HTTP API endpoint for quota reset data.
    prometheus_url: str = field(
        default_factory=lambda: os.environ.get(
            "TASKDESK_PROMETHEUS_URL", "http://localhost:9090"))
    # Task 3468: a second Prometheus with the same metrics, asked while the first does not answer. Empty: none.
    prometheus_fallback_url: str = field(
        default_factory=lambda: os.environ.get("TASKDESK_PROMETHEUS_FALLBACK_URL", ""))
    # Task 1016: an interactive task in progress with no activity for this many hours gets a "quiet" badge.
    quiet_hours: float = field(default_factory=lambda: _hours("TASKDESK_QUIET_HOURS", 2.0))
    # Task 991: uploaded review files, content-addressed (<sha[:2]>/<sha>), created mode 700.
    attach_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("TASKDESK_ATTACH_DIR", "~/.local/share/taskdesk-attachments")).expanduser())
    # Task 2910: the Google Flow credits row on Finance > Usage (needs an exporter; docs/USAGE.md).
    flow_credits: bool = field(
        default_factory=lambda: os.environ.get("TASKDESK_FLOW_CREDITS", "0").strip().lower()
        in ("1", "true", "yes", "on"))


def get_settings() -> Settings:
    return Settings()
