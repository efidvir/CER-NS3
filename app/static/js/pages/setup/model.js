/* Settings of a new run (DESIGN.md 4.3 and 9.1): the working example, reading and writing values at the catalogue's
   paths, the request for the server, the draft of this browser, the number of cases and the estimated time.
   Settings = {name, auto, notes, topos, scenarios, base, cases, v}; v holds only arguments that differ from their default, base is
   the wish for a run without any fault. */
import { api, exp, fmt, mem, DASH } from '../../core.js';

const DRAFT = 'setup.draft', H = 3600;
export const uid = () => Math.random().toString(36).slice(2, 9);
export const given = v => v !== null && v !== undefined && v !== '';
export const NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,50}$/;
/** names that the runner gives its own cases */
export const RESERVED = /^(BASE|[PN]-\d+)(_s\d+)?$/;

/* ---------------------------------------------------------------- values */
const flat = x => x === true || x === 'true' ? '1' : x === false || x === 'false' ? '0' : String(x ?? '');
/** Are two values of an argument the same for the program? */
export const same = (a, b) => flat(a) === flat(b);
const at = (o, path) => path.split('.').reduce((x, k) => x === null || x === undefined ? undefined : x[k], o);
function put(o, path, v) {
  const k = path.split('.'), last = k.pop();
  k.reduce((x, p) => x[p] = x[p] ?? {}, o)[last] = v;
}
/** A value of a stored configuration in the type of its argument; simulator options are stored as texts. */
function typed(a, v) {
  if (!given(v) || Array.isArray(v)) return v;
  if (a.type === 'number' || a.type === 'int') return Number(v);
  return a.type !== 'bool' ? v : typeof a.default === 'number' ? +flat(v) : flat(v) === '1';
}

/* ---------------------------------------------------------------- time */
/** 'hh:mm[:ss]' or '+1d hh:mm' from the start of the run -> seconds; null when it is something else */
export function parseClock(t) {
  const m = /^(?:\+?(\d{1,2})\s*d\s+)?(\d{1,3}):([0-5]\d)(?::([0-5]\d))?$/.exec(String(t).trim());
  return m ? (+m[1] || 0) * 86400 + +m[2] * H + +m[3] * 60 + (+m[4] || 0) : null;
}
export const CLOCK_HINT = 'Write the time as hh:mm from the start of the run, for example 14:00.';
export const clockText = s => given(s) ? fmt.clock(+s, s % 60 !== 0) : '';
/** 'YYYY-MM-DD hh:mm' (UTC) or Unix seconds -> Unix seconds */
export function epochOf(v) {
  if (typeof v === 'number' || /^\d+$/.test(String(v))) return +v;
  const t = Date.parse(String(v).replace(' ', 'T').slice(0, 16) + ':00Z');
  return Number.isNaN(t) ? null : t / 1000;
}
export const utcText = e => fmt.utc(e, e % 60 !== 0);

/* ---------------------------------------------------------------- example, draft, request */
const PREFER = ['generator_real', 'real_anon_rz', 'real_anon'];
/** The network of the example: about 70 sites, from a set with real connectivity when there is one. */
function exampleTopo(sets) {
  const all = sets.flatMap(s => s.items.filter(i => i.sites).map(i => ({ key: `${s.id}/${i.name}`, far: Math.abs(i.sites - 70), order: (PREFER.indexOf(s.id) + 1) || 9 })));
  return all.sort((a, b) => a.order - b.order || a.far - b.far).slice(0, 1).map(x => x.key);
}
export const example = (sets, meta) => ({ name: '', auto: true, notes: '', topos: exampleTopo(sets), scenarios: meta.scenarios.slice(0, 1).map(s => s.id), base: false, cases: [], v: {} });

