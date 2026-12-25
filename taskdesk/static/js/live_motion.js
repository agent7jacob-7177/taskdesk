/* Live flow motion (task 2459): cards that glide between boxes and the lines between the boxes. live.js calls it around
   each draw: measure() before anything changes, glide() after all lists are filled, wires() for the lines. */
window.lvMotion = (page, board) => {
  "use strict";
  const GLIDE_MS = 1000, STAGGER_MS = 160, BULGE = 34, ALL_STARTED_MS = 800, WIDEST = 170;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const narrow = window.matchMedia("(max-width: 1099.98px)");

  const layer = document.createElement("div");  // above the board: a list hides its overflow, so a copy travels here
  layer.className = "lv-layer";
  page.append(layer);
  const flying = new Map();  // task id -> {ghost, node}

  // Relative to the board, so that the page moving as a whole is no movement.
  function rect(node) {
    const o = board.getBoundingClientRect(), r = node.getBoundingClientRect();
    return {x: r.left - o.left, y: r.top - o.top, w: r.width, h: r.height};
  }

  function land(id) {
    const flight = flying.get(id);
    if (!flight) return;
    flying.delete(id);
    flight.ghost.remove();
    delete flight.node.dataset.away;
  }
  function stop() { for (const id of [...flying.keys()]) land(id); }

  // Where every card is now; one hidden under "+N more" is where that line is.
  function measure(cards, homes) {
    if (reduced.matches) return null;
    const before = new Map();
    for (const [id, list] of homes) {
      const node = cards.get(id);
      if (!node) continue;
      const flight = flying.get(id);
      const shown = !!flight || node.isConnected;
      const at = flight ? flight.ghost : node.isConnected ? node : list.more;
      if (at.isConnected) before.set(id, {list, shown, rect: rect(at)});
    }
    return before;
  }

  // One card's way. `turn` of `all` keeps cards of the same update apart: each starts later and swings further to the
  // left of its direction, so cards going opposite ways pass on opposite sides. Many cards share the same spread.
  function fly(id, node, from, to, list, turn, all) {
    const ghost = node.cloneNode(true);
    delete ghost.dataset.id;
    delete ghost.dataset.away;
    ghost.dataset.ghost = id;
    ghost.classList.add("lv-ghost");
    ghost.classList.toggle("lv-two", list.node.classList.contains("lv-two"));
    ghost.setAttribute("aria-hidden", "true");
    ghost.inert = true;
    const o = board.getBoundingClientRect(), p = page.getBoundingClientRect();
    Object.assign(ghost.style, {left: `${o.left - p.left + to.rect.x}px`, top: `${o.top - p.top + to.rect.y}px`,
      width: `${to.rect.w}px`, height: `${to.rect.h}px`});
    layer.append(ghost);
    if (to.shown) node.dataset.away = "";
    flying.set(id, {ghost, node});

    const dx = from.rect.x - to.rect.x, dy = from.rect.y - to.rect.y, far = Math.hypot(dx, dy) || 1;
    const others = Math.max(1, all - 1), swing = turn * Math.min(BULGE, WIDEST / others), sx = -dy / far * swing, sy = dx / far * swing;
    const timing = {duration: GLIDE_MS, delay: turn * Math.min(STAGGER_MS, ALL_STARTED_MS / others), easing: "ease-in-out", fill: "both"};
    const way = ghost.animate([
      {transform: `translate(${dx}px, ${dy}px)`, width: `${from.rect.w}px`, height: `${from.rect.h}px`},
      {transform: `translate(${dx / 2 + sx}px, ${dy / 2 + sy}px)`},
      {transform: "translate(0, 0)", width: `${to.rect.w}px`, height: `${to.rect.h}px`},
    ], timing);
    // Out of "+N more" it appears on the way (and waits unseen), into it it fades out.
    if (!from.shown) ghost.animate([{opacity: 0}, {opacity: 1, offset: .25}, {opacity: 1}], timing);
    if (!to.shown) ghost.animate([{opacity: 1}, {opacity: 1, offset: .75}, {opacity: 0}], timing);
    way.finished.then(() => { if (flying.get(id)?.ghost === ghost) land(id); }, () => {});
  }

  // Starts a glide for every card whose box changed; returns {id, from, to} (lists) of each.
  function glide(before, cards, homes) {
    for (const [id, flight] of flying) if (cards.get(id) !== flight.node) land(id);
    if (!before) return [];
    const movers = [];
    for (const [id, old] of before) {
      const list = homes.get(id), node = cards.get(id);
      if (!list || !node || list === old.list) continue;
      movers.push({id, node, list, old});
    }
    movers.sort((a, b) => a.old.rect.y - b.old.rect.y || a.old.rect.x - b.old.rect.x || a.id - b.id);
    movers.forEach((m) => land(m.id));  // first, so that no card is measured while another copy still hides it
    const flights = [];
    for (const {id, node, list, old} of movers) {
      const shown = node.isConnected, end = shown ? node : list.more;
      if ((!shown && !old.shown) || !end.isConnected) continue;  // "+N more" to "+N more": nothing to see
      flights.push([id, node, old, {shown, rect: rect(end)}, list]);
    }
    flights.forEach((flight, turn) => fly(...flight, turn, flights.length));
    return movers.map((m) => ({id: m.id, from: m.old.list, to: m.list}));
  }

  /* ---------- lines ---------- */
  // The template's svg, moved behind the columns: live.css counts them with nth-child.
  const svg = board.querySelector(".lv-wires");
  board.append(svg);
  const paths = new Map();  // line key -> path
  const hot = new Map();    // line key -> {colour, until}: something is moving along it
  let working = new Set(), cooling = 0;

  function paint() {
    const now = Date.now();
    let next = Infinity;
    for (const [key, path] of paths) {
      let entry = hot.get(key);
      if (entry && entry.until <= now) { hot.delete(key); entry = null; }
      if (entry) next = Math.min(next, entry.until);
      const colour = entry ? entry.colour : working.has(key) ? "s-prog" : "";
      path.setAttribute("class", colour ? `lv-wire lv-hot ${colour}` : "lv-wire");
    }
    clearTimeout(cooling);
    if (next < Infinity) cooling = setTimeout(paint, next - now + 20);
  }

  function heat(key, colour, ms) { hot.set(key, {colour, until: Date.now() + ms}); }

  // ends: {key, node, working} per box that has a line to the main lane's box; key "person" is the box above it.
  function wires(main, ends) {
    working = new Set(ends.filter((e) => e.working).map((e) => e.key));
    const keys = new Set(narrow.matches ? [] : ends.map((e) => e.key));
    for (const [key, path] of paths) if (!keys.has(key)) { path.remove(); paths.delete(key); }
    if (!keys.size) return;
    const m = rect(main), curve = (a, b, c, d) => `M${a} ${b}C${(a + c) / 2} ${b} ${(a + c) / 2} ${d} ${c} ${d}`;
    for (const {key, node} of ends) {
      let path = paths.get(key);
      if (!path) {
        path = document.createElementNS(svg.namespaceURI, "path");
        path.dataset.line = key;
        svg.append(path);
        paths.set(key, path);
      }
      const b = rect(node), mid = b.y + b.h / 2;
      let d;
      if (key === "person") d = `M${m.x + m.w / 2} ${b.y + b.h}V${m.y}`;
      else if (b.x < m.x) d = curve(b.x + b.w, mid, m.x, m.y + m.h / 2);
      else d = curve(m.x + m.w, m.y + (key === "ev" ? m.h / 2 + 40 : 70), b.x, mid);
      path.setAttribute("d", d);
    }
    paint();
  }

  return {measure, glide, stop, wires, heat};
};
