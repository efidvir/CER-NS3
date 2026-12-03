/** Charts of the dashboard (DESIGN.md sections 6 and 7).  Plain ES module, no library; styles in css/charts.css.
 *
 *  fn(el, options) -> { update(patch), destroy(), setCursor(x), toBlob('png'|'svg'|'csv') }
 *      const c = timeSeries(box, { title: 'Alarms raised', unit: 'per 15 min', dx: 900, start_epoch, group: 'case',
 *        series: [{ name: 'all', y: timeline.all, kind: 'area', step: true }], bands: timeBands(times, truth) });
 *
 *  The chart fills `el`.  update(patch) merges the patch into the options and draws in the next frame: a live page pushes to
 *  its arrays and calls update() as often as it likes.  Call destroy() when the page leaves.  Colours are token names
 *  ('--truth') or CSS colours; a series without one takes --s1..--s8 by its place in the list and keeps it when others are
 *  hidden.  Missing values are null: lines break, cells are hatched, tables show a dash.  Data goes into the page as text.
 *
 *  Every chart   title, unit, sub, note (texts), height (px), empty (sentence), busy (dims the picture while data loads),
 *                fmt(value) -> text, legend (false hides it), tools (false hides table and save), head (false hides the
 *                title row), file (name of saved files), group (charts with the same name share the time cursor and line up)
 *  Time axis     x in seconds from the start; start_epoch (Unix seconds) shows the UTC clock, clock: 'utc'|'local'|'elapsed';
 *                x0, x1 (range), now (x of a "now" line), bands: [{x0, x1, kind:'fault'|'onset'|'window'|'base', label}]
 *                (timeBands(times, truth) builds them from GET exp/{name}/case), bandLabels (false hides their names),
 *                brush: true with onBrush(x0, x1) (null, null when cleared), range: [x0, x1] sets the selection,
 *                onHover(x|null), onClick(x)
 *  timeSeries    series: [{name, y, x | dx, t0, kind:'line'|'area'|'band', step, lo, hi, color, dash, dots}], x or dx for all;
 *                step with dx = a value for each bin; log, y0, y1, zero (force the zero line), gap (seconds that break a line),
 *                refs: [{y, label, color}] (the value is written behind a label without a digit), endLabels
 *                (false hides names and dots at the line ends), last (false hides the newest value in the legend)
 *  gantt         lanes: [{id, label, items: [{t0, t1 (null = still open), kind, label, tip}]}], kinds: [{id, name, color}] in
 *                drawing order, laneH, maxHeight, pack (overlaps below each other; default up to 400 intervals),
 *                onClick(item, lane), onPick(x|null, lane) for a click beside the intervals
 *  bars          items: [{id, label, value, value2, color, tip}], dir: 'h'|'v', names: [value, value2], colors: [.., ..],
 *                log, min, max, axis (value axis under horizontal bars), refs: [{v, label}], selected (id), rowH, maxHeight,
 *                onClick(item)
 *  heatmap       rows, cols: [text | {id, label}], values: [[..]] | flat array | (r, c) => value, scale: 'seq'|'div'|'rank',
 *                min, max, mid, log, classes: [{to, label, color}] for ranks, text (false | (v, r, c) => text), rowH, colW,
 *                maxHeight, colX: [seconds] (joins the time cursor), selected: {row, col}, tip(r, c) => text, onClick(r, c);
 *                null = no data, Infinity = not in the list
 *  scatter       series: [{name, color, shape:'circle'|'square'|'triangle'|'diamond', points: [{x, y, id, label, tip, r}]}],
 *                xLabel, xUnit, yLabel, unit (of y), log (y), logX, x0, x1, y0, y1, zero, zeroX, fmtX, diagonal,
 *                refs: [{x | y, label, color}], onClick(point)
 *  spark         y, x | dx, start_epoch, x0, x1, y0, y1, color, area, height
 *  ring          value, max (1 = share), text, label, color, size, thickness | parts: [{name, value, color}], total
 *  segbar        parts: [{id, name, value, color}], tall (true: shares on the parts, 'value': numbers), total, onClick(part)
 *
 *  setCursor     time charts and spark: x in seconds (a playhead); bars, scatter, ring, segbar: id; heatmap: {row, col} or x
 *                with colX; null clears it
 *  Keys          arrows read the values, Home and End jump, Enter clicks, Shift with arrows selects a range, Escape leaves
 *  Legend        a click shows one series alone, Ctrl or Shift with a click hides or shows one */

const SVG = 'http://www.w3.org/2000/svg', ROOT = document.documentElement;
const isNum = v => typeof v === 'number' && v - v === 0;
const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
const r1 = v => Math.round(v * 10) / 10;
const ink = c => typeof c === 'string' && c.startsWith('--') ? `var(${c})` : c;
/** Categorical colours in fixed order; there is no ninth hue. */
const slot = i => i < 8 ? `--s${i + 1}` : '--other';

if (!document.querySelector('link[href*="charts.css"]'))
  document.head.append(Object.assign(document.createElement('link'), { rel: 'stylesheet', href: new URL('../css/charts.css', import.meta.url).href }));

/* ================================================================ DOM */
function h(tag, cls, text, props) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  for (const k in props) k.includes('-') || k === 'role' ? n.setAttribute(k, props[k]) : n[k] = props[k];
  return n;
}
function s(parent, tag, a, text) {
  const n = document.createElementNS(SVG, tag);
  for (const k in a) if (a[k] != null) k === 'fill' || k === 'stroke' ? n.style[k] = ink(a[k]) : n.setAttribute(k, a[k]);
  if (text != null) n.textContent = text;
  if (parent) parent.append(n);
  return n;
}
const put = (n, t) => { if (n.textContent !== t) n.textContent = t; n.hidden = !t; };
/** Height of a scroll area that ends between two rows. */
const whole = (total, max, row) => total <= max ? total : Math.max(1, Math.floor(max / row)) * row;
/** Rectangle with a radius per corner: top left, top right, bottom right, bottom left. */
function box(x, y, w, ht, a = 0, b = a, c = a, d = a) {
  const m = Math.min(w / 2, ht / 2);
  [a, b, c, d] = [a, b, c, d].map(r => Math.max(0, Math.min(r, m)));
  return `M${r1(x + a)} ${r1(y)}H${r1(x + w - b)}q${b} 0 ${b} ${b}V${r1(y + ht - c)}q0 ${c} ${-c} ${c}H${r1(x + d)}q${-d} 0 ${-d} ${-d}V${r1(y + a)}q0 ${-a} ${a} ${-a}Z`;
}
const ICON = {
  table: 'M2.5 3.5h11v9h-11zM2.5 6.5h11M2.5 9.5h11M6.5 3.5v9', save: 'M8 2.5v7M5 7l3 3 3-3M3 12.5h10', more: 'M4 8h.01M8 8h.01M12 8h.01'
};
function tool(icon, label, onclick) {
  const b = h('button', 'ch-btn', null, { type: 'button', title: label, 'aria-label': label, onclick });
  s(s(b, 'svg', { viewBox: '0 0 16 16', width: 14, height: 14, 'aria-hidden': 'true' }), 'path', { d: ICON[icon] });
  return b;
}

/* ================================================================ tokens, text, numbers */
const TOK = new Map(), WID = new Map(), MEAS = document.createElement('canvas').getContext('2d');
/** Computed value of a colour or font token; canvas and saved files cannot use var(). */
function tok(n) {
  if (!n || !n.startsWith('--')) return n;
  if (!TOK.has(n)) TOK.set(n, getComputedStyle(ROOT).getPropertyValue(n).trim());
  return TOK.get(n);
}
function rgb(c) {
  MEAS.fillStyle = '#000';
  MEAS.fillStyle = tok(c);
  const m = MEAS.fillStyle;
  return m[0] === '#' ? [1, 3, 5].map(i => parseInt(m.slice(i, i + 2), 16)) : m.match(/[\d.]+/g).slice(0, 3).map(Number);
}
const font = (px, fam = '--f-head', weight = 400) => `${weight} ${px}px ${tok(fam)}`;
/** Text width in px. */
function tw(t, f = font(11)) {
  const k = f + t;
  if (!WID.has(k)) { if (WID.size > 6000) WID.clear(); MEAS.font = f; WID.set(k, MEAS.measureText(t).width); }
  return WID.get(k);
}
function cut(t, px, f) {
  if (tw(t, f) <= px) return t;
  let n = t.length;
  while (n > 1 && tw(t.slice(0, n) + '…', f) > px) n--;
  return n > 1 ? t.slice(0, n) + '…' : '';
}
const F0 = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 }), F4 = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 4 });
const FK = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }), FD = new Map();
const num = v => v === Infinity ? 'not ranked' : !isNum(v) ? '–' : Math.abs(v) >= 1000 ? F0.format(v) : F4.format(v);
const withUnit = (t, u) => u && !t.split(/[\s,()]+/).includes(u) ? `${t}, ${u}` : t;
const pct = v => v > 0 && v < .01 ? '< 1 %' : v > .99 && v < 1 ? '> 99 %' : Math.round(v * 100) + ' %';
/** One style for the whole axis: full numbers below 10,000, compact above. */
function axisFmt(t) {
  if (Math.max(...t.map(Math.abs)) >= 1e4) return v => FK.format(v);
  const d = t.length > 1 ? clamp(-Math.floor(Math.log10(Math.min(...t.slice(1).map((v, i) => Math.abs(v - t[i])))) + 1e-9), 0, 6) : 0;
  if (!FD.has(d)) FD.set(d, new Intl.NumberFormat('en-US', { minimumFractionDigits: d, maximumFractionDigits: d }));
  return v => FD.get(d).format(v);
}
/** Round 1-2-5 ticks that cover a..b. */
function nice(a, b, n, int) {
  const raw = (b - a) / Math.max(1, n), p = 10 ** Math.floor(Math.log10(raw)), f = raw / p;
  let st = (f > 5 ? 10 : f > 2 ? 5 : f > 1 ? 2 : 1) * p;
  if (int && st < 1) st = 1;
  const lo = Math.floor(a / st + 1e-9) * st, hi = Math.ceil(b / st - 1e-9) * st, out = [];
  for (let i = 0; lo + i * st <= hi + st / 2 && i < 100; i++) out.push(+(lo + i * st).toPrecision(12));
  return out;
}
/** Scale of one value axis between the pixels p0 (low) and p1 (high): {f, t: ticks}.  A logarithmic axis with zeros keeps
 *  14 px for the part from 0 to its first decade, so that zero has a place of its own. */
function scale(lo, hi, pos, int, o, p0, p1, per) {
  const len = Math.abs(p1 - p0), sg = p1 > p0 ? 1 : -1, n = Math.max(2, Math.floor(len / per));
  if (o.log && pos < Infinity) {
    const z = lo <= 0 ? 14 : 0, a = Math.floor(Math.log10(pos) + 1e-9), b = Math.max(a + 1, Math.ceil(Math.log10(hi) - 1e-9));
    const k = (len - z) / (b - a), p = 10 ** a, t = z ? [0] : [], st = Math.ceil((b - a) / n);
    for (let i = a; i <= b && i < 300; i += st) t.push(+(10 ** i).toPrecision(6));
    return { t, f: v => p0 + sg * (v <= 0 ? 0 : v < p ? z * v / p : z + (Math.log10(v) - a) * k) };
  }
  if (lo > hi) [lo, hi] = [0, 1];
  if (o.zero ?? (lo >= 0 && lo < hi / 2)) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
  if (lo === hi) { const d = Math.abs(lo) / 10 || 1; hi += d; if (lo) lo -= d; }
  lo = o.lo ?? lo; hi = o.hi ?? hi;
  let all, d0, d1, t, m = n;
  do {                                     // given ends can cut off ticks: a finer step until at least three are inside
    all = nice(lo, hi, m, int); d0 = o.lo ?? all[0]; d1 = o.hi ?? all[all.length - 1];
    t = all.filter(v => v >= d0 - 1e-9 && v <= d1 + 1e-9);
  } while (t.length < 3 && (m *= 2) < 40);
  const k = (p1 - p0) / (d1 - d0 || 1);
  return { t, f: v => p0 + (v - d0) * k };
}

/* ================================================================ time */
const DAY = 86400, MON = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
const STEPS = [.01, .02, .05, .1, .2, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, DAY, 2 * DAY, 7 * DAY, 30 * DAY];
function dur(t) {
  if (!isNum(t)) return '–';
  const a = Math.abs(t) < 60 ? Math.abs(t) : Math.round(Math.abs(t)), sg = t < 0 ? '-' : '';
  if (a < 60) return `${sg}${num(a)} s`;
  const p = [[a / DAY, 'd'], [a % DAY / 3600, 'h'], [a % 3600 / 60, 'min'], [a < DAY ? a % 60 : 0, 's']];
  return sg + p.map(([v, u]) => [Math.floor(v), u]).filter(q => q[0]).map(q => q.join(' ')).join(' ');
}
/** Texts of the time axis: UTC or local clock when start_epoch is known, the time since the start otherwise. */
function clockOf(o) {
  const mode = isNum(o.start_epoch) ? o.clock || 'utc' : 'elapsed';
  if (mode === 'elapsed')
    return { base: 0, zone: '', full: dur, short: dur, tick: (t, st) => !t ? '0' : st < 60 ? `${num(t)} s` : st < 3600 ? `${t / 60} min` : st < DAY ? `${t / 3600} h` : `${t / DAY} d` };
  const base = o.start_epoch - (mode === 'local' ? new Date(o.start_epoch * 1e3).getTimezoneOffset() * 60 : 0);
  const at = t => new Date(Math.round((base + t) * 1e3)), day = d => `${d.getUTCDate()} ${MON[d.getUTCMonth()]}`;
  const hm = (t, sec) => at(t).toISOString().slice(11, sec ? 19 : 16), short = t => hm(t, Math.round(base + t) % 60);
  return { base, zone: mode === 'utc' ? 'UTC' : 'local time', short, full: t => `${day(at(t))} ${short(t)}`, tick: (t, st) => Math.round(base + t) % DAY ? hm(t, st < 60) : day(at(t)) };
}
function timeTicks(a, b, n, { base, zone }) {
  // without a clock the labels count whole minutes, hours or days
  const w = b - a, min = zone ? 0 : w > 4 * DAY ? DAY : w > 7200 ? 3600 : w > 150 ? 60 : 0, st = STEPS.find(v => v >= min && w / v <= n) || 90 * DAY, out = [];
  for (let k = Math.ceil((a + base) / st - 1e-6); k * st - base <= b + st * 1e-6 && out.length < 100; k++) out.push(+(k * st - base).toFixed(3));
  return [st, out];
}
const BAND = {
  fault: ['--band-fault', '--truth', 'fault'], onset: ['--band-onset', '--crit', 'onset'],
  window: ['--band-window', '--accent', 'window'], base: ['--band-base', '--ink-3', 'baseline']
};
BAND.baseline = BAND.base;
/** Bands of a case from the answer of GET exp/{name}/case: baseline, window, faults, onset. */
export function timeBands(times = {}, truth = []) {
  const b = (kind, r, label) => r && isNum(r[0]) && isNum(r[1]) ? [{ x0: r[0], x1: r[1], kind, label }] : [];
  return [...b('base', times.baseline), ...b('window', times.win), ...truth.flatMap(t => b('fault', [t.t0, t.t1], t.label || t.id)), ...b('onset', times.onset)];
}

/* ================================================================ tooltip and small floating panel */
/** Above everything, also inside a full-screen element or an open dialog. */
const layer = c => document.fullscreenElement || c.fig.closest('dialog[open]') || document.body;
const keyMark = (shape, color) => { const k = h('i', 'ch-key ' + (shape || 'box')); k.style.setProperty('--c', ink(color || 'transparent')); return k; };
const tip = {
  /** rows: [{color, shape, value, name}], foot: lines of text.  Values lead, names follow. */
  show(chart, x, y, head, rows, foot = []) {
    const b = this.el ||= h('div', 'ch-tip', null, { 'aria-hidden': 'true' }), g = h('div', 'ch-tip-g');
    for (const r of rows) g.append(r.color ? keyMark(r.shape || 'line', r.color) : h('i'), h('b', '', r.value), h('span', '', r.name));
    b.replaceChildren(...[head && h('div', 'ch-tip-h', head), rows.length && g, ...foot.filter(Boolean).map(t => h('div', 'ch-tip-f', t))].filter(Boolean));
    if (b.parentNode !== layer(chart)) layer(chart).append(b);
    b.hidden = false;
    b.style.left = b.style.top = '0';              // the natural width, not what is left of the window at the old place
    this.owner = chart;
    this.at = performance.now();
    const w = b.offsetWidth, ht = b.offsetHeight;
    b.style.left = Math.max(4, x + 16 + w > innerWidth - 4 ? x - 16 - w : x + 16) + 'px';
    b.style.top = clamp(y - ht / 2, 4, Math.max(4, innerHeight - ht - 4)) + 'px';
  },
  hide(chart) { if (this.el && (!chart || this.owner === chart)) this.el.hidden = true; }
};
// a scroll moves the chart away from the tooltip, except right after a key moved the cursor and scrolled along
addEventListener('scroll', () => { if (performance.now() - tip.at > 120) tip.hide(); }, { capture: true, passive: true });
let closePop = null;
function popup(chart, anchor, node) {
  if (closePop) { const same = closePop.anchor === anchor; closePop(); if (same) return; }
  const p = h('div', 'ch-pop'), a = anchor.getBoundingClientRect();
  p.append(node);
  layer(chart).append(p);
  p.style.left = clamp(a.right - p.offsetWidth, 4, Math.max(4, innerWidth - p.offsetWidth - 4)) + 'px';
  p.style.top = (a.bottom + 4 + p.offsetHeight > innerHeight ? Math.max(4, a.top - 4 - p.offsetHeight) : a.bottom + 4) + 'px';
  const off = e => {
    if (e.type === 'keydown' ? e.key !== 'Escape' : p.contains(e.target) || anchor.contains(e.target)) return;
    closePop();
    if (e.type === 'keydown') { e.stopPropagation(); anchor.focus(); }
  };
  closePop = () => { p.remove(); closePop = null; for (const t of ['pointerdown', 'keydown', 'wheel']) document.removeEventListener(t, off, true); };
  closePop.anchor = anchor;
  for (const t of ['pointerdown', 'keydown', 'wheel']) document.addEventListener(t, off, true);
  p.querySelector('button')?.focus();
}