/** Settings from a configuration (POST exp/<name>/duplicate). */
export function fromConfig(cfg, args) {
  const v = {}, fault = f => ({ key: uid(), id: f.id, target: String(f.target), params: { ...f.params }, t0: f.t0, t1: f.t1 ?? null });
  for (const a of args.values()) {
    const x = typed(a, (a.path && at(cfg, a.path)) ?? (cfg.args || {})[a.key]);
    if (given(x) && !same(x, a.default)) v[a.key] = x;
  }
  const scenarios = (cfg.scenarios || []).filter(x => x !== 'BASE');
  return {
    name: cfg.name || '', auto: false, notes: cfg.notes || '', topos: [...(cfg.topos || [])], scenarios, base: !scenarios.length && !(cfg.custom_cases || []).length, v,
    cases: (cfg.custom_cases || []).map(c => ({ key: uid(), tag: c.tag, topo: c.topo, fidelity: c.fidelity || 'low', faults: (c.faults || []).map(fault) })),
  };
}
/** A fault as the server takes it, without what only the form needs. */
export const plainFault = f => ({ id: f.id, target: f.target, params: f.params, t0: f.t0, t1: f.t1 });
/** Does the run have a fault, automatic or placed on a chosen network? */
export const anyFaults = s => s.scenarios.length > 0 || s.cases.some(c => s.topos.includes(c.topo));
/** The configuration the server takes.  used(arg) = the argument applies with the present settings. */
export function toConfig(s, args, used) {
  const cfg = {
    version: 2, name: s.name, notes: s.notes, topos: s.topos, scenarios: s.base && !anyFaults(s) ? ['BASE'] : s.scenarios, args: {}, sim_flags: {}, ns3_log: { on: false, components: '' }, algorithm: { version: 'builtin', options: {}, auto: true },
    custom_cases: s.cases.filter(c => s.topos.includes(c.topo)).map(c => ({ tag: c.tag, topo: c.topo, fidelity: c.fidelity, faults: c.faults.map(plainFault) })),
  };
  for (const a of args.values()) {
    const path = a.path || 'args.' + a.key, own = a.key in s.v && used(a);
    /* the runner fills in what is missing in these three; the other places need a value */
    const lazy = /^(args|sim_flags|algorithm\.options)\./.test(path), v = own ? s.v[a.key] : lazy ? null : a.default;
    if (given(v)) put(cfg, path, v);
  }
  return cfg;
}
export const draft = {
  load() { const d = mem.get(DRAFT, null); return d && d.s && Array.isArray(d.s.topos) && Array.isArray(d.s.cases) ? d : null },
  save: s => mem.set(DRAFT, { t: Date.now(), s }),
  drop: () => mem.set(DRAFT, null),
};

/* ---------------------------------------------------------------- names */
/** base, or base_2, base_3 ... while used(name) */
export function free(base, used) {
  if (!used(base)) return base;
  for (let i = 2; ; i++) if (!used(`${base}_${i}`)) return `${base}_${i}`;
}
/** A free name that says what the run is about: R1_real_s001_n70, 4faults_2networks */
export function autoName(s, label, taken) {
  const own = s.cases.filter(c => s.topos.includes(c.topo)).flatMap(c => c.faults.map(f => f.id)), ids = [...new Set([...s.scenarios, ...own])].map(i => label(i).replace('-', '')), n = s.topos.length;
  const what = !ids.length ? s.base ? 'BASE' : 'run' : ids.length < 4 ? ids.join('_') : ids.length + 'faults';
  const where = n === 1 ? fmt.topo(s.topos[0]).split('__').pop().replace(/[^A-Za-z0-9_-]+/g, '_') : n ? n + 'networks' : '';
  return free([what, where].filter(Boolean).join('_').slice(0, 46), x => taken.has(x));
}

/* ---------------------------------------------------------------- number of cases and time */
/** the argument seeds: a number of repetitions, or the list of seeds of a copied run */
export const seedCount = x => Array.isArray(x) ? x.length : Math.max(1, Math.round(+x) || 1);
/** Every planned case as prepare_cases.py makes them: BASE and the automatic faults per network, fidelity and seed, the own
    cases once per seed, and one more BASE where an own case has a fidelity of its own. */
