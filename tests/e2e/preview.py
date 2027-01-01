#!/usr/bin/env python3
"""Task Desk on demo data, for looking at a change (task 2703; tests/e2e/README.md).

    uv run python tests/e2e/preview.py [--port 18790]

Starts a throwaway PostgreSQL (tests/conftest.py), loads the schema and db/seed/demo/, makes a wiki repository from
db/seed/demo/wiki/, starts a made-up Prometheus and the app on 127.0.0.1, prints the address and runs until Ctrl+C or
SIGTERM. Then everything it made is removed. It never uses a database that was already running.

The loading, the app's environment and the Prometheus server are scripts/site_shots.py's. The quota readings are this
file's own: one allowance window for every verdict of the Usage page (docs/PAGES.md).
"""
import argparse
import contextlib
import importlib.util
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
WIKI_SOURCE = ROOT / "db" / "seed" / "demo" / "wiki"
DEFAULT_PORT = 18790
DAY, HOUR = 86400, 3600
WEEK, FIVE_H = 7 * DAY, 5 * HOUR

_spec = importlib.util.spec_from_file_location("site_shots", ROOT / "scripts" / "site_shots.py")
shots = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shots)

# ------------------------------------------------------------------------------------------- the made-up readings
# (provider, window label): % used now, seconds to the reset, the window's length, % per day in the last 48 hours.
# The comment is the verdict docs/PAGES.md gives it.
CLAUDE_WINDOWS = {
    "7d": (40, 3.5 * DAY, WEEK, 10),                  # on pace (the main allowance)
    "5h": (12, FIVE_H - 20 * 60, FIVE_H, 0),          # just reset
}
AG_WINDOWS = {
    ("gemini", "weekly"): (62, 4 * DAY, WEEK, 14),      # runs out early, amber
    ("gemini", "five_hour"): (92, 2 * HOUR, FIVE_H, 0),  # runs out early, red
    ("claude_gpt", "weekly"): (55, 4 * DAY, WEEK, 3),   # slowing down
    ("claude_gpt", "five_hour"): (2, 3 * HOUR, FIVE_H, 0),  # under 5 %: only in the table
}
CHATGPT_WINDOWS = {
    "7d": (22, 5 * DAY, WEEK, 3),                      # on pace
    "5h": (35, 3 * HOUR, FIVE_H, 0),                   # on pace
}
API_CREDIT_LIMIT_USD, API_CREDIT_CYCLE_LEFT = 95, 20 * DAY  # nothing spent, closed for agents
# GitHub account: minutes used of 2,000 (they reset with the month), GB used of 0.50 (a level, no reset)
ACTIONS = {
    "example-org": (1200, 0.43),   # storage nearly full
    "example-user": (60, 0.20),    # minutes under 5 %, storage fine
}
MINUTES_QUOTA, GB_QUOTA = 2000, 0.5


def _month(now: float) -> tuple[float, float]:
    """Start and end of the month that holds *now*, in the demo's time zone."""
    here = datetime.fromtimestamp(now, ZoneInfo(shots.TZ_NAME))
    start = here.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
    return start.timestamp(), end.timestamp()


def used_at(t: float, now: float, used: float, resets_in: float, period: float, per_day: float) -> float:
    """% used of a window at time *t*. This period rises from 0 to the value 48 hours ago and from there at *per_day*
    to *used* now; a window shorter than that rises evenly. Earlier periods are saw teeth of about the same height."""
    start = now + resets_in - period
    if t < start:
        return round(min(100, used + 10) * ((t - start) % period) / period, 2)
    bend = max(start, now - 2 * DAY)
    at_bend = used - per_day * (now - bend) / DAY if bend > start else 0
    if t >= bend and now > bend:
        return round(at_bend + (used - at_bend) * (t - bend) / (now - bend), 2)
    return round(at_bend * (t - start) / (bend - start), 2) if bend > start else 0


def reset_at(t: float, now: float, resets_in: float, period: float) -> float:
    """The next reset as a reading at time *t* would say it."""
    reset = now + resets_in
    while reset - period > t:
        reset -= period
    return reset


