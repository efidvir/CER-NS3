/* The sections built from the catalogue (GET meta, arguments).  Every group is drawn by argGroup() of fields.js; this file puts
   groups that belong together into one section, says in one line what a section holds, and finds problems between fields.
   argSections(P, groups) -> [{id, title, el, fields(), parts, refresh, changed, summary, problems, filter}] */
import { fmt } from '../../core.js';
import { h } from '../../ui.js';
import { argGroup, magnetonGroup } from './fields.js';
import { clockText, epochOf, given, same, seedCount, utcText } from './model.js';

/** Groups of the catalogue that share a section; every other group gets a section of its own, also a new one. */
const TOGETHER = { time: ['Time', ['time', 'faults', 'window']], model: ['Model', ['model']] };
const H = 3600;

/** A value in the words of the form. */
function valueWords(a, v) {
  if (a.type === 'bool') return same(v, true) ? 'on' : 'off';
  if (a.type === 'enum') return ((a.choices || []).find(c => same(c.value, v)) || { label: v }).label;
  return a.format === 'clock' ? clockText(v) : a.format === 'epoch' ? utcText(v) : `${v}${a.unit ? ' ' + a.unit : ''}`;
}
const changedWords = (P, fields) => {
  const c = fields.filter(f => f.changed());
  return !c.length ? 'default values' : c.slice(0, 3).map(f => `${f.arg.label}: ${valueWords(f.arg, P.get(f.arg.key))}`).join(', ') + (c.length > 3 ? ` and ${c.length - 3} more` : '');
};
/** start and end of the analysis window in seconds of the run */
export const win = P => { const a = epochOf(P.get('win_start_utc')) - epochOf(P.get('start_epoch')); return [a, a + P.get('win_hours') * H] };

/* ---------------------------------------------------------------- one line for a closed section, where the values matter more than the changes */
const SUMMARY = {
  time(P) {
    const n = seedCount(P.get('seeds'));
    return `${fmt.num(P.get('sim_hours'), 2)} h, faults ${clockText(P.get('fault_t0'))} to ${clockText(P.get('fault_t1'))}, window ${win(P).map(t => clockText(t)).join(' to ')}${n > 1 ? `, ${n} seeds` : ''}`;
  },
  model(P) {
    const word = k => P.args.has(k) ? valueWords(P.args.get(k), P.get(k)) : '';
    return [word('model'), word('fidelity'), P.get('calib') && word('calib'), P.get('model') === 'realism' && P.get('realism_skip') && 'own realism steps'].filter(Boolean).join(', ');
  },
  run: P => `${P.get('jobs')} parallel ${+P.get('jobs') === 1 ? 'case' : 'cases'}`,
  ns3_log(P) {
    const [a, b] = ['ns3_log_from', 'ns3_log_to'].map(k => P.get(k));
    return same(P.get('ns3_log_on'), true) ? `on: ${P.get('ns3_log_components')}${given(a) || given(b) ? `, ${given(a) ? clockText(a) : 'automatic start'} to ${given(b) ? clockText(b) : 'automatic end'}` : ''}` : 'off';
  },
  magneton: (P, fields) => (P.get('algorithm_version') === 'builtin' ? 'built-in' : P.get('algorithm_version')) + (fields.some(f => f.arg.where === 'algorithm' && f.changed()) ? ', own options' : ''),
};