export function plan(s, get, sites) {
  const fid = get('fidelity'), auto = fid === 'both' ? ['low', 'high'] : [fid === 'high' ? 'high' : 'low'], seeds = seedCount(get('seeds')), rows = [];
  for (const topo of s.topos) {
    const own = s.cases.filter(c => c.topo === topo);
    const row = (fidelity, kind, n = 1) => { if (n) rows.push({ topo, set: topo.split('/')[0], sites: sites(topo), fidelity, kind, n: n * seeds }) };
    for (const f of auto) { row(f, 'base'); row(f, 'auto', s.scenarios.length) }
    for (const f of new Set(own.map(c => c.fidelity))) { if (!auto.includes(f)) row(f, 'base'); row(f, 'own', own.filter(c => c.fidelity === f).length) }
  }
  const n = kind => rows.filter(r => !kind || r.kind === kind).reduce((a, r) => a + r.n, 0);
  return { rows, total: n(), base: n('base'), auto: n('auto'), own: n('own'), seeds, fidelities: [...new Set(rows.map(r => r.fidelity))] };
}

/** What finished cases needed on this machine: [{set, fid, rate, debug, n, h, sim, rest}], seconds of the simulator and of the
    stages after it; debug = with the ns-3 log, which needs the debug build.  Read when the server cannot estimate. */
export async function measured(exps) {
  const out = [];
  for (const e of exps.filter(x => x.done).slice(0, 30)) {
    try {
      const d = await api.get(exp(e.name)), debug = !!(d.config.ns3_log || {}).on;
      for (const c of d.cases) {
        const t = c.stages_s || {}, rest = Object.values(t).reduce((a, x) => a + (+x || 0), 0) - t.sim;
        if (c.state === 'done' && +t.sim > 0 && +c.n_sites && +c.sim_hours) out.push({ set: c.set, fid: c.fidelity, rate: +c.rate_scale, debug, n: +c.n_sites, h: +c.sim_hours, sim: +t.sim, rest });
      }
    } catch (err) { /* this experiment gives no measurement */ }
  }
  return out;
}
const median = a => [...a].sort((x, y) => x - y)[Math.floor(a.length / 2)];
/** Seconds of one case: the measured cases with the nearest simulated time, scaled in hours (both parts have a fixed share:
    loading the network, starting the programs) and interpolated over the number of sites (power law).  Preferred are cases of the
    same build, at high fidelity those with the same rate scale (it decides about the number of packets), and of the same set. */
function caseSeconds(m, { fidelity: fid, set, sites: n }, { hours, rate, debug }) {
  const prefer = (l, f) => l.some(f) ? l.filter(f) : l;
  const x = [r => r.debug === debug, r => fid === 'low' || r.rate === rate, r => r.set === set].reduce(prefer, m.filter(r => r.fid === fid));
  const far = r => Math.abs(Math.log(r.h / hours)), scaled = r => r.sim * (.05 + .95 * hours / r.h) + r.rest * (.2 + .8 * hours / r.h);
  const at = k => { const l = x.filter(r => r.n === k), d = Math.min(...l.map(far)); return [k, median(l.filter(r => far(r) < d + .05).map(scaled))] };
  const sizes = [...new Set(x.map(r => r.n))].sort((a, b) => a - b).map(at);
  if (!sizes.length || !n) return null;
  if (sizes.length === 1) return sizes[0][1] * (n / sizes[0][0]) ** 1.2;
  let i = sizes.findIndex(([k]) => k >= n);
  i = Math.max(1, i < 0 ? sizes.length - 1 : i);
  const [a, b] = [sizes[i - 1], sizes[i]], p = Math.max(.8, Math.min(2, Math.log(b[1] / a[1]) / Math.log(b[0] / a[0])));
  return n > b[0] ? b[1] * (n / b[0]) ** Math.min(p, 1.25) : a[1] * (n / a[0]) ** p;       // beyond the largest one: the growth that launch.py's table shows
}
/** o = {hours, jobs, rate, debug} -> {wall, serial, jobs, basis}; wall is null when the 30 newest finished runs have no case of that kind. */
export function estimate(p, m, o) {
  const t = [], sites = m.map(r => r.n), { jobs } = o;
  for (const r of p.rows) {
    const s = caseSeconds(m, r, o);
    if (s === null) return { wall: null, jobs, basis: `No finished ${r.fidelity}-fidelity case in the newest runs, so there is nothing to estimate from.` };
    for (let i = 0; i < Math.min(r.n, 5000); i++) t.push(s);
  }
  const lanes = Array(Math.max(1, jobs)).fill(0);           // longest first, as launch.py starts them
  for (const s of t.sort((a, b) => b - a)) lanes[lanes.indexOf(Math.min(...lanes))] += s;
  return {
    wall: Math.max(...lanes), serial: t.reduce((a, x) => a + x, 0), jobs,
    basis: `Estimated from ${m.length} finished cases on this machine (${Math.min(...sites)} to ${Math.max(...sites)} sites), scaled with the number of sites and the simulated hours.`
      + (o.debug && !m.some(r => r.debug) ? ' The ns-3 log needs the debug build, which takes several times longer; no finished case shows how much.' : ''),
  };
}
/** Answer of POST experiments/estimate in the same form, with the time of the case list, disk space and remarks. */
export const asEstimate = r => ({ wall: r.wall_s, serial: r.work_s, jobs: r.jobs, basis: `Estimated by the server: ${r.basis}.`, prepare: r.prepare_s, disk: r.disk_mb, notes: r.notes || [] });
export const about = s => !given(s) ? DASH : s < 90 ? `${Math.max(5, Math.round(s / 5) * 5)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${fmt.num(s / H, 1)} h`;

