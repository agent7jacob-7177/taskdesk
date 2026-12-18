/* Attachments lightbox (task 992). Loaded by base.html. The partial arrives through htmx, so everything is
   event delegation on document. No inline scripts, no HTML strings: the overlay is built with createElement.
   - click on a thumbnail ([data-att-full]) opens the full image in an overlay (a modified click or middle
     click keeps the normal link behaviour)
   - Esc or a click outside the image closes it and puts focus back on the thumbnail
   - left/right arrows (and the buttons) move between the images of the same task list */
(function () {
  "use strict";
  if (window.taskdeskAttachments) { return; }

  var box = null, img, cap, prev, next, close, items = [], at = 0, opener = null;

  function button(cls, label, text) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.setAttribute("aria-label", label);
    b.textContent = text;
    return b;
  }

  function build() {
    box = document.createElement("div");
    box.className = "att-lb";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-label", "Image");
    img = document.createElement("img");
    img.alt = "";
    cap = document.createElement("div");
    cap.className = "lb-cap";
    close = button("lb-close", "Close", "×");
    prev = button("lb-prev", "Previous image", "‹");
    next = button("lb-next", "Next image", "›");
    box.appendChild(img);
    box.appendChild(cap);
    box.appendChild(close);
    box.appendChild(prev);
    box.appendChild(next);
    box.addEventListener("click", function (ev) {
      if (ev.target === close) { shut(); }
      else if (ev.target === prev) { show(at - 1); }
      else if (ev.target === next) { show(at + 1); }
      else if (ev.target !== img && ev.target !== cap) { shut(); }
    });
  }

  function show(i) {
    if (!items.length) { return; }
    at = (i + items.length) % items.length;
    var a = items[at];
    img.src = a.getAttribute("href");
    var title = a.getAttribute("data-att-title") || "";
    img.alt = title;
    cap.textContent = title + (items.length > 1 ? "  (" + (at + 1) + " / " + items.length + ")" : "");
    prev.hidden = next.hidden = items.length < 2;
  }

  function open(link) {
    var list = link.closest(".att-list");
    items = Array.prototype.slice.call((list || document).querySelectorAll("a[data-att-full]"));
    opener = link;
    if (!box) { build(); }
    document.body.appendChild(box);
    show(Math.max(items.indexOf(link), 0));
    close.focus();
  }

  function shut() {
    if (!box || !box.parentNode) { return; }
    box.parentNode.removeChild(box);
    img.removeAttribute("src");
    if (opener && document.contains(opener)) { opener.focus(); }
    opener = null;
  }

  document.addEventListener("click", function (ev) {
    var link = ev.target.closest ? ev.target.closest("a[data-att-full]") : null;
    if (!link || ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) { return; }
    ev.preventDefault();
    open(link);
  });

  document.addEventListener("keydown", function (ev) {
    if (!box || !box.parentNode) { return; }
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); shut(); }
    else if (ev.key === "ArrowLeft") { ev.preventDefault(); show(at - 1); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); show(at + 1); }
    else if (ev.key === "Tab") {
      var f = [close, prev, next].filter(function (b) { return !b.hidden; });
      var i = f.indexOf(document.activeElement);
      ev.preventDefault();
      f[(i + (ev.shiftKey ? f.length - 1 : 1)) % f.length].focus();
    }
  }, true);

  window.taskdeskAttachments = {};
})();
