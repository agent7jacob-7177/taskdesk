/* <main agent> clock: the breathing hand (task 1099). No inline scripts; server text is never parsed.
   - the ring inside the centre disc follows the clock: it is empty at each multiple of the refresh period
     (data-refresh-s, 60 s = on the minute) and fills toward the next one (task 1286). At that boundary this script
     fires the block's htmx poll (hx-trigger="clocktick"), so the ring still closes when new data arrives; it flashes
     once on the swap and stays full while an update is overdue (block rendered before the last boundary)
   - the ping at the hand tip (CSS, .fping) is phased so it fires on each new second
   - the hand moves on between polls (task 1357, the owner: "the jump is jerky"): from the angle the server drew
     (data-a-now) by the time since the server drew it (data-now-ms; this device's arrival time if its clock is more
     than 2 min off), over the dial's window (data-span-s). Any step left at the swap (under 3°) is eased out
     over a second instead of jumping. The hand group turns,
     the open arcs grow to it, the seam label follows (same anchor rule as flow._seam_anchor) and the clip path
     wipes the sector it has passed, where the marks are now older than the window. The next poll then swaps in
     the same picture, so nothing jumps (6° a minute on the 1-hour face).
   - the wall view's big time and date ([data-wall-time], [data-wall-date], task 1114) tick in the server's time zone
     (data-utc-offset, minutes east of UTC); the dial itself carries no time (task 1304)
   Elements are looked up every frame, so the 60 s htmx swap of #flow-clock needs no rebinding. */
