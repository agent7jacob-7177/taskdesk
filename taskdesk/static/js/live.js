/* Live flow (task 2456, docs/LIVE.md): counts, machine boxes, the person's box, the main lane, finished work, facts.
   Every text from the database goes in with textContent. A card element is made once per task id and moved between
   boxes, never rebuilt, so that live_motion.js can glide it there (task 2459). Clicks: a count dims the boxes it has
   nothing to do with, a card or a fact follows its task. */
(() => {
  "use strict";
  const POLL_MS = 2000, RELOAD_MS = 60000, STALE_MS = 30000, TIMEOUT_MS = 10000;
  const LIGHT_MS = 5000, HELD_POLLS = 3;
  const LIMIT_MIN = 60;  // of a running card without a predicted limit, as on the wall
  const CARD = 24, TWO = 37, GAP = 4, MORE = 16, HEADING = 29;  // px, as in live.css
  const COLOUR = {waiting: "s-hold", running: "s-prog", blocked: "s-prob", review: "s-todo", done: "s-done", needs: "s-needs"};
  // The word after each tile's value; [one, many] where the number changes it. The names under it come from the server.
  const SUB = {Person: "to do", Project: "active", Task: "running", Lane: "busy", Agent: ["agent", "agents"], Worker: "working",
    Model: "in use", Resource: "leased", Evidence: ["PR", "PRs"], Rule: "broken"};
  const SHOWN_NAMES = 2;  // names on a tile; the rest is "+N" and the tooltip has them all

  const board = document.getElementById("lv-board");
  const strip = document.getElementById("lv-strip");
  const fresh = document.getElementById("lv-fresh");
  if (!board || !strip || !fresh || !window.lvMotion) return;
  const phone = window.matchMedia("(max-width: 820px)");
  phone.addEventListener("change", () => { if (doc) draw(); });

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function set(node, key, value) { if (node[key] !== value) node[key] = value; }
  // Make `nodes` the children of `parent`, moving only what is out of place.
  function place(parent, nodes) {
    nodes.forEach((node, i) => { if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null); });
    while (parent.children.length > nodes.length) parent.lastElementChild.remove();
  }
  const named = (c) => (c.id ? `#${c.id} ` : "") + c.title;  // a project's question has no task
  const titles = (list) => list.map(named).join("\n");

  /* ---------- boxes ---------- */
  function cardList() {
    const node = el("div", "lv-list");
    return {node, more: el("div", "lv-more")};
  }
  function header(box, tag) {
    if (tag) box.append(el("span", "lv-tag", tag));
    const head = el("div", "lv-head"), dot = el("i", "lv-dot"), name = el("h2", "lv-name"), note = el("span", "lv-note");
    head.append(dot, name, note);
    box.append(head);
    return {dot, name, note};
  }
  function hostBox() {
    const box = el("section", "lv-bx s-prog");
    const head = header(box, "Host");
    const chips = el("div", "lv-chips"), list = cardList();
    box.append(chips, list.node);
    return {box, ...head, chips, list};
  }
  function section(cls) {
    const node = el("div", `lv-sec ${cls}`), sub = el("h3", "lv-sub"), label = el("span"), quiet = el("span", "lv-chip"), list = cardList();
    sub.append(label, quiet);
    node.append(sub, list.node);
    return {node, label, quiet, list};
  }

  const columns = [el("div", "lv-col"), el("div", "lv-col"), el("div", "lv-col"), el("div", "lv-col")];
  board.append(...columns);

  const owner = el("section", "lv-bx lv-owner s-needs");
  const ownerHead = header(owner, "Person");
  const latest = el("p", "lv-latest");
  ownerHead.dot.remove();
  owner.append(latest);

  const main = el("section", "lv-bx lv-main s-todo");
  const mainHead = header(main, "Agent + lane");
  const waiting = section("lv-waiting"), review = section("lv-review"), unplaced = section("lv-unplaced");
  main.append(waiting.node, review.node, unplaced.node);
  columns[1].append(owner, main);

  const finished = el("section", "lv-bx lv-finished s-done");
  const finishedHead = header(finished, "Evidence");
  finishedHead.dot.remove();
  finishedHead.name.textContent = "Finished work";
  const finishedList = cardList();
  finished.append(finishedList.node);

  const facts = el("section", "lv-bx lv-facts");
  const factList = el("div", "lv-list");
  const factsHead = el("h2", "lv-facts-head", "What just happened");
  facts.append(factsHead, factList);
  columns[3].append(facts);

  const hosts = new Map();  // host key -> its box
  const drawn = new Set();  // hosts that have a box; once drawn a box stays, so the others keep their size
  const cards = new Map();  // task id -> card element
  const homes = new Map();  // task id -> the list it belongs to, shown there or under its "+N more"
  const factNodes = new Map();  // fact key -> its element
  const lit = new Map();  // strip kind -> {colour, until}
  const motion = window.lvMotion(board.parentElement, board);
  let doc = null;
  let follow = null;  // task id being followed
  let pick = null;    // count clicked
  let still = true;   // the next data appears without movement: first load, or the tab was hidden
  const factKey = (f) => [f.at, f.subject, f.link, f.object].join("|");

  /* ---------- cards ---------- */
  function duration(m) {  // as on the wall
    if (m < 60) return `${m} min`;
    if (m < 1440) return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
    return `${Math.floor(m / 1440)} d`;
  }
  function card(c) {
    let node = cards.get(c.id);
    if (!node) {
      node = el("div");
      node.dataset.id = c.id;
      const id = el("a", "lv-id", `#${c.id}`), button = el("button", "lv-follow");
      id.href = `/task/${encodeURIComponent(c.id)}`;
      button.type = "button";
      button.append(el("span", "lv-title"));
      node.append(id, button, el("a", "lv-extra"), el("em", "lv-time"));
      cards.set(c.id, node);
    }
    const [, button, extra, time] = node.children;
    const title = button.firstChild;
    button.setAttribute("aria-pressed", String(follow === c.id));
    set(node, "className", `lv-cd ${COLOUR[c.state]}`);
    set(node, "title", `#${c.id} ${c.title}`);
    set(title, "textContent", c.title);
    let text = "";
    if (c.state === "done") text = (c.evidence || "").replace(" PR #", " #");
    else if (c.state === "blocked") text = "blocked";
    else if (c.state === "running" && c.model) text = c.model[0].toUpperCase() + c.model.slice(1);
    set(extra, "textContent", text);
    // How long it has run, once that is past its limit.
    const m = c.state === "running" && c.since ? (Date.parse(doc.at) - Date.parse(c.since)) / 60000 : 0;
    set(time, "textContent", m > (c.limit_minutes || LIMIT_MIN) ? duration(Math.floor(m)) : "");
    if (c.state === "done" && /^https?:\/\//.test(c.url || "")) {
      extra.setAttribute("href", c.url);
      extra.setAttribute("rel", "noopener noreferrer");
      extra.setAttribute("target", "_blank");
    } else extra.removeAttribute("href");
    return node;
  }

  // As many cards as the list is high, on two lines when all of them fit that way; the rest is "+N more".
  // On phones (<= 820px) each box has a fixed card limit instead of a fixed height.
  function fill(list, items, limit) {
    const n = items.length;
    let two = false, shown = n;
    if (phone.matches && limit !== undefined) {
      shown = Math.min(n, limit);
    } else {
      const room = list.node.clientHeight;
      two = n * (TWO + GAP) - GAP <= room;
      if (!two && n * (CARD + GAP) - GAP > room) shown = Math.max(0, Math.floor((room - MORE) / (CARD + GAP)));
    }
    list.node.classList.toggle("lv-two", two);
    const visible = items.slice(0, shown), rest = items.slice(shown);
    const followed = rest.findIndex((c) => c.id === follow);
    if (shown && followed >= 0) [visible[shown - 1], rest[followed]] = [rest[followed], visible[shown - 1]];
    for (const c of items) { card(c); homes.set(c.id, list); }
    const nodes = visible.map((c) => cards.get(c.id));
    if (shown < n) {
      set(list.more, "textContent", `+${n - shown} more`);
      set(list.more, "title", titles(rest));
      nodes.push(list.more);
    }
    place(list.node, nodes);
  }

  function quietChip(node, list) {
    node.hidden = !list.length;
    set(node, "textContent", `${list.length} quiet`);
    set(node, "title", titles(list));
  }

  /* ---------- parts of the page ---------- */
  function word(entry) {
    if (entry.kind === "Host") return `of ${entry.of} busy`;
    const sub = SUB[entry.kind] || "";
    return Array.isArray(sub) ? sub[entry.value === 1 ? 0 : 1] : sub;
  }
  function drawStrip() {
    const nodes = doc.strip.map((entry, i) => {
      let node = strip.children[i];
      if (!node) {
        node = el("li");
        const button = el("button");
        button.type = "button";
        const line = el("em");
        line.append(el("span"), el("span", "lv-plus"));
        button.append(el("span"), el("b"), el("small"), line);
        node.append(button);
      }
      const names = entry.names || [], sub = word(entry);
      const button = node.firstChild;
      const [kind, value, small, line] = button.children;
      const light = lit.get(entry.kind);
      const on = light && light.until > Date.now();
      const colour = on ? light.colour : entry.kind === "Rule" && entry.value ? "s-prob" : "";
      set(node, "className", ["lv-count", colour, on ? "lv-lit" : "", pick === entry.kind ? "lv-pick" : ""]
        .filter(Boolean).join(" "));
      button.dataset.kind = entry.kind;
      button.setAttribute("aria-pressed", String(pick === entry.kind));
      set(kind, "textContent", entry.kind);
      set(value, "textContent", String(entry.value));
      set(small, "textContent", sub);
      // the first two names, then "+N" (a part of its own, so that a long name is cut before it, not the "+N")
      set(line.firstChild, "textContent", names.slice(0, SHOWN_NAMES).join(", "));
      set(line.lastChild, "textContent", names.length > SHOWN_NAMES ? `+${names.length - SHOWN_NAMES}` : "");
      line.hidden = !names.length;
      const rules = entry.kind === "Rule" ? doc.rules.map((r) => `${r.rule} ${r.title}: ${r.detail}`) : names;
      set(button, "title", [`${entry.kind}: ${entry.value} ${sub}`, ...rules].join("\n"));
      return node;
    });
    place(strip, nodes);
  }

  // What a machine does without a task card: a build, a simulator. The one held longest, and how many more.
  function workOf(h) {
    const all = h.leased.filter((l) => l.work).sort((a, b) => (a.since || "~").localeCompare(b.since || "~"));
    if (!all.length) return "";
    const m = all[0].since ? Math.floor((Date.parse(doc.at) - Date.parse(all[0].since)) / 60000) : 0;
    const time = m < 1 ? "" : m < 60 ? ` · ${m} min` : ` · ${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
    return all[0].work + time + (all.length > 1 ? ` +${all.length - 1}` : "");
  }

  // Which boxes exist and in which column. The first half of the machines go left, the rest above finished work.
  function arrangeHosts(active) {
    const busy = new Set(active.map((c) => c.machine));
    for (const h of doc.hosts) {
      if (h.agents.length || h.leased.length || h.quiet || busy.has(h.key)) drawn.add(h.key);
    }
    const shown = doc.hosts.filter((h) => drawn.has(h.key));
    const nodes = shown.map((h) => {
      if (!hosts.has(h.key)) hosts.set(h.key, hostBox());
      const box = hosts.get(h.key).box;
      box.dataset.host = h.key;
      return box;
    });
    if (phone.matches) {
      const busyHosts = [], idleHosts = [];
      shown.forEach((h, i) => {
        const hasBlocked = active.some((c) => c.machine === h.key && c.state === "blocked");
        (h.running > 0 || hasBlocked || workOf(h) ? busyHosts : idleHosts).push(nodes[i]);
      });
      place(columns[0], [owner, ...busyHosts, ...idleHosts, main, finished, facts]);
      place(columns[1], []);
      place(columns[2], []);
      place(columns[3], []);
    } else {
      const half = Math.ceil(nodes.length / 2);
      place(columns[0], nodes.slice(0, half));
      place(columns[1], [owner, main]);
      place(columns[2], [...nodes.slice(half), finished]);
      place(columns[3], [facts]);
      board.style.setProperty("--lv-rows", String(Math.max(3, half, nodes.length - half + 2)));
    }
    return shown;
  }

  function drawOwner() {
    const people = doc.people;
    const names = [...new Set(people.map((p) => p.person))];
    const newest = people.reduce((a, b) => (!a || (b.since || "") > (a.since || "") ? b : a), null);
    set(ownerHead.name, "textContent", names.length === 1 ? names[0] : "People");
    set(ownerHead.note, "textContent", people.length ? `${people.length} to do` : "nothing to do");
    set(latest, "textContent", newest ? `Newest: ${named(newest)}` : "");
    set(latest, "title", titles(people));
    owner.classList.toggle("lv-on", people.length > 0);
  }

  // The boxes a count is about.
  function related(kind, shown, lost) {
    const busy = doc.cards.filter((c) => c.state === "running" && !c.quiet);
    const lostIds = new Set(lost.map((c) => c.id));
    const holding = (list) => list.map((c) => lostIds.has(c.id) ? main
      : c.state === "done" ? finished : c.state === "waiting" || c.state === "review" ? main
      : hosts.get(c.machine)?.box);
    const where = (test) => shown.filter(test).map((h) => hosts.get(h.key).box);
    if (kind === "Person") return [owner];
    if (kind === "Evidence") return [finished];
    if (kind === "Agent") return [main, ...where((h) => h.agents.length)];
    if (kind === "Resource") return where((h) => h.leased.length);
    if (kind === "Host") {
      return [...holding(busy), ...where((h) => h.leased.some((lease) => lease.kind !== "model"))];
    }
    if (kind === "Worker") return holding(busy.filter((c) => c.worker));
    if (kind === "Model") return holding(busy.filter((c) => c.model));
    if (kind === "Rule") {
      const about = (type) => new Set(doc.rules.filter((r) => r.subject_type === type).map((r) => r.subject_id));
      const tasks = about("task"), projects = about("project"), machines = about("host"), agents = about("agent");
      return [
        ...holding(doc.cards.filter((c) => tasks.has(String(c.id)) || tasks.has(String(c.copy_id))
          || projects.has(c.project))),
        ...where((h) => machines.has(h.key) || h.agents.some((a) => agents.has(a))),
      ];
    }
    return holding(busy);  // Project, Task, Lane
  }

  function draw(before = null) {
    if (!doc) return;
    const focused = document.activeElement;
    homes.clear();
    if (follow !== null && !doc.cards.some((c) => c.id === follow) && !doc.facts.some((f) => f.task === follow)) {
      follow = null;
    }
    const byState = (state) => doc.cards.filter((c) => c.state === state);
    const active = [...byState("running"), ...byState("blocked")];
    const shown = arrangeHosts(active);
    drawOwner();

    const lead = doc.agents.find((a) => a.main);
    const lane = lead && doc.agents.find((a) => a.kind === "lane" && a.machine && a.machine === lead.machine);
    set(mainHead.name, "textContent", (lane || lead || {label: "Main lane"}).label);
    set(mainHead.note, "textContent", "hands out, reviews");
    mainHead.dot.classList.toggle("lv-up", !!lead);

    // A card whose machine has no box (none recorded) stays in the main lane.
    const lost = active.filter((c) => !drawn.has(c.machine));
    unplaced.node.hidden = !lost.length;
    const wait = byState("waiting"), back = byState("review");
    const awake = back.filter((c) => !c.quiet);
    set(waiting.label, "textContent", `Waiting · ${wait.length}`);
    set(review.label, "textContent", `Back for review · ${awake.length}`);
    set(unplaced.label, "textContent", `No machine · ${lost.filter((c) => !c.quiet).length}`);
    quietChip(waiting.quiet, []);
    quietChip(review.quiet, back.filter((c) => c.quiet));
    quietChip(unplaced.quiet, lost.filter((c) => c.quiet));
    main.classList.toggle("lv-on", awake.length > 0);

    const done = byState("done");
    set(finishedHead.note, "textContent", `${done.length} in the last hour`);
    finished.classList.toggle("lv-on", done.length > 0);

    // Cards that left the page.
    const present = new Set(doc.cards.map((c) => c.id));
    for (const [id, node] of cards) if (!present.has(id)) { node.remove(); cards.delete(id); }

    for (const h of shown) {
      const box = hosts.get(h.key);
      const here = active.filter((c) => c.machine === h.key);
      set(box.name, "textContent", h.label);
      const work = workOf(h);
      const doing = [h.running ? `${h.running} running` : "", work].filter(Boolean).join(" · ") || "idle";
      set(box.note, "textContent", `${doing} · ${h.role || ""}`);
      set(box.note, "title", h.role || "");
      const leased = h.leased.filter((lease) => lease.kind !== "model");  // a loaded local model is no work
      box.dot.classList.toggle("lv-up", h.running > 0 || leased.length > 0);
      box.box.classList.toggle("lv-on", h.running > 0 || !!work);
      box.box.classList.toggle("lv-idle", h.running === 0 && !work && !here.some((c) => c.state === "blocked"));
      const chips = [];
      const quiet = here.filter((c) => c.quiet);
      if (quiet.length) {
        const chip = el("span", "lv-chip", `${quiet.length} quiet`);
        chip.title = titles(quiet);
        chips.push(chip);
      }
      for (const lease of leased) {
        const chip = el("span", "lv-chip s-needs", lease.kind);
        // An agent signs a lease with its machine's key: the machine's name comes first, as in the facts.
        const holder = [...doc.hosts, ...doc.agents].find((a) => a.key === lease.agent);
        chip.title = `${lease.work}: ${lease.resource} leased by `
          + (holder && holder.label !== holder.key ? `${holder.label} (${holder.key})` : lease.agent);
        chips.push(chip);
      }
      box.chips.replaceChildren(...chips);
      box.chips.hidden = !chips.length;
      fill(box.list, here.filter((c) => !c.quiet), 4);
    }
    // Set every share before measuring any list.
    const sections = [[waiting, wait, 3], [review, awake, 3], [unplaced, lost.filter((c) => !c.quiet), 4]];
    for (const [part, items] of sections) {
      const n = items.length, least = n > 1 ? CARD + GAP + MORE : n * CARD;  // one card, and "+N more" under it
      part.node.style.flexGrow = String(Math.max(1, n));
      part.node.style.flexBasis = phone.matches ? "auto" : `${HEADING + least}px`;
    }
    for (const [part, items, limit] of sections) fill(part.list, items, limit);
    fill(finishedList, done, 5);
    drawFacts();

    for (const [id, node] of cards) {
      node.classList.toggle("lv-dim", follow !== null && id !== follow);
      node.classList.toggle("lv-sel", id === follow);
    }
    const about = pick === null ? null : new Set(related(pick, shown, lost));
    for (const box of [owner, main, finished, ...shown.map((h) => hosts.get(h.key).box)]) {
      box.classList.toggle("lv-dim", about !== null && !about.has(box));
    }

    const ends = [
      ...shown.map((h) => ({key: h.key, node: hosts.get(h.key).box, working: h.running > 0 || !!workOf(h)})),
      {key: "ev", node: finished}, {key: "person", node: owner},
    ];
    const lineOf = (list) => list === finishedList ? "ev" : shown.find((h) => hosts.get(h.key).list === list)?.key;
    const moves = motion.glide(before, cards, homes);
    for (const move of moves) {
      const state = doc.cards.find((c) => c.id === move.id)?.state;
      for (const key of [lineOf(move.from), lineOf(move.to)]) {
        if (key) motion.heat(key, COLOUR[state] || "s-prog", LIGHT_MS);
      }
    }
    motion.wires(main, ends);  // after the glide, so that its lines are marked

    // Moving an element drops its focus.
    if (focused && focused !== document.activeElement && focused.isConnected
        && (board.contains(focused) || strip.contains(focused))) focused.focus({preventScroll: true});
  }

  function factNode(f) {
    const key = factKey(f);
    let node = factNodes.get(key);
    if (!node) {
      node = el("div");
      const when = el("time"), line = el("p");
      when.dateTime = f.at;
      when.textContent = new Date(f.at).toLocaleTimeString([], {hour12: false});
      line.append(`${f.subject} `, el("strong", "", f.link), ` ${f.object}`);
      line.title = line.textContent;
      node.append(when, line);
      if (f.task !== null) {
        node.dataset.task = f.task;
        node.tabIndex = 0;
        node.setAttribute("role", "button");
      }
      factNodes.set(key, node);
    }
    set(node, "className", `lv-fact ${COLOUR[f.state] || ""}`);
    if (f.task !== null) node.setAttribute("aria-pressed", String(follow === f.task));
    return node;
  }

  function drawFacts() {
    if (follow === null) set(factsHead, "textContent", "What just happened");
    else if (factsHead.dataset.task !== String(follow) || !factsHead.firstElementChild) {
      const link = el("a", "", `Task ${follow}`);
      link.href = `/task/${encodeURIComponent(follow)}`;
      factsHead.replaceChildren(link, ", as facts");
      factsHead.dataset.task = follow;
    }
    const keys = new Set(doc.facts.map(factKey));
    for (const key of factNodes.keys()) if (!keys.has(key)) factNodes.delete(key);
    const nodes = doc.facts.filter((f) => follow === null || f.task === follow).map(factNode);
    if (!nodes.length) {
      nodes.push(el("div", "lv-more", follow === null ? "Nothing in the last hour" : "Nothing about it in the last hour"));
    }
    if (phone.matches) {
      const shown = nodes.slice(0, 6);
      if (nodes.length > 6) shown.push(el("div", "lv-more", `+${nodes.length - 6} more`));
      place(factList, shown);
      return;
    }
    place(factList, nodes);
    const more = el("div", "lv-more");
    let hidden = 0;
    while (factList.scrollHeight > factList.clientHeight && factList.children.length > (hidden ? 1 : 0)) {
      if (hidden) more.remove();
      factList.lastElementChild.remove();
      hidden += 1;
      more.textContent = `+${hidden} more`;
      factList.append(more);
    }
  }

  /* ---------- staying current ---------- */
  let timer = 0, busy = false, loadedAt = 0, answeredAt = Date.now(), failed = false, held = 0, returns = 0;

  // A fact that was not there lights the counts it uses and the line it travels along.
  function announce(next) {
    const seen = new Set(doc.facts.map(factKey));
    for (const f of next.facts) {
      if (seen.has(factKey(f))) continue;
      const colour = COLOUR[f.state] || "s-prog";
      for (const kind of f.kinds) lit.set(kind, {colour, until: Date.now() + LIGHT_MS});
      const line = f.kinds.includes("Person") ? "person" : f.state === "done" ? "ev" : f.machine;
      if (line) motion.heat(line, colour, LIGHT_MS);
      setTimeout(drawStrip, LIGHT_MS + 20);
    }
  }

  function apply(next) {
    const glide = !still && !document.hidden;
    const before = glide ? motion.measure(cards, homes) : null;
    if (glide) announce(next);
    else motion.stop();
    doc = next;
    drawStrip();
    draw(before);
    still = document.hidden;
  }

  async function get(url) {
    const response = await fetch(url, {cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS)});
    if (!response.ok) throw new Error(`${url}: ${response.status}`);
    return response.json();  // a redirect to the login page is not JSON and counts as no answer
  }

  async function poll() {
    if (busy || document.hidden) return;
    clearTimeout(timer);
    busy = true;
    try {
      // Cards also go quiet and leave by the clock alone, so the data is loaded every minute whatever the version.
      let load = !doc || failed || Date.now() - loadedAt >= RELOAD_MS;
      if (!load) load = (await get("/live/version")).version !== doc.version;
      // Nothing moves under the pointer: an update waits while a card is hovered, for a few polls at most.
      if (load && doc && !still && held < HELD_POLLS && board.querySelector(".lv-cd:hover")) held += 1;
      else if (load) {
        const asked = returns;
        apply(await get("/live/data"));
        // Asked for before the tab came back: it may lack what changed since, so that appears without movement too.
        const old = asked !== returns;
        still = still || old;
        loadedAt = old ? 0 : Date.now();
        held = 0;
      }
      failed = false;
      answeredAt = Date.now();
    } catch (error) {
      failed = true;
      console.warn("live flow:", error);
    } finally {
      busy = false;
      age();
      if (!document.hidden) timer = setTimeout(poll, POLL_MS);
    }
  }

  function age() {
    const ms = Date.now() - answeredAt, stale = ms > STALE_MS;
    const text = doc ? `updated ${Math.round(ms / 1000)} s ago` : "no data yet";
    set(fresh, "textContent", stale ? `not live · ${text}` : doc ? text : "loading");
    fresh.classList.toggle("lv-stale", stale);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(timer);
      still = true;
      motion.stop();
      return;
    }
    returns += 1;
    loadedAt = 0;  // catch up now
    age();
    poll();
  });
  let resizing = 0;
  window.addEventListener("resize", () => {
    cancelAnimationFrame(resizing);
    resizing = requestAnimationFrame(() => { motion.stop(); draw(); });
  });

  function redraw() { drawStrip(); draw(); }
  function followTask(id) {
    follow = follow === id ? null : id;
    redraw();
  }
  strip.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-kind]");
    if (!button) return;
    pick = pick === button.dataset.kind ? null : button.dataset.kind;
    redraw();
  });
  board.addEventListener("click", (event) => {
    if (event.target.closest("a[href]")) return;
    const node = event.target.closest(".lv-cd[data-id], .lv-fact[data-task]");
    if (node) followTask(Number(node.dataset.id || node.dataset.task));
  });
  board.addEventListener("keydown", (event) => {
    if ((event.key !== "Enter" && event.key !== " ") || !event.target.matches(".lv-fact[data-task]")) return;
    event.preventDefault();
    followTask(Number(event.target.dataset.task));
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || (follow === null && pick === null)) return;
    follow = pick = null;
    redraw();
  });
  setInterval(age, 1000);
  poll();
})();
