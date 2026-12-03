/* Two arguments of the catalogue that hold a list and need more than a text field: the realism steps (a switch for each) and
   the ns-3 log (a component and a level per line).  Both are fields as fields.js describes them, with big = true.
   The case editor of check.js shows stepList() for one case; own = {empty, off} names what an empty list then means. */
import { h, fill, btn, note, fold, drawer } from '../../ui.js';
import { docBlock } from './guide.js';

/* ---------------------------------------------------------------- realism steps */
export function stepList(P, a, own = { empty: "the build's own list", off: 'off in this build', back: 'As in this build' }) {
  const all = P.meta.realism_steps, base = (P.meta.default_skip || '').split(',').filter(Boolean), order = new Map(all.map((s, i) => [s.id, i]));
  const ids = set => [...set].sort((x, y) => (order.get(x) ?? 999) - (order.get(y) ?? 999)).join(',');
  /** the steps that are off: an empty value is the build's own list, "none" switches every step on */
  const off = () => { const v = String(P.get(a.key) ?? '').trim(); return new Set(v === '' ? base : v === 'none' ? [] : v.split(',').map(x => x.trim())) };
  const write = set => P.put(a.key, ids(set) === ids(new Set(base)) ? '' : ids(set) || 'none');
  const count = h('span.dim.small.num'), dot = h('span.changed-dot', { hidden: true, title: 'changed from the default' }), list = h('div.steps-list', { role: 'group', 'aria-label': 'realism steps' }), sent = h('code.wrap-any');
  let q = '', only = false, match = true, sig = null, hits = all.length;

  const flip = id => e => { const n = off(); e.target.checked ? n.delete(id) : n.add(id); write(n); draw() };
  const about = s => drawer({ title: `Realism step ${s.id}`, width: 640, body: h('div.stack.lg.pg-setup', h('p', s.title), docBlock('realism', s.id)) });
  const row = (s, o) => h('div.step', { class: [o.has(s.id) && 'off', o.has(s.id) !== base.includes(s.id) && 'mod'].filter(Boolean).join(' ') },
    h('label.switch', { title: s.switchable ? '' : 'this step is built in and has no switch' },
      h('input', { type: 'checkbox', checked: !o.has(s.id), disabled: !s.switchable, 'aria-label': `step ${s.id} ${s.title}`, onchange: flip(s.id) })),
    h('code', s.id), h('span.t', s.title || 'no text in the catalogue', base.includes(s.id) && h('span.badge', own.off)), h('span.dim.xs', s.where),
    btn('', () => about(s), { cls: 'ghost sm icon', icon: 'info', label: `documentation of step ${s.id}` }));
  /** draws when something changed; the switch under the cursor keeps it */
  function draw() {
    const now = JSON.stringify([P.get(a.key), q, only]);
    if (now === sig) return;
    sig = now;
    const o = off(), show = all.filter(s => (!q || `${s.id} ${s.title} ${s.where}`.toLowerCase().includes(q)) && (!only || o.has(s.id) !== base.includes(s.id)));
    const top = list.scrollTop, act = list.contains(document.activeElement) && document.activeElement.getAttribute('aria-label');
    hits = show.length;
    count.textContent = `${all.filter(s => !o.has(s.id)).length} of ${all.length} on`;
    sent.textContent = P.get(a.key) === '' ? `${own.empty}, ${base.join(',') || 'nothing is off'}` : `--realismSkip=${P.get(a.key)}`;
    fill(list, show.length ? show.map(s => row(s, o)) : h('p.dim.small', only && !q ? `Every step is ${own.back.replace(/^A/, 'a')}.` : 'No step contains this text.'));
    list.scrollTop = top;
    if (act) { const x = list.querySelector(`[aria-label="${CSS.escape(act)}"]`); if (x) x.focus({ preventScroll: true }) }
  }
  const search = h('input', { type: 'search', placeholder: 'search the steps', 'aria-label': 'search the realism steps', oninput: () => { q = search.value.trim().toLowerCase(); draw() } });
  const box = fold(h('span.row.grow', 'Realism steps', count, dot), h('div.stack',
    h('p.dim.small', `Each step is one correction that brings the simulator closer to real networks. Switch one off to see what it does. ${all.filter(s => !s.switchable).length} steps are built in.`),
    h('div.row', search, h('span.sp'), btn(own.back, () => { write(new Set(base)); draw() }, { cls: 'sm', icon: 'refresh' }), btn('All on', () => { write(new Set()); draw() }, { cls: 'sm' })),
    list, h('div.small.mut', 'Sent to the simulator: ', sent)));
  const me = {
    el: h('div.wide', { dataset: { key: a.key } }, box), arg: a, big: true, error: () => '', changed: () => a.key in P.s.v && P.used(a),
    refresh() { me.el.hidden = !(match && P.shown(a)); dot.hidden = !me.changed(); draw() },
    filter(t, o) {
      const self = !t || 'realism steps switch off skip'.includes(t);
      q = search.value = self ? '' : t; only = o;
      draw();
      match = (self || hits > 0) && (!o || me.changed());
      if (match && (t || o)) box.open = true;
      me.refresh();
      return !me.el.hidden;
    },
    focus() { box.open = true; search.focus({ preventScroll: true }) },
  };
  draw();
  return me;
}

