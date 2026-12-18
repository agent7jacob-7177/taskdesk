// Finance (task 1593): a secondary table (details.more) is open on a desktop and closed on a phone.
(function () {
  if (!window.matchMedia("(min-width: 720px)").matches) return;
  document.querySelectorAll("details.more").forEach(function (d) { d.open = true; });
})();
