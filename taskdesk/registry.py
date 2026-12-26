"""The entity registry (docs/ENTITIES.md, sections b and f): people, agents, lanes and settings, read from the
``entity_*`` tables instead of constants in the code.

``load(conn)`` reads every table in one read-only transaction. ``RegistryCache`` keeps the result for 60 seconds:
a request after that reloads it (one reload at a time), a failed reload keeps the last good copy, and when the
first load fails the app runs with an empty registry (``EMPTY``) and a banner on every page.

The pure modules (flow, finance*, the calendar view) get the lane lists from a ``Registry`` as parameters; tests
build one by hand.
"""
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

TTL_S = 60.0
OWNER_STATE = "needs owner"  # agent_task_dash.state for a task waiting on the owner (031_entity_switch.sql)
NO_MAIN = "Main agent"  # Graph titles and notes when the registry has no main agent
NO_OWNER = "the owner"  # prose when the registry has no owner


def relabel(text: str, labels: dict[str, str]) -> str:
    """*text* with every key of *labels* that stands as a whole word replaced by its label: a worker is stored as
    free text that names its agent ("local Qwen on <key>"). A key inside a longer name (<key>-main) is left alone."""
    keys = sorted((k for k, label in labels.items() if k and label != k), key=len, reverse=True)
    if not keys:
        return text
    pattern = rf"(?<![\w-])(?:{'|'.join(map(re.escape, keys))})(?![\w-])"
    return re.sub(pattern, lambda m: labels[m[0]], text)


@dataclass(frozen=True)
class Person:
    key: str
    display: str
    role: str = "member"


@dataclass(frozen=True)
class Agent:
    key: str
    label: str
    kind: str = "agent"
    person_key: str | None = None
    host_key: str | None = None
    is_main: bool = False
    dispatches: bool = False
    peer: bool = False
    uploads: bool = False
    schedule_host: bool = False
    on_calendar: bool = False
    sort: int = 100
    colour_slot: int = 7


@dataclass(frozen=True)
class FlowLane:
    key: str
    dir: str  # 'in' | 'out'
    label: str
    style: str  # CSS class suffix: you, peer, cli, cc, qwen, sub, sched
    agent_key: str | None = None
    task_lane: bool = False
    owner_input: bool = False
    sort: int = 100


@dataclass(frozen=True)
class FinLane:
    key: str
    label: str
    short: str
    sort: int
    colour_slot: int
    pool: str | None = None
    quota_provider: str | None = None
    zero_cost: bool = False
    unmeasured: bool = False
    main_work: bool = False
    is_other: bool = False
    ladder_step: int | None = None
    default_sizes: tuple[str, ...] = ()
    text_words: tuple[str, ...] = ()


@dataclass(frozen=True)
class Worker:
    label: str
    chart_group: str
    fin_lane: str
    agent_key: str | None = None
    cli_accepts: bool = True


@dataclass(frozen=True)
class QuotaProvider:
    key: str
    match: str
    label: str
    sort: int = 100


@dataclass(frozen=True)
class Registry:
    people: tuple[Person, ...] = ()
    agents: tuple[Agent, ...] = ()
    flow_lanes: tuple[FlowLane, ...] = ()
    fin_lanes: tuple[FinLane, ...] = ()
    workers: tuple[Worker, ...] = ()
    quota_providers: tuple[QuotaProvider, ...] = ()
    settings: dict[str, str] = field(default_factory=dict)
    hosts: dict[str, str] = field(default_factory=dict)  # machine key -> its label (entity_hosts)

    # -- people --------------------------------------------------------------------------------
    @property
    def empty(self) -> bool:
        """Nothing loaded (a database without a seed, or the first load failed): the banner shows."""
        return not (self.people or self.agents or self.flow_lanes or self.fin_lanes)

    @property
    def owner(self) -> Person | None:
        return next((p for p in self.people if p.role == "owner"), None)

    @property
    def owner_key(self) -> str | None:
        owner = self.owner
        return owner.key if owner else None

    @property
    def owner_name(self) -> str:
        """The owner's display name for prose ("Alex decides the plan"), else "the owner"."""
        owner = self.owner
        return owner.display if owner else NO_OWNER

    @property
    def owner_states(self) -> tuple[str, ...]:
        """agent_task_dash.state values that mean "waiting on the owner": 'needs owner' (031) and, before 031,
        'needs <owner key>'. Both render as the same column."""
        key = self.owner_key
        return (OWNER_STATE,) if key is None or key == "owner" else (OWNER_STATE, f"needs {key}")

    def setting(self, key: str, default: str | None = None) -> str | None:
        return self.settings.get(key, default)

    @property
    def login_user(self) -> str | None:
        """The web login name: the setting login_user, else the owner's key."""
        return self.settings.get("login_user") or self.owner_key

    # -- agents --------------------------------------------------------------------------------
    @property
    def main(self) -> Agent | None:
        return next((a for a in self.agents if a.is_main), None)

    @property
    def main_name(self) -> str:
        """The main agent as titles and prose name it ("<name> now"): the label of its interactive lane (the agent
        row of kind 'lane' whose host_key is the main agent), else its key, else "Main agent"."""
        main = self.main
        if not main:
            return NO_MAIN
        return next((a.label for a in self.agents if a.kind == "lane" and a.host_key == main.key), main.key)

    def label(self, key: str | None) -> str:
        """The name shown for an assignee, a lane or a worker (docs/PAGES.md "Names"): the label of the agent, else
        of the Finance lane, else the person's display name. A key the registry does not know comes back as it is,
        except that machines and agents named in it (a worker: "local Qwen on <key>") show theirs. "" for no key."""
        if not key:
            return ""
        found = next((a.label for a in self.agents if a.key == key), None)
        if found is None:
            found = next((ln.label for ln in self.fin_lanes if ln.key == key), None)
        if found is None:
            found = next((p.display for p in self.people if p.key == key), None)
        return found if found is not None else self._relabel(key)

    def host_label(self, key: str | None) -> str:
        """The name of a machine, and of whoever signed an event, a note or a file: an agent signs with its machine's
        key, whichever of its lanes did the work, so its lane's label would name the wrong one. Else as ``label``."""
        return self.hosts.get(key or "") or self.label(key)

    def _relabel(self, text: str) -> str:
        return relabel(text, {**{a.key: a.label for a in self.agents}, **self.hosts})

    def agent(self, key: str | None) -> Agent | None:
        return next((a for a in self.agents if a.key == key), None)

    @property
    def upload_hosts(self) -> tuple[str, ...]:
        return tuple(a.key for a in self.agents if a.uploads)

    @property
    def dispatchers(self) -> tuple[str, ...]:
        return tuple(a.key for a in self.agents if a.dispatches)

    @property
    def calendar_lanes(self) -> tuple[Agent, ...]:
        return tuple(a for a in self.agents if a.on_calendar)

    # -- lanes ---------------------------------------------------------------------------------
    def fin_lane(self, key: str | None) -> FinLane | None:
        return next((ln for ln in self.fin_lanes if ln.key == key), None)

    @property
    def fin_other(self) -> FinLane | None:
        return next((ln for ln in self.fin_lanes if ln.is_other), None)


