/* Live flow wall motion (task 2497, docs/LIVE.md): cards that glide to their new box and the lines from the main lane's
   box to the machines and to finished work. The wall's own small version of live_motion.js, for TV browsers that can be
   years old (see live_wall.js). live_wall.js calls it around each draw: measure() before anything changes, glide()
   after the columns are filled, then wires(). `homes` is task id -> {box: list key, more: its "+N more" or null}. */
window.lwMotion = function (stage) {
  "use strict";
  var GLIDE_MS = 1500, STAGGER_MS = 160, ALL_STARTED_MS = 800, BULGE_VH = 3.6, WIDEST_VH = 16;
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");

  var svg = stage.querySelector(".lw-wires");  // in the template, before the board, so the boxes lie on the lines
  var layer = document.createElement("div");  // above the board: a column hides its overflow, so a copy travels here
  layer.className = "lw-layer";
  layer.setAttribute("aria-hidden", "true");
  stage.appendChild(layer);
  var flying = {};  // task id -> {ghost, node}

  function unit() { return Math.min(window.innerHeight, window.innerWidth * 9 / 16) / 100; }  // --u in live_wall.css

  // Relative to the stage, so that the burn-in shift is no movement.
  function rect(node) {
    var o = stage.getBoundingClientRect(), r = node.getBoundingClientRect();
    return {x: r.left - o.left, y: r.top - o.top, w: r.width, h: r.height};
  }

  function land(id) {
    var flight = flying[id];
    if (!flight) return;
    delete flying[id];
    layer.removeChild(flight.ghost);
    flight.node.removeAttribute("data-away");
  }
  function stop() { Object.keys(flying).forEach(land); }

  // Where every card is now; one hidden under "+N more" is where that line is.
  function measure(homes, cards) {
    if (reduced.matches || !layer.animate) return null;
    var before = {};
    Object.keys(homes).forEach(function (id) {
      var node = cards[id];
      if (!node) return;
      var shown = !!flying[id] || stage.contains(node);
      var at = flying[id] ? flying[id].ghost : shown ? node : homes[id].more;
      if (at && stage.contains(at)) before[id] = {box: homes[id].box, shown: shown, rect: rect(at)};
    });
    return before;
  }

  // One card's way. Cards of the same update start one after the other and swing apart, so that they do not travel
  // stacked.
  function fly(move, turn, all) {
    var id = move.id, node = move.node, from = move.from, to = move.to;
    var ghost = node.cloneNode(true);
    ghost.removeAttribute("data-id");
    ghost.removeAttribute("data-away");
    ghost.setAttribute("data-ghost", id);
    var two = to.end.parentNode.classList.contains("lw-two");
    ghost.setAttribute("class", node.className + " lw-ghost" + (two ? " lw-two" : ""));
    ghost.style.left = to.rect.x + "px";
    ghost.style.top = to.rect.y + "px";
    ghost.style.width = to.rect.w + "px";
    ghost.style.height = to.rect.h + "px";
    ghost.style.margin = "0";
    layer.appendChild(ghost);
    if (to.shown) node.setAttribute("data-away", "");
    flying[id] = {ghost: ghost, node: node};

    var dx = from.rect.x - to.rect.x, dy = from.rect.y - to.rect.y, far = Math.sqrt(dx * dx + dy * dy) || 1;
    var others = Math.max(1, all - 1), vh = unit();
    var swing = turn * vh * Math.min(BULGE_VH, WIDEST_VH / others);
    var sx = -dy / far * swing, sy = dx / far * swing;
    var timing = {duration: GLIDE_MS, delay: turn * Math.min(STAGGER_MS, ALL_STARTED_MS / others),
      easing: "ease-in-out", fill: "both"};
    var way = ghost.animate([
      {transform: "translate(" + dx + "px, " + dy + "px)", width: from.rect.w + "px", height: from.rect.h + "px"},
      {transform: "translate(" + (dx / 2 + sx) + "px, " + (dy / 2 + sy) + "px)"},
      {transform: "translate(0px, 0px)", width: to.rect.w + "px", height: to.rect.h + "px"}
    ], timing);
    // Out of "+N more" it appears on the way, into it it fades out.
    if (!from.shown) ghost.animate([{opacity: 0}, {opacity: 1, offset: 0.25}, {opacity: 1}], timing);
    if (!to.shown) ghost.animate([{opacity: 1}, {opacity: 1, offset: 0.75}, {opacity: 0}], timing);
    way.onfinish = function () { if (flying[id] && flying[id].ghost === ghost) land(id); };
  }

  // Starts a glide for every card whose box changed; returns {id, from, to} (list keys) of each.
  function glide(before, homes, cards) {
    Object.keys(flying).forEach(function (id) { if (!homes[id] || cards[id] !== flying[id].node) land(id); });
    if (!before) return [];
    var movers = [];
    Object.keys(before).forEach(function (id) {
      if (homes[id] && cards[id] && homes[id].box !== before[id].box) {
        movers.push({id: id, node: cards[id], from: before[id]});
      }
    });
    movers.sort(function (a, b) {
      return a.from.rect.y - b.from.rect.y || a.from.rect.x - b.from.rect.x || a.id - b.id;
    });
    movers.forEach(function (m) { land(m.id); });  // first, so that no card is measured while its copy still hides it
    var flights = movers.filter(function (m) {
      var shown = stage.contains(m.node), end = shown ? m.node : homes[m.id].more;
      if ((!shown && !m.from.shown) || !end) return false;  // "+N more" to "+N more": nothing to see
      m.to = {shown: shown, end: end, rect: rect(end)};
      return true;
    });
    flights.forEach(function (m, turn) { fly(m, turn, flights.length); });
    return movers.map(function (m) { return {id: m.id, from: m.from.box, to: homes[m.id].box}; });
  }

  /* ---------- lines ---------- */
  var paths = {};  // line key -> path
  var hot = {};    // line key -> {colour, until}: a card has just moved along it
  var working = {}, cooling = 0;

  function paint() {
    var now = Date.now(), next = Infinity;
    window.clearTimeout(cooling);
    Object.keys(paths).forEach(function (key) {
      if (hot[key] && hot[key].until <= now) delete hot[key];
      if (hot[key]) next = Math.min(next, hot[key].until);
      var colour = hot[key] ? hot[key].colour : working[key] ? "s-prog" : "";
      paths[key].setAttribute("class", colour ? "lw-wire lw-hot " + colour : "lw-wire");
    });
    if (next < Infinity) cooling = window.setTimeout(paint, next - now + 20);
  }

  function heat(key, colour, ms) { hot[key] = {colour: colour, until: Date.now() + ms}; }

  // Every box with data-line gets a line to the box whose data-line is "main"; a working machine's box is s-prog.
  function wires() {
    var main = stage.querySelector('[data-line="main"]');
    var seen = {}, sides = [0, 0];
    working = {};
    var boxes = main ? Array.prototype.slice.call(stage.querySelectorAll("[data-line]")) : [];
    var m = main ? rect(main) : null, vh = unit();
    boxes.forEach(function (box) {
      if (box === main) return;
      var key = box.getAttribute("data-line"), b = rect(box);
      var left = b.x < m.x, side = left ? 0 : 1;
      var near = b.y + Math.min(b.h / 2, 30 * vh);
      var far = Math.min(m.y + (6 + 3 * sides[side]++) * vh, m.y + m.h - 2 * vh);
      var x1 = left ? b.x + b.w : m.x + m.w, y1 = left ? near : far;
      var x2 = left ? m.x : b.x, y2 = left ? far : near;
      var path = paths[key];
      if (!path) {
        path = paths[key] = document.createElementNS(svg.namespaceURI, "path");
        path.setAttribute("data-wire", key);
        svg.appendChild(path);
      }
      path.setAttribute("d", "M" + x1 + " " + y1 + "C" + (x1 + x2) / 2 + " " + y1 + " " + (x1 + x2) / 2 + " " + y2 +
        " " + x2 + " " + y2);
      seen[key] = true;
      if (box.classList.contains("s-prog")) working[key] = true;
    });
    Object.keys(paths).forEach(function (key) {
      if (!seen[key]) {
        svg.removeChild(paths[key]);
        delete paths[key];
      }
    });
    paint();
  }

  return {measure: measure, glide: glide, stop: stop, heat: heat, wires: wires};
};
