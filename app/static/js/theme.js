/* Sets the theme before the first paint.  Dark is the default; the choice is remembered in this browser. */
(function () {
  let t = null;
  try { t = localStorage.getItem('mwdash.theme') } catch (e) { /* storage blocked: keep the default */ }
  document.documentElement.dataset.theme = t === 'light' ? 'light' : 'dark';
})();