/* ================================================================ base of every chart */
const LIVE = new Set(), GROUPS = new Map();
let uid = 0;
new MutationObserver(() => { TOK.clear(); WID.clear(); for (const c of LIVE) c.queue(); }).observe(ROOT, { attributes: true, attributeFilter: ['data-theme'] });

/** Frame with title, legend, plot, table, saving, size and theme.  A chart adds read() -> has data, paint(), keys() for the legend
 *  and data() -> {head, n, row(i)} for the table. */
class Chart {
  constructor(el, o, kind, hint, mini) {
    Object.assign(this, { el, o: { ...o }, kind, mini, off: new Set(), w: 0, page: 0, sort: null });
    const f = this.fig = h('figure', `ch-fig ch-${kind}${mini ? ' ch-mini' : ''}`);
    this.cap = h('figcaption', 'ch-head');
    this.cap.append(this.tTitle = h('b', 'ch-title'), this.tUnit = h('span', 'ch-unit'), this.tSub = h('span', 'ch-sub'), this.tRead = h('span', 'ch-read'));
    this.tools = h('div', 'ch-tools');
    this.tools.append(...mini ? [tool('more', 'Table and files', e => popup(this, e.currentTarget, this.panel()))]
      : [this.bTab = tool('table', 'Show the values as a table', () => this.showTable(!this.tabOn)),
        tool('save', 'Save as PNG, SVG or CSV', e => popup(this, e.currentTarget, this.menu()))]);
    this.leg = h('div', 'ch-legend', null, { role: 'group', 'aria-label': 'Legend' });
    this.body = h('div', 'ch-plot', null, { tabIndex: 0, role: 'group', 'aria-roledescription': 'chart', 'data-keys': hint || '' });
    this.tab = h('div', 'ch-table', null, { hidden: true });
    this.none = h('p', 'ch-empty', null, { hidden: true });
    this.tNote = h('p', 'ch-note');
    this.voice = h('div', 'ch-sr', null, { 'aria-live': 'polite' });
    f.append(this.cap, this.tools, this.leg, this.body, this.none, this.tab, this.tNote, this.voice);
    this.body.addEventListener('keydown', e => { if (!e.altKey && !e.metaKey && this.ok && this.key(e)) { e.preventDefault(); e.stopPropagation(); } });
    this.body.addEventListener('blur', () => this.out());
  }
  start() {
    this.el.replaceChildren(this.fig);
    LIVE.add(this);
    this.ro = new ResizeObserver(e => { const w = Math.floor(e[0].contentRect.width); if (w !== this.w) { this.w = w; this.queue(); } });
    this.ro.observe(this.fig);
    this.io = new IntersectionObserver(e => {
      this.away = !e[e.length - 1].isIntersecting;
      if (this.away) tip.hide(this); else if (this.stale) this.queue();
    }, { rootMargin: '300px', scrollMargin: '300px' });
    this.io.observe(this.fig);
    this.w = Math.floor(this.fig.clientWidth);
    this.draw();
    return { update: p => this.update(p), destroy: () => this.destroy(), setCursor: x => this.setCursor(x), toBlob: t => this.toBlob(t), chart: this };
  }
  update(patch) {
    if (patch && 'range' in patch) this.range = patch.range;
    Object.assign(this.o, patch);
    this.queue();
  }
  /** One drawing per frame however often the data changes, none while the chart is far outside the window.  The timer serves
   *  hidden tabs, where frames pause. */
  queue() {
    if (this.away) { this.stale = true; return; }
    if (this.wait) return;
    const go = () => { cancelAnimationFrame(this.wait); clearTimeout(t); if (this.wait) { this.wait = 0; this.draw(); } };
    this.wait = requestAnimationFrame(go);
    const t = setTimeout(go, 300);
  }
  destroy() {
    this.dead = true;
    clearTimeout(this.tt);
    clearTimeout(this.kt);
    this.ro?.disconnect();
    this.io?.disconnect();
    LIVE.delete(this);
    this.join(null);
    tip.hide(this);
    if (closePop && this.fig.contains(closePop.anchor)) closePop();
    this.fig.remove();
  }
  draw() {
    if (this.dead) return;
    const o = this.o;
    this.stale = false;
    this.join(o.group);
    put(this.tTitle, o.title || '');
    put(this.tUnit, o.unit || '');
    put(this.tSub, o.sub || '');
    put(this.tNote, o.note || '');
    const tools = o.tools !== false;
    this.tools.hidden = !tools;
    this.fig.classList.toggle('bare', !tools);
    this.fig.classList.toggle('busy', !!o.busy);
    this.body.setAttribute('aria-label', [o.title || this.kind, o.unit, o.sub].filter(Boolean).join(', '));
    if (!this.w) return;                 // not on the page yet; the ResizeObserver draws later
    let why = o.empty || 'There is no data yet.';
    try {
      this.ok = !!this.read();
      this.body.hidden = !this.ok || !!this.tabOn;             // before paint(), which measures the scroll area
      if (this.ok && !this.tabOn) this.paint();
    } catch (e) { console.error(e); this.ok = false; this.body.hidden = true; why = `The chart cannot draw this data: ${e.message}`; }
    put(this.none, this.ok ? '' : why);
    this.none.style.minHeight = this.mini ? '' : Math.min(o.height || 160, 220) + 'px';
    this.tools.style.visibility = this.ok ? '' : 'hidden';
    this.legend();
    // without a title the legend shares its row with the buttons
    const slim = !o.title && !o.sub && !this.mini && !this.leg.hidden && !this.chip;
    this.cap.hidden = !(o.head ?? !this.mini) || slim || !(o.title || o.sub || (tools && !this.mini));
    this.fig.classList.toggle('slim', slim && tools);
    if (this.tabOn) this.showTable(true, true);
  }

  /* ---------------- charts of one group: shared cursor, same plot edges */
  join(name) {
    if (this.grp === name) return;
    const old = GROUPS.get(this.grp);
    if (old) { old.delete(this); if (!old.size) GROUPS.delete(this.grp); }
    this.grp = name;
    if (name) (GROUPS.get(name) || GROUPS.set(name, new Set()).get(name)).add(this);
  }
  /** Left and right room of the plot: the largest need in the group, so that the time axes line up. */
  room(l, r) {
    this.need = [l, r];
    const g = GROUPS.get(this.grp);
    if (!g) return [l, r];
    const m = [0, 1].map(i => Math.max(...[...g].map(c => c.need && c.w ? c.need[i] : 0)));
    if (g.edge !== m.join()) { g.edge = m.join(); for (const c of g) if (c !== this) c.queue(); }
    return m;
  }
  share(x) { for (const c of GROUPS.get(this.grp) || []) if (c !== this) c.follow(x); this.o.onHover?.(x); }
  follow() { }
  setCursor() { }
  out() { tip.hide(this); }
  key() { return false; }
  val(v) { return (this.o.fmt || num)(v); }
  valu(v) { const t = this.val(v), u = this.o.unit; return u && u.length < 9 && isNum(v) ? `${t} ${u}` : t; }
  say(t) { this.voice.textContent = t; }

  /* ---------------- legend: click shows one series alone, Ctrl or Shift hides or shows one */
  shown(k) { return !this.off.has(k); }
  legend() {
    const k = this.ok && !this.tabOn && this.o.legend !== false ? this.keys() : [];
    this.leg.hidden = !(k.length > 1 || (k.length && this.o.legend));
    if (this.leg.hidden) { this.legSig = ''; return; }
    const sig = JSON.stringify([k, [...this.off]]);
    if (sig === this.legSig) return;
    this.legSig = sig;
    const had = this.leg.contains(document.activeElement) ? [...this.leg.children].indexOf(document.activeElement) : -1;
    this.leg.replaceChildren(...k.map(q => {
      const only = q.key === undefined, title = 'Click: show this one alone. Ctrl+click: hide or show it.';
      const b = only ? h('span', 'ch-leg') : h('button', 'ch-leg', null, { type: 'button', 'aria-pressed': String(this.shown(q.key)), title });
      b.append(keyMark(q.shape, q.color), h('span', '', q.name));
      if (q.text != null) b.append(h('b', '', q.text));
      b.append(q.val = h('b', 'ch-now'));
      if (!only) b.addEventListener('click', e => this.isolate(q.key, e.ctrlKey || e.metaKey || e.shiftKey, k.map(x => x.key)));
      return b;
    }));
    this.legVal = new Map(k.map(q => [q.key, q.val]));
    if (had >= 0) this.leg.children[had]?.focus();
  }
  isolate(k, one, all) {
    if (one) this.off.has(k) ? this.off.delete(k) : this.off.add(k);
    else { const alone = all.every(x => (x === k) === this.shown(x)); this.off = new Set(alone ? [] : all.filter(x => x !== k)); }
    if (all.every(x => this.off.has(x))) this.off.clear();
    this.draw();
  }
  keys() { return []; }

  /* ---------------- table view: 100 rows a page, click on a heading sorts */
  showTable(on, again) {
    clearTimeout(this.tt);
    if (again && Date.now() - this.tabAt < 900) { this.tt = setTimeout(() => this.tabOn && !this.dead && this.showTable(true), 900); return; }
    this.tabAt = Date.now();
    this.tabOn = on;
    this.bTab?.setAttribute('aria-pressed', String(on));
    this.tab.hidden = !on || !this.ok;
    this.body.hidden = on || !this.ok;
    if (on) { tip.hide(this); this.refill(this.tab); }
    this.legend();
    if (!on) this.draw();
  }
  /** New table in place of the old one; keyboard focus and scroll position stay. */
  refill(box) {
    const q = () => [...box.querySelectorAll('button, .ch-tw')], i = q().indexOf(document.activeElement), w = box.querySelector('.ch-tw'), at = w && [w.scrollLeft, w.scrollTop];
    box.replaceChildren(...this.table());
    if (at) [box.firstChild.scrollLeft, box.firstChild.scrollTop] = at;
    if (i >= 0) q()[i]?.focus();
  }
  table() {
    const d = this.data(), P = 100, so = this.sort, last = Math.max(0, Math.ceil(d.n / P) - 1), pg = this.page = Math.min(this.page, last);
    let ix = null;
    if (so) {
      const v = Array.from({ length: d.n }, (_, i) => d.row(i)[so.c]), miss = x => x == null || x !== x || x === '';
      ix = v.map((_, i) => i).sort((a, b) => miss(v[a]) || miss(v[b]) ? miss(v[a]) - miss(v[b]) : (v[a] < v[b] ? -1 : v[a] > v[b] ? 1 : a - b) * so.dir);
    }
    const redo = () => this.showTable(true), t = h('table'), hr = t.createTHead().insertRow(), bd = t.createTBody(), w = h('div', 'ch-tw', null, { tabIndex: 0 });
    const one = d.n ? d.row(0) : [], nc = d.head.map((_, c) => typeof one[c] === 'number' || (one[c] == null && c > 0));
    d.head.forEach((x, c) => {
      const th = h('th', nc[c] ? 'n' : '', null, { scope: 'col' });
      if (so?.c === c) th.setAttribute('aria-sort', so.dir > 0 ? 'ascending' : 'descending');
      th.append(h('button', '', x, { type: 'button', onclick: () => { this.sort = { c, dir: so?.c === c ? -so.dir : 1 }; redo(); } }));
      hr.append(th);
    });
    for (let i = pg * P; i < Math.min(d.n, (pg + 1) * P); i++) {
      const tr = bd.insertRow();
      d.row(ix ? ix[i] : i).forEach((v, c) => {
        const td = tr.insertCell();
        td.textContent = v == null || v === '' || v !== v ? '–' : typeof v === 'number' ? num(v) : v;
        if (nc[c]) td.className = 'n';
      });
    }
    w.append(t);
    if (d.n <= P) return [w];
    const nav = h('div', 'ch-pages', `Rows ${num(pg * P + 1)} to ${num(Math.min(d.n, (pg + 1) * P))} of ${num(d.n)}`);
    for (const [l, to] of [['First', 0], ['Back', pg - 1], ['Next', pg + 1], ['Last', last]])
      nav.append(h('button', 'ch-txt', l, { type: 'button', disabled: to < 0 || to > last || to === pg, onclick: () => { this.page = to; redo(); } }));
    return [w, nav];
  }
  menu() {
    const m = h('div', 'ch-menu');
    for (const [t, l] of [['png', 'Picture (PNG)'], ['svg', 'Drawing (SVG)'], ['csv', 'Values (CSV)']])
      m.append(h('button', '', l, { type: 'button', onclick: () => { closePop?.(); this.save(t); } }));
    return m;
  }
  /** The small charts have no room of their own: table and files open in a floating panel. */
  panel() {
    const p = h('div', 'ch-panel'), t = h('div', 'ch-table');
    this.showTable = () => this.refill(t);
    this.showTable();
    p.append(h('b', 'ch-title', [this.o.title, this.o.unit].filter(Boolean).join(', ') || 'Values'), t, this.menu());
    return p;
  }

  /* ---------------- files */
  async save(type) {
    try {
      const name = (this.o.file || this.o.title || this.kind).replace(/[^\w.-]+/g, '_').slice(0, 80);
      const a = h('a', '', null, { href: URL.createObjectURL(await this.toBlob(type)), download: `${name}.${type}` });
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    } catch (e) { console.error(e); this.say('The file could not be saved.'); put(this.tNote, `The file could not be saved: ${e.message}`); }
  }
  async toBlob(type = 'png') {
    if (!this.ok) throw Error('this chart has no data to save');
    if (type === 'csv') {
      // a text that starts like a formula gets an apostrophe, because spreadsheets would run it
      const text = v => `"${(/^[=+@-]/.test(v) ? "'" : '') + v.replace(/"/g, '""')}"`;
      const d = this.data(), q = v => v == null || v !== v ? '' : v === Infinity ? num(v) : isNum(v) ? String(v) : text(v), l = [d.head.map(q)];
      for (let i = 0; i < d.n; i++) l.push(d.row(i).map(q));
      return new Blob([l.map(r => r.join(',')).join('\r\n') + '\r\n'], { type: 'text/csv' });
    }
    if (this.tabOn) { this.body.hidden = false; this.paint(); }                // the table hides the plot
    const [node, w, ht] = this.standalone(), svg = new Blob([new XMLSerializer().serializeToString(node)], { type: 'image/svg+xml' });
    this.body.hidden = !!this.tabOn;
    if (type === 'svg') return svg;
    const img = new Image(), url = URL.createObjectURL(svg), k = Math.min(2, 16000 / Math.max(w, ht));
    img.src = url;
    await img.decode();
    const c = h('canvas', '', null, { width: Math.round(w * k), height: Math.round(ht * k) });
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    URL.revokeObjectURL(url);
    return new Promise((ok, bad) => c.toBlob(b => b ? ok(b) : bad(Error('the browser refused the picture')), 'image/png'));
  }
  /** The whole chart as one SVG with fixed colours: title, legend, plot (also the part outside the scroll area), note. */
  standalone() {
    const P = 16, o = this.o, parts = this.art(), W = Math.max(...parts.map(p => p.w)) + 2 * P, out = s(null, 'svg', { xmlns: SVG }), bg = s(out, 'rect', { fill: tok('--panel') });
    let y = P;
    const text = (x, yy, t, f, c) => { const n = s(out, 'text', { x, y: yy, fill: tok(c) }, t); n.style.font = f; return tw(t, f); };
    if (o.title || o.unit) {
      const w = o.title ? text(P, y + 12, o.title, font(14, '--f-head', 600), '--ink') + 8 : 0;
      if (o.unit) text(P + w, y + 12, o.unit, font(12, '--f-ui'), '--ink-3');
      y += 24;
    }
    if (o.sub) { text(P, y + 8, o.sub, font(12, '--f-ui'), '--ink-2'); y += 18; }
    const k = this.o.legend === false ? [] : this.keys();
    if (k.length > 1 || (k.length && o.legend)) {
      let x = P;
      for (const q of k) {
        if (q.key !== undefined && !this.shown(q.key)) continue;
        const t = q.text != null ? `${q.name} ${q.text}` : q.name, w = tw(t, font(12, '--f-ui')) + 34;
        if (x > P && x + w > W - P) { x = P; y += 18; }
        swatch(out, x, y + 1, q);
        text(x + 18, y + 10, t, font(12, '--f-ui'), '--ink-2');
        x += w;
      }
      y += 24;
    }
    for (const p of parts) {
      const n = p.image ? s(null, 'image', { href: p.image, width: p.w, height: p.h }) : p.node.cloneNode(true);
      if (!p.image) freeze(p.node, n);
      n.setAttribute('x', P); n.setAttribute('y', y); n.setAttribute('width', p.w); n.setAttribute('height', p.h);
      out.append(n);
      y += p.h;
    }
    if (o.note) { text(P, y + 14, o.note, font(11, '--f-ui'), '--ink-3'); y += 20; }
    y += P;
    for (const n of [out, bg]) { n.setAttribute('width', W); n.setAttribute('height', Math.ceil(y)); }
    out.setAttribute('viewBox', `0 0 ${W} ${Math.ceil(y)}`);
    return [out, W, Math.ceil(y)];
  }
  /** Drawings of the plot, top to bottom: {node | image, w, h}. */
  art() { return [...this.body.querySelectorAll('svg:not(.ch-over)')].map(n => ({ node: n, w: +n.getAttribute('width'), h: +n.getAttribute('height') })); }
}
function swatch(out, x, y, q) {
  if (q.ramp) return q.ramp.forEach((c, i) => s(out, 'rect', { x: x + i * 14 / q.ramp.length, y, width: 14 / q.ramp.length + .2, height: 10, fill: tok(c) }));
  if (q.shape === 'line') return s(out, 'rect', { x, y: y + 4, width: 14, height: 2, fill: tok(q.color) });
  if (MARK[q.shape]) return s(out, 'path', { d: MARK[q.shape](x + 7, y + 5, 4.5), fill: tok(q.color) });
  if (q.shape === 'hatch')
    return s(out, 'path', { d: `M${x + 1} ${y}h10v10h-10ZM${x + 1} ${y + 5}l5 -5M${x + 1} ${y + 10}l10 -10M${x + 6} ${y + 10}l5 -5`, fill: 'none', stroke: tok(q.color) });
  s(out, 'rect', { x: x + 1, y, width: 10, height: 10, rx: 2, fill: tok(q.color), 'fill-opacity': q.shape === 'pale' ? .55 : null, stroke: q.shape === 'frame' ? tok('--ink-3') : null });
}
const KEEP = ['fill', 'fill-opacity', 'stroke', 'stroke-width', 'stroke-opacity', 'stroke-dasharray', 'stroke-linecap', 'stroke-linejoin', 'opacity',
  'font-family', 'font-size', 'font-weight', 'font-variant-numeric', 'text-anchor', 'paint-order'];
