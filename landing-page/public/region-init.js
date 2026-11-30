// Runs in <head> before first paint.
// 1. Marks JS as available (html.js), for styles that only apply when the page script will run.
// 2. On the AU page (/) a visitor who chose UK last time is sent to /uk/ straight away; on /uk/ the
//    URL always wins. Storage can be blocked, so every access is guarded.
(function () {
  var root = document.documentElement;
  root.classList.add('js');

  try {
    var path = location.pathname;
    if (/^\/uk(\/|$)/.test(path)) return;
    var saved = localStorage.getItem('region');
    if (saved === 'uk') {
      // Go to the UK page itself (audit FRONT-05): its canonical link and structured data are UK's.
      // Before first paint, so the AU page is never shown.
      location.replace('/uk/' + location.search + location.hash);
      root.setAttribute('data-region', 'uk');
      root.setAttribute('lang', 'en-GB');
    }
  } catch {
    /* storage unavailable: keep the page's own region */
  }
})();