/* ---------------------------------------------------------------- ns-3 log */
/** the levels in the order of this ns-3 (src/core/model/log.h): each one includes those before it */
const LEVELS = [['level_error', 'errors'], ['level_warn', 'errors and warnings'], ['level_info', 'and what happens'],
  ['level_function', 'and every function call'], ['level_logic', 'and the control flow'], ['level_debug', 'and debug lines'], ['level_all', 'everything']];
/** the one value that the core components of meta.ns3_log_all_only understand */
const ALL = ['**', 'all, its only level'];
const PREFIX = '|prefix_time|prefix_node|prefix_func';
/** 'TcpSocketBase=level_info|prefix_func:Simulator=**' -> rows */
const parseLog = v => String(v || '').split(':').filter(Boolean).map(x => { const [c, l = 'level_info'] = x.split('='), p = l.split('|'); return { c, l: p[0], pre: p.includes('prefix_func') } });
/** Starting points that were tried with this build: 15 simulated minutes of 70 sites, rate scale 1000 */
const SUGGEST = [
  { high: false, label: 'Event loop', value: 'DefaultSimulatorImpl=**', title: 'The ns-3 event loop, about two lines per simulated second.' },
  { high: true, label: 'Routing and packets without a route', value: 'GlobalRouteManagerImpl=level_info:Ipv4L3Protocol=level_warn', title: 'Route calculations and packets that find no route: a few hundred lines.' },
  { high: true, label: 'TCP warnings', value: 'TcpSocketBase=level_warn', title: 'What TCP has to correct, a few hundred lines per simulated minute.' },
  { high: true, label: 'TCP in detail', value: 'TcpSocketBase=level_info', title: 'Retransmissions, timeouts and windows of every connection: about 4 MB per simulated minute.' }];