/* ---------------------------------------------------------------- problems between fields: the server would find them later */
const CROSS = {
  time(P) {
    const out = [], say = (level, key, text) => out.push({ level, text, focus: () => P.openField(key) }), end = P.get('sim_hours') * H, [a, b] = win(P), base = a - P.get('win_baseline_hours') * H;
    const t0 = +P.get('fault_t0'), t1 = +P.get('fault_t1'), auto = P.s.scenarios.length > 0;
    if (auto && t1 <= t0) say('fail', 'fault_t1', 'The automatic faults must end after they start.');
    else if (auto && t0 >= end) say('fail', 'fault_t0', `The automatic faults start after the end of the run (${clockText(end)}).`);
    else if (auto && t1 > end) say('warn', 'fault_t1', 'The automatic faults end after the run.');
    if (a < 0) say('fail', 'win_start_utc', 'The analysis window starts before the run.');
    else if (b > end) say('fail', 'win_hours', `The analysis window ends at ${clockText(b)}, after the run (${clockText(end)}).`);
    else {
      if (base < 0) say('warn', 'win_baseline_hours', `The baseline starts ${fmt.num(-base / H, 2)} h before the run; only the simulated part counts.`);
      const starts = [...(auto ? [['The automatic faults start', t0]] : []), ...P.s.cases.filter(c => P.s.topos.includes(c.topo)).flatMap(c => c.faults.map(f => [`${c.tag} starts`, f.t0]))];
      const far = starts.find(([, t]) => t < a || t >= b);
      if (far) say('warn', 'win_start_utc', `${far[0]} outside the analysis window. Magneton looks only inside it.`);
      else if (auto && t1 > b) say('warn', 'fault_t1', `The automatic faults end at ${clockText(t1)}, the analysis window at ${clockText(b)}. Magneton sees the part before.`);
    }
    return out;
  },
  model(P) {
    const out = [], own = P.get('calib'), used = k => own || ((P.graphs.last(k) || { defaults: {} }).defaults || {}).calib;
    if (P.get('fidelity') !== 'low' && P.s.topos.some(k => (P.topos.get(k) || {}).sites > 150)) out.push({ level: 'warn', text: 'High fidelity on a network of more than 150 sites takes hours per case.', focus: () => P.openField('fidelity') });
    /* IP-10 equipment values that the format check does not know (writer/real_profile_nmdb.json); the check before the run says where */
    if (P.get('validate') === 'fail' && P.s.topos.some(k => used(k) === 'net_c')) {
      out.push({ level: 'warn', text: 'Calibration Network C: cases with IP-10 devices stop in the Insight format check. Set it to "Write to the log only", or choose another calibration.', focus: () => P.openField('validate') });
    }
    return out;
  },
  ns3_log(P) {
    if (!same(P.get('ns3_log_on'), true)) return [];
    const a = P.get('ns3_log_from'), b = P.get('ns3_log_to'), end = P.get('sim_hours') * H, say = (key, text) => [{ level: 'fail', text, focus: () => P.openField(key) }];
    return given(a) && a >= end ? say('ns3_log_from', `The ns-3 log starts after the end of the run (${clockText(end)}).`) : given(a) && given(b) && b <= a ? say('ns3_log_to', 'The ns-3 log must end after it starts.') : [];
  },
  run: P => P.plan().total > 2000 ? [{ level: 'warn', text: `${fmt.int(P.plan().total)} cases are a very long run for one machine.`, focus: () => P.openSection('network') }] : [],
};

/* ---------------------------------------------------------------- the sections */
function argSection(P, id, title, groups) {
  const parts = groups.map(g => ({ g, x: (g.id === 'magneton' ? magnetonGroup : argGroup)(P, g) })), fields = () => parts.flatMap(p => p.x.fields), several = groups.length > 1;
  return {
    id, title, parts, fields, el: h('div.stack.lg', parts.map(p => several ? h('section.stack', h('h3', p.g.title), p.x.el) : p.x.el)),
    refresh() { for (const p of parts) p.x.refresh() },
    changed: () => fields().filter(f => f.changed()).length,
    summary: () => SUMMARY[id] ? SUMMARY[id](P, fields()) : changedWords(P, fields()),
    problems: () => [...fields().filter(f => f.error()).map(f => ({ level: 'fail', text: `${f.arg.label}: ${f.error()}`, focus: () => P.openField(f.arg.key) })), ...(CROSS[id] ? CROSS[id](P) : [])],
    filter: (q, only) => parts.map(p => { const n = p.x.filter(q, only); if (several) p.x.el.parentElement.hidden = !n; return n }).reduce((a, n) => a + n, 0),
  };
}
export function argSections(P, groups) {
  const shared = Object.values(TOGETHER).flatMap(t => t[1]);
  return [...Object.entries(TOGETHER).map(([id, [title, ids]]) => argSection(P, id, title, groups.filter(g => ids.includes(g.id)))),
    ...groups.filter(g => !shared.includes(g.id)).map(g => argSection(P, g.id, g.title, [g]))].filter(s => s.parts.length);
}
