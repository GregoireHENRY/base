// The theme chosen with ☀/☾, set before the page draws so it never flashes the other one. Then the colour of the
// phone's status bar, in base installed as an app: the top bar's (--head), for the theme in use.
(function () {
  try {
    const t = localStorage.getItem('base-theme');
    if (t === 'light' || t === 'dark') document.documentElement.dataset.theme = t;
  } catch (e) { /* private window: the system's choice */ }
  const bar = document.querySelector('meta[name="theme-color"]');
  const head = getComputedStyle(document.documentElement).getPropertyValue('--head').trim();
  if (bar && head) bar.content = head;
  if (head && window.BaseApp && window.BaseApp.bars) window.BaseApp.bars(head); // the Android app's own bars
})();
