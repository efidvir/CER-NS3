/* Check (DESIGN.md 9.2): what this experiment will do, whether it is valid, which settings and files it uses.
   Order: fault strings and times, what is known about a case and its network on the map, case editor, verdict and progress,
   list of checks, tabs (settings, input files, commands, cases, log; their bar stays in view below the verdict), the page.
   Data: GET exp/<name> (cases, stages, planned truth), GET exp/<name>/check, the stream for logs.  Unsaved changes of the case
   list stay in DRAFTS until they are saved or discarded, also when another page is opened. */
import { api, apiUrl, bus, exp, state, fmt, link, go, setQuery, stream, caseParts, caseLabel, loadExp, DASH } from '../core.js';
import { h, add, fill, icon, panel, pill, btn, linkBtn, note, spinner, emptyState, fold, seg, tabs, table, field, toast, guard, drawer, confirmBox, tip, kv, fileLink, codeView, splitter } from '../ui.js';
import { sketch } from '../map.js';
import { netPanel, rootLinks } from '../parts/netpanel.js';
import { timeline } from '../parts/timeline.js';
import { logConsole } from '../parts/console.js';
import { failureText } from '../parts/failure.js';
import { stepList } from './setup/lists.js';

const DRAFTS = new Map();
const NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,50}$/;
const STAGES = { cases: 'case list', check: 'check', run: 'simulation', magneton: 'Magneton', dataset: 'dataset', report: 'reports' };
const DOING = { cases: 'The case list is being built', check: 'The check runs', run: 'The simulation runs', magneton: 'Magneton runs', dataset: 'The dataset is being built', report: 'The reports are being built' };
/** columns of cases.csv that the server lets us change */
const COLS = ['case_id', 'faults', 'fidelity', 'rate_scale', 'sim_hours', 'seed', 'background', 'start_epoch', 'calib_pop', 'win_start_utc', 'win_hours', 'win_baseline_hours', 'keep_insight', 'realism_skip'];
const many = (n, one, more = one + 's') => `${fmt.int(n)} ${n === 1 ? one : more}`;
const errBox = e => note('fail', String(e && e.message || e));
const same = (a, b) => String(a ?? '') === String(b ?? '');

/* ---------------------------------------------------------------- fault strings and times */
/** 'P-1:11-12:depth_db=40@50400:61200,...' -> [{id, target, params, t0, t1|null}]: the grammar of ParseFaults() in mw-unified.cc.
    Throws a sentence that says what to write. */
export function parseFaults(text) {
  return String(text || '').split(',').map(x => x.trim()).filter(Boolean).map(x => {
    const at = x.lastIndexOf('@'), time = /^(\d+(?:\.\d+)?)(?::(\d+(?:\.\d+)?))?$/.exec(x.slice(at + 1).trim());
    if (at < 0 || !time) throw Error(`${x}: end it with @start:end in seconds, for example @50400:61200.`);
    const left = x.slice(0, at), c = left.indexOf(':'), rest = left.slice(c + 1), p = rest.indexOf(':', rest.startsWith('g:') ? 2 : 0);
    if (c < 1 || !rest) throw Error(`${x}: start it with the scenario and its target, for example P-1:11-12.`);
    const params = (p < 0 ? '' : rest.slice(p + 1)).split(';').map(y => y.trim()).filter(Boolean).map(y => {
      if (!/^\w+\s*=/.test(y)) throw Error(`${x}: write ${y} as name=value.`);
      return [y.slice(0, y.indexOf('=')).trim(), y.slice(y.indexOf('=') + 1).trim()];
    });
    return { id: left.slice(0, c), target: p < 0 ? rest : rest.slice(0, p), params: Object.fromEntries(params), t0: +time[1], t1: time[2] === undefined ? null : +time[2] };
  });
}
export const faultString = list => list.map(f => {
  const p = Object.entries(f.params).filter(([, v]) => v !== null && v !== undefined && v !== '');
  return `${f.id}:${f.target}${p.length ? ':' + p.map(([k, v]) => `${k}=${v}`).join(';') : ''}@${f.t0}${f.t1 === null ? '' : ':' + f.t1}`;
}).join(',');
const faultsOf = c => { try { return parseFaults(c.faults) } catch (e) { return [] } };
/** 'hh:mm[:ss]', '+1d hh:mm' or a number of seconds -> seconds from the start; null for anything else */
const seconds = s => {
  const m = /^(?:\+?(\d+)\s*d\s+)?(\d{1,3}):([0-5]\d)(?::([0-5]\d))?$/.exec(String(s).trim());
  return m ? (+m[1] || 0) * 86400 + m[2] * 3600 + m[3] * 60 + (+m[4] || 0) : /^\d+(\.\d+)?$/.test(String(s).trim()) ? +s : null;
};
const clock = t => t === null || t === undefined ? 'the end' : t === 86400 ? '24:00' : fmt.clock(t, t % 60 !== 0);
const epochOf = utc => Date.parse(String(utc).trim().replace(' ', 'T').slice(0, 16) + ':00Z') / 1000;
/** Length, start and time bands of a case for the day ruler; the onset slice is the 15 minutes after the fault start (run_case.py). */
export function caseTimes(c) {
  const simS = (+c.sim_hours || 24) * 3600, e0 = +c.start_epoch, w0 = epochOf(c.win_start_utc) - e0, t0 = Math.min(...faultsOf(c).map(f => f.t0), Infinity);
  return { simS, startEpoch: e0, bands: { baseline: [Math.max(0, w0 - c.win_baseline_hours * 3600), w0], window: [w0, w0 + c.win_hours * 3600], ...(t0 < Infinity ? { onset: [t0, t0 + 900] } : {}) } };
}

/** Rows for the map while there is no case list: the networks of the experiment with the faults that were placed by hand. */
function plannedRows(cfg) {
  const a = cfg.args || {}, e0 = +a.start_epoch || 1893888000;
  return cfg.topos.flatMap(k => {
    const [set, topo] = k.split('/'), own = (cfg.custom_cases || []).filter(c => c.topo === k), row = { virtual: true, set, topo, fidelity: 'low', sim_hours: a.sim_hours || 24, start_epoch: e0, win_start_utc: a.win_start_utc || fmt.utc(e0 + 43200, false), win_hours: a.win_hours || 6, win_baseline_hours: a.win_baseline_hours || 12, seed: a.seed ?? '', calib_pop: a.calib ?? '', state: 'waiting', faults: '', preview: [] };
    return own.length ? own.map(c => ({ ...row, case_id: `${k}/${c.fidelity || 'low'}/${c.tag}`, faults: faultString(c.faults.map(f => ({ ...f, params: f.params || {}, t1: f.t1 ?? null }))) })) : [{ ...row, case_id: k + '/low/BASE' }];
  });
}