/** Writes the computed look into a copy, because a saved file has no style sheet. */
function freeze(a, b) {
  const c = getComputedStyle(a);
  b.removeAttribute('class');
  b.removeAttribute('style');
  for (const k of KEEP) b.style.setProperty(k, c.getPropertyValue(k));
  for (let i = 0; i < a.children.length; i++) freeze(a.children[i], b.children[i]);
}
/** Marker outlines around x, y with radius r; the shape tells series apart without colour. */
const MARK = {
  circle: (x, y, r) => `M${r1(x - r)} ${r1(y)}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0Z`,
  square: (x, y, r) => `M${r1(x - r * .88)} ${r1(y - r * .88)}h${r1(r * 1.76)}v${r1(r * 1.76)}h${-r1(r * 1.76)}Z`,
  triangle: (x, y, r) => `M${r1(x)} ${r1(y - r * 1.15)}l${r1(r * 1.1)} ${r1(r * 1.95)}h${-r1(r * 2.2)}Z`,
  diamond: (x, y, r) => `M${r1(x)} ${r1(y - r * 1.25)}l${r1(r * 1.25)} ${r1(r * 1.25)}l${-r1(r * 1.25)} ${r1(r * 1.25)}l${-r1(r * 1.25)} ${-r1(r * 1.25)}Z`
};
const SHAPES = Object.keys(MARK);

/* ================================================================ charts with a time axis */
/** Time axis, bands, shared cursor and range selection.  A chart adds snap(x), rows(x) and next(x, direction). */
class TimeChart extends Chart {
  constructor(el, o, kind, hint) {
    super(el, o, kind, hint || 'Arrow keys read the values. Shift with arrows selects a range. Escape leaves.');
    this.range = o.range || null;
    this.over = s(null, 'svg', { class: 'ch-over', 'aria-hidden': 'true' });
    this.chip = h('button', 'ch-txt ch-chip', null, { type: 'button', hidden: true, title: 'Clear the selected range', onclick: () => this.pickRange(null) });
    this.tRead.before(this.chip);
    const b = this.body, px = e => e.clientX - this.over.getBoundingClientRect().left;
    b.addEventListener('pointermove', e => { if (!this.X) return; this.drag ? this.pull(px(e), e) : this.point(px(e), e); });
    b.addEventListener('pointerleave', () => { if (!this.drag) this.out(); });
    b.addEventListener('pointerdown', e => { if (!e.button && this.X) this.grab(px(e)); });
    b.addEventListener('pointerup', e => { if (this.drag) this.drop(px(e), e); });
    b.addEventListener('pointercancel', () => { this.drag = null; this.out(); });
    b.addEventListener('dblclick', () => { if (this.o.brush && this.range) this.pickRange(null); });
  }
  /** X scale and frame numbers for a plot from l to r px. */
  axis(x0, x1, l, r) {
    if (!isNum(x0)) x0 = 0;
    if (!isNum(x1) || x1 <= x0) x1 = x0 + 1;
    const k = (r - l) / (x1 - x0);
    this.dom = [x0, x1];
    this.X = x => l + (x - x0) * k;
    this.X.inv = p => clamp(x0 + (p - l) / k, x0, x1);
    this.L = l; this.R = r;
    this.clk = clockOf(this.o);
    [this.xStep, this.xTicks] = timeTicks(x0, x1, Math.max(2, Math.floor((r - l) / 64)), this.clk);
  }
  drawAxis(g, y) {
    s(g, 'path', { class: 'ch-base', d: `M${this.L} ${y + .5}H${this.R}` });
    let free = -1;
    this.tickBox = [];
    if (tw(this.clk.zone) < this.L - 10) s(g, 'text', { class: 'ch-tick', x: this.L - 8, y: y + 16, 'text-anchor': 'end' }, this.clk.zone);
    for (const t of this.xTicks) {
      const l = this.clk.tick(t, this.xStep), w = tw(l), x = clamp(this.X(t), this.L + w / 2, this.R + 8 - w / 2);
      s(g, 'path', { class: 'ch-base', d: `M${Math.round(this.X(t)) + .5} ${y}v4` });
      if (x - w / 2 < free) continue;
      free = x + w / 2 + 8;
      this.tickBox.push([x - w / 2, w]);
      s(g, 'text', { class: 'ch-tick', x: r1(x), y: y + 16, 'text-anchor': 'middle' }, l);
    }
  }
  /** Places the band labels in up to three rows; returns the height of the strip.  The tooltip names the other bands, too. */
  flags(l, r) {
    const ends = [];
    this.bands = (this.o.bands || []).filter(b => isNum(b.x0) && BAND[b.kind]).map(b => {
      const [fill, line, word] = BAND[b.kind], a = clamp(this.X(b.x0), l, r), z = clamp(this.X(b.x1 ?? this.dom[1]), l, r), f = font(11, '--f-ui');
      const t = cut(b.label && b.label !== word ? `${word} ${b.label}` : word, r - l - 10, f);
      return { ...b, fill, line, a, z, t, w: tw(t, f) + 9 };
    }).filter(b => b.z > b.a && b.x0 < this.dom[1]);
    if (this.o.bandLabels === false) return this.bands.length ? 4 : 0;
    for (const b of this.bands) {
      const x = Math.max(l, Math.min(b.a, r - b.w));
      let i = ends.findIndex(e => e <= x);
      if (i < 0 && ends.length < 3) i = ends.push(0) - 1;
      if (i >= 0) ends[i] = x + b.w + 6;
      Object.assign(b, { row: i, x });
    }
    for (const b of this.bands) if (b.row >= 0) b.row = ends.length - 1 - b.row;       // first row at the top
    return ends.length * 14 + (ends.length ? 4 : 0);
  }
  drawFlags(g, top) {
    for (const b of this.bands) {
      if (this.o.bandLabels !== false && b.row >= 0) {
        const y = top - 4 - b.row * 14;
        s(g, 'path', { d: `M${r1(b.x) + .5} ${y - 9}V${top}`, stroke: b.line, class: 'ch-flag' });
        s(g, 'text', { class: 'ch-band', x: r1(b.x) + 5, y: y - 1 }, b.t);
      }
      s(g, 'path', { d: `M${r1(b.a)} ${top}H${r1(b.z)}`, stroke: b.line, class: 'ch-edge' });
    }
  }
  drawBands(g, y0, y1) {
    for (const b of this.bands) s(g, 'rect', { x: r1(b.a), y: y0, width: r1(Math.max(1, b.z - b.a)), height: y1 - y0, fill: b.fill });
  }
  nowLine(g, y0, y1) {
    const x = this.o.now;
    g.replaceChildren();
    if (!isNum(x) || x < this.dom[0] || x > this.dom[1]) return;
    s(g, 'path', { class: 'ch-nowline', d: `M${r1(this.X(x))} ${y0}V${y1}` });
    s(g, 'text', { class: 'ch-band', x: r1(this.X(x)) + (this.X(x) > this.R - 34 ? -4 : 4), y: y0 + 10, 'text-anchor': this.X(x) > this.R - 34 ? 'end' : 'start' }, 'now');
  }
  /* ---------------- pointer */
  point(p, e) {
    if (p < this.L - 8 || p > this.R + 8) return this.out();
    const x = this.snap(this.X.inv(p));
    this.hov = { x, e };
    this.cursor();
    this.hint(x, e);
    this.share(x);
  }
  hint(x, e) {
    const inb = this.bands.filter(b => x >= b.x0 && x < (b.x1 ?? Infinity)).map(b => b.t);
    const rows = this.rows(x);
    tip.show(this, e.clientX, e.clientY, this.when(x), rows.slice(0, 14), [rows.length > 14 && `and ${rows.length - 14} more in the table`, inb.length && `in: ${inb.join(', ')}`]);
  }
  when(x) { return this.clk.full(x) + (this.clk.zone ? ` ${this.clk.zone}` : ''); }
  out() {
    tip.hide(this);
    if (!this.hov) return;
    this.hov = null;
    this.cursor();
    this.share(null);
  }
  follow(x) { this.fol = x; this.move(); }
  setCursor(x) { this.pin = x; this.move(); }
  move() { if (this.away) this.stale = true; else if (this.X && this.ok && !this.tabOn) this.cursor(); }
  /* ---------------- range selection */
  grab(p) {
    const r = this.range, near = v => Math.abs(this.X(v) - p) < 8, x = this.X.inv(p), out = p < this.L - 4 || p > this.R + 4;
    if (out && this.kind !== 'gantt') return;                  // the lane names of a gantt take clicks, too
    this.drag = { p, x, r, mode: !this.o.brush || out ? '' : r && near(r[0]) ? 'a' : r && near(r[1]) ? 'b' : r && x > r[0] && x < r[1] ? 'move' : 'new' };
  }
  pull(p, e) {
    const d = this.drag, x = this.X.inv(p), [a, b] = this.dom;
    if (!d.on) {
      if (!d.mode || Math.abs(p - d.p) < 4) return;
      d.on = true;
      this.body.setPointerCapture(e.pointerId);
      this.out();
    }
    if (d.mode === 'move') { const v = clamp(this.round(x - d.x + d.r[0]) - d.r[0], a - d.r[0], b - d.r[1]); this.range = d.r.map(q => q + v); }
    else { const o = d.mode === 'a' ? d.r[1] : d.mode === 'b' ? d.r[0] : this.round(d.x); this.range = [o, this.round(x)].sort((m, n) => m - n); }
    this.cursor();
  }
  /** Edges of a selection sit on the bins of the data, or on a round time of at most five pixels. */
  round(x) {
    const [a, b] = this.dom, q = Math.max(this.bin || 0, STEPS.findLast(v => v <= 5 * (b - a) / (this.R - this.L)) || 0);
    return q ? clamp(+(Math.round((x + this.clk.base) / q) * q - this.clk.base).toFixed(3), a, b) : x;
  }
  drop(p, e) {
    const d = this.drag;
    this.drag = null;
    if (d.on) return this.pickRange(this.range);
    if (this.o.brush && d.mode === 'new' && this.range) return this.pickRange(null);
    this.click(this.X.inv(p), e);
  }
  click(x) { this.o.onClick?.(this.snap(x)); }
  pickRange(r) {
    this.range = r && r[1] > r[0] ? r : null;
    this.cursor();
    this.o.onBrush?.(...this.range || [null, null]);
  }
  /* ---------------- keyboard */
  key(e) {
    const k = e.key, dir = k === 'ArrowRight' ? 1 : k === 'ArrowLeft' ? -1 : 0, at = this.hov?.x ?? this.pin ?? this.fol;
    if (k === 'Escape') { const had = this.hov || this.range; if (this.hov) this.out(); else if (this.o.brush && this.range) this.pickRange(null); return !!had; }
    if (k === 'Enter' && at != null) { this.o.onClick?.(at); return true; }
    if (!dir && k !== 'Home' && k !== 'End') return false;
    let x = k === 'Home' ? this.snap(this.dom[0]) : k === 'End' ? this.snap(this.dom[1]) : at == null ? this.snap(dir > 0 ? this.dom[0] : this.dom[1]) : at;
    if (dir && at != null) for (let i = e.ctrlKey ? 10 : 1; i--;) x = this.next(x, dir);
    if (e.shiftKey && this.o.brush) {
      const r = this.range, f = this.anchor != null && r ? this.anchor : at ?? x;
      this.anchor = f;
      this.range = [Math.min(f, x), Math.max(f, x)];
      clearTimeout(this.kt);
      this.kt = setTimeout(() => this.pickRange(this.range), 350);
    } else this.anchor = null;
    const b = this.over.getBoundingClientRect(), ev = { clientX: b.left + this.X(x), clientY: b.top + b.height / 2 };
    this.hov = { x, e: ev };
    this.cursor();
    this.hint(x, ev);
    this.share(x);
    this.say([this.when(x), ...this.rows(x).map(r => `${r.name} ${r.value}`)].join('. '));
    return true;
  }
  /** Cursor line, time on the axis, selection; y0 and y1 are the edges of the plot in the overlay. */
  cursor() {
    const g = this.over, [y0, y1] = this.edge, x = this.hov?.x ?? this.fol ?? this.pin;
    g.replaceChildren();
    if (this.range && this.o.brush) {
      const a = clamp(this.X(this.range[0]), this.L, this.R), b = clamp(this.X(this.range[1]), this.L, this.R);
      s(g, 'rect', { class: 'ch-sel', x: r1(a), y: y0, width: r1(Math.max(1, b - a)), height: y1 - y0 });
      for (const p of [a, b]) s(g, 'rect', { class: 'ch-grip', x: r1(p) - 2, y: (y0 + y1) / 2 - 9, width: 4, height: 18, rx: 2 });
    }
    put(this.chip, this.range && this.o.brush ? `${this.clk.short(this.range[0])} to ${this.clk.short(this.range[1])}  ×` : '');
    if (isNum(this.pin) && this.pin >= this.dom[0] && this.pin <= this.dom[1]) {
      const p = r1(this.X(this.pin));
      s(g, 'path', { class: 'ch-pin', d: `M${p} ${y0}V${y1}` });
      s(g, 'path', { class: 'ch-pinhead', d: `M${p - 4.5} ${y0 - 1}h9l-4.5 6Z` });
    }
    if (isNum(x) && x >= this.dom[0] && x <= this.dom[1]) {
      const p = r1(this.X(x)), t = this.clk.short(x), w = tw(t) + 10, l = clamp(p - w / 2, 0, this.w - w);
      if (x !== this.pin) s(g, 'path', { class: 'ch-cross', d: `M${p} ${y0}V${y1}` });
      this.marks(g, x);
      for (const [a, b] of this.tickBox) if (a < l + w + 3 && a + b > l - 3) s(g, 'rect', { class: 'ch-mask', x: r1(a) - 1, y: y1 + 5, width: r1(b) + 2, height: 15 });
      s(g, 'rect', { class: 'ch-pill', x: r1(l), y: y1 + 4, width: r1(w), height: 16, rx: 3 });
      s(g, 'text', { class: 'ch-pillt', x: r1(l + w / 2), y: y1 + 16, 'text-anchor': 'middle' }, t);
    }
    this.readout(isNum(x) ? x : null);
  }
  marks() { }
  readout() { }
}

