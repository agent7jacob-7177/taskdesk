"""The Live flow page's data, as pure functions (docs/LIVE.md has the rules and the JSON shape).

``build(snapshot)`` turns the rows ``live_db`` reads into the document of GET /live/data. Nothing here reads a
database or a clock: the current time is ``snapshot.now``.
"""
import datetime as dt
import json
import re
from dataclasses import dataclass, field

from taskdesk.registry import relabel

QUIET_AFTER = dt.timedelta(hours=3)  # running or in review with no sign of life for this long: quiet, not busy
SAME_PICK_UP = dt.timedelta(minutes=2)  # a main task and its lane copy started this close together: one pick-up
WINDOW = dt.timedelta(hours=1)  # facts, and how long a finished card stays
MAX_FACTS = 50
STATES = ("waiting", "running", "blocked", "review", "done")
STRIP_KINDS = ("Person", "Project", "Task", "Lane", "Agent", "Worker", "Model", "Host", "Resource", "Evidence", "Rule")

_CLOSED = ("done", "cancelled")
_PR = re.compile(r"/([^/]+)/pull/(\d+)")
_SAME_PLURAL = ("chrome",)  # a resource kind that has no plural
_PLATFORM = re.compile(r"[-_](android|ios|app|site)$")
# What a machine does while one of its resources is held; the local model is loaded all day and is no work.
_IN_USE = {"sim": "Simulator in use", "emulator": "Emulator in use", "chrome": "Chrome in use",
           "desktop": "Desktop in use", "gpu": "Graphics card in use", "lab": "Lab in use"}


@dataclass(frozen=True)
class Entities:
    """The entity tables, each as a list of row dicts (live_db.ENTITY_QUERIES names the columns)."""
    agents: list = field(default_factory=list)
    hosts: list = field(default_factory=list)
    people: list = field(default_factory=list)
    workers: list = field(default_factory=list)
    fin_lanes: list = field(default_factory=list)
    models: list = field(default_factory=list)


@dataclass(frozen=True)
class Snapshot:
    """One read of the database."""
    now: dt.datetime
    tasks: list = field(default_factory=list)  # open rows, rows with a recent event, their parents and children
    deps: list = field(default_factory=list)  # {task_id, depends_on, status of depends_on}
    events: list = field(default_factory=list)  # task events of the last WINDOW
    state_events: list = field(default_factory=list)  # state-changing events for all open/recent tasks
    last_event: dict = field(default_factory=dict)  # task id -> newest event time
    last_note: dict = field(default_factory=dict)  # task id -> newest comment time
    runs: list = field(default_factory=list)  # open runs, and runs that started or ended in the last WINDOW
    leases: list = field(default_factory=list)  # resources held now
    lease_events: list = field(default_factory=list)  # grant / take of the last WINDOW
    rules: list = field(default_factory=list)  # rule_violations rows
    questions: list = field(default_factory=list)  # open agent questions to the owner
    entities: Entities = field(default_factory=Entities)
    predictions: dict = field(default_factory=dict)  # running row id -> its expected time (db.PREDICTION_QUERY)


def iso(value: dt.datetime | None) -> str | None:
    return value.astimezone(dt.UTC).isoformat() if value else None


def _minutes(value) -> float | None:
    return None if value is None else round(float(value), 1)


def phase_of(row: dict) -> str:
    """One row's raw state: running, blocked, queued, hold, done or cancelled."""
    status = row["status"]
    if status in ("claimed", "running") or (status == "queued" and row.get("started_at")):
        return "running"
    if status in ("blocked", "failed"):
        return "blocked"
    return status


def evidence_label(url: str | None) -> str:
    if not url:
        return "its result"
    found = _PR.search(url)
    return f"{found[1]} PR #{found[2]}" if found else "a result link"


