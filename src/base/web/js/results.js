// Your feedback on a result an agent posted, typed into the session that posted it with what it is about (to
// iterate with that agent from the inbox, or above the file in Files). Above the box, the thread it follows: the
// earlier results of that agent you gave feedback on, your words, and its answers (commenting again, you saw
// neither). Images go along, pasted or picked, as in an agent's reply box.
import { h, api, since, when, toast, sendOnEnter, shrink, chatOf, openAt } from './ui.js';

const drafts = new Map(); // result id -> { text, images: [{ url, path }] }, kept when the page is drawn again

function draftOf(id) {
  if (!drafts.has(id)) drafts.set(id, { text: '', images: [] });
  return drafts.get(id);
}

// a click on an item opens its moment in the agent's chat (not on a link in it, nor one ending a selection)
function jumper(where, at, text) {
  return where ? (e) => {
    if (e.target.closest('a') || String(getSelection())) return;
    openAt(where, at, text);
  } : null;
}

function thread(r) {
  const items = r.thread || [];
  if (items.length < 2) return [];
  return items.map((i) => {
    const where = i.t === 'result' ? (i.session ? { node: i.node, id: i.session } : null) : chatOf(i, r.node);
    const go = { class: '', title: where ? 'Open this moment of the agent’s chat' : null, onclick: jumper(where, i.at, i.t === 'comment' ? i.body : null) };
    const mark = where ? ' · in its chat ↗' : '';
    if (i.t === 'result') {
      return h('div', { ...go, class: `report result${i.id === r.id ? ' this' : ''}${where ? ' jump' : ''}` },
        h('div', { class: 'muted small' }, `${i.agent}'s result · ${when(i.at)}${i.id === r.id ? ' · this one' : ''}${mark}`),
        h('div', {}, i.title), i.note ? h('div', { class: 'muted small' }, i.note) : null);
    }
    if (i.t === 'answer') {
      return h('div', { ...go, class: `report answer${where ? ' jump' : ''}` },
        h('div', { class: 'muted small' }, `${i.actor} · ${when(i.at)}${mark}`), h('div', { class: 'md', html: i.html }));
    }
    return h('div', { ...go, class: `report mine${where ? ' jump' : ''}` },
      h('div', { class: 'muted small' }, `You · ${when(i.at)} · ${i.sent ? `sent to ${i.sent}${i.answered ? '' : ' · no answer yet'}` : 'not delivered'}${mark}`),
      h('div', { class: 'md', html: i.html }));
  });
}

// a result's feedback, ready to type; sent(result) once one was delivered
export function feedback(r, sent) {
  const box = h('div', { class: 'feedback' });
  let busy = false;
  const draw = (r) => {
    const d = draftOf(r.id);
    const ta = h('textarea', { rows: 3, placeholder: `Your feedback to ${r.agent}: what to change, what to do next (paste an image here)`,
      oninput: () => { d.text = ta.value; } });
    ta.value = d.text;
    const attach = async (files) => {
      for (const f of files.filter((x) => x.type.startsWith('image/')).slice(0, 6)) {
        const im = { url: URL.createObjectURL(f), path: null };
        d.images.push(im);
        draw(r);
        try { // kept on the agent's computer, where it opens it by its path
          im.path = (await api('POST', `/api/agents/${encodeURIComponent(r.node)}/image`, { data: await shrink(f) })).path;
        } catch (e) {
          d.images.splice(d.images.indexOf(im), 1);
          URL.revokeObjectURL(im.url);
          toast(e.message, 6000);
        }
        draw(r);
      }
    };
    ta.addEventListener('paste', (e) => {
      const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith('image/'));
      if (files.length) { e.preventDefault(); attach(files); }
    });
    const pick = h('input', { type: 'file', accept: 'image/*', multiple: true, hidden: true });
    pick.addEventListener('change', () => { attach([...pick.files]); pick.value = ''; });
    const btn = h('button', { class: 'primary', onclick: () => go() }, busy ? 'Sending…' : `Send to ${r.agent}`);
    btn.disabled = busy;
    const go = async () => {
      if (busy) return; // once: the hub answers when the agent has started on it, and a second press sent it twice
      if (d.images.some((im) => !im.path)) { toast('An image is still on its way to the computer…'); return; }
      const text = [d.text.trim(), d.images.map((im) => `@${im.path}`).join('\n')].filter(Boolean).join('\n\n');
      if (!text) return;
      busy = true;
      btn.disabled = true;
      btn.textContent = 'Sending…';
      try {
        const x = await api('POST', `/api/results/${r.id}/comments`, { body: text });
        for (const im of d.images) URL.revokeObjectURL(im.url);
        drafts.delete(r.id);
        if (x.warning) toast(`Saved, not delivered: ${x.warning}`, 6000);
        else toast(`Sent to ${x.sent}`);
        busy = false;
        draw(x.result);
        if (x.sent && sent) sent(x.result);
      } catch (e) {
        toast(e.message);
        busy = false;
        btn.disabled = false;
        btn.textContent = `Send to ${r.agent}`;
      }
    };
    sendOnEnter(ta, go);
    const thumbs = d.images.map((im) => h('span', { class: `thumb${im.path ? '' : ' up'}`, title: im.path ? '' : 'Sending it to the computer…' },
      h('img', { src: im.url, alt: 'an image to send' }),
      h('button', { class: 'x', title: 'Take it out', onclick: () => { d.images.splice(d.images.indexOf(im), 1); URL.revokeObjectURL(im.url); draw(r); } }, '×')));
    const mine = (r.thread && r.thread.length > 1) ? [] : r.comments.map((c) => h('div', { class: 'report' },
      h('div', { class: 'muted small' }, `You · ${since(c.at)} · ${c.sent ? `sent to ${c.sent}` : 'not delivered'}`),
      h('div', { class: 'md', html: c.html })));
    box.replaceChildren(...thread(r), ...mine,
      h('div', { class: 'form' }, thumbs.length ? h('div', { class: 'thumbs' }, ...thumbs) : null, ta,
        h('div', { class: 'actions' }, btn, h('button', { onclick: () => pick.click(), title: 'Attach an image (or paste one in the box)' }, 'Image'), pick)));
  };
  draw(r);
  return box;
}

// one, by its id, with its thread and the agent's answers as they stand
export async function feedbackFor(id, sent) {
  return feedback(await api('GET', `/api/results/${id}`), sent);
}
