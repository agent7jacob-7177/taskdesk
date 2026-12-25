/* Render Mermaid diagrams in wiki pages (deferred).
   Follows the page theme (dark/light/auto) and keeps source visible on parse errors. */
(function () {
  "use strict";

  if (!window.mermaid) { return; }

  var nodes = Array.prototype.slice.call(document.querySelectorAll("pre.mermaid"));
  if (!nodes.length) { return; }

  var items = nodes.map(function (el) {
    return { el: el, source: el.textContent || "" };
  });

  var seq = 0;
  var generation = 0;

  function isDark() {
    var pick = document.documentElement.getAttribute("data-theme");
    if (pick === "dark") { return true; }
    if (pick === "light") { return false; }
    return !window.matchMedia || !window.matchMedia("(prefers-color-scheme: light)").matches;
  }

  function renderOne(item, gen) {
    var id = "wiki-mermaid-" + (++seq);
    window.mermaid.render(id, item.source).then(function (res) {
      if (gen !== generation) { return; }
      var parser = new DOMParser();
      var doc = parser.parseFromString(res.svg, "image/svg+xml");
      if (doc.querySelector("parsererror") || !doc.documentElement) {
        item.el.textContent = item.source;
        item.el.removeAttribute("data-processed");
        return;
      }
      var svg = document.importNode(doc.documentElement, true);
      // On a phone a wide diagram scrolls sideways instead of shrinking until its text is unreadable.
      var natural = parseFloat(svg.style.maxWidth) || 0;
      if (natural) { svg.style.minWidth = Math.min(natural, 760) + "px"; }
      item.el.replaceChildren(svg);
      item.el.setAttribute("data-processed", "true");
      if (res.bindFunctions) { res.bindFunctions(item.el); }
    }).catch(function () {
      if (gen !== generation) { return; }
      item.el.textContent = item.source;
      item.el.removeAttribute("data-processed");
    });
  }

  function renderAll() {
    var gen = ++generation;
    window.mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: isDark() ? "dark" : "default",
      suppressErrorRendering: true
    });
    items.forEach(function (item) {
      renderOne(item, gen);
    });
  }

  renderAll();

  if (window.MutationObserver) {
    new MutationObserver(function () {
      renderAll();
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  if (window.matchMedia) {
    var mq = window.matchMedia("(prefers-color-scheme: light)");
    if (mq.addEventListener) {
      mq.addEventListener("change", function () {
        if (!document.documentElement.hasAttribute("data-theme")) {
          renderAll();
        }
      });
    }
  }
})();
