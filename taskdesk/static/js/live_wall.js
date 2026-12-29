/* Live flow wall view (task 2496, docs/LIVE.md): counts, a clock, one box per machine in two columns, back for review
   and waiting between them, finished work and the newest fact. It only shows. Cards glide to their new box and lines join
   the boxes (live_wall_motion.js, task 2497); full screen, burn-in shift and reload are the clock wall's wall.js.
   For TV browsers that can be years old: no optional chaining, ??, async, AbortSignal or replaceChildren.
   Every text from the database goes in with textContent. A card element is made once per task id and reused. */
(function () {
  "use strict";
  var POLL_MS = 2000, RELOAD_MS = 60000, STALE_MS = 30000, TIMEOUT_MS = 10000, AGE_MS = 10000;
  var LIGHT_MS = 5000;   // a line stays dashed this long after a card moved along it
  var SKEW_MS = 120000;  // trust this device's clock unless it is further off than this from the server's
  var FULL_S = 3600;     // a full card, and the limit of a card without one of its own
  // Sizes in --u (1 % of the screen's height, less on a window narrower than 16:9). Headings and gaps: the first that lets every card in, the normal look
  // first; the last also when nothing does.
  var SIZES = [{head: 5.6, gap: 1.7}, {head: 4.4, gap: 1}, {head: 3.6, gap: 0.7}];
  var BORDER = 0.4, FOOT = 0.6, SPACE = 0.6, MORE = 3, MIN = 3.8, TWO = 6.6, MAX = 8.5;  // MIN, TWO, MAX: card pitch
  var DONE_MOST = 8;     // finished cards at most, so that they stay readable; the heading says how many there are
  var DONE_FIRST = 3;    // finished cards placed before the machines of that column get theirs
  var COLOUR = {waiting: "s-hold", running: "s-prog", blocked: "s-prob", review: "s-todo", done: "s-done",
    needs: "s-needs"};
  var DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
    "November", "December"];

  var stage = document.getElementById("lw-stage");
  if (!stage) return;
  var byId = function (id) { return document.getElementById(id); };
  var columns = [byId("lw-left"), byId("lw-middle"), byId("lw-right")];
  var clock = byId("lw-clock"), date = byId("lw-date"), fresh = byId("lw-fresh"), fact = byId("lw-fact");
  var counts = Array.prototype.slice.call(document.querySelectorAll("[data-count]"));
  var offset = Number(stage.getAttribute("data-utc-offset")) || 0;

  var motion = window.lwMotion(stage);
  var doc = null, skew = 0, u = 1;
  var homes = {};         // task id -> {box, more}: the list it is in, and that list's "+N more" if it is under it
  var still = true, hides = 0;  // the next data appears without movement: first load, or the tab was hidden
  var cards = {};         // task id -> card element
  var drawn = {};         // host key -> true; once a machine has a box it keeps it

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function set(node, key, value) { if (node[key] !== value) node[key] = value; }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function px(units) { return Math.floor(units * u * 100) / 100 + "px"; }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function serverNow() { return Date.now() + skew; }
  // A Date whose UTC fields read as the server's local time.
  function local(ms) { return new Date(ms + offset * 60000); }
  function hm(d) { return pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes()); }

  function seconds(c) {
    var since = Date.parse(c.since);
    return isNaN(since) ? null : Math.max(0, (serverNow() - since) / 1000);
  }
  function duration(s) {
    var m = Math.floor(s / 60);
    if (m < 60) return m + " min";
    if (m < 1440) return Math.floor(m / 60) + " h " + pad(m % 60);
    return Math.floor(m / 1440) + " d";
  }
  // Longest in its state first; unknown last.
  function longest(a, b) {
    var x = Date.parse(a.since), y = Date.parse(b.since);
    if (isNaN(x)) x = Infinity;
    if (isNaN(y)) y = Infinity;
    return x === y ? a.id - b.id : x < y ? -1 : 1;
  }

  /* ---------- cards ---------- */
  function card(c) {
    var node = cards[c.id];
    if (!node) {
      node = cards[c.id] = el("div");
      node.setAttribute("data-id", c.id);
      node.appendChild(el("i", "lw-fill"));
      node.appendChild(el("b", "lw-id", "#" + c.id));
      node.appendChild(el("span", "lw-text"));
      node.appendChild(el("em", "lw-time"));
      node.appendChild(el("i", "lw-mark"));  // the typical time
    }
    var fill = node.children[0], title = node.children[2], time = node.children[3], mark = node.children[4];
    var timed = c.state === "running" || c.state === "blocked" || c.state === "review";
    var s = timed ? seconds(c) : null;
    var running = c.state === "running" && s !== null;
    set(node, "className", "lw-card " + COLOUR[c.state] + (running && s > (c.limit_minutes ? c.limit_minutes * 60 : FULL_S) ? " lw-long" : ""));
    set(title, "textContent", c.title);
    set(time, "textContent", s === null ? "" : duration(s));
    fill.style.display = running ? "" : "none";
    fill.style.width = running ? Math.min(100, s / FULL_S * 100).toFixed(1) + "%" : "0";
    var typical = running && c.typical_minutes ? c.typical_minutes * 60 : FULL_S;
    mark.style.display = typical < FULL_S ? "" : "none";
    mark.style.left = typical < FULL_S ? (typical / FULL_S * 100).toFixed(1) + "%" : "0";
    return node;
  }

  /* ---------- fitting one column ---------- */
  // A box is {cls, sections: [{head, cards, first}]}; a section with `first` gets that many cards before the others.
  // Returns how many cards each section shows and the card pitch that makes them fit.
  function fit(sections, room) {
    var total = 0, i;
    for (i = 0; i < sections.length; i++) total += sections[i].cards.length;
    if (total * MIN <= room) {
      return {shown: sections.map(function (s) { return s.cards.length; }), pitch: total ? Math.min(MAX, room / total) : MAX};
    }
    var shown = sections.map(function () { return 0; });
    var used = 0;
    sections.forEach(function (s) { if (s.cards.length) used += MORE; });
    function give(index, limit) {
      var s = sections[index];
      if (shown[index] >= Math.min(limit, s.cards.length)) return false;
      var cost = MIN - (shown[index] + 1 === s.cards.length ? MORE : 0);  // the last card takes "+N more" away
      if (used + cost > room) return false;
      used += cost;
      shown[index] += 1;
      return true;
    }
    function rounds(pick, limit) {
      var moved = true;
      while (moved) {
        moved = false;
        for (var j = 0; j < sections.length; j++) if (pick(sections[j]) && give(j, limit)) moved = true;
      }
    }
    rounds(function (s) { return s.first; }, DONE_FIRST);
    rounds(function (s) { return !s.first; }, Infinity);
    rounds(function (s) { return s.first; }, Infinity);
    var count = 0, mores = 0;
    for (i = 0; i < sections.length; i++) {
      count += shown[i];
      if (shown[i] < sections[i].cards.length) mores += MORE;
    }
    return {shown: shown, pitch: count ? Math.max(MIN, Math.min(MAX, (room - mores) / count)) : MIN};
  }

  // The height of a box's frame: all that is not a card or "+N more".
  function frame(box, size) {
    var height = BORDER;
    box.sections.forEach(function (s) { height += size.head + (s.cards.length ? FOOT : 0); });
    return height;
  }

  function column(node, boxes) {
    var room = node.clientHeight / u - 0.2;
    function framed(size) {
      return boxes.reduce(function (sum, box) { return sum + frame(box, size); }, size.gap * Math.max(0, boxes.length - 1));
    }
    function least(size) {  // no card drawn, every list counted
      var h = framed(size);
      boxes.forEach(function (box) { box.sections.forEach(function (s) { if (s.cards.length) h += MORE; }); });
      return h;
    }
    var total = boxes.reduce(function (sum, box) {
      return box.sections.reduce(function (n, s) { return n + s.cards.length; }, sum);
    }, 0);
    var size = SIZES.filter(function (z) { return framed(z) + total * MIN <= room; })[0] || SIZES[SIZES.length - 1];
    // Too many machines even so: the last ones are counted, not drawn.
    var dropped = 0;
    while (least(size) + (dropped ? MORE : 0) > room) {
      var at = boxes.length - 1;
      while (at >= 0 && !boxes[at].machine) at -= 1;
      if (at < 0) break;
      boxes.splice(at, 1);
      dropped += 1;
    }
    var sections = [];
    boxes.forEach(function (box) { sections.push.apply(sections, box.sections); });
    var plan = fit(sections, room - framed(size) - (dropped ? MORE : 0));
    var two = plan.pitch >= TWO;
    var index = 0;
    clear(node);
    boxes.forEach(function (box, b) {
      var section = el("section", "lw-box " + box.cls + (two ? " lw-two" : ""));
      if (box.key) section.setAttribute("data-host", box.key);
      if (box.line) section.setAttribute("data-line", box.line);
      if (b) section.style.marginTop = px(size.gap);
      box.sections.forEach(function (s) {
        s.head.style.height = px(size.head);
        section.appendChild(s.head);
        var shown = plan.shown[index++];
        s.cards.forEach(function (c) { homes[c.id] = {box: s.box, more: null}; });
        s.cards.slice(shown).forEach(card);  // not drawn, but a copy of it may glide into "+N more"
        s.cards.slice(0, shown).forEach(function (c) {
          var item = card(c);
          item.style.height = px(plan.pitch - SPACE);
          item.style.marginBottom = px(SPACE);
          section.appendChild(item);
        });
        if (shown < s.cards.length) {
          var more = el("div", "lw-more", "+" + (s.cards.length - shown) + " more");
          more.style.height = more.style.lineHeight = px(MORE);
          section.appendChild(more);
          s.cards.slice(shown).forEach(function (c) { homes[c.id].more = more; });
        }
        if (s.cards.length) {
          var foot = el("div");
          foot.style.height = px(FOOT);
          section.appendChild(foot);
        }
      });
      node.appendChild(section);
    });
    if (dropped) {
      var more = el("div", "lw-more", "+" + dropped + " more machines");
      more.style.height = more.style.lineHeight = px(MORE);
      node.appendChild(more);
    }
  }

  /* ---------- parts of the page ---------- */
  function heading(name, note, models, dot) {
    var head = el("div", "lw-head");
    if (dot !== undefined) head.appendChild(el("i", "lw-dot" + (dot ? " lw-up" : "")));
    head.appendChild(el("h2", "", name));
    head.appendChild(el("span", "lw-models", models || ""));
    head.appendChild(el("span", "lw-note", (models && note ? " · " : "") + note));
    return head;
  }

  function capital(text) { return text.charAt(0).toUpperCase() + text.slice(1); }

  // What the machine does without a task card: a build, a simulator. The one held longest, and how many more.
  function workOf(h) {
    var all = h.leased.filter(function (l) { return l.work; }).sort(function (a, b) {
      return (Date.parse(a.since) || Infinity) - (Date.parse(b.since) || Infinity) || 0;
    });
    if (!all.length) return "";
    var s = seconds(all[0]);
    return all[0].work + (s >= 60 ? " · " + duration(s) : "") + (all.length > 1 ? " +" + (all.length - 1) : "");
  }

  function hostBox(h, here) {
    var awake = here.filter(function (c) { return !c.quiet; }).sort(longest);
    var running = awake.filter(function (c) { return c.state === "running"; });
    var blocked = awake.length - running.length;
    var quiet = here.length - awake.length;
    var models = [];
    running.forEach(function (c) {
      if (c.model && models.indexOf(capital(c.model)) < 0) models.push(capital(c.model));
    });
    var work = running.length ? "" : workOf(h);  // its cards and models say enough otherwise
    var note = [];
    if (running.length) note.push(running.length + " running");
    if (blocked) note.push(blocked + " blocked");
    if (!awake.length && !work) note.push("idle");
    if (quiet && !blocked) note.push(quiet + " quiet");  // no room for both
    var cls = running.length ? "s-prog lw-on" : blocked ? "s-prob lw-on" : work ? "s-prog lw-on" : "lw-idle";
    return {machine: true, key: h.key, line: h.key, cls: cls,
      sections: [{box: "host:" + h.key, head: heading(h.label, note.join(" · "), work || models.join(", "), running.length > 0 || !!work),
        cards: awake}]};
  }

  function mainBox(byState, lost) {
    var lead = null, lane = null;
    doc.agents.forEach(function (a) { if (a.main && !lead) lead = a; });
    doc.agents.forEach(function (a) {
      if (!lane && lead && lead.machine && a.kind === "lane" && a.machine === lead.machine) lane = a;
    });
    var all = byState("review");
    var back = all.filter(function (c) { return !c.quiet; }).sort(longest);
    var note = (lane || lead || {label: ""}).label;
    if (all.length > back.length) note = (all.length - back.length) + " quiet";
    var wait = byState("waiting");
    var sections = [
      {box: "review", head: heading("Back for review", back.length || all.length ? note : "nothing"), cards: back},
      {box: "waiting", head: heading("Waiting", wait.length ? "" : "nothing"), cards: wait}];
    var awake = lost.filter(function (c) { return !c.quiet; }).sort(longest);
    if (lost.length) {
      var quiet = lost.length - awake.length;
      sections.push({box: "lost", head: heading("No machine", quiet ? quiet + " quiet" : ""), cards: awake});
    }
    return {line: "main", cls: back.length ? "s-todo lw-on" : "", sections: sections};
  }

  function drawBoard() {
    var byState = function (state) { return doc.cards.filter(function (c) { return c.state === state; }); };
    var active = byState("running").concat(byState("blocked"));
    var on = {};
    active.forEach(function (c) { on[c.machine] = true; });
    // The same machines as /live has boxes for, in the data's order.
    var hosts = doc.hosts.filter(function (h) {
      if (h.agents.length || h.leased.length || h.quiet || on[h.key]) drawn[h.key] = true;
      return drawn[h.key] === true;
    });
    var boxes = hosts.map(function (h) {
      return hostBox(h, active.filter(function (c) { return c.machine === h.key; }));
    });
    var half = Math.ceil(boxes.length / 2);
    var done = byState("done");
    var finished = {line: "ev", cls: done.length ? "s-done lw-on" : "",
      sections: [{box: "done", head: heading("Finished", done.length > DONE_MOST ? "newest " + DONE_MOST + " of " + done.length : "last hour"),
        cards: done.slice(0, DONE_MOST), first: true}]};
    var lost = active.filter(function (c) {
      return !hosts.some(function (h) { return h.key === c.machine; });
    });
    var present = {};
    doc.cards.forEach(function (c) { present[c.id] = true; });
    Object.keys(cards).forEach(function (id) { if (!present[id]) delete cards[id]; });
    homes = {};
    column(columns[0], boxes.slice(0, half));
    column(columns[1], [mainBox(byState, lost)]);
    column(columns[2], boxes.slice(half).concat([finished]));
  }

  function drawCounts() {
    counts.forEach(function (node) {
      var value = doc.counts[node.getAttribute("data-count")];
      set(node.firstElementChild, "textContent", String(value));
      node.classList.toggle("lw-zero", !value);
    });
  }

  function drawFact() {
    var f = doc.facts[0];
    clear(fact);
    if (!f) {
      fact.className = "lw-fact";
      fact.appendChild(el("span", "", "Nothing in the last hour"));
      return;
    }
    var title = "";
    doc.cards.forEach(function (c) { if (c.id === f.task) title = c.title; });
    fact.className = "lw-fact " + (COLOUR[f.state] || "");
    fact.appendChild(el("i"));
    var time = el("time", "", hm(local(Date.parse(f.at))));
    time.setAttribute("datetime", f.at);
    fact.appendChild(time);
    var line = el("span");
    line.appendChild(document.createTextNode(f.subject + " "));
    line.appendChild(el("strong", "", f.link));
    line.appendChild(document.createTextNode(" " + f.object + (title ? " · " + title : "")));
    fact.appendChild(line);
  }

  // The line a list's cards travel on; the lists of the main lane's own box have none.
  function lineOf(box) {
    return box === "done" ? "ev" : box.indexOf("host:") === 0 ? box.slice(5) : null;
  }

  function draw(glide) {
    u = Math.min(window.innerHeight, window.innerWidth * 9 / 16) / 100;  // --u in live_wall.css
    if (!doc) return;
    var before = glide ? motion.measure(homes, cards) : null;
    if (!glide) motion.stop();
    drawCounts();
    drawBoard();
    drawFact();
    motion.glide(before, homes, cards).forEach(function (move) {
      var state = "";
      doc.cards.forEach(function (c) { if (String(c.id) === move.id) state = c.state; });
      [lineOf(move.from), lineOf(move.to)].forEach(function (key) {
        if (key !== null) motion.heat(key, COLOUR[state] || "s-prog", LIGHT_MS);
      });
    });
    motion.wires();  // after the glide, so that its lines are marked
  }

  function tick() {
    var d = local(serverNow());
    set(clock, "textContent", hm(d) + ":" + pad(d.getUTCSeconds()));
    set(date, "textContent", DAYS[d.getUTCDay()] + " " + d.getUTCDate() + " " + MONTHS[d.getUTCMonth()]);
    var ms = Date.now() - answeredAt;
    set(fresh, "textContent", ms > STALE_MS ? "not live · " + duration(ms / 1000) : "");
  }

  /* ---------- staying current, as live.js does ---------- */
  var timer = 0, busy = false, loadedAt = 0, answeredAt = Date.now(), failed = false;

  // XMLHttpRequest for its timeout. A redirect to the login page is not JSON and counts as no answer.
  function get(url, done, fail) {
    var request = new XMLHttpRequest();
    request.open("GET", url);
    request.timeout = TIMEOUT_MS;
    request.setRequestHeader("Cache-Control", "no-cache");
    request.onload = function () {
      var body;
      try {
        if (request.status !== 200) throw new Error(url + ": " + request.status);
        body = JSON.parse(request.responseText);
      } catch (error) {
        fail(error);
        return;
      }
      done(body);
    };
    request.onerror = request.ontimeout = request.onabort = function () { fail(new Error(url + ": no answer")); };
    request.send();
  }

  function settle(error) {
    failed = !!error;
    if (error) console.warn("live wall:", error);
    else answeredAt = Date.now();
    busy = false;
    tick();
    if (!document.hidden) timer = window.setTimeout(poll, POLL_MS);
  }

  function load() {
    var started = hides;
    get("/live/data", function (next) {
      try {
        var apart = Date.parse(next.at) - Date.now();
        skew = Math.abs(apart) > SKEW_MS ? apart : 0;
        doc = next;
        draw(!still);
        if (started === hides) still = false;  // an answer asked for before the tab was hidden does not count
      } catch (error) {
        settle(error);
        return;
      }
      loadedAt = Date.now();
      settle();
    }, settle);
  }

  function poll() {
    if (busy || document.hidden) return;
    window.clearTimeout(timer);
    busy = true;
    // Cards also go quiet and leave by the clock alone, so the data is loaded every minute whatever the version.
    if (!doc || failed || Date.now() - loadedAt >= RELOAD_MS) {
      load();
      return;
    }
    get("/live/version", function (answer) {
      if (answer.version !== doc.version) load();
      else settle();
    }, settle);
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      window.clearTimeout(timer);
      still = true;
      hides += 1;
      motion.stop();
      return;
    }
    loadedAt = 0;  // catch up now
    poll();
  });
  window.addEventListener("resize", function () { draw(false); });
  window.setInterval(tick, 500);
  window.setInterval(function () { draw(true); }, AGE_MS);  // the times and fills move on between loads
  tick();
  poll();
})();
