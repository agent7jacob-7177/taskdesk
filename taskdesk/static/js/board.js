/* Board screen (task 3.2), deferred after htmx and app.js. Read-only since task 973: cards open the panel,
   there is no drag and drop.
   - filters: project chips feed the filter form, selects mark themselves as set
   - live refresh: #columns polls every 10 s (hx-trigger in board/_columns.html); polls are skipped while an
     overlay is open or the tab is hidden; each column keeps its scroll position
     (the lanes strip its sideways one)
   - phone: state tabs switch the shown column without a reload
   Server text is only ever set with textContent. */
(function () {
  "use strict";

  var missedPoll = false;    // a poll was skipped; refresh as soon as it is allowed again
  var shown = null;          // column the phone shows
  var scrolls = {};          // column key -> scrollTop, kept across swaps
  var lanesScroll = 0;       // sideways position of the lanes strip on the phone, kept across swaps
  var lastRefresh = Date.now();

  function columns() { return document.getElementById("columns"); }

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
    // Plain polls wait for overlays to close and the tab to be visible.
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

  function saveScrolls() {
    var root = columns();
    if (!root) { return; }
    root.querySelectorAll(".cards[data-key]").forEach(function (list) {
      scrolls[list.getAttribute("data-key")] = list.scrollTop;
    });
    var lanes = root.querySelector(".lanes");
    if (lanes) { lanesScroll = lanes.scrollLeft; }
  }

  function restoreScrolls() {
    var root = columns();
    if (!root) { return; }
    root.querySelectorAll(".cards[data-key]").forEach(function (list) {
      var top = scrolls[list.getAttribute("data-key")];
      if (top) { list.scrollTop = top; }
    });
    var lanes = root.querySelector(".lanes");
    if (lanes) { lanes.scrollLeft = lanesScroll; }
  }

  document.addEventListener("htmx:beforeSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (t && t.id === "columns") {
      saveScrolls();
      // Cards play their entrance only on the first load: a refresh every 10 s must not make the board flicker.
      document.body.classList.add("board-refreshed");
    }
  });

  function afterColumnsSwap() {
    restoreScrolls();
    if (shown) { showColumn(shown); }
    var root = columns();
    if (root) { root.setAttribute("data-board-ready", ""); }
    lastRefresh = Date.now();
    tick();
  }

  document.addEventListener("htmx:afterSettle", function () {
    var root = columns();
    if (root && !root.hasAttribute("data-board-ready")) { afterColumnsSwap(); }
  });

  /* ---------- "updated N s ago" ---------- */
  function tick() {
    var el = document.getElementById("board-updated");
    if (!el) { return; }
    var s = Math.max(0, Math.round((Date.now() - lastRefresh) / 1000));
    el.textContent = s < 90 ? "updated " + s + " s ago" : "updated " + Math.round(s / 60) + " min ago";
  }

  /* ---------- filters ---------- */
  function filterForm() { return document.getElementById("filters"); }

  document.addEventListener("click", function (ev) {
    var chip = ev.target.closest("#filters a[data-project]");
    if (!chip || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
    var form = filterForm();
    if (!form || !window.htmx || !form.requestSubmit) { return; }
    ev.preventDefault();
    var key = chip.getAttribute("data-project");
    form.querySelector("[data-project-input]").value = key;
    // The phase list belongs to the old project.
    var phase = form.querySelector('select[name="phase"]');
    if (phase) { phase.value = ""; markSelect(phase); }
    form.querySelectorAll("a[data-project]").forEach(function (a) {
      var on = a === chip;
      a.classList.toggle("on", on);
      if (on) { a.setAttribute("aria-current", "true"); } else { a.removeAttribute("aria-current"); }
    });
    form.requestSubmit();
  });

  function markSelect(sel) {
    var chip = sel.closest(".fsel");
    if (chip) { chip.classList.toggle("set", sel.value !== ""); }
  }

  document.addEventListener("change", function (ev) {
    if (ev.target.matches && ev.target.matches("#filters select")) { markSelect(ev.target); }
  });

  /* ---------- cards open the panel through htmx (the link is the no-JS fallback) ---------- */
  document.addEventListener("click", function (ev) {
    var link = ev.target.closest("#columns .card a.t");
    if (!link || !window.htmx || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
    ev.preventDefault();  // the card's hx-get loads the panel; the click still bubbles to it
  });

  /* ---------- phone tabs ---------- */
  function showColumn(key) {
    var root = columns();
    if (!root) { return; }
    shown = key;
    root.setAttribute("data-shown", key);
    root.querySelectorAll(".ptabs [data-show]").forEach(function (b) {
      b.setAttribute("aria-selected", b.getAttribute("data-show") === key ? "true" : "false");
    });
  }

  document.addEventListener("click", function (ev) {
    var tab = ev.target.closest("#columns .ptabs [data-show]");
    if (tab) { showColumn(tab.getAttribute("data-show")); }
  });

  document.addEventListener("keydown", function (ev) {
    var tab = ev.target.closest && ev.target.closest("#columns .ptabs [data-show]");
    if (!tab || (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft")) { return; }
    var tabs = Array.prototype.slice.call(tab.parentNode.querySelectorAll("[data-show]"));
    var next = tabs[(tabs.indexOf(tab) + (ev.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
    ev.preventDefault();
    showColumn(next.getAttribute("data-show"));
    next.focus();
  });

  function start() {
    var root = columns();
    if (!root) { return; }
    shown = root.getAttribute("data-shown");
    afterColumnsSwap();
    window.setInterval(tick, 1000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
