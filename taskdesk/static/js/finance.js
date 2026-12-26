// Finance (tasks 1592, 1593): a secondary table (details.more) is open on a desktop and closed on a phone;
// project dropdown (All / None toggles; Show is disabled while nothing is ticked; all ticked = bare path).
(function () {
  if (window.matchMedia("(min-width: 720px)").matches) {
    document.querySelectorAll("details.more").forEach(function (d) { d.open = true; });
  }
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
  form.addEventListener("submit", function (e) {
    var on = 0;
    boxes.forEach(function (b) { if (b.checked) on++; });
    if (on === boxes.length) {
      e.preventDefault();
      var action = form.getAttribute("action") || "/finance";
      var params = new URLSearchParams();
      form.querySelectorAll('input[type="hidden"]').forEach(function (inp) {
        if (inp.name && inp.value) params.set(inp.name, inp.value);
      });
      var qs = params.toString();
      window.location.href = qs ? action + "?" + qs : action;
    }
  });
  sync();
})();
