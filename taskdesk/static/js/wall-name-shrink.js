// shrink the corner name so it stays on one line inside its corner (task 2853)
(function () {
  function shrink() {
    var el = document.querySelector('[data-wall-name]');
    if (!el) return;
    var container = el.parentElement;
    var cw = container.clientWidth;
    var fs = parseFloat(getComputedStyle(el).fontSize);
    var step = 0.3;
    for (var i = 0; i < 40; i++) {
      if (el.scrollWidth <= cw + 1) break;
      el.style.fontSize = (fs * (1 - step)).toFixed(2) + 'px';
      fs *= (1 - step);
    }
    el.removeAttribute('data-wall-name');
  }
  shrink();
  var resizeTimer;
  window.addEventListener('resize', function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(shrink, 100);
  });
})();
