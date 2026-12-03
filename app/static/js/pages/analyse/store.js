/* What the one-case view works on: the case in view (GET case), its network, the replay arrays, the answer shown, the
   time, the alarm set and the selected element.  Views read the fields and listen to the events

     case    another case was loaded           answer  another run, protocol, arm or compared run is shown
     time    the mode or the time moved        alarms  the alarm set changed (all / fault-caused, or replay or input arrived)
     sel     a site or a link was selected     files   something in the experiment folder changed

   and change the state only through the functions below, so the address, the map and the tables stay in step. */
import { api, exp, setQuery, caseParts, mem, state } from '../../core.js';
import { bandOf, ownRun, rootSites, worse } from './words.js';

/** Events of one moment (card inserted, interface up) are never active; at a moment the pages count the ones of so many seconds before. */
export const RECENT = 300;
const NONE = { nodes: new Map(), links: new Map(), sev: new Map(), n: null };

/** {nodes: Map id -> n, links: Map id -> n, sev: Map node -> worst severity, n} of a list; of(x) -> [node, link id or null, severity] */
function tally(list, of) {
  const nodes = new Map(), links = new Map(), sev = new Map();
  for (const x of list) {
    const [node, link, s] = of(x);
    if (node === null) continue;
    sev.set(node, nodes.has(node) ? worse(sev.get(node), s) : s);
    nodes.set(node, (nodes.get(node) || 0) + 1);
    if (link) links.set(link, (links.get(link) || 0) + 1);
  }
  return { nodes, links, sev, n: list.length };
}

/** The alarms of one input file of Magneton (GET obs).  t is the time of the management system, which can be minutes after the
    equipment raised the alarm. */
class Input {
  constructor(r, graph) {
    const known = new Set(graph ? graph.links.map(l => l.id) : []);
    this.n = r.n;
    this.skipped = r.skipped;
    this.rows = r.rows.map(([t, node, peer, type, name, sev]) => {
      const link = node === null || peer === null ? null : `${Math.min(node, peer)}-${Math.max(node, peer)}`;
      return { t, node, link: known.has(link) ? link : null, type, name, sev };
    });
    this.all = tally(this.rows, x => [x.node, x.link, x.sev]);
  }
}

/** Alarm, reach, power and link arrays of GET replay with the questions the map asks. */
export class Replay {
  constructor(r) {
    this.r = r;
    this.sim = r.sim_s;
    this.links = r.links;
    this.states = { links: !!r.link_state, power: !!r.power, reach: !!r.reach };
  }
  /** end of one alarm, which is active from its start until just before its end; open alarms last until the end of the run */
  static end(a) { return a[1] < 0 ? Infinity : a[1] }
  /** alarms active at t, as tally() returns them */
  at(t, fault) { return this.count(a => a[0] <= t && Replay.end(a) > t, fault) }
  /** events without a length and alarms that were cleared in the second they were raised, in the RECENT seconds up to t */
  recent(t, fault) { return this.count(a => a[0] <= t && a[0] > t - RECENT && Replay.end(a) <= a[0], fault).n }
  /** alarms raised from a to b */
  between(a, b, fault) { return this.count(x => x[0] >= a && x[0] < b, fault) }
  count(hit, fault) {
    return tally(this.r.alarms.filter(a => (!fault || a[5] === 1) && hit(a)), a => [a[2], a[3] >= 0 ? this.links[a[3]] : null, this.r.key_info[a[4]].severity]);
  }
  /** sites with an alarm raised after a and up to b, for the pulses of the player */
  raised(a, b, fault) {
    const out = new Set();
    for (const x of this.r.alarms) if (x[0] > a && x[0] <= b && (!fault || x[5] === 1)) out.add(x[2]);
    return out;
  }
  /** links down, sites out of reach of the management, sites without power at t; null = the case did not keep this */
  state(t) {
    const r = this.r, down = new Set(), dark = new Set(), off = new Set();
    for (const [a, i, up] of r.link_state || []) { if (a > t) break; up ? down.delete(this.links[i]) : down.add(this.links[i]) }
    for (const [n, a, b] of r.reach || []) if (a <= t && b > t) dark.add(n);
    for (const [a, n, on] of r.power || []) { if (a > t) break; on ? off.delete(n) : off.add(n) }
    return { down: r.link_state ? down : null, dark: r.reach ? dark : null, off: r.power ? off : null };
  }
  /** longest time out of reach per site inside [a, b): {n: sites, s: seconds} */
  dark(a, b) {
    const s = new Map();
    for (const [n, x, y] of this.r.reach || []) { const d = Math.min(y, b) - Math.max(x, a); if (d > 0) s.set(n, (s.get(n) || 0) + d) }
    return s;
  }
}

