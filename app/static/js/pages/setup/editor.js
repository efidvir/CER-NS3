/* The editor of one own case: its name and fidelity, its faults with target, parameters and times, the check by the simulator.
   caseEditor(P, ui, c) draws it, caseProblems(P, c) says what is wrong, also while the editor is closed. */
import { fmt } from '../../core.js';
import { h, fill, btn, field, icon, note, seg, spinner } from '../../ui.js';
import { CLOCK_HINT, NAME, RESERVED, uid, free, given, parseTarget, linkTarget, faultString, parseClock, clockText, utcText, epochOf } from './model.js';
import { wide } from './fields.js';
import { win } from './args.js';
import { rename } from './pick.js';
import { about } from './choose.js';
import { targetWords } from './stage.js';

const some = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`;
const runEnd = P => (+P.get('sim_hours') || 24) * 3600;

/* ---------------------------------------------------------------- what can be wrong */
const tagError = (P, c, x) => !x ? 'Give the case a name.'
  : !NAME.test(x) ? 'Use letters, digits, _ and -, starting with a letter or digit, up to 51 characters.'
  : RESERVED.test(x) ? 'This name belongs to the cases of the runner. Choose another one.'
  : P.s.cases.some(y => y !== c && y.topo === c.topo && y.fidelity === c.fidelity && y.tag === x) ? 'Another case of this network has this name.' : '';
const startError = (P, f, v) => v >= runEnd(P) ? `The run ends at ${clockText(runEnd(P))}.` : f.t1 !== null && v >= f.t1 ? 'The start must be before the end.' : '';
const endError = (f, v) => v <= f.t0 ? 'The end must be after the start.' : '';
/** R-1: depth of the fade against the margin of the link, with the limits of size_r1_depth() in make_cases.py -> {weak, text} | null */
function depthWords(P, c, f) {
  const t = parseTarget(f.target) || {}, g = P.graphs.last(c.topo), l = f.id === 'P-1' && t.kind === 'link' && g && g.links.find(x => x.id === t.id), p = (P.scen(f.id) || { params: [] }).params.find(x => x.name === 'depth_db');
  if (!l || !p || !given(l.margin_db)) return null;
  const d = +(given(f.params.depth_db) ? f.params.depth_db : p.default), over = d - l.margin_db, db = x => `${fmt.num(Math.abs(x), 1)} dB`;
  return over <= 0 ? { weak: true, text: `${db(over)} below the fade margin of ${db(l.margin_db)}: the hop keeps its frame, so at most Radio signal degrade appears.` }
    : over < 5 ? { weak: true, text: `${db(over)} above the fade margin of ${db(l.margin_db)}: loss of frame can come and go. 5 dB more are safe.` }
      : { weak: false, text: `${db(over)} above the fade margin of ${db(l.margin_db)}: the hop loses frame.` };
}
function valueError(p, v) {
  if (!given(v) || (p.type !== 'number' && p.type !== 'int')) return '';
  return Number.isNaN(+v) ? 'Enter a number.' : given(p.min) && +v < p.min && String(v) !== String(p.default) ? `The smallest value is ${p.min}.` : given(p.max) && +v > p.max ? `The largest value is ${p.max}.` : '';
}
/** [{level, text, at}]; at = data-at of the field in the editor */
export function caseProblems(P, c) {
  const out = [], say = (level, text, at) => out.push({ level, text, at: `case.${c.key}.${at}` }), tag = tagError(P, c, c.tag), a = P.answer(c), end = runEnd(P), [w0, w1] = win(P);
  if (tag) say('fail', `${c.tag || 'Own case'}: ${tag}`, 'tag');
  for (const f of c.faults) {
    const s = P.scen(f.id), why = s ? P.blocked(s) : `This simulator has no scenario ${f.id}.`, e0 = startError(P, f, f.t0), e1 = f.t1 === null ? '' : endError(f, f.t1), typed = (f.clocks || []).find(x => !x.el.hidden && x.error());
    const who = `${P.label(f.id)} on ${f.target}`, runs = `${who} runs from ${clockText(f.t0)} to ${f.t1 === null ? 'the end' : clockText(f.t1)}`, weak = depthWords(P, c, f), bad = s ? s.params.filter(p => valueError(p, f.params[p.name])) : [];
    if (why) say('fail', `${who}: ${why}`, `${f.key}.t0`);
    if (f.t0 >= end) say('fail', `${runs}, the run ends at ${clockText(end)}.`, `${f.key}.t0`);
    else if (e0 || e1) say('fail', `${who}: ${e1 || e0}`, `${f.key}.${e1 ? 't1' : 't0'}`); else if (typed) say('fail', `${who}: ${typed.error()}`, `${f.key}.${typed.arg.key}`);
    else if (f.t1 !== null && f.t1 > end) say('warn', `${runs}, the run ends at ${clockText(end)}.`, `${f.key}.t1`);
    else if (f.t1 !== null && f.t1 > w1 && f.t0 >= w0 && f.t0 < w1) say('warn', `${runs}, the analysis window ends at ${clockText(w1)}. Magneton sees the part before.`, `${f.key}.t1`);
    for (const p of bad) say('fail', `${who}: ${p.label}: ${valueError(p, f.params[p.name])}`, `${f.key}.${p.name}`);
    if (weak && weak.weak && !bad.length) say('warn', `${who}: the fade is ${weak.text}`, `${f.key}.depth_db`);
  }
  if (a && !a.ok && !a.error) say('fail', `${c.tag}: the simulator refuses the fault.`, 'answer');
  return out;
}

/* ---------------------------------------------------------------- one fault */
function faultBox(P, ui, c, f) {
  const s = P.scen(f.id), t = parseTarget(f.target) || {}, g = P.graphs.last(c.topo), l = t.kind === 'link' && g && g.links.find(x => x.id === t.id);
  /* ends: in some scenarios the order of the two ends of a link means something */
  const ord = t.kind === 'link' && s && s.ends, at = k => `case.${c.key}.${f.key}.${k}`;
  const move = target => { f.target = target; rename(P, c); P.changed('cases'); ui.draw(true) };
  const carrier = l && l.carriers > 1 && s && s.targets.includes('carrier') ? field({ key: 'carrier', label: 'Carrier', type: 'enum', default: '', help: `The link has ${l.carriers} carriers.`,
    choices: [{ value: '', label: 'All' }, ...Array.from({ length: l.carriers }, (_, i) => ({ value: String(i + 1), label: String(i + 1) }))] }, t.carrier ? String(t.carrier) : '', v => move(linkTarget(t.a, t.b, v))) : null;
  const params = (s ? s.params : []).map(p => {
    const why = (f.why || {})[p.name], drawn = String(p.default) === '-1' && 'The default -1 lets the simulator draw the value.';
    const a = { ...p, key: p.name, help: [`${p.name}: ${p.help || 'no description in the catalogue'}`, drawn, why && given(f.params[p.name]) && `Set to ${why}.`].filter(Boolean).join(' ') };
    const x = field(a, given(f.params[p.name]) ? f.params[p.name] : p.default, v => {
      if (!given(v) || String(v) === String(p.default)) delete f.params[p.name]; else f.params[p.name] = v;
      if (f.why) delete f.why[p.name];
      P.changed('cases');
    });
    x.el.dataset.at = at(p.name);
    x.el.classList.add('param', ...(wide(a) ? ['wide'] : []));
    if (p.name === 'depth_db' && f.id === 'P-1') {
      const hint = h('div.hint', { 'aria-live': 'polite' }), refresh = () => { const w = depthWords(P, c, f); hint.textContent = w ? w.text : ''; hint.hidden = !w || !x.valid(); hint.classList.toggle('weak', !!w && w.weak) };
      x.el.append(hint);
      ui.live.push(refresh); refresh();
    }
    return x;
  });
  const clock = (key, label, check) => {
    const utc = h('div.help.num'), def = clockText(P.get(key === 't0' ? 'fault_t0' : 'fault_t1'));
    const a = { key, label, unit: 'hh:mm', type: 'text', default: def, required: true, check: v => parseClock(v) === null ? CLOCK_HINT : check(parseClock(v)) };
    const x = field(a, clockText(f[key]), v => { const z = parseClock(v); if (z === null) return P.touch(); f[key] = z; P.changed('times') });
    x.el.append(utc);
    x.el.dataset.at = at(key);
    let was = f[key];
    const refresh = () => {
      const moved = was !== f[key];
      was = f[key];
      x.el.hidden = f[key] === null;
      utc.textContent = f[key] === null ? '' : `${utcText((epochOf(P.get('start_epoch')) || 0) + f[key])} UTC`;
      const away = !x.el.contains(document.activeElement), off = parseClock(x.value()) !== f[key];
      if (f[key] !== null && away && off && (moved || !x.error())) x.set(clockText(f[key]));
      else if (!!x.error() !== x.el.classList.contains('bad')) x.set(x.value());          // the other time or the length of the run changed
      x.el.querySelector('input').setAttribute('aria-invalid', String(!!x.error()));
    };
    ui.live.push(refresh); refresh();
    return x;
  };
  const t0 = clock('t0', 'Start', v => startError(P, f, v)), t1 = clock('t1', 'End', v => endError(f, v));
  Object.defineProperty(f, 'clocks', { value: [t0, t1], enumerable: false, configurable: true });      // not part of the draft
  const open = h('input', { type: 'checkbox', checked: f.t1 === null, onchange: e => { f.t1 = e.target.checked ? null : Math.min(runEnd(P), f.t0 + 10800); P.changed('times') } });
  const drop = () => { c.faults.splice(c.faults.indexOf(f), 1); rename(P, c); P.changed('cases'); ui.draw(true) };
  return h('div.fault',
    h('div.row.fault-head', h('span.chip.fa', P.label(f.id)), h('b', s ? s.title : f.id), h('span.sp'),
      s && btn('', () => about(P, ui, s), { cls: 'ghost sm icon', icon: 'info', label: `about ${s.label}` }),
      c.faults.length > 1 && btn('', drop, { cls: 'ghost sm icon', icon: 'x', label: `remove ${P.label(f.id)} from this case` })),
    h('div.target', icon({ link: 'wave', group: 'box' }[t.kind] || 'antenna', 16), h('b.mono', f.target), h('div.small.mut', targetWords(f.target, g), ord && h('div', `${ord[0]} site ${t.a}, ${ord[1]} site ${t.b}`)),
      h('div.row', ord && btn('Swap the ends', () => move(linkTarget(t.b, t.a, t.carrier)), { cls: 'sm', icon: 'refresh', title: 'write the target in the other direction' }),
        btn('Move on the map', () => ui.start(f.id, { caseKey: c.key, faultKey: f.key }), { cls: 'sm', icon: 'target' }))),
    h('div.form', carrier && carrier.el, params.map(x => x.el)),
    h('div.form', t0.el, t1.el, h('div.field', h('div.lab', 'Open end'), h('div.ctl', h('label.switch', open, h('span.small', 'to the end of the run'))))));
}

/* ---------------------------------------------------------------- the simulator's answer */
function answerOf(P, t) {
  const roots = [...t.root_links.map(l => 'link ' + l), ...t.root_nodes.slice(0, 12).map(n => 'site ' + n), t.root_nodes.length > 12 && `and ${t.root_nodes.length - 12} more sites`].filter(Boolean);
  const hit = [t.affected_nodes.length && some(t.affected_nodes.length, 'site'), t.affected_links.length && some(t.affected_links.length, 'link')].filter(Boolean);
  return h('div.answer', h('span.chip.fa', t.label), h('span', h('b', 'Root cause: '), roots.join(', ') || 'none, nothing fails'),
    h('span.mut', hit.length ? `Affected: ${hit.join(' and ')}` : 'No other element is affected.'),
    roots.length > 0 && h('button.chip', { type: 'button', onclick: () => P.stage.fit(t) }, icon('target', 11), 'zoom to it'), (t.notes || []).length > 0 && h('span.mut.xs', t.notes.join(' ')));
}
function answer(P, c) {
  const a = P.answer(c);
  if (P.checking.has(c.key)) return spinner('the simulator runs 15 minutes of this network with the fault');
  if (!a) return P.checked.has(c.key) ? note('info', 'The fault or the model changed since the last check.') : null;
  if (a.ok) return note('ok', h('p', `${a.message} (${fmt.dur(a.seconds)})`), a.truth.map(t => answerOf(P, t)));
  return note('fail', h('p', `${a.error ? 'The check did not run' : 'The simulator refuses it'}: ${a.message}`), h('p.mut', a.error ? 'Check again in a moment.' : 'Change the fault, its parameters or its target.'));
}

export function caseEditor(P, ui, c) {
  const arg = { key: 'tag', label: 'Name of the case', type: 'text', default: '', required: true, help: 'Letters, digits, _ and -. It becomes part of the case id.', check: x => tagError(P, c, x) };
  const tag = field(arg, c.tag, v => { c.tag = v; c.auto = false; P.changed('tag') });
  const said = h('div.stack', { dataset: { at: `case.${c.key}.answer` } }), text = h('code.wrap-any');
  const refresh = () => {
    text.textContent = c.faults.map(faultString).join(',');
    fill(said, answer(P, c));
    if (tag.value() !== c.tag && !tag.el.contains(document.activeElement)) tag.set(c.tag);
  };
  ui.live.push(refresh); refresh();
  tag.el.dataset.at = `case.${c.key}.tag`;
  tag.el.classList.add('nodef');
  const fid = seg({
    label: 'fidelity of this case', value: c.fidelity, items: [{ value: 'low', label: 'Low', title: 'fluid flows, fast' }, { value: 'high', label: 'High', title: 'ns-3 packets, many times longer' }],
    onChange: v => { c.fidelity = v; P.changed('cases') },
  });
  const copy = () => {
    const taken = x => P.s.cases.some(y => y.topo === c.topo && y.tag === x);
    const n = { ...c, key: uid(), auto: false, tag: free(c.tag.slice(0, 44), taken), faults: c.faults.map(f => ({ ...f, key: uid(), params: { ...f.params } })) };
    P.s.cases.splice(P.s.cases.indexOf(c) + 1, 0, n);
    P.sel = n.key;
    P.changed('cases');
    ui.draw(true);
    ui.focusCase(n.key, true);
  };
  return h('div.case-body',
    h('div.form', tag.el, h('div.field', h('div.lab', 'Traffic simulation'), h('div.ctl', fid), h('div.help', 'High sends packets through ns-3 and takes many times longer.'))),
    c.faults.map(f => faultBox(P, ui, c, f)),
    h('div.row',
      btn(c.faults.length > 1 ? 'Check these faults' : 'Check this fault', () => P.check(c),
        { cls: 'pri sm', icon: 'check', title: 'A 15-minute simulator run with this fault: is it valid, where is the root cause, what is affected?' }),
      btn('Add a fault', () => ui.addTo(c), { cls: 'sm', icon: 'plus', title: 'one more fault in this case' }), h('span.sp'),
      btn('Copy', copy, { cls: 'sm', icon: 'copy' }), btn('Remove', () => ui.drop(c), { cls: 'sm', icon: 'trash' })),
    said, h('div.small.dim', 'For the simulator: ', text));
}
