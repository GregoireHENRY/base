// Activity, in three parts shown one at a time (the computers and devices were lost under 200 events):
// the computers (each running a node: their files and Claude sessions are in base), the devices (each browser where
// the key was typed, which can be logged out from here), and what happened, newest first (tasks moved, questions,
// answers, results, prompts sent, files saved, logins).
import { h, api, ago, since, when, toast, labels } from './ui.js';

let root = null;
let part = 'computers';
let showOut = false; // devices already logged out, shown on demand
let fresh = null; // the token just made for a computer, shown until hidden: kept in this page only, never stored
// (it was shown, then the page drew itself again without it, and the click seemed to do nothing)
const PARTS = [['computers', 'Computers'], ['devices', 'Devices'], ['events', 'Activity']];
const STATIC = (import.meta.url.match(/\/static\/v[0-9a-f]+\//) || ['/static/'])[0]; // this version's site files

export function mount(el) {
  root = el;
  try { part = localStorage.getItem('base-activity-part') || part; } catch (e) { /* default */ }
  draw();
}

function choose(p) {
  part = p;
  try { localStorage.setItem('base-activity-part', p); } catch (e) { /* this page only */ }
  draw();
}

export function unmount() { root = null; }

async function draw() {
  const L = labels();
  let ev = [];
  let dev = [];
  let nodes = [];
  try {
    [ev, dev, nodes] = await Promise.all([api('GET', '/api/events?limit=200').then((r) => r.events),
      api('GET', '/api/devices').then((r) => r.devices), api('GET', '/api/nodes').then((r) => r.nodes)]);
  } catch (e) { toast(e.message); }
  if (!root) return;
  const rows = ev.map((e) => h('div', { class: 'row', style: 'cursor:default' },
    h('span', { class: 'st muted' }, '·'),
    h('div', {}, h('span', { class: 'tag' }, e.kind.replace('_', ' ')), e.project ? h('span', { class: 'tag' }, e.project) : null, e.body || ''),
    h('div', { class: 'meta', title: when(e.at) }, `${e.actor} · ${ago(e.at)}`),
    e.data && e.data.to && e.data.from ? h('div', { class: 'text' }, `${L[e.data.from] || e.data.from} → ${L[e.data.to] || e.data.to}`) : null));
  const out = dev.filter((d) => d.revoked).length;
  // a new device asking to log in, first: allowed or refused here, once its code is the one it shows
  const decide = async (d, yes) => {
    if (yes && !confirm(`Let "${d.name}" in? It will see and do all you can in base, terminals included. Its screen must show ${d.code}.`)) return;
    try { await api('POST', `/api/devices/${d.id}/${yes ? 'allow' : 'revoke'}`); draw(); } catch (e) { toast(e.message, 6000); }
  };
  const asking = dev.filter((d) => d.waiting).map((d) => h('div', { class: 'row', style: 'cursor:default' },
    h('span', { class: 'st st-device' }, '!'),
    h('div', { class: 'title' }, `${d.name} asks to log in`),
    h('div', { class: 'meta' }, since(d.created)),
    h('div', { class: 'text' }, `${d.ip} · code `, h('b', { class: 'mono' }, d.code), ` · ${d.agent}`),
    h('div', { class: 'acts' }, h('button', { class: 'primary', onclick: () => decide(d, true) }, 'Allow'),
      h('button', { onclick: () => decide(d, false) }, 'Refuse'))));
  const devices = asking.concat(dev.filter((d) => !d.waiting && (showOut || !d.revoked)).map((d) => h('div', { class: 'row', style: 'cursor:default' },
    h('span', { class: 'st' }, d.revoked ? '–' : '●'),
    h('div', { class: 'title' }, d.name, d.current ? ' (this one)' : ''),
    h('div', { class: 'meta' }, `seen ${since(d.seen)}`),
    h('div', { class: 'text' }, `${d.ip} · since ${when(d.created)}${d.revoked ? ' · logged out' : ''}`),
    !d.revoked ? h('div', { class: 'acts' }, h('button', { onclick: async () => {
      if (!confirm(`Log out ${d.name}?`)) return;
      try {
        if (d.current) { await api('POST', '/api/logout'); location.reload(); return; }
        await api('POST', `/api/devices/${d.id}/revoke`);
        draw();
      } catch (e) { toast(e.message); }
    } }, d.current ? 'Log out' : 'Log it out')) : null)));
  const computers = nodes.map((n) => h('div', { class: 'row', style: 'cursor:default' },
    h('span', { class: 'st' }, n.online ? '●' : '○'),
    h('div', { class: 'title' }, n.name, n.host ? h('span', { class: 'muted small' }, ` ${n.host}`) : null),
    h('div', { class: 'meta' }, n.online ? 'online' : n.seen ? `seen ${since(n.seen)}` : 'never connected'),
    h('div', { class: 'text' }, n.sharing === false ? 'A viewer only: its files are not shared (switched on the phone itself).'
      : (n.roots || []).map((r) => `${r.name}: ${r.path}`).join(' · ')),
    h('div', { class: 'acts' }, h('button', { onclick: async () => {
      if (!confirm(`Remove ${n.name}? Its node is disconnected and its token stops working.`)) return;
      try { await api('DELETE', `/api/nodes/${encodeURIComponent(n.name)}`); draw(); } catch (e) { toast(e.message); }
    } }, 'Remove'))));
  const nameBox = h('input', { type: 'text', placeholder: 'its name: work, laptop…', maxlength: '31', style: 'width:200px' });
  const add = async () => {
    const name = nameBox.value.trim().toLowerCase();
    if (!name) { nameBox.focus(); return; }
    if (nodes.some((n) => n.name === name) && !confirm(`${name} is already here: a new token replaces its old one, and it joins again with the new one. Go on?`)) return;
    try {
      fresh = await api('POST', '/api/nodes', { name });
      draw();
    } catch (e) { toast(e.message, 6000); }
  };
  nameBox.addEventListener('keydown', (e) => { if (e.key === 'Enter') add(); });
  const tokenBox = fresh ? h('div', { class: 'report' },
    h('div', {}, h('b', {}, `Token for ${fresh.name}, shown once (only here; base keeps no copy):`)),
    h('pre', { class: 'mono', style: 'white-space:pre-wrap;overflow-wrap:anywhere' }, fresh.token),
    h('div', {}, h('button', { onclick: async () => {
      try { await navigator.clipboard.writeText(fresh.token); toast('Copied'); } catch (e) { toast('Select it and copy it'); }
    } }, 'Copy the token'), ' ', h('button', { onclick: () => { fresh = null; draw(); } }, 'Done: hide it')),
    h('div', { class: 'small', style: 'margin-top:8px' }, `On ${fresh.name}, in its base folder (~/projects/base), run this, and paste the token when it asks:`),
    h('pre', { class: 'mono' }, `uv run base join ${fresh.hub} --name ${fresh.name}\ndeploy/install.sh node`),
    h('div', { class: 'small' }, "On a phone, in base's Android app: tap the phone's name at the top right, then paste it there."),
    h('div', { class: 'muted small' }, `${fresh.name} shows here as online once its node connects.`)) : null;
  // the Android app (android/, built by deploy/android.py into /static/app/), offered on a phone's browser: at this
  // version's address, which Cloudflare cannot serve old
  const apk = /Android/i.test(navigator.userAgent) && !window.BaseApp
    ? h('div', { class: 'report', style: 'margin-top:8px' }, h('b', {}, 'base for Android'),
      h('div', { class: 'small' }, "The app: base full screen, and this phone's files shared from it while you want (no Termux). Install it, open it, log in, then tap the phone's name at the top right."),
      h('div', { style: 'margin-top:6px' }, h('a', { class: 'btn', href: `${STATIC}app/base.apk`, download: 'base.apk' }, 'Download base.apk')))
    : null;
  const live = dev.filter((d) => !d.revoked && !d.waiting).length; // in: not those still asking
  const count = { computers: nodes.length, devices: live, events: null };
  const body = {
    computers: [
      h('div', { class: 'muted small about' }, 'Computers share their files and Claude sessions with base: each runs base\'s node. A phone shares its files through base\'s Android app.'),
      h('div', { class: 'rows' }, ...computers), tokenBox, apk,
      h('div', { style: 'margin-top:8px; display:flex; gap:6px; align-items:center' }, nameBox, h('button', { class: 'primary', onclick: add }, 'Add a computer'))],
    devices: [
      h('div', { class: 'muted small about' }, 'Devices are the browsers where your key was typed (this one, your phone…): each stays logged in a year. Log out the ones you no longer use.'),
      h('div', { class: 'rows' }, ...devices), !devices.length ? h('div', { class: 'empty' }, 'None.') : null,
      out ? h('div', { style: 'margin-top:6px' }, h('button', { onclick: () => { showOut = !showOut; draw(); } },
        showOut ? 'Hide the ones logged out' : `Show the ${out} logged out`)) : null],
    events: [
      h('div', { class: 'muted small about' }, 'What happened, newest first: tasks, questions and answers, results, prompts sent, files saved, logins.'),
      h('div', { class: 'rows' }, ...rows), !ev.length ? h('div', { class: 'empty' }, 'Nothing yet.') : null],
  };
  root.replaceChildren(h('div', { class: 'page' },
    h('div', { class: 'parts' }, h('span', { class: 'seg' }, ...PARTS.map(([p, label]) =>
      h('button', { class: p === part ? 'on' : '', onclick: () => choose(p) }, count[p] != null ? `${label} (${count[p]})` : label)))),
    ...(body[part] || body.computers)));
}