/** The network as the case simulated it: a probe of the same seed, calibration and model fills in tree, levels and devices. */
async function caseGraph(row, cfg) {
  const { set, topo: name } = caseParts(row.case_id);
  try {
    return await api.get('topology', { set, name, probe: 1, model: cfg.model, seed: row.seed, calib: row.calib_pop, realism_skip: cfg.realism_skip });
  } catch (e) {
    const g = await api.get('topology', { set, name });
    return { ...g, probe_error: e.message };
  }
}

/** Hops over the links from the roots of one fault. */
function hopsFrom(graph, f) {
  const dist = new Map(rootSites(f).map(n => [n, 0])), near = new Map();
  for (const l of graph.links) for (const [a, b] of [[l.a, l.b], [l.b, l.a]]) near.set(a, [...(near.get(a) || []), b]);
  for (const n of dist.keys()) for (const m of near.get(n) || []) if (!dist.has(m)) dist.set(m, dist.get(n) + 1);
  return dist;
}

export function createStore(name, q) {
  const subs = {}, graphs = new Map();
  let seq = 0;
  const s = {
    name, cid: null, data: null, graph: null, replay: null, inputs: new Map(), error: null,
    run: q.run || null, proto: q.proto || mem.get('an.proto', 'window'), arm: q.arm || 'magneton', cmp: q.cmp || null,
    mode: 'run', t: null, fault: true, sel: null,
    on(ev, fn) { (subs[ev] = subs[ev] || new Set()).add(fn); return () => subs[ev].delete(fn) },
    emit(ev, x) { for (const fn of [...(subs[ev] || [])]) { try { fn(x) } catch (e) { console.error(ev, e) } } },
    close() { seq++; for (const k of Object.keys(subs)) delete subs[k] },

    /** waiting, running, done, failed or interrupted: the list of the experiment knows more than status.json */
    caseState: () => (((state.exp || {}).cases || []).find(c => c.case_id === s.cid) || {}).state || (s.data && s.data.status.state) || 'waiting',

    /* ---------- the answers of this case */
    answers: () => (s.data && s.data.magneton) || [],
    runs: () => [...new Set(s.answers().map(m => m.run))],
    protocols: () => [...new Set(s.answers().filter(m => m.run === s.run).map(m => m.protocol))],
    arms: () => [...new Set(s.answers().filter(m => m.run === s.run).map(m => m.arm))],
    find: (run, proto = s.proto, arm = s.arm) => s.answers().find(m => m.run === run && m.protocol === proto && m.arm === arm) || null,
    answer: () => s.find(s.run),
    compared: () => s.cmp && s.cmp !== s.run ? s.find(s.cmp) : null,
    /** keeps run, protocol and arm valid for the case in view */
    settle() {
      const pick = (v, list, dflt) => list.includes(v) ? v : list.includes(dflt) ? dflt : list[0] || dflt;
      s.run = pick(s.run, s.runs(), ownRun());
      s.proto = pick(s.proto, s.protocols(), 'window');
      s.arm = pick(s.arm, s.arms(), 'magneton');
      if (s.cmp && !s.runs().includes(s.cmp)) s.cmp = null;
    },
    /** the part of the address that names the answer in view */
    query: () => ({ run: s.run, proto: s.proto, arm: s.arm === 'magneton' ? null : s.arm, cmp: s.cmp }),
    setAnswer(x) {
      Object.assign(s, x);
      s.settle();
      mem.set('an.proto', s.proto);
      setQuery(s.query());
      s.emit('answer');
    },

    /* ---------- time and alarm set */
    /** mode: 'run' = whole simulation, 'input' = the input file of Magneton, 'at' = one moment t */
    setTime(mode, t = null, quiet) {
      s.mode = mode;
      s.t = mode === 'at' ? Math.max(0, Math.min(s.data.times.sim_s, t ?? s.t ?? (s.data.times.fault || [0])[0])) : null;
      if (!quiet) setQuery({ t: s.mode === 'at' ? Math.round(s.t) : s.mode === 'input' ? 'input' : null });
      s.emit('time');
    },
    setFault(on) { s.fault = on; s.emit('alarms') },
    /** only fault-caused alarms: needs the no-fault twin and a fault */
    canFault: () => !!(s.data && s.data.have.base_twin && s.data.case.faults),
    /** true when only fault-caused alarms are shown; the input file of Magneton does not say what caused an alarm */
    faultOnly: () => s.mode !== 'input' && s.fault && s.canFault(),
    /** the range the mode stands for */
    range: () => s.mode === 'input' ? bandOf(s.proto, s.data.times) : [0, s.data.times.sim_s],
    /** the input file of one protocol: an Input, {error: text}, or null while it loads (the event "alarms" follows) */
    input(proto = s.proto) {
      const all = s.inputs, put = x => { all.set(proto, x); if (all === s.inputs) s.emit('alarms') };
      if (!all.has(proto)) {
        all.set(proto, null);
        api.get(exp(name) + '/obs', { case: s.cid, proto }).then(r => put(new Input(r, s.graph)), e => put({ error: e.message }));
      }
      return all.get(proto);
    },
    /** what the map shows now, as tally() returns it; n is null while it loads */
    shown() {
      if (s.mode === 'input') return (s.input() || {}).all || NONE;
      if (!s.replay) return NONE;
      return s.mode === 'at' ? s.replay.at(s.t, s.faultOnly()) : s.replay.between(...s.range(), s.faultOnly());
    },

    /* ---------- selection: {node: id} | {link: 'a-b'} | null */
    select(x, from) {
      const same = (a, b) => (a && a.node) === (b && b.node) && (a && a.link) === (b && b.link);
      if (same(x, s.sel)) return;
      s.sel = x && (x.node !== undefined || x.link !== undefined) ? x : null;
      s.emit('sel', from);
    },
    nodeName: id => ((s.graph && s.graph.nodes.find(n => n.id === +id)) || { name: 'site ' + id }).name,
    linkName: id => { const [a, b] = String(id).split('-'); return `${s.nodeName(a)} to ${s.nodeName(b)}` },
    selName: () => !s.sel ? '' : s.sel.node !== undefined ? s.nodeName(s.sel.node) : `${s.linkName(s.sel.link)} (${s.sel.link})`,
    hops: id => { const h = s.data && s.data.hops[id]; return h === undefined ? null : h },
    /** with several faults: the one with the nearest root that had begun at time t, for the delay of an alarm */
    origin(id, t) {
      const f = s.data.truth || [], begun = f.filter(x => x.t0 <= t), l = begun.length ? begun : f;
      if (l.length < 2 || !s.graph) return l[0];
      s.reachOf = s.reachOf || new Map();
      const far = x => { if (!s.reachOf.has(x)) s.reachOf.set(x, hopsFrom(s.graph, x)); return s.reachOf.get(x).get(id) ?? 1e9 };
      return l.reduce((a, b) => far(b) < far(a) ? b : a);
    },

    /* ---------- loading */
    async open(cid, cfg) {
      const my = ++seq, first = cid !== s.cid;
      const data = await api.get(exp(name) + '/case', { case: cid });
      if (my !== seq) return;
      const row = data.case, key = [row.set, row.topo, row.seed, row.calib_pop].join('/');
      let graph = graphs.get(key), error = null;
      if (!graph) { try { graph = await caseGraph(row, cfg); graphs.set(key, graph) } catch (e) { error = e.message } }
      if (my !== seq) return;
      Object.assign(s, { cid, data, graph: graph || null, error, reachOf: null });
      s.inputs = new Map();
      if (first) Object.assign(s, { replay: null, replayError: null, sel: null, mode: 'run', t: null });
      if (!s.replay) s.fault = s.canFault();
      s.settle();
      s.emit('case');
      if (!s.replay && data.have.events) {
        try { const r = await api.get(exp(name) + '/replay', { case: cid }); if (my !== seq) return; s.replay = new Replay(r) }
        catch (e) { if (my !== seq) return; s.replayError = e.message }
        s.emit('alarms');
      }
    },
    /** the same case again, after a Magneton run */
    async reload() {
      const my = seq, data = await api.get(exp(name) + '/case', { case: s.cid });
      if (my !== seq) return;
      s.data = data;
      s.settle();
      s.emit('answer');
    },
  };
  return s;
}
