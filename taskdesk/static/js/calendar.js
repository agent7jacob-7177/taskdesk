/* Calendar Month view: on phones, scroll today's cell below the sticky bar. */
(function () {
  if (location.hash) return;
  if (!window.matchMedia("(max-width: 719.98px)").matches) return;
  var today = document.querySelector(".mgrid .mc.today:not(.out)");
  if (!today) return;
  var bar = document.querySelector(".mbar");
  var offset = bar ? bar.getBoundingClientRect().height + 8 : 0;
  var y = today.getBoundingClientRect().top + window.scrollY - offset;
  if (y > 0) window.scrollTo({ top: y, behavior: "instant" });
})();
