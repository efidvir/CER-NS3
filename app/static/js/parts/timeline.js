/* The simulated time as one ruler, used to plan (drag faults and windows), to follow a run and to scrub through a result.
   timeline(el, {simS, startEpoch, faults, bands, now, onSeek, onFault, marks, markS}) -> {update(options), setNow(t), destroy()}
     faults: [{id, label, t0, t1, edit}]      bands: {baseline:[t0,t1], window:[t0,t1], onset:[t0,t1]}
     now: position of the cursor (null = none)   onSeek(t): the cursor can be dragged and moved with the arrow keys
     onFault(id, t0, t1): faults with edit:true can be moved and resized (5 minute steps; with Shift 1 minute)
     marks: [[t, height 0..1]] small columns behind the ruler, e.g. alarms per 15 minutes; markS: seconds per column, without it
            the list covers the whole run
   update() during a drag is drawn when the pointer is released, and the keyboard focus stays on the same bar or on the cursor.
   With onSeek the drawing starts with a free line (SEEK px) for the time of the cursor.  Without it js/pages/setup/time.js lays
   its handles of the two windows over this drawing: it knows the margins L and R (10 px) and the first two lanes (y 4 and 19). */
import { fmt } from '../core.js';

const NS = 'http://www.w3.org/2000/svg';
const s = (tag, at, ...kids) => {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(at || {})) if (v !== null && v !== undefined) e.setAttribute(k, v);
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
};
const set = (e, at) => { for (const [k, v] of Object.entries(at)) e.setAttribute(k, v) };
const NAMES = { baseline: 'baseline', window: 'analysis window', onset: 'onset slice' };
const L = 10, R = 10, DAY = 86400, SEEK = 14;
/** about the width of a text of the ruler in px */
const wide = t => 8 + 6.1 * String(t).length;

