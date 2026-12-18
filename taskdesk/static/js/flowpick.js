/* <main agent> now: pick a task arc without hitting its line (tasks 1251, 1255). No inline scripts; server text is only
   ever set as textContent.
   - Pointer anywhere in the arc band (below the main agent's line): the task arc nearest the pointer (within PICK_PX) is
     redrawn on top in its own colour with a soft glow and the other arcs step back a little. A click opens that task;
     Cmd/Ctrl/Shift or middle click opens it in a new tab. Touch: the first tap picks, a second tap on the same arc
     opens it. Tabbing onto an arc picks it too.
   - The task shows in a small tooltip that rides above the main agent's line at the pointer's x (the owner's pick, task 1255), so
     it never covers the arcs or the time axis. Rows of the task list under the chart light their arc on hover (a
     ring marks arcs too small to see); the list itself shows the task, so no tooltip then.
   - A pick lingers LINGER_MS after the pointer leaves its reach, so crossing the gap between two arcs never blinks.
   - The 60 s htmx refresh of #flow-now waits while the pointer, a pinned pick or keyboard focus is on the card (at
     most MAX_SKIPS polls in a row), and runs as soon as they leave, so nothing changes under the pointer. The list's
     "Show all" stays open across refreshes.
   Arcs without a task (CLI runs, subagents) take no part and never catch the pointer (flow.css). State lives on the
   svg element, so the block the poll swaps in (it replaces #flow-now whole) starts clean. */
