/* Tasks: Needs you (docs/PAGES.md, B5).
   - Syncs list selection and phone screen state after htmx swaps and history restore
   - Preserves note and answer box drafts per item in memory across item switches
   - Shows "Saved. <main name> reads it 10 minutes after your last edit." after saving a note or answer
   - Moves through the list with ArrowUp / ArrowDown when not typing */
(function () {
  "use strict";

  var drafts = {};       // "<itemKey>:<formId>" -> unsaved text
  var pending = null;    // { action, draftKey, mainName }

  function detail() { return document.getElementById("ny-detail"); }

  function syncState() {
    var det = detail();
    var inbox = document.querySelector(".ny-inbox");
    if (!det || !inbox) { return; }
    var opened = det.getAttribute("data-opened") === "1";
    var key = det.getAttribute("data-item-key") || "";
    inbox.classList.toggle("open", opened);
    document.querySelectorAll(".ny-list .ny-li").forEach(function (el) {
      if (key && el.getAttribute("data-item-key") === key) {
        el.setAttribute("aria-current", "true");
      } else {
        el.removeAttribute("aria-current");
      }
    });
  }

  function formKey(ta) {
    var det = detail();
    var itemKey = (det && det.getAttribute("data-item-key")) || "";
    var form = ta.form;
    if (!itemKey || !form) { return null; }
    var kind = form.getAttribute("data-note-form");
    if (kind === "add") { return itemKey + ":add"; }
    if (kind === "answer") {
      var item = form.closest(".nitem");
      var noteId = item ? item.getAttribute("data-note-id") : "";
      return noteId ? itemKey + ":answer-" + noteId : null;
    }
    return null;
  }

  function restoreDrafts(root) {
    var det = detail();
    if (!det) { return; }
    var scope = root && det.contains(root) ? root : det;
    scope.querySelectorAll('.nthread form[data-note-form="add"] textarea[name="body"], ' +
                           '.nthread form[data-note-form="answer"] textarea[name="body"]').forEach(function (ta) {
      var k = formKey(ta);
      if (k && Object.prototype.hasOwnProperty.call(drafts, k) && !ta.value) {
        ta.value = drafts[k];
      }
    });
  }

  document.addEventListener("input", function (ev) {
    var ta = ev.target;
    if (!ta || ta.tagName !== "TEXTAREA" || !ta.closest || !ta.closest("#ny-detail .nthread")) { return; }
    var k = formKey(ta);
    if (!k) { return; }
    if (ta.value) {
      drafts[k] = ta.value;
    } else {
      delete drafts[k];
    }
  });

  document.addEventListener("click", function (ev) {
    var link = ev.target.closest && ev.target.closest(".ny-list .ny-li");
    if (!link) { return; }
    document.querySelectorAll(".ny-list .ny-li").forEach(function (el) {
      if (el === link) { el.setAttribute("aria-current", "true"); } else { el.removeAttribute("aria-current"); }
    });
  });

  document.addEventListener("htmx:beforeRequest", function (ev) {
    var elt = ev.detail && ev.detail.elt;
    var det = detail();
    if (!elt || !det || !det.contains(elt)) { return; }
    var action = elt.getAttribute && elt.getAttribute("data-note-form");
    if (!action) { return; }
    var ta = elt.querySelector('textarea[name="body"]');
    var sec = elt.closest(".ny-thread-sec");
    pending = {
      action: action,
      draftKey: ta ? formKey(ta) : null,
      mainName: (sec && sec.getAttribute("data-main-name")) || "Main agent",
    };
  });

  document.addEventListener("htmx:responseError", function () {
    pending = null;
  });

  function finishSave(ev) {
    if (!pending) { return; }
    var xhr = ev.detail && ev.detail.xhr;
    var trig = xhr && xhr.getResponseHeader ? (xhr.getResponseHeader("HX-Trigger") || "") : "";
    if (!xhr || xhr.status < 200 || xhr.status >= 300 || trig.indexOf("notes-changed") < 0) { return; }
    var info = pending;
    pending = null;
    if ((info.action === "add" || info.action === "answer") && info.draftKey) {
      delete drafts[info.draftKey];
    }
    if (info.action === "add" || info.action === "edit" || info.action === "answer") {
      var det = detail();
      var hint = det && det.querySelector(".nthread .nhint");
      if (hint) {
        hint.textContent = "Saved. " + info.mainName + " reads it 10 minutes after your last edit.";
        hint.classList.add("saved");
      }
    }
  }

  document.addEventListener("htmx:afterSwap", function (ev) {
    syncState();
    restoreDrafts(document);
    finishSave(ev);
  });

  document.addEventListener("htmx:load", function (ev) {
    var elt = ev.detail && ev.detail.elt;
    if (elt) { restoreDrafts(elt); }
  });

  document.addEventListener("htmx:historyRestore", function () {
    syncState();
    restoreDrafts(document);
  });

  /* ---------- keyboard: ArrowUp / ArrowDown moves through the list ---------- */
  function isTyping(el) {
    if (!el) { return false; }
    var tag = el.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
  }

  function hasOverlayOrMenu() {
    if (document.querySelector("details.menu[open]")) { return true; }
    var overlays = document.querySelectorAll(".overlay");
    for (var i = 0; i < overlays.length; i++) {
      if (overlays[i].firstElementChild !== null) { return true; }
    }
    return false;
  }

  document.addEventListener("keydown", function (ev) {
    if ((ev.key !== "ArrowDown" && ev.key !== "ArrowUp") || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) {
      return;
    }
    if (ev.defaultPrevented || isTyping(document.activeElement) || hasOverlayOrMenu()) { return; }  // the search box takes its own arrows
    var items = Array.prototype.slice.call(document.querySelectorAll(".ny-list .ny-li"));
    if (!items.length) { return; }
    var cur = -1;
    for (var i = 0; i < items.length; i++) {
      if (items[i].getAttribute("aria-current") === "true") { cur = i; break; }
    }
    var next = cur < 0 ? 0 : (ev.key === "ArrowDown" ? Math.min(items.length - 1, cur + 1) : Math.max(0, cur - 1));
    if (next === cur && cur >= 0) {
      ev.preventDefault();
      return;
    }
    ev.preventDefault();
    items.forEach(function (el, idx) {
      if (idx === next) { el.setAttribute("aria-current", "true"); } else { el.removeAttribute("aria-current"); }
    });
    items[next].focus({ preventScroll: true });
    items[next].scrollIntoView({ block: "nearest" });
    items[next].click();
  });
})();