/* ---------------- search in sorted times */
/** First index with xs[i] > x. */
function upper(xs, x) { let a = 0, b = xs.length; while (a < b) { const m = a + b >> 1; xs[m] > x ? b = m : a = m + 1; } return a; }
function nearest(xs, x) { const i = upper(xs, x); return i && (i === xs.length || x - xs[i - 1] <= xs[i] - x) ? i - 1 : i; }
const GRID = new WeakMap();
/** Times t0, t0 + dx, ... for a series without its own x. */
function grid(y, dx, t0) {
  const n = y.length, k = GRID.get(y);
  if (k && k.dx === dx && k.t0 === t0 && k.x.length === n) return k.x;
  const x = Float64Array.from({ length: n }, (_, i) => t0 + i * dx);
  GRID.set(y, { dx, t0, x });
  return x;
}
/** Indices to draw, -1 breaks the line.  Above three points per pixel column only its first, lowest, highest and last remain. */
function thin(xs, ys, i0, i1, X, px, gap) {
  const out = [], dense = i1 - i0 > 3 * px;
  let a = -1, lo = 0, hi = 0, z = 0, col = 0, was = NaN;
  const flush = () => {
    if (a < 0) return;
    const p = Math.min(lo, hi), q = Math.max(lo, hi);          // a <= p <= q <= z
    out.push(a);
    if (p !== a) out.push(p);
    if (q !== p) out.push(q);
    if (z !== q) out.push(z);
    a = -1;
  };
  for (let i = i0; i < i1; i++) {
    const v = ys[i];
    if (!isNum(v)) { flush(); out.push(-1); continue; }
    if (gap && xs[i] - was > gap) { flush(); out.push(-1); }
    was = xs[i];
    if (!dense) { out.push(i); continue; }
    const c = Math.floor(X(xs[i]));
    if (a >= 0 && c === col) { if (v < ys[lo]) lo = i; if (v > ys[hi]) hi = i; z = i; } else { flush(); a = lo = hi = z = i; col = c; }
  }
  flush();
  return out;
}
/** Path of a line, of a step line, or of the area down to `base`.  A step lasts `tail` seconds after its last point. */
function trace(idx, xs, ys, X, Y, step, tail, base) {
  let d = '', last = -1;
  const end = () => { if (last >= 0) d += (step && tail ? `H${r1(X(xs[last] + tail))}` : '') + (base == null ? '' : `V${base}Z`); last = -1; };
  for (const i of idx) {
    if (i < 0) { end(); continue; }
    const x = r1(X(xs[i])), y = r1(Y(ys[i]));
    d += last < 0 ? base == null ? `M${x} ${y}h.01` : `M${x} ${base}V${y}` : step ? `H${x}V${y}` : `L${x} ${y}`;       // h.01 shows a single point
    last = i;
  }
  end();
  return d;
}
/** Outline of a min/max band; one polygon per run without gaps, one point per pixel column. */
function ribbon(q, i0, i1, X, Y) {
  let d = '', up = [], dn = [], col = NaN, lo, hi, x;
  const add = () => { if (col === col) { up.push(`${x} ${r1(Y(hi))}`); dn.push(`${x} ${r1(Y(lo))}`); } col = NaN; };
  const end = () => { add(); if (up.length) d += `M${up.join('L')}L${dn.reverse().join('L')}Z`; up = []; dn = []; };
  for (let i = i0; i < i1; i++) {
    const a = q.lo[i], b = q.hi[i];
    if (!isNum(a) || !isNum(b)) { end(); continue; }
    const p = r1(X(q.x[i]));
    if (q.step) {
      const e = r1(X(i + 1 < q.x.length ? q.x[i + 1] : q.x[i] + q.tail));
      up.push(`${p} ${r1(Y(b))}`, `${e} ${r1(Y(b))}`); dn.push(`${p} ${r1(Y(a))}`, `${e} ${r1(Y(a))}`);
    } else if (Math.floor(p) === col) { lo = Math.min(lo, a); hi = Math.max(hi, b); }
    else { add(); col = Math.floor(p); x = p; lo = a; hi = b; }
  }
  end();
  return d;
}

/* ================================================================ timeSeries */
class TimeSeries extends TimeChart {
  constructor(el, o) {
    super(el, o, 'time');
    this.svg = s(null, 'svg', { 'aria-hidden': 'true' });
    this.clip = s(s(s(this.svg, 'defs'), 'clipPath', { id: `ch-clip-${++uid}` }), 'rect');
    this.gBack = s(this.svg, 'g');
    this.gLine = s(this.svg, 'g', { 'clip-path': `url(#ch-clip-${uid})` });
    this.gTop = s(this.svg, 'g');
    this.gNow = s(this.svg, 'g');
    this.gEnd = s(this.svg, 'g');
    this.body.append(this.svg, this.over);
    this.path = new Map();
  }
  read() {
    const o = this.o;
    this.all = (o.series || []).map((q, i) => {
      const y = q.y || q.hi || [], dx = q.dx ?? o.dx, kind = q.kind || 'line';
      return { ...q, key: q.id ?? q.name ?? i, name: q.name ?? `series ${i + 1}`, kind: kind === 'step' ? 'line' : kind, step: q.step ?? kind === 'step', color: q.color || slot(i),
        x: q.x || o.x || grid(y, dx || 1, q.t0 ?? o.t0 ?? 0), tail: dx || 0 };
    });
    const seen = new Set();
    this.all.forEach((q, i) => { if (seen.has(q.key)) q.key += `#${i}`; seen.add(q.key); q.n = Math.min(q.x.length, (q.y || q.hi || []).length); });
    return this.all.some(q => q.n && (q.y || q.hi).some(isNum));
  }
  keys() { return this.all.map(q => ({ key: q.key, name: q.name, color: q.color, shape: q.kind === 'line' ? 'line' : q.kind === 'band' ? 'band' : 'area' })); }
  paint() {
    const o = this.o, W = this.w, H = o.height || (W < 480 ? 190 : 220), vis = this.vis = this.all.filter(q => this.shown(q.key));
    let x0 = Infinity, x1 = -Infinity, lo = Infinity, hi = -Infinity, pos = Infinity, int = !o.fmt, area = false;
    for (const q of this.all) if (q.x.length) { x0 = Math.min(x0, q.x[0]); x1 = Math.max(x1, q.x[q.x.length - 1] + (q.step ? q.tail : 0)); }
    x0 = o.x0 ?? x0; x1 = o.x1 ?? x1;
    this.bin = Math.max(0, ...vis.map(q => q.step ? q.tail : 0));
    for (const q of vis) {
      q.cut = [Math.max(0, upper(q.x, x0) - 2), Math.min(q.n, upper(q.x, x1) + 1)];
      for (const a of q.kind === 'band' ? [q.lo, q.hi, q.y] : [q.y]) for (let i = q.cut[0]; a && i < q.cut[1]; i++) {
        const v = a[i];
        if (!isNum(v)) continue;
        if (v < lo) lo = v;
        if (v > hi) hi = v;
        if (v > 0 && v < pos) pos = v;
        if (int && v % 1) int = false;
      }
      area ||= q.kind === 'area';
    }
    for (const r of o.refs || []) if (isNum(r.y)) { lo = Math.min(lo, r.y); hi = Math.max(hi, r.y); if (r.y > 0) pos = Math.min(pos, r.y); }
    // the strip of band labels needs the x scale, which needs the width of the y labels, which do not depend on the strip
    const opt = { log: o.log, lo: o.y0, hi: o.y1, zero: o.zero ?? (area && !o.log ? true : undefined) }, yl = scale(lo, hi, pos, int, opt, H - 22, 12, 40);
    const ft = o.fmt ? v => o.fmt(v) : axisFmt(yl.t), ends = this.ends(vis, yl, W, x0, x1);
    const [l, r] = this.room(Math.max(34, Math.ceil(Math.max(...yl.t.map(v => tw(ft(v))))) + 12), ends.room);
    this.axis(x0, x1, l, W - r);
    const top = Math.max(8, this.flags(l, W - r)), bot = H - 22, Y = this.Y = scale(lo, hi, pos, int, opt, bot, top, 40);
    this.edge = [top, bot];
    for (const n of [this.svg, this.over]) { n.setAttribute('width', W); n.setAttribute('height', H); }
    const sig = JSON.stringify([W, H, l, r, top, this.dom, Y.t, o.bands, o.refs, o.clock, o.start_epoch, o.bandLabels]);
    if (sig !== this.sig) {
      this.sig = sig;
      this.gBack.replaceChildren();
      this.gTop.replaceChildren();
      this.drawBands(this.gBack, top, bot);
      s(this.gBack, 'path', { class: 'ch-grid', d: Y.t.map(v => `M${l} ${Math.round(Y.f(v)) + .5}H${W - r}`).join('') });
      s(this.gBack, 'path', { class: 'ch-vgrid', d: this.xTicks.map(t => `M${Math.round(this.X(t)) + .5} ${top}V${bot}`).join('') });
      for (const v of Y.t) s(this.gBack, 'text', { class: 'ch-tick', x: l - 8, y: r1(Y.f(v) + 4), 'text-anchor': 'end' }, ft(v));
      this.drawAxis(this.gBack, bot);
      this.drawFlags(this.gTop, top);
      for (const q of o.refs || []) if (isNum(q.y)) {
        const y = r1(Y.f(q.y));
        s(this.gTop, 'path', { class: 'ch-ref', d: `M${l} ${y}H${W - r}`, stroke: q.color });
        if (q.label) s(this.gTop, 'text', { class: 'ch-band', x: W - r - 4, y: y - 5 < top + 8 ? y + 13 : y - 5, 'text-anchor': 'end' }, /\d/.test(q.label) ? q.label : `${q.label} ${o.fmt ? o.fmt(q.y) : num(q.y)}${o.unit && !/\s/.test(o.unit) ? ' ' + o.unit : ''}`);
      }
    }
    const px = W - l - r, live = new Set(), zero = r1(Y.f(o.log ? 0 : clamp(0, Y.t[0], Y.t[Y.t.length - 1])));
    for (const q of vis) {
      live.add(q.key);
      let p = this.path.get(q.key);
      if (!p) this.path.set(q.key, p = { fill: s(null, 'path', { class: 'ch-area' }), line: s(null, 'path', { class: 'ch-line' }) });
      const [i0, i1] = q.cut, idx = q.y ? thin(q.x, q.y, i0, i1, this.X, px, o.gap) : [];
      p.line.setAttribute('d', trace(idx, q.x, q.y || [], this.X, Y.f, q.step, q.tail));
      p.fill.setAttribute('d', q.kind === 'band' ? ribbon(q, i0, i1, this.X, Y.f) : q.kind === 'area' ? trace(idx, q.x, q.y, this.X, Y.f, q.step, q.tail, zero) : '');
      if (q.dots) p.line.setAttribute('d', p.line.getAttribute('d') + idx.filter(i => i >= 0).map(i => MARK.circle(this.X(q.x[i]), Y.f(q.y[i]), 2.5)).join(''));
      p.line.style.stroke = p.fill.style.fill = ink(q.color);
      p.line.style.strokeDasharray = q.dash ? '6 4' : '';
      p.fill.classList.toggle('band', q.kind === 'band');
    }
    for (const k of this.path.keys()) if (!live.has(k)) this.path.delete(k);
    for (const [k, v] of [['x', l - 2], ['y', top - 2], ['width', px + 5], ['height', bot - top + 3]]) this.clip.setAttribute(k, v);
    this.gLine.replaceChildren(...vis.map(q => this.path.get(q.key).fill), ...vis.map(q => this.path.get(q.key).line));
    this.nowLine(this.gNow, top, bot);
    this.gEnd.replaceChildren();
    for (const e of ends.list) {
      const x = r1(this.X(e.x)), y = r1(Y.f(e.v));
      if (x < l || x > W - r + 1) continue;
      s(this.gEnd, 'circle', { class: 'ch-dot', cx: x, cy: y, r: 4, fill: e.color });
      if (e.t && x + 10 + tw(e.t, font(11, '--f-ui')) <= W) s(this.gEnd, 'text', { class: 'ch-band', x: x + 9, y: y + 4 }, e.t);
    }
    this.cursor();
    if (this.hov && tip.owner === this && !tip.el.hidden) this.hint(this.hov.x, this.hov.e);
  }
  /** Names at the line ends for two to four lines that end apart from each other; the legend serves the rest. */
  ends(vis, Y, W, x0, x1) {
    const o = this.o, list = [], f = font(11, '--f-ui'), many = vis.length < 2 || vis.length > 4 || W < 520 || o.endLabels === false;
    for (const q of vis) {
      if (!q.y || q.kind === 'band') continue;
      let i = Math.min(q.n, q.cut[1]) - 1;
      while (i >= 0 && !isNum(q.y[i])) i--;
      if (i >= 0) list.push({ x: q.x[i] + (q.step ? q.tail : 0), v: q.y[i], y: Y.f(q.y[i]), color: q.color, t: many ? '' : cut(q.name, 110, f) });
    }
    const seen = [];
    for (const e of list) if (seen.some(y => Math.abs(y - e.y) < 13)) e.t = ''; else if (e.t) seen.push(e.y);
    // a line that ends well before the right edge (a running simulation) has room for its name inside the plot
    const out = list.filter(e => e.t && (x1 - e.x) / (x1 - x0 || 1) * W < tw(e.t, f) + 16);
    return { list: o.endLabels === false ? [] : list, room: Math.max(12, ...out.map(e => Math.ceil(tw(e.t, f)) + 14)) };
  }
  /** Index of the value that counts at x: the running step, or the nearest point if it is near. */
  at(q, x) {
    if (!q.x.length) return -1;
    if (q.step) { const i = upper(q.x, x + 1e-6) - 1; return i >= 0 && q.tail && x > q.x[i] + q.tail + 1e-6 ? -1 : i; }
    const i = nearest(q.x, x), d = Math.abs(q.x[i] - x), near = Math.abs(q.x[i] - (q.x[i - 1] ?? q.x[i + 1] ?? q.x[i]));
    return d <= 1.5 * near || Math.abs(this.X(q.x[i]) - this.X(x)) < 6 ? i : -1;
  }
  snap(x) {
    let best = x, d = Infinity;
    for (const q of this.vis) if (q.x.length) { const i = q.step ? Math.max(0, upper(q.x, x) - 1) : nearest(q.x, x), e = Math.abs(q.x[i] - x); if (e < d) { d = e; best = q.x[i]; } }
    return best;
  }
  next(x, dir) {
    let best = dir * Infinity;
    for (const q of this.vis) { const i = dir > 0 ? upper(q.x, x + 1e-6) : upper(q.x, x - 1e-6) - 1, v = q.x[i]; if (isNum(v) && v * dir < best * dir) best = v; }
    return isNum(best) ? clamp(best, ...this.dom) : x;
  }
  text(q, i, unit = true) {
    const f = v => unit ? this.valu(v) : this.val(v);
    return i < 0 ? '–' : q.kind !== 'band' ? f(q.y[i]) : isNum(q.lo[i]) && isNum(q.hi[i]) ? `${this.val(q.lo[i])} to ${f(q.hi[i])}` : '–';
  }
  rows(x) { return this.vis.map(q => ({ color: q.color, shape: 'line', name: q.name, value: this.text(q, this.at(q, x)) })); }
  when(x) {
    const q = this.vis.find(v => v.step && v.tail), t = super.when(x);
    return q ? `${this.clk.full(x)} to ${this.clk.short(x + q.tail)} ${this.clk.zone}` : t;
  }
  marks(g, x) {
    const [y0, y1] = this.edge, b = this.vis.find(q => q.step && q.tail), k = b ? this.at(b, x) : -1;
    if (k >= 0) s(g, 'rect', { class: 'ch-lane', x: r1(this.X(b.x[k])), y: y0, width: r1(Math.max(1, Math.min(this.X(b.x[k] + b.tail), this.R) - this.X(b.x[k]))), height: y1 - y0 });
    for (const q of this.vis) {
      const i = this.at(q, x), p = i < 0 ? 0 : this.X(q.x[i] + (q.step ? q.tail / 2 : 0));
      if (i < 0 || p < this.L - 1) continue;
      for (const a of q.kind === 'band' ? [q.lo, q.hi] : [q.y])
        if (a && isNum(a[i])) s(g, 'circle', { class: 'ch-dot', cx: r1(p), cy: r1(this.Y.f(a[i])), r: 4, fill: q.color });
    }
  }
  /** Values at the cursor in the legend, or the newest ones; a chart with one line shows it in the title row. */
  readout(x) {
    const last = q => { const a = q.kind === 'band' ? q.hi : q.y; let i = q.n - 1; while (i >= 0 && !isNum(a?.[i])) i--; return i; };
    const many = this.all.length > 1, t = q => x == null ? this.o.last === false ? '' : this.text(q, last(q), !many) : this.text(q, this.at(q, x), !many);
    if (many) { put(this.tRead, ''); for (const q of this.all) { const n = this.legVal?.get(q.key), v = this.shown(q.key) ? t(q) : ''; if (n && n.textContent !== v) n.textContent = v; } }
    else put(this.tRead, t(this.all[0]));
  }
  legend() { super.legend(); if (this.ok && this.X) this.readout(this.hov?.x ?? this.fol ?? this.pin ?? null); }
  data() {
    // one row per time; series with other times than the first are looked up
    const q = this.all, x = q[0].x, same = q.every(v => v.x === x || (v.x.length === x.length && v.x.every((t, i) => t === x[i])));
    const xs = same ? x : [...new Set(q.flatMap(v => [...v.x]))].sort((a, b) => a - b), pos = same ? null : q.map(v => new Map(Array.from(v.x, (t, i) => [t, i])));
    const u = t => withUnit(t, this.o.unit), head = v => v.kind === 'band' ? [u(`${v.name} low`), u(`${v.name} high`)] : [u(v.name)];
    const cells = (v, j) => v.kind === 'band' ? [v.lo[j] ?? null, v.hi[j] ?? null] : [v.y[j] ?? null];
    return {
      head: ['time' + (this.clk.zone ? `, ${this.clk.zone}` : ''), 'seconds from start', ...q.flatMap(head)], n: xs.length,
      row: i => [this.clk.full(xs[i]), xs[i], ...q.flatMap((v, k) => cells(v, same ? i : pos[k].get(xs[i])))]
    };
  }
}