class _Names:
    """Lookups in the entity tables."""

    def __init__(self, entities: Entities):
        self.agents = {a["key"]: a for a in entities.agents}
        self.people = {p["key"]: p["display"] for p in entities.people}
        self.workers = {w["label"]: w for w in entities.workers}
        self.fin_lanes = {f["key"]: f["label"] for f in entities.fin_lanes}
        self.models = {m["key"]: m["label"] for m in entities.models}
        self.hosts = {h["key"]: h["label"] for h in entities.hosts}

    def label(self, text: str) -> str:
        """As Registry.label: the label of the agent or lane, else of the Finance lane (a worker can be one); any other
        text (a worker) with the machines and agents named in it labelled."""
        agent = self.agents.get(text)
        if agent or text in self.fin_lanes:
            return agent["label"] if agent else self.fin_lanes[text]
        return relabel(text, {**{k: a["label"] for k, a in self.agents.items()}, **self.hosts})

    def machine(self, key: str) -> str:
        return self.hosts.get(key) or self.label(key)

    def is_agent_lane(self, lane: str) -> bool:
        """A lane an agent takes work from by itself: a lane copy is queued on one."""
        agent = self.agents.get(lane)
        return bool(agent) and (agent["kind"] == "agent" or bool(agent["dispatches"]))

    def agent_host(self, key: str | None) -> str | None:
        agent = self.agents.get(key)
        if not agent:
            return None
        if agent["runs_on"]:
            return agent["runs_on"]
        owner = self.agents.get(agent["host_key"])  # a second lane of an agent
        return owner["runs_on"] if owner else None

    def worker_host(self, label: str | None) -> str | None:
        worker = self.workers.get(label)
        return self.agent_host(worker["agent_key"]) if worker else None

    def model(self, *texts: str | None) -> str | None:
        """The model key named by the first text that names one (a used model id or a worker label)."""
        for text in texts:
            low = (text or "").lower()
            for key in self.models:
                if key != "local" and key in low:
                    return key
            if "qwen" in low or "local" in low:
                return "local"
        return None


def _label(worker: str | None) -> str | None:
    """agent_tasks.worker can list several labels; the last one worked last."""
    parts = [p.strip() for p in re.split(r"[,;]", worker or "") if p.strip()]
    return parts[-1] if parts else None


def _folds(child: dict, parent: dict, names: _Names) -> bool:
    """Is *child* the lane copy of *parent*? Open work under a closed row stays visible as its own card."""
    if child["kind"] != "task" or parent["kind"] != "task" or parent.get("size") == "XL":
        return False
    if child["assignee"] == parent["assignee"] or not names.is_agent_lane(child["assignee"]):
        return False
    return parent["status"] not in _CLOSED or child["status"] in _CLOSED


def fold(tasks: list, names: _Names) -> dict[int, list]:
    """Card id (the main task) -> its rows, the main one first."""
    by_id = {t["id"]: t for t in tasks}

    def root(row: dict) -> int:
        seen = {row["id"]}
        while (parent := by_id.get(row.get("parent_id"))) and parent["id"] not in seen and _folds(row, parent, names):
            seen.add(parent["id"])
            row = parent
        return row["id"]

    groups: dict[int, list] = {}
    for row in sorted(tasks, key=lambda t: t["id"]):
        top = root(row)
        group = groups.setdefault(top, [by_id[top]])
        if row["id"] != top:
            group.append(row)
    return groups


def _pick_copy(rows: list) -> dict | None:
    """The child that speaks for the task: a running one, else the newest that is not held, else the newest."""
    copies = [r for r in rows[1:] if r["status"] != "cancelled"]  # by id: the newest is last
    for wanted in (("running",), ("blocked", "queued", "done"), ("hold",)):
        found = [r for r in copies if phase_of(r) in wanted]
        if found:
            return found[-1]
    return None


def _held_on_running_work(row: dict, deps: dict, state_of: dict, now: dt.datetime) -> bool:
    """Held by dependencies only, and every one still open is running or in review."""
    if row.get("hold_reason") != "deps" or (row.get("start_after") and row["start_after"] > now):
        return False
    still_open = [d for d, status in deps.get(row["id"], ()) if status != "done"]
    return bool(still_open) and all(state_of.get(d) in ("running", "review") for d in still_open)


