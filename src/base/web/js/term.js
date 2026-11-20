// A terminal in the page, for the shells Files opens on the computers: what the shell prints,
// drawn as an xterm draws it, and what is typed, sent to it. Plain DOM, one element per line and one span per run of
// the same look, so text selects and copies as text; nothing loaded from elsewhere (the page runs no code but base's
// own). It understands what shells and the usual programs send, xterm's sequences: PowerShell through ConPTY (which
// draws with them), zsh, bash, less, vim, top.
import { h } from './ui.js';

const BACK_MAX = 3000; // lines kept above the screen
const GROUND = 0, ESC = 1, CSI = 2, OSC = 3, STR = 4, CHARSET = 5, SKIP = 6, OSC_ESC = 7, STR_ESC = 8;
// DEC's line drawing (ESC ( 0), with which some programs draw their boxes
const DEC = { '`': '◆', a: '▒', f: '°', g: '±', j: '┘', k: '┐', l: '┌', m: '└', n: '┼', o: '⎺', p: '⎻', q: '─',
  r: '⎼', s: '⎽', t: '├', u: '┤', v: '┴', w: '┬', x: '│', y: '≤', z: '≥', '{': 'π', '|': '≠', '}': '£', '~': '·' };
// two columns: East Asian wide and full-width characters, and the emoji shown as pictures
const WIDE = /[ᄀ-ᅟ⌚⌛〈〉⏩-⏬⏰⏳◽◾☔☕♈-♓♿⚓⚡⚪⚫⚽⚾⛄⛅⛎⛔⛪⛲⛳⛵⛺⛽✅✊✋✨❌❎❓-❕❗➕-➗➰➿⬛⬜⭐⭕⺀-〾ぁ-㏿㐀-䶿一-鿿ꀀ-꓏ꥠ-꥿가-힣豈-﫿︐-︙︰-﹯＀-｠￠-￦\u{1f004}\u{1f0cf}\u{1f18e}\u{1f191}-\u{1f19a}\u{1f200}-\u{1f251}\u{1f300}-\u{1f320}\u{1f32d}-\u{1f335}\u{1f337}-\u{1f37c}\u{1f37e}-\u{1f393}\u{1f3a0}-\u{1f3ca}\u{1f3cf}-\u{1f3d3}\u{1f3e0}-\u{1f3f0}\u{1f3f4}\u{1f3f8}-\u{1f43e}\u{1f440}\u{1f442}-\u{1f4fc}\u{1f4ff}-\u{1f53d}\u{1f54b}-\u{1f54e}\u{1f550}-\u{1f567}\u{1f57a}\u{1f595}\u{1f596}\u{1f5a4}\u{1f5fb}-\u{1f64f}\u{1f680}-\u{1f6c5}\u{1f6cc}\u{1f6d0}-\u{1f6d2}\u{1f6d5}-\u{1f6d7}\u{1f6eb}\u{1f6ec}\u{1f6f4}-\u{1f6fc}\u{1f7e0}-\u{1f7eb}\u{1f90c}-\u{1f93a}\u{1f93c}-\u{1f945}\u{1f947}-\u{1f9ff}\u{1fa70}-\u{1faff}\u{20000}-\u{3fffd}]/u;
const ZERO = /^[\p{Mn}\p{Me}​-‏⁠-⁤︀-️]$/u; // joined to the character before

export function width(c) {
  const code = c.codePointAt(0);
  if (code < 0x300) return 1;
  if (ZERO.test(c)) return 0;
  return WIDE.test(c) ? 2 : 1;
}

class Line {
  constructor(cols, at = 0) {
    this.ch = new Array(cols).fill(' '); // each cell's character; '' for the second half of a wide one
    this.at = new Array(cols).fill(at); // each cell's look (an index in Screen.styles)
    this.wrap = false; // continued on the next line
  }
}

// What the terminal shows: its screen (and the alternate one full-screen programs draw on), cursor and modes, as
// the sequences received change them. Lines leaving the top of the main screen wait in back for the page to show.
export class Screen {
  constructor(cols, rows, answer) {
    this.cols = cols;
    this.rows = rows;
    this.answer = answer || (() => {});
    this.styles = [{}];
    this.styleIds = new Map([['', 0]]);
    this.reset();
  }

  reset() {
    this.pen = {};
    this.penId = 0;
    this.main = this.blankLines(this.rows);
    this.alt = null;
    this.lines = this.main;
    this.x = 0;
    this.y = 0;
    this.wrapNext = false; // the last column written: the next character goes to the next line
    this.top = 0;
    this.bottom = this.rows - 1;
    this.saved = null;
    this.modes = { appCursor: false, wrap: true, cursor: true, paste: false, insert: false, origin: false };
    this.tabs = this.defaultTabs(this.cols);
    this.charsets = ['B', 'B', 'B'];
    this.gl = 0;
    this.title = '';
    this.state = GROUND;
    this.buf = '';
    this.prefix = '';
    this.inter = '';
    this.bad = false;
    this.back = [];
    this.clearBack = true;
    this.altChanged = true;
    this.last = null;
    this.live = true;
    this.dirty = new Set();
    this.dirtyAll();
  }

  defaultTabs(cols) {
    const t = new Uint8Array(cols);
    for (let i = 8; i < cols; i += 8) t[i] = 1;
    return t;
  }

