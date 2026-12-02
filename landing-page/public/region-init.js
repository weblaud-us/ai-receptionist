// Runs in <head> before first paint.
// 1. Marks JS as available (html.js), for styles that only apply when the page script will run.
// 2. On the AU page (/) a visitor who chose UK or Ireland last time is sent to /uk/ or /ie/ straight
//    away; on /uk/ and /ie/ the URL always wins. Storage can be blocked, so every access is guarded.
(function () {
  var root = document.documentElement;
  root.classList.add('js');

  try {
    var path = location.pathname;
    if (/^\/(uk|ie)(\/|$)/.test(path)) return;
    var saved = localStorage.getItem('region');
    var lang = { uk: 'en-GB', ie: 'en-IE' }[saved];
    if (lang) {
      // Go to that region's page itself (audit FRONT-05): its canonical link and structured data are
      // that region's. Before first paint, so the AU page is never shown.
      location.replace('/' + saved + '/' + location.search + location.hash);
      root.setAttribute('data-region', saved);
      root.setAttribute('lang', lang);
    }
  } catch {
    /* storage unavailable: keep the page's own region */
  }
})();
