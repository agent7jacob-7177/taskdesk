/* Live flow (task 2456, docs/LIVE.md): counts, machine boxes, the person's box, the main lane, finished work, facts.
   Every text from the database goes in with textContent. A card element is made once per task id and moved between
   boxes, never rebuilt (task 2459 animates that move). */
(() => {
  "use strict";
  const POLL_MS = 2000, RELOAD_MS = 60000, STALE_MS = 30000, TIMEOUT_MS = 10000;
  const CARD = 24, TWO = 37, GAP = 4, MORE = 16, HEADING = 29;  // px, as in live.css
  const COLOUR = {waiting: "s-hold", running: "s-prog", blocked: "s-prob", review: "s-todo", done: "s-done", needs: "s-needs"};
  const SUB = {Person: "to do", Project: "active", Task: "running", Lane: "busy", Agent: "agents", Worker: "working",
    Model: "in use", Resource: "leased", Evidence: "pull requests"};

  const board = document.getElementById("lv-board");
  const strip = document.getElementById("lv-strip");
  const fresh = document.getElementById("lv-fresh");
  if (!board || !strip || !fresh) return;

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
  const titles = (list) => list.map((c) => `#${c.id} ${c.title}`).join("\n");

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
  facts.append(el("h2", "lv-facts-head", "What just happened"), factList);
  columns[3].append(facts);

  const hosts = new Map();  // host key -> its box
  const drawn = new Set();  // hosts that have a box; once drawn a box stays, so the others keep their size
  const cards = new Map();  // task id -> card element
  let doc = null;

  /* ---------- cards ---------- */
  function card(c) {
    let node = cards.get(c.id);
    if (!node) {
      node = el("div");
      node.dataset.id = c.id;
      node.append(el("b", "lv-id", `#${c.id}`), el("span", "lv-title"), el("a", "lv-extra"));
      cards.set(c.id, node);
    }
    const [, title, extra] = node.children;
    set(node, "className", `lv-cd ${COLOUR[c.state]}`);
    set(node, "title", `#${c.id} ${c.title}`);
    set(title, "textContent", c.title);
    let text = "";
    if (c.state === "done") text = (c.evidence || "").replace(" PR #", " #");
    else if (c.state === "blocked") text = "blocked";
    else if (c.state === "running" && c.model) text = c.model[0].toUpperCase() + c.model.slice(1);
    set(extra, "textContent", text);
    if (c.state === "done" && /^https?:\/\//.test(c.url || "")) {
      extra.setAttribute("href", c.url);
      extra.setAttribute("rel", "noopener noreferrer");
      extra.setAttribute("target", "_blank");
    } else extra.removeAttribute("href");
    return node;
  }

  // As many cards as the list is high, on two lines when all of them fit that way; the rest is "+N more".
  function fill(list, items) {
    const room = list.node.clientHeight, n = items.length;
    const two = n * (TWO + GAP) - GAP <= room;
    let shown = n;
    if (!two && n * (CARD + GAP) - GAP > room) shown = Math.max(0, Math.floor((room - MORE) / (CARD + GAP)));
    list.node.classList.toggle("lv-two", two);
    const nodes = items.slice(0, shown).map(card);
    if (shown < n) {
      set(list.more, "textContent", `+${n - shown} more`);
      set(list.more, "title", titles(items.slice(shown)));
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
  function drawStrip() {
    const nodes = doc.strip.map((entry, i) => {
      let node = strip.children[i];
      if (!node) {
        node = el("li");
        node.append(el("span"), el("b"), el("small"));
      }
      let sub = SUB[entry.kind] || "";
      if (entry.kind === "Host") sub = `of ${entry.of} busy`;
      if (entry.kind === "Rule") sub = entry.broken.length ? `broken: ${entry.broken.join(", ")}` : "none broken";
      const [kind, value, small] = node.children;
      set(node, "className", entry.kind === "Rule" && entry.value ? "lv-count s-prob" : "lv-count");
      set(kind, "textContent", entry.kind);
      set(value, "textContent", String(entry.value));
      set(small, "textContent", sub);
      set(node, "title", entry.kind === "Rule"
        ? doc.rules.map((r) => `${r.rule} ${r.title}: ${r.detail}`).join("\n") || sub
        : `${entry.kind}: ${entry.value} ${sub}`);
      return node;
    });
    place(strip, nodes);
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
    const half = Math.ceil(nodes.length / 2);
    place(columns[0], nodes.slice(0, half));
    place(columns[2], [...nodes.slice(half), finished]);
    board.style.setProperty("--lv-rows", String(Math.max(3, half, nodes.length - half + 2)));
    return shown;
  }

  function drawOwner() {
    const people = doc.people;
    const names = [...new Set(people.map((p) => p.person))];
    const newest = people.reduce((a, b) => (!a || (b.since || "") > (a.since || "") ? b : a), null);
    set(ownerHead.name, "textContent", names.length === 1 ? names[0] : "People");
    set(ownerHead.note, "textContent", people.length ? `${people.length} to do` : "nothing to do");
    set(latest, "textContent", newest ? `Newest: #${newest.id} ${newest.title}` : "");
    set(latest, "title", titles(people));
    owner.classList.toggle("lv-on", people.length > 0);
  }

  function draw() {
    if (!doc) return;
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
      set(box.note, "textContent", `${h.running ? `${h.running} running` : "idle"} · ${h.role || ""}`);
      set(box.note, "title", h.role || "");
      const leased = h.leased.filter((lease) => lease.kind !== "model");  // a loaded local model is no work
      box.dot.classList.toggle("lv-up", h.running > 0 || leased.length > 0);
      box.box.classList.toggle("lv-on", h.running > 0);
      const chips = [];
      const quiet = here.filter((c) => c.quiet);
      if (quiet.length) {
        const chip = el("span", "lv-chip", `${quiet.length} quiet`);
        chip.title = titles(quiet);
        chips.push(chip);
      }
      for (const lease of leased) {
        const chip = el("span", "lv-chip s-needs", lease.kind);
        chip.title = `${lease.resource} leased by ${lease.agent}`;
        chips.push(chip);
      }
      box.chips.replaceChildren(...chips);
      box.chips.hidden = !chips.length;
      fill(box.list, here.filter((c) => !c.quiet));
    }
    // Set every share before measuring any list.
    const sections = [[waiting, wait], [review, awake], [unplaced, lost.filter((c) => !c.quiet)]];
    for (const [part, items] of sections) {
      const n = items.length, least = n > 1 ? CARD + GAP + MORE : n * CARD;  // one card, and "+N more" under it
      part.node.style.flexGrow = String(Math.max(1, n));
      part.node.style.flexBasis = `${HEADING + least}px`;
    }
    for (const [part, items] of sections) fill(part.list, items);
    fill(finishedList, done);
    drawFacts();
  }

  function drawFacts() {
    const nodes = doc.facts.map((f) => {
      const node = el("div", `lv-fact ${COLOUR[f.state] || ""}`), when = el("time"), line = el("p");
      when.dateTime = f.at;
      when.textContent = new Date(f.at).toLocaleTimeString([], {hour12: false});
      line.append(`${f.subject} `, el("strong", "", f.link), ` ${f.object}`);
      line.title = line.textContent;
      node.append(when, line);
      return node;
    });
    if (!nodes.length) nodes.push(el("div", "lv-more", "Nothing in the last hour"));
    factList.replaceChildren(...nodes);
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
  let timer = 0, busy = false, loadedAt = 0, answeredAt = Date.now(), failed = false;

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
      if (load) {
        const next = await get("/live/data");
        doc = next;
        loadedAt = Date.now();
        drawStrip();
        draw();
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
    if (document.hidden) { clearTimeout(timer); return; }
    loadedAt = 0;  // catch up now
    age();
    poll();
  });
  let resizing = 0;
  window.addEventListener("resize", () => {
    cancelAnimationFrame(resizing);
    resizing = requestAnimationFrame(draw);
  });
  setInterval(age, 1000);
  poll();
})();
