/* The tab Events: the last alarms and changes before the shown second, in words.  A click selects the site or link.
   While the pointer or the keyboard focus is inside the list it stands still, so that a line can be read and clicked. */
import { fmt, mem } from '../../core.js';
import { h, fill, icon, panel } from '../../ui.js';
import { KIND } from './model.js';
import { clock } from './words.js';

const KINDS = [['al', 'alarms raised'], ['cl', 'alarms cleared'], ['ln', 'routing'], ['re', 'reach'], ['pw', 'power'], ['fa', 'faults']];
const ROWS = 80, SCAN = 60000;
const targetOf = e => e.node !== undefined && e.node !== null ? { node: e.node } : e.link ? { link: e.link } : null;

export function feed({ onSelect, onSeek, onChange }) {
  const off = new Set(mem.get('live.feed.off', [])), chips = h('div.chips'), list = h('div.feed', { tabindex: 0, role: 'log', 'aria-label': 'events of the simulation, newest first', 'aria-live': 'off' }), note = h('span.dim.xs.num');
  const search = h('input', { type: 'search', placeholder: 'site, link or alarm', 'aria-label': 'search the events', oninput: () => { q = search.value.trim().toLowerCase(); again() } });
  const only = h('button.chip', { type: 'button', 'aria-pressed': 'false', title: 'show only events of the site or link that is selected on the map', onclick: () => { one = !one; only.classList.toggle('on', one); only.setAttribute('aria-pressed', String(one)); again() } }, 'only the selection');
  const el = h('div.stack', h('div.row', chips, only, h('span.sp'), note, search), list);
  let q = '', one = false, sig = '', still = false, out = 0;
  const again = () => { sig = ''; onChange() };
  const drawChips = () => fill(chips, KINDS.map(([k, l]) => h('button.chip', { type: 'button', class: off.has(k) ? '' : 'on', 'aria-pressed': String(!off.has(k)), onclick: () => { off.has(k) ? off.delete(k) : off.add(k); mem.set('live.feed.off', [...off]); drawChips(); again() } }, l)));
  list.addEventListener('pointerenter', () => { still = true });
  list.addEventListener('pointerleave', () => { still = false; again() });
  const row = e => h('button.ev', { type: 'button', class: e.cls, title: `Select ${e.where} and go to this second`, onclick: () => { onSelect(targetOf(e)); onSeek(e.t) } },
    h('span.tm.num', clock(e.t)), h('i.mark'), h('span.w', e.word), h('b', e.what), h('span.where', e.where), h('span.dim', e.note));
  drawChips();

  /* lines that stay are the same elements as before: only new ones are made */
  let made = new Map(), world = [];

  return {
    el,
    draw(m, say, t, sel) {
      const n = m.span(-1, t)[1], s = [n, m.log.n, q, one, JSON.stringify(sel), [...off].join()].join('|'), w = [m.init, say.graph, say.style, say.alarmsKnown()], other = w.some((x, i) => x !== world[i]);
      const text = `${fmt.int(n)} events until ${clock(t)}${out >= ROWS ? `, the last ${ROWS} are shown` : ''}${m.cut ? `; ${fmt.int(m.cut)} later alarms are only in events.csv.gz` : ''}`;
      if (note.textContent !== text) note.textContent = text;
      if (other) { world = w; made = new Map() }
      else if (s === sig || sig && (still || list.contains(document.activeElement) && document.activeElement !== list)) return;
      sig = s;
      const rows = [], now = new Map();
      for (let i = n - 1, end = Math.max(0, n - SCAN); i >= end && rows.length < ROWS; i--) {
        const k = m.log.kind[i] * 1e8 + m.log.ref[i];
        if (off.has(KIND[m.log.kind[i]])) continue;
        const x = made.get(k) || { e: say.entry(i) }, e = x.e;
        if (one && sel && !(sel.node !== undefined ? e.node === sel.node || e.link && e.link.split('-').includes(String(sel.node)) : e.link === sel.link)) continue;
        if (q && !`${e.what} ${e.where} ${e.word} ${e.key || ''}`.toLowerCase().includes(q)) continue;
        x.el = x.el || row(e);
        now.set(k, x);
        rows.push(x.el);
      }
      made = now;
      out = rows.length;
      list.replaceChildren(...rows.length ? rows : [h('div.empty', icon('wave', 26), h('p', n ? 'No event passes the filters above.' : m.init && m.init.src ? 'This case has no live trace. Its alarms are on the page Analyse.' : 'No event has happened until this second.'))]);
    },
  };
}

/** The newest events in one line each, for the free place below the cases.  It stands still under the pointer, as the list above. */
export function latest({ onSelect, onSeek, onChange }) {
  const list = h('div.latest'), el = panel({ title: 'Latest events', cls: 'news', bodyCls: 'flush', body: list });
  let sig = '', still = false;
  list.addEventListener('pointerenter', () => { still = true });
  list.addEventListener('pointerleave', () => { still = false; sig = '' });
  const room = new ResizeObserver(() => onChange());
  room.observe(list);
  return {
    el,
    destroy() { room.disconnect() },
    draw(m, say, t) {
      const n = m.span(-1, t)[1], most = Math.max(1, Math.floor(list.clientHeight / 24)), s = [n, m.log.n, most, !!say.graph, say.alarmsKnown(), say.style, m.init && m.init.seed].join();
      if (!list.clientHeight || s === sig || sig && (still || list.contains(document.activeElement))) return;
      sig = s;
      const rows = [];
      for (let i = n - 1; i >= 0 && rows.length < most; i--) {
        const e = say.entry(i);
        rows.push(h('button.new', { type: 'button', class: e.cls, title: `${e.word ? e.word + ': ' : ''}${e.what}, ${e.where}${e.note ? ' (' + e.note + ')' : ''}\nSelect it and go to this second`, onclick: () => { onSelect(targetOf(e)); onSeek(e.t) } }, h('span.tm.num', clock(e.t)), h('i.mark'), h('span.ell', e.kind === 'cl' && 'cleared: ', h('b', e.what), ' ', e.where)));
      }
      list.replaceChildren(...rows.length ? rows : [h('p.dim.small', 'No event has happened until this second.')]);
    },
  };
}
