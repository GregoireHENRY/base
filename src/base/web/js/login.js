// The login page: the key, once per device; the device's name is guessed from the browser and can be changed.
// A browser already logged in gets this page too when it comes from elsewhere: the cookie is SameSite=Strict, so the
// phone's home-screen app (and a link in another app) arrives without it (the app installed from Brave
// asked for the key Brave had). A request from this page is same-site and carries it: when it is good, on to the app,
// before the form shows.
(function () {
  const form = document.getElementById('login');
  const key = document.getElementById('key');
  const msg = document.getElementById('msg');
  const device = document.getElementById('device');
  const button = form.querySelector('button');
  const ua = navigator.userAgent;
  const os = /iPhone|iPad/.test(ua) ? 'iPhone' : /Android/.test(ua) ? 'Android' : /Mac/.test(ua) ? 'Mac'
    : /Windows/.test(ua) ? 'Windows' : /Linux/.test(ua) ? 'Linux' : 'device';
  const browser = /Firefox/.test(ua) ? 'Firefox' : /Edg\//.test(ua) ? 'Edge' : /Chrome/.test(ua) ? 'Chrome'
    : /Safari/.test(ua) ? 'Safari' : '';
  device.value = browser ? `${os} · ${browser}` : os;

  // on to the app: / loaded again from this page, a same-site visit that carries the cookie. Not '/#view': from
  // '/#view' that is only a jump within this page, which stayed on the form (the view goes to app.js instead).
  // 'base-entered' is cleared by the app once it loads: met here again just after, the cookie didn't go with that
  // visit either, and going again would loop.
  function enter() {
    try {
      if (location.hash) sessionStorage.setItem('base-view', location.hash);
      sessionStorage.setItem('base-entered', String(Date.now()));
    } catch (e) { /* no view kept */ }
    location.replace('/');
  }
  function ask(note) {
    form.classList.remove('wait', 'asking');
    key.hidden = device.hidden = button.hidden = false;
    if (note) msg.textContent = note;
    key.focus();
  }
  // a new device waits for your OK, given on a device already in: the code shown here is the one to find there;
  // this page asks every few seconds whether it came, and goes on by itself
  function waiting(code, name) {
    form.classList.remove('wait');
    form.classList.add('asking'); // not 'waiting': the Agents page's banner of that name
    key.hidden = device.hidden = button.hidden = true;
    const line = (text, cls) => { const d = document.createElement('div'); d.textContent = text; if (cls) d.className = cls; return d; };
    msg.replaceChildren(
      line(`Waiting for your OK: on a device already in base, open the Inbox (or Activity, Devices) and allow "${name}".`),
      line(code, 'code'),
      line('Allow it there only if it shows this same code. This page goes on by itself once it is allowed.', 'muted small'));
    setTimeout(poll, 3000);
  }
  async function poll() {
    try {
      const d = await (await fetch('/api/login/status', { credentials: 'same-origin' })).json();
      if (d.state === 'in') { enter(); return; }
      if (d.state === 'out') { ask('Not let in: refused, or it waited too long. Type the key again to ask again.'); return; }
    } catch (e) { /* base out of reach a moment: asked again */ }
    setTimeout(poll, 3000);
  }
  let again = false;
  try { again = Date.now() - Number(sessionStorage.getItem('base-entered') || 0) < 15000; } catch (e) { /* not known */ }
  fetch('/api/login/status', { credentials: 'same-origin' }).then((r) => r.json()).then((d) => {
    if (d.state === 'waiting') waiting(d.code, d.name);
    else if (d.state === 'in' && !again) enter();
    else ask();
  }, () => ask());

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    msg.textContent = '…';
    try {
      const r = await fetch('/api/login', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-Base': '1' },
        body: JSON.stringify({ key: key.value.trim(), device: device.value.trim() }),
      });
      if (r.status === 202) { const d = await r.json(); waiting(d.code, device.value.trim() || 'device'); return; }
      if (r.ok) { enter(); return; }
      const data = await r.json().catch(() => ({}));
      msg.textContent = (data.error && data.error.message) || 'Refused';
    } catch (err) {
      msg.textContent = 'base is unreachable';
    }
  });
})();