  blankLines(n) { return Array.from({ length: n }, () => new Line(this.cols)); }
  blank() { return new Line(this.cols, this.eraseAt()); }
  dirtyAll() { for (let y = 0; y < this.rows; y++) this.dirty.add(y); }

  // live: printed now (an answer to a question it asks is sent); else printed earlier, read again on attaching
  write(s, live = true) {
    this.live = live;
    for (const c of s) this.feed(c);
    this.live = true;
  }

  reply(s) { if (this.live) this.answer(s); }

  feed(c) {
    const code = c.codePointAt(0);
    const st = this.state;
    if (st === OSC || st === STR) {
      if (code === 0x07) { if (st === OSC) this.oscDone(); this.state = GROUND; return; }
      if (code === 0x1b) { this.state = st === OSC ? OSC_ESC : STR_ESC; return; }
      if (code === 0x18 || code === 0x1a) { this.state = GROUND; return; }
      if (st === OSC && this.buf.length < 4096) this.buf += c;
      return;
    }
    if (st === OSC_ESC || st === STR_ESC) { // ESC \ ends the string; ESC and anything else ends it and starts anew
      if (st === OSC_ESC) this.oscDone();
      this.state = GROUND;
      if (c !== '\\') { this.state = ESC; this.feed(c); }
      return;
    }
    if (code < 0x20 || code === 0x7f) { // controls act inside sequences too
      if (code === 0x1b) { this.state = ESC; return; }
      if (code === 0x18 || code === 0x1a) { this.state = GROUND; return; }
      if (code !== 0x7f) this.control(code);
      return;
    }
    switch (st) {
      case GROUND: this.print(c); return;
      case ESC: this.escape(c); return;
      case CSI: this.csiChar(c, code); return;
      case CHARSET: this.charsets[this.target] = c; this.state = GROUND; return;
      default: this.state = GROUND; // SKIP: the one character after ESC # or ESC space
    }
  }

  control(code) {
    switch (code) {
      case 0x08: this.wrapNext = false; if (this.x > 0) this.x--; return;
      case 0x09: this.tab(1); return;
      case 0x0a: case 0x0b: case 0x0c: this.index(); return;
      case 0x0d: this.x = 0; this.wrapNext = false; return;
      case 0x0e: this.gl = 1; return;
      case 0x0f: this.gl = 0; return;
      default: // the bell and the rest
    }
  }

  escape(c) {
    this.state = GROUND;
    switch (c) {
      case '[': this.state = CSI; this.buf = ''; this.prefix = ''; this.inter = ''; this.bad = false; return;
      case ']': this.state = OSC; this.buf = ''; return;
      case 'P': case 'X': case '^': case '_': this.state = STR; return;
      case '(': case ')': case '*': case '+': case '-': case '.': case '/':
        this.state = CHARSET; this.target = c === '(' ? 0 : c === ')' ? 1 : 2; return;
      case '#': case ' ': case '%': this.state = SKIP; return;
      case '7': this.saveCursor(); return;
      case '8': this.restoreCursor(); return;
      case 'D': this.index(); return;
      case 'E': this.x = 0; this.index(); return;
      case 'M': this.reverseIndex(); return;
      case 'H': this.tabs[this.x] = 1; return;
      case 'c': this.reset(); return;
      default: // keypad modes and the rest: nothing to draw
    }
  }

  csiChar(c, code) {
    if (code >= 0x40 && code <= 0x7e) { this.state = GROUND; if (!this.bad) this.csi(c); return; }
    if (code >= 0x30 && code <= 0x3f) {
      if (c === '<' || c === '=' || c === '>' || c === '?') {
        if (this.buf === '' && this.prefix === '' && this.inter === '') this.prefix = c; else this.bad = true;
      } else if (this.inter || this.buf.length > 256) this.bad = true; else this.buf += c;
      return;
    }
    if (code >= 0x20 && code <= 0x2f) { this.inter += c; return; }
    this.state = GROUND; // not part of a sequence: dropped with it
  }

