/* Applies the saved theme before first paint. Loaded in <head> without defer.
   localStorage "taskdesk-theme": "auto" (default, follows the system) | "dark" | "light". */
(function () {
  var pick = null;
  try { pick = window.localStorage.getItem("taskdesk-theme"); } catch (e) { pick = null; }
  var root = document.documentElement;
  if (pick === "dark" || pick === "light") {
    root.setAttribute("data-theme", pick);
  } else {
    root.removeAttribute("data-theme");
  }
})();
