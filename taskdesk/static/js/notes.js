/* Notes thread behaviour (task 6.4). Loaded by the thread partial, so it guards against running twice.
   No inline scripts, no eval, no HTML strings: note text only arrives inside server-rendered HTML that htmx swaps.
   - Ctrl+Enter / Cmd+Enter in a note textarea submits its form
   - Edit toggles an in-place form on the note; Cancel puts the text back and hides it
   - the Ingested tray keeps its open/closed state when the thread is swapped (closed unless the user opened it)
   - 403 / 404 answers from the thread are shown as a toast (app.js toasts 409 / 422 / 423);
     a 409 (the main agent got there first) reloads the thread */
(function () {
  "use strict";
  if (window.taskdeskNotes) { return; }

  var trayOpen = {};  // thread data-src -> true while the user has its tray open

  function threadOf(el) { return el && el.closest ? el.closest(".nthread") : null; }

  function toast(text, state) {
    if (window.taskdesk && window.taskdesk.toast) { window.taskdesk.toast(text, state); }
  }

  function submit(form) {
    if (form.requestSubmit) { form.requestSubmit(); } else { form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true })); }
  }

  /* ---------- Ctrl/Cmd+Enter ---------- */
  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Enter" || !(ev.ctrlKey || ev.metaKey)) { return; }
    var ta = ev.target;
    if (!ta || ta.tagName !== "TEXTAREA" || !ta.form || !ta.form.hasAttribute("data-note-form")) { return; }
    ev.preventDefault();
    submit(ta.form);
  });

  /* ---------- edit in place ---------- */
  function editing(item, on) {
    var form = item.querySelector("form.nedit");
    var body = item.querySelector("[data-note-body]");
    var btn = item.querySelector("[data-note-edit]");
    if (!form) { return; }
    var ta = form.querySelector("textarea");
    form.hidden = !on;
    if (body) { body.hidden = on; }
    if (btn) { btn.setAttribute("aria-expanded", on ? "true" : "false"); }
    if (on) {
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    } else {
      ta.value = ta.defaultValue;
      if (btn) { btn.focus(); }
    }
  }

  document.addEventListener("click", function (ev) {
    var t = ev.target.closest && ev.target.closest("[data-note-edit], [data-note-cancel]");
    if (!t) { return; }
    var item = t.closest(".nitem");
    if (!item) { return; }
    ev.preventDefault();
    editing(item, t.hasAttribute("data-note-edit") && item.querySelector("form.nedit").hidden);
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") { return; }
    var form = ev.target.closest && ev.target.closest("form.nedit");
    if (!form || form.hidden) { return; }
    ev.preventDefault();
    ev.stopPropagation();
    editing(form.closest(".nitem"), false);
  }, true);

  /* ---------- tray open state across swaps ---------- */
  document.addEventListener("toggle", function (ev) {
    var tray = ev.target;
    if (!tray.matches || !tray.matches("details.tray")) { return; }
    var thread = threadOf(tray);
    if (thread) { trayOpen[thread.getAttribute("data-src")] = tray.open; }
  }, true);

  function restore(root) {
    if (!root || !root.querySelectorAll) { return; }
    var threads = root.matches && root.matches(".nthread") ? [root]
                : Array.prototype.slice.call(root.querySelectorAll(".nthread"));
    threads.forEach(function (thread) {
      var tray = thread.querySelector("details.tray");
      if (tray) { tray.open = trayOpen[thread.getAttribute("data-src")] === true; }
    });
  }

  // afterSwap runs in the same task as the swap (before paint); load comes after the settle delay
  document.addEventListener("htmx:afterSwap", function () { restore(document); });
  document.addEventListener("htmx:load", function (ev) { restore(ev.detail && ev.detail.elt); });

  /* ---------- focus the write box again after adding ---------- */
  var refocus = null;
  document.addEventListener("htmx:beforeRequest", function (ev) {
    var elt = ev.detail && ev.detail.elt;
    if (elt && elt.getAttribute && elt.getAttribute("data-note-form") === "add") {
      refocus = threadOf(elt).getAttribute("data-src");
    }
  });
  document.addEventListener("htmx:afterSettle", function () {
    if (!refocus) { return; }
    var src = refocus;
    refocus = null;
    document.querySelectorAll(".nthread").forEach(function (thread) {
      if (thread.getAttribute("data-src") === src) {
        var ta = thread.querySelector(".nwrite textarea");
        if (ta) { ta.focus(); }
      }
    });
  });

  /* ---------- refusals ---------- */
  function reload(thread) {
    if (!thread || !window.htmx) { return; }
    // the same swap the thread's own forms use: the whole .nthread element is replaced
    var form = thread.querySelector("[data-note-form]");
    window.htmx.ajax("GET", thread.getAttribute("data-src"),
                     { target: thread, swap: form.getAttribute("hx-swap"), select: ".nthread" });
  }

  document.addEventListener("htmx:responseError", function (ev) {
    var d = ev.detail || {};
    var thread = threadOf(d.elt);
    var xhr = d.xhr;
    if (!thread || !xhr) { return; }
    refocus = null;
    if (xhr.status === 403 || xhr.status === 404) {
      var text = (xhr.responseText || "").trim();
      if (text.charAt(0) === "{") {
        try { var j = JSON.parse(text); text = (j && typeof j.detail === "string") ? j.detail : ""; } catch (e) { text = ""; }
      }
      toast(text || "The request was refused (" + xhr.status + ").", "prob");
    }
    if (xhr.status === 409) { reload(thread); }
  });

  window.taskdeskNotes = { reload: reload };
})();