  csi(f) {
    const P = this.buf === '' ? [] : this.buf.split(';');
    const num = (i, d) => { const v = parseInt(P[i], 10); return Number.isNaN(v) ? d : v; };
    const n = (i) => Math.max(1, num(i, 1)); // a count: missing or 0 is 1
    if (this.inter) { if (this.inter === '!' && f === 'p') this.softReset(); return; }
    if (this.prefix === '?') {
      if (f === 'h' || f === 'l') { for (const p of P) this.decMode(parseInt(p, 10), f === 'h'); return; }
      if (f === 'J') { this.eraseDisplay(num(0, 0)); return; }
      if (f === 'K') { this.eraseLine(num(0, 0)); return; }
      if (f === 'n' && num(0, 0) === 6) this.reply(`\x1b[?${this.y + 1};${this.x + 1}R`);
      return;
    }
    if (this.prefix === '>') { if (f === 'c') this.reply('\x1b[>0;10;1c'); return; }
    if (this.prefix) return;
    switch (f) {
      case '@': this.insertChars(n(0)); return;
      case 'A': this.moveV(-n(0)); return;
      case 'B': case 'e': this.moveV(n(0)); return;
      case 'C': case 'a': this.moveH(n(0)); return;
      case 'D': this.moveH(-n(0)); return;
      case 'E': this.moveV(n(0)); this.x = 0; return;
      case 'F': this.moveV(-n(0)); this.x = 0; return;
      case 'G': case '`': this.x = Math.min(this.cols - 1, n(0) - 1); this.wrapNext = false; return;
      case 'H': case 'f': this.cup(n(0) - 1, n(1) - 1); return;
      case 'I': this.tab(n(0)); return;
      case 'J': this.eraseDisplay(num(0, 0)); return;
      case 'K': this.eraseLine(num(0, 0)); return;
      case 'L': this.insertLines(n(0)); return;
      case 'M': this.deleteLines(n(0)); return;
      case 'P': this.deleteChars(n(0)); return;
      case 'S': this.scrollUp(n(0)); return;
      case 'T': if (P.length <= 1) this.scrollDown(n(0)); return;
      case 'X': this.eraseChars(n(0)); return;
      case 'Z': this.tab(-n(0)); return;
      case 'b': if (this.last) for (let i = Math.min(n(0), 4096); i > 0; i--) this.print(this.last); return;
      case 'c': if (num(0, 0) === 0) this.reply('\x1b[?1;2c'); return;
      case 'd': this.cup(n(0) - 1, this.x); return;
      case 'g': if (num(0, 0) === 3) this.tabs.fill(0); else if (num(0, 0) === 0) this.tabs[this.x] = 0; return;
      case 'h': case 'l': for (const p of P) if (parseInt(p, 10) === 4) this.modes.insert = f === 'h'; return;
      case 'm': this.sgr(P); return;
      case 'n':
        if (num(0, 0) === 5) this.reply('\x1b[0n');
        else if (num(0, 0) === 6) this.reply(`\x1b[${(this.modes.origin ? this.y - this.top : this.y) + 1};${this.x + 1}R`);
        return;
      case 'r': {
        const t = n(0) - 1, b = Math.min(this.rows, num(1, this.rows) || this.rows) - 1;
        if (t < b) { this.top = t; this.bottom = b; this.cup(0, 0); }
        return;
      }
      case 's': if (!P.length) this.saveCursor(); return;
      case 'u': this.restoreCursor(); return;
      case 't': if (num(0, 0) === 18) this.reply(`\x1b[8;${this.rows};${this.cols}t`); return;
      default: // the rest draws nothing
    }
  }

  decMode(p, on) {
    switch (p) {
      case 1: this.modes.appCursor = on; return;
      case 6: this.modes.origin = on; this.cup(0, 0); return;
      case 7: this.modes.wrap = on; return;
      case 25: this.modes.cursor = on; return;
      case 47: case 1047: this.altScreen(on, false); return;
      case 1048: if (on) this.saveCursor(); else this.restoreCursor(); return;
      case 1049: this.altScreen(on, true); return;
      case 2004: this.modes.paste = on; return;
      default: // mouse reports, focus events, ConPTY's win32-input-mode (keys go as VT, which it reads too)...
    }
  }

  altScreen(on, cursor) {
    if (on === (this.lines !== this.main)) return;
    if (on) {
      if (cursor) this.saveCursor();
      this.alt = this.blankLines(this.rows);
      this.lines = this.alt;
    } else {
      this.alt = null;
      this.lines = this.main;
      if (cursor) this.restoreCursor();
    }
    this.altChanged = true;
    this.dirtyAll();
  }

  saveCursor() {
    this.saved = { x: this.x, y: this.y, pen: this.pen, penId: this.penId, wrapNext: this.wrapNext,
      origin: this.modes.origin, charsets: [...this.charsets], gl: this.gl };
  }

  restoreCursor() {
    const s = this.saved;
    if (!s) { this.x = 0; this.y = 0; this.wrapNext = false; return; }
    this.x = Math.min(s.x, this.cols - 1);
    this.y = Math.min(s.y, this.rows - 1);
    this.pen = s.pen;
    this.penId = s.penId;
    this.wrapNext = s.wrapNext;
    this.modes.origin = s.origin;
    this.charsets = [...s.charsets];
    this.gl = s.gl;
  }

  softReset() {
    this.pen = {};
    this.penId = 0;
    Object.assign(this.modes, { insert: false, origin: false, wrap: true, cursor: true, appCursor: false });
    this.top = 0;
    this.bottom = this.rows - 1;
    this.saved = null;
  }

  moveV(d) { // CUU, CUD: inside the scrolling region, they stop at its edges
    let y = this.y + d;
    if (this.y >= this.top && this.y <= this.bottom) y = Math.max(this.top, Math.min(this.bottom, y));
    this.y = Math.max(0, Math.min(this.rows - 1, y));
    this.wrapNext = false;
  }

  moveH(d) {
    this.x = Math.max(0, Math.min(this.cols - 1, this.x + d));
    this.wrapNext = false;
  }

  cup(row, col) {
    const top = this.modes.origin ? this.top : 0, bottom = this.modes.origin ? this.bottom : this.rows - 1;
    this.y = Math.max(top, Math.min(bottom, row + top));
    this.x = Math.max(0, Math.min(this.cols - 1, col));
    this.wrapNext = false;
  }

  tab(n) {
    let x = this.x;
    for (; n > 0; n--) { x++; while (x < this.cols - 1 && !this.tabs[x]) x++; }
    for (; n < 0; n++) { x--; while (x > 0 && !this.tabs[x]) x--; }
    this.x = Math.max(0, Math.min(this.cols - 1, x));
    this.wrapNext = false;
  }