EMPTY = Registry()


# ------------------------------------------------------------------ loading
def _rows(conn, query: str) -> list[dict]:
    cur = conn.execute(query)
    names = [c.name for c in cur.description]
    return [r if isinstance(r, dict) else dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def load(conn) -> Registry:
    """Read the registry: one read-only transaction, one SELECT per table, in sort order."""
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        people = _rows(conn, "SELECT key, display, role FROM entity_people ORDER BY role <> 'owner', key")
        agents = _rows(conn, "SELECT key, label, kind, person_key, host_key, is_main, dispatches, peer, uploads,"
                             " schedule_host, on_calendar, sort, colour_slot FROM entity_agents ORDER BY sort, key")
        flow = _rows(conn, "SELECT key, dir, label, style, agent_key, task_lane, owner_input, sort"
                           " FROM entity_flow_lanes ORDER BY sort, key")
        fin = _rows(conn, "SELECT key, label, short, sort, colour_slot, pool, quota_provider, zero_cost, unmeasured,"
                          " main_work, is_other, ladder_step, default_sizes, text_words"
                          " FROM entity_fin_lanes ORDER BY sort, key")
        workers = _rows(conn, "SELECT label, chart_group, fin_lane, agent_key, cli_accepts"
                              " FROM entity_workers ORDER BY label")
        quota = _rows(conn, "SELECT key, match, label, sort FROM entity_quota_providers ORDER BY sort, key")
        settings = _rows(conn, "SELECT key, value FROM entity_settings ORDER BY key")
        hosts = _rows(conn, "SELECT key, label FROM entity_hosts ORDER BY sort, key")
    # A person's lane named only by its key is shown by the person's name, as everywhere else.
    display = {p["key"]: p["display"] for p in people}
    for a in agents:
        if a["label"] == a["key"] and a["person_key"] in display:
            a["label"] = display[a["person_key"]]
    return Registry(
        people=tuple(Person(**r) for r in people),
        agents=tuple(Agent(**r) for r in agents),
        flow_lanes=tuple(FlowLane(**r) for r in flow),
        fin_lanes=tuple(FinLane(**{**r, "default_sizes": tuple(r["default_sizes"] or ()),
                                   "text_words": tuple(r["text_words"] or ())}) for r in fin),
        workers=tuple(Worker(**r) for r in workers),
        quota_providers=tuple(QuotaProvider(**r) for r in quota),
        settings={r["key"]: r["value"] for r in settings},
        hosts={r["key"]: r["label"] for r in hosts},
    )


class RegistryCache:
    """The registry with a TTL (default 60 s). ``get()`` reloads in the caller's thread when the copy is older than
    the TTL; while one reload runs, other callers get the copy they had. A failed reload keeps the last good copy
    (and logs a warning); a failed first load gives ``EMPTY``. Either way the next try is one TTL later."""

    def __init__(self, loader: Callable[[], Registry], ttl: float = TTL_S, clock: Callable[[], float] = time.monotonic):
        self._loader = loader
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._reg: Registry | None = None
        self._at: float | None = None

    @property
    def current(self) -> Registry:
        return self._reg if self._reg is not None else EMPTY

    def get(self) -> Registry:
        if self._at is not None and self._clock() - self._at < self._ttl:
            return self.current
        # The first load waits for a running one; later reloads never queue behind each other.
        if not self._lock.acquire(blocking=self._reg is None):
            return self.current
        try:
            if self._at is not None and self._clock() - self._at < self._ttl:
                return self.current  # another thread reloaded while this one waited
            self.reload()
            return self.current
        finally:
            self._lock.release()

    def reload(self) -> None:
        try:
            reg = self._loader()
        except Exception as exc:  # noqa: BLE001 - any failure keeps the last good copy
            if self._reg is None:
                log.warning("entity registry: first load failed, starting empty: %s", exc)
                self._reg = EMPTY
            else:
                log.warning("entity registry: reload failed, keeping the last good copy: %s", exc)
        else:
            self._reg = reg
        self._at = self._clock()