(function () {
  "use strict";
  if (window.taskdeskFlowPick) { return; }
  window.taskdeskFlowPick = true;

  var PICK_PX = 28;     // how far from an arc the pointer may be, in CSS pixels
  var STEP = 3;         // sampling step along each arc, in viewBox units
  var BAND_PAD = 12;    // viewBox units above the main agent's base line that still count as the arc band
  var LINGER_MS = 180;  // a pick outlives the pointer leaving its reach by this much
  var MAX_SKIPS = 3;    // refreshes held back in a row while the card is in use; the next one runs anyway
  var TASK_HREF = /^\/task\/\d+$/;
  var lastPointer = "mouse";
  var listOpen = false;

  function chartOf(el) {
    return el && el.closest ? el.closest("svg.frail[data-pick-base]") : null;
  }

  function boxOf(el) {
    return el && el.closest ? el.closest(".fcard") : null;
  }

  function chartIn(box) {
    return box ? box.querySelector("svg.frail[data-pick-base]") : null;
  }

  function dist(x0, y0, x1, y1) { return Math.sqrt((x1 - x0) * (x1 - x0) + (y1 - y0) * (y1 - y0)); }

  // Points every ~STEP units along a path drawn with absolute M, C and L only (all flow.py draws), computed from
  // its d attribute: about 50x faster than getPointAtLength. null for any other command.
  function sampleD(d) {
    var tok = d.match(/[A-Za-z]|-?\d*\.?\d+(?:e[-+]?\d+)?/g) || [], i = 0, cmd = "", x = 0, y = 0, pts = [];
    function num() { return parseFloat(tok[i++]); }
    while (i < tok.length) {
      if (/[A-Za-z]/.test(tok[i])) { cmd = tok[i++]; }
      var k, n, t, u;
      if (cmd === "M") {
        x = num(); y = num(); pts.push(x, y); cmd = "L";  // pairs after a moveto are linetos
      } else if (cmd === "L") {
        var lx = num(), ly = num();
        n = Math.max(1, Math.ceil(dist(x, y, lx, ly) / STEP));
        for (k = 1; k <= n; k++) { pts.push(x + (lx - x) * k / n, y + (ly - y) * k / n); }
        x = lx; y = ly;
      } else if (cmd === "C") {
        var x1 = num(), y1 = num(), x2 = num(), y2 = num(), x3 = num(), y3 = num();
        var approx = (dist(x, y, x1, y1) + dist(x1, y1, x2, y2) + dist(x2, y2, x3, y3) + dist(x, y, x3, y3)) / 2;
        n = Math.max(8, Math.ceil(approx * 2 / STEP));  // twice: equal steps in t spread out where the curve is fast
        for (k = 1; k <= n; k++) {
          t = k / n; u = 1 - t;
          pts.push(u * u * u * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * x3,
                   u * u * u * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y3);
        }
        x = x3; y = y3;
      } else {
        return null;
      }
      if (isNaN(x) || isNaN(y)) { return null; }
    }
    return pts.length ? pts : null;
  }

  function sampleDom(path) {
    var len = path.getTotalLength(), pts = [], p;
    for (var s = 0; s < len; s += STEP) { p = path.getPointAtLength(s); pts.push(p.x, p.y); }
    p = path.getPointAtLength(len); pts.push(p.x, p.y);
    return pts;
  }

  // Sample every task arc once per block: a flat list of points per arc, in viewBox units.
  function prepare(svg) {
    if (svg.tdPick) { return svg.tdPick; }
    var arcs = [], byN = {};
    svg.querySelectorAll("a.farc-link").forEach(function (a) {
      var path = a.querySelector("path.farc");
      if (!path || !TASK_HREF.test(a.getAttribute("href") || "")) { return; }
      var arc = { a: a, path: path, pts: sampleD(path.getAttribute("d") || "") || sampleDom(path) };
      arcs.push(arc);
      byN[a.getAttribute("data-arc")] = arc;
      // The tooltip replaces the browser's slow one; the link keeps its name in aria-label.
      var title = a.querySelector("title");
      if (title) { title.remove(); }
    });
    svg.classList.add("pickable");
    svg.tdPick = { arcs: arcs, byN: byN, cur: null, pinned: false, timer: 0,
                   base: parseFloat(svg.getAttribute("data-pick-base")) || 0,
                   spine: parseFloat(svg.getAttribute("data-pick-spine")) || 0 };
    return svg.tdPick;
  }

  function toChart(svg, x, y) {
    var m = svg.getScreenCTM();
    if (!m) { return null; }
    var p = new DOMPoint(x, y).matrixTransform(m.inverse());
    return { x: p.x, y: p.y, scale: m.a || 1 };
  }

  function toScreen(svg, x, y) {
    var p = new DOMPoint(x, y).matrixTransform(svg.getScreenCTM());
    return { x: p.x, y: p.y };
  }

  // The nearest task arc to a point in the arc band, or null. Ties go to the arc drawn later (on top).
  function nearest(st, u) {
    if (!u || u.y < st.base - BAND_PAD) { return null; }
    var lim = PICK_PX / u.scale, bestD = lim * lim, best = null;
    for (var i = 0; i < st.arcs.length; i++) {
      var pts = st.arcs[i].pts;
      for (var j = 0; j < pts.length; j += 2) {
        var dx = pts[j] - u.x, dy = pts[j + 1] - u.y, d = dx * dx + dy * dy;
        if (d <= bestD) { bestD = d; best = st.arcs[i]; }
      }
    }
    return best;
  }

  // Is the point within reach of this arc? A click opens the arc that is lit when it is, so what you see is what
  // you open even where two arcs are about equally near.
  function within(arc, u) {
    var lim = PICK_PX / u.scale, lim2 = lim * lim, pts = arc.pts;
    for (var j = 0; j < pts.length; j += 2) {
      var dx = pts[j] - u.x, dy = pts[j + 1] - u.y;
      if (dx * dx + dy * dy <= lim2) { return true; }
    }
    return false;
  }

  function setLane(el, a) {
    Array.prototype.slice.call(el.classList).forEach(function (c) {
      if (c.indexOf("l-") === 0) { el.classList.remove(c); }
    });
    el.classList.add("l-" + (a.getAttribute("data-colour") || "cli"));
  }

  function fill(el, a) {
    setLane(el, a);
    [["id", "#" + a.getAttribute("data-pick")], ["lane", a.getAttribute("data-lane")],
     ["name", a.getAttribute("data-name")], ["when", a.getAttribute("data-when")]].forEach(function (kv) {
      var t = el.querySelector('[data-k="' + kv[0] + '"]');
      if (t) { t.textContent = kv[1] || ""; }
    });
  }

  // The tooltip rides just above the main agent's line (clear of the ECG blips), centred on the pointer's x.
  function placeTip(svg, card, x) {
    var box = boxOf(svg);
    if (!box) { return; }
    var r = box.getBoundingClientRect(), w = card.offsetWidth, h = card.offsetHeight;
    var line = toScreen(svg, 0, svg.tdPick.spine - 26).y;
    var left = Math.max(8, Math.min(x - r.left - w / 2, r.width - w - 8));
    card.style.transform = "translate(" + Math.round(left) + "px," + Math.round(line - r.top - h) + "px)";
  }

  function show(svg, arc, x) {
    var st = svg.tdPick, box = boxOf(svg);
    window.clearTimeout(st.timer);
    st.timer = 0;
    var card = box && box.querySelector("[data-pick-card]");
    if (st.cur !== arc) {
      st.cur = arc;
      var a = arc.a, hi = svg.querySelector("[data-pick-hi]");
      if (hi) {
        var d = arc.path.getAttribute("d");
        hi.querySelectorAll("path").forEach(function (p) { p.setAttribute("d", d); });
        setLane(hi, a);
        hi.classList.toggle("open", arc.path.classList.contains("open"));
        // An arc only a few units wide (a run of a minute or two) gets a ring around its deepest point.
        var pts = arc.pts, lo = 1, minX = pts[0], maxX = pts[0];
        for (var j = 0; j < pts.length; j += 2) {
          if (pts[j + 1] > pts[lo]) { lo = j + 1; }
          minX = Math.min(minX, pts[j]); maxX = Math.max(maxX, pts[j]);
        }
        var ring = hi.querySelector(".fpick-ring");
        if (ring) { ring.setAttribute("cx", pts[lo - 1]); ring.setAttribute("cy", pts[lo]); }
        hi.classList.toggle("small", maxX - minX < 14);
        hi.classList.add("on");
      }
      svg.classList.add("picking");
      if (card) { fill(card, a); }
      if (box) {
        box.querySelectorAll(".fprow.on").forEach(function (r) { r.classList.remove("on"); });
        var row = box.querySelector('.fprow[data-arc="' + a.getAttribute("data-arc") + '"]');
        if (row) { row.classList.add("on"); }
      }
    }
    if (card && x !== null && x !== undefined) {
      placeTip(svg, card, x);
      card.classList.add("on");
    } else if (card) {
      card.classList.remove("on");
    }
  }

  function hide(svg, now) {
    var st = svg && svg.tdPick;
    if (!st || !st.cur) { return; }
    if (!now) {
      if (!st.timer) { st.timer = window.setTimeout(function () { st.timer = 0; hide(svg, true); }, LINGER_MS); }
      return;
    }
    window.clearTimeout(st.timer);
    st.timer = 0;
    st.cur = null;
    st.pinned = false;
    svg.classList.remove("picking");
    var hi = svg.querySelector("[data-pick-hi]");
    if (hi) { hi.classList.remove("on"); }
    var box = boxOf(svg);
    if (box) {
      box.querySelectorAll("[data-pick-card], .fprow.on").forEach(function (el) {
        el.classList.remove("on");
      });
    }
  }

  function open(arc, ev) {
    var href = arc.a.getAttribute("href") || "";
    if (!TASK_HREF.test(href)) { return; }
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button === 1) {
      window.open(href, "_blank", "noopener");
    } else {
      window.location.assign(href);
    }
  }

  /* ---------- the live refresh waits while the card is in use ---------- */
  // Keyboard focus only: a link focused by a mouse click (say a Cmd-click into a new tab) must not freeze the chart.
  function busy(svg, left) {
    var box = boxOf(svg), st = svg.tdPick, f = document.activeElement;
    if (!box || (svg.tdSkips || 0) >= MAX_SKIPS) { return false; }
    return (!left && box.matches(":hover")) || !!(st && st.pinned) ||
      !!(f && box.contains(f) && f.matches(":focus-visible"));
  }

  function catchUp(svg, left) {
    if (!svg.tdMissed || busy(svg, left) || !window.htmx) { return; }
    svg.tdMissed = false;
    var block = svg.closest("#flow-now");
    // With only a source, htmx takes the target and the swap from the block's own hx-* attributes.
    if (block) { window.htmx.ajax("GET", block.getAttribute("hx-get"), { source: block }); }
  }

  document.addEventListener("htmx:beforeRequest", function (ev) {
    var elt = ev.detail && ev.detail.elt;
    if (!elt || elt.id !== "flow-now") { return; }
    var svg = elt.querySelector("svg.frail[data-pick-base]");
    if (svg && busy(svg, false)) {
      ev.preventDefault();
      svg.tdMissed = true;
      svg.tdSkips = (svg.tdSkips || 0) + 1;
    }
  });

  document.addEventListener("htmx:beforeSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (t && t.id === "flow-now") { listOpen = !!t.querySelector(".fplist details[open]"); }
  });

  document.addEventListener("htmx:afterSettle", function () {
    var d = document.querySelector("#flow-now .fplist details");
    if (d && listOpen) { d.open = true; }
  });

  /* ---------- pointer ---------- */
  document.addEventListener("pointerdown", function (ev) { lastPointer = ev.pointerType || "mouse"; }, true);

  document.addEventListener("pointermove", function (ev) {
    if (ev.pointerType === "touch") { return; }
    var svg = chartOf(ev.target);
    if (!svg) { return; }
    var arc = nearest(prepare(svg), toChart(svg, ev.clientX, ev.clientY));
    if (arc) { show(svg, arc, ev.clientX); } else { hide(svg, false); }
  });

  // A row of the hand-off list picks its arc while the pointer is on it.
  document.addEventListener("pointerover", function (ev) {
    var row = ev.target.closest && ev.target.closest(".fprow[data-arc]");
    var svg = row && chartIn(boxOf(row));
    if (!svg) { return; }
    var arc = prepare(svg).byN[row.getAttribute("data-arc")];
    if (arc) { show(svg, arc, null); }
  });

  document.addEventListener("pointerout", function (ev) {
    if (ev.pointerType === "touch") { return; }
    var t = ev.target, to = ev.relatedTarget;
    var row = t.closest && t.closest(".fprow[data-arc]");
    if (row && !(to && row.contains(to))) {
      var rs = chartIn(boxOf(row));
      if (rs) { hide(rs, true); }
    }
    var svg = chartOf(t);
    if (svg && !(to && svg.contains(to))) { hide(svg, true); }
    var box = boxOf(t);
    if (box && !(to && box.contains(to))) {
      var bs = chartIn(box);
      if (bs) { catchUp(bs, true); }
    }
  });

  document.addEventListener("click", function (ev) {
    var svg = chartOf(ev.target);
    if (!svg) {
      // A tap elsewhere drops a pick pinned by touch.
      document.querySelectorAll("svg.frail.picking").forEach(function (s) {
        if (s.tdPick && s.tdPick.pinned) { hide(s, true); catchUp(s, true); }
      });
      return;
    }
    var st = prepare(svg);
    var u = toChart(svg, ev.clientX, ev.clientY);
    if (!u || u.y < st.base - BAND_PAD) { return; }  // the rows above (comment dots) keep their own links
    var arc = st.cur && within(st.cur, u) ? st.cur : nearest(st, u);
    if (lastPointer === "touch") {
      ev.preventDefault();
      if (arc && st.pinned && st.cur === arc) { open(arc, ev); return; }
      if (!arc) { hide(svg, true); catchUp(svg, true); return; }
      show(svg, arc, ev.clientX);
      st.pinned = true;
      return;
    }
    if (arc) {
      ev.preventDefault();
      open(arc, ev);
    }
  });

  document.addEventListener("auxclick", function (ev) {
    if (ev.button !== 1) { return; }
    var svg = chartOf(ev.target);
    if (!svg) { return; }
    var st = prepare(svg), u = toChart(svg, ev.clientX, ev.clientY);
    var arc = u && st.cur && within(st.cur, u) ? st.cur : nearest(st, u);
    if (arc) {
      ev.preventDefault();
      open(arc, ev);
    }
  });

  /* ---------- keyboard ---------- */
  document.addEventListener("focusin", function (ev) {
    var link = ev.target.closest && ev.target.closest("a.farc-link, .fprow[data-arc]");
    var svg = link && chartIn(boxOf(link));
    if (!svg || !link.matches(":focus-visible")) { return; }
    var arc = prepare(svg).byN[link.getAttribute("data-arc")];
    if (!arc) { return; }
    var mid = toScreen(svg, arc.pts[Math.floor(arc.pts.length / 4) * 2], 0);
    show(svg, arc, mid.x);
  });

  document.addEventListener("focusout", function (ev) {
    var box = boxOf(ev.target), svg = chartIn(box);
    if (!svg || (ev.relatedTarget && box.contains(ev.relatedTarget))) { return; }
    hide(svg, true);
    window.setTimeout(function () { catchUp(svg, false); }, 0);
  });
})();
