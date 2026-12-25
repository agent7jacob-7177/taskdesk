/* <main agent> clock wall view (task 1114). No inline scripts.
   - full-screen button and the F key toggle full screen; the pointer, the button and the 24 h | 1 h switch
     (task 1312, plain links) hide after 3 s without input. The button is an icon (task 1357): its name, tooltip
     and icon say "Exit full screen" while in full screen
   - every 5 minutes the page moves by a few pixels, so nothing sits still for hours (screen burn-in)
   - every 6 hours it reloads to pick up deploys, but only once /healthz answers, so a server restart never leaves
     an error page on the wall (it retries every minute)
   - opened through /wall (task 2546) it stays until its turn ends, then goes back there for the next wall view, also
     only once /healthz answers. Its three buttons pin one view or let them take turns; it asks every 3 s whether
     the choice was changed elsewhere (task 2553)
   The ticking time and date come from clock.js; the 60 s data refresh is htmx on #flow-wall. */
(function () {
  "use strict";

  if (window.htmx) { window.htmx.config.allowEval = false; }  /* this page does not load app.js (task 997) */

  var IDLE_MS = 3000;
  var SHIFT_MS = 5 * 60 * 1000;
  var SHIFT_PX = 6;
  var RELOAD_MS = 6 * 60 * 60 * 1000;
  var RETRY_MS = 60 * 1000;
  var ASK_MS = 3000;

  var body = document.body;
  var stage = document.querySelector(".wstage");
  var button = document.querySelector("[data-wall-full]");
  var idleTimer = null;

  function wake() {
    body.classList.remove("idle");
    window.clearTimeout(idleTimer);
    idleTimer = window.setTimeout(function () { body.classList.add("idle"); }, IDLE_MS);
  }
  ["mousemove", "mousedown", "keydown", "touchstart"].forEach(function (name) {
    document.addEventListener(name, wake, { passive: true });
  });
  wake();

  function toggle() {
    if (document.fullscreenElement) {
      document.exitFullscreen();
    } else if (document.documentElement.requestFullscreen) {
      document.documentElement.requestFullscreen().catch(function () { /* refused: stay windowed */ });
    }
  }
  function label() {
    if (!button) { return; }
    var on = !!document.fullscreenElement;
    button.classList.toggle("on", on);
    button.setAttribute("aria-label", on ? "Exit full screen" : "Full screen");
    button.setAttribute("title", (on ? "Exit full screen" : "Full screen") + " (F)");
  }
  if (button) { button.addEventListener("click", toggle); }
  document.addEventListener("keydown", function (e) {
    if ((e.key === "f" || e.key === "F") && !e.ctrlKey && !e.metaKey && !e.altKey) { toggle(); }
  });
  document.addEventListener("fullscreenchange", label);

  window.setInterval(function () {
    var x = Math.round((Math.random() * 2 - 1) * SHIFT_PX);
    var y = Math.round((Math.random() * 2 - 1) * SHIFT_PX);
    if (stage) { stage.style.transform = "translate(" + x + "px, " + y + "px)"; }
  }, SHIFT_MS);

  function whenUp(go) {
    function again() { window.setTimeout(function () { whenUp(go); }, RETRY_MS); }
    window.fetch("/healthz", { cache: "no-store" }).then(function (r) { if (r.ok) { go(); } else { again(); } }, again);
  }
  window.setTimeout(function () { whenUp(function () { window.location.reload(); }); }, RELOAD_MS);

  var next = body.getAttribute("data-wall-next");
  function leave() { whenUp(function () { window.location.replace(next); }); }
  function ask() {
    window.fetch("/wall/show", { cache: "no-store", credentials: "same-origin" }).then(function (r) {
      if (!r.ok) { throw new Error("no answer"); }
      return r.json();
    }).then(function (d) {
      if (d.show && d.show !== body.getAttribute("data-wall-show")) { leave(); } else { window.setTimeout(ask, ASK_MS); }
    }).catch(function () { window.setTimeout(ask, ASK_MS); });
  }
  function pick(e) {
    window.fetch("/wall/show", {
      method: "POST", credentials: "same-origin", body: "show=" + e.currentTarget.getAttribute("data-wall-pick"),
      headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": body.getAttribute("data-wall-token") }
    }).then(leave, function () { /* no connection: the wall stays as it is */ });
  }
  if (next) {
    var turn = Number(body.getAttribute("data-wall-turn"));
    if (turn > 0) { window.setTimeout(leave, turn * 1000); }
    window.setTimeout(ask, ASK_MS);
    var picks = document.querySelectorAll("[data-wall-pick]");
    for (var i = 0; i < picks.length; i++) { picks[i].addEventListener("click", pick); }
  }
})();
