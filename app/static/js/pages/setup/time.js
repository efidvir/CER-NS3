/* The time of the run on the shared timeline: the faults of the open case or the automatic ones, the analysis window, the
   baseline before it and the onset slice.  The shared timeline moves and resizes faults; the handles of the two windows are
   made here.  timePanel(P, shown) -> {el, refresh, destroy}; shown() = key of the network on the map. */
import { fmt } from '../../core.js';
import { h, btn, panel } from '../../ui.js';
import { timeline } from '../../parts/timeline.js';
import { clockText, epochOf, utcText } from './model.js';

const QH = 900, PAD = 10;                 // a PM interval; the left and right margin of parts/timeline.js
const inside = (v, a, b) => Math.max(a, Math.min(b, v)), hours = s => Math.round(s / 36) / 100;

export function timePanel(P, shown) {
  const box = h('div.tl-box'), info = h('span.dim.xs');
  const fit = btn('Fit into the run', () => fitAll(), { cls: 'sm', icon: 'refresh', title: 'Baseline, analysis window and automatic faults take the same places as in the 24 hours of the example, in proportion. Faults placed by hand keep their order and the proportion of their lengths.' });
  const back = btn('Undo the fit', () => undo(), { cls: 'sm', title: 'gives faults, analysis window and baseline the times they had before' });
  const el = panel({ title: 'Time of the run', sub: info, level: 3, cls: 'time', body: box, actions: [back, fit] });
  let before = null;                      // {times, after} of the last fit; it can be undone until a time changes

  /* ---------------------------------------------------------------- the settings as seconds of the run */
  const num = k => Number(P.get(k)) || 0, clip = ([a, b], s) => [Math.max(0, a), Math.min(s, b)];
  const span = () => {
    const simS = Math.max(QH, num('sim_hours') * 3600), start = epochOf(P.get('start_epoch')) || 0, a = (epochOf(P.get('win_start_utc')) ?? start) - start;
    return { simS, start, win: [a, a + num('win_hours') * 3600], base: [a - num('win_baseline_hours') * 3600, a] };
  };
  const bars = () => {
    const c = P.selected(), n = P.s.scenarios.length, end = span().simS, bar = f => ({ id: f.key, label: `${P.label(f.id)} ${f.target}`, t0: f.t0, t1: f.t1 ?? end, edit: true });
    if (c) return c.faults.map(bar);
    const auto = { id: 'auto', label: n === 1 ? `${P.label(P.s.scenarios[0])} auto` : `${n} auto`, t0: num('fault_t0'), t1: num('fault_t1'), edit: true };
    return [...(n ? [auto] : []), ...P.s.cases.filter(x => x.topo === shown()).flatMap(x => x.faults).slice(0, 6).map(bar)];
  };
  const options = () => {
    const s = span(), l = bars(), bands = { baseline: clip(s.base, s.simS), window: clip(s.win, s.simS) };
    if (l.length) bands.onset = clip([l[0].t0, l[0].t0 + QH], s.simS);
    return { simS: s.simS, startEpoch: s.start, faults: l, bands };
  };
  const move = (id, t0, t1) => id === 'auto' ? P.putAll({ fault_t0: t0, fault_t1: t1 }) : P.moveFault(id, t0, t1);
  const outside = s => s.win[0] < 0 || s.win[1] > s.simS || s.base[0] < 0 || bars().some(f => f.t0 < s.win[0] || f.t0 >= s.win[1] || f.t1 > s.simS || f.t1 <= f.t0);
  const KEYS = ['win_start_utc', 'win_hours', 'win_baseline_hours', 'fault_t0', 'fault_t1'], own = () => P.s.cases.flatMap(c => c.faults);
  const times = () => ({ args: Object.fromEntries(KEYS.map(k => [k, P.get(k)])), faults: own().map(f => [f.key, f.t0, f.t1]) });
  /** The example has the baseline in the first half of the run and the window in the next quarter.  A run below 6 h keeps a quarter for
      the baseline, from 2 h on at least one hour (the check asks for it), and gives the rest to the window, because the PM has only
      four values per hour.  The automatic faults last from a third to five sixths of the window. */
  function fitAll() {
    const s = span(), q = x => Math.max(1, Math.round(x * s.simS / QH)) * QH, short = s.simS < 21600, was = times();
    const a = q(!short ? 1 / 2 : s.simS < 7200 ? 1 / 4 : Math.max(1 / 4, 3600 / s.simS)), b = short ? Math.floor(s.simS / QH) * QH : q(3 / 4), five = x => Math.round(x / 300) * 300, t0 = five(a + (b - a) / 3), t1 = five(a + (b - a) * 5 / 6);
    P.putAll({ win_start_utc: utcText(s.start + a), win_hours: (b - a) / 3600, win_baseline_hours: a / 3600, fault_t0: t0, fault_t1: t1 });
    const l = own(), from = Math.min(...l.map(f => f.t0)), to = Math.max(...l.map(f => f.t1 ?? f.t0 + 300)), k = Math.min(1, (t1 - t0) / (to - from));
    if (l.some(f => f.t0 < a || f.t0 >= b || (f.t1 ?? 0) > b)) for (const f of l) {
      const x = five(t0 + (f.t0 - from) * k);
      f.t1 = f.t1 === null ? null : Math.max(x + 300, five(t0 + (f.t1 - from) * k));
      f.t0 = x;
    }
    before = { times: was, after: JSON.stringify(times()) };
    P.changed('times');
  }
  function undo() {
    const { times: t } = before;
    before = null;
    P.putAll(t.args);
    for (const f of own()) { const x = t.faults.find(y => y[0] === f.key); if (x) [, f.t0, f.t1] = x }
    P.changed('times');
  }

  const tl = timeline(box, { ...options(), onFault: move });
  let sig = '';
  /** calls fn(seconds moved, event) while the pointer is down */
  const drag = (down, fn) => {
    const w = box.clientWidth - 2 * PAD, simS = span().simS, mv = e => fn((e.clientX - down.clientX) / w * simS, e);
    const up = () => { removeEventListener('pointermove', mv); for (const ev of ['pointerup', 'pointercancel']) removeEventListener(ev, up) };
    addEventListener('pointermove', mv);
    for (const ev of ['pointerup', 'pointercancel']) addEventListener(ev, up);
  };

  /* ---------------------------------------------------------------- handles of the analysis window and the baseline */
  const handle = (cls, label, fn) => {
    const e = h('div.wh', { class: cls, tabindex: 0, role: 'slider', 'aria-label': label, 'aria-valuemin': 0 });
    e.addEventListener('pointerdown', d => { if (d.button) return; d.preventDefault(); e.focus(); const s = span(); drag(d, x => fn(Math.round(x / QH) * QH, s)) });
    e.addEventListener('keydown', k => { const d = { ArrowLeft: -QH, ArrowRight: QH, PageDown: -3600, PageUp: 3600 }[k.key]; if (d) { k.preventDefault(); fn(d, span()) } });
    return e;
  };
  const setWin = (s, a, b) => P.putAll({ win_start_utc: utcText(s.start + a), win_hours: hours(b - a) });
  const H = {
    body: handle('body', 'analysis window', (d, s) => { const x = inside(d, -s.win[0], s.simS - s.win[1]); setWin(s, s.win[0] + x, s.win[1] + x) }),
    left: handle('edge', 'start of the analysis window', (d, s) => setWin(s, inside(s.win[0] + d, 0, s.win[1] - QH), s.win[1])),
    right: handle('edge', 'end of the analysis window', (d, s) => setWin(s, s.win[0], inside(s.win[1] + d, s.win[0] + QH, s.simS))),
    base: handle('edge', 'start of the baseline', (d, s) => P.put('win_baseline_hours', hours(s.win[0] - inside(s.base[0] + d, 0, Math.max(0, s.win[0] - 3600 * ((P.args.get('win_baseline_hours') || {}).min || .25)))))),
  };
  box.append(...Object.values(H));
  function place(s) {
    const w = clip(s.win, s.simS), b = clip(s.base, s.simS), two = b[1] > b[0], x = t => `calc(${PAD}px + (100% - ${2 * PAD}px) * ${inside(t / s.simS, 0, 1)})`;
    const put = (e, on, t, text, lane) => {
      e.hidden = !on;
      Object.assign(e.style, { left: x(t), top: lane ? '19px' : '4px' });        // the lanes of parts/timeline.js
      for (const [k, v] of [['valuenow', Math.round(t)], ['valuemax', s.simS], ['valuetext', text]]) e.setAttribute('aria-' + k, v);
      e.title = `${e.getAttribute('aria-label')}: ${text}. Drag it, or use the arrow keys.`;
    };
    put(H.body, w[1] > w[0], w[0], `${clockText(w[0])} to ${clockText(w[1])}`, two);
    H.body.style.width = `calc((100% - ${2 * PAD}px) * ${Math.max(0, w[1] - w[0]) / s.simS})`;
    put(H.left, w[1] > w[0], w[0], clockText(w[0]), two);
    put(H.right, w[1] > w[0], w[1], clockText(w[1]), two);
    put(H.base, two, b[0], clockText(b[0]), false);
  }

  function refresh() {
    const s = span(), o = options(), now = JSON.stringify(o);
    if (before && JSON.stringify(times()) !== before.after) before = null;
    back.hidden = !before;
    if (now === sig) return;
    sig = now;
    place(s);
    fit.hidden = !outside(s) || s.simS < 2 * QH;
    info.textContent = `${fmt.num(s.simS / 3600, 2)} h from ${utcText(s.start)} UTC. Drag faults and windows, or use the arrow keys.`;
    tl.update(o);
  }
  refresh();
  return { el, refresh, destroy() { tl.destroy() } };
}