  index() {
    if (this.y === this.bottom) this.scrollUp(1, true);
    else if (this.y < this.rows - 1) this.y++;
    this.wrapNext = false;
  }

  reverseIndex() {
    if (this.y === this.top) this.scrollDown(1);
    else if (this.y > 0) this.y--;
    this.wrapNext = false;
  }

  // the region's lines up by n; on the main screen, scrolled whole, those leaving the top go to the scrollback
  scrollUp(n, keep = false) {
    n = Math.min(n, this.bottom - this.top + 1);
    const kept = keep && this.top === 0 && this.lines === this.main;
    for (let i = 0; i < n; i++) {
      const [gone] = this.lines.splice(this.top, 1);
      this.lines.splice(this.bottom, 0, this.blank());
      if (kept) this.back.push(gone);
    }
    if (this.back.length > 2 * BACK_MAX) this.back.splice(0, this.back.length - BACK_MAX);
    for (let y = this.top; y <= this.bottom; y++) this.dirty.add(y);
  }

  scrollDown(n) {
    n = Math.min(n, this.bottom - this.top + 1);
    for (let i = 0; i < n; i++) {
      this.lines.splice(this.bottom, 1);
      this.lines.splice(this.top, 0, this.blank());
    }
    for (let y = this.top; y <= this.bottom; y++) this.dirty.add(y);
  }

  insertLines(n) {
    if (this.y < this.top || this.y > this.bottom) return;
    n = Math.min(n, this.bottom - this.y + 1);
    for (let i = 0; i < n; i++) {
      this.lines.splice(this.bottom, 1);
      this.lines.splice(this.y, 0, this.blank());
    }
    for (let y = this.y; y <= this.bottom; y++) this.dirty.add(y);
    this.x = 0;
    this.wrapNext = false;
  }

  deleteLines(n) {
    if (this.y < this.top || this.y > this.bottom) return;
    n = Math.min(n, this.bottom - this.y + 1);
    for (let i = 0; i < n; i++) {
      this.lines.splice(this.y, 1);
      this.lines.splice(this.bottom, 0, this.blank());
    }
    for (let y = this.y; y <= this.bottom; y++) this.dirty.add(y);
    this.x = 0;
    this.wrapNext = false;
  }

  // blanks take the background colour being drawn with, as xterm's do
  eraseAt() { return this.pen.bg == null ? 0 : this.styleOf({ bg: this.pen.bg }); }

  clearCells(l, from, to) {
    const a = this.eraseAt();
    for (let i = from; i < to; i++) { l.ch[i] = ' '; l.at[i] = a; }
  }

  eraseLine(k) {
    const l = this.lines[this.y];
    if (k === 0) this.clearCells(l, this.x, this.cols);
    else if (k === 1) this.clearCells(l, 0, Math.min(this.x + 1, this.cols));
    else if (k === 2) this.clearCells(l, 0, this.cols);
    if (k !== 1) l.wrap = false;
    this.dirty.add(this.y);
  }

  eraseDisplay(k) {
    const clear = (y) => { this.clearCells(this.lines[y], 0, this.cols); this.lines[y].wrap = false; this.dirty.add(y); };
    if (k === 0) { this.eraseLine(0); for (let y = this.y + 1; y < this.rows; y++) clear(y); }
    else if (k === 1) { this.eraseLine(1); for (let y = 0; y < this.y; y++) clear(y); }
    else if (k === 2) { for (let y = 0; y < this.rows; y++) clear(y); }
    else if (k === 3) { this.back = []; this.clearBack = true; }
  }

  insertChars(n) {
    const l = this.lines[this.y];
    n = Math.min(n, this.cols - this.x);
    const a = this.eraseAt();
    l.ch.splice(this.x, 0, ...new Array(n).fill(' '));
    l.at.splice(this.x, 0, ...new Array(n).fill(a));
    l.ch.length = this.cols;
    l.at.length = this.cols;
    this.dirty.add(this.y);
  }

  deleteChars(n) {
    const l = this.lines[this.y];
    n = Math.min(n, this.cols - this.x);
    const a = this.eraseAt();
    l.ch.splice(this.x, n);
    l.at.splice(this.x, n);
    for (let i = 0; i < n; i++) { l.ch.push(' '); l.at.push(a); }
    this.dirty.add(this.y);
  }

  eraseChars(n) {
    this.clearCells(this.lines[this.y], this.x, Math.min(this.cols, this.x + n));
    this.dirty.add(this.y);
  }

  // writing over half of a wide character blanks its other half
  unwide(l, i) {
    if (l.ch[i] === '' && i > 0) l.ch[i - 1] = ' ';
    else if (i + 1 < this.cols && l.ch[i + 1] === '') l.ch[i + 1] = ' ';
  }

