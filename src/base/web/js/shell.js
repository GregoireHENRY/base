// The terminal of Files: a shell on the computer shown, opened in the folder shown, beside the folder,
// so that what it does there (a zip unzipped) shows in the folder. It runs on its computer, not in the page: a page
// that goes (closed, reloaded, a phone asleep) attaches to it again, with what it printed meanwhile.
import { h, api, toast } from './ui.js';
import { terminal, phoneKeys } from './term.js';

// a phone: typed through a box (its keyboard composes words), with the keys it lacks
export const coarse = matchMedia('(pointer: coarse)').matches;

export class Shell {
  // where: { root, path } for a new shell in that folder, or { id } for one running already
  constructor(node, where, { home, onOutput, onHide, onClosed } = {}) {
    this.node = node;
    this.home = home || ''; // the computer's home folder, shown as ~
    this.id = where.id || null;
    this.root = where.root;
    this.path = where.path || '';
    this.have = null; // where the page is in all the shell printed
    this.ws = null;
    this.started = false;
    this.ended = null; // its exit code, once it ended (-1: it could not be reached or opened)
    this.closing = false;
    this.tries = 0;
    this.lastTyped = 0;
    this.onOutput = onOutput;
    this.onHide = onHide;
    this.onClosed = onClosed;
    this.t = terminal({ send: (s) => this.send(s), onResize: (c, r) => this.resize(c, r),
      onTyped: () => { this.lastTyped = Date.now(); }, tapFocus: !coarse });
    this.status = h('span', { class: 'note' }, 'Connecting…');
    this.where = h('span', { class: 'note tterm-where' });
    this.endBtn = h('button', { title: 'Ends the shell, and what runs in it', onclick: () => this.end() }, 'End');
    this.fullBtn = h('button', { title: 'The terminal alone, on the whole screen', onclick: () => this.full() }, 'Full screen');
    const keys = coarse ? phoneKeys(this.t) : null;
    if (keys) this.t.el.addEventListener('click', () => { if (!String(getSelection())) keys.querySelector('input').focus(); });
    this.panel = h('div', { class: 'pv termpv' },
      h('div', { class: 'bar' }, h('span', { class: 'note', style: 'color:var(--ink)' }, 'Terminal'), this.where, this.status,
        h('span', { class: 'grow' }), this.fullBtn,
        h('button', { title: 'Out of sight: it keeps running, and Terminal shows it again', onclick: () => this.onHide && this.onHide() }, 'Hide'),
        this.endBtn),
      h('div', { class: 'viewer termbox' }, this.t.el), keys);
  }

  // shown in the page: fitted to its place, then connected (once)
  start() {
    this.t.fit();
    this.t.redraw();
    if (!this.started) { this.started = true; this.connect(); }
  }

  connect() {
    if (this.closing || this.ended !== null) return;
    const [cols, rows] = this.t.size();
    const q = this.id ? { id: this.id, since: this.have } : { root: this.root, path: this.path, cols, rows };
    const params = new URLSearchParams(Object.entries(q).filter(([, v]) => v !== null && v !== undefined).map(([k, v]) => [k, String(v)]));
    const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/terminals/${encodeURIComponent(this.node)}?${params}`);
    this.ws = ws;
    const fresh = !this.id; // a shell opened by this connection: all it prints is new (its questions answered)
    let first = true;
    ws.onmessage = (ev) => {
      let d;
      try { d = JSON.parse(ev.data); } catch (e) { return; }
      if (d.t === 'hello') {
        this.id = d.id;
        this.tries = 0;
        const cwd = d.cwd || '';
        const home = this.home && cwd.toLowerCase().startsWith(this.home.toLowerCase()) ? this.home : '';
        this.where.textContent = `${d.shell || 'shell'} · ${home ? `~${cwd.slice(home.length)}` : cwd}`;
        this.where.title = `Opened in ${cwd}`;
        this.setStatus('');
        const [c, r] = this.t.size();
        this.resize(c, r); // this page's size, whatever another page made it
      } else if (d.t === 'out') {
        if (d.reset) this.t.reset();
        // printed before this page attached: drawn, but a question in it (where is the cursor?) is not answered again
        this.t.write(d.text, fresh || !first);
        first = false;
        this.have = d.to;
        if (d.text && this.onOutput) this.onOutput();
      } else if (d.t === 'end') {
        this.ended = d.code ?? 0;
        // its exit code, when it ended by itself (ended from here, it is Windows's 1 for a process stopped)
        this.setStatus(this.ending ? 'ended' : d.code ? `ended (exit code ${d.code})` : 'ended');
        this.endBtn.textContent = 'Close';
        this.endBtn.title = 'Closes this ended terminal';
        if (this.onOutput) this.onOutput();
      } else if (d.t === 'error') {
        this.setStatus(d.message || 'failed', true);
        if (d.code !== 'offline' && d.code !== 'timeout') { // gone, refused, or never opened: no trying again
          this.ended = -1;
          this.endBtn.textContent = 'Close';
        }
      }
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (this.closing || this.ended !== null) return;
      if (!this.id) { // never opened: trying again could open a second shell
        this.ended = -1;
        this.setStatus('Not opened: base out of reach, or this device logged out', true);
        this.endBtn.textContent = 'Close';
        return;
      }
      this.tries += 1;
      this.setStatus(this.tries > 2 ? `${this.node} out of reach: trying again…` : 'Reconnecting…');
      setTimeout(() => this.connect(), Math.min(10000, 300 * 2 ** Math.min(this.tries, 6)));
    };
  }

  setStatus(text, bad = false) {
    this.status.textContent = text;
    this.status.classList.toggle('err', bad);
  }

  send(s) {
    if (this.ended !== null) return;
    if (this.ws && this.ws.readyState === WebSocket.OPEN && this.id) this.ws.send(JSON.stringify({ in: s }));
    else toast('Not connected to the terminal: what was typed is not sent');
  }

  resize(cols, rows) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN && this.id) this.ws.send(JSON.stringify({ size: [cols, rows] }));
  }

  full() {
    const on = this.panel.classList.toggle('tfull');
    this.fullBtn.textContent = on ? 'Exit full screen' : 'Full screen';
    requestAnimationFrame(() => { this.t.fit(); if (!coarse) this.t.focus(); });
  }

  async end() {
    if (this.ended !== null || !this.id) { this.close(); if (this.onClosed) this.onClosed(); return; }
    if (!confirm(`End this terminal on ${this.node}? What runs in it stops.`)) return;
    this.ending = true;
    try {
      await api('POST', `/api/terminals/${encodeURIComponent(this.node)}/${encodeURIComponent(this.id)}/close`);
    } catch (e) { this.ending = false; toast(e.message, 6000); }
  }

  // this page lets go of it (a shell still running keeps running on its computer)
  close() {
    this.closing = true;
    this.panel.classList.remove('tfull');
    if (this.ws) {
      try { this.ws.close(); } catch (e) { /* closed already */ }
      this.ws = null;
    }
  }
}
