/* Task Desk shell behaviour (deferred). No inline scripts, no eval; server text is only ever set as textContent.
   - theme switch: [data-theme-set="auto|dark|light"] buttons
   - CSRF: X-CSRF-Token header on every htmx request, from <meta name="csrf-token">
   - toast for htmx responses 409 / 422 / 423 (text from the response body)
   - overlays: #dialog and #panel (class "overlay"); Escape, [data-close] or the scrim closes; focus returns
   - "/" focuses the search field ([data-search])
   - menus (details.menu: More, the filter menus): Escape and a click outside close them */
(function () {
  "use strict";

  var THEME_KEY = "taskdesk-theme";
  var THEMES = ["auto", "dark", "light"];
  var TOAST_STATUSES = [409, 422, 423];
  var TOAST_MS = 7000;
  var MAX_TOAST_CHARS = 400;

  /* ---------- htmx never evaluates strings: the app-wide CSP has no unsafe-eval, and no template needs hx-on, js: hx-vals or trigger filters ---------- */
  if (window.htmx) { window.htmx.config.allowEval = false; }

  /* ---------- theme ---------- */
  function readTheme() {
    var v = null;
    try { v = window.localStorage.getItem(THEME_KEY); } catch (e) { v = null; }
    return THEMES.indexOf(v) >= 0 ? v : "auto";
  }

  function applyTheme(choice) {
    var root = document.documentElement;
    if (choice === "dark" || choice === "light") {
      root.setAttribute("data-theme", choice);
    } else {
      root.removeAttribute("data-theme");
    }
    document.querySelectorAll("[data-theme-set]").forEach(function (b) {
      b.setAttribute("aria-pressed", b.getAttribute("data-theme-set") === choice ? "true" : "false");
    });
  }

  function setTheme(choice) {
    if (THEMES.indexOf(choice) < 0) { choice = "auto"; }
    try { window.localStorage.setItem(THEME_KEY, choice); } catch (e) { /* private mode: still apply */ }
    applyTheme(choice);
  }

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest("[data-theme-set]");
    if (btn) { setTheme(btn.getAttribute("data-theme-set")); }
  });

  /* ---------- CSRF on every htmx request ---------- */
  function csrfToken() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute("content") || "" : "";
  }

  document.addEventListener("htmx:configRequest", function (ev) {
    ev.detail.headers["X-CSRF-Token"] = csrfToken();
  });

  /* ---------- toast ---------- */
  function messageFrom(xhr) {
    var text = (xhr && typeof xhr.responseText === "string") ? xhr.responseText : "";
    var type = (xhr && xhr.getResponseHeader && xhr.getResponseHeader("Content-Type")) || "";
    if (type.indexOf("json") >= 0) {
      try {
        var data = JSON.parse(text);
        if (data && typeof data.detail === "string") { text = data.detail; }
        else if (data && typeof data.message === "string") { text = data.message; }
      } catch (e) { /* keep the raw text */ }
    }
    text = text.trim();
    if (!text) { text = "The request was refused (" + (xhr ? xhr.status : "?") + ")."; }
    if (text.length > MAX_TOAST_CHARS) { text = text.slice(0, MAX_TOAST_CHARS) + "…"; }
    return text;
  }

  function toast(text, state) {
    var region = document.getElementById("toasts");
    if (!region) { return null; }
    var box = document.createElement("div");
    box.className = "toast s-" + (state || "prob");
    var msg = document.createElement("span");
    msg.className = "msg";
    msg.textContent = text;
    var close = document.createElement("button");
    close.type = "button";
    close.className = "x";
    close.setAttribute("aria-label", "Dismiss");
    close.textContent = "×";
    close.addEventListener("click", function () { box.remove(); });
    box.appendChild(msg);
    box.appendChild(close);
    region.appendChild(box);
    window.setTimeout(function () { box.remove(); }, TOAST_MS);
    return box;
  }

  document.addEventListener("htmx:responseError", function (ev) {
    var xhr = ev.detail && ev.detail.xhr;
    if (!xhr || TOAST_STATUSES.indexOf(xhr.status) < 0) { return; }
    toast(messageFrom(xhr), xhr.status === 409 ? "needs" : "prob");
  });

  /* ---------- overlays (#dialog, #panel) ---------- */
  var returnTo = {};   // overlay id -> element that opened it
  var FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), ' +
                  'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function overlays() {
    return Array.prototype.slice.call(document.querySelectorAll(".overlay"));
  }

  function isOpen(el) { return el && el.firstElementChild !== null; }

  function topOverlay() {
    var open = overlays().filter(isOpen);
    // #dialog sits above #panel
    open.sort(function (a, b) { return (a.id === "dialog" ? 1 : 0) - (b.id === "dialog" ? 1 : 0); });
    return open.length ? open[open.length - 1] : null;
  }

  function syncBody() {
    document.body.classList.toggle("has-overlay", overlays().some(isOpen));
  }

  function opened(el) {
    syncBody();
    var target = el.querySelector("[autofocus]") || el.querySelector(".dialog " + FOCUSABLE) ||
                 el.querySelector(".panel " + FOCUSABLE) || el.querySelector(FOCUSABLE);
    if (target) { target.focus(); }
  }

  function closeOverlay(el) {
    if (!el) { return; }
    el.replaceChildren();
    syncBody();
    var back = returnTo[el.id];
    delete returnTo[el.id];
    if (back && document.contains(back)) { back.focus(); }
    el.dispatchEvent(new CustomEvent("overlay-closed", { bubbles: true }));
  }

  function isOverlay(el) { return el && el.classList && el.classList.contains("overlay"); }

  document.addEventListener("htmx:beforeRequest", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (isOverlay(t) && !isOpen(t)) {
      var src = ev.detail.elt;
      returnTo[t.id] = (src && src.matches && src.matches(FOCUSABLE)) ? src : document.activeElement;
    }
  });

  document.addEventListener("htmx:afterSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (isOverlay(t)) {
      if (isOpen(t)) { opened(t); } else { closeOverlay(t); }
    }
  });

  document.addEventListener("click", function (ev) {
    var closer = ev.target.closest("[data-close]");
    if (closer) {
      var ov = closer.closest(".overlay");
      if (ov) { ev.preventDefault(); closeOverlay(ov); }
    }
  });

  document.addEventListener("click", function (ev) {
    document.querySelectorAll("details.menu[open]").forEach(function (m) {
      if (!m.contains(ev.target)) { m.removeAttribute("open"); }
    });
  });

  function trapTab(ev, el) {
    var items = Array.prototype.slice.call(el.querySelectorAll(FOCUSABLE)).filter(function (n) {
      return n.offsetParent !== null || n === document.activeElement;
    });
    if (!items.length) { return; }
    var first = items[0];
    var last = items[items.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    else if (!el.contains(document.activeElement)) { ev.preventDefault(); first.focus(); }
  }

  function typing(el) {
    if (!el) { return false; }
    var tag = el.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
  }

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      var menu = document.querySelector("details.menu[open]");
      if (menu) {
        menu.removeAttribute("open");
        var summary = menu.querySelector("summary");
        if (summary) { summary.focus(); }
        return;
      }
      var top = topOverlay();
      if (top) { ev.preventDefault(); closeOverlay(top); }
      return;
    }
    if (ev.key === "Tab") {
      var t = topOverlay();
      if (t && t.id === "dialog") { trapTab(ev, t); }
      return;
    }
    if (ev.key === "/" && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !typing(document.activeElement)) {
      if (topOverlay()) { return; }
      var search = document.querySelector("[data-search]");
      if (search) { ev.preventDefault(); search.focus(); if (search.select) { search.select(); } }
    }
  });

  /* ---------- start ---------- */
  function start() {
    applyTheme(readTheme());
    overlays().forEach(function (el) { if (isOpen(el)) { syncBody(); } });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }

  window.taskdesk = { toast: toast, closeOverlay: closeOverlay, setTheme: setTheme };
})();