/* ================================================================ gantt */
class Gantt extends TimeChart {
  constructor(el, o) {
    super(el, o, 'gantt', 'Up and down change the lane, left and right the interval. Enter opens it. Escape leaves.');
    this.top = s(null, 'svg', { 'aria-hidden': 'true' });
    this.scr = h('div', 'ch-scroll');
    this.svg = s(this.scr, 'svg', { 'aria-hidden': 'true' });
    this.bot = s(null, 'svg', { 'aria-hidden': 'true' });
    this.body.append(this.top, this.scr, this.bot, this.over);
    this.scr.addEventListener('scroll', () => { if (this.ok) this.cursor(); }, { passive: true });
  }
  read() {
    const kinds = new Map((this.o.kinds || []).map((k, i) => [k.id, { ...k, key: k.id, name: k.name ?? String(k.id), color: k.color || slot(i) }]));
    this.n = 0;
    this.lanes = (this.o.lanes || []).map((L, i) => {
      const items = (L.items || []).filter(t => isNum(t.t0)).map(t => ({ src: t, t0: t.t0, t1: isNum(t.t1) ? t.t1 : null, kind: t.kind, label: t.label, tip: t.tip }));
      for (const t of items) if (!kinds.has(t.kind)) kinds.set(t.kind, { key: t.kind, name: String(t.kind ?? 'interval'), color: slot(kinds.size) });
      this.n += items.length;
      return { src: L, id: L.id ?? i, label: String(L.label ?? L.id ?? i), items };
    });
    this.kinds = kinds;
    [...kinds.values()].forEach((k, i) => { k.z = i; });
    if (this.sel) {                    // the frame follows its lane and interval through live updates
      const { L, t } = this.sel, M = this.lanes.find(q => q.id === L.id);
      this.sel = M ? { L: M, t: t && M.items.find(q => q.t0 === t.t0 && q.kind === t.kind && q.label === t.label) } : null;
    }
    return this.lanes.length > 0;
  }
  keys() { return [...this.kinds.values()].map(k => ({ key: k.key, name: k.name, color: k.color, shape: 'box' })); }
  end(t) { return t.t1 == null || t.t1 < t.t0 ? this.dom[1] : t.t1; }
  paint() {
    const o = this.o, W = this.w, n = this.lanes.length, lh = o.laneH || (n <= 8 ? 26 : n <= 30 ? 20 : 15), pack = o.pack ?? this.n <= 400, f = font(12, '--f-ui');
    let x0 = o.x0 ?? Infinity, x1 = o.x1 ?? -Infinity, y = 0;
    if (o.x0 == null || o.x1 == null) for (const L of this.lanes) for (const t of L.items) {
      if (o.x0 == null) x0 = Math.min(x0, t.t0);
      if (o.x1 == null) x1 = Math.max(x1, t.t1 ?? t.t0, o.now ?? -Infinity);
    }
    if (x0 === Infinity) x0 = 0;
    this.dom = [x0, x1];
    for (const L of this.lanes) {
      const ends = [], show = L.show = L.items.filter(t => this.shown(t.kind)).sort((a, b) => a.t0 - b.t0);
      for (const t of show) {
        let r = 0;
        if (pack) { r = ends.findIndex(e => e <= t.t0 + 1e-9); if (r < 0) r = ends.push(0) - 1; ends[r] = this.end(t); }
        t.r = r;
      }
      L.y = y; L.rows = Math.max(1, ends.length); L.step = L.rows > 1 ? Math.max(9, lh - 8) : lh; L.h = L.rows > 1 ? L.rows * L.step + 8 : lh; y += L.h;
    }
    const total = y, view = whole(total, o.maxHeight || 420, lh), lw = Math.min(Math.max(48, ...this.lanes.map(L => tw(L.label, f))) + 12, W * .32);
    this.svg.setAttribute('height', total);
    this.scr.style.height = view + 'px';
    const bar = Math.max(0, W - this.scr.clientWidth), [l, r] = this.room(Math.ceil(lw), 10 + bar);
    this.axis(x0, x1, l, W - r);
    const top = Math.max(6, this.flags(l, W - r));
    for (const [g, w, ht] of [[this.top, W, top], [this.svg, W - bar, total], [this.bot, W, 22], [this.over, W, top + view + 22]]) {
      g.setAttribute('width', w);
      g.setAttribute('height', ht);
      g.replaceChildren();
    }
    this.edge = [top, top + view]; this.view = view;
    this.drawFlags(this.top, top);
    this.drawBands(this.svg, 0, total);
    s(this.svg, 'path', { class: 'ch-vgrid', d: this.xTicks.map(t => `M${Math.round(this.X(t)) + .5} 0V${total}`).join('') });
    s(this.svg, 'path', { class: 'ch-grid', d: this.lanes.map(L => `M0 ${L.y + L.h - .5}H${W - r}`).join('') });
    const d = new Map([...this.kinds.keys()].map(k => [k, ''])), flat = (u, ht) => `M${r1(u.a)} ${r1(u.y)}H${r1(u.b)}v${ht}H${r1(u.a)}Z`;
    for (const L of this.lanes) {
      s(this.svg, 'text', { class: 'ch-lab', x: 0, y: L.y + L.h / 2 + 4 }, cut(L.label, l - 8, f));
      const ht = Math.min(20, L.step - (lh > 18 ? 8 : 5)), run = new Map();
      for (const t of L.show) {
        const a = this.X(Math.max(t.t0, x0)), b = this.X(Math.min(this.end(t), x1)), w = Math.max(2, b - a - (b - a > 5 ? 2 : 0));
        const yy = L.y + (L.rows > 1 ? 4 : 0) + t.r * L.step + (L.step - ht) / 2;
        t.b = 0;                         // 0 = outside the shown range
        if (this.end(t) < x0 || t.t0 > x1) continue;
        Object.assign(t, { a, b: a + w, y: yy, h: ht });
        if (this.n <= 2000) { d.set(t.kind, d.get(t.kind) + box(a, yy, w, ht, 2)); continue; }
        // thousands of short alarms: those that touch on the screen become one rectangle
        const u = run.get(t.kind);
        if (u && u.y === yy && a <= u.b + .5) { u.b = Math.max(u.b, a + w); continue; }
        if (u) d.set(t.kind, d.get(t.kind) + flat(u, ht));
        run.set(t.kind, { a, b: a + w, y: yy });
      }
      for (const [k, u] of run) d.set(k, d.get(k) + flat(u, ht));
    }
    for (const [k, p] of d) if (p) s(this.svg, 'path', { d: p, fill: this.kinds.get(k).color });
    if (this.n <= 400) for (const L of this.lanes) for (const t of L.show) {
      if (t.label && t.b && t.h > 11 && tw(t.label) + 12 < t.b - t.a)
        s(this.svg, 'text', { class: 'ch-in', x: r1(t.a + 6), y: r1(t.y + t.h / 2 + 4), fill: onFill(this.kinds.get(t.kind).color) }, t.label);
    }
    this.nowLine(s(this.svg, 'g'), 0, total);
    this.drawAxis(this.bot, 0);
    this.cursor();
  }
  /* ---------------- which intervals are at a place */
  lane(y) { let a = 0, b = this.lanes.length - 1; while (a < b) { const m = a + b + 1 >> 1; this.lanes[m].y <= y ? a = m : b = m - 1; } return this.lanes[a]; }
  hit(L, p, y) {
    const all = L.show.filter(t => t.b && p >= t.a - 4 && p <= t.b + 4 && (L.rows < 2 || (y >= t.y - 3 && y <= t.y + t.h + 3)));
    return all.sort((a, b) => this.kinds.get(b.kind).z - this.kinds.get(a.kind).z || (a.b - a.a) - (b.b - b.a));
  }
  snap(x) { return x; }
  next(x) { return x; }
  point(p, e) {
    const r = this.svg.getBoundingClientRect(), y = e.clientY - r.top, v = e.clientY - this.scr.getBoundingClientRect().top;
    if (p < 0 || p > this.R + 8 || v < 0 || v > this.view || y > this.lanes[this.lanes.length - 1].y + this.lanes[this.lanes.length - 1].h) return this.out();
    const L = this.lane(y), x = this.X.inv(p), hits = p < this.L ? [] : this.hit(L, p, y);
    this.hov = { x: p < this.L ? null : x, e };
    this.sel = { L, t: hits[0] };
    this.body.classList.toggle('link', !!(hits[0] ? this.o.onClick || this.o.onPick : this.o.onPick));
    this.cursor();
    this.describe(L, hits, p < this.L ? null : x, e);
    this.share(p < this.L ? null : x);
  }
  describe(L, hits, x, e) {
    const span = t => `${this.clk.short(t.t0)} to ${t.t1 == null || t.t1 < t.t0 ? 'the end, still open' : `${this.clk.short(t.t1)} (${dur(t.t1 - t.t0)})`}`;
    const rows = hits.slice(0, 8).map(t => ({ color: this.kinds.get(t.kind).color, shape: 'box', value: t.label || this.kinds.get(t.kind).name, name: span(t) }));
    tip.show(this, e.clientX, e.clientY, L.label, rows, [hits.length > 8 && `and ${hits.length - 8} more`, hits[0]?.tip, !hits.length && x != null && `${this.when(x)}: no interval`]);
    return [L.label, ...rows.map(r => `${r.value} ${r.name}`)].join('. ');
  }
  out() { this.sel = null; super.out(); if (this.ok && this.X) this.cursor(); }
  click(x) {
    if (this.sel?.t && this.o.onClick) this.o.onClick(this.sel.t.src, this.sel.L.src); else if (this.sel) this.o.onPick?.(this.hov ? this.hov.x : x ?? null, this.sel.L.src);
  }
  key(e) {
    const k = e.key;
    if (k === 'Escape') { const had = this.sel || this.range; if (this.sel) this.out(); else if (this.range && this.o.brush) this.pickRange(null); return !!had; }
    if (k === 'Enter' && this.sel) { this.click(); return true; }
    if (!/^(Arrow|Home|End)/.test(k)) return false;
    let i = this.sel ? this.lanes.indexOf(this.sel.L) : 0, t = this.sel?.t;
    if (k === 'ArrowUp' || k === 'ArrowDown') {
      if (this.sel) i = clamp(i + (k === 'ArrowDown' ? 1 : -1), 0, this.lanes.length - 1);
      const c = t ? (t.t0 + this.end(t)) / 2 : this.dom[0];
      t = this.lanes[i].show.reduce((b, q) => !b || Math.abs(q.t0 - c) < Math.abs(b.t0 - c) ? q : b, null);
    } else { const q = this.lanes[i].show, j = q.indexOf(t); t = q[k === 'Home' ? 0 : k === 'End' ? q.length - 1 : j < 0 ? 0 : clamp(j + (k === 'ArrowRight' ? 1 : -1), 0, q.length - 1)]; }
    const L = this.lanes[i];
    if (L.y < this.scr.scrollTop) this.scr.scrollTop = L.y; else if (L.y + L.h > this.scr.scrollTop + this.view) this.scr.scrollTop = L.y + L.h - this.view;
    const b = this.svg.getBoundingClientRect(), ev = { clientX: b.left + (t ? t.b : this.L), clientY: b.top + L.y + L.h / 2 };
    const x = t ? (Math.max(t.t0, this.dom[0]) + Math.min(this.end(t), this.dom[1])) / 2 : null;
    this.sel = { L, t };
    this.hov = { x, e: ev };
    this.cursor();
    this.say(this.describe(L, t ? [t] : [], x, ev));
    this.share(x);
    return true;
  }
  /** The lane and the interval under the pointer get a frame. */
  cursor() {
    super.cursor();
    if (!this.sel) return;
    const { L, t } = this.sel, [y0, y1] = this.edge, up = y0 - this.scr.scrollTop, a = Math.max(L.y + up, y0), b = Math.min(L.y + L.h + up, y1);
    if (b > a) s(this.over, 'rect', { class: 'ch-lane', x: 0, y: r1(a), width: this.R, height: r1(b - a) });
    if (t?.b && t.y + up >= y0 - 2 && t.y + t.h + up <= y1 + 2)
      s(this.over, 'rect', { class: 'ch-focus', x: r1(t.a) - 2, y: r1(t.y + up) - 2, width: r1(t.b - t.a) + 4, height: t.h + 4, rx: 3 });
  }
  rows() { return []; }
  data() {
    const all = this.lanes.flatMap(L => L.items.map(t => [L, t]));
    const row = i => {
      const [L, t] = all[i], open = t.t1 == null || t.t1 < t.t0, name = this.kinds.get(t.kind).name;
      return [L.label, name, t.label || '', this.clk.full(t.t0), open ? 'still open' : this.clk.full(t.t1), t.t0, open ? null : t.t1, open ? null : +(t.t1 - t.t0).toFixed(3)];
    };
    return { head: ['lane', 'kind', 'label', 'from', 'to', 'from, s', 'to, s', 'duration, s'], n: all.length, row };
  }
}
/** White or near-black text on a filled mark by its luminance; small numbers in heatmap cells turn dark earlier. */
function onFill(c, limit = .4) {
  const [r, g, b] = rgb(c).map(v => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; });
  return .2126 * r + .7152 * g + .0722 * b > limit ? '#0b0f14' : '#ffffff';
}

