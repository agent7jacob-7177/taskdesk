/* Global search box (piece A3): Cmd+K, Ctrl+K, / and phone search button; keys 1-5 open the five pages.
   No eval, no dynamic markup insertion: all server text is written with textContent. */
(function () {
  "use strict";

  var DEBOUNCE_MS = 120;
  var FALLBACK_PAGES = ["/live", "/finance/usage", "/calendar", "/tasks", "/wiki"];
  var GROUPS = [
    ["pages", "Page"],
    ["tasks", "Task"],
    ["projects", "Project"],
    ["wiki", "Wiki"]
  ];
  var FOCUSABLE = 'input:not([disabled]):not([type="hidden"]), button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';

  var seq = 0;
  var timer = null;
  var returnTo = null;
  var selected = 0;
  var items = [];
  var shownFor = null;     // the query the rows on screen belong to
  var openWhenShown = false;  // Enter came before the rows of what is typed

  function el(id) { return document.getElementById(id); }
  function isFindOpen() {
    var ov = el("find");
    return Boolean(ov && !ov.hidden);
  }

  function appOverlaysOpen() {
    return ["dialog", "panel"].some(function (id) {
      var node = el(id);
      return node && node.firstElementChild !== null;
    });
  }

  function anyDialogOpen() {
    if (isFindOpen() || appOverlaysOpen()) { return true; }
    var dlgs = document.querySelectorAll('dialog[open], [role="dialog"]');
    for (var i = 0; i < dlgs.length; i += 1) {
      var dlg = dlgs[i];
      if (dlg.closest && dlg.closest("#find")) { continue; }
      if (dlg.closest && dlg.closest("[hidden]")) { continue; }
      if (window.getComputedStyle(dlg).display !== "none") { return true; }
    }
    return false;
  }

  function typing(node) {
    if (!node || !node.tagName) { return false; }
    if (node.isContentEditable) { return true; }
    var tag = node.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
  }

  function safeHref(href) {
    if (typeof href !== "string" || !href) { return "#"; }
    if (href.indexOf("/") === 0 && href.indexOf("//") !== 0) { return href; }
    try {
      var parsed = new URL(href);
      if (parsed.protocol === "https:" || parsed.protocol === "http:") { return href; }
    } catch (e) { /* invalid URL */ }
    return "#";
  }

  function pageHrefs() {
    var links = document.querySelectorAll(".sidebar .nav a.navlink[href]");
    if (links.length >= 5) {
      var out = [];
      for (var i = 0; i < 5; i += 1) {
        out.push(links[i].getAttribute("href"));
      }
      return out;
    }
    return FALLBACK_PAGES;
  }

  function makeItem(kindLabel, text, sub, href, extraClass, idx) {
    var a = document.createElement("a");
    a.className = "find-item" + (extraClass ? " " + extraClass : "");
    a.id = "find-opt-" + idx;
    a.setAttribute("role", "option");
    a.setAttribute("aria-selected", "false");
    var url = safeHref(href);
    a.setAttribute("href", url);
    if (url.indexOf("http") === 0) {
      a.setAttribute("target", "_blank");
      a.setAttribute("rel", "noopener noreferrer");
    }

    var kindSpan = document.createElement("span");
    kindSpan.className = "find-kind";
    kindSpan.textContent = kindLabel;

    var mainSpan = document.createElement("span");
    mainSpan.className = "find-main";

    var txtSpan = document.createElement("span");
    txtSpan.className = "find-txt";
    txtSpan.textContent = text || "";
    mainSpan.appendChild(txtSpan);

    if (sub) {
      var subSpan = document.createElement("span");
      subSpan.className = "find-sub";
      subSpan.textContent = sub;
      mainSpan.appendChild(subSpan);
    }

    a.appendChild(kindSpan);
    a.appendChild(mainSpan);
    a.addEventListener("click", function () { closeFind(false); });
    return a;
  }

  function syncSelection() {
    var input = el("find-in");
    for (var i = 0; i < items.length; i += 1) {
      var on = i === selected;
      items[i].classList.toggle("on", on);
      items[i].setAttribute("aria-selected", on ? "true" : "false");
    }
    if (input) {
      if (items[selected]) {
        input.setAttribute("aria-activedescendant", items[selected].id);
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }
    if (items[selected] && items[selected].scrollIntoView) {
      items[selected].scrollIntoView({ block: "nearest" });
    }
  }

  function renderResults(data, query) {
    var list = el("find-list");
    if (!list) { return; }
    var nodes = [];
    items = [];
    var idx = 0;

    GROUPS.forEach(function (pair) {
      var key = pair[0];
      var label = pair[1];
      var rows = (data && Array.isArray(data[key])) ? data[key] : [];
      rows.forEach(function (entry) {
        if (!entry || typeof entry.text !== "string") { return; }
        var row = makeItem(label, entry.text, entry.sub || "", entry.href || "#", "", idx++);
        nodes.push(row);
        items.push(row);
      });
    });

    if (items.length === 0 && query) {
      var empty = document.createElement("div");
      empty.className = "find-empty";
      empty.textContent = "No quick matches";
      nodes.push(empty);
    }

    var wikiText = query ? ('Search the wiki for "' + query + '"') : "Search the wiki for \u2026";
    var wikiHref = query ? ("/wiki/search?q=" + encodeURIComponent(query)) : "/wiki/search";
    var wikiMore = makeItem("Wiki", wikiText, "Full-text search", wikiHref, "find-more", idx++);
    nodes.push(wikiMore);
    items.push(wikiMore);

    list.replaceChildren.apply(list, nodes);
    selected = 0;
    shownFor = query;
    syncSelection();
    if (openWhenShown) {
      openWhenShown = false;
      activateSelected();
    }
  }

  function runSearch(rawQuery) {
    var mySeq = ++seq;
    var trimmed = (rawQuery || "").trim();
    window.fetch("/find?q=" + encodeURIComponent(trimmed), {
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (resp) {
      if (!resp.ok) { throw new Error("find " + resp.status); }
      return resp.json();
    }).then(function (data) {
      if (mySeq !== seq || !isFindOpen()) { return; }
      renderResults(data, trimmed);
    }).catch(function () {
      if (mySeq !== seq || !isFindOpen()) { return; }
      renderResults({ pages: [], tasks: [], projects: [], wiki: [] }, trimmed);
    });
  }

  function openFind() {
    var ov = el("find");
    var input = el("find-in");
    if (!ov || !input) { return; }
    if (isFindOpen()) {
      input.focus();
      if (input.select) { input.select(); }
      return;
    }
    returnTo = document.activeElement;
    document.querySelectorAll("details.menu[open]").forEach(function (m) {
      m.removeAttribute("open");
    });
    openWhenShown = false;
    ov.hidden = false;
    document.body.classList.add("has-overlay");
    input.value = "";
    renderResults({ pages: [], tasks: [], projects: [], wiki: [] }, "");
    input.focus();
    runSearch("");
  }

  function closeFind(restoreFocus) {
    var ov = el("find");
    if (!ov || ov.hidden) { return; }
    if (timer) { window.clearTimeout(timer); timer = null; }
    seq += 1;
    ov.hidden = true;
    if (!appOverlaysOpen()) {
      document.body.classList.remove("has-overlay");
    }
    var back = returnTo;
    returnTo = null;
    if (restoreFocus !== false && back && document.contains(back) && typeof back.focus === "function") {
      back.focus();
    }
  }

  function trapTab(ev) {
    var box = document.querySelector("#find .find-box");
    if (!box) { return; }
    var focusables = Array.prototype.slice.call(box.querySelectorAll(FOCUSABLE)).filter(function (n) {
      return n.offsetParent !== null || n === document.activeElement;
    });
    if (!focusables.length) { ev.preventDefault(); return; }
    var first = focusables[0];
    var last = focusables[focusables.length - 1];
    if (!box.contains(document.activeElement)) {
      ev.preventDefault();
      first.focus();
    } else if (ev.shiftKey && document.activeElement === first) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && document.activeElement === last) {
      ev.preventDefault();
      first.focus();
    }
  }

  function activateSelected() {
    var item = items[selected];
    if (!item) { return; }
    item.click();
  }

  function onKeyDown(ev) {
    var key = ev.key;
    if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && key && key.toLowerCase() === "k") {
      ev.preventDefault();
      ev.stopPropagation();
      openFind();
      return;
    }

    if (isFindOpen()) {
      if (key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        closeFind(true);
      } else if (key === "Tab") {
        ev.stopPropagation();
        trapTab(ev);
      } else if (key === "ArrowDown") {
        ev.preventDefault();
        if (items.length) {
          selected = Math.min(items.length - 1, selected + 1);
          syncSelection();
        }
      } else if (key === "ArrowUp") {
        ev.preventDefault();
        if (items.length) {
          selected = Math.max(0, selected - 1);
          syncSelection();
        }
      } else if (key === "Enter") {
        var box = document.querySelector("#find .find-box");
        var activeLink = document.activeElement && document.activeElement.closest &&
          document.activeElement.closest("#find .find-item");
        if (activeLink) {
          closeFind(false);
          return;
        }
        if (box && box.contains(document.activeElement) && items[selected]) {
          ev.preventDefault();
          ev.stopPropagation();
          var input = el("find-in");
          if (document.activeElement === input && input.value.trim() !== shownFor) {
            openWhenShown = true;  // the rows still belong to an earlier query: open the first of the new ones
            if (timer) {
              window.clearTimeout(timer);
              timer = null;
              runSearch(input.value);
            }
          } else {
            activateSelected();
          }
        }
      }
      return;
    }

    if (ev.ctrlKey || ev.metaKey || ev.altKey) { return; }
    if (typing(ev.target) || typing(document.activeElement)) { return; }
    if (anyDialogOpen()) { return; }

    if (key === "/") {
      ev.preventDefault();
      ev.stopPropagation();
      openFind();
      return;
    }

    if (!ev.shiftKey && key >= "1" && key <= "5") {
      var targets = pageHrefs();
      var href = targets[Number(key) - 1];
      if (href) {
        ev.preventDefault();
        window.location.assign(href);
      }
    }
  }

  function wire() {
    var ov = el("find");
    var input = el("find-in");
    if (!ov || !input) { return; }

    input.addEventListener("input", function () {
      var q = input.value;
      openWhenShown = false;
      if (timer) { window.clearTimeout(timer); }
      timer = window.setTimeout(function () {
        timer = null;
        runSearch(q);
      }, DEBOUNCE_MS);
    });

    ov.addEventListener("click", function (ev) {
      if (ev.target === ov || ev.target.closest("[data-find-close]")) {
        ev.preventDefault();
        closeFind(true);
      }
    });
  }

  document.addEventListener("click", function (ev) {
    var trigger = ev.target.closest("[data-find]");
    if (trigger) {
      ev.preventDefault();
      openFind();
    }
  });

  document.addEventListener("keydown", onKeyDown, true);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
