// Graph tab project dropdown (task 1000): All / None toggles; Show is disabled while nothing is ticked.
(function () {
  var form = document.querySelector("[data-graph-projects]");
  if (!form) return;
  var boxes = form.querySelectorAll('input[name="project"]');
  var apply = form.querySelector("[data-apply]");
  function sync() {
    var on = 0;
    boxes.forEach(function (b) { if (b.checked) on++; });
    apply.disabled = on === 0;
    apply.textContent = on === 0 ? "Pick a project" : "Show";
  }
  form.addEventListener("click", function (e) {
    var t = e.target.closest("[data-select]");
    if (!t) return;
    var all = t.getAttribute("data-select") === "all";
    boxes.forEach(function (b) { b.checked = all; });
    sync();
  });
  form.addEventListener("change", sync);
  // All ticked is the default view: submit without parameters so the URL stays the bare path (Graph and Finance, task 1592).
  form.addEventListener("submit", function (e) {
    var on = 0;
    boxes.forEach(function (b) { if (b.checked) on++; });
    if (on === boxes.length) { e.preventDefault(); window.location.href = form.getAttribute("action") || "/graph"; }
  });
  sync();
})();
