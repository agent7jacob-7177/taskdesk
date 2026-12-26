/* Task panel behaviour (task 3.4, D6; read-only since task 973). Loaded by the task page and by every panel
   partial, so it guards against running twice. No inline scripts. Comments are handled by notes.js; links to other
   tasks are plain htmx links.
   - the full page host (#task-page) focuses the panel heading after a swap
   - the not-found panel (404 with HTML) is swapped in like any other panel
   - folded <details> (more details, brief, history) keep what the reader opened across panel refreshes
   - opening a link to #brief-N, #history-N or #details-N opens that part
   - unsaved comment and answer drafts stay across panel refreshes */
(function () {
  "use strict";
  if (window.taskdeskTask) { return; }

  var folds = {};    // "<taskId>:<foldKey>" -> boolean
  var drafts = {};   // "<taskId>:<formKey>" -> unsaved text
  var pending = null;
  var followed = "";  // the part of the address (#brief-12) that was opened already

  function panelOf(el) {
    return el && el.closest ? el.closest(".tpanel[data-task-id]") : null;
  }

  function draftKey(ta) {
    var panel = panelOf(ta);
    var form = ta && ta.form;
    if (!panel || !form) { return null; }
    var tid = panel.getAttribute("data-task-id");
    var kind = form.getAttribute("data-note-form");
    if (kind === "add") { return tid + ":add"; }
    if (kind === "answer") {
      var item = form.closest(".nitem");
      var noteId = item ? item.getAttribute("data-note-id") : "";
      return noteId ? tid + ":answer-" + noteId : null;
    }
    return null;
  }

  function restoreFolds(root) {
    var scope = root && root.querySelectorAll ? root : document;
    var panels = scope.matches && scope.matches(".tpanel[data-task-id]") ? [scope]
               : Array.prototype.slice.call(scope.querySelectorAll(".tpanel[data-task-id]"));
    panels.forEach(function (panel) {
      var tid = panel.getAttribute("data-task-id");
      panel.querySelectorAll("details[data-fold]").forEach(function (det) {
        var key = tid + ":" + det.getAttribute("data-fold");
        if (Object.prototype.hasOwnProperty.call(folds, key)) {
          det.open = folds[key];
        }
      });
    });
  }

  function restoreDrafts(root) {
    var scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll('.tpanel .nthread form[data-note-form="add"] textarea[name="body"], ' +
                           '.tpanel .nthread form[data-note-form="answer"] textarea[name="body"]').forEach(function (ta) {
      var key = draftKey(ta);
      if (key && Object.prototype.hasOwnProperty.call(drafts, key) && !ta.value) {
        ta.value = drafts[key];
      }
    });
  }

  function hashId() {
    var h = window.location.hash;
    if (!h || h.length < 2) { return ""; }
    try { return decodeURIComponent(h.slice(1)); } catch (e) { return h.slice(1); }
  }

  // The address is followed once. Every swap on the page runs through here (the badge, the comments, a refresh of the
  // panel), and following it again would undo what the reader closed and pull the page back.
  function openFromAddress() {
    var id = hashId();
    if (id !== followed && openTarget(id)) { followed = id; }
  }

  function openTarget(id) {
    if (!id) { return false; }
    var target = document.getElementById(id);
    if (!target) { return false; }
    var panel = panelOf(target);
    if (!panel) { return false; }
    var tid = panel.getAttribute("data-task-id");
    var el = target;
    while (el && el !== panel) {
      if (el.tagName === "DETAILS") {
        el.open = true;
        if (el.hasAttribute("data-fold")) {
          folds[tid + ":" + el.getAttribute("data-fold")] = true;
        }
      }
      el = el.parentElement;
    }
    if (target.scrollIntoView) {
      target.scrollIntoView({ block: "nearest" });
    }
    return true;
  }

  document.addEventListener("toggle", function (ev) {
    var det = ev.target;
    if (!det || det.tagName !== "DETAILS" || !det.hasAttribute("data-fold")) { return; }
    var panel = panelOf(det);
    if (!panel) { return; }
    folds[panel.getAttribute("data-task-id") + ":" + det.getAttribute("data-fold")] = det.open;
  }, true);

  document.addEventListener("input", function (ev) {
    var ta = ev.target;
    if (!ta || ta.tagName !== "TEXTAREA" || !ta.closest || !ta.closest(".tpanel .nthread")) { return; }
    var key = draftKey(ta);
    if (!key) { return; }
    if (ta.value) { drafts[key] = ta.value; } else { delete drafts[key]; }
  });

  document.addEventListener("click", function (ev) {
    var link = ev.target.closest && ev.target.closest("a[href]");
    if (!link) { return; }
    var href = link.getAttribute("href") || "";
    var hashPos = href.indexOf("#");
    if (hashPos < 0 || hashPos === href.length - 1) { return; }
    if (href.charAt(0) === "#" || (link.pathname === window.location.pathname && link.origin === window.location.origin)) {
      var id = href.slice(hashPos + 1);
      window.setTimeout(function () { openTarget(id); }, 0);
    }
  });

  window.addEventListener("hashchange", function () {
    followed = "";
    openFromAddress();
  });

  // The not-found panel answers 404 with content worth showing.
  document.addEventListener("htmx:beforeSwap", function (ev) {
    var d = ev.detail;
    var t = d && d.target;
    if (d && d.xhr && d.xhr.status === 404 && t && (t.id === "panel" || t.id === "task-page") &&
        (d.xhr.getResponseHeader("Content-Type") || "").indexOf("text/html") === 0) {
      d.shouldSwap = true;
      d.isError = false;
    }
  });

  document.addEventListener("htmx:beforeRequest", function (ev) {
    var elt = ev.detail && ev.detail.elt;
    if (!elt || !elt.closest || !elt.closest(".tpanel .nthread")) { return; }
    var action = elt.getAttribute && elt.getAttribute("data-note-form");
    if (!action) { return; }
    var ta = elt.querySelector('textarea[name="body"]');
    pending = { action: action, key: ta ? draftKey(ta) : null };
  });

  document.addEventListener("htmx:responseError", function () {
    pending = null;
  });

  // A swapped-in page host gets focus on its heading too (app.js does this for #panel).
  document.addEventListener("htmx:afterSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    var xhr = ev.detail && ev.detail.xhr;
    var trig = xhr && xhr.getResponseHeader ? (xhr.getResponseHeader("HX-Trigger") || "") : "";
    if (pending && xhr && xhr.status >= 200 && xhr.status < 300 && trig.indexOf("notes-changed") >= 0) {
      if ((pending.action === "add" || pending.action === "answer") && pending.key) {
        delete drafts[pending.key];
      }
      pending = null;
    }
    if (t && t.id === "task-page") {
      var f = t.querySelector("[autofocus]");
      if (f) { f.focus(); }
    }
    restoreFolds(t || document);
    restoreDrafts(t || document);
    openFromAddress();
  });

  document.addEventListener("htmx:load", function (ev) {
    var elt = ev.detail && ev.detail.elt;
    if (!elt) { return; }
    restoreFolds(elt);
    restoreDrafts(elt);
  });

  document.addEventListener("htmx:historyRestore", function () {
    restoreFolds(document);
    restoreDrafts(document);
    openFromAddress();
  });

  function start() {
    restoreFolds(document);
    restoreDrafts(document);
    openFromAddress();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }

  window.taskdeskTask = {};
})();