/* ---------------------------------------------------------------- what is known about a case */
const scen = id => state.meta.scenarios.find(s => s.id === id);
const argOf = key => state.meta.arguments.flatMap(g => g.args).find(a => a.key === key) || { key, label: key };
const idsOf = text => String(text || '').split(',').map(x => x.trim()).filter(Boolean);
/** The realism steps that are off in a case: run_case.py joins the list of the experiment and the one of the case.  Both empty: the build's own list. */
const skipOf = (P, c) => [...new Set([...idsOf(P.exp.config.realism_skip), ...idsOf(c.realism_skip)])].join(',');
/** Realism steps that this case alone switches off, in words, or ''. */
const ownSteps = (P, c) => { const all = [...idsOf(P.exp.config.realism_skip), ...idsOf(state.meta.default_skip)], l = idsOf(c.realism_skip).filter(x => x !== 'none' && !all.includes(x)); return l.length ? `; without realism step ${l.join(', ')}` : '' };
const simOf = (P, c) => ({ model: P.exp.config.model, seed: c.seed, calib: c.calib_pop, realism_skip: skipOf(P, c) });
/** Graph of the case's network.  The probe (15 simulated minutes without a fault, kept by the server) adds management tree and levels. */
const GRAPHS = new Map();
function graphOf(P, c, probe) {
  const q = { set: c.set, name: c.topo, ...(probe ? { probe: 1, ...simOf(P, c) } : {}) }, k = JSON.stringify(q);
  if (!GRAPHS.has(k)) GRAPHS.set(k, api.get('topology', q).catch(e => { GRAPHS.delete(k); throw e }));
  return GRAPHS.get(k);
}
/** Elements that a target names, from the graph's groups for g:<group> */
function elements(target, g) {
  const m = /^(\d+)-(\d+)/.exec(target), k = target.slice(2);
  if (m) return { nodes: [], links: [`${Math.min(m[1], m[2])}-${Math.max(m[1], m[2])}`] };
  if (target.startsWith('g:')) return { links: [], nodes: !g ? [] : k === 'all' ? g.nodes.map(n => n.id) : g.groups.mgmt[k] || g.groups.power[k] || [] };
  return { nodes: /^\d+$/.test(target) ? [+target] : [], links: [] };
}
const siteName = (g, id) => ((g && g.nodes.find(n => n.id === +id)) || { name: 'site ' + id }).name;
function place(target, g) {
  const m = /^(\d+)-(\d+)(?:#(\d+))?$/.exec(target), e = elements(target, g), known = !g || (e.links.length ? g.links.some(l => l.id === e.links[0]) : g.nodes.some(n => e.nodes.includes(n.id)));
  if (!known) return `${target}, which this network does not have`;
  if (m) return `link ${m[1]}-${m[2]}${m[3] ? ', carrier ' + m[3] : ''} (${siteName(g, m[1])} to ${siteName(g, m[2])})`;
  return /^\d+$/.test(target) ? `site ${target} (${siteName(g, target)})` : target.startsWith('g:') ? `group ${target.slice(2)} (${many(e.nodes.length, 'site')})` : target || 'no target';
}
const truthOfFile = list => list.filter(e => e.id !== 'BG').map(e => ({ id: e.id, label: fmt.scen(e.id), spec: e.spec, target: e.target, params: e.params || {}, t0: e.t0, t1: e.t1, root_nodes: e.root_ne_ids || [], root_links: e.root_link_ids || [], affected_nodes: e.affected_ne_ids || [], affected_links: e.affected_link_ids || [], notes: e.notes || [] }));
/** A fault string without its times: the simulator's answer holds for every time, because it is asked at 100 to 800 s. */
const bare = f => f.replace(/@[\d.:]+/g, '@');
/** {how, truth, text}.  how: none (no fault), checked (asked just now), true (written by the finished run), planned (simulated with the
    case list), refused, target (only the fault string is known). */
async function truthOf(P, c, g) {
  if (!c.faults) return { how: 'none', truth: [] };
  const k = P.checked.get(c.case_id), now = faultsOf(c), timed = l => l.map((t, i) => ({ ...t, t0: now[i].t0, t1: now[i].t1 }));
  if (k && bare(k.faults) === bare(c.faults)) return { ...k, truth: k.truth.length === now.length ? timed(k.truth) : k.truth };
  if (c.state === 'done' && !c.mark) {
    try {
      const r = await api.get('view', { root: 'exp:' + P.name, path: `cases/${c.case_id}/truth.json` }), t = truthOfFile(r.data || []);
      if (t.length && t.map(x => x.spec).join(',') === c.faults) { const v = { how: 'true', truth: t, faults: c.faults }; P.checked.set(c.case_id, v); return v }
    } catch (e) { /* the plan or the fault string is shown instead */ }
  }
  if (c.preview && c.preview.length && bare(c.preview.map(t => t.spec).join(',')) === bare(c.faults))
    return c.preview.some(t => t.error) ? { how: 'refused', truth: [], text: c.preview.find(t => t.error).error } : { how: 'planned', truth: timed(c.preview) };
  return { how: 'target', truth: faultsOf(c).map(f => ({ ...f, label: fmt.scen(f.id), spec: faultString([f]), root_nodes: elements(f.target, g).nodes, root_links: elements(f.target, g).links, affected_nodes: [], affected_links: [], notes: [] })) };
}

/** Opens the scenario's page of the guide, which the page "New run" shows too. */
const aboutScenario = s => btn('', async () => (await import('./setup/guide.js')).guide(s), { cls: 'ghost sm icon', icon: 'info', label: `about ${s.label}`, title: `about ${s.label}: mechanism, alarms, rules, documentation` });
/** The faults of a case in words: what breaks, where, when, the root cause and what it touches.  ask: how the editor asks the simulator. */
function storyOf(P, c, info, g, ask) {
  if (!c.faults && c.virtual) return h('p.mut', busy(P.exp) === 'cases' ? 'The targets of the automatic faults are chosen now. They appear here with the case list.' : 'No fault was placed on this network.');
  if (!c.faults) return h('p.mut', 'No fault is placed. BASE is the twin of the other cases of this network with the same seed: what a fault case raises beyond BASE is what its fault caused.');
  if (info.how === 'refused') return note('fail', h('p', 'The simulator refuses this fault: ' + info.text), h('p', ask ? 'Change the target, the parameters or the scenario.' : 'Open the case, change the fault and save the list.'));
  const list = info.truth.map(t => {
    const s = scen(t.id) || { title: 'unknown scenario', params: [], signature: [] }, unit = k => (s.params.find(p => p.name === k) || {}).unit;
    const par = Object.entries(t.params || {}).filter(([, v]) => v !== null && v !== '').map(([k, v]) => `${k} ${v}${unit(k) ? ' ' + unit(k) : ''}`);
    const root = [...rootLinks(t).map(l => place(l, g)), ...(t.root_nodes || []).map(n => place(String(n), g))], end = t.t1 ?? c.sim_hours * 3600;
    return h('article.fault', h('div.row', pill('truth', t.label || fmt.scen(t.id)), h('b', s.title), s.id && aboutScenario(s), h('span.sp'), h('span.num.small', `${clock(t.t0)} to ${clock(end)} (${fmt.dur(end - t.t0)})`)),
      h('div.two', kv([['Target', place(t.target, g)], par.length && ['Strength', par.join(', ')],
        info.how !== 'target' && ['Root cause', root.length ? root.slice(0, 4).join(', ') + (root.length > 4 ? ` and ${root.length - 4} more` : '') : 'none: this scenario has no root cause'],
        info.how !== 'target' && ['Affected', `${many((t.affected_nodes || []).length, 'site')}, ${many((t.affected_links || []).length, 'link')}`]]),
      h('div.small', h('p', h('span.dim', 'Alarms to expect: '), s.signature && s.signature.length ? h('span', { title: s.signature_note }, s.signature.join(', ')) : 'none, the fault is silent'), s.mechanism && h('p.mut', s.mechanism), (t.notes || []).map(x => h('p.mut', x)))));
  });
  const how = { planned: 'Root cause and affected elements come from a run of 15 simulated minutes with this seed and calibration.', true: 'Root cause and affected elements as the finished run wrote them (truth.json).' }[info.how];
  return [info.how === 'checked' && note('ok', info.text), list, info.how === 'target' && !list.length ? h('p.mut', 'The fault string is not complete yet: choose a target for every fault.') : info.how === 'target' ? h('div.row', h('span.small.mut', 'The map marks the target of the fault string. Root cause and affected sites are unknown until the simulator is asked.'), btn('Ask the simulator', ask || (() => P.ask(c)), { cls: 'sm', icon: 'target' })) : how && h('p.xs.dim', how)];
}

/** how truthOf() knows the faults -> what the diamonds of the map say */
const MODE = { true: 'true', target: 'target' };
/** Puts a case on a network panel: graph, faults with root cause and affected elements.  -> {g, info} */
async function showCase(P, net, c, alive = () => true) {
  const g = await graphOf(P, c);
  if (!alive()) return null;
  if (net.graphKey !== g.set + '/' + g.name) { net.graphKey = g.set + '/' + g.name; net.setGraph(g) }
  const info = await truthOf(P, c, g);
  if (!alive()) return null;
  net.setTruth(info.truth, MODE[info.how] || 'planned');
  return { g, info };
}

/** The network of the selected case: map with the planned root cause, sketches of all networks, day ruler, the case in words. */
function networkPart(P) {
  const pick = h('select', { 'aria-label': 'case on the map', onchange: () => P.select(pick.value) }), strip = h('div.strip'), ruler = h('div.ruler'), story = h('div.story', { tabindex: 0, role: 'region', 'aria-label': 'the case in words' });
  const step = d => { const l = P.shown(), i = l.findIndex(c => c.case_id === P.sel); if (l.length) P.select(l[(i + d + l.length) % l.length].case_id) };
  const net = netPanel({ title: 'Planned faults', cls: 'net', layers: ['truth', 'tree', 'names'], store: 'check', height: '100%',
    actions: h('div.row.picker', btn('', () => step(-1), { cls: 'sm icon', icon: 'back', label: 'previous case' }), pick, btn('', () => step(1), { cls: 'sm icon', icon: 'next', label: 'next case' })) });
  net.el.append(ruler, story);
  net.el.insertBefore(strip, net.el.bodyEl);
  const tl = timeline(ruler, { faults: [], bands: {} });
  const cards = new Map();      // 'set/topology' -> {b: button, cv: canvas, n: number of cases, seen}
  let token = 0, listed = '';
  const paint = k => { const x = cards.get(k), l = networks(P).get(k) || []; if (x.seen && l.length) graphOf(P, l[0]).then(g => sketch(x.cv, g, { roots: l.flatMap(c => (c.preview || []).length ? c.preview : faultsOf(c).map(f => { const e = elements(f.target, g); return { root_nodes: e.nodes, root_links: e.links } })) })).catch(e => { x.b.title = e.message }) };
  const seen = new IntersectionObserver(l => { for (const e of l) if (e.isIntersecting) { seen.unobserve(e.target); const [k, x] = [...cards].find(([, y]) => y.b === e.target); x.seen = true; paint(k) } }, { root: strip, rootMargin: '0px 300px' });
  /** one sketch per network, drawn when it comes into view; a click shows the first fault case of that network */
  const drawStrip = by => {
    strip.hidden = by.size < 2;
    if (net.el.parentNode) net.el.parentNode.classList.toggle('nets', by.size > 1);
    if (by.size < 2) return;
    for (const [k, l] of by) {
      if (!cards.has(k)) {
        const cv = h('canvas', { width: 300, height: 170, role: 'img', 'aria-label': 'sketch of ' + l[0].topo }), n = h('span.dim');
        const b = h('button.sk', { type: 'button', title: `show ${l[0].topo} on the map`, onclick: () => { const m = networks(P).get(k); P.select((m.find(c => c.faults) || m[0]).case_id) } }, cv, h('span.ell.xs', l[0].topo, '  ', n));
        cards.set(k, { b, cv, n });
        seen.observe(b);
      }
      cards.get(k).n.textContent = l[0].virtual ? '' : many(l.length, 'case');
      paint(k);
    }
    fill(strip, [...by.keys()].map(k => cards.get(k).b));
  };
  const draw = async () => {
    const c = P.at(P.sel), my = ++token, alive = () => my === token, ids = P.shown().map(x => x.case_id + (x.virtual ? '?' : '')).join();
    if (ids !== listed) {
      listed = ids;
      const by = networks(P);
      fill(pick, [...by].map(([k, l]) => h('optgroup', { label: k }, l.map(x => h('option', { value: x.case_id }, caseName(x))))));
      drawStrip(by);
    }
    if (!c) { net.empty('No case yet', 'The network appears here when the case list is ready.'); fill(story); return }
    pick.value = c.case_id;
    for (const [k, { b }] of cards) b.setAttribute('aria-pressed', String(k === c.set + '/' + c.topo));
    const t = caseTimes(c);
    tl.update({ ...t, faults: faultsOf(c).map((f, i) => ({ id: i, label: `${fmt.scen(f.id)} ${f.target}`, t0: f.t0, t1: f.t1 })) });
    try {
      const r = await showCase(P, net, c, alive);
      if (!r) return;
      net.setTitle(!c.virtual && { true: 'Faults of the run', none: 'Network without a fault' }[r.info.how] || 'Planned faults');
      fill(story, storyOf(P, c, r.info, r.g));
      const g = await graphOf(P, c, true).catch(e => { if (alive()) story.append(note('warn', h('p', `The management tree is not known: ${e.message}`), btn('Try again', () => draw(), { cls: 'sm', icon: 'refresh' }))) });
      if (g && alive() && net.graph !== g) { const s = net.selected(); net.setGraph(g); net.setTruth(r.info.truth, MODE[r.info.how] || 'planned'); if (s) net.select(s) }
    } catch (e) {
      if (!alive()) return;
      net.graphKey = '';
      net.empty('This network cannot be shown', e.message, btn('Try again', () => draw(), { icon: 'refresh' }));
      fill(story);
    }
  };
  return { el: net.el, draw, resize() { tl.update({}); net.map.resize() }, destroy() { token++; seen.disconnect(); tl.destroy(); net.destroy() } };
}
/** 'set/topology' -> its cases */
function networks(P) {
  const by = new Map();
  for (const c of P.shown()) { const k = c.set + '/' + c.topo; if (!by.has(k)) by.set(k, []); by.get(k).push(c) }
  return by;
}
/** The folder name of a case when it says more than its scenario. */
/** What the name of a case says beyond its faults: 'seed 2' for a repetition of the runner, else the name somebody gave it. */
const ownTag = id => { const { tag } = caseParts(id), m = /^(?:BASE|[PN]-\d+)(?:_s(\d+))?$/.exec(tag); return m ? m[1] ? `seed ${m[1]}` : '' : tag };
const caseName = c => { const t = ownTag(c.case_id), s = faultsOf(c).map(f => fmt.scen(f.id)).join(' + '); if (c.virtual && !s) return 'no target chosen yet'; return `${s || 'BASE (no fault)'}${t && (/^seed \d+$/.test(t) ? `, ${t}` : ` (${t})`)}${caseParts(c.case_id).fid === 'high' ? ', high fidelity' : ''}` };

/* ---------------------------------------------------------------- case editor */
/** The editable columns of a case as fields, with the texts of the catalogue.  ``base`` is the saved row: a changed value is marked,
    reset brings the saved one back.  A column keeps its text while its value is the same, because the server compares texts. */
function caseFields(r, base, changed) {
  const num = { to: String }, yes = { to: v => v ? '1' : '0', type: 'bool', required: false };
  const spec = {
    sim_hours: num, start_epoch: { type: 'datetime', unit: 'UTC', from: v => fmt.utc(+v, false), to: v => String(epochOf(v)) }, seed: { ...num, required: true },
    win_start_utc: { to: v => v }, win_hours: num, win_baseline_hours: num, background: yes, keep_insight: yes,
    calib_pop: { arg: 'calib', to: v => v, choices: state.meta.calibrations.map(c => ({ value: c.id, label: c.label })), help: 'The operator whose measured radio, traffic and alarm statistics fill the model, and whose style the Insight files copy.' }, rate_scale: num,
  };
  return Object.entries(spec).map(([k, s]) => {
    const a = argOf(s.arg || k), from = s.from || (v => a.type === 'number' || a.type === 'int' ? (v === '' ? null : +v) : s.type === 'bool' ? +v : v);
    const def = from(base[k]), f = field({ ...a, required: !['rate_scale'].includes(k), min: k === 'start_epoch' ? null : a.min, max: k === 'start_epoch' ? null : a.max, step: k === 'start_epoch' ? null : a.step, ...s, key: k, default: def }, from(r[k]), v => {
      r[k] = same(v, def) ? base[k] : v === null || v === '' ? '' : s.to(v);
      changed(k);
    });
    f.el.querySelector('.changed').title = 'changed against the saved case list';
    return f;
  });
}

/** The realism steps of one case: what the experiment switches off stays off, the case can switch off more.  null without such steps. */
function caseSteps(P, r, changed) {
  const own = idsOf(P.exp.config.realism_skip), build = idsOf(state.meta.default_skip);
  if (P.exp.config.model === 'batch2' || !(state.meta.realism_steps || []).length) return null;
  if (own.includes('none')) return { el: h('p.small.mut', 'The experiment switches every realism step on; a single case cannot change that.'), arg: { key: 'realism_skip' }, valid: () => true };
  const Q = {
    meta: { ...state.meta, default_skip: (own.length ? own : build).join(','), realism_steps: state.meta.realism_steps.map(s => ({ ...s, switchable: s.switchable && !own.includes(s.id) })) }, s: { v: {} }, used: () => true, shown: () => true, get: () => r.realism_skip ? skipOf(P, r) : '',
    put(k, v) { r.realism_skip = own.length ? idsOf(v).filter(x => x !== 'none' && !own.includes(x)).join(',') : v; changed(k) },
  };
  const f = stepList(Q, { key: 'realism_skip' }, { empty: 'nothing of its own, so the steps of the experiment count', off: own.length ? 'off in this experiment' : 'off in this build', back: 'As in the experiment' });
  f.el.classList.add('pg-setup');
  return { el: h('div.stack', f.el, h('p.xs.dim', 'For a comparison, copy the case and change its steps. A BASE (no fault) with the same steps shows what the fault causes: copy that one too.')), arg: f.arg, valid: () => true };
}

/** Drawer for one case: name, faults with typed parameters, times and settings; beside them the map with the planned root cause,
    the day ruler and the simulator's answer.  done(row) gets the changed row.  start: values of an editor that was closed by Escape. */
function editCase(P, row, base, done, start = row) {
  const r = { ...start }, cards = h('div.stack'), err = h('div.err', { role: 'alert', hidden: true }), answer = h('div', { 'aria-live': 'polite' }), ruler = h('div.ruler');
  const net = netPanel({ title: 'Faults of this case', cls: 'net', layers: ['truth', 'tree', 'names'], store: 'check', height: '100%' }), tl = timeline(ruler, { faults: [], bands: {}, onFault: (i, a, b) => moved(i, a, b) });
  const id = t => [r.set, r.topo, r.fidelity, t].join('/');
  let list = [], graph = null, fields = [], steps = null, alive = true, asking = false, picking = false, decided = false;
  const tag = field({ key: 'tag', label: 'Name of the case', type: 'text', default: caseParts(base.case_id).tag, required: true, help: `The last part of the case id: ${r.set}/${r.topo}/…`, check: v => !NAME.test(v) ? 'Use letters, digits, _ and -, up to 51 characters.' : P.rows().some(x => x.case_id !== row.case_id && x.mark !== 'removed' && x.case_id === id(v)) ? 'Another case of this network has this name.' : '' }, caseParts(r.case_id).tag, v => { r.case_id = id(v); refresh() });
  const fid = field({ ...argOf('fidelity'), key: 'fidelity', default: base.fidelity, choices: [{ value: 'low', label: 'Fluid flows' }, { value: 'high', label: 'ns-3 packets' }] }, r.fidelity, v => { r.fidelity = v; r.case_id = id(tag.value()); if (v === 'high' && !r.rate_scale) { r.rate_scale = '1000'; fields.find(f => f.arg.key === 'rate_scale').set(1000) } tag.set(tag.value()); only(); refresh() });
  const area = h('textarea.mono', { 'aria-label': 'fault string', spellcheck: 'false', rows: 2, oninput: () => { r.faults = area.value.trim(); read() } });
  const unit = k => fields.find(f => f.arg.key === k);
  const only = () => { unit('rate_scale').el.hidden = r.fidelity !== 'high' };

  /* ---------- one fault */
  const card = (f, i) => {
    const s = scen(f.id), g = graph, kinds = s ? s.targets : [], lists = h('datalist', { id: 'tg' + i }), hint = h('div.help', spinner('reading the possible targets')), car = h('span');
    const put = () => { write(); fillCar() };
    const target = h('input.mono', { type: 'text', value: f.target, list: 'tg' + i, 'aria-label': 'target', spellcheck: 'false', oninput: () => { f.target = target.value.trim(); put() } });
    const setTarget = t => { f.target = target.value = t; put() };
    const fillCar = () => {
      const m = /^(\d+-\d+)(?:#(\d+))?$/.exec(f.target), l = m && g && g.links.find(x => x.id === elements(m[1], g).links[0]), n = l && l.carriers || 0, at = [...car.children].indexOf(document.activeElement);
      fill(car, kinds.includes('carrier') && n > 1 ? h('select', { 'aria-label': 'carrier', style: { width: 'auto' }, onchange: e => setTarget(m[1] + e.target.value) }, h('option', { value: '' }, `all ${n} carriers`), Array.from({ length: n }, (_, k) => h('option', { value: '#' + (k + 1), selected: m[2] === String(k + 1) }, 'carrier ' + (k + 1)))) : null,
        m && btn(`Turn to ${m[1].split('-').reverse().join('-')}`, () => setTarget(m[1].split('-').reverse().join('-') + (m[2] ? '#' + m[2] : '')), { cls: 'sm', title: 'The order of the two sites is the direction of the fault.' }));
      if (at >= 0 && car.children[at]) car.children[at].focus();
    };
    const onMap = btn('Pick on the map', async () => {
      const t = await targetsOf(P, r, f.id);
      picking = true;
      net.el.scrollIntoView({ block: 'nearest' });
      net.map.pick({ nodes: new Set(t.nodes), links: new Set(t.links), preferred: t.preferred, hint: `${s.label} ${s.title}: click a glowing ${[t.nodes.length && 'site', t.links.length && 'link'].filter(Boolean).join(' or ')}`, onCancel: () => { picking = false }, onPick: x => { picking = false; setTarget(x.kind === 'link' ? (t.write_as || {})[x.id] || x.id : String(x.id)) } });
    }, { cls: 'sm', icon: 'target', disabled: !kinds.some(k => k !== 'group') });
    const when = (key, label, v, set) => field({ key, label, type: 'text', unit: 'from the start', default: v === null ? '' : clock(v), placeholder: key === 't1' ? 'to the end of the run' : 'hh:mm', check: x => x === '' && key === 't1' ? '' : seconds(x) === null ? 'Write hh:mm, +1d hh:mm or seconds.' : seconds(x) > r.sim_hours * 3600 ? `The run ends at ${clock(r.sim_hours * 3600)}.` : key === 't1' && seconds(x) <= f.t0 ? 'The end must be after the start.' : '' }, v === null ? '' : clock(v), x => { const y = x === '' ? null : seconds(x); if (y !== null || x === '') { set(y); write() } });
    const t0 = when('t0', 'Start', f.t0, v => { f.t0 = v ?? 0 }), t1 = when('t1', 'End', f.t1, v => { f.t1 = v });
    f.times = () => { t0.set(clock(f.t0)); t1.set(f.t1 === null ? '' : clock(f.t1)) };
    const pars = (s ? s.params : []).map(p => field({ ...p, key: p.name, help: `${p.name}: ${p.help || 'no description in the catalogue'}` }, f.params[p.name] ?? p.default, v => { if (v === null || v === '' || same(v, p.default)) delete f.params[p.name]; else f.params[p.name] = String(v); write() }));
    f.ok = () => [t0, t1, ...pars].every(x => x.valid());
    fillCar();
    targetsOf(P, r, f.id).then(t => { if (!alive) return; fill(lists, [...new Set([...t.preferred.links || [], ...t.preferred.nodes || [], ...t.links, ...t.nodes])].map(x => h('option', { value: String((t.write_as || {})[x] || x) })), t.groups.map(x => h('option', { value: 'g:' + x }))); fill(hint, fold(h('span.small', `${fmt.int(t.nodes.length + t.links.length + t.groups.length)} possible targets`), h('ul.small.mut', t.notes.map(x => h('li', x))))) }).catch(e => fill(hint, e.message));
    const groups = [...new Set(state.meta.scenarios.map(x => x.group))];
    return h('article.fault', h('div.row', pill('truth', s ? s.label : f.id),
      s && aboutScenario(s), h('select', { 'aria-label': 'scenario', onchange: e => { f.id = e.target.value; f.params = {}; build() } }, !s && h('option', { value: f.id, selected: true }, f.id + ' (unknown)'), groups.map(x => h('optgroup', { label: x }, state.meta.scenarios.filter(y => y.group === x).map(y => h('option', { value: y.id, selected: y.id === f.id }, `${y.label}  ${y.title}`))))),
      btn('', () => { list.splice(i, 1); build() }, { cls: 'ghost sm icon', icon: 'trash', label: 'remove this fault' })),
      s && h('p.small.mut', s.mechanism),
      h('div.field', h('span.lab', `Target (${kinds.join(', ') || 'unknown'})`), h('div.ctl', target, lists, car, onMap), hint),
      h('div.form', t0.el, t1.el, pars.map(x => x.el)));
  };
  /* ---------- text <-> cards <-> map */
  const more = btn('Add a fault', () => { const end = r.sim_hours * 3600, at = list.length ? list[0] : end > 61200 ? { t0: 50400, t1: 61200 } : { t0: end / 2, t1: end * .75 }; list.push({ id: 'P-1', target: '', params: {}, t0: at.t0, t1: at.t1 }); build() }, { cls: 'sm', icon: 'plus' });
  const draw = () => fill(cards, list.map(card), h('div', more));
  const build = () => { draw(); write() };
  const say = m => { err.textContent = m; err.hidden = !m; area.classList.toggle('bad', !!m) };
  const write = () => { r.faults = area.value = faultString(list); say(list.some(f => !f.target) ? 'Choose a target for every fault.' : ''); refresh() };
  const read = () => { try { list = parseFaults(r.faults); say(''); draw(); refresh() } catch (e) { say(e.message) } };
  const moved = (i, a, b) => { Object.assign(list[i], { t0: a, t1: b }); list[i].times(); r.faults = area.value = faultString(list) };
  const refresh = () => {
    tl.update({ ...caseTimes(r), faults: list.map((f, i) => ({ id: i, label: `${fmt.scen(f.id)} ${f.target}`, t0: f.t0, t1: f.t1, edit: true })) });
    fill(answer);
    showCase(P, net, r, () => alive).then(x => { if (!x || !alive) return; if (!graph) { graph = x.g; draw() } fill(answer, h('div.stack', storyOf(P, r, x.info, x.g, ask))) }).catch(e => { if (alive) fill(answer, errBox(e), btn('Try again', refresh, { cls: 'sm', icon: 'refresh' })) });
  };
  const valid = () => { if (!tag.valid() || fields.some(f => !f.el.hidden && !f.valid()) || list.some(f => !f.ok()) || !err.hidden) throw Error('Correct the marked fields first.') };
  const ask = async () => {
    if (asking) return;
    asking = true;
    fill(answer, note('info', spinner('The simulator runs 15 minutes with this fault')));
    try { await P.ask(r, true); if (alive) refresh() } catch (e) { if (alive) fill(answer, note('fail', h('p', String(e.message)))) } finally { asking = false }
  };
  fields = caseFields(r, base, refresh);
  steps = caseSteps(P, r, refresh);
  /* after a drag or a key on the ruler the map and the words follow */
  ruler.addEventListener('pointerup', () => refresh());
  ruler.addEventListener('keyup', e => { if (/^Arrow/.test(e.key)) refresh() });
  const F = (...k) => h('div.form', k.map(x => unit(x).el));
  /* Escape first ends a choice on the map (keep); changes are dropped only when that is confirmed */
  const closed = async () => {
    alive = false; tl.destroy(); net.destroy();
    if (decided || P.gone) return;
    if (picking || COLS.some(k => r[k] !== row[k]) && !await confirmBox({ title: 'Drop the changes of this case?', text: 'The case keeps the values it had before.', ok: 'Drop the changes', danger: true })) editCase(P, row, base, done, r);
  };
  const d = drawer({ title: `${r.mark === 'new' ? 'New case' : 'Edit the case'} ${caseParts(r.case_id).tag} of ${r.topo}`, width: 1180, onClose: closed, keep: () => picking,
    body: h('div.pg-check.editor', h('div.stack.lg', row.state === 'done' && !row.mark && note('warn', 'This case is finished. After a change its result moves to the folder replaced/ when the list is saved, and the case runs again.'),
      h('section.stack', h('h3', 'Case'), h('div.form', tag.el, fid.el)), h('section.stack', h('h3', 'Faults'), cards, h('div.field', h('span.lab', 'Fault string, as the simulator reads it', h('span.unit', 'ID:target:parameter=value;…@start:end')), area, err)),
      h('section.stack', h('h3', 'Time and analysis window'), F('sim_hours', 'start_epoch', 'win_start_utc', 'win_hours', 'win_baseline_hours')), h('section.stack', h('h3', 'Simulation'), F('seed', 'calib_pop', 'background', 'rate_scale', 'keep_insight'), steps && steps.el)),
      h('div.side', net.el, h('div.panel', ruler), answer)),
    actions: [btn('Ask the simulator', guard(ask), { icon: 'target' }), h('span', { style: { flex: 1 } }), btn('Cancel', () => { decided = true; d.close() }), btn('Use in the case list', () => { valid(); decided = true; d.close(); done(r) }, { cls: 'pri', icon: 'check' })] });
  area.value = r.faults;
  only();
  read();
  if (row.mark === 'new' && !r.faults) more.click();
}
/** What may be chosen for a scenario on this network (topology/targets), remembered. */
const TARGETS = new Map();
function targetsOf(P, c, id) {
  const q = { set: c.set, name: c.topo, scenario: id, p14_kind: P.exp.config.p14_kind, ...simOf(P, c) }, k = JSON.stringify(q);
  if (!TARGETS.has(k)) TARGETS.set(k, api.get('topology/targets', q).catch(e => { TARGETS.delete(k); throw e }));
  return TARGETS.get(k);
}

/* ---------------------------------------------------------------- verdict and progress */
const busy = x => (Object.entries(x.stages).find(([, s]) => s.state === 'running') || [])[0];
const open_ = c => !['done', 'running'].includes(c.state);
/** State of the page in one sentence: {kind, title, text}.  kind is a state word of pill(); bad = why the check cannot be read. */
function verdictOf(x, pf, bad_) {
  const st = k => (x.stages[k] || {}).state, err = k => (x.stages[k] || {}).error, n = pf && pf.counts, off = ['failed', 'interrupted', 'stopped'], left = x.cases.filter(open_).length;
  if (st('cases') === 'running') return { kind: 'running', title: 'Building the case list', text: 'The simulator loads every network for 15 simulated minutes, the fault targets are chosen, and every fault is tried.' };
  if (off.includes(st('cases')) && !x.cases.length) return { kind: 'failed', title: 'There is no case list', text: (err('cases') || '').replace(/^STOP: /, '') || { interrupted: 'The container stopped while the list was built. What is finished is used again.', stopped: 'The stage was stopped. What is finished is used again.' }[st('cases')] || 'The stage ended with an error; its log says why.' };
  if (['running', 'queued'].includes(st('check'))) return { kind: 'running', title: 'Checking the experiment', text: 'Settings, networks, faults, input files, programs and free space are examined.' };
  if (st('run') === 'running') return { kind: 'running', title: 'The simulation runs', text: `${fmt.int(x.progress.done)} of ${many(x.cases.length, 'case')} finished. This page shows what was checked before.` };
  if (off.includes(st('check')) && !pf) return { kind: 'failed', title: st('check') === 'stopped' ? 'The check was stopped' : 'The check did not finish', text: err('check') || 'Start it again to know whether the settings are valid.' };
  if (x.cases.length && !left) return { kind: 'done', title: 'All cases are finished', text: `${many(x.cases.length, 'case')} on ${many(x.config.topos.length, 'network')}. ${bad_ && !pf ? `The check cannot be read: ${bad_}` : !pf ? 'This experiment was made without a check before the run.' : pf.created > ((x.stages.run || {}).started || '') ? 'The check below was made after the run.' : 'Below is what was checked before the run.'}` };
  const bad = x.cases.filter(c => c.state === 'failed');
  if (bad.length) return { kind: 'failed', title: `${fmt.int(bad.length)} of ${many(x.cases.length, 'case')} failed`, text: `${caseLabel(bad[0])}: ${failureText(bad[0])} ${bad.length > 1 ? 'The tab Cases lists all of them. ' : ''}Run starts ${bad.length === 1 && left === 1 ? 'it' : 'the unfinished cases'} again.` };
  const ended = { stopped: 'The last run was stopped', interrupted: 'The container stopped during the last run', failed: 'The last run ended with an error' }[st('run')];
  const some = ended || x.progress.done ? `${ended ? ended + (err('run') ? ` (${err('run')})` : '') + '; ' : ''}${fmt.int(x.progress.done)} of ${many(x.cases.length, 'case')} are finished. Run continues with the rest. ` : '';
  if (!pf && bad_) return { kind: 'warnings', title: 'The check cannot be read', text: bad_ };
  if (!pf) return { kind: 'info', title: 'Not checked yet', text: 'This experiment has no check. Start it to see whether the settings, files and faults are valid.' };
  if (pf.verdict === 'blocked') return { kind: 'blocked', title: `Blocked: ${many(n.fail, 'problem')} to solve`, text: 'The run would fail. Every failed check below says what to do.' };
  if (pf.verdict === 'warnings') return { kind: 'warnings', title: `Ready, with ${many(n.warn, 'warning')}`, text: some + (some ? '' : 'The run can start. ') + 'The warnings below say what to keep in mind.' };
  return { kind: 'ready', title: 'Ready to run', text: some + `${many(n.pass, 'check')} passed.` };
}

/** What the running or failed stage has examined, read from its own log lines. */
function steps(P) {
  const L = P.lines, x = P.exp, st = k => x.stages[k] || {}, s = (x.config.args || {}).seeds, nets = x.config.topos.length * (Array.isArray(s) ? s.length : +s || 1);
  const n = (k, rx) => (L[k] || []).filter(l => rx.test(l)).length, hits = (k, rx) => (L[k] || []).map(l => rx.exec(l)).filter(Boolean);
  const loaded = n('cases', /^\[make_cases\] \S+\/\S+: n=/), asked = hits('cases', /^\[preview\] the simulator checks the faults of (\d+) cases/)[0], tried = n('cases', /^\[preview\] \S+\/\S+ seed /), over = hits('cases', /^\[cases\] (\d+) cases in cases\.csv/)[0];
  const dead = ['failed', 'interrupted', 'stopped'].includes(st('cases').state), made = st('cases').state === 'done', state_ = (done, on) => made || done ? 'done' : on ? (dead ? st('cases').state : 'running') : 'waiting', last = hits('cases', /^ {2}simulator: (\S+), .* seed (\d+), background (\d)/).pop();
  return [
    { id: 'load', title: 'Load the networks and choose the targets', state: state_(asked || over, true), text: `${loaded} of ${many(nets, 'network')}${last && !asked ? `, now ${last[1]}` : ''}` },
    { id: 'try', title: 'Try every fault in the simulator', state: state_(over, asked), text: asked && !+asked[1] ? 'no fault to try' : asked ? `${tried} of ${many(nets, 'network')}, faults of ${many(+asked[1], 'case')}` : made ? 'is part of the check below' : 'gives the planned root causes and affected sites' },
    { id: 'list', title: 'Write the case list', state: state_(over, over), text: over ? many(+over[1], 'case') : 'cases.csv' },
    { id: 'check', title: 'Check settings, files, programs and space', state: { done: 'done', running: 'running', failed: 'failed', stopped: 'stopped', interrupted: 'interrupted' }[st('check').state] || 'waiting', text: st('check').state === 'running' ? (hits('check', /^== (.+)/).pop() || ['', 'starting'])[1] : st('check').seconds ? `took ${fmt.dur(st('check').seconds)}` : '' },
  ];
}

const STEP_ICON = { done: 'check', running: 'run', failed: 'x', stopped: 'stop', interrupted: 'warn', waiting: 'clock' };
const COUNTS = [['fail', 'x', 'failed'], ['warn', 'warn', 'warnings'], ['pass', 'check', 'passed'], ['info', 'info', 'notes']];
const countText = (n, w) => `${fmt.int(n)} ${n === 1 ? w.replace(/s$/, '') : w}`;

/** Top of the page: the verdict, what the run will do, jobs and time limit, the button that starts it. */
function verdictPart(P) {
  const lamp = h('div.lamp'), say = h('div.say'), facts = h('div.facts'), acts = h('div.acts'), chain = h('div.chain'), cfg = P.exp.config, cpus = (state.meta.host || {}).cpus || 1;
  const el = h('section.panel.hot.verdict', h('div.top', lamp, say, facts, acts), chain);
  say.setAttribute('aria-live', 'polite');
  const jobs = field({ ...argOf('jobs'), key: 'jobs', label: 'Parallel cases', default: Math.max(1, Math.floor(cpus / 2)), max: cpus, help: '', required: true }, cfg.jobs, () => drawFacts());
  const limit = field({ ...argOf('timeout_min'), key: 'timeout_min', label: 'Time limit', default: 7200, help: '', required: true }, cfg.timeout_min);
  for (const [f, k] of [[jobs, 'jobs'], [limit, 'timeout_min']]) tip(f.el.querySelector('.lab'), argOf(k).help || '');
  P.jobs = jobs; P.limit = limit;
  const run = async () => {
    if (!jobs.valid() || !limit.valid()) throw Error('Correct the number of parallel cases and the time limit first.');
    if (P.draft && !await confirmBox({ title: 'The case list has unsaved changes', text: 'Run uses the saved list. Your changes stay here and are not simulated.', ok: 'Run the saved list' })) return;
    if (P.pf && P.pf.verdict === 'blocked' && !await confirmBox({ title: 'The check found problems', text: h('div.stack', P.pf.checks.filter(c => c.status === 'fail').map(c => h('p', h('b', c.title), ': ', c.detail))), ok: 'Run anyway', danger: true })) return;
    const r = await api.post(exp(P.name) + '/run', { jobs: jobs.value(), timeout_min: limit.value() });
    if (r.note) toast(r.note, 'info', 12000);
    go(['exp', P.name, 'live']);
  };
  const recheck = async () => { await api.post(exp(P.name) + '/check', {}); P.lines.check = []; await P.reload() };
  const stop = async () => { const s = busy(P.exp); if (!await confirmBox({ title: `Stop the ${STAGES[s]}?`, text: s === 'run' ? 'Finished cases are kept. Running cases start again from the beginning with the next run.' : s === 'cases' ? 'Networks that are finished are used again when you build the list again.' : 'What this stage has made so far is lost; it can be started again.', ok: 'Stop it', danger: true })) return; await api.post(exp(P.name) + '/stop', {}); await P.reload() };
  /** Figures of the run.  The estimate of the check holds for the cases that were open then; with fewer left its mean per case counts. */
  const drawFacts = () => {
    const x = P.exp, left = x.cases.filter(open_).length, n = jobs.value() || 1, hrs = [...new Set(x.cases.map(c => +c.sim_hours))], e = P.pf && P.pf.estimate && P.pf.estimate.cases ? P.pf.estimate : null, part = e ? Math.min(1, left / e.cases) : 0, live = busy(x) === 'run', kept = x.cases.reduce((a, c) => a + (c.case_bytes || 0), 0);
    const work = e && e.seconds_serial * part, wall = e && (part === 1 && n === e.jobs ? e.seconds_wall : work / Math.min(n, Math.max(1, left))), k = (l, v, s, t) => h('div.kpi', { title: t }, h('div.l', l), h('div.v', v), h('div.s', { title: s }, s || ''));
    fill(facts, x.cases.length ? [k('Cases', fmt.int(x.cases.length), x.progress.done ? `${fmt.int(x.progress.done)} finished${x.progress.failed ? `, ${fmt.int(x.progress.failed)} failed` : ''}` : 'none finished yet'),
      k('Networks', fmt.int(x.config.topos.length), x.config.topos.length === 1 ? fmt.topo(x.config.topos[0]) : many(new Set(x.cases.flatMap(c => faultsOf(c).map(f => f.id))).size, 'scenario')),
      k('Simulated time', hrs.length === 1 ? fmt.num(hrs[0], 2) + ' h' : `${fmt.num(Math.min(...hrs), 2)} to ${fmt.num(Math.max(...hrs), 2)} h`, 'per case'),
      live || x.progress.elapsed_s && !left ? k('Run time', x.progress.elapsed_s ? fmt.dur(x.progress.elapsed_s) : DASH, live ? 'so far' : 'of the last run') : k('Run time', e && left ? 'about ' + fmt.dur(Math.round(wall)) : DASH, e && left ? `${fmt.dur(work)} of work` : left ? 'after the check' : 'nothing to run', e ? `Estimated: ${e.basis}` : ''),
      e && left ? k('Disk', 'about ' + fmt.bytes(e.disk_mb * 1e6 * part), 'for the open cases', kept ? `The finished cases use ${fmt.bytes(kept)}.` : '') : k('Disk', kept ? fmt.bytes(kept) : DASH, kept ? 'kept results' : left ? 'after the check' : '')] : null);
  };
  let sig = '';
  const draw = () => {
    const x = P.exp, pf = P.pf, v = verdictOf(x, pf, P.bad), s = busy(x), left = x.cases.filter(open_).length, done = x.cases.length - left, now = JSON.stringify([v, s, left, done, x.progress, P.only, P.bad, pf && [pf.created, pf.stale], x.stages.check]);
    if (now === sig) return;
    sig = now;
    el.dataset.kind = { ready: 'ok', done: 'ok', warnings: 'warn', blocked: 'fail', failed: 'fail', running: 'run' }[v.kind] || 'info';
    fill(lamp, icon({ ready: 'check', done: 'check', warnings: 'warn', blocked: 'x', failed: 'x', running: 'run' }[v.kind] || 'info', 30));
    fill(say, h('h2', v.title), h('p.mut', v.text), x.config.notes && h('p.small.dim', x.config.notes), pf && pf.counts && (x.stages.check || {}).state !== 'running' && h('div.chips', COUNTS.filter(([k]) => pf.counts[k]).map(([k, i, w]) => h('button.chip', { type: 'button', class: k, 'aria-pressed': String(P.only === k), title: `show only the ${w} in the list of checks`, onclick: () => { P.only = P.only === k ? null : k; P.draw() } }, icon(i, 12), countText(pf.counts[k], w))), pf.created && h('span.xs.dim', `checked ${pf.created} UTC`)),
      pf && pf.stale && !s && note('warn', 'The case list changed after this check. Check again before you rely on it.'),
      P.bad && note('warn', h('div.row', h('span.grow', pf ? `This is the check that was read before. The newest one cannot be read: ${P.bad}` : 'The check of this run exists on the server.'), btn('Try again', () => P.reload(), { cls: 'sm', icon: 'refresh' }))));
    drawFacts();
    fill(acts, s ? [h('div.row', s === 'run' && linkBtn('Watch live', link(['exp', P.name, 'live']), { cls: 'pri', icon: 'wave' }), btn('Stop', stop, { icon: 'stop', cls: 'danger' }))]
      : !x.cases.length ? [rebuild(P), linkBtn('Correct the settings', link('setup', { from: P.name }), { cls: OFF.includes((x.stages.cases || {}).state) && x.stages.cases.state !== 'failed' ? '' : 'pri', icon: 'edit' })]
        : [left ? [h('div.limits', jobs.el, limit.el), btn(!done ? `Run ${many(left, 'case')}` : left === 1 ? 'Run the unfinished case' : `Run the ${fmt.int(left)} unfinished cases`, run, { cls: 'pri big', icon: 'play', title: 'Finished cases are kept, so this also continues a stopped run.' })] : linkBtn('Analyse the results', link(['exp', P.name, 'analyse']), { cls: 'pri big', icon: 'target' }),
          h('div.row', btn(pf && pf.created ? 'Check again' : 'Check now', recheck, { icon: 'refresh', cls: pf && pf.created ? '' : 'on' }), linkBtn('New run with these settings', link('setup', { from: P.name }), { icon: 'copy' }))]);
    drawChain(x);
  };
  /** The programs one case goes through, from the settings of the experiment. */
  const drawChain = x => {
    const c = x.config, a = c.algorithm || {}, opts = Object.entries(a.options || {}).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`), mine = a.version && a.version !== 'builtin', own = a.auto !== false && (mine || opts.length > 0), l = [['ns-3 simulator', `mw-unified, ${c.model === 'batch2' ? 'earlier model' : 'realism model'}, ${{ low: 'fluid traffic', high: 'packets', both: 'fluid traffic and packets' }[c.fidelity]}`], ['Insight writer', 'alarm, link and PM files as a real Insight export'], c.validate !== 'off' && ['Format check', c.validate === 'warn' ? 'a difference from real exports is only logged' : 'a difference from real exports stops the case'], c.orig_layer && ['Original codes', 'alarm codes of the original simulator'],
      ['Translator', 'algorithm_input.json for the analysis window and for the onset'], c.keep_insight && ['Archive', 'the Insight files are kept in insight.tgz'], ['Magneton', 'built-in version with the options of the runner: symptom model standard and with Insight types, each with the input Window and Onset'], ['Score', 'rank of the true root cause'],
      own && [`Magneton again${mine ? ` (${a.version})` : opts.length ? ` (${opts.slice(0, 2).join(', ')}${opts.length > 2 ? ', ..' : ''})` : ''}`, `After the last case Magneton ${mine ? a.version : 'built-in'} runs on all cases${opts.length ? ` with your options: ${opts.join(', ')}` : ''}. Its answer is the one that Analyse opens with.`]].filter(Boolean);
    fill(chain, h('span.xs.dim', 'Every case runs through'), l.map(([t, s], i) => [i ? icon('next', 11) : null, tip(h('span.chip', { tabindex: 0 }, t), s)]));
  };
  return { el, draw };
}

const OFF = ['failed', 'interrupted', 'stopped'];
/** Starts the stages cases and check again when the list was never finished. */
const rebuild = (P, cls) => OFF.includes((P.exp.stages.cases || {}).state) && !P.exp.cases.length
  ? btn('Build the list again', async () => { await api.post(exp(P.name) + '/prepare', {}); P.lines = {}; await P.reload() }, { cls: cls || (P.exp.stages.cases.state === 'failed' ? '' : 'pri'), icon: 'refresh', title: 'The same settings again; finished parts of the earlier attempt are used.' }) : null;

/** While the case list is built or checked, or when that failed: the steps beside the log that follows. */
function workPart(P) {
  const list = h('ol.steps-list'), body = h('div.stack'), slot = h('div.slot'), left = h('div.side', panel({ title: 'Progress', body })), el = h('div.cols.work', left, panel({ title: 'Log', sub: 'follows the running stage', body: slot }));
  const draw = () => {
    const x = P.exp, s = x.stages, dead = ['cases', 'check'].find(k => ['failed', 'interrupted', 'stopped'].includes((s[k] || {}).state) && !(k === 'check' && P.pf && P.pf.created));
    const live = ['cases', 'check'].find(k => ['running', 'queued'].includes((s[k] || {}).state));
    el.hidden = !live && !(dead && (dead === 'check' || !x.cases.length));
    if (el.hidden) return false;
    if (P.log.el.parentNode !== slot) { fill(slot, P.log.el); P.log.setHeight('min(52vh, 460px)') }
    fill(list, steps(P).map(t => h('li', { class: t.state }, icon(STEP_ICON[t.state], 16), h('div', h('b', t.title), h('div.small.mut', t.text)))));
    const left = (P.lines.cases || []).filter(l => /^! /.test(l)).map(l => l.slice(2));
    fill(body, list, left.length ? note('warn', h('p', `${many(left.length, 'entry', 'entries')} left out:`), h('ul.small', left.slice(0, 8).map(l => h('li', l)))) : null,
      dead && h('div.row', dead === 'cases' ? [rebuild(P, 'sm'), linkBtn('Correct the settings', link('setup', { from: P.name }), { cls: 'sm', icon: 'edit' })] : btn('Check again', async () => { await api.post(exp(P.name) + '/check', {}); await P.reload() }, { cls: 'sm', icon: 'refresh' }), fileLink({ root: 'exp:' + P.name, path: `logs/stage_${dead}.log`, label: 'whole log' })));
    return true;
  };
  return { el, left, draw };
}

/* ---------------------------------------------------------------- the checks */
/** The checks that a running stage has printed so far; the log and preflight.json hold the same. */
function checksOfLog(lines) {
  const out = [];
  let group = '', m;
  for (const l of lines || []) {
    if ((m = /^== (.+)/.exec(l))) group = m[1];
    else if ((m = /^\[( ok |info|WARN|FAIL)\] (.+?)(?:: (.*))?$/.exec(l))) out.push({ group, id: 'log' + out.length, title: m[2], status: { ' ok ': 'pass', info: 'info', WARN: 'warn', FAIL: 'fail' }[m[1]], detail: m[3] || '', evidence: '', fix: '' });
    else if (out.length && (m = /^ {7}> (.*)/.exec(l))) out[out.length - 1].fix = m[1];
    else if (out.length && (m = /^ {9}(.*)/.exec(l))) out[out.length - 1].evidence += (out[out.length - 1].evidence ? '\n' : '') + m[1];
  }
  return out;
}
/** One line of evidence; a case, a network or a file that it names can be opened. */
function evidenceLine(P, l) {
  let m = /^([\w.-]+\/[\w.-]+\/(?:low|high)\/[\w-]+)(?:: (.*))?$/.exec(l);
  if (m && P.row(m[1])) return h('li', h('button.linkish', { type: 'button', title: 'show this case on the map', onclick: () => P.select(m[1]) }, caseLabel(P.row(m[1]))), '  ', m[2] || '', '  ', busy(P.exp) ? null : h('button.linkish', { type: 'button', onclick: guard(() => P.edit(m[1])) }, 'edit'));
  m = /^([\w.-]+\/[\w.-]+): (.*)$/.exec(l);
  if (m && P.exp.config.topos.includes(m[1])) return h('li', fileLink({ root: 'code', path: `unified_sim/topology/sets/${m[1]}.json`, label: m[1] }), ' ', m[2]);
  m = /^(\/\S+)\s*(.*)$/.exec(l);
  const f = m && (P.pf && P.pf.inputs || []).find(i => i.root && m[1].endsWith('/' + i.path));
  return h('li', f ? [fileLink({ root: f.root, path: f.path, label: m[1] }), ' ', m[2]] : l || ' ');
}
/** Where a problem is solved on this page or on another one. */
const remedy = (P, id) => /^cal\.(format|load)/.test(id) ? linkBtn('Change the settings in a new run', link('setup', { from: P.name }), { cls: 'sm', icon: 'edit' })
  : /^run\.limit/.test(id) ? btn('Change the time limit', () => P.limit.el.querySelector('input').focus(), { cls: 'sm' }) : /^(fault|case|time)\./.test(id) ? btn('Open the case list', () => P.tab('cases'), { cls: 'sm', icon: 'edit' })
  : /^cal\./.test(id) ? linkBtn('Open the folder calib', link(['exp', P.name, 'files'], { path: 'calib' }), { cls: 'sm', icon: 'files' }) : /^net\./.test(id) ? linkBtn('Choose other networks', link('setup', { from: P.name }), { cls: 'sm', icon: 'map' })
  : /^host\.(cpu|memory)/.test(id) ? btn('Change the number of parallel cases', () => P.jobs.el.querySelector('input').focus(), { cls: 'sm' })
    : /^host\.disk/.test(id) ? linkBtn('Open the overview', link('overview'), { cls: 'sm' })
      : /^py\.magneton\./.test(id) ? linkBtn('Open Magneton', link('algorithms'), { cls: 'sm', icon: 'algo' })
        : /^high\./.test(id) ? linkBtn('Change the settings in a new run', link('setup', { from: P.name }), { cls: 'sm' })
          : /^sim\.script/.test(id) ? fileLink({ root: 'exp:' + P.name, path: 'sim.sh' }) : null;

function checksPart(P) {
  const list = h('div.checks', { tabindex: 0, role: 'region', 'aria-label': 'list of checks' }), el = panel({ title: 'Checks', cls: 'checkpanel', bodyCls: 'flush', body: list, actions: h('span') });
  const ORDER = { fail: 0, warn: 1, info: 3, pass: 2 };
  const item = c => h('details.chk', { class: c.status, open: c.status === 'fail' || c.status === 'warn' }, h('summary', icon(COUNTS.find(x => x[0] === c.status)[1], 15), h('span', h('b', c.title), c.detail && h('span.mut', c.detail))),
    h('div.more', c.evidence ? h('ul.ev', c.evidence.split('\n').slice(0, 60).map(l => evidenceLine(P, l))) : h('p.small.dim', 'Nothing more was recorded.'), c.fix && h('div.fix', icon('bolt', 14), h('span', h('b', 'What to do: '), c.fix), remedy(P, c.id))));
  let sig = '';
  const draw = () => {
    const live = (P.exp.stages.check || {}).state === 'running', all = live ? checksOfLog(P.lines.check) : P.pf ? P.pf.checks : [], s = JSON.stringify([live, live && (P.lines.check || []).filter(l => l.startsWith('== ')).length, P.only, P.bad, all.map(c => [c.id, c.status, c.title, c.evidence.length])]);
    if (s === sig) return;
    sig = s;
    const groups = [...new Set(all.map(c => c.group))].map(g => ({ g, l: all.filter(c => c.group === g && (!P.only || c.status === P.only)).sort((a, b) => ORDER[a.status] - ORDER[b.status]) })).filter(x => x.l.length);
    if (!live) groups.sort((a, b) => Math.min(2, ORDER[a.l[0].status]) - Math.min(2, ORDER[b.l[0].status]));
    fill(el.querySelector('header > span:last-child'), P.only ? btn('Show all checks', () => { P.only = null; P.draw() }, { cls: 'sm' }) : live ? pill('running', (P.lines.check || []).filter(l => l.startsWith('== ')).map(l => l.slice(3)).pop() || 'starting') : all.length ? h('span.small.dim', `${all.length} in ${groups.length} groups`) : null);
    fill(list, groups.length ? groups.map(({ g, l }) => h('section', h('h3', g, h('span.sp'), ['fail', 'warn', 'pass', 'info'].map(k => { const n = l.filter(c => c.status === k).length; return n ? h('span.cnt', { class: k, title: `${n} ${k}` }, icon(COUNTS.find(x => x[0] === k)[1], 11), n) : null })), l.map(item)))
      : live ? h('div', { style: { padding: '14px' } }, spinner('The check is starting')) : P.bad ? emptyState({ icon: 'warn', title: 'The check cannot be read', text: P.bad, action: btn('Try again', () => P.reload(), { cls: 'pri', icon: 'refresh' }) }) : emptyState({ icon: 'clock', title: 'Not checked yet', text: 'The check looks at the simulator, networks, calibration, faults, times, free space and programs, and lists every setting and input file.', action: busy(P.exp) ? null : btn('Check now', async () => { await api.post(exp(P.name) + '/check', {}); await P.reload() }, { cls: 'pri', icon: 'refresh' }) }));
    list.scrollTop = live ? list.scrollHeight : 0;
  };
  return { el, draw };
}

/* ---------------------------------------------------------------- tabs: settings, input files, commands, cases, log */
/** Copies a text.  Without the clipboard permission (plain http, a browser inside another program) a selection does it. */
const copy = async (text, what) => {
  try { await navigator.clipboard.writeText(text) } catch (e) {
    const back = document.activeElement, a = h('textarea', { 'aria-hidden': 'true', style: { position: 'fixed', top: 0, opacity: 0 } });
    a.value = text;
    document.body.append(a);
    a.select();
    const done = document.execCommand('copy');
    a.remove();
    if (back) back.focus();
    if (!done) throw Error('The browser does not allow the page to copy. Select the text and press Ctrl+C.');
  }
  toast(`${what} copied`, 'ok', 2500);
};
const matches = (q, ...v) => !q || v.some(x => String(x ?? '').toLowerCase().includes(q));
const searchBox = (label, fn) => { const i = h('input', { type: 'search', placeholder: label, 'aria-label': label, oninput: () => fn(i.value.trim().toLowerCase()) }); return i };
/** Value of a setting as text with its unit; times also as a clock or date, switches as on and off.  A value that differs between
    the cases is a list. */
function showValue(x, v) {
  if (v === null || v === undefined || v === '') return DASH;
  const t = typeof v === 'object' ? JSON.stringify(v) : String(v), unit = x.unit && x.unit !== 'Unix s' ? ' ' + x.unit : '';
  if (argOf(x.key).type === 'bool' && /^(true|false|0|1)$/.test(t)) return /^(true|1)$/.test(t) ? 'on' : 'off';
  const c = (argOf(x.key).choices || []).find(c => same(c.value, t));
  if (c) return String(c.label).toLowerCase().includes(t.toLowerCase()) ? c.label : `${c.label} (${t})`;
  if (!/^-?[\d.]+(, -?[\d.]+)*$/.test(t)) return t;
  return t.split(', ').map(n => n.replace(/\.0+$/, '') + (+n === 1 ? unit.replace(/([a-z]{3})s$/, '$1') : unit) + (x.key === 'start_epoch' ? ` (${fmt.utc(+n, false)} UTC)` : /^fault_t[01]$/.test(x.key) ? ` (${clock(+n)})` : '')).join(', ');
}
/** The realism steps of the model as settings: switched off by the experiment's list, or by the build's own list when it is empty. */
function stepSettings(P) {
  const c = P.exp.config, own = String(c.realism_skip || ''), off = own.split(',').map(x => x.trim());
  return c.model === 'batch2' ? [] : (state.meta.realism_steps || []).map(x => { const d = x.default_on ? 'on' : 'off', v = !own || !x.switchable ? d : off.includes(x.id) ? 'off' : 'on'; return { group: 'Realism steps', key: x.id, label: x.title, value: v, default: d, changed: v !== d, unit: '', source: own ? 'list of the experiment' : 'list of the build', help: `${x.where}, round ${x.round}${x.switchable ? '' : ', always on'}` } });
}
function settingsTab(P) {
  const box = h('div.stack'), head = h('div.row');
  let q = '', only = false, sig = '';
  const draw = force => {
    const l = P.pf ? [...P.pf.settings, ...stepSettings(P)] : [], s = `${(P.pf || {}).created} ${l.length}`;
    if (s === sig && !force) return;
    sig = s;
    if (!l.length) return fill(box, emptyState({ icon: 'layers', title: 'No settings yet', text: 'The check lists every setting with its value, its default and where the value comes from.' }));
    const groups = [...new Set(l.map(x => x.group))].map(g => [g, l.filter(x => x.group === g && (!only || x.changed) && matches(q, x.label, x.key, x.help, x.value, x.source))]).filter(([, r]) => r.length);
    fill(box, groups.length ? groups.map(([g, r]) => {
      const n = r.filter(x => x.changed).length, fixed = r.every(x => x.source === 'fixed');
      return fold([h('span', g), h('span.badge', r.length), n ? h('span.chip.on', `${n} changed`) : null], table({ caption: g, wrap: true, rows: r, key: x => x.key, columns: [
        { key: 'label', label: 'Setting', width: '25%', render: (v, x) => h('div', h('div.row', x.changed && h('i.ch', { title: 'changed from the default' }), x.changed ? h('b', v) : v), v !== x.key && h('code.xs.dim', x.key)) },
        ...(fixed ? [] : [{ key: 'value', label: 'Value', width: '17%', render: (v, x) => h('span.mono.wrap-any', showValue(x, v)) }, { key: 'default', label: 'Default', width: '13%', render: (v, x) => h('span.mono.wrap-any.dim', v === null || v === '' ? 'no default' : showValue(x, v)) }, { key: 'source', label: 'Where it comes from', width: '15%', render: v => h('span.small.wrap-any', v) }]),
        { key: 'help', label: fixed ? 'Why it is fixed' : 'Meaning', sortable: false, render: v => h('span.small.mut', v || DASH) }] }), q || only || (!fixed && !/^(Model constants|Realism steps)/.test(g)));
    }) : h('p.mut', only && !l.some(x => x.changed) ? 'Nothing was changed: every setting has its default.' : `No ${only ? 'changed ' : ''}setting matches the search.`));
  };
  fill(head, seg({ label: 'which settings', value: 'all', items: [{ value: 'all', label: 'All' }, { value: 'changed', label: 'Changed only' }], onChange: v => { only = v === 'changed'; draw(true) } }), searchBox('search the settings', v => { q = v; draw(true) }), h('span.sp'), fileLink({ root: 'exp:' + P.name, path: 'experiment.json' }));
  return { el: h('div.stack', head, box), draw };
}
function inputsTab(P) {
  const head = h('div.row'), chips = h('div.chips');
  let q = '', role = '', sig = '';
  const t = table({ caption: 'input files', wrap: true, rows: [], key: x => (x.root || '') + x.path, empty: 'The check lists every file that the run reads, with size and checksum.', columns: [
    { key: 'path', label: 'File', render: (v, x) => x.root ? fileLink({ root: x.root, path: v, label: v }) : h('span.file', icon('file', 14), tip(h('span.mono.wrap-any', { tabindex: 0 }, v), 'This file lies outside the folders that the viewer opens.')) },
    { key: 'title', label: 'What it is', render: (v, x) => h('div', h('div', v), h('span.xs.dim', x.role)) }, { key: 'used_by', label: 'Read by' }, { key: 'size', label: 'Size', num: true, fmt: fmt.bytes },
    { key: 'md5', label: 'MD5', render: v => v ? h('button.linkish.mono', { type: 'button', title: `${v}\nclick to copy`, onclick: guard(() => copy(v, 'Checksum')) }, v.slice(0, 10)) : DASH }, { key: 'modified', label: 'Changed (UTC)', render: v => h('span.nowrap.num', v) }] });
  const draw = force => {
    const l = (P.pf || {}).inputs || [], s = `${(P.pf || {}).created} ${l.length}`;
    if (s === sig && !force) return;
    sig = s;
    all.hidden = !l.length;
    fill(chips, [...new Set(l.map(x => x.role))].map(r => h('button.chip', { type: 'button', class: role === r ? 'on' : '', 'aria-pressed': String(role === r), onclick: () => { role = role === r ? '' : r; draw(true) } }, r, h('span.badge', l.filter(x => x.role === r).length))));
    t.set(l.filter(x => (!role || x.role === role) && matches(q, x.path, x.title, x.role, x.used_by, x.md5)));
  };
  const all = linkBtn('Download all input files', apiUrl(exp(P.name) + '/inputs'), { cls: 'sm pri', icon: 'down', download: '', title: 'One .tar.gz with every file below, MD5SUMS.txt and the commands as commands.sh' });
  fill(head, searchBox('search the input files', v => { q = v; draw(true) }), all);
  return { el: h('div.stack', head, chips, t), draw };
}
function commandsTab(P) {
  let sig = '', list = [], cur = null;
  /** what sim_wrap.py sets before it starts the program: the folder of the ns-3 libraries, and the ns-3 log of the debug build */
  const env = c => {
    const debug = c.program.endsWith('-debug'), log = P.exp.config.ns3_log || {}, full = x => /\*\*$|prefix_time/.test(x) ? x : x + '|prefix_time|prefix_node';
    return [`LD_LIBRARY_PATH=${c.program.replace(/bin\/[^/]+$/, debug ? 'ns3-debug' : 'ns3')}/build/lib`, debug && log.on && log.components && `NS_LOG='${log.components.split(':').map(full).join(':')}'`].filter(Boolean);
  };
  const text = c => [...env(c), c.program, ...c.args.map(a => /[^\w./=:,@#-]/.test(a) ? `'${a}'` : a)].join(' \\\n  ');
  const save = () => {
    const a = h('a', { href: URL.createObjectURL(new Blob(['#!/bin/sh\n', ...list.map(x => `\n# ${x.case_id}\n${text(x)}\n`)], { type: 'text/x-sh' })), download: P.name + '_commands.sh' });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  };
  const pick = h('select', { 'aria-label': 'case of the command', onchange: () => P.select(pick.value) }), view = h('div.stack'), count = h('span');
  const head = h('div.row', h('div', { style: { flex: 1, minWidth: '240px' } }, pick), btn('Copy the command', () => copy(text(cur).replace(/ \\\n */g, ' '), 'Command'), { icon: 'copy', cls: 'sm' }), btn(count, save, { icon: 'down', cls: 'sm' }));
  const meaning = a => {
    const k = (/^--(\w+)/.exec(a) || [])[1], own = { faults: 'The faults of this case', emitOrigState: 'Codes of the original simulator' }[k], f = own || state.meta.arguments.flatMap(g => g.args).find(x => ((x.flag || '').match(/--\w+/g) || []).includes('--' + k));
    return own || (f ? f.label : ((state.meta.fixed || {})['mw-unified.cc'] || {})[k] || '');
  };
  const draw = () => {
    list = (P.pf || {}).commands || [];
    const s = `${(P.pf || {}).created} ${list.length} ${P.sel}`;
    if (s === sig) return;
    sig = s;
    head.hidden = !list.length;
    if (!list.length) return fill(view, emptyState({ icon: 'bolt', title: 'No commands yet', text: 'The check writes down the simulator command of every case.' }));
    const c = cur = list.find(x => x.case_id === P.sel) || list[0];
    fill(pick, list.map(x => h('option', { value: x.case_id, selected: x === c }, x.case_id)));
    count.textContent = list.length > 1 ? `Download all ${list.length} (.sh)` : 'Download (.sh)';
    fill(view, h('div.cols.cmd', codeView(text(c)), table({ caption: 'arguments of the command', wrap: true, rows: c.args.map((a, i) => ({ i, k: a.split('=')[0], v: a.slice(a.indexOf('=') + 1), t: meaning(a) })), key: x => x.i, columns: [{ key: 'k', label: 'Argument', sortable: false, render: v => h('code.nowrap', v) }, { key: 'v', label: 'Value', sortable: false, render: v => h('code.wrap-any', v) }, { key: 't', label: 'Setting', sortable: false, render: v => h('span.small.mut', v) }] })),
    h('p.small.mut', 'The runner starts this command; sim_wrap.py adds the live trace. It also runs by hand in the container (docker compose exec simulator sh) with another --outDir. Writer, format check, translator and Magneton follow with their own commands, which are in the log of the case.'));
  };
  return { el: h('div.stack', head, view), draw };
}

/** The case list: one row per case; changes are collected here and saved together, then the check runs again. */
function casesTab(P) {
  const bar = h('div.draftbar', { hidden: true }), head = h('div.row'), out = h('div');
  let q = '', sig = '';
  const head_ = h('span.help.small.dim'), when = c => { const f = faultsOf(c); return f.length ? `${clock(Math.min(...f.map(x => x.t0)))} to ${f.some(x => x.t1 === null) ? 'the end' : clock(Math.max(...f.map(x => x.t1)))}` : DASH };
  const what = c => { const f = faultsOf(c); return f.length ? f.map(x => `${fmt.scen(x.id)} on ${x.target}${Object.entries(x.params).map(([k, v]) => `, ${k} ${v}`).join('')}`).join('; ') : c.faults || 'no fault' };
  const mark = c => c.mark ? pill(c.mark === 'removed' ? 'warn' : 'info', c.mark) : pill(c.state, { interrupted: 'cut off' }[c.state]);
  const act = c => c.mark === 'removed' ? btn('Undo', () => { c.mark = c.was || ''; P.drafted() }, { cls: 'sm undo' }) : h('span.acts-cell', btn('', () => P.edit(c.case_id), { cls: 'ghost sm icon', icon: 'edit', label: `edit ${c.case_id}`, title: 'edit', disabled: !!busy(P.exp) }),
    btn('', () => P.copy(c), { cls: 'ghost sm icon', icon: 'copy', label: `copy ${c.case_id}`, title: 'copy this case', disabled: !!busy(P.exp) }), btn('', () => P.remove(c), { cls: 'ghost sm icon', icon: 'trash', label: `remove ${c.case_id}`, title: 'remove from the list', disabled: !!busy(P.exp) }),
    c.faults ? btn('', () => P.ask(c), { cls: 'ghost sm icon', icon: 'target', label: `ask the simulator about ${c.case_id}`, title: 'ask the simulator whether the fault is valid' }) : null,
    c.state && c.state !== 'waiting' && !c.mark ? h('a.btn.ghost.sm.icon', { href: link(['exp', P.name, 'files'], { path: 'cases/' + c.case_id }), title: 'files of this case', 'aria-label': `files of ${c.case_id}` }, icon('files', 13)) : null);
  const t = table({ caption: 'cases', rows: [], key: c => c.case_id, onRow: c => { P.select(c.case_id); P.showMap() }, selected: P.sel, height: 'max(62vh, calc(100vh - 240px))', columns: [
    { key: 'case_id', label: 'Case', render: (v, c) => h('span.row.nw', { title: v }, faultsOf(c).length ? faultsOf(c).slice(0, 3).map(f => h('span.chip.truthy', fmt.scen(f.id))) : h('span.chip', 'BASE'), h('span.mono.ell', ownTag(v))) },
    { key: 'topo', label: 'Network', render: (v, c) => h('span.ell', { title: `${c.set}/${v}, ${c.n_sites} sites, ${c.n_links} links` }, v) },
    { key: 'faults', label: 'Fault and target', render: (v, c) => h('span.ell.wide', { title: `${v || 'no fault'}${ownSteps(P, c)}\n${c.target_why || ''}` }, what(c) + ownSteps(P, c)) }, { key: 'fault_t0', label: 'Active', sort: (v, c) => (faultsOf(c)[0] || {}).t0, render: (v, c) => h('span.num.nowrap', when(c)) },
    { key: 'sim_hours', label: 'Hours', num: true, sort: v => +v, render: v => fmt.num(+v, 2) }, { key: 'win_start_utc', label: 'Window', render: (v, c) => h('span.num.nowrap', { title: `${v} UTC, baseline ${c.win_baseline_hours} h before it` }, `${String(v).slice(11, 16)} + ${fmt.num(+c.win_hours, 2)} h`) },
    { key: 'seed', label: 'Seed', num: true, sort: v => +v }, { key: 'calib_pop', label: 'Calibration' }, { key: 'fidelity', label: 'Traffic', render: (v, c) => v === 'high' ? 'packets' : 'fluid' },
    { key: 'state', label: 'State', sort: (v, c) => c.mark || v, render: (v, c) => h('span', { title: c.error || '' }, mark(c)) },
    { key: 'ranks', label: 'Rank (window / onset)', num: true, title: 'place of the true root cause in the answer of Magneton: with the analysis window, then with the 15 minutes after the start of the fault; not ranked: the answer does not name it', sort: (v, c) => c.mark ? null : ((v || {}).window || {}).magneton, render: (v, c) => h('span.num.nowrap', c.mark || c.state !== 'done' || !c.faults ? DASH : ['window', 'onset'].map(p => fmt.rank(((v || {})[p] || {}).magneton, c.universe)).join(' / ')) }, { key: 'x', label: '', sortable: false, render: (v, c) => act(c) }] });
  t.classList.add('cases');
  const changes = () => (P.draft || []).filter(c => c.mark);
  const draw = () => {
    const rows = P.rows(), b = busy(P.exp), s = JSON.stringify([q, b, rows.map(c => [c.case_id, c.faults, c.state, c.mark, c.seed, c.sim_hours, c.win_start_utc, c.win_hours, c.calib_pop])]);
    bar.hidden = !P.draft;
    if (P.draft) { const n = changes().length; fill(bar, icon('edit', 15), h('b', `${many(n, 'change')} not saved`), h('span.small.mut', 'Saving starts the check again. Changed cases run again; their old result moves to the folder replaced/.'), h('span.sp'), btn('Discard', async () => { if (await confirmBox({ title: 'Discard the changes?', text: `${many(n, 'change')} of the case list are dropped.`, ok: 'Discard', danger: true })) { P.draft = null; P.drafted() } }, { cls: 'sm' }), btn('Save the case list', P.save, { cls: 'sm pri', icon: 'check', disabled: !!b })) }
    const a = P.exp.answer, ranked = rows.some(c => c.state === 'done' && c.faults);
    head_.textContent = `${ranked && a ? `Ranks: Magneton ${a.label}. ` : ''}A click on a row shows the case on the map.`;
    if (s === sig) { t.select(P.sel); return }
    sig = s;
    const x = P.exp, bad = rows.filter(c => c.state === 'failed' && !c.mark), left = Object.entries(x.topologies || {}).flatMap(([k, v]) => [...(v.error ? [[k, v.error]] : []), ...Object.entries(v.skipped || {}).map(([a, w]) => [`${fmt.topo(k)}, ${fmt.scen(a)}`, w])]);
    fill(out, b && note('info', `${DOING[b]}. The list can be edited when that ends or is stopped.`), bad.length ? note('fail', h('p', h('b', `${many(bad.length, 'case')} failed`)), h('ul.small', bad.slice(0, 6).map(c => h('li', h('button.linkish', { type: 'button', onclick: () => P.select(c.case_id) }, caseLabel(c)), `: ${c.error || 'no message'} `, c.stage && fileLink({ root: 'exp:' + P.name, path: `cases/${c.case_id}/${c.stage}.log` }))))) : null,
      left.length ? fold([h('span', many(left.length, 'scenario or network', 'scenarios or networks') + ' left out'), pill('warn', 'see why')], h('ul.small', left.map(([k, w]) => h('li', h('b', k), ': ', w)))) : null);
    t.set(rows.filter(c => matches(q, c.case_id, c.faults, what(c), c.state, c.calib_pop)));
    t.select(P.sel);
  };
  fill(head, searchBox('search the cases', v => { q = v; draw() }), btn('Add a case', () => P.add(), { icon: 'plus', cls: 'sm' }), h('span.sp'), fileLink({ root: 'exp:' + P.name, path: 'cases.csv' }), head_);
  return { el: h('div.stack', bar, head, out, t), draw };
}

function logTab(P) {
  const slot = h('div');
  return { el: slot, draw(shown) { if (shown && P.log.el.parentNode !== slot && !P.working) { fill(slot, P.log.el); P.log.setHeight('max(320px, calc(100vh - 200px))') } } };
}

/** A panel with five parts, and the bar that leads to them and back to the checks and the map.  The bar stays in view, so every part is
    one click away from the first screen.  A part is drawn when it is shown. */
function tabsPart(P) {
  const all = { settings: settingsTab(P), inputs: inputsTab(P), cases: casesTab(P), commands: commandsTab(P), log: logTab(P) }, NAMES = { settings: 'Settings', inputs: 'Input files', cases: 'Cases', commands: 'Simulator commands', log: 'Log' };
  const body = h('div', { role: 'tabpanel' }), bar = h('nav.tabhead', { 'aria-label': 'parts of this page' }), el = h('section.panel.tabbed', h('div.body', body));
  let cur = P.params.tab in all ? P.params.tab : 'settings', top = true, badges = '', strip = null;
  const badge = { settings: () => P.pf ? [...P.pf.settings, ...stepSettings(P)].filter(s => s.changed).length || undefined : undefined, inputs: () => ((P.pf || {}).inputs || []).length || undefined, cases: () => P.rows().length || undefined, commands: () => undefined, log: () => undefined };
  const draw = () => {
    const b = JSON.stringify(Object.values(badge).map(f => f() ?? 0));
    if (b !== badges) {
      badges = b;
      const had = bar.contains(document.activeElement);
      fill(bar, strip = tabs({ label: 'parts of this page', value: top ? 'top' : cur, onChange: show,
        items: [{ id: 'top', label: 'Checks and map' }, ...Object.keys(all).map(id => ({ id, label: NAMES[id], badge: id === 'settings' && badge[id]() ? badge[id]() + ' changed' : badge[id]() }))] }));
      if (had) strip.querySelector('[aria-selected=true]').focus({ preventScroll: true });
    }
    if (body.firstChild !== all[cur].el) fill(body, all[cur].el);
    all[cur].draw(true);
  };
  /** while a click scrolls the page, the mark in the bar stays on the part that was asked for */
  let going = 0;
  const mark = id => { top = id === 'top'; if (strip) strip.set(id) };
  const show = (id, how = 'smooth') => {
    going = Date.now() + 900;
    setQuery({ tab: id === 'top' ? null : id });
    if (id !== 'top') { cur = id; draw() }
    mark(id);
    if (id === 'top') el.closest('#view').scrollTo({ top: 0, behavior: how }); else el.scrollIntoView({ block: 'start', behavior: how });
  };
  const spy = () => { if (Date.now() > going && el.isConnected) { const id = el.getBoundingClientRect().top < innerHeight * .45 ? cur : 'top'; if ((id === 'top') !== top) mark(id) } };
  return { el, bar, draw, spy, open: show, wanted: P.params.tab in all ? P.params.tab : null };
}

/* ---------------------------------------------------------------- the page */
export default {
  id: 'check', title: 'Check',
  async mount(el, { name, params }) {
    el.classList.add('pg-check');
    const P = { name, params, exp: state.exp, pf: null, only: null, draft: DRAFTS.get(name) || null, checked: new Map(), lines: {}, working: false, sel: null, log: logConsole({ title: 'log of the stages', name: name + '_stages', height: '360px' }) };
    /* ---------- cases: saved rows or the draft */
    P.rows = () => P.draft || P.exp.cases;
    P.row = id => P.rows().find(c => c.case_id === id);
    P.shown = () => P.rows().length ? P.rows() : plannedRows(P.exp.config);
    P.at = id => P.shown().find(c => c.case_id === id);
    P.drafted = () => { if (P.draft && !P.draft.some(c => c.mark)) P.draft = null; if (P.draft) DRAFTS.set(name, P.draft); else DRAFTS.delete(name); if (!P.at(P.sel)) first(); P.draw() };
    const free_ = () => { if (busy(P.exp)) throw Error(`${DOING[busy(P.exp)]}. Wait for the end or stop it, then edit the list.`) };
    /* md5: the case list that the draft started from; the server refuses a draft of an older list */
    const begin = () => { free_(); P.draft ??= Object.assign(P.exp.cases.map(c => ({ ...c, from: c.case_id, mark: '' })), { md5: P.exp.cases_md5 }); return P.draft };
    const base = c => P.exp.cases.find(x => x.case_id === c.from) || c;
    const free = c => { const { tag } = caseParts(c.case_id), stem = tag.replace(/_\d+$/, '').slice(0, 46), pre = [c.set, c.topo, c.fidelity].join('/') + '/'; let n = 2; while (P.rows().some(x => x.case_id === `${pre}${stem}_${n}`)) n++; return `${pre}${stem}_${n}` };
    P.edit = id => { free_(); const c = P.row(id), b = { ...base(c) }; editCase(P, c, b, r => { if (COLS.every(k => r[k] === c[k])) return; const d = begin().find(x => x.case_id === id); Object.assign(d, r, { mark: d.mark === 'new' ? 'new' : COLS.some(k => r[k] !== b[k]) ? 'changed' : '' }); P.sel = d.case_id; P.drafted() }) };
    P.copy = c => { const d = begin(), o = P.row(c.case_id), n = { ...o, case_id: free(o), mark: 'new', state: 'waiting', preview: o.preview }; d.splice(d.indexOf(o) + 1, 0, n); P.sel = n.case_id; P.drafted() };
    P.add = () => {
      free_();
      const l = P.rows(), near = P.row(P.sel) || l[0], o = l.find(c => c.set === near.set && c.topo === near.topo && !c.faults) || near, pre = [o.set, o.topo, o.fidelity].join('/') + '/';
      let n = 1;
      while (l.some(x => x.case_id === `${pre}MY_${n}`)) n++;
      const c = { ...o, case_id: `${pre}MY_${n}`, from: o.from || o.case_id, mark: 'new', state: 'waiting', error: '', preview: [], faults: '' };
      editCase(P, c, { ...c }, r => { const d = begin(); d.splice(d.findIndex(x => x.case_id === o.case_id) + 1, 0, { ...c, ...r }); P.sel = r.case_id; P.drafted() });
    };
    P.remove = c => { const d = begin(), o = P.row(c.case_id); if (o.mark === 'new') d.splice(d.indexOf(o), 1); else { o.was = o.mark; o.mark = 'removed' } P.drafted() };
    P.save = async () => {
      const rows = P.draft.filter(c => c.mark !== 'removed').map(c => ({ from: c.from, ...Object.fromEntries(COLS.map(k => [k, c[k] ?? ''])) }));
      if (!rows.length) throw Error('The list needs at least one case. Keep one, or move the whole experiment to the trash on the overview.');
      const gone = P.draft.filter(c => c.mark === 'removed').length, lost = P.draft.filter(c => c.mark === 'changed' && base(c).state === 'done').length;
      if ((gone || lost) && !await confirmBox({ title: 'Save the case list?', text: [gone && `${many(gone, 'case')} will be removed from the list.`, lost && `${many(lost, 'finished case')} will run again.`, `${gone + lost === 1 ? 'The old result moves' : 'The old results move'} to the folder replaced/ of this experiment.`].filter(Boolean).join(' '), ok: 'Save the case list' })) return;
      try { await api.post(exp(name) + '/cases', { rows, md5: P.draft.md5 || undefined }) } catch (e) {
        if (!/another window/.test(e.message)) throw e;
        throw Error('The case list was changed in another window, so your changes are not saved. Note them, press Discard, and make them again in the new list.');
      }
      P.draft = null; DRAFTS.delete(name); P.checked.clear(); P.lines.check = [];
      toast('The case list is saved; the check runs again.', 'ok');
      await P.reload();
      el.parentNode.scrollTo({ top: 0, behavior: 'smooth' });
    };
    /** asks the simulator's own parser (15 simulated minutes); the answer is remembered for this fault string */
    P.ask = async (c, quiet) => {
      const r = await api.post('topology/try-fault', { set: c.set, name: c.topo, faults: c.faults, sim_flags: P.exp.config.sim_flags, ...simOf(P, c) });
      P.checked.set(c.case_id, { faults: c.faults, how: r.ok ? 'checked' : 'refused', truth: r.truth, text: r.ok ? `${r.message} The run of 15 simulated minutes took ${fmt.dur(r.seconds)}.` : r.message });
      if (quiet) return;
      toast(r.ok ? r.message : 'The simulator refuses it: ' + r.message, r.ok ? 'ok' : 'fail');
      P.select(c.case_id);
    };
    /* ---------- drawing */
    const part = { verdict: verdictPart(P), work: workPart(P), checks: checksPart(P), net: networkPart(P), tabs: tabsPart(P) };
    const mid = splitter(part.checks.el, part.net.el, { share: .44, min: 320, store: 'check' });
    mid.classList.add('mid');
    const first = () => { const l = P.shown(); P.sel = (l.find(c => c.case_id === params.case) || l.find(c => c.faults) || l[0] || {}).case_id || null };
    P.select = id => { P.sel = id; setQuery({ case: id }); part.net.draw(); part.tabs.draw() };
    P.tab = id => part.tabs.open(id);
    P.showMap = () => part.net.el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    let netSig = '';
    P.draw = () => {
      P.working = part.work.draw();
      part.verdict.draw(); part.checks.draw(); part.tabs.draw();
      const none = !P.exp.cases.length, beside = none || P.working && (P.exp.stages.check || {}).state === 'running';
      if (beside !== (part.checks.el.parentNode === part.work.left)) { if (beside) part.work.left.append(part.checks.el); else mid.prepend(part.checks.el) }
      part.checks.el.hidden = none; part.tabs.el.hidden = part.tabs.bar.hidden = none;
      if (mid.classList.contains('solo') !== beside) { mid.classList.toggle('solo', beside); part.net.resize() }
      const c = P.at(P.sel), s = JSON.stringify([P.sel, busy(P.exp) === 'cases', P.shown().map(x => x.case_id).join(), c && [c.faults, c.seed, c.sim_hours, c.win_start_utc, c.win_hours, c.win_baseline_hours, c.calib_pop, c.state === 'done', (c.preview || []).length]]);
      if (s !== netSig) { netSig = s; part.net.draw() }
    };
    let seen = '';
    /** reads the check again when a new one was written; the first fault case is shown as soon as there is a case list */
    P.refresh = async x => {
      const was = P.at(P.sel), guess = was && was.virtual && !was.faults && x.cases.length;
      P.exp = x;
      const s = JSON.stringify([x.preflight, x.cases.map(c => c.case_id + c.faults).join()]);
      if (s !== seen) { seen = s; try { const r = await api.get(exp(name) + '/check'); P.pf = r.created ? r : null; P.bad = '' } catch (e) { seen = ''; P.bad = e.message } if (guess || !P.at(P.sel)) first() }
      P.draw();
    };
    P.reload = async () => { seen = ''; await P.refresh(await loadExp(name).catch(() => loadExp(name))) };
    first();
    const lost = h('div', { hidden: true }, note('warn', 'The dashboard server does not answer. This is the last known state; the page goes on by itself when the server is back.'));
    add(el, lost, part.verdict.el, part.tabs.bar, part.work.el, mid, part.tabs.el);
    await P.refresh(state.exp);
    el.parentNode.addEventListener('scroll', part.tabs.spy, { passive: true });
    if (part.tabs.wanted && !part.tabs.el.hidden) requestAnimationFrame(() => part.tabs.open(part.tabs.wanted, 'auto'));
    /* ---------- the stream: logs of all stages and changes of their state; the browser reconnects, except after a refused request */
    let held = false, st = null, quiet = 0, again = 0, was = JSON.stringify(Object.entries(state.exp.stages).map(([k, v]) => [k, v.state]));
    /* a line keeps the time of its arrival, also when the log is filled again or comes a second time; lines from before this visit
       have none, and without any time the column goes */
    const stamps = new Map(), stampOf = (k, l) => stamps.get(k + '\n' + l) || '';
    const write = (k, lines) => {
      for (let i = 0, j; i < lines.length; i = j) {
        const tm = stampOf(k, lines[i]);
        for (j = i + 1; j < lines.length && stampOf(k, lines[j]) === tm;) j++;
        if (tm) P.log.el.classList.remove('notime');
        P.log.push('stage:' + k, lines.slice(i, j), null, tm);
      }
    };
    const refill = () => { P.log.clear(); P.log.el.classList.add('notime'); for (const k of Object.keys(STAGES)) write(k, P.lines[k] || []) };
    /** the server is there but does not know this experiment any more */
    const missing = async () => {
      const e = await api.get(exp(name)).catch(e => e);
      if (P.gone || !(e instanceof Error) || !/^no experiment/.test(e.message)) return;
      P.gone = true;
      clearTimeout(quiet); clearTimeout(again); st.close();
      DRAFTS.delete(name);
      fill(el, emptyState({ icon: 'trash', title: `${name} is not here any more`, text: 'This experiment was moved to the trash. The Overview page can bring it back from there.', action: linkBtn('Overview', link('overview'), { cls: 'pri', icon: 'overview' }) }));
    };
    const connect = () => { if (st) st.close(); st = stream(name, null, {
      open: () => { clearTimeout(quiet); quiet = 0; lost.hidden = true; P.lines = {}; held = true; setTimeout(() => { held = false; refill() }, 900) },
      error: closed => { quiet ||= setTimeout(() => { lost.hidden = false }, 4000); if (closed && !P.gone) { clearTimeout(again); again = setTimeout(connect, 5000); missing() } },
      log: e => {
        const k = e.src.replace('stage:', '');
        if (!e.old) for (const l of e.lines) stamps.set(k + '\n' + l, fmt.utcClock());
        P.lines[k] = (e.reset ? [] : P.lines[k] || []).concat(e.lines).slice(-5000);
        if (!held) { if (e.reset) refill(); else write(k, e.lines) }
        if (P.working) part.work.draw();
        if (k === 'check') part.checks.draw();
      },
      snapshot: s => { const now = JSON.stringify(Object.entries(s.stages).map(([k, v]) => [k, v.state])); if (now !== was) { was = now; P.reload().then(() => bus.emit('stages')).catch(() => {}) } },
    }) };
    connect();
    const view = el.parentNode, leave = e => { if (DRAFTS.size) e.preventDefault() };
    addEventListener('beforeunload', leave);
    return { update: x => P.refresh(x), unmount() { P.gone = true; st.close(); clearTimeout(quiet); clearTimeout(again); view.removeEventListener('scroll', part.tabs.spy); part.net.destroy(); removeEventListener('beforeunload', leave) } };
  },
};