/* ================================================================ bars */
class Bars extends Chart {
  constructor(el, o) {
    super(el, o, 'bars', 'Arrow keys move along the bars. Enter opens one. Escape leaves.');
    this.scr = h('div', 'ch-scroll');
    this.svg = s(this.scr, 'svg', { 'aria-hidden': 'true' });
    this.bot = s(null, 'svg', { 'aria-hidden': 'true' });
    this.body.append(this.scr, this.bot);
    this.body.addEventListener('pointermove', e => { const i = this.spot(e); if (i == null) return this.out(); if (i !== this.cur) this.mark(i); this.hint(i, e); });
    this.body.addEventListener('pointerleave', () => this.out());
    this.body.addEventListener('click', e => { const i = this.spot(e); if (i != null && this.o.onClick) this.o.onClick(this.it[i].src); });
  }
  read() {
    this.all = (this.o.items || []).map((q, i) => ({ src: q, id: q.id ?? q.label ?? i, label: String(q.label ?? q.id ?? i), v: q.value, w: q.value2, color: q.color, tip: q.tip }));
    this.two = this.all.some(q => isNum(q.w));
    const a = !this.two || this.shown('v'), b = this.two && this.shown('w');
    this.it = a === b || !this.two ? this.all : this.all.map(q => a ? { ...q, w: null } : { ...q, v: q.w, w: null, color: this.col(1) });
    return this.all.some(q => isNum(q.v));
  }
  col(i) { return (this.o.colors || [])[i] || ['--s1', '--s2'][i]; }
  names() { return this.o.names || ['value', 'part']; }
  keys() { return this.two ? [0, 1].map(i => ({ key: 'vw'[i], name: this.names()[i], color: this.col(i), shape: i || !this.shown('w') ? 'box' : 'pale' })) : []; }
  paint() {
    const o = this.o, v = this.it.flatMap(q => [q.v, q.w]).filter(isNum), lo = Math.min(0, ...v), hi = o.max ?? Math.max(0, ...v);
    const pos = Math.min(...v.filter(x => x > 0)), int = v.every(x => x % 1 === 0);
    this.vert = o.dir === 'v';
    this.scr.style.overflow = this.vert ? 'auto hidden' : 'hidden auto';          // one direction only: sizes are rounded
    this.svg.replaceChildren();
    this.bot.replaceChildren();
    this.geo = [];
    const sc = (p0, p1, per) => scale(lo, hi, pos, int, { log: o.log, lo: o.min ?? (lo === 0 ? 0 : undefined), hi: o.max, zero: true }, p0, p1, per);
    this.vert ? this.columns(sc) : this.lines(sc);
    this.mark(this.cur ?? null);
  }
  label(q) { return isNum(q.v) ? (isNum(q.w) ? `${this.val(q.w)} of ` : '') + this.val(q.v) : '–'; }
  /** One bar from the base line z, th px thick at `at`, and the second value inside it.  S is the scale, row the place that reacts.
   *  A value other than zero is at least 1 px long (2 px inside), round at its end and square at the base line. */
  bar(q, S, z, at, th, row) {
    const g = s(this.svg, 'g', { class: 'ch-b' }), [x, y, w, ht] = row, up = this.vert ? -1 : 1;
    const part = (v, min, t, color, cls) => {
      const e = S(v), to = Math.abs(e - z) < min && v ? z + min * up * Math.sign(v) : e, len = Math.abs(to - z), m = Math.min(z, to), end = to > z, r = Math.min(4, t / 2, len), p = at + (th - t) / 2;
      if (len < .5) return;
      const d = this.vert ? box(p, m, t, len, end ? 0 : r, end ? 0 : r, end ? r : 0, end ? r : 0) : box(m, p, len, t, end ? 0 : r, end ? r : 0, end ? r : 0, end ? 0 : r);
      s(g, 'path', { class: cls, fill: color, d });
    };
    s(g, 'rect', { class: 'ch-row', x: r1(x), y: r1(y), width: r1(w), height: ht });
    if (isNum(q.v)) part(q.v, 1, th, q.color || this.col(0), isNum(q.w) ? 'pale' : null);
    if (isNum(q.w)) part(q.w, 2, Math.max(3, Math.round(th * .5)), this.col(1));
    return g;
  }
  lines(sc) {
    const o = this.o, W = this.w, n = this.it.length, f = font(12, '--f-ui'), rh = o.rowH || (n > 24 ? 20 : 24), th = Math.min(rh - 8, 16), total = n * rh;
    this.svg.setAttribute('height', total);
    this.scr.style.height = whole(total, o.maxHeight || 460, rh) + 'px';
    const bar = Math.max(0, W - this.scr.clientWidth), widest = (t, f) => Math.ceil(Math.max(...this.it.map(q => tw(t(q), f))));
    const lw = Math.min(widest(q => q.label, f) + 12, Math.ceil(W * .42)), vw = widest(q => this.label(q), font(12)) + 10, R = W - bar - vw;
    const neg = this.it.some(q => q.v < 0), S = sc(lw + (neg ? vw : 0), Math.max(R, lw + 40), 80), z = S.f(0), axis = o.refs || o.axis;
    this.svg.setAttribute('width', W - bar);
    this.bot.setAttribute('width', W);
    this.bot.setAttribute('height', axis ? 22 : 0);
    if (axis) {
      const ft = axisFmt(S.t);
      s(this.svg, 'path', { class: 'ch-vgrid', d: S.t.map(v => `M${Math.round(S.f(v)) + .5} 0V${total}`).join('') });
      for (const v of S.t) s(this.bot, 'text', { class: 'ch-tick', x: r1(S.f(v)), y: 14, 'text-anchor': 'middle' }, ft(v));
    }
    s(this.svg, 'path', { class: 'ch-base', d: `M${Math.round(z) + .5} 0V${total}` });
    this.it.forEach((q, i) => {
      const y = i * rh, g = this.bar(q, S.f, z, y + (rh - th) / 2, th, [0, y, W - bar, rh]), e = isNum(q.v) ? S.f(q.v) : z;
      s(g, 'text', { class: 'ch-lab', x: lw - 10, y: y + rh / 2 + 4, 'text-anchor': 'end' }, cut(q.label, lw - 10, f));
      s(g, 'text', { class: 'ch-valt', x: r1(q.v < 0 ? e - 6 : Math.max(e, z) + 6), y: y + rh / 2 + 4, 'text-anchor': q.v < 0 ? 'end' : 'start' }, this.label(q));
      this.geo.push({ g, x: 0, y, w: W - bar, h: rh, px: e, py: y + rh / 2 });
    });
    for (const r of o.refs || []) {
      s(this.svg, 'path', { class: 'ch-ref', d: `M${r1(S.f(r.v))} 0V${total}` });
      if (r.label) s(this.svg, 'text', { class: 'ch-band', x: r1(S.f(r.v)) + 4, y: 10 }, r.label);
    }
    this.slots = { vert: false, step: rh };
  }
  columns(sc) {
    const o = this.o, W = this.w, n = this.it.length, f = font(11, '--f-ui'), l = 46, step = Math.max(8, (W - l - 8) / n), total = l + step * n + 8;
    // long names are turned when they do not fit, of short ones only every n-th is written
    const wide = Math.max(...this.it.map(q => tw(q.label, f))), turn = wide > 44 && wide + 6 > step && step >= 13, few = wide + 6 <= step || turn;
    const foot = turn ? Math.min(90, wide * .72 + 16) : 22, H = (o.height || 220) + (turn ? foot - 22 : 0), th = Math.min(24, step - 2, Math.max(step * .62, 3));
    const S = sc(H - foot, 20, 40), ft = o.fmt || axisFmt(S.t), z = S.f(0);
    for (const [k, v] of [['width', total], ['height', H]]) this.svg.setAttribute(k, v);
    this.scr.style.height = H + 'px';
    if (total > W + 1) this.scr.style.height = H + this.scr.offsetHeight - this.scr.clientHeight + 'px';          // plus the scroll bar
    this.bot.setAttribute('height', 0);
    s(this.svg, 'path', { class: 'ch-grid', d: S.t.map(v => `M${l} ${Math.round(S.f(v)) + .5}H${total - 8}`).join('') });
    for (const v of S.t) s(this.svg, 'text', { class: 'ch-tick', x: l - 8, y: r1(S.f(v) + 4), 'text-anchor': 'end' }, ft(v));
    // every column gets its value, or only the largest one when the numbers do not fit next to each other
    let free = 0;
    const top = this.it.reduce((a, q, i) => isNum(q.v) && !(q.v <= this.it[a]?.v) ? i : a, -1), fits = this.it.every(q => tw(this.label(q), font(11)) + 4 <= step);
    this.it.forEach((q, i) => {
      const x = l + i * step, g = this.bar(q, S.f, z, x + (step - th) / 2, th, [x, 8, step, H - foot - 8]), e = isNum(q.v) ? S.f(q.v) : z, t = this.label(q), c = x + step / 2;
      if (fits || i === top) s(g, 'text', { class: 'ch-valt sm', x: r1(c), y: r1(q.v < 0 ? e + 13 : e - 6), 'text-anchor': 'middle' }, t);
      if (few || c - wide / 2 >= free) {
        free = c + wide / 2 + 8;
        const a = { class: 'ch-tick ui', x: r1(c), y: H - foot + 15, 'text-anchor': turn ? 'end' : 'middle', transform: turn ? `rotate(-40 ${r1(c + 3)} ${H - foot + 13})` : null };
        s(g, 'text', a, cut(q.label, turn ? 110 : 200, f));
      }
      this.geo.push({ g, x, y: 0, w: step, h: H, px: c, py: Math.min(e, z) });
    });
    s(this.svg, 'path', { class: 'ch-base', d: `M${l} ${Math.round(z) + .5}H${total - 8}` });
    for (const r of o.refs || []) {
      s(this.svg, 'path', { class: 'ch-ref', d: `M${l} ${r1(S.f(r.v))}H${total - 8}` });
      if (r.label) s(this.svg, 'text', { class: 'ch-band', x: total - 12, y: r1(S.f(r.v)) - 5, 'text-anchor': 'end' }, r.label);
    }
    this.slots = { vert: true, step, l };
  }
  spot(e) {
    const r = this.svg.getBoundingClientRect(), q = this.slots, v = this.scr.getBoundingClientRect();
    if (!q || e.clientY < v.top || e.clientY > v.bottom || e.clientX > v.left + this.scr.clientWidth) return null;
    const i = Math.floor(q.vert ? (e.clientX - r.left - q.l) / q.step : (e.clientY - r.top) / q.step);
    return i >= 0 && i < this.it.length ? i : null;
  }
  mark(i) {
    this.cur = i;
    const sel = this.it.findIndex(q => q.id === this.o.selected);
    this.geo.forEach((q, k) => { q.g.classList.toggle('on', k === i); q.g.classList.toggle('sel', k === sel); });
    this.body.classList.toggle('pick', i != null);
    this.body.classList.toggle('link', i != null && !!this.o.onClick);
  }
  hint(i, e) {
    const q = this.all[i], n = this.names(), rows = [{ color: q.color || this.col(0), shape: this.two ? 'pale' : 'box', value: this.valu(q.v), name: this.two ? n[0] : this.o.names?.[0] || '' }];
    if (this.two) rows.push({ color: this.col(1), shape: 'box', value: this.valu(q.w), name: n[1] + (q.v && isNum(q.w) ? `, ${pct(q.w / q.v)}` : '') });
    tip.show(this, e.clientX, e.clientY, q.label, rows, [q.tip]);
    return [q.label, ...rows.map(r => `${r.name} ${r.value}`)].join('. ');
  }
  out() { tip.hide(this); if (this.geo && this.cur != null) this.mark(null); }
  setCursor(id) { const i = this.it?.findIndex(q => q.id === id) ?? -1; if (this.geo) this.mark(i < 0 ? null : i); }
  key(e) {
    const k = e.key, n = this.it.length, d = k === 'ArrowDown' || k === 'ArrowRight' ? 1 : k === 'ArrowUp' || k === 'ArrowLeft' ? -1 : 0;
    if (k === 'Escape') { const had = this.cur != null; this.out(); return had; }
    if ((k === 'Enter' || k === ' ') && this.cur != null) { this.o.onClick?.(this.it[this.cur].src); return true; }
    if (!d && k !== 'Home' && k !== 'End') return false;
    const i = k === 'Home' ? 0 : k === 'End' ? n - 1 : this.cur == null ? (d > 0 ? 0 : n - 1) : clamp(this.cur + d, 0, n - 1), q = this.geo[i], c = this.scr;
    if (q.y < c.scrollTop) c.scrollTop = q.y; else if (!this.slots.vert && q.y + q.h > c.scrollTop + c.clientHeight) c.scrollTop = q.y + q.h - c.clientHeight;
    if (this.slots.vert && (q.x < c.scrollLeft || q.x + q.w > c.scrollLeft + c.clientWidth)) c.scrollLeft = q.x - c.clientWidth / 2;
    this.mark(i);
    const r = this.svg.getBoundingClientRect();
    this.say(this.hint(i, { clientX: r.left + q.px, clientY: r.top + q.py }));
    return true;
  }
  data() {
    const n = this.names().map(t => withUnit(t, this.o.unit));
    return { head: ['name', n[0], ...this.two ? [n[1]] : []], n: this.all.length, row: i => { const q = this.all[i]; return [q.label, q.v ?? null, ...this.two ? [q.w ?? null] : []]; } };
  }
}