  print(c) {
    if (this.charsets[this.gl] === '0') c = DEC[c] || c;
    const w = width(c);
    if (w === 0) {
      const l = this.lines[this.y];
      let px = this.wrapNext ? this.x : this.x - 1;
      if (px > 0 && l.ch[px] === '') px--;
      if (px >= 0) { l.ch[px] += c; this.dirty.add(this.y); }
      return;
    }
    if (this.wrapNext && this.modes.wrap) {
      this.lines[this.y].wrap = true;
      this.x = 0;
      this.index();
    }
    this.wrapNext = false;
    if (w === 2 && this.x === this.cols - 1) { // no room left on this line for both halves
      if (!this.modes.wrap) return;
      this.clearCells(this.lines[this.y], this.x, this.cols);
      this.lines[this.y].wrap = true;
      this.x = 0;
      this.index();
    }
    const l = this.lines[this.y];
    if (this.modes.insert) {
      l.ch.splice(this.x, 0, ...new Array(w).fill(' '));
      l.at.splice(this.x, 0, ...new Array(w).fill(0));
      l.ch.length = this.cols;
      l.at.length = this.cols;
    }
    this.unwide(l, this.x);
    if (w === 2) this.unwide(l, this.x + 1);
    l.ch[this.x] = c;
    l.at[this.x] = this.penId;
    if (w === 2) { l.ch[this.x + 1] = ''; l.at[this.x + 1] = this.penId; }
    this.dirty.add(this.y);
    this.last = c;
    this.x += w;
    if (this.x >= this.cols) { this.x = this.cols - 1; this.wrapNext = true; }
  }

  sgr(P) {
    if (!P.length) P = ['0'];
    const pen = { ...this.pen };
    for (let i = 0; i < P.length; i++) {
      const part = (P[i] || '0').split(':');
      const v = parseInt(part[0], 10) || 0;
      if (v === 38 || v === 48 || v === 58) { // 256 colours or RGB, in either form (38;5;n or 38:5:n)
        let color = null;
        if (part.length > 1) {
          if (part[1] === '5') color = clamp(+part[2], 0, 255);
          else if (part[1] === '2') color = rgb(part.length >= 6 ? part.slice(3, 6) : part.slice(2, 5));
        } else if (P[i + 1] === '5') { color = clamp(+P[i + 2], 0, 255); i += 2; }
        else if (P[i + 1] === '2') { color = rgb(P.slice(i + 2, i + 5)); i += 4; }
        if (v === 38) pen.fg = color; else if (v === 48) pen.bg = color;
        continue;
      }
      if (v === 0) { for (const k of Object.keys(pen)) delete pen[k]; }
      else if (v === 1) pen.b = true;
      else if (v === 2) pen.d = true;
      else if (v === 3) pen.i = true;
      else if (v === 4) pen.u = part[1] !== '0';
      else if (v === 7) pen.v = true;
      else if (v === 8) pen.h = true;
      else if (v === 9) pen.s = true;
      else if (v === 21) pen.u = true;
      else if (v === 22) { delete pen.b; delete pen.d; }
      else if (v === 23) delete pen.i;
      else if (v === 24) delete pen.u;
      else if (v === 27) delete pen.v;
      else if (v === 28) delete pen.h;
      else if (v === 29) delete pen.s;
      else if (v >= 30 && v <= 37) pen.fg = v - 30;
      else if (v === 39) delete pen.fg;
      else if (v >= 40 && v <= 47) pen.bg = v - 40;
      else if (v === 49) delete pen.bg;
      else if (v >= 90 && v <= 97) pen.fg = v - 90 + 8;
      else if (v >= 100 && v <= 107) pen.bg = v - 100 + 8;
    }
    for (const k of Object.keys(pen)) if (pen[k] == null || pen[k] === false) delete pen[k];
    this.pen = pen;
    this.penId = this.styleOf(pen);
  }

  styleOf(s) {
    const key = `${s.fg ?? ''}|${s.bg ?? ''}|${s.b ? 'b' : ''}${s.d ? 'd' : ''}${s.i ? 'i' : ''}${s.u ? 'u' : ''}${s.v ? 'v' : ''}${s.h ? 'h' : ''}${s.s ? 's' : ''}`;
    if (key === '||') return 0;
    let id = this.styleIds.get(key);
    if (id === undefined) {
      id = this.styles.length;
      this.styles.push({ ...s });
      this.styleIds.set(key, id);
    }
    return id;
  }

  oscDone() {
    const i = this.buf.indexOf(';');
    const k = i < 0 ? this.buf : this.buf.slice(0, i);
    if ((k === '0' || k === '2') && i >= 0) { this.title = this.buf.slice(i + 1); this.titleChanged = true; }
    this.buf = '';
  }

  // a new size: lines cut or widened; fewer rows leave from the top (into the scrollback) when the cursor would
  // fall off, else from the bottom. The shell, told the size, draws again (ConPTY its whole screen).
  resize(cols, rows) {
    if (cols === this.cols && rows === this.rows) return;
    const fitLine = (l) => {
      if (l.ch.length > cols) {
        l.ch.length = cols;
        l.at.length = cols;
        if (l.ch[cols - 1] !== '' && width(l.ch[cols - 1]) === 2) l.ch[cols - 1] = ' ';
      }
      while (l.ch.length < cols) { l.ch.push(' '); l.at.push(0); }
    };
    this.cols = cols;
    for (const buf of [this.main, this.alt]) {
      if (!buf) continue;
      buf.forEach(fitLine);
      if (buf.length > rows) {
        const active = buf === this.lines;
        const off = active ? Math.max(0, Math.min(buf.length - rows, this.y - rows + 1)) : 0;
        const gone = buf.splice(0, off);
        if (buf === this.main) this.back.push(...gone);
        if (active) this.y -= off;
        buf.length = rows;
      }
      while (buf.length < rows) buf.push(new Line(cols));
    }
    this.rows = rows;
    this.top = 0;
    this.bottom = rows - 1;
    this.x = Math.min(this.x, cols - 1);
    this.y = Math.max(0, Math.min(this.y, rows - 1));
    this.wrapNext = false;
    const tabs = this.defaultTabs(cols);
    tabs.set(this.tabs.subarray(0, Math.min(cols, this.tabs.length)));
    this.tabs = tabs;
    this.dirty.clear();
    this.dirtyAll();
  }
}

