/* Task panel behaviour (task 3.4; read-only since task 973). Loaded by the task page and by every panel
   partial, so it guards against running twice. No inline scripts. The panel has no write forms: comments
   are handled by notes.js; links to other tasks are plain htmx links.
   - the full page host (#task-page) focuses the panel heading after a swap
   - the not-found panel (404 with HTML) is swapped in like any other panel */
(function () {
  "use strict";
  if (window.taskdeskTask) { return; }

  // A swapped-in page host gets focus on its heading too (app.js does this for #panel).
  document.addEventListener("htmx:afterSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (t && t.id === "task-page") {
      var f = t.querySelector("[autofocus]");
      if (f) { f.focus(); }
    }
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

  window.taskdeskTask = {};
})();