def readings(name: str, t: float, now: float) -> list[tuple[dict, float]]:
    """Every series of the metric *name* as it was at time *t*."""
    claude = {"host": "omega"}
    month_start, month_end = _month(now)
    single = {"claude_max_scrape_ok": 1, "claude_max_scrape_timestamp_seconds": t,
              "antigravity_allowance_read_at_seconds": t, "antigravity_signed_in": 1,
              "github_actions_usage_last_success_timestamp_seconds": t,
              "chatgpt_read_at_seconds": t, "quota_planner_last_run_timestamp_seconds": t,
              "quota_planner_api_credit_used_usd": 0, "quota_planner_api_credit_limit_usd": API_CREDIT_LIMIT_USD,
              "quota_planner_api_credit_cycle_end_seconds": now + API_CREDIT_CYCLE_LEFT,
              "quota_planner_api_credit_closed": 1}
    if name in single:
        return [(claude, single[name])]
    if name == "chatgpt_used_percent":
        return [({**claude, "plan": "Plus", "window": w}, used_at(t, now, *spec))
                for w, spec in CHATGPT_WINDOWS.items()]
    if name == "chatgpt_resets_at_seconds":
        return [({**claude, "plan": "Plus", "window": w}, reset_at(t, now, spec[1], spec[2]))
                for w, spec in CHATGPT_WINDOWS.items()]
    if name == "claude_max_utilization_percent":
        return [({**claude, "window": w}, used_at(t, now, *spec)) for w, spec in CLAUDE_WINDOWS.items()]
    if name == "claude_max_resets_at_seconds":
        return [({**claude, "window": w}, reset_at(t, now, spec[1], spec[2])) for w, spec in CLAUDE_WINDOWS.items()]
    if name in ("antigravity_allowance_remaining_percent", "antigravity_allowance_resets_at_seconds"):
        left = name.endswith("percent")
        return [({"pool": pool, "window": window},
                 100 - used_at(t, now, *spec) if left else reset_at(t, now, spec[1], spec[2]))
                for (pool, window), spec in AG_WINDOWS.items()]
    per_day = {"antigravity_runs_today": 14, "antigravity_fallbacks_today": 2, "antigravity_tokens_today": 184000}
    if name in per_day:
        return [({"agent": "gamma", "kind": "task"}, per_day[name])]
    elapsed = max(0.0, min(1.0, (t - month_start) / max(now - month_start, 1)))  # of what is used by now
    by_account = {
        "github_actions_private_quota_minutes_used": {a: round(m * elapsed) for a, (m, _gb) in ACTIONS.items()},
        "github_actions_private_quota_minutes": {a: MINUTES_QUOTA for a in ACTIONS},
        "github_actions_private_storage_gb": {a: round(gb - 0.002 * (now - t) / DAY, 3)
                                              for a, (_m, gb) in ACTIONS.items()},
        "github_actions_private_storage_quota_gb": {a: GB_QUOTA for a in ACTIONS},
        "github_actions_month_hours_elapsed": {a: int((t - month_start) // HOUR) for a in ACTIONS},
        "github_actions_month_hours_total": {a: int((month_end - month_start) // HOUR) for a in ACTIONS},
        "github_actions_net_usd": {a: 0 for a in ACTIONS},
    }
    return [({"owner": owner}, value) for owner, value in by_account.get(name, {}).items()]


def select(query: str, t: float, now: float) -> list[tuple[dict, float]]:
    """The few forms of PromQL the app sends: a metric with labels, "100 - metric", "100 * metric / metric" and "max(metric)". As in
    Prometheus, the result of arithmetic has no metric name."""
    def unnamed(q):
        return [({k: v for k, v in labels.items() if k != "__name__"}, value) for labels, value in select(q, t, now)]

    if query.startswith("max("):
        values = [v for _labels, v in unnamed(query[4:-1])]
        return [({}, max(values))] if values else []
    if query.startswith("100 - "):
        return [(labels, 100 - v) for labels, v in unnamed(query[6:])]
    if query.startswith("100 * "):
        top, bottom = query[6:].split(" / ")
        by = {tuple(labels.items()): v for labels, v in unnamed(bottom)}
        return [(labels, 100 * v / by[tuple(labels.items())]) for labels, v in unnamed(top)]
    name = re.match(r"\w*", query).group()
    wanted = dict(re.findall(r'(\w+)="([^"]*)"', query))
    return [({"__name__": name, **labels}, value) for labels, value in readings(name, t, now)
            if all(labels.get(k, "") == v for k, v in wanted.items())]


def _is_quota(query: str) -> bool:
    return bool(re.search(r"\b(claude_max|antigravity|github_actions|chatgpt|quota_planner)_", query))


def series(query: str, now: float) -> list[tuple[dict, float]]:
    """Instant values; power and GPU readings are site_shots'."""
    return select(query, now, now) if _is_quota(query) else shots.stub_series(query, now)


def series_range(query: str, start: float, end: float, step: float, now: float) -> list[dict]:
    if not _is_quota(query):
        return shots.stub_range(query, start, end, step, now)
    found: dict[tuple, tuple[dict, list]] = {}
    t = start
    while t <= end:
        for labels, value in select(query, t, now):
            found.setdefault(tuple(labels.items()), (labels, []))[1].append([t, str(value)])
        t += step
    return [{"metric": labels, "values": values} for labels, values in found.values()]


# ----------------------------------------------------------------------------------------------------- the wiki
# (days ago, commit message, pages added, {page: line appended})
WIKI_COMMITS = (
    (12, "Start the wiki (task 101) (#1)",
     ("README.md", "orchard/README.md", "weather/README.md", "field-guide/README.md", "guides/README.md",
      "guides/backups.md", "guides/build-machine.md", "guides/domain.md", "field-guide/style-rules.md",
      "field-guide/species-list.md", "orchard/testing.md"), {}),
    (8, "Offline sync: how changes are stored and sent (task 101) (#4)", ("orchard/offline-sync.md",), {}),
    (5, "Weather station: the station, its sensors and frost warnings (#7)",
     ("weather/station.md", "weather/sensors.md", "weather/frost-warnings.md"), {}),
    (2, "Field guide: one more species (task 110)", (),
     {"field-guide/species-list.md": "5. Green lacewing, *Chrysoperla carnea*"}),
    (0.1, "Release plan for offline mode, and how long backups are kept (task 102) (#12)",
     ("orchard/release-plan.md",), {"guides/backups.md": "\nThe last 30 copies are kept."}),
)


def build_wiki(target: Path, now: float | None = None) -> None:
    """A git repository of db/seed/demo/wiki/ with the history of WIKI_COMMITS. Nothing of the caller's git setup
    reaches it: GIT_DIR and friends are dropped, and no user or system configuration is read."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="Alex",
               GIT_AUTHOR_EMAIL="alex@example.com", GIT_COMMITTER_NAME="Alex",
               GIT_COMMITTER_EMAIL="alex@example.com")
    now = now or time.time()

    def git(*args, **more):
        subprocess.run(["git", "-C", str(target), *args], env={**env, **more}, check=True,  # noqa: S603, S607
                       capture_output=True)

    target.mkdir(parents=True, exist_ok=True)
    git("init", "--quiet", "--initial-branch=main")
    for days_ago, message, pages, appended in WIKI_COMMITS:
        for name in pages:
            page = target / name
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_bytes((WIKI_SOURCE / name).read_bytes())
        for name, line in appended.items():
            with (target / name).open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        git("add", "--all")
        date = f"{int(now - days_ago * DAY)} +0000"
        git("commit", "--quiet", "-m", message, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)


# --------------------------------------------------------------------------------------------------------- run
def port_is_free(port: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # a port just closed is free again
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def _stop(signum, frame):
    for name in STOP_SIGNALS:  # a second Ctrl+C must not cut the cleanup short
        signal.signal(name, signal.SIG_IGN)
    raise KeyboardInterrupt


def serve(port: int) -> None:
    """Run the preview until it is interrupted."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    # conftest starts the throwaway PostgreSQL; PG_TEST_DSN would make it hand out a database that already runs
    os.environ.pop("PG_TEST_DSN", None)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    import conftest

    try:
        # held back while PostgreSQL starts: stopped half way, nothing would know it has to be removed
        signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
        dsn = conftest.get_dsn()
        for name in STOP_SIGNALS:  # in place of conftest's, which stops only PostgreSQL
            signal.signal(name, _stop)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
        with tempfile.TemporaryDirectory(prefix="taskdesk-preview-") as td:
            work = Path(td)
            shots.load(dsn, shots.clean_env(dict(os.environ)))
            shots.fill_attachments(work / "attachments")
            build_wiki(work / "wiki")
            with shots.prometheus_stub(series, series_range) as prometheus:
                env = shots.app_env(dict(os.environ), dsn=dsn, work=work, prometheus=prometheus)
                with shots.app_server(env, work / "app.log", port) as base, \
                        psycopg.connect(dsn, autocommit=True) as conn:
                    print(f"Task Desk preview on demo data: {base}/  (Ctrl+C stops it and removes {work} and "
                          f"{conninfo_to_dict(dsn)['host']})", flush=True)
                    while True:
                        # the Graph views call the flow collector stale after 5 minutes
                        conn.execute("UPDATE public.agent_heartbeats SET at = now()")
                        for _ in range(30):
                            time.sleep(2)
                            try:
                                shots.fetch(f"{base}/healthz")
                            except OSError as exc:
                                raise shots.ShotError(
                                    f"the app stopped answering:\n{(work / 'app.log').read_text()[-4000:]}") from exc
    finally:
        conftest.pytest_sessionfinish(None, 0)  # stops the PostgreSQL and removes its directory


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Task Desk on demo data, on 127.0.0.1, until Ctrl+C or SIGTERM.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args(argv)
    for name in STOP_SIGNALS:
        signal.signal(name, _stop)
    # checked first: with another server on the port, its answer would pass for ours
    if args.port == shots.LIVE_PORT or not port_is_free(args.port):
        print(f"preview: port {args.port} is taken or reserved for a live Task Desk; pick another --port",
              file=sys.stderr)
        return 1
    try:
        with contextlib.suppress(KeyboardInterrupt):
            serve(args.port)
    except shots.ShotError as exc:
        print(f"preview: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
