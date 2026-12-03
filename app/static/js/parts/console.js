/* Verbose log of a stage or a run: logConsole({...}) -> {el, push(src, lines, caseId, time), clear(src), setSources(list)}
   Filters by source, searches, follows the end, can be paused and downloaded.  It keeps the last 20,000 lines in memory; of
   those that pass the filter it draws the last 400 while it follows the end, and 4,000 as soon as one scrolls up.
   time: text of the time column, '' for lines whose time is unknown (the history of a log: field "old" of the stream's log
   events); without it the time of arrival in UTC.  clear(src) drops one source, clear() everything. */
import { fmt, caseParts } from '../core.js';
import { h, fill, btn, icon, plural } from '../ui.js';

const NAMES = { sim: 'ns-3', writer: 'Insight writer', validate: 'format check', translator: 'translator', case: 'case', 'stage:run': 'launcher', 'stage:cases': 'case list', 'stage:check': 'check', 'stage:magneton': 'Magneton', 'stage:dataset': 'dataset', 'stage:report': 'reports', trace: 'engine' };
const KEEP = 20000, FOLLOW = 400, READ = 4000;
/** Level from the wording of the simulator and the tools. */
const level = l => /\b(ERROR|FATAL|FAIL(ED)?|Traceback|assert|Exception|Killed)\b|^\w*Error:/.test(l) && !/\b0 fail\b|fail 0\b/.test(l) ? 'fail' : /\b(WARN(ING)?|warning)\b/.test(l) ? 'warn' : /\b(PASS|done|finished|ok)\b/.test(l) && l.length < 160 ? 'ok' : '';

/** 'set/topology/low/P-01_s2' -> 'topology R-1_s2': pages name faults R-x */
const caseName = cid => { const { topo, tag } = caseParts(cid), m = /^([PN])-0*(\d+)(_.*)?$/.exec(tag); return `${topo} ${m ? fmt.scen(`${m[1]}-${m[2]}`) + (m[3] || '') : tag}` };

export function logConsole({ height = '320px', sources, title, name = 'log' } = {}) {
  let all = [], off = new Set(), q = '', only = '', follow = true, paused = false, held = 0, known = new Set(sources || []), dirty = false, full = true;
  const out = h('div.console', { style: { height }, tabindex: 0, role: 'log', 'aria-live': 'off', 'aria-label': title || 'log' }), chips = h('div.chips'), count = h('span.dim.xs.num'), search = h('input', { type: 'search', placeholder: 'search the log', 'aria-label': 'search the log', style: { flex: '1 1 110px', minWidth: '90px', maxWidth: '170px' } });
  const pass = x => !off.has(x.src) && (!only || x.lv === only || (only === 'warn' && x.lv === 'fail')) && (!q || x.l.toLowerCase().includes(q));
  const row = x => h('div.l', { class: x.lv }, h('span.tm', { title: x.tm && 'time of arrival, UTC' }, x.tm), h('span.src.ell', { title: NAMES[x.src] || x.src }, NAMES[x.src] || x.src), h('span', x.cid ? `[${caseName(x.cid)}] ` : '', x.l));
  const none = h('div.none');
  let hits = 0;
  const draw = () => {
    dirty = false;
    if (paused) return;
    const most = follow ? FOLLOW : READ, some = q || only || off.size;
    if (full) { const l = all.filter(pass); hits = l.length; fill(out, l.slice(-most).map(row)); full = false; for (const x of all) x.new = false } else {
      const add = all.filter(x => x.new), l = add.filter(pass);
      for (const x of add) x.new = false;
      hits += l.length;
      none.remove();
      out.append(...l.slice(-most).map(row));
      while (out.childElementCount > most) out.firstChild.remove();
    }
    if (!hits) { none.textContent = all.length ? 'No line matches.' : 'No line yet.'; out.append(none) }
    count.textContent = (some ? `${fmt.int(hits)} of ` : '') + plural(all.length, 'line') + (all.some(x => x.tm) ? ', times in UTC' : '');
    if (follow) out.scrollTop = out.scrollHeight;
  };
  /** Reading older lines: more rows come in above, the ones in view stay where they are. */
  const setFollow = v => {
    if (v === follow) return;
    follow = v;
    fb.classList.toggle('on', v);
    if (v) { out.scrollTop = out.scrollHeight; return }
    const low = out.scrollHeight - out.scrollTop;
    if (out.childElementCount >= FOLLOW && !paused) { full = true; draw(); out.scrollTop = out.scrollHeight - low }
  };
  const soon = f => { full = full || f; if (!dirty) { dirty = true; requestAnimationFrame(draw) } };
  /** a switched chip stays the same element, so it keeps the keyboard focus */
  const chip = s => {
    const b = h('button.chip', { type: 'button', onclick: () => { off.has(s) ? off.delete(s) : off.add(s); look(); soon(true) } }, NAMES[s] || s), look = () => { b.classList.toggle('on', !off.has(s)); b.setAttribute('aria-pressed', String(!off.has(s))) };
    look();
    return b;
  };
  const drawChips = () => fill(chips, [...known].map(chip));
  out.addEventListener('scroll', () => { if (out.clientHeight) setFollow(out.scrollHeight - out.scrollTop - out.clientHeight < 30) });
  /* opened in a hidden tab, or made smaller: the newest line stays in view */
  new ResizeObserver(() => { if (follow) out.scrollTop = out.scrollHeight }).observe(out);
  search.addEventListener('input', () => { q = search.value.trim().toLowerCase(); soon(true) });
  const fb = btn('Follow', () => setFollow(!follow), { cls: 'sm on', title: 'stay at the newest line' });
  const pb = btn('Pause', () => { paused = !paused; fill(pb, icon(paused ? 'play' : 'pause', 13), paused ? 'Continue' : 'Pause'); if (!paused) { held = 0; soon(true) } }, { cls: 'sm', icon: 'pause' });
  const lv = h('select', { 'aria-label': 'which lines', style: { width: 'auto', minHeight: '24px', padding: '0 6px' }, onchange: () => { only = lv.value; soon(true) } }, h('option', { value: '' }, 'all lines'), h('option', { value: 'warn' }, 'warnings and errors'), h('option', { value: 'fail' }, 'errors'));
  const save = btn('', () => { const a = h('a', { href: URL.createObjectURL(new Blob([all.map(x => `${x.tm} [${NAMES[x.src] || x.src}] ${x.cid ? x.cid + ' ' : ''}${x.l}`).join('\n')], { type: 'text/plain' })), download: name + '.log' }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000) }, { cls: 'sm icon', icon: 'down', label: 'download the log shown here' });
  const el = h('div.stack', h('div.row', chips, h('span.sp'), count, lv, search, fb, pb, save), out);
  drawChips(); soon(true);
  return {
    el,
    push(src, lines, cid, tm = fmt.utcClock()) {
      for (const l of lines) all.push({ src, l, cid, tm, lv: level(l), new: true });
      if (all.length > KEEP) { all = all.slice(-KEEP); full = true }
      if (!known.has(src)) { known.add(src); chips.append(chip(src)) }
      if (paused) { held += lines.length; count.textContent = `${plural(held, 'new line')} while paused` } else soon(false);
    },
    clear(src) { all = src ? all.filter(x => x.src !== src) : []; soon(true) },
    setSources(l) { known = new Set(l); drawChips() },
    setHeight(x) { out.style.height = x },
  };
}