def _state(main: dict, copy: dict | None) -> tuple[str | None, dict]:
    """(state, the row that does the work). None: not on the page; "held": decided by the dependencies."""
    if main["status"] == "cancelled":
        return None, main
    if main["status"] == "done":
        return "done", copy or main
    mine = phase_of(main)
    theirs = phase_of(copy) if copy else None
    if theirs == "running":
        return "running", copy
    if theirs == "blocked":
        return "blocked", copy
    if mine == "blocked":
        return "blocked", main
    if theirs == "done":
        return "review", copy
    if theirs == "queued":
        return "waiting", copy
    if mine == "running":
        return "running", main
    if theirs == "hold":
        return "held", copy
    if mine == "queued":
        return "waiting", main
    return "held", main


_QUEUED_EVENTS = ("created", "released", "requeued")
_RUNNING_EVENTS = ("claimed", "started", "running")
_BLOCKED_EVENTS = ("blocked", "failed")


def _card_since(state: str, work: dict, main: dict, run: dict | None, finished: dict,
                by_task: dict[int, list]) -> dt.datetime | None:
    """When the card got its current state, or None when unknown."""
    if state == "done":
        return finished.get(main["id"])
    if state == "running" and run is not None:
        return run["started_at"]
    evs = by_task.get(work["id"], ())
    if state == "running":
        last_q = -1
        for i, e in enumerate(evs):
            if e["kind"] in _QUEUED_EVENTS:
                last_q = i
        for e in evs[last_q + 1:]:
            if e["kind"] in _RUNNING_EVENTS:
                return e["at"]
        return None
    if state == "review":
        for e in reversed(evs):
            if e["kind"] == "done":
                return e["at"]
        return None
    if state == "blocked":
        for e in reversed(evs):
            if e["kind"] in _BLOCKED_EVENTS:
                return e["at"]
        return None
    if state == "waiting":
        for e in reversed(evs):
            if e["kind"] in _QUEUED_EVENTS:
                return e["at"]
        return None
    return None


def _cards(snap: Snapshot, names: _Names, groups: dict) -> list[dict]:
    deps: dict[int, list] = {}
    for d in snap.deps:
        deps.setdefault(d["task_id"], []).append((d["depends_on"], d["status"]))
    finished = {}
    for e in snap.events:
        if e["kind"] == "done":
            finished[e["task_id"]] = max(e["at"], finished.get(e["task_id"], e["at"]))
    open_run = {}
    for r in sorted(snap.runs, key=lambda r: (r["started_at"], r["id"])):
        if r["ended_at"] is None:
            open_run[r["task_id"]] = r
    by_task: dict[int, list] = {}
    for e in snap.state_events or snap.events:
        by_task.setdefault(e["task_id"], []).append(e)

    found, state_of = [], {}
    for top, rows in groups.items():
        main = rows[0]
        if main["kind"] != "task" or main["assignee"] in names.people:
            continue
        copy = _pick_copy(rows)
        state, work = _state(main, copy)
        if state is None or (state == "done" and top not in finished):
            continue
        found.append((main, copy, work, state, rows))
        for row in rows:
            state_of[row["id"]] = state

    cards = []
    for main, copy, work, state, rows in found:
        if state == "held":
            if not _held_on_running_work(work, deps, state_of, snap.now):
                continue
            state = "waiting"
        run = open_run.get(work["id"])
        worker = (run and run["worker"]) or _label(work["worker"])
        machine = ((run and run["machine"]) or names.worker_host(worker) or names.agent_host(work["assignee"]))
        seen = [t for row in rows for t in (row["updated_at"], row["heartbeat_at"],
                                             snap.last_event.get(row["id"]), snap.last_note.get(row["id"])) if t]
        active = max(seen, default=None)
        expected = (snap.predictions.get(work["id"]) if state == "running" else None) or {}
        url = main["result_url"] or (copy and copy["result_url"]) or None
        cards.append({
            "id": main["id"],
            "copy_id": copy["id"] if copy else None,
            "title": main["title"],
            "project": main["project"],
            "size": main["size"],
            "state": state,
            "quiet": state in ("running", "review") and active is not None and snap.now - active > QUIET_AFTER,
            "lane": work["assignee"],
            "main_lane": main["assignee"],
            "machine": machine,
            "worker": worker,
            "model": names.model(run and run["used_model"], worker),
            "active_at": iso(active),
            "since": iso(_card_since(state, work, main, run, finished, by_task)),
            "typical_minutes": _minutes(expected.get("adjusted_typical_minutes")),
            "limit_minutes": _minutes(expected.get("adjusted_limit_minutes")),
            "done_at": iso(finished.get(main["id"])) if state == "done" else None,
            "url": url,
            "evidence": evidence_label(url) if url else None,
        })
    order = {s: i for i, s in enumerate(STATES)}
    cards.sort(key=lambda c: c["id"])
    cards.sort(key=lambda c: c["done_at"] or "", reverse=True)  # done: newest first; the others keep id order
    cards.sort(key=lambda c: order[c["state"]])
    return cards