function clamp(v, lo, hi) { return Number.isFinite(v) ? Math.max(lo, Math.min(hi, v)) : null; }
function rgb(parts) {
  const [r, g, b] = parts.map((x) => clamp(parseInt(x, 10), 0, 255));
  return r == null || g == null || b == null ? null : `rgb(${r},${g},${b})`;
}

// a colour as CSS: the 16 of the theme by class (f0..f15, g0..g15), the other 240 of xterm's 256, or an RGB one
const CUBE = [0, 95, 135, 175, 215, 255];
function css(c) {
  if (typeof c === 'string') return c;
  if (c < 232) { const k = c - 16; return `rgb(${CUBE[Math.floor(k / 36)]},${CUBE[Math.floor(k / 6) % 6]},${CUBE[k % 6]})`; }
  const g = 8 + (c - 232) * 10;
  return `rgb(${g},${g},${g})`;
}

function lookOf(s) {
  let fg = s.fg, bg = s.bg;
  if (s.b && typeof fg === 'number' && fg < 8) fg += 8; // bold brightens the first eight, as xterm does
  if (s.v) [fg, bg] = [bg ?? 'bg', fg ?? 'fg'];
  const cls = [];
  let color = null, background = null;
  if (fg === 'bg') cls.push('fbg'); else if (typeof fg === 'number' && fg < 16) cls.push(`f${fg}`); else if (fg != null) color = css(fg);
  if (bg === 'fg') cls.push('gfg'); else if (typeof bg === 'number' && bg < 16) cls.push(`g${bg}`); else if (bg != null) background = css(bg);
  if (s.b) cls.push('tb');
  if (s.d) cls.push('td');
  if (s.i) cls.push('ti');
  if (s.u && s.s) cls.push('tus'); else if (s.u) cls.push('tu'); else if (s.s) cls.push('ts');
  if (s.h) cls.push('th');
  return { cls: cls.join(' '), color, background };
}

// one line of cells as runs of the same look; the cursor's cell its own span
function fill(div, l, cols, look, cur) {
  const { ch, at } = l;
  let end = Math.min(cols, ch.length);
  while (end > 0 && at[end - 1] === 0 && ch[end - 1] === ' ' && end - 1 !== cur) end--;
  const kids = [];
  let i = 0;
  while (i < end) {
    if (i === cur) {
      const wide = i + 1 < cols && ch[i + 1] === '';
      kids.push(span(ch[i] || ' ', at[i], look, 'cur'));
      i += wide ? 2 : 1;
      continue;
    }
    const a = at[i];
    let s = '';
    let j = i;
    while (j < end && at[j] === a && j !== cur) { s += ch[j]; j++; }
    kids.push(a === 0 ? s : span(s, a, look));
    i = j;
  }
  div.replaceChildren(...kids);
}

function span(text, a, look, extra) {
  const s = document.createElement('span');
  const st = look(a);
  const cls = extra ? `${st.cls} ${extra}` : st.cls;
  if (cls) s.className = cls;
  if (!extra && st.color) s.style.color = st.color; // the cursor keeps its own colours
  if (!extra && st.background) s.style.backgroundColor = st.background;
  s.textContent = text;
  return s;
}