export function logList(P, a) {
  const names = P.meta.ns3_log_components || [], allOnly = P.meta.ns3_log_all_only || [], id = 'ns3log' + Math.random().toString(36).slice(2, 7);
  const list = h('div.stack'), sent = h('code.wrap-any'), loud = h('div.stack'), ideas = h('div.row');
  let rows = parseLog(P.get(a.key)), pre = rows.some(r => r.pre), match = true, said = '';
  /** a core component has the level ** and no other, also in a copied run */
  const fit = r => { if (allOnly.includes(r.c)) r.l = ALL[0] };
  const text = () => rows.filter(r => r.c).map(r => `${r.c}=${r.l}${pre && r.l !== ALL[0] ? PREFIX : ''}`).join(':');
  const wrong = r => !r.c ? 'Choose a component, or remove the line.' : !/^[A-Za-z0-9_*.-]+$/.test(r.c) ? 'Use letters, digits, _ and * only.'
    : names.length && r.c !== '*' && !names.includes(r.c) ? `This build has no component ${r.c}.` : '';
  const state = () => {
    sent.textContent = text() ? 'NS_LOG=' + text() : 'nothing';
    list.querySelectorAll('.err').forEach((e, i) => { e.textContent = wrong(rows[i]); e.hidden = !wrong(rows[i]) });
    const fids = P.plan().fidelities, high = fids.includes('high'), full = rows.some(r => r.c === '*' || /function|logic|debug|all/.test(r.l)), silent = !high && !rows.some(r => allOnly.includes(r.c)), now = JSON.stringify([fids, full, silent]);
    if (now === said) return;
    said = now;
    fill(loud, full && note('warn', 'From the level function on, every call is a line. They fill the 64 MB of a case quickly and slow the run down: choose few components and a short period.'),
      silent && note('warn', 'Low fidelity sends no packets, so these components stay silent. "Event loop" above speaks at every fidelity; TCP, IP and the devices need high fidelity.'));
    fill(ideas, h('span.small.mut', 'Try'), SUGGEST.filter(s => high || !s.high).map(s => btn(s.label, () => { rows = parseLog(s.value); draw(); take() }, { cls: 'sm', title: `${s.title}\n${s.value}` })));
  };
  const take = () => { state(); P.put(a.key, text()); P.touch() };
  const levels = r => {
    const l = allOnly.includes(r.c) ? [ALL] : LEVELS.some(x => x[0] === r.l) ? LEVELS : [...LEVELS, [r.l, r.l]];
    return h('select', { 'aria-label': `level of ${r.c || 'the component'}`, onchange: e => { r.l = e.target.value; take() } }, l.map(([v, t]) => h('option', { value: v, selected: v === r.l }, `${v.replace('level_', '')}: ${t}`)));
  };
  const line = (r, i) => h('div.logrow',
    h('input', {
      type: 'text', list: names.length ? id : null, value: r.c, placeholder: 'component, for example TcpSocketBase', 'aria-label': 'ns-3 component', spellcheck: 'false',
      oninput: e => { const was = allOnly.includes(r.c); r.c = e.target.value.trim(); if (was) r.l = 'level_info'; fit(r); e.target.nextSibling.replaceWith(levels(r)); take() },
    }), levels(r),
    btn('', () => { rows.splice(i, 1); draw(); take() }, { cls: 'ghost sm icon', icon: 'x', label: `remove ${r.c || 'this line'}` }), h('div.err', { role: 'alert', hidden: true }));
  const draw = () => { rows.forEach(fit); fill(list, rows.map(line)); state() };
  const more = () => { rows.push({ c: '', l: 'level_info' }); draw(); P.touch(); const i = list.querySelectorAll('input'); i[i.length - 1].focus() };
  const me = {
    arg: a, big: true, changed: () => a.key in P.s.v && P.used(a),
    el: h('div.wide.stack', { dataset: { key: a.key } }, h('div.small.mut', a.label), list,
      h('div.row', btn('Add a component', more, { cls: 'sm', icon: 'plus' }), h('label.switch.small', { title: 'simulated time and node stand there always' }, h('input', { type: 'checkbox', checked: pre, onchange: e => { pre = e.target.checked; take() } }), 'function name in front of every line'),
        h('span.sp'), h('span.dim.xs', names.length ? `${names.length} components in this build` : 'this image has no list of its components')),
      ideas, loud, h('div.small.mut', 'Sent as: ', sent), h('div.xs.dim', a.help), h('datalist', { id }, names.map(n => h('option', { value: n })))),
    error: () => !P.used(a) ? '' : !rows.length ? 'Add at least one ns-3 component, or switch the log off.' : rows.map(wrong).find(Boolean) || '',
    refresh() {
      me.el.hidden = !(match && P.shown(a));
      state();
      if (text() !== P.get(a.key) && !me.el.contains(document.activeElement) && !me.error()) { rows = parseLog(P.get(a.key)); pre = rows.some(r => r.pre); draw(); if (text() !== P.get(a.key)) P.put(a.key, text()) }
    },
    filter(t, o) {
      match = (!t || `${a.key} ${a.label} ${a.help}`.toLowerCase().includes(t) || names.some(n => n.toLowerCase().includes(t))) && (!o || a.key in P.s.v);
      me.refresh();
      return !me.el.hidden;
    },
    focus() { const i = list.querySelector('input') || me.el.querySelector('button'); if (i) i.focus({ preventScroll: true }) },
  };
  draw();
  return me;
}