def _facts(snap: Snapshot, names: _Names, groups: dict, cards: list) -> list[dict]:
    """What happened in the last WINDOW as subject / link / object, newest first."""
    since = snap.now - WINDOW
    rows = {r["id"]: (r, top) for top, group in groups.items() for r in group}
    card = {c["id"]: c for c in cards}
    raw = []  # (at, order, task row id, link, object, state, machine, kinds)
    ran_on = {r["task_id"]: r["machine"] for r in sorted(snap.runs, key=lambda r: (r["started_at"], r["id"]))
              if r["machine"]}

    def picked(at, order, row_id, worker, machine, used_model=None):
        row = rows[row_id][0]
        model = names.model(used_model, worker)
        who = names.models.get(model) or names.label(worker or row["assignee"])
        obj = f"{who} on {names.machine(machine)}" if machine else who
        raw.append((at, order, row_id, "picked up by", obj, "running", machine,
                    ["Task", "Worker", "Model", "Host", "Agent"]))

    ran = set()
    for r in snap.runs:
        if r["started_at"] >= since and r["task_id"] in rows and rows[r["task_id"]][0]["kind"] == "task":
            ran.add(r["task_id"])
            picked(r["started_at"], r["id"], r["task_id"], r["worker"], r["machine"], r["used_model"])

    for e in snap.events:
        if e["at"] < since or e["task_id"] not in rows:
            continue
        row, top = rows[e["task_id"]]
        kind, order, row_id = e["kind"], e["id"], row["id"]
        worker = _label(row["worker"])
        machine = ran_on.get(row_id) or names.worker_host(worker) or names.agent_host(row["assignee"])
        person = names.people.get(row["assignee"])
        if person:
            if kind in ("created", "released") and row["status"] == "queued":
                raw.append((e["at"], order, row_id, "assigned to", person, "needs", None, ["Person", "Task"]))
            elif kind == "done":
                raw.append((e["at"], order, row_id, "decided by", person, "needs", None, ["Person", "Task"]))
        elif row["kind"] != "task":
            continue
        elif kind in ("claimed", "started", "running"):
            if row_id not in ran:
                picked(e["at"], order, row_id, worker, machine)
        elif kind in ("blocked", "failed"):
            raw.append((e["at"], order, row_id, "blocked on",
                        names.machine(machine) if machine else names.label(row["assignee"]), "blocked", machine,
                        ["Task", "Lane"]))
        elif kind == "done" and row_id != top:
            raw.append((e["at"], order, row_id, "handed back to",
                        names.label(groups[top][0]["assignee"]), "review", machine,
                        ["Task", "Lane"]))
        elif kind == "done":
            done = card.get(top)
            obj = (done and done["evidence"]) or evidence_label(row["result_url"])
            raw.append((e["at"], order, row_id, "proven by", obj, "done", done and done["machine"],
                        ["Task", "Evidence"]))
        elif kind in ("released", "requeued"):
            raw.append((e["at"], order, row_id, "queued on", names.label(row["assignee"]), "waiting", machine,
                        ["Task", "Lane"]))

    # Handing a task out starts the main row and its copy together; the copy's pick-up names the right machine.
    by_copy: dict[int, list] = {}
    for at, _, row_id, link, *_ in raw:
        if link == "picked up by" and row_id != rows[row_id][1]:
            by_copy.setdefault(rows[row_id][1], []).append(at)
    raw = [f for f in raw if f[3] != "picked up by" or f[2] != rows[f[2]][1]
           or not any(abs(at - f[0]) <= SAME_PICK_UP for at in by_copy.get(f[2], ()))]

    facts, last = [], {}
    for at, _, row_id, link, obj, state, machine, kinds in sorted(raw, key=lambda f: (f[0], f[1])):
        top = rows[row_id][1]
        if last.get(top) == (link, obj):
            continue  # claimed, started and the run of one pick-up say the same thing
        last[top] = (link, obj)
        facts.append({"at": iso(at), "subject": f"Task {top}", "link": link, "object": obj, "task": top,
                      "state": state, "machine": machine, "kinds": kinds})

    # Builds lease and free a slot many times an hour: only the newest lease of each resource is a fact.
    words = {"grant": "leased by", "take": "taken over by"}
    newest = {r["key"]: r for r in sorted(snap.lease_events, key=lambda r: r["at"])
              if r["at"] >= since and r["event"] in words and r["kind"] != "model"}
    for r in newest.values():  # an agent signs a lease with its machine's key, whichever lane works
        facts.append({"at": iso(r["at"]), "subject": r["key"], "link": words[r["event"]],
                      "object": names.machine(r["agent"]) if r["agent"] else r["agent"],
                      "task": None, "state": "needs", "machine": r["host"], "kinds": ["Resource"]})
    facts.sort(key=lambda f: f["at"], reverse=True)
    return facts[:MAX_FACTS]


