/* Board screen (task 3.2, B6), deferred after htmx and app.js. Read-only since task 973.
   - filters: one-line Filter menu + removable active chips; project changes update the phase options
   - live refresh: #columns polls every 10 s; polls pause while an overlay is open or the tab is hidden;
     each column and the page keep their scroll position, the open panel stays open, and focus inside #columns
     is restored after a swap.
   Server text is only ever set with textContent. */
(function () {
  "use strict";

  var missedPoll = false;
  var scrolls = {};          // column key -> scrollTop
  var winScroll = null;      // { x, y } during a swap
  var boardScroll = 0;       // .board scrollLeft
  var lanesScroll = 0;       // .lanes scrollLeft
  var pendingFocus = null;   // focus target inside #columns across swap
  var lastRefresh = Date.now();

  function columns() { return document.getElementById("columns"); }
  function filterForm() { return document.getElementById("filters"); }

  function overlayOpen() {
    return ["dialog", "panel"].some(function (id) {
      var el = document.getElementById(id);
      return el && el.firstElementChild !== null;
    });
  }

  function paused() { return overlayOpen() || document.hidden; }

  function refresh() {
    missedPoll = false;
    document.body.dispatchEvent(new CustomEvent("task-changed"));
  }

  /* ---------- live refresh ---------- */
  document.addEventListener("htmx:confirm", function (ev) {
    var d = ev.detail || {};
    if (!d.elt || d.elt.id !== "columns") { return; }
    var trig = d.triggeringEvent;
    var isPoll = !trig || trig.type === "hx:poll:trigger";
    if (isPoll && paused()) {
      ev.preventDefault();
      missedPoll = true;
    }
  });

  function resumeIfMissed() {
    if (missedPoll && !paused()) { refresh(); }
  }

  document.addEventListener("visibilitychange", resumeIfMissed);
  document.addEventListener("overlay-closed", function () { window.setTimeout(resumeIfMissed, 0); });

  function describeFocus(root) {
    var el = document.activeElement;
    if (!el || !root || !root.contains(el)) { return null; }
    var taskEl = el.closest("[data-id]");
    if (taskEl) { return { kind: "task", id: taskEl.getAttribute("data-id") }; }
    var qEl = el.closest("[data-question]");
    if (qEl) { return { kind: "question", id: qEl.getAttribute("data-question") }; }
    var holdEl = el.closest("[data-hold]");
    if (holdEl) { return { kind: "hold", hold: holdEl.getAttribute("data-hold") }; }
    if (el.closest("[data-done-link]")) { return { kind: "done" }; }
    var moreCol = el.closest(".more") && el.closest(".col[data-key]");
    if (moreCol) { return { kind: "more", key: moreCol.getAttribute("data-key") }; }
    return null;
  }

  function restoreFocus(root) {
    if (!pendingFocus || !root) { pendingFocus = null; return; }
    var f = pendingFocus;
    pendingFocus = null;
    var target = null;
    if (f.kind === "task") {
      target = root.querySelector('.card[data-id="' + f.id + '"] a.t') ||
               root.querySelector('[data-id="' + f.id + '"]');
    } else if (f.kind === "question") {
      target = root.querySelector('[data-question="' + f.id + '"] a.t');
    } else if (f.kind === "hold") {
      target = root.querySelector('[data-hold="' + f.hold + '"]');
    } else if (f.kind === "done") {
      target = root.querySelector("[data-done-link]");
    } else if (f.kind === "more") {
      target = root.querySelector('.col[data-key="' + f.key + '"] .more');
    }
    if (target && target.focus) { target.focus({ preventScroll: true }); }
  }

  function saveScrolls() {
    var root = columns();
    if (!root) { return; }
    winScroll = { x: window.scrollX, y: window.scrollY };
    var board = root.querySelector(".board");
    boardScroll = board ? board.scrollLeft : 0;
    root.querySelectorAll(".cards[data-key]").forEach(function (list) {
      scrolls[list.getAttribute("data-key")] = list.scrollTop;
    });
    var lanes = root.querySelector(".lanes");
    lanesScroll = lanes ? lanes.scrollLeft : 0;
  }

  function restoreScrolls() {
    var root = columns();
    if (!root) { return; }
    root.querySelectorAll(".cards[data-key]").forEach(function (list) {
      var top = scrolls[list.getAttribute("data-key")];
      if (top) { list.scrollTop = top; }
    });
    var board = root.querySelector(".board");
    if (board && boardScroll) { board.scrollLeft = boardScroll; }
    var lanes = root.querySelector(".lanes");
    if (lanes && lanesScroll) { lanes.scrollLeft = lanesScroll; }
    if (winScroll) {
      window.scrollTo(winScroll.x, winScroll.y);
      winScroll = null;
    }
  }

  document.addEventListener("htmx:beforeSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (t && t.id === "columns") {
      pendingFocus = describeFocus(t);
      saveScrolls();
      // Cards play their entrance only on the first load: a refresh every 10 s must not make the board flicker.
      document.body.classList.add("board-refreshed");
    }
  });

  function afterColumnsSwap() {
    var root = columns();
    if (!root || root.hasAttribute("data-board-ready")) { return; }
    root.setAttribute("data-board-ready", "");
    restoreScrolls();
    restoreFocus(root);
    lastRefresh = Date.now();
    tick();
  }

  document.addEventListener("htmx:afterSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (t && t.id === "columns") { afterColumnsSwap(); }
  });

  document.addEventListener("htmx:afterSettle", function () {
    afterColumnsSwap();
  });

  /* ---------- "updated N s ago" ---------- */
  function tick() {
    var el = document.getElementById("board-updated");
    if (!el) { return; }
    var s = Math.max(0, Math.round((Date.now() - lastRefresh) / 1000));
    el.textContent = s < 90 ? "updated " + s + " s ago" : "updated " + Math.round(s / 60) + " min ago";
  }

  /* ---------- filters ---------- */
  function syncPhases(form) {
    var proj = form.querySelector('select[name="project"]');
    var phase = form.querySelector('select[name="phase"]');
    if (!proj || !phase) { return; }
    var raw = phase.getAttribute("data-phases");
    if (!raw) { return; }
    var map;
    try { map = JSON.parse(raw); } catch (e) { return; }
    var choices = map[proj.value] || map[""] || [];
    var current = phase.value;
    var keep = choices.indexOf(current) >= 0 ? current : "";
    var opts = [new Option("All phases", "")];
    choices.forEach(function (v) { opts.push(new Option(v, v, false, v === keep)); });
    phase.replaceChildren.apply(phase, opts);
    phase.value = keep;
  }

  function selectedText(form, name) {
    var sel = form.querySelector('select[name="' + name + '"]');
    if (!sel || !sel.value) { return null; }
    var opt = sel.options[sel.selectedIndex];
    return { text: opt ? opt.textContent.trim() : sel.value, title: (opt && opt.title) || sel.value };
  }

  function renderActiveChips() {
    var form = filterForm();
    if (!form) { return; }
    var box = form.querySelector(".bfilters-active");
    if (!box) { return; }
    var items = [];
    var proj = selectedText(form, "project");
    if (proj) { items.push({ name: "project", label: proj.text, title: proj.title }); }
    var phase = selectedText(form, "phase");
    if (phase) { items.push({ name: "phase", label: "Phase: " + phase.text, title: phase.title }); }
    var assignee = selectedText(form, "assignee");
    if (assignee) { items.push({ name: "assignee", label: "Assignee: " + assignee.text, title: assignee.title }); }
    var kind = selectedText(form, "kind");
    if (kind) { items.push({ name: "kind", label: "Kind: " + kind.text, title: kind.title }); }
    var quiet = form.querySelector('input[name="quiet"]');
    if (quiet && quiet.checked) { items.push({ name: "quiet", label: "Quiet only", title: "Only quiet tasks" }); }
    var q = document.getElementById("q");
    if (q && q.value.trim()) { items.push({ name: "q", label: "Search: " + q.value.trim(), title: q.value.trim() }); }
    var nodes = items.map(function (it) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip on";
      btn.setAttribute("data-clear", it.name);
      btn.title = it.title;
      btn.textContent = it.label + " ×";
      return btn;
    });
    box.replaceChildren.apply(box, nodes);
  }

  document.addEventListener("change", function (ev) {
    var form = filterForm();
    if (!form || !form.contains(ev.target)) { return; }
    if (ev.target.name === "project") { syncPhases(form); }
    renderActiveChips();
  });

  document.addEventListener("input", function (ev) {
    if (ev.target && ev.target.id === "q") { renderActiveChips(); }
  });

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest("#filters [data-clear]");
    if (!btn || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
    var form = filterForm();
    if (!form || !window.htmx || !form.requestSubmit) { return; }
    ev.preventDefault();
    var name = btn.getAttribute("data-clear");
    if (name === "quiet") {
      var cb = form.querySelector('input[name="quiet"]');
      if (cb) { cb.checked = false; }
    } else if (name === "q") {
      var q = document.getElementById("q");
      if (q) { q.value = ""; }
    } else {
      var sel = form.querySelector('select[name="' + name + '"]');
      if (sel) { sel.value = ""; }
      if (name === "project") { syncPhases(form); }
    }
    renderActiveChips();
    form.requestSubmit();
  });

  /* ---------- cards open the panel through htmx (the link is the no-JS fallback) ---------- */
  document.addEventListener("click", function (ev) {
    var link = ev.target.closest("#columns .card a.t, #columns .qline");
    if (!link || !window.htmx || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
    ev.preventDefault();
  });

  function start() {
    var root = columns();
    if (!root) { return; }
    afterColumnsSwap();
    window.setInterval(tick, 1000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
