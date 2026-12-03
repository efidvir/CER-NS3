/* The arguments of the catalogue as form fields.  One function draws them all, so a new argument in catalog/arguments.json
   appears by itself; two lists have a picker of their own (lists.js): the realism steps and the ns-3 log components.
   A field is {el, arg, error(), refresh(), changed(), filter(q, only) -> is it shown, focus()}. */
import { link } from '../../core.js';
import { h, fill, field, note, fold } from '../../ui.js';
import { CLOCK_HINT, parseClock, clockText, epochOf, utcText, same, given } from './model.js';
import { stepList, logList } from './lists.js';

/** Values the program counts in seconds, written as people write them. */
const FORMAT = {
  clock: {
    type: 'text', unit: 'hh:mm', out: clockText, in: parseClock, hint: CLOCK_HINT,
  },
  epoch: { type: 'datetime', unit: 'UTC', out: utcText, in: epochOf, hint: 'Write the time as YYYY-MM-DD hh:mm (UTC).' },
};
function limits(a, x, out) {
  if (given(a.min) && x < a.min) return `The earliest time is ${out(a.min)}.`;
  if (given(a.max) && x > a.max) return `The latest time is ${out(a.max)}.`;
  return a.step > 60 && x % a.step ? `Use full ${a.step / 60} minutes.` : '';
}
/** Is it a row of buttons that needs more than one column of the form? */
export function wide(a) {
  const l = (a.choices || []).map(c => String(c.label).length);
  return a.type === 'enum' && l.length <= 4 && l.every(n => n < 22) && l.reduce((w, n) => w + 19 + 6.6 * n, 0) > 176;
}
export const words = a => [a.key, a.label, a.help, a.flag, a.unit, ...(a.choices || []).map(c => c.label)].join(' ').toLowerCase();

function plain(P, a) {
  const F = FORMAT[a.format], out = F ? F.out : x => x, text = words(a), el = h('div.slot', { dataset: { key: a.key }, class: wide(a) && 'wide' }), hint = h('div.hint', { hidden: true });
  const flag = a.flag && h('div.flag', { title: 'where the value goes' }, a.flag.split(' ').map(w => [h('span.nowrap', w), ' ']));
  let f, def, match = true, stored = out(P.get(a.key));
  /** the control; it is made again when its default moves (the analysis window follows the start of the run) */
  const build = () => {
    def = P.default(a);
    const b = !F ? { ...a, default: def } : {
      ...a, type: F.type, unit: F.unit, min: null, max: null, default: def === null ? null : out(def), help: F.help ? F.help(a.help) : a.help,
      check: t => t === '' ? '' : F.in(t) === null ? F.hint : limits(a, F.in(t), out),
    };
    f = field(b, out(P.get(a.key)), v => { if (f.valid()) P.put(a.key, !given(v) ? def : F ? F.in(v) : v); else P.touch() });
    if (a.unavailable) for (const c of f.el.querySelectorAll('input,select,button')) c.disabled = true;
    fill(el, f.el, hint, flag, a.unavailable && note('warn', a.unavailable));
  };
  build();
  const typing = () => el.contains(document.activeElement) && /^(text|number)$/.test(document.activeElement.type);
  /* an empty field means the default, and says so as soon as the cursor leaves it */
  el.addEventListener('focusout', () => { if (!given(f.value()) && given(def)) f.set(out(def)) });
  const me = {
    el, arg: a, error: () => P.used(a) ? f.error() : '', changed: () => a.key in P.s.v && P.used(a),
    refresh() {
      el.hidden = !(match && P.shown(a));
      const t = P.hints[a.key] ? P.hints[a.key]() : '', v = out(P.get(a.key)), moved = !same(v, stored);
      hint.textContent = t; hint.hidden = !t;
      stored = v;
      if (typing()) return;
      if (!same(def, P.default(a))) build();
      if (!same(f.value(), v) && (moved || !f.error())) f.set(v);             // a wrong entry stays with its message until somebody changes it
    },
    filter(q, only) { match = (!q || text.includes(q)) && (!only || a.key in P.s.v); el.classList.toggle('hit', !!q && match); me.refresh(); return !el.hidden },
    focus() { const c = el.querySelector('input,select,button'); if (c) c.focus({ preventScroll: true }) },
  };
  return me;
}
const LISTS = { realism_skip: stepList, ns3_log_components: logList };

