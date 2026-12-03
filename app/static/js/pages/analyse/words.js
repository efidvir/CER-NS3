/* Texts and small rules that the views of the page "Analyse" share: names of runs, protocols and arms, the fault in words,
   the judgement of an answer, shares with their counts.  Nothing here asks the server or draws. */
import { fmt, state, DASH } from '../../core.js';

/* ---------------------------------------------------------------- numbers and times */
export const plural = (n, one, many) => `${fmt.int(n)} ${n === 1 ? one : many || one + 's'}`;
/** fmt.dur without empty parts: "24 h", "3 min", "1 h 05 min" */
export const dur = s => fmt.dur(s).replace(/ 00 (min|s)$/, '');
export const clockSpan = (a, b) => `${fmt.clock(a, false)} to ${b === null || b === undefined ? 'the end' : fmt.clock(b, false)}`;
export const median = a => {
  const s = [...a].sort((x, y) => x - y), m = s.length >> 1;
  return !s.length ? null : s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};
/** n stays next to every share: "13 % (1 of 8)" */
export const shareText = s => !s || !s.n ? DASH : `${fmt.pct(s.share)} (${s.k} of ${s.n})`;
export const intervalText = s => !s || !s.n ? '' : `95 % interval ${fmt.pct(s.lo)} to ${fmt.pct(s.hi)}`;