(function () {
  "use strict";

  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var firstBlock = true;
  var DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December"];
  var STEP = 0.02;  // degrees: redraw when the hand has moved this far (every 0.2 s on the 1-hour face)
  var SKEW_MS = 120000;  // trust the server's render time (data-now-ms) unless this device's clock is further off
  var EASE_MS = 1000;    // a residual step at the poll swap is blended out over this long instead of jumping
  var EASE_MAX = 3;      // degrees: a bigger difference (window switch, long stall) is real and shown at once
  var shown = null;      // {a, span}: the angle the previous block's hand was last drawn at

  function pad(n) { return (n < 10 ? "0" : "") + n; }

  function adopt(svg, now) {
    // A block seen for the first time: the full page load or a block the poll just swapped in.
    svg.tdBorn = now;
    svg.classList.add("ticking");
    var ping = svg.querySelector(".fping");
    if (ping) { ping.style.animationDelay = -((now % 1000) / 1000) + "s"; }
    var ring = svg.querySelector("[data-clock-ring]");
    if (ring && !firstBlock && !reduce) { ring.classList.add("flash"); }
    firstBlock = false;
  }

  // The dial's geometry, as in taskdesk/flow.py (_pt, _arc, _seam_anchor): degrees clockwise from the top.
  function pt(c, a, r) {
    var rad = a * Math.PI / 180;
    return [(c + r * Math.sin(rad)).toFixed(1), (c - r * Math.cos(rad)).toFixed(1)];
  }
  function arc(c, a0, span, r) {
    var p0 = pt(c, a0, r);
    if (span >= 359.5) {
      var p1 = pt(c, a0 + 180, r);
      return "M" + p0 + " A" + r + "," + r + " 0 1 1 " + p1 + " A" + r + "," + r + " 0 1 1 " + p0;
    }
    return "M" + p0 + " A" + r + "," + r + " 0 " + (span > 180 ? 1 : 0) + " 1 " + pt(c, a0 + span, r);
  }
  function seamAnchor(aNow) {
    var a = (aNow + 9) % 360;
    if (a > 125 && a < 225) { return "end"; }
    if (a > 315 || a < 45) { return "start"; }
    return aNow < 180 ? "start" : "end";
  }

  function sweep(svg, now) {
    var span = parseFloat(svg.getAttribute("data-span-s"));
    var a0 = parseFloat(svg.getAttribute("data-a-now"));
    if (!span || isNaN(a0)) { return; }
    if (!svg.tdT0) {
      // Time the angle data-a-now stands for: the server's render time, so the latency of the poll (request,
      // render, swap) no longer shows as a step at the swap; this device's arrival time if its clock is way off.
      var at = parseFloat(svg.getAttribute("data-now-ms"));
      svg.tdT0 = at && Math.abs(now - at) < SKEW_MS ? Math.min(at, now) : svg.tdBorn;
      svg.tdEase = 0;
      if (shown && shown.span === span) {
        // what is left between the old hand and the new one is eased out, never jumped
        var target = a0 + (now - svg.tdT0) / 1000 * 360 / span;
        var off = ((shown.a - target) % 360 + 540) % 360 - 180;
        if (Math.abs(off) < EASE_MAX && !reduce) { svg.tdEase = off; svg.tdEaseAt = now; }
      }
    }
    // degrees the hand has moved since the server drew it; a stalled poll keeps it going, up to one lap
    var moved = Math.min(Math.max(now - svg.tdT0, 0) / 1000 * 360 / span, 359.9);
    if (svg.tdEase) {
      var k = Math.min((now - svg.tdEaseAt) / EASE_MS, 1);
      moved += svg.tdEase * (1 - k * k * (3 - 2 * k));  // smoothstep from the old angle to the true one
      if (k >= 1) { svg.tdEase = 0; }
    }
    moved = Math.max(Math.floor(moved / STEP) * STEP, 0);
    var key = a0 + ":" + moved.toFixed(2);
    if (svg.tdSwept === key) { return; }
    svg.tdSwept = key;
    var c = svg.viewBox.baseVal.width / 2;
    var a = (a0 + moved) % 360;
    shown = {a: a, span: span};
    var hand = svg.querySelector("[data-clock-hand]");
    if (hand) { hand.setAttribute("transform", "rotate(" + a.toFixed(3) + " " + c + " " + c + ")"); }
    var seam = svg.querySelector("[data-clock-seam]");
    if (seam) {
      var p = pt(c, a + 9, parseFloat(seam.getAttribute("data-r")));
      seam.setAttribute("x", p[0]);
      seam.setAttribute("y", p[1]);
      seam.setAttribute("text-anchor", seamAnchor(a));
    }
    svg.querySelectorAll("path[data-a0]").forEach(function (el) {
      var grown = Math.min(parseFloat(el.getAttribute("data-span")) + moved, 359.9);
      el.setAttribute("d", arc(c, parseFloat(el.getAttribute("data-a0")), grown, parseFloat(el.getAttribute("data-r"))));
    });
    var wipe = svg.querySelector("[data-clock-wipe]");
    if (wipe) {
      // everything but the sector the hand has passed since the block arrived (evenodd: the sector is a hole)
      var w = 2 * c, d = "M0,0H" + w + "V" + w + "H0Z";
      if (moved > 0) {
        var R = c * 1.5;
        d += " M" + c + "," + c + " L" + pt(c, a0, R) + " A" + R + "," + R + " 0 " + (moved > 180 ? 1 : 0) + " 1 " +
             pt(c, a0 + moved, R) + " Z";
      }
      wipe.setAttribute("d", d);
    }
  }

  function frame() {
    var svg = document.querySelector("svg.fclock[data-clock]");
    if (svg) {
      var now = Date.now();
      if (!svg.tdBorn) { adopt(svg, now); }
      var period = (parseFloat(svg.getAttribute("data-refresh-s")) || 60) * 1000;
      var edge = Math.floor(now / period) * period;  // last boundary: whole minutes for 60 s, any time zone
      if (svg.tdBorn < edge && svg.tdAsked !== edge) {
        // once per boundary; a failed request is retried at the next one, a throttled tab catches up on return
        svg.tdAsked = edge;
        var block = svg.closest("[hx-trigger]");
        if (block && window.htmx) { window.htmx.trigger(block, "clocktick"); }
      }
      if (svg.getBoundingClientRect().width > 0) {  // phones hide the dial
        var ring = svg.querySelector("[data-clock-ring]");
        if (ring) {
          var fill = svg.tdBorn < edge ? 1 : (now - edge) / period;  // born before the boundary = update overdue
          var dash = (Math.min(fill, 1) * 60).toFixed(1) + " 60";
          if (ring.tdDash !== dash) { ring.style.strokeDasharray = dash; ring.tdDash = dash; }
        }
        sweep(svg, now);
      }
      var t = new Date(now + (parseFloat(svg.getAttribute("data-utc-offset")) || 0) * 60000);
      var text = pad(t.getUTCHours()) + ":" + pad(t.getUTCMinutes()) + ":" + pad(t.getUTCSeconds());
      var date = DAYS[t.getUTCDay()] + " " + t.getUTCDate() + " " + MONTHS[t.getUTCMonth()];
      document.querySelectorAll("[data-wall-time]").forEach(function (el) {
        if (el.textContent !== text) { el.textContent = text; }
      });
      document.querySelectorAll("[data-wall-date]").forEach(function (el) {
        if (el.textContent !== date) { el.textContent = date; }
      });
    }
    window.requestAnimationFrame(frame);
  }

  window.requestAnimationFrame(frame);
})();