def _people(snap: Snapshot, names: _Names) -> list[dict]:
    """What waits for a person: queued rows on a person's lane, and agents' open questions to the owner. So the count
    is the one of the Tasks page and its badge (Database.needs_count)."""
    owner = next((p["display"] for p in snap.entities.people if p.get("role") == "owner"), "Owner")
    asked = [{"id": q["task_id"], "title": q["question"], "project": q["project"], "person": owner,
              "since": iso(q["created_at"])} for q in snap.questions]
    return asked + [{"id": t["id"], "title": t["title"], "project": t["project"], "person": names.people[t["assignee"]],
             "since": iso(t["updated_at"])}
            for t in sorted(snap.tasks, key=lambda t: t["id"])
            if t["assignee"] in names.people and t["status"] == "queued"]


def work_label(kind: str, why: str | None) -> str | None:
    """What holding a resource means in words. A build slot's reason is JSON that names the repository."""
    if kind == "model":
        return None
    if kind != "build":
        return _IN_USE.get(kind, f"{kind.capitalize()} in use")
    try:
        repo = json.loads(why or "")["repo"]
    except (ValueError, KeyError, TypeError):
        repo = None
    if not isinstance(repo, str) or not repo.strip():
        return "Building"
    words = re.split(r"[-_\s]+", _PLATFORM.sub("", repo.strip().rsplit("/", 1)[-1]))
    return "Building " + " ".join(w[:1].upper() + w[1:] for w in words if w)


def _hosts(snap: Snapshot, cards: list) -> list[dict]:
    out = []
    for h in snap.entities.hosts:
        here = [c for c in cards if c["machine"] == h["key"] and c["state"] == "running"]
        out.append({
            "key": h["key"], "label": h["label"], "role": h["role"], "power": h["power"],
            "agents": [a["key"] for a in snap.entities.agents if a["kind"] == "agent" and a["runs_on"] == h["key"]],
            "running": sum(not c["quiet"] for c in here),
            "quiet": sum(c["quiet"] for c in here),
            "leased": [{"resource": r["key"], "kind": r["kind"], "agent": r["agent"], "task": r["task_id"],
                        "since": iso(r["granted_at"]), "work": work_label(r["kind"], r.get("why"))}
                       for r in snap.leases if r["host"] == h["key"]],
        })
    return out


def _age(span: dt.timedelta) -> str:
    """How long, in the largest unit that is not zero: "11 d", "5 h", "20 min"."""
    minutes = max(int(span.total_seconds() // 60), 1)
    if minutes >= 24 * 60:
        return f"{minutes // (24 * 60)} d"
    return f"{minutes // 60} h" if minutes >= 60 else f"{minutes} min"


def _resource_words(leases: list) -> list[str]:
    """"2 models", "1 sim": one entry per kind of resource held, the most held first."""
    kinds: dict[str, int] = {}
    for lease in leases:
        kinds[lease["kind"]] = kinds.get(lease["kind"], 0) + 1
    return [f"{n} {kind if n == 1 or kind in _SAME_PLURAL else kind + 's'}"
            for kind, n in sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))]