// a key as the terminal sends it (xterm's way), or null: a character, left to the text box (accents, compositions)
// or the browser (copy, paste)
function keySeq(e, appCursor, mac) {
  const mod = (e.shiftKey ? 1 : 0) + (e.altKey ? 2 : 0) + (e.ctrlKey ? 4 : 0);
  const tilde = (k) => (mod ? `\x1b[${k};${mod + 1}~` : `\x1b[${k}~`);
  const arrow = (f) => (mod ? `\x1b[1;${mod + 1}${f}` : appCursor ? `\x1bO${f}` : `\x1b[${f}`);
  if (e.metaKey && mac) return null; // the Mac's Cmd: the browser's (copy, paste, tabs)
  switch (e.key) {
    case 'Enter': return e.altKey ? '\x1b\r' : '\r';
    case 'Backspace': return e.ctrlKey ? '\x08' : e.altKey ? '\x1b\x7f' : '\x7f';
    case 'Tab': return e.shiftKey ? '\x1b[Z' : '\t';
    case 'Escape': return '\x1b';
    case 'ArrowUp': return arrow('A');
    case 'ArrowDown': return arrow('B');
    case 'ArrowRight': return arrow('C');
    case 'ArrowLeft': return arrow('D');
    case 'Home': return arrow('H');
    case 'End': return arrow('F');
    case 'Insert': return tilde(2);
    case 'Delete': return tilde(3);
    case 'PageUp': return e.shiftKey ? null : tilde(5); // Shift: the page scrolls back instead
    case 'PageDown': return e.shiftKey ? null : tilde(6);
    case 'F1': return mod ? `\x1b[1;${mod + 1}P` : '\x1bOP';
    case 'F2': return mod ? `\x1b[1;${mod + 1}Q` : '\x1bOQ';
    case 'F3': return mod ? `\x1b[1;${mod + 1}R` : '\x1bOR';
    case 'F4': return mod ? `\x1b[1;${mod + 1}S` : '\x1bOS';
    case 'F5': return tilde(15);
    case 'F6': return tilde(17);
    case 'F7': return tilde(18);
    case 'F8': return tilde(19);
    case 'F9': return tilde(20);
    case 'F10': return tilde(21);
    case 'F11': return tilde(23);
    case 'F12': return tilde(24);
    default:
  }
  if (e.key.length !== 1 || e.metaKey) return null;
  // AltGr (Ctrl and Alt both, on Windows) types a character: @, #, {, \ on some keyboards
  if (e.ctrlKey && e.altKey) return null;
  if (e.ctrlKey) {
    const k = e.key;
    if (k === 'c' && String(getSelection())) return null; // copies what is selected
    if (k === 'v' || ((k === 'C' || k === 'V') && e.shiftKey)) return null; // paste; Ctrl+Shift+C, V
    const c = k.toUpperCase().charCodeAt(0);
    if (c >= 64 && c <= 95) return String.fromCharCode(c - 64); // Ctrl+@ A..Z [ \ ] ^ _
    return { ' ': '\x00', 2: '\x00', 3: '\x1b', 4: '\x1c', 5: '\x1d', 6: '\x1e', 7: '\x1f', 8: '\x7f', '/': '\x1f', '?': '\x7f' }[k] ?? null;
  }
  if (e.altKey && !mac) return `\x1b${e.key}`; // Alt as Meta (the Mac's Option types its own characters)
  return null;
}

