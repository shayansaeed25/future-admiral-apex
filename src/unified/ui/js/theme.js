/* Applied before first paint so there is no dark/light flash. */
(function () {
  try {
    var t = localStorage.getItem('na_theme');
    if (t === 'light' || t === 'dark') document.documentElement.setAttribute('data-theme', t);
  } catch (e) { /* storage blocked */ }
})();