export function timeline(el, opt) {
  let o = { simS: DAY, startEpoch: null, faults: [], bands: {}, now: null, marks: null, ...opt }, W = 800;
  let cursor = null, cursorLine = null, cursorText = null, held = false, late = false;
  const svg = s('svg', { class: 'timeline', role: 'group', 'aria-label': 'time of the simulation' });
  el.append(svg);
  const X = t => L + (W - L - R) * Math.max(0, Math.min(1, t / o.simS));
  const at = e => Math.max(0, Math.min(o.simS, (e.clientX - svg.getBoundingClientRect().left - L) / (W - L - R) * o.simS));
  const clock = (t, sec) => t === DAY && o.simS === DAY ? '24:00' + (sec ? ':00' : '') : fmt.clock(t, sec);

  /** pointer drag with capture: move(t, seconds moved, event), end() */
  const drag = (node, move, end) => node.addEventListener('pointerdown', e => {
    if (e.button) return;
    e.stopPropagation(); e.preventDefault(); node.setPointerCapture(e.pointerId); node.focus();
    const t0 = at(e), mv = x => move(at(x), at(x) - t0, x);
    const up = () => {
      node.removeEventListener('pointermove', mv);
      for (const ev of ['pointerup', 'pointercancel']) node.removeEventListener(ev, up);
      held = false;
      if (end) end();
      if (late) draw();
    };
    held = true;
    node.addEventListener('pointermove', mv);
    for (const ev of ['pointerup', 'pointercancel']) node.addEventListener(ev, up);
  });

  /** place of a fault in px: bar x and w, name in the bar, else right of it, else left of it; from and to = all of it */
  const spot = (label, a, b) => {
    const x = X(a), w = Math.max(5, X(b) - x), name = wide(label), inside = w > name, left = !inside && x + w + name > W - R && x - name > L;
    return { x, w, left, text: inside ? x + 8 : left ? x - 5 : x + w + 5, from: left ? x - name : x, to: inside || left ? x + w : x + w + name };
  };

  /* ---------------------------------------------------------------- one fault: bar, name, and two ends when it can be changed */
  function faultBar(f, y, h) {
    const end = f.t1 ?? o.simS, can = !!(f.edit && o.onFault);
    const bar = s('rect', { y, height: h, rx: 3 }), text = s('text', { y: y + 13 }, f.label), tip = s('title');
    const grips = can ? [0, 1].map(() => s('rect', { y, width: 8, height: h, class: 'tl-handle' })) : [];
    const g = s('g', { class: 'tl-fault' + (can ? ' edit' : ''), tabindex: 0, role: can ? 'slider' : 'img', 'data-id': f.id, 'aria-valuemin': can ? 0 : null, 'aria-valuemax': can ? o.simS : null }, bar, text, tip, grips);
    const place = (a, b) => {
      const { x, w, left, text: tx } = spot(f.label, a, b), words = `${f.label}: ${clock(a, true)} to ${clock(b, true)}`;
      set(bar, { x, width: w });
      set(text, { x: tx, 'text-anchor': left ? 'end' : 'start' });
      grips.forEach((q, i) => set(q, { x: (i ? x + w : x) - 4 }));
      tip.textContent = words;
      set(g, { 'aria-label': words + (can ? '. Arrow keys move it, with Alt they change the end' : ''), ...(can ? { 'aria-valuenow': a, 'aria-valuetext': words } : {}) });
    };
    place(f.t0, end);
    if (!can) return g;
    let now = [f.t0, end];
    const q = (t, e) => { const st = e.shiftKey ? 60 : 300; return Math.round(t / st) * st };
    const put = (a, b) => {
      a = Math.max(0, a); b = Math.min(o.simS, b);
      if (b - a < 60 || (a === now[0] && b === now[1])) return;
      now = [a, b];
      o.faults = o.faults.map(z => z.id === f.id ? { ...z, t0: a, t1: b } : z);
      place(a, b);
      o.onFault(f.id, a, b);
    };
    let from = null;
    const done = () => { from = null; draw() };
    drag(g, (t, d, e) => { from ??= now; const len = from[1] - from[0], a = Math.max(0, Math.min(o.simS - len, q(from[0] + d, e))); put(a, a + len) }, done);
    grips.forEach((p, i) => drag(p, (t, d, e) => i ? put(now[0], Math.max(now[0] + 60, q(t, e))) : put(Math.min(now[1] - 60, q(t, e)), now[1]), done));
    g.addEventListener('keydown', e => {
      const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key], st = e.shiftKey ? 60 : 300, len = now[1] - now[0];
      if (!d) return;
      e.preventDefault();
      if (e.altKey) put(now[0], now[1] + d * st); else { const a = Math.max(0, Math.min(o.simS - len, now[0] + d * st)); put(a, a + len) }
      draw();
    });
    return g;
  }

  /* ---------------------------------------------------------------- the drawing */
  function draw() {
    if (held) { late = true; return }
    late = false;
    const a = document.activeElement, focus = svg.contains(a) ? (a.classList.contains('tl-cursor') ? '.tl-cursor' : a.dataset.id !== undefined ? a.dataset.id : null) : null;
    W = Math.max(260, el.clientWidth || 800);
    const bands = Object.entries(o.bands).filter(([, b]) => b && b[1] > b[0]), lanes = [], k = [];
    /* faults whose bars or names would meet get their own lane */
    const faults = [...o.faults].sort((x, y) => x.t0 - y.t0).map(f => {
      const p = spot(f.label, f.t0, f.t1 ?? o.simS);
      let i = lanes.findIndex(x => x <= p.from);
      if (i < 0) { i = lanes.length; lanes.push(0) }
      lanes[i] = p.to + 2;
      return { ...f, lane: i };
    });
    const hB = 13, hF = 18, yB = 4 + (o.onSeek ? SEEK : 0), yF = yB + bands.length * (hB + 2) + (bands.length ? 3 : 0), yR = yF + Math.max(1, lanes.length) * (hF + 3) + 2, H = yR + 22;
    set(svg, { viewBox: `0 0 ${W} ${H}`, width: W, height: H });

    /* ruler: a step that leaves room for the labels */
    const hSpan = o.simS / 3600, step = [.25, .5, 1, 2, 3, 6, 12, 24, 48, 96].find(x => (W - L - R) / (hSpan / x) > 46) || 168;
    const name = t => hSpan > 48 ? 'day ' + fmt.num(t / DAY + 1, 1) : clock(t, false);
    for (let t = 0; t <= o.simS + 1; t += step * 3600) {
      const x = X(t), last = t >= o.simS - 1;
      k.push(s('line', { x1: x, x2: x, y1: yB - 2, y2: yR + 4, class: 'tl-grid' }));
      if (last || x <= W - R - 52) k.push(s('text', { x, y: yR + 16, 'text-anchor': t === 0 ? 'start' : last ? 'end' : 'middle', class: 'tl-tick' }, name(t)));
    }
    k.push(s('line', { x1: L, x2: W - R, y1: yR, y2: yR, class: 'tl-axis' }));
    if (o.marks && o.marks.length) {
      const w = Math.max(1, (W - L - R) * (o.markS ? o.markS / o.simS : 1 / o.marks.length) - 1), top = yR - yF - 2;
      k.push(s('g', { class: 'tl-marks' }, o.marks.map(([t, v]) => v > 0 ? s('rect', { x: X(t), y: yR - 2 - v * top, width: w, height: v * top }) : null)));
    }

    /* the line of the cursor lies below the words */
    cursorLine = s('line', { x1: 0, x2: 0, y1: 0, y2: yR + 4, class: 'tl-line' });
    const names = bands.map(([n, b], i) => {
      const y = yB + i * (hB + 2), x = X(b[0]), w = X(b[1]) - x, text = NAMES[n] || n, out = w <= wide(text) + 4, left = out && x > W - R - wide(text);
      k.push(s('rect', { x, y, width: Math.max(2, w), height: hB, rx: 2, class: 'tl-band ' + n }, s('title', {}, `${text} ${clock(b[0], false)} to ${clock(b[1], false)}`)));
      return s('text', { x: !out ? x + 5 : left ? x - 5 : x + w + 5, y: y + 10, class: 'tl-lab', 'text-anchor': left ? 'end' : 'start' }, text);
    });
    k.push(cursorLine, ...names);
    for (const f of faults) k.push(faultBar(f, yF + f.lane * (hF + 3), hF));

    cursorText = s('text', { y: 11, class: 'tl-now' });
    cursor = s('g', { class: 'tl-cursor' + (o.onSeek ? ' seek' : ''), ...(o.onSeek ? { tabindex: 0, role: 'slider', 'aria-label': 'time shown on the map', 'aria-valuemin': 0, 'aria-valuemax': o.simS } : {}) },
      s('path', { d: `M-5 ${yR + 9} L0 ${yR + 2} L5 ${yR + 9} Z` }), s('rect', { x: -8, y: 0, width: 16, height: H, fill: 'transparent' }), cursorText);
    if (o.onSeek) {
      drag(cursor, t => { api.setNow(t); o.onSeek(t) });
      cursor.addEventListener('keydown', e => {
        const d = { ArrowLeft: -300, ArrowRight: 300, PageDown: -3600, PageUp: 3600 }[e.key];
        if (!d) return;
        e.preventDefault();
        const t = Math.max(0, Math.min(o.simS, (o.now || 0) + (e.shiftKey ? d / 5 : d)));
        api.setNow(t); o.onSeek(t);
      });
    }
    k.push(cursor);
    svg.replaceChildren(...k);
    api.setNow(o.now);
    if (focus !== null) { const f = focus === '.tl-cursor' ? cursor : [...svg.querySelectorAll('.tl-fault')].find(x => x.dataset.id === focus); if (f) f.focus() }
  }

  if (opt.onSeek) svg.addEventListener('pointerdown', e => { if (e.button || e.target.closest('.tl-fault.edit')) return; const t = at(e); api.setNow(t); o.onSeek(t) });
  const ro = new ResizeObserver(() => { if (Math.abs((el.clientWidth || 800) - W) > 1) draw() });
  ro.observe(el);
  const api = {
    update(n) { o = { ...o, ...n }; draw() },
    setNow(t) {
      o.now = t;
      if (!cursor) return;
      const no = t === null || t === undefined;
      cursor.style.display = cursorLine.style.display = no ? 'none' : '';
      if (no) return;
      const x = X(t), text = clock(Math.round(t), true), left = x > W - 70;
      set(cursorLine, { x1: x, x2: x });
      set(cursor, { transform: `translate(${x} 0)`, 'aria-valuenow': Math.round(t), 'aria-valuetext': text });
      cursorText.textContent = text;
      set(cursorText, { x: left ? -5 : 5, 'text-anchor': left ? 'end' : 'start' });
    },
    destroy() { ro.disconnect(); svg.remove() },
  };
  draw();
  return api;
}