/* ================================================================ heatmap */
const SEQ = [0, 1, 2, 3, 4, 5, 6].map(i => `--q${i}`);
const RANKS = [{ to: 1, label: 'rank 1' }, { to: 3, label: '2 to 3' }, { to: 10, label: '4 to 10' }, { to: 30, label: '11 to 30' }, { to: 1e9, label: 'above 30' }];
function blend(stops, n) {
  const c = stops.map(rgb);
  return Array.from({ length: n }, (_, i) => {
    const p = i / (n - 1) * (c.length - 1), a = Math.min(Math.floor(p), c.length - 2);
    return c[a].map((v, k) => Math.round(v + (c[a + 1][k] - v) * (p - a)));
  });
}
/** The cells are one picture with a pixel per cell; a canvas of the size of the window into it draws the visible part. */
class Heatmap extends Chart {
  constructor(el, o) {
    super(el, o, 'heat', 'Arrow keys move between the cells. Enter opens one. Escape leaves.');
    this.scr = h('div', 'ch-scroll both');
    this.size = h('div', 'ch-size');
    this.cv = h('canvas', '', null, { 'aria-hidden': 'true' });
    this.size.append(this.cv);
    this.scr.append(this.size);
    this.body.append(this.scr);
    this.scr.addEventListener('scroll', () => { if (this.ok) this.render(); }, { passive: true });
    this.body.addEventListener('pointermove', e => { const c = this.spot(e); if (!c) return this.out(); this.go(c); this.hint(c, e); });
    this.body.addEventListener('pointerleave', () => this.out());
    this.body.addEventListener('click', e => { const c = this.spot(e); if (c) this.o.onClick?.(c.row, c.col); });
  }
  read() {
    const o = this.o, lab = v => v && typeof v === 'object' ? { id: v.id ?? v.label, label: String(v.label ?? v.id) } : { id: v, label: String(v) }, V = o.values;
    this.rw = (o.rows || []).map(lab);
    this.cl = (o.cols || []).map(lab);
    const R = this.rw.length, C = this.cl.length;
    const get = typeof V === 'function' ? V : !V ? () => null : Array.isArray(V[0]) || ArrayBuffer.isView(V[0]) ? (r, c) => V[r]?.[c] : (r, c) => V[r * C + c];
    const all = Array(R * C), txt = new Map();
    this.v = (r, c) => all[r * C + c];
    this.t = (r, c) => {
      const k = r * C + c, v = all[k];
      if (!txt.has(k)) txt.set(k, typeof o.text === 'function' ? o.text(v, r, c) : v === Infinity ? 'none' : isNum(v) ? this.val(v) : '');
      return txt.get(k);
    };
    if (!R || !C) return false;
    let lo = Infinity, hi = -Infinity, miss = 0, worst = 0;
    for (let r = 0; r < R; r++) for (let c = 0; c < C; c++) {
      const x = all[r * C + c] = get(r, c);
      if (isNum(x)) { if (x < lo) lo = x; if (x > hi) hi = x; } else if (x === Infinity) worst++; else miss++;
    }
    Object.assign(this, { lo: o.min ?? (lo >= 0 && o.scale !== 'rank' ? 0 : lo), hi: o.max ?? hi, miss, worst });
    return lo <= hi || worst > 0;
  }
  /** Colour of a value as an index into this.lut.  Ranks without a colour of their own take --q6 to --q2: --q1 is hard to see on a panel. */
  shade() {
    const o = this.o, N = 256;
    if (o.scale === 'rank') {
      const cl = this.cls = (o.classes || RANKS).map((k, i, a) => ({ ...k, color: k.color || SEQ[Math.round(6 - i * 4 / Math.max(1, a.length - 1))] }));
      this.lut = [...cl.map(k => rgb(k.color)), rgb('--d0')];
      return v => v === Infinity ? cl.length : Math.min(cl.length - 1, Math.max(0, cl.findIndex(k => v <= k.to)));
    }
    if (o.scale === 'div') {
      const m = o.mid ?? 0, w = Math.max(Math.abs(this.hi - m), Math.abs((o.min ?? this.lo) - m), 1e-12);
      this.span = [m - w, m, m + w];
      this.lut = blend(['--dn', '--d0', '--dp'], N);
      return v => clamp(Math.round((v - m + w) / (2 * w) * (N - 1)), 0, N - 1);
    }
    const a = this.lo, b = this.hi, f = o.log ? v => Math.log1p(Math.max(0, v - a)) : v => v - a, w = f(b) || 1;
    this.lut = blend(SEQ, N);
    return v => clamp(Math.round(f(v) / w * (N - 1)), 0, N - 1);
  }
  paint() {
    const o = this.o, R = this.rw.length, C = this.cl.length, W = this.w, f = font(11, '--f-ui'), ix = this.ix = this.shade();
    const t = this.tex = h('canvas', '', null, { width: C, height: R }), g = t.getContext('2d'), im = g.createImageData(C, R);
    for (let r = 0, p = 0; r < R; r++) for (let c = 0; c < C; c++, p += 4) {
      const v = this.v(r, c);
      if (isNum(v) || v === Infinity) { const k = this.lut[ix(v)]; im.data[p] = k[0]; im.data[p + 1] = k[1]; im.data[p + 2] = k[2]; im.data[p + 3] = 255; }
    }
    g.putImageData(im, 0, 0);
    const widest = a => a.reduce((m, q) => Math.max(m, tw(q.label, f)), 0), wide = widest(this.cl), [l, r] = this.room(Math.ceil(Math.min(widest(this.rw) + 10, W * .34)), o.colX ? 12 : 2);
    this.rh = o.rowH || (R <= 14 ? 26 : R <= 40 ? 18 : 13);
    const lim = o.maxHeight || 460, sc = this.scr, st = sc.style;
    st.overflowY = R * this.rh + 40 > lim ? 'scroll' : 'hidden';
    // a given column width gives way down to 60 % before the heatmap scrolls sideways
    const fit = (W - l - Math.max(r, sc.offsetWidth - sc.clientWidth)) / C, want = o.colW || (o.colX ? 1e4 : 130);
    this.cw = Math.max(2, o.colW && fit < Math.max(24, want * .6) ? want : Math.min(fit, want));
    // long names are turned when several do not fit (a single one is cut); of short ones and of many columns only every n-th is written
    const big = this.cl.filter(q => tw(q.label, f) + 8 > this.cw).length;
    this.turn = C <= 60 && wide > 44 && big > Math.max(1, C * .2) && this.cw >= 12;
    this.hh = this.turn ? Math.min(84, Math.ceil(Math.min(wide, 110) * .6) + 18) : 20;
    this.every = this.turn || (C <= 60 && big <= 1 && this.cw > 40) ? 1 : this.thin(Math.ceil((wide + 10) / this.cw));
    this.l = l;
    this.tot = [l + C * this.cw, this.hh + R * this.rh];
    st.overflowX = this.tot[0] > sc.clientWidth + 1 ? 'scroll' : 'hidden';
    this.size.style.width = st.overflowX === 'scroll' ? this.tot[0] + 'px' : '100%';
    this.size.style.height = this.tot[1] + 'px';
    const ht = this.hh + whole(R * this.rh, lim - this.hh, this.rh);
    st.height = ht + 'px';
    st.height = ht + sc.offsetHeight - sc.clientHeight + 'px';          // plus the scroll bar
    this.render();
  }
  /** At least every k-th column name; clock times at full or half hours when that works. */
  thin(k) {
    const n = this.cl.length;
    if (k < 2 || k >= n) return k;
    for (let m = k; m < 3 * k; m++) if (this.cl.every((q, i) => i % m || /:[03]0$/.test(q.label))) return m;
    return [1, 2, 5].map(v => v * 10 ** Math.floor(Math.log10(k))).find(v => v >= k) || 10 ** Math.ceil(Math.log10(k));
  }
  render() {
    const c = this.cv, w = this.scr.clientWidth, ht = this.scr.clientHeight, k = devicePixelRatio || 1;
    if (c.width !== Math.round(w * k) || c.height !== Math.round(ht * k)) {
      c.width = Math.round(w * k);
      c.height = Math.round(ht * k);
      c.style.width = w + 'px';
      c.style.height = ht + 'px';
    }
    const g = c.getContext('2d');
    g.setTransform(k, 0, 0, k, 0, 0);
    this.plot(g, w, ht, this.scr.scrollLeft, this.scr.scrollTop, this.at);
  }
  /** Draws the window w x h that starts at sx, sy; labels stay at the edges. */
  plot(g, w, ht, sx, sy, at) {
    const { l, hh, cw, rh, rw, cl } = this, R = rw.length, C = cl.length, X = c => Math.round(l + c * cw - sx), Y = r => Math.round(hh + r * rh - sy), f = font(11, '--f-ui');
    const cA = Math.max(0, Math.floor(sx / cw)), cB = Math.min(C, Math.ceil((sx + w - l) / cw)), rA = Math.max(0, Math.floor(sy / rh)), rB = Math.min(R, Math.ceil((sy + ht - hh) / rh));
    g.fillStyle = tok('--panel');
    g.fillRect(0, 0, w, ht);
    g.save();
    g.beginPath(); g.rect(l, hh, w - l, ht - hh); g.clip();
    const x0 = X(cA), x1 = X(cB), y0 = Y(rA), y1 = Y(rB);
    if (this.miss) { g.fillStyle = hatch(g); g.fillRect(x0, y0, x1 - x0, y1 - y0); }
    g.imageSmoothingEnabled = false;
    g.drawImage(this.tex, cA, rA, cB - cA, rB - rA, x0, y0, x1 - x0, y1 - y0);
    // the surface shows between the cells; below 6 px the lines would cover the data
    g.fillStyle = tok('--panel');
    const gx = cw >= 12 ? 2 : cw >= 6 ? 1 : 0, gy = rh >= 12 ? 2 : rh >= 6 ? 1 : 0;
    if (gx) for (let c = cA; c <= cB; c++) g.fillRect(X(c) - gx / 2, y0, gx, y1 - y0);
    if (gy) for (let r = rA; r <= rB; r++) g.fillRect(x0, Y(r) - gy / 2, x1 - x0, gy);
    // "not ranked" is a neutral colour near the surface: a frame keeps its cells visible
    if (this.worst && gx && gy) {
      g.strokeStyle = tok('--ink-3'); g.lineWidth = 1;
      for (let r = rA; r < rB; r++) for (let c = cA; c < cB; c++) if (this.v(r, c) === Infinity) g.strokeRect(X(c) + gx / 2 + .5, Y(r) + gy / 2 + .5, X(c + 1) - X(c) - gx - 1, Y(r + 1) - Y(r) - gy - 1);
    }
    if (this.o.text !== false && cw >= 24 && rh >= 15 && C <= 80) {
      g.font = font(rh >= 22 ? 12 : 11); g.textAlign = 'center'; g.textBaseline = 'middle';
      for (let r = rA; r < rB; r++) for (let c = cA; c < cB; c++) {
        const v = this.v(r, c), t = this.t(r, c);
        if (!t || tw(t, g.font) > cw - 6) continue;
        const m = this.lut[this.ix(v)];
        g.fillStyle = isNum(v) ? onFill(`rgb(${m})`, .3) : tok('--ink-2');
        g.fillText(t, X(c) + cw / 2, Y(r) + rh / 2 + 1);
      }
    }
    const frame = (q, col) => {
      if (!(q?.row >= 0 && q.col >= 0)) return;
      g.strokeStyle = tok(col);
      g.lineWidth = 2;
      g.strokeRect(X(q.col) + .5, Y(q.row) + .5, Math.max(3, X(q.col + 1) - X(q.col) - 1), Math.max(3, Y(q.row + 1) - Y(q.row) - 1));
    };
    if (at?.row == null && at?.col != null) { g.fillStyle = tok('--accent-soft'); g.fillRect(X(at.col), y0, Math.max(2, cw), y1 - y0); }
    frame(this.o.selected, '--accent');
    frame(at, '--ink');
    g.restore();
    g.textBaseline = 'middle'; g.textAlign = 'right';
    g.save(); g.beginPath(); g.rect(0, hh, l, ht - hh); g.clip();
    const skip = Math.ceil(12 / rh);
    for (let r = rA; r < rB; r++) {
      const on = r === at?.row;
      if (r % skip && !on) continue;
      g.font = font(11, '--f-ui', on ? 600 : 400);
      g.fillStyle = tok(on ? '--ink' : '--ink-2');
      g.fillText(cut(rw[r].label, l - 10, g.font), l - 7, Y(r) + rh / 2 + .5);
    }
    g.restore();
    g.save(); g.beginPath(); g.rect(this.turn ? 0 : l - 20, 0, w, hh); g.clip();
    for (let c = cA; c < cB; c++) {
      const on = c === at?.col, x = X(c) + cw / 2;
      if (c % this.every && !on) continue;
      if (!on && at?.col != null && this.every > 1 && Math.abs(c - at.col) < this.every) continue;
      g.font = font(11, '--f-ui', on ? 600 : 400); g.fillStyle = tok(on ? '--ink' : '--ink-2');
      if (this.turn) {
        g.save();
        g.translate(x + 3, hh - 6);
        g.rotate(Math.PI / 5);
        g.textAlign = 'right';
        g.fillText(cut(cl[c].label, 110, f), 0, 0);
        g.restore();
        continue;
      }
      const t = this.every > 1 ? cl[c].label : cut(cl[c].label, Math.max(cw - 2, 20), g.font), ww = tw(t, g.font);
      g.textAlign = 'left';
      g.fillText(t, clamp(cw < ww ? X(c) : x - ww / 2, l - 2, w - ww), hh - 9);
    }
    g.restore();
  }
  spot(e) {
    const b = this.scr.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top;
    if (!this.ok || x < this.l || y < this.hh || x > this.scr.clientWidth || y > this.scr.clientHeight) return null;
    const col = Math.floor((x - this.l + this.scr.scrollLeft) / this.cw), row = Math.floor((y - this.hh + this.scr.scrollTop) / this.rh);
    return row < this.rw.length && col < this.cl.length ? { row, col } : null;
  }
  go(c) {
    if (c && this.at && c.row === this.at.row && c.col === this.at.col) return;
    this.at = c;
    this.render();
    this.body.classList.toggle('link', !!c && !!this.o.onClick);
    if (this.o.colX) this.share(c ? this.o.colX[c.col] : null);
  }
  hint(c, e) {
    const v = this.v(c.row, c.col), t = typeof this.o.text === 'function' && this.t(c.row, c.col), m = isNum(v) || v === Infinity ? this.lut[this.ix(v)] : null;
    const val = this.o.scale === 'rank' && isNum(v) ? `rank ${this.val(v)}` : isNum(v) || v === Infinity ? this.valu(v) : 'no data';
    const head = `${this.rw[c.row].label}, ${this.cl[c.col].label}`, u = this.o.unit || '', row = { color: m ? `rgb(${m})` : '--ink-3', shape: m ? 'box' : 'hatch', value: val, name: u.length > 8 ? u : '' };
    tip.show(this, e.clientX, e.clientY, head, [row], [t && t !== this.val(v) ? t : '', this.o.tip?.(c.row, c.col)]);
    return `${head}. ${val}`;
  }
  out() { tip.hide(this); if (this.at) this.go(null); }
  follow(x) {
    if (!this.o.colX || !this.ok || this.tabOn) return;
    const c = x == null ? -1 : upper(this.o.colX, x) - 1;
    this.at = c < 0 ? null : { col: c, row: null };
    this.render();
  }
  setCursor(q) { if (!this.ok) return; this.at = typeof q === 'number' ? (this.follow(q), this.at) : q; this.render(); }
  key(e) {
    const k = e.key, n = [this.rw.length - 1, this.cl.length - 1], pg = Math.max(1, Math.floor((this.scr.clientHeight - this.hh) / this.rh) - 1);
    const d = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1], PageUp: [-pg, 0], PageDown: [pg, 0], Home: [0, -1e6], End: [0, 1e6] }[k];
    if (k === 'Escape') { const had = this.at; this.out(); return !!had; }
    if ((k === 'Enter' || k === ' ') && this.at?.row != null) { this.o.onClick?.(this.at.row, this.at.col); return true; }
    if (!d) return false;
    const c = this.at?.row != null ? { row: clamp(this.at.row + d[0], 0, n[0]), col: clamp(this.at.col + d[1], 0, n[1]) } : { row: 0, col: 0 };
    const q = this.scr, y = c.row * this.rh, x = c.col * this.cw;
    if (y < q.scrollTop) q.scrollTop = y; else if (y + this.rh + this.hh > q.scrollTop + q.clientHeight) q.scrollTop = y + this.rh + this.hh - q.clientHeight;
    if (x < q.scrollLeft) q.scrollLeft = x; else if (x + this.cw + this.l > q.scrollLeft + q.clientWidth) q.scrollLeft = x + this.cw + this.l - q.clientWidth;
    this.go(c);
    const b = q.getBoundingClientRect();
    this.say(this.hint(c, { clientX: b.left + this.l + x + this.cw - q.scrollLeft, clientY: b.top + this.hh + y + this.rh / 2 - q.scrollTop }));
    return true;
  }
  /** The legend is the colour scale. */
  keys() {
    const o = this.o, u = o.unit ? ` ${o.unit}` : '', none = this.miss ? [{ name: 'no data', shape: 'hatch', color: '--ink-3' }] : [];
    const last = this.worst ? [{ name: 'not ranked', shape: 'frame', color: '--d0' }] : [];
    if (o.scale === 'rank') return [...this.cls.map(k => ({ name: k.label, shape: 'box', color: k.color })), ...last, ...none];
    const div = o.scale === 'div', ramp = div ? ['--dn', '--d0', '--dp'] : SEQ, t = (div ? this.span : [this.lo, this.hi]).map(v => this.val(v)).join(div ? ' / ' : ' to ');
    return [{ name: t + u + (o.log ? ', logarithmic colours' : ''), shape: 'ramp', ramp, color: `linear-gradient(90deg, ${ramp.map(ink).join(', ')})` }, ...none];
  }
  legend() { this.o.legend ??= true; super.legend(); }
  art() {
    const [w, ht] = this.tot.map(Math.ceil), k = Math.min(2, 16000 / Math.max(w, ht));
    const c = h('canvas', '', null, { width: Math.round(w * k), height: Math.round(ht * k) }), g = c.getContext('2d');
    g.setTransform(k, 0, 0, k, 0, 0);
    this.plot(g, w, ht, 0, 0, null);
    return [{ image: c.toDataURL('image/png'), w, h: ht }];
  }
  data() {
    const R = this.rw.length, C = this.cl.length;
    if (C <= 40) return { head: ['', ...this.cl.map(q => q.label)], n: R, row: r => [this.rw[r].label, ...this.cl.map((_, c) => this.v(r, c) ?? null)] };
    return { head: ['row', 'column', this.o.unit || 'value'], n: R * C, row: i => [this.rw[Math.floor(i / C)].label, this.cl[i % C].label, this.v(Math.floor(i / C), i % C) ?? null] };
  }
}
/** 45 degree lines for cells without data, fixed to the picture so that they run on from cell to cell. */
function hatch(g) {
  const p = h('canvas', '', null, { width: 12, height: 12 }), q = p.getContext('2d');
  q.strokeStyle = tok('--ink-3'); q.globalAlpha = .75; q.lineWidth = 1.4;
  for (const d of [-6, 0, 6, 12]) { q.beginPath(); q.moveTo(d - 1, 13); q.lineTo(d + 13, -1); q.stroke(); }
  const t = g.createPattern(p, 'repeat');
  t.setTransform(new DOMMatrix().scale(.5));
  return t;
}