// The terminal's view: el to put in the page; write() what the shell printed; send(text) is called with what to
// send it (typed, pasted, or an answer to a question it asked); onResize(cols, rows) when the size it fits changes.
export function terminal({ send, onResize, onTitle, onTyped, tapFocus = true }) {
  const looks = [];
  const look = (a) => looks[a] || (looks[a] = lookOf(screen.styles[a] || {}));
  const screen = new Screen(80, 24, (s) => send(s));
  const back = h('div', { class: 'tback' });
  const rowsEl = h('div', { class: 'trows' });
  const probe = h('span', { class: 'tprobe', 'aria-hidden': 'true' }, 'W'.repeat(40));
  const input = h('textarea', { class: 'tin', rows: 1, autocapitalize: 'off', autocomplete: 'off', autocorrect: 'off',
    spellcheck: 'false', 'aria-label': 'What is typed in the terminal' });
  const el = h('div', { class: 'term', tabindex: '-1' }, back, rowsEl, input, probe);
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  let cell = { w: 7.5, h: 15 };
  let frame = 0;
  let drawn = { x: -1, y: -1, on: false };
  let fitTimer = 0;

  const schedule = () => { if (!frame) frame = requestAnimationFrame(draw); };
  const typed = (s) => {
    if (!s) return;
    send(s);
    el.scrollTop = el.scrollHeight;
    if (onTyped) onTyped(s);
  };

  function draw() {
    frame = 0;
    if (!el.isConnected) return; // drawn whole when shown again (redraw)
    const stick = el.scrollTop + el.clientHeight >= el.scrollHeight - cell.h;
    if (screen.clearBack) { back.replaceChildren(); screen.clearBack = false; }
    if (screen.back.length) {
      const lines = screen.back.splice(0).slice(-BACK_MAX);
      const frag = document.createDocumentFragment();
      for (const l of lines) {
        const d = document.createElement('div');
        fill(d, l, l.ch.length, look, -1);
        frag.append(d);
      }
      back.append(frag);
      const extra = back.childElementCount - BACK_MAX;
      if (extra > 0) {
        const at = el.scrollTop;
        for (let i = 0; i < extra; i++) back.firstElementChild.remove();
        if (!stick) el.scrollTop = Math.max(0, at - extra * cell.h); // what is being read stays in place
      }
    }
    if (screen.altChanged) { back.hidden = screen.lines !== screen.main; screen.altChanged = false; }
    while (rowsEl.childElementCount < screen.rows) rowsEl.append(document.createElement('div'));
    while (rowsEl.childElementCount > screen.rows) rowsEl.lastElementChild.remove();
    const cur = { x: screen.x, y: screen.y, on: screen.modes.cursor };
    if (cur.x !== drawn.x || cur.y !== drawn.y || cur.on !== drawn.on) {
      if (drawn.y >= 0 && drawn.y < screen.rows) screen.dirty.add(drawn.y);
      screen.dirty.add(cur.y);
      drawn = cur;
    }
    for (const y of screen.dirty) {
      if (y < screen.rows) fill(rowsEl.children[y], screen.lines[y], screen.cols, look, cur.on && y === cur.y ? cur.x : -1);
    }
    screen.dirty.clear();
    if (stick) el.scrollTop = el.scrollHeight;
    // the text box under the cursor: accents and other compositions are typed where they land
    input.style.transform = `translate(${cur.x * cell.w}px, ${rowsEl.offsetTop + cur.y * cell.h}px)`;
    if (screen.titleChanged) { screen.titleChanged = false; if (onTitle) onTitle(screen.title); }
  }

  function fit() {
    if (!el.isConnected || !el.clientWidth) return null;
    const r = probe.getBoundingClientRect();
    if (r.width) cell = { w: r.width / 40, h: r.height };
    el.style.setProperty('--ch', `${cell.h}px`);
    const cs = getComputedStyle(el);
    const w = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    const ht = el.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
    const cols = Math.max(20, Math.floor(w / cell.w)), rows = Math.max(4, Math.floor(ht / cell.h));
    if (cols !== screen.cols || rows !== screen.rows) {
      screen.resize(cols, rows);
      if (onResize) onResize(cols, rows);
    }
    schedule();
    return [cols, rows];
  }
  new ResizeObserver(() => { clearTimeout(fitTimer); fitTimer = setTimeout(fit, 80); }).observe(el);

  el.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if ((e.key === 'PageUp' || e.key === 'PageDown') && e.shiftKey) { // the scrollback, a page at a time
      e.preventDefault();
      el.scrollTop += (e.key === 'PageUp' ? -1 : 1) * (el.clientHeight - cell.h);
      return;
    }
    const seq = keySeq(e, screen.modes.appCursor, mac);
    if (seq === null) {
      if (e.target !== input && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { // the terminal had it
        e.preventDefault();
        e.stopPropagation();
        typed(e.key);
        input.focus({ preventScroll: true });
      }
      return;
    }
    e.preventDefault();
    e.stopPropagation(); // the shell's key, not the page's (Files' arrows, Delete, Esc)
    typed(seq);
  });
  const flush = () => {
    const v = input.value;
    if (v) { input.value = ''; typed(v.replace(/\r?\n/g, '\r')); }
  };
  input.addEventListener('input', (e) => { if (!e.isComposing) flush(); });
  input.addEventListener('compositionend', flush);
  el.addEventListener('paste', (e) => {
    e.preventDefault();
    const t = (e.clipboardData && e.clipboardData.getData('text/plain') || '').replace(/\r?\n/g, '\r');
    if (t) typed(screen.modes.paste ? `\x1b[200~${t}\x1b[201~` : t);
  });
  // a click types there, unless it selected text (to copy)
  el.addEventListener('mouseup', () => { if (tapFocus && !String(getSelection())) input.focus({ preventScroll: true }); });
  input.addEventListener('focus', () => el.classList.add('focused'));
  input.addEventListener('blur', () => el.classList.remove('focused'));
  // the wheel, in a full-screen program (less, vim): its own scrolling, by the arrows, as xterm does
  el.addEventListener('wheel', (e) => {
    if (screen.lines === screen.main || !e.deltaY) return;
    e.preventDefault();
    const f = e.deltaY < 0 ? 'A' : 'B';
    send((screen.modes.appCursor ? `\x1bO${f}` : `\x1b[${f}`).repeat(3));
  }, { passive: false });

  return {
    el,
    write(text, live = true) { screen.write(text, live); schedule(); },
    reset() { screen.reset(); drawn = { x: -1, y: -1, on: false }; schedule(); },
    redraw() { screen.dirtyAll(); drawn = { x: -1, y: -1, on: false }; schedule(); },
    fit,
    focus() { input.focus({ preventScroll: true }); },
    size: () => [screen.cols, screen.rows],
    send: typed, // a key from the page's own buttons (a phone's Esc, Tab, arrows)
    arrow: (f) => (screen.modes.appCursor ? `\x1bO${f}` : `\x1b[${f}`),
    screen,
  };
}

// a phone's keyboard has no Esc, Tab, Ctrl or arrows, and types words by composing them: these keys, and a box
// whose text goes to the shell as it is typed (what the keyboard corrects, corrected there too); ⏎ runs it
export function phoneKeys(t) {
  const box = h('input', { class: 'tline', type: 'text', placeholder: 'Type here: it goes to the shell as typed; ⏎ runs it',
    autocapitalize: 'off', autocomplete: 'off', autocorrect: 'off', spellcheck: 'false', enterkeyhint: 'send' });
  let sent = ''; // what of the box the shell has
  const sync = () => {
    const v = box.value;
    let i = 0;
    while (i < sent.length && i < v.length && sent[i] === v[i]) i++;
    const out = '\x7f'.repeat([...sent.slice(i)].length) + v.slice(i);
    sent = v;
    if (out) t.send(out);
  };
  box.addEventListener('input', sync);
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); sync(); t.send('\r'); box.value = ''; sent = ''; }
    else if (e.key === 'Backspace' && !box.value) t.send('\x7f'); // past what the box holds: the shell's own line
  });
  const key = (label, seq, title) => h('button', { title: title || label,
    onpointerdown: (e) => e.preventDefault(), // the keyboard stays up
    onclick: () => { sync(); box.value = ''; sent = ''; t.send(typeof seq === 'function' ? seq() : seq); } }, label);
  return h('div', { class: 'tkeys' },
    key('Esc', '\x1b'), key('Tab', '\t', 'Tab: completes'), key('^C', '\x03', 'Ctrl+C: stops what runs'),
    key('↑', () => t.arrow('A'), 'The command before'), key('↓', () => t.arrow('B'), 'The command after'),
    key('←', () => t.arrow('D')), key('→', () => t.arrow('C')), box);
}