/* ---------------------------------------------------------------- targets and faults */
/** '12-11#2' -> {kind:'link', id:'11-12', a:12, b:11, carrier:2}; '7' -> {kind:'node', id:7}; 'g:p3' -> {kind:'group', id:'p3'} */
export function parseTarget(t) {
  let m = /^(\d+)-(\d+)(?:#(\d+))?$/.exec(t);
  if (m) return { kind: 'link', id: `${Math.min(+m[1], +m[2])}-${Math.max(+m[1], +m[2])}`, a: +m[1], b: +m[2], carrier: m[3] ? +m[3] : null };
  if (/^\d+$/.test(t)) return { kind: 'node', id: +t };
  m = /^g:(.+)$/.exec(t);
  return m ? { kind: 'group', id: m[1] } : null;
}
export const linkTarget = (a, b, carrier) => `${a}-${b}${carrier ? '#' + carrier : ''}`;
/** Sites of a group of the simulator: g:all, a management group or a power group. */
export const groupNodes = (g, id) => !g ? [] : id === 'all' ? g.nodes.map(n => n.id) : (g.groups.mgmt || {})[id] || (g.groups.power || {})[id] || [];

/** The fault string as the simulator reads it (the server writes the same). */
export function faultString(f) {
  const set = Object.entries(f.params).filter(([, v]) => given(v)).map(([k, v]) => `${k}=${v}`).join(';');
  return `${f.id}:${f.target}${set ? ':' + set : ''}@${f.t0}${given(f.t1) ? ':' + f.t1 : ''}`;
}
/** The truth as it is scored: in the environmental field only the centre site is the root, the hops under the cell are affected
    (docs/SCENARIOS.md, R-14, truth roots). */
export const scored = t => t.id !== 'P-14' ? t : { ...t, root_links: [], affected_links: [...new Set([...t.root_links, ...t.affected_links])] };

/** A placed fault before the simulator has checked it, in the form of a Truth: the target is the planned root. */
export function plannedTruth(f, scen, g) {
  const t = parseTarget(f.target) || {}, n = g && t.kind === 'node' && g.nodes.find(x => x.id === t.id), defaults = Object.fromEntries((scen ? scen.params : []).map(p => [p.name, p.default]));
  const nodes = f.id === 'N-6' ? [] : f.id === 'N-4' && n ? groupNodes(g, n.power_group) : t.kind === 'node' ? [t.id] : t.kind === 'group' ? groupNodes(g, t.id) : [];
  return {
    id: f.id, label: scen ? scen.label : f.id, spec: faultString(f), target: f.target, params: { ...defaults, ...f.params }, t0: f.t0, t1: f.t1,
    root_nodes: nodes, root_links: t.kind === 'link' ? [t.id] : [], affected_nodes: [], affected_links: [],
  };
}