/* ---------------------------------------------------------------- a group of the catalogue */
/** -> {el, fields, refresh(), filter(q, only) -> number shown, open(field)}; advanced arguments wait in a fold that names them. */
export function argGroup(P, g) {
  const fields = g.args.map(a => (LISTS[a.key] || plain)(P, a)), adv = fields.filter(f => f.arg.advanced && !f.big), main = fields.filter(f => !f.arg.advanced && !f.big), big = fields.filter(f => f.big);
  const names = h('span.dim.small.ell.more'), box = adv.length ? fold(h('span.row.grow', 'More', names), h('div.form', adv.map(f => f.el))) : null;
  const state = () => {
    if (!box) return;
    const on = adv.filter(f => !f.el.hidden);
    box.hidden = !on.length;
    names.textContent = on.map(f => f.arg.label).join(', ');
  };
  return {
    el: h('div.stack', g.note && h('p.dim.small', g.note), h('div.form', [...main, ...big].map(f => f.el)), box), fields,
    refresh() { for (const f of fields) f.refresh(); state(); if (box && adv.some(f => f.error())) box.open = true },
    filter(q, only) { const n = fields.filter(f => f.filter(q, only)).length; state(); if (box && (q || only) && adv.some(f => !f.el.hidden)) box.open = true; return n },
    open(f) { if (adv.includes(f)) box.open = true },
  };
}

/* ---------------------------------------------------------------- Magneton: the options belong to the chosen version */
export function magnetonGroup(P, g) {
  const own = g.args.filter(a => a.where !== 'algorithm'), el = h('div.stack'), said = h('div.stack');
  let inner = null, shown = null, told = '';
  const build = opts => {
    for (const [k, a] of [...P.args]) if (String(a.path).startsWith('algorithm.options.')) P.args.delete(k);
    for (const a of opts) P.args.set(a.key, { ...a, path: 'algorithm.options.' + a.key });
    inner = argGroup(P, { ...g, note: null, args: [...own, ...opts.map(a => P.args.get(a.key))] });
    fill(el, h('p.dim.small', g.note), said, inner.el);
  };
  /** what will happen with these settings */
  const tell = () => {
    const v = P.get('algorithm_version'), r = P.algos && P.algos.versions.find(x => x.name === v), tests = r && r.tests && r.tests.state !== 'none' ? (r.tests.stale ? 'out of date' : r.tests.state) : 'not run';
    const again = v !== 'builtin' || inner.fields.some(f => f.arg.where === 'algorithm' && f.changed()), who = v === 'builtin' ? 'with these options' : v;
    const text = !again ? 'Every case gets the answer of the built-in Magneton. With other options or another version, a second run follows.'
      : same(P.get('algorithm_auto'), true) ? `After the last case, Magneton ${who} analyses all cases again. The Analyse page compares both answers.`
        : 'The settings are stored. The Analyse page starts the second Magneton run.';
    if (text + v === told) return;
    told = text + v;
    const made = r ? `${v}: made from ${r.base || 'builtin'}, ${r.changed} of ${r.files} files changed, tests ${tests}. ` : `There is no version ${v} in this dashboard. `;
    fill(said, note('info', text, v !== 'builtin' && h('p.mut.small', made, h('a', { href: link('algorithms', { v }) }, 'Open it on the Magneton page'))));
  };
  const load = async () => {
    const v = shown = P.get('algorithm_version');
    try { const d = await P.algorithms(v); if (shown === v) { build(d.options); P.touch() } } catch (e) { told = ''; fill(said, note('warn', `The options of ${v} cannot be read: ${e.message}`)) }
  };
  build(g.args.filter(a => a.where === 'algorithm'));
  if (P.get('algorithm_version') === 'builtin') shown = 'builtin'; else load();
  tell();
  return {
    el, get fields() { return inner.fields },
    refresh() { if (P.get('algorithm_version') !== shown) load(); inner.refresh(); tell() },
    filter: (q, only) => inner.filter(q, only), open: f => inner.open(f),
  };
}