/* ---------------------------------------------------------------- runs, protocols, arms */
/** name of the answers that Magneton gave while the cases ran */
export const BUILTIN = 'built-in';
/** name of a run and what was different in it: version and changed options */
export function runTitle(run) {
  if (run === BUILTIN) return 'Built-in, during the run';
  const r = ((state.exp || {}).magneton_runs || []).find(x => x.run === run) || {};
  const what = [r.version && r.version !== 'builtin' && !run.includes(r.version) && r.version, ...Object.entries(r.options_set || {}).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`)].filter(Boolean);
  return what.length ? `${run} (${what.join(', ')})` : run;
}
/** The run that counts as the answer of the experiment: the pages open with it */
export const ownRun = () => ((state.exp || {}).answer || {}).run || BUILTIN;

export const ARMS = {
  magneton: { label: 'Standard', text: 'The shared symptom model of the project (the published one knows packet loss only).' },
  magneton_insight: { label: 'With Insight types', text: 'The same method with the extra alarm types of Insight in its symptom model.' },
};
export const armTitle = a => (ARMS[a] || { label: a }).label;

/** label, and the band of GET case times that Magneton reads; the protocols with "codes" exist with the original alarm layer */
const PROTOCOLS = {
  window: { label: 'Window', band: 'win' }, onset: { label: 'Onset', band: 'onset' },
  window_orig: { label: 'Window + codes', band: 'win', codes: true }, onset_orig: { label: 'Onset + codes', band: 'onset', codes: true },
};
const ONSET = 'It uses the known start of the fault, which nobody has in the field. It is usually easier, and worse for faults that act later than 15 minutes or whose alarms reach the management system later.';
const protocol = p => PROTOCOLS[p] || PROTOCOLS.window;
export const protoTitle = p => (PROTOCOLS[p] || { label: p }).label;
export const bandOf = (p, times) => times && times[protocol(p).band];
/** What the protocol means; times = GET case times, without them the sentence has no clock times */
export function protoText(p, times) {
  const x = protocol(p), b = bandOf(p, times), here = b ? `, here ${clockSpan(b[0], b[1])} (${dur(b[1] - b[0])})` : '';
  return (x.band === 'onset'
    ? `Onset: Magneton reads only the alarms that reached the management system in the first 15 minutes after the start of the fault${here}. ${ONSET}`
    : `Window: Magneton reads every alarm that reached the management system in the analysis window${here}, without knowing when the fault began${x.codes ? '.' : ', as an operator would.'}`)
    + (x.codes ? ' The alarm codes of the original simulator are added to the input.' : '');
}

/** stages of a case as status.json names them; the Magneton stage has one entry per protocol and arm */
const STAGES = { sim: 'ns-3', writer: 'Insight writer', validate: 'format check', orig_alarms: 'original alarms', translator: 'translator', translator_orig: 'translator 2', archive: 'archive' };
export const stageTitle = k => STAGES[k] || (k.startsWith('magneton') ? 'Magneton' : k);
/** stages of the experiment at the start of a sentence: "The simulation is running." */
export const jobTitle = k => ({ cases: 'The list of cases', check: 'The check', run: 'The simulation', magneton: 'Magneton', dataset: 'The dataset', report: 'The report' }[k] || `The stage "${k}"`);

/* ---------------------------------------------------------------- the fault */
export const scenario = id => ((state.meta || {}).scenarios || []).find(s => s.id === id) || null;
export const faultTitle = t => `${t.label || fmt.scen(t.id)} ${(scenario(t.id) || {}).title || ''}`.trim();
/** 'depth 40 dB, ramp 120 s': depth_db and ramp_s with the units of the catalogue */
export function paramText(t) {
  const known = (scenario(t.id) || {}).params || [];
  return Object.entries(t.params || {}).filter(([, v]) => v !== '' && v !== null).map(([k, v]) => {
    const unit = (known.find(x => x.name === k) || {}).unit, name = unit ? k.replace(/_(db|dbm|s|ms|km|kmh|mbps|pct)$/, '') : k;
    return `${name.replace(/_/g, ' ')} ${typeof v === 'number' ? +v.toPrecision(4) : v}${unit && unit !== name ? ' ' + unit : ''}`;
  }).join(', ');
}
/** where a fault sits, with names: 'S0011 to S0012 (link 11-12)', 'S0003 (site 3)', 'group p4' */
export function place(target, graph) {
  const x = String(target ?? ''), name = id => ((graph && graph.nodes.find(n => n.id === +id)) || { name: 'site ' + id }).name;
  const m = /^(\d+)-(\d+)(?:#(\d+))?$/.exec(x);
  if (m) return `${name(m[1])} to ${name(m[2])} (link ${m[1]}-${m[2]}${m[3] ? ', carrier ' + m[3] : ''})`;
  return /^\d+$/.test(x) ? `${name(x)} (site ${x})` : x.startsWith('g:') ? 'group ' + x.slice(2) : x || 'no target';
}
/** Why a case has no results, by its state */
export const whyEmpty = st => ({
  failed: 'The case failed before this was ready.', running: 'The case is running. This appears when its simulation has ended.',
  interrupted: 'The run of this case was interrupted.', stopped: 'The run of this case was stopped.',
}[st] || 'The case has not run yet.');

/* ---------------------------------------------------------------- the answer */
/** Root sites of one fault, counted as the score does: a root link stands for both ends, except for the weather field R-14,
    whose root is its centre. */
export const rootSites = f => [...new Set([...(f.root_nodes || []), ...(f.id === 'P-14' ? [] : (f.root_links || []).flatMap(l => l.split('-').map(Number)))])];
/** Place of every fault that has a root: [{name: 'R-1', rank: best place of its root sites, null = not ranked, late: it began after
    the end of the input}] */
export function faultPlaces(m, truth, times) {
  const l = (truth || []).filter(f => rootSites(f).length), twice = f => l.filter(x => x.label === f.label).length > 1, end = bandOf(m.protocol, times);
  return l.map(f => {
    const own = new Set(rootSites(f)), r = m.ranking.find(x => own.has(x.node));
    return { name: twice(f) ? `${f.label} ${f.target}` : f.label, rank: r ? r.rank : null, late: !!end && f.t0 >= end[1] };
  });
}
/** Other sites with the same score as a ranked one: their order is the order of the site numbers. */
export const ties = (m, r) => m.ranking.filter(x => x !== r && Math.abs(x.score - r.score) < 1e-6);

/** why an answer is empty: text of its notes -> sentence */
const EMPTY = [['no conflicts', 'No site reached the error that makes it a conflict, so Magneton names nobody.'],
  ['no minimal hitting set', 'Inside its limits the search found no set of sites that explains every conflict, so Magneton names nobody.'],
  ['scored zero likelihood', 'Every diagnosis got the likelihood 0, so Magneton names nobody.'], ['no VPN service paths', 'The input has no service paths, so Magneton names nobody.']];
const STATUS = {
  crashed: 'The run ended with an error.',
  timeout: 'The run needed more time than allowed.', missing: 'There is no result file for this run.',
};
export const statusText = m => (m.status === 'degenerate' && (EMPTY.find(x => (m.notes || '').includes(x[0])) || [0, 'Magneton names nobody.'])[1]) || STATUS[m.status] || (m.status === 'ok' ? '' : `Status: ${m.status}`);
export const found = m => m.status === 'ok' && m.rank !== null && m.rank !== undefined && m.rank <= m.universe;
export const rankText = m => !m ? DASH : m.status && m.status !== 'ok' ? 'no answer' : fmt.rank(m.rank, m.universe);
/** The judgement of one answer: {st: state word of pill(), word, text, tip}.  With several faults every one of them counts; times =
    GET case times, to name the ones that began after the input had ended. */
export function judge(m, label, truth, times) {
  if (!m) return { st: 'waiting', word: 'No answer yet', text: 'Magneton has not run on this case' };
  if (!label || !label.scoreable) return { st: 'info', word: 'Nothing to find', text: 'No fault with a root cause: every name comes from the background' };
  if (m.status !== 'ok') return { st: 'fail', word: m.status === 'degenerate' ? 'No answer' : m.status[0].toUpperCase() + m.status.slice(1), text: statusText(m) };
  if (m.rank === null || m.rank === undefined) return { st: 'info', word: 'Not scored', text: 'The true root cause is not known yet' };
  const of = fmt.int(m.universe);
  if (!found(m)) return { st: 'fail', word: 'Missed', text: `True root cause not ranked (${fmt.int(m.ranking.length)} of ${of} sites are)` };
  const all = faultPlaces(m, truth, times), hit = all.filter(f => f.rank !== null), several = all.length > 1;
  const each = all.map(f => `${f.name} ${f.rank === null ? 'not ranked' : 'place ' + f.rank}${several && f.late ? ` (it began after the end of the input ${protoTitle(m.protocol)})` : ''}`).join(', ');
  const tip = several ? `The place of each fault among ${of} sites. The score counts the best of them, place ${m.rank}.` : null;
  if (hit.length < all.length) return { st: 'warn', word: `${hit.length} of ${all.length} faults found`, text: each, tip };
  /* two faults cannot share the first place: the later one decides */
  const worst = Math.max(m.rank, ...hit.map(f => f.rank)), n = label.root_nodes.length, r = m.ranking[m.rank - 1];
  const same = r && !several ? ties(m, r).filter(x => !label.root_nodes.includes(x.node)).length : 0;
  const text = several ? each : `True root cause on place ${m.rank} of ${of}${n > 1 ? `, the best of ${n} root sites` : ''}`
    + (same ? `, with the same score as ${plural(same, 'other site')} (inside a tie the site number decides)` : '');
  const is = (st, word) => ({ st, word, text, tip });
  if (worst <= Math.max(1, all.length)) return same ? is('warn', 'Right, with a tie') : is('ok', 'Right');
  return worst <= 3 ? is('warn', 'Close') : worst <= 10 ? is('warn', 'In the top ten') : is('fail', 'Place ' + worst);
}
/** Classes of the rank of the true root from good to bad, with the colours of the rank matrix */
export const CLASSES = [
  { id: 'r1', label: 'first place', color: '--q6', test: r => r.rank === 1 }, { id: 'r3', label: 'place 2 or 3', color: '--q5', test: r => r.rank <= 3 },
  { id: 'r10', label: 'place 4 to 10', color: '--q4', test: r => r.rank <= 10 }, { id: 'rx', label: 'lower place', color: '--q2', test: r => r.rank <= r.universe },
  { id: 'r0', label: 'not ranked', color: '--d0', test: r => r.status === 'ok' }, { id: 'rn', label: 'no answer', color: '--other', test: () => true },
];
export const classOf = r => r.status !== 'ok' ? CLASSES[5] : CLASSES.find(c => c.test(r));

/* ---------------------------------------------------------------- alarms */
export const SEVERITIES = ['CRITICAL', 'MAJOR', 'MINOR', 'WARNING', 'INDETERMINATE'];
/** the worse of two severities */
export const worse = (a, b) => { const i = x => (SEVERITIES.indexOf(x) + 1) || 9; return i(a) <= i(b) ? a : b };
export const sevToken = s => ({ CRITICAL: '--crit', MAJOR: '--major', MINOR: '--minor', WARNING: '--sev-warning' }[s] || '--sev-none');
export const sevWord = s => s ? s[0] + s.slice(1).toLowerCase() : 'unknown';