/* ================================================================ scatter */
class Scatter extends Chart {
  constructor(el, o) {
    super(el, o, 'scatter', 'Left and right read the points in the order of x. Enter opens one. Escape leaves.');
    this.svg = s(null, 'svg', { 'aria-hidden': 'true' });
    this.over = s(null, 'svg', { class: 'ch-over', 'aria-hidden': 'true' });
    this.body.append(this.svg, this.over);
    this.body.addEventListener('pointermove', e => {
      const b = this.svg.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top;
      let best = null, d = 40 * 40;
      for (const p of this.pts || []) { const q = (p.px - x) ** 2 + (p.py - y) ** 2; if (q < d) { d = q; best = p; } }
      if (!best) return this.out();
      this.focus(best);
      this.hint(best, e);
    });
    this.body.addEventListener('pointerleave', () => this.out());
    this.body.addEventListener('click', () => { if (this.at) this.o.onClick?.(this.at.src); });
  }
  read() {
    this.all = (this.o.series || []).map((q, i) => ({
      key: q.id ?? q.name ?? i, name: q.name ?? `series ${i + 1}`, color: q.color || slot(i), shape: MARK[q.shape] ? q.shape : SHAPES[i % 4],
      pts: (q.points || []).filter(p => isNum(p.x) && isNum(p.y))
    }));
    return this.all.some(q => q.pts.length);
  }
  keys() { return this.all.map(q => ({ key: q.key, name: q.name, color: q.color, shape: q.shape, text: num(q.pts.length) })); }
  paint() {
    const o = this.o, W = this.w, H = o.height || Math.min(340, Math.max(220, W * .6)), vis = this.all.filter(q => this.shown(q.key));
    /** lowest, highest, lowest above zero, all whole numbers */
    const ext = k => {
      const v = [...vis.flatMap(q => q.pts.map(p => p[k])), ...(o.refs || []).map(r => r[k]).filter(isNum)], low = a => a.reduce((m, x) => Math.min(m, x), Infinity);
      return [low(v), -low(v.map(x => -x)), low(v.filter(x => x > 0)), v.every(x => x % 1 === 0)];
    };
    const top = o.yLabel ? 26 : 10, bot = H - (o.xLabel ? 38 : 22), Y = this.Y = scale(...ext('y'), { log: o.log, lo: o.y0, hi: o.y1, zero: o.zero }, bot, top, 44), fy = o.fmt || axisFmt(Y.t);
    const l = Math.max(34, Math.ceil(Math.max(...Y.t.map(v => tw(fy(v))))) + 12), R = W - 14;
    const X = this.X = scale(...ext('x'), { log: o.logX, lo: o.x0, hi: o.x1, zero: o.zeroX }, l + 6, R - 6, 70), fx = o.fmtX || axisFmt(X.t);
    for (const n of [this.svg, this.over]) { n.setAttribute('width', W); n.setAttribute('height', H); n.replaceChildren(); }
    const g = this.svg;
    s(g, 'path', { class: 'ch-grid', d: Y.t.map(v => `M${l} ${Math.round(Y.f(v)) + .5}H${R}`).join('') });
    s(g, 'path', { class: 'ch-vgrid', d: X.t.map(v => `M${Math.round(X.f(v)) + .5} ${top}V${bot}`).join('') });
    s(g, 'path', { class: 'ch-base', d: `M${l} ${bot + .5}H${R}` });
    for (const v of Y.t) s(g, 'text', { class: 'ch-tick', x: l - 8, y: r1(Y.f(v) + 4), 'text-anchor': 'end' }, fy(v));
    for (const v of X.t) s(g, 'text', { class: 'ch-tick', x: r1(X.f(v)), y: bot + 16, 'text-anchor': 'middle' }, fx(v));
    if (o.xLabel) s(g, 'text', { class: 'ch-band', x: R, y: H - 5, 'text-anchor': 'end' }, withUnit(o.xLabel, o.xUnit));
    if (o.yLabel) s(g, 'text', { class: 'ch-band', x: 0, y: 11 }, withUnit(o.yLabel, o.unit));
    if (o.diagonal) {
      const a = Math.max(X.t[0], Y.t[0]), b = Math.min(X.t[X.t.length - 1], Y.t[Y.t.length - 1]);
      s(g, 'path', { class: 'ch-ref', d: `M${r1(X.f(a))} ${r1(Y.f(a))}L${r1(X.f(b))} ${r1(Y.f(b))}` });
    }
    for (const q of (o.refs || []).filter(q => isNum(q.x) || isNum(q.y))) {
      const v = isNum(q.x), p = r1(v ? X.f(q.x) : Y.f(q.y));
      s(g, 'path', { class: 'ch-ref', d: v ? `M${p} ${top}V${bot}` : `M${l} ${p}H${R}`, stroke: q.color });
      if (q.label) s(g, 'text', { class: 'ch-band', x: v ? p + 5 : R - 4, y: v ? top + 10 : p - 5, 'text-anchor': v ? 'start' : 'end' }, q.label);
    }
    this.pts = [];
    const n = vis.reduce((m, q) => m + q.pts.length, 0), r = n > 1500 ? 2.2 : n > 400 ? 3.2 : 4.5;
    for (const q of vis) {
      let d = '';
      for (const p of q.pts) {
        const e = { src: p, q, px: X.f(p.x), py: Y.f(p.y), r: p.r || r };
        this.pts.push(e);
        if (n > 400) d += MARK[q.shape](e.px, e.py, e.r); else s(g, 'path', { class: 'ch-pt', d: MARK[q.shape](e.px, e.py, e.r), fill: q.color });
      }
      if (d) s(g, 'path', { class: 'ch-pts', d, fill: q.color });
    }
    this.pts.sort((a, b) => a.px - b.px || a.py - b.py);
    // points that cover each other exactly get their number; in a dense cloud the tooltip names them
    const heap = new Map();
    if (n <= 150) for (const p of this.pts) { const k = `${Math.round(p.px)},${Math.round(p.py)}`; heap.set(k, [...heap.get(k) || [], p]); }
    for (const q of heap.values()) if (q.length > 1) s(g, 'text', { class: 'ch-band', x: r1(q[0].px + r + 3), y: r1(q[0].py - r + 1) }, `×${q.length}`);
    this.focus(this.at && this.pts.find(p => p.src === this.at.src));
  }
  focus(p) {
    this.at = p || null;
    this.over.replaceChildren();
    this.body.classList.toggle('link', !!p && !!this.o.onClick);
    if (p) s(this.over, 'path', { class: 'ch-hit', d: MARK[p.q.shape](p.px, p.py, p.r + 2.5), fill: p.q.color });
  }
  hint(p, e) {
    const o = this.o, same = this.pts.filter(q => Math.abs(q.px - p.px) < .6 && Math.abs(q.py - p.py) < .6), x = `${(o.fmtX || num)(p.src.x)}${o.xUnit ? ' ' + o.xUnit : ''}`;
    const who = same.slice(0, 7).map(q => ({ color: q.q.color, shape: q.q.shape, value: String(q.src.label ?? q.src.id ?? ''), name: this.all.length > 1 ? q.q.name : '' }));
    const rows = [{ value: x, name: o.xLabel || 'x' }, { value: this.valu(p.src.y), name: o.yLabel || 'y' }, ...who.filter(q => q.value || q.name)];
    tip.show(this, e.clientX, e.clientY, '', rows, [same.length > 7 && `and ${same.length - 7} more at the same place`, p.src.tip]);
    return rows.map(q => `${q.name} ${q.value}`).join('. ');
  }
  out() { tip.hide(this); if (this.at) this.focus(null); }
  setCursor(id) { if (this.pts) this.focus(id == null ? null : this.pts.find(p => (p.src.id ?? p.src.label) === id)); }
  key(e) {
    const k = e.key, n = this.pts.length, d = k === 'ArrowRight' || k === 'ArrowUp' ? 1 : k === 'ArrowLeft' || k === 'ArrowDown' ? -1 : 0, i = this.pts.indexOf(this.at);
    if (k === 'Escape') { const had = this.at; this.out(); return !!had; }
    if ((k === 'Enter' || k === ' ') && this.at) { this.o.onClick?.(this.at.src); return true; }
    if (!d && k !== 'Home' && k !== 'End') return false;
    const p = this.pts[k === 'Home' ? 0 : k === 'End' ? n - 1 : i < 0 ? (d > 0 ? 0 : n - 1) : clamp(i + d * (e.ctrlKey ? 10 : 1), 0, n - 1)], b = this.svg.getBoundingClientRect();
    this.focus(p);
    this.say(this.hint(p, { clientX: b.left + p.px, clientY: b.top + p.py }));
    return true;
  }
  data() {
    const o = this.o, all = this.all.flatMap(q => q.pts.map(p => [q.name, String(p.label ?? p.id ?? ''), p.x, p.y]));
    return { head: ['series', 'name', withUnit(o.xLabel || 'x', o.xUnit), withUnit(o.yLabel || 'y', o.unit)], n: all.length, row: i => all[i] };
  }
}

/* ================================================================ small charts: spark, ring, segbar */
class Spark extends Chart {
  constructor(el, o) {
    super(el, o, 'spark', '', true);
    this.svg = s(this.body, 'svg', { 'aria-hidden': 'true' });
    this.over = s(this.body, 'svg', { class: 'ch-over', 'aria-hidden': 'true' });
    this.body.addEventListener('pointermove', e => this.ok && this.to(nearest(this.x, this.inv(e.clientX - this.svg.getBoundingClientRect().left)), e));
    this.body.addEventListener('pointerleave', () => this.out());
  }
  read() { const o = this.o; this.y = o.y || []; this.x = o.x || grid(this.y, o.dx || 1, o.t0 || 0); this.clk = clockOf(o); return this.y.some(isNum); }
  paint() {
    const o = this.o, W = this.w, H = o.height || 28, n = this.y.length, v = this.y.filter(isNum);
    const lo = v.reduce((a, b) => Math.min(a, b), o.y0 ?? Infinity), hi = v.reduce((a, b) => Math.max(a, b), o.y1 ?? -Infinity);
    const a = o.y0 ?? (lo >= 0 && lo < hi / 2 ? 0 : lo), x0 = o.x0 ?? this.x[0], x1 = o.x1 ?? this.x[n - 1], kx = (W - 10) / (x1 - x0 || 1), ky = (H - 9) / (hi - a || 1);
    const X = this.X = t => 4 + (t - x0) * kx, Y = this.Y = q => H - 4 - (hi === a ? 0 : (q - a) * ky), idx = thin(this.x, this.y, 0, n, X, W);
    this.inv = p => x0 + (p - 4) / kx;
    for (const g of [this.svg, this.over]) { g.setAttribute('width', W); g.setAttribute('height', H); g.replaceChildren(); }
    if (o.area ?? lo >= 0) s(this.svg, 'path', { class: 'ch-area', d: trace(idx, this.x, this.y, X, Y, false, 0, H - 1), fill: o.color || '--s1' });
    s(this.svg, 'path', { class: 'ch-line thin', d: trace(idx, this.x, this.y, X, Y), stroke: o.color || '--s1' });
    let z = n - 1;
    while (!isNum(this.y[z])) z--;
    s(this.svg, 'circle', { class: 'ch-dot', cx: r1(X(this.x[z])), cy: r1(Y(this.y[z])), r: 3, fill: o.color || '--s1' });
  }
  to(i, e) {
    if (!this.ok || !isNum(this.x[i])) return;
    this.i = i;
    this.over.replaceChildren();
    const v = this.y[i], p = r1(this.X(this.x[i])), timed = this.o.x || this.o.dx, t = timed ? `${this.clk.full(this.x[i])} ${this.clk.zone}`.trim() : `value ${i + 1} of ${this.y.length}`;
    s(this.over, 'path', { class: 'ch-cross', d: `M${p} 0V${this.o.height || 28}` });
    if (isNum(v)) s(this.over, 'circle', { class: 'ch-dot', cx: p, cy: r1(this.Y(v)), r: 3.5, fill: this.o.color || '--s1' });
    const b = this.svg.getBoundingClientRect();
    tip.show(this, b.left + p, b.top + b.height / 2, this.o.title, [{ color: this.o.color || '--s1', value: this.valu(v), name: t }]);
    if (!e) this.say(`${t}. ${this.valu(v)}`);
  }
  out() { tip.hide(this); this.over.replaceChildren(); this.i = null; }
  setCursor(x) { if (this.ok) x == null ? this.out() : this.to(nearest(this.x, x), true); }
  key(e) {
    const n = this.y.length, i = this.i ?? n, k = e.key;
    if (k === 'Escape') { const had = this.i != null; this.out(); return had; }
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(k)) return false;
    this.to(k === 'Home' ? 0 : k === 'End' ? n - 1 : clamp(i + (k === 'ArrowRight' ? 1 : -1), 0, n - 1));
    return true;
  }
  data() { return { head: ['time', this.o.title || 'value'], n: this.y.length, row: i => [this.o.x || this.o.dx ? this.clk.full(this.x[i]) : String(i + 1), this.y[i] ?? null] }; }
}

/** Shares of a whole with a tooltip per part; ring and segbar differ in the drawing only. */
class Parts extends Chart {
  constructor(el, o, kind) {
    super(el, o, kind, '', true);
    this.svg = s(this.body, 'svg');
    this.body.addEventListener('pointerleave', () => this.out());
    this.body.addEventListener('click', e => { const i = this.geo?.indexOf(e.target.closest?.('path')); if (i >= 0) this.o.onClick?.(this.p[i].src); });
    this.body.addEventListener('pointermove', e => { const i = this.geo?.indexOf(e.target.closest?.('path')) ?? -1; i < 0 ? this.out() : this.to(i, e); });
  }
  read() {
    const o = this.o;
    this.p = (o.parts || []).map((q, i) => ({ src: q, id: q.id ?? q.name ?? i, name: String(q.name ?? i), v: q.value, color: q.color || slot(i) })).filter(q => isNum(q.v) && q.v > 0);
    this.sum = this.p.reduce((a, q) => a + q.v, 0);
    this.total = Math.max(this.sum, o.total ?? o.max ?? 0) || 1;
    return (o.parts || []).some(q => isNum(q.value));
  }
  to(i, e) {
    const q = this.p[i];
    if (!q) return;
    this.i = i;
    this.geo.forEach((n, k) => n.classList.toggle('on', k === i));
    this.body.classList.add('pick');
    this.body.classList.toggle('link', !!this.o.onClick);
    const b = this.geo[i].getBoundingClientRect(), t = { color: q.color, shape: 'box', value: this.valu(q.v), name: `${q.name}, ${pct(q.v / this.total)}` };
    tip.show(this, e ? e.clientX : b.left + b.width / 2, e ? e.clientY : b.top, this.o.title, [t]);
    if (!e) this.say(`${t.name}. ${t.value}`);
  }
  out() { tip.hide(this); this.i = null; this.body.classList.remove('pick'); for (const n of this.geo || []) n.classList.remove('on'); }
  setCursor(id) { const i = this.p?.findIndex(q => q.id === id) ?? -1; i < 0 ? this.out() : this.to(i); }
  key(e) {
    const k = e.key, n = this.p.length, d = k === 'ArrowRight' || k === 'ArrowDown' ? 1 : k === 'ArrowLeft' || k === 'ArrowUp' ? -1 : 0;
    if (k === 'Escape') { const had = this.i != null; this.out(); return had; }
    if ((k === 'Enter' || k === ' ') && this.i != null) { this.o.onClick?.(this.p[this.i].src); return true; }
    if (!d || !n) return false;
    this.to(this.i == null ? (d > 0 ? 0 : n - 1) : clamp(this.i + d, 0, n - 1));
    return true;
  }
  data() { return { head: ['part', withUnit('value', this.o.unit), 'share'], n: this.p.length, row: i => [this.p[i].name, this.p[i].v, pct(this.p[i].v / this.total)] }; }
}
class Ring extends Parts {
  constructor(el, o) { super(el, o, 'ring'); }
  read() {
    const o = this.o;
    if (o.parts) return super.read();
    this.total = o.max ?? 1;
    this.p = isNum(o.value) ? [{ src: o, id: 'value', name: o.label || o.title || 'value', v: clamp(o.value, 0, this.total), color: o.color || '--accent' }] : [];
    return isNum(o.value);
  }
  paint() {
    const o = this.o, S = Math.min(o.size || 96, this.w), w = o.thickness || Math.max(6, Math.round(S * .085)), r = (S - w) / 2, c = S / 2;
    const n = this.p.length, gap = n > 1 ? 2.5 / r : 0, g = this.svg;
    for (const k of ['width', 'height']) g.setAttribute(k, S);
    g.replaceChildren();
    s(g, 'circle', { class: 'ch-track', cx: c, cy: c, r, 'stroke-width': w, stroke: o.parts ? '--panel-3' : this.p[0]?.color });
    this.geo = [];
    let a = 0;
    for (const q of this.p) {
      const e = Math.min(1, q.v / this.total) * 2 * Math.PI, z = Math.max(a + .02, a + e - gap), at = t => `${r1(c + r * Math.sin(t))} ${r1(c - r * Math.cos(t))}`;
      const full = e > 2 * Math.PI - 1e-6 && n < 2, m = (a + z) / 2;
      const d = full ? `M${c} ${c - r}A${r} ${r} 0 1 1 ${c - .01} ${c - r}` : `M${at(a)}A${r} ${r} 0 0 1 ${at(m)}A${r} ${r} 0 0 1 ${at(z)}`;
      this.geo.push(s(g, 'path', { class: 'ch-arc', 'stroke-width': w, stroke: q.color, 'stroke-linecap': o.parts ? 'butt' : 'round', d }));
      a += e;
    }
    const t = o.text ?? (o.parts ? num(this.sum) : o.max == null ? pct(o.value) : this.val(o.value));
    const px = Math.round(Math.min(S * .27, (S - 2 * w - 12) / Math.max(1, tw(t, font(100)) / 100)));          // the number fits into the ring
    s(g, 'text', { class: 'ch-big', x: c, y: c + px * .35 - (o.label ? S * .05 : 0), 'text-anchor': 'middle', style: `font-size:${px}px` }, t);
    if (o.label) s(g, 'text', { class: 'ch-band', x: c, y: c + px * .35 + 9, 'text-anchor': 'middle' }, cut(o.label, S - 2 * w - 14, font(11, '--f-ui')));
    if (o.parts) return;
    for (const [k, v] of [['role', 'meter'], ['aria-valuemin', 0], ['aria-valuemax', this.total], ['aria-valuenow', o.value], ['aria-valuetext', t]]) this.body.setAttribute(k, v);
  }
  keys() { return this.o.parts ? this.p.map(q => ({ name: q.name, color: q.color, shape: 'box', text: this.val(q.v) })) : []; }
  data() { return this.o.parts ? super.data() : { head: ['name', 'value', 'of'], n: 1, row: () => [this.o.label || this.o.title || 'value', this.o.value, this.total] }; }
}
class Segbar extends Parts {
  constructor(el, o) { super(el, o, 'seg'); }
  paint() {
    const o = this.o, W = this.w, H = o.tall ? 28 : o.height || 8, g = this.svg, n = this.p.length, f = font(12, '--f-head', 600);
    const min = 3, free = W - 2 * Math.max(0, n - 1), rest = this.total - this.sum;
    let w = this.p.map(q => q.v / this.total * free);
    const small = w.reduce((a, v) => a + (v < min ? min - v : 0), 0), big = w.reduce((a, v) => a + (v > min ? v - min : 0), 0);
    w = w.map(v => v < min ? min : v - (v - min) / (big || 1) * small);        // a small part stays visible, the large ones give way
    g.setAttribute('width', W); g.setAttribute('height', H);
    g.replaceChildren();
    if (rest > 0 || !n) s(g, 'path', { class: 'ch-rest', d: box(0, 0, W, H, o.tall ? 4 : H / 2) });
    this.geo = []; this.inside = new Set();
    let x = 0;
    this.p.forEach((q, i) => {
      const r = o.tall ? 4 : H / 2, a = o.tall || !i ? r : 0, b = o.tall || (i === n - 1 && rest <= 0) ? r : 0, t = o.tall === 'value' ? this.val(q.v) : pct(q.v / this.total);
      this.geo.push(s(g, 'path', { class: 'ch-part', fill: q.color, d: box(x, 0, w[i], H, a, b, b, a) }));
      if (o.tall && tw(t, f) + 14 < w[i]) { s(g, 'text', { class: 'ch-in b', x: r1(x + 8), y: 18.5, fill: onFill(q.color) }, t); this.inside.add(i); }
      x += w[i] + 2;
    });
  }
  keys() { return this.p.map((q, i) => ({ name: q.name, color: q.color, shape: 'box', text: this.inside?.has(i) ? null : this.val(q.v) })); }
}

/* ================================================================ the functions */
export const timeSeries = (el, o) => new TimeSeries(el, o).start();
export const gantt = (el, o) => new Gantt(el, o).start();
export const bars = (el, o) => new Bars(el, o).start();
export const heatmap = (el, o) => new Heatmap(el, o).start();
export const scatter = (el, o) => new Scatter(el, o).start();
export const spark = (el, o) => new Spark(el, o).start();
export const ring = (el, o) => new Ring(el, o).start();
export const segbar = (el, o) => new Segbar(el, { head: true, legend: true, ...o }).start();