def _by_name(texts) -> list[str]:
    return sorted(set(texts), key=lambda t: (t.casefold(), t))


def _agents_at_work(busy: list, names: _Names) -> int:
    """Registered agents with a busy card on their own lane or on one of their extra lanes."""
    working = set()
    for card in busy:
        lane = names.agents.get(card["lane"])
        owner = names.agents.get(lane["host_key"]) if lane and lane["kind"] != "agent" else lane
        if owner and owner["kind"] == "agent":
            working.add(owner["key"])
    return len(working)


def _oldest(people: list, now: dt.datetime) -> list[str]:
    """"oldest 11 d": how long the longest-waiting item has waited."""
    since = [dt.datetime.fromisoformat(p["since"]) for p in people if p["since"]]
    return [f"oldest {_age(now - min(since))}"] if since else []


def _strip(snap: Snapshot, names: _Names, cards: list, people: list, hosts: list) -> list[dict]:
    busy = [c for c in cards if c["state"] == "running" and not c["quiet"]]
    # a loaded local model holds its lease all day, so it does not make a machine busy
    using = ({c["machine"] for c in busy if c["machine"]}
             | {r["host"] for r in snap.leases if r["host"] and r["kind"] != "model"})
    pulls: dict[str, str] = {}  # url -> its label; the newest finished card first
    for c in cards:
        if c["state"] == "done" and c["url"] and _PR.search(c["url"]):
            pulls.setdefault(c["url"], c["evidence"])
    working = _agents_at_work(busy, names)
    lanes = {c["lane"] for c in busy}
    workers = {(c["worker"], c["machine"]) for c in busy if c["worker"]}
    models = {c["model"] for c in busy if c["model"]}
    broken = sorted({r["rule"] for r in snap.rules}, key=lambda r: (len(r), r))
    projects = {c["project"] for c in busy if c["project"]}
    agents = sum(a["kind"] == "agent" for a in snap.entities.agents)
    entries = {  # kind -> (value, the names of what it counts; ready-made texts where there is no name)
        "Person": (len(people), _oldest(people, snap.now)),
        "Project": (len(projects), _by_name(projects)),
        "Task": (len(busy), [f"#{c['id']}" for c in sorted(busy, key=lambda c: c["id"])]),
        "Lane": (len(lanes), _by_name(names.label(lane) for lane in lanes)),
        "Agent": (agents, [f"{working} at work"] if working else []),
        "Worker": (len(workers), _by_name(names.label(w) for w, _ in workers)),
        "Model": (len(models), _by_name(names.models.get(m, m) for m in models)),
        "Host": (len(using), _by_name(names.machine(h) for h in using)),
        "Resource": (len(snap.leases), _resource_words(snap.leases)),
        "Evidence": (len(pulls), list(pulls.values())),
        "Rule": (len(snap.rules), broken),
    }
    out = [{"kind": kind, "value": entries[kind][0], "names": entries[kind][1]} for kind in STRIP_KINDS]
    out[STRIP_KINDS.index("Host")]["of"] = max(len(hosts), len(using))
    return out


def build(snap: Snapshot) -> dict:
    """The document of GET /live/data, without its version."""
    names = _Names(snap.entities)
    groups = fold(snap.tasks, names)
    cards = _cards(snap, names, groups)
    people = _people(snap, names)
    hosts = _hosts(snap, cards)
    counts = {s: sum(c["state"] == s and not c["quiet"] for c in cards) for s in STATES}
    counts["quiet"] = sum(c["quiet"] for c in cards)
    return {
        "at": iso(snap.now),
        "strip": _strip(snap, names, cards, people, hosts),
        "counts": counts,
        "cards": cards,
        "people": people,
        "hosts": hosts,
        "agents": [{"key": a["key"], "label": a["label"], "kind": a["kind"], "main": a["is_main"],
                    "machine": names.agent_host(a["key"])}
                   for a in snap.entities.agents if a["kind"] in ("agent", "lane")],
        "facts": _facts(snap, names, groups, cards),
        "rules": [{"rule": r["rule"], "subject_type": r["subject_type"], "subject_id": r["subject_id"],
                   "title": r["title"], "detail": r["detail"]} for r in snap.rules],
    }
