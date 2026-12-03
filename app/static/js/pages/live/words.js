/* The live trace in words: alarm titles, sites, links, changes of state, and the ticks of the engine. */
import { apiUrl, fmt, DASH, state, caseParts, caseFaults } from '../../core.js';

/* ---------------------------------------------------------------- alarm titles */
/** The catalogue that the Insight writer uses: title and severity of every alarm key, per operator. */
const FILE = { root: 'code', path: 'unified_sim/writer/alarm_catalog.json' };
let catalogue = {}, asked = null;
export const alarmCatalogue = () => asked ??= fetch(apiUrl('raw', FILE)).then(r => r.ok ? r.json() : null).then(d => catalogue = (d && d.types) || {}, () => { asked = null; return {} });

const SEV = { CRITICAL: ['critical', 'crit'], MAJOR: ['major', 'major'], MINOR: ['minor', 'minor'], WARNING: ['warning', 'sevw'], INFO: ['information', 'sevi'], INDETERMINATE: ['no severity', 'sevi'] };
/** {title, sev, word, cls} of an alarm key; a key without an entry keeps its own name. */
export function alarmInfo(key, style) {
  const e = catalogue[key], sev = e && ((e.severity_by_operator || {})[style] || e.SEVERITY), [word, cls] = SEV[sev] || ['', 'info'];
  return { title: e ? e.DESCRIPTION : key.replace(/_/g, ' '), sev, word, cls };
}

/* ---------------------------------------------------------------- what a stage of a case means for this page */
export const STAGES = { sim: 'ns-3', writer: 'Insight writer', validate: 'format check', orig_alarms: 'original alarms', translator: 'translator', translator_orig: 'translator 2', archive: 'archive', magneton: 'Magneton' };
export const stageOf = k => k.startsWith('magneton') ? 'magneton' : k;
const MEANING = {
  sim: 'ns-3 simulates the network second by second, and the map shows the second it has reached.',
  writer: 'The simulation is complete. The Insight writer now turns its files into the files that the network management system exports; the map keeps the simulated day.',
  validate: 'The format check compares the Insight files with the rules learned from real exports; the map keeps the simulated day.',
  orig_alarms: 'The alarm codes of the original simulator are being added; the map keeps the simulated day.',
  translator: 'The translator reads the Insight files and builds the input of Magneton for the analysis window; the map keeps the simulated day.',
  translator_orig: 'The translator builds a second Magneton input with the original alarm codes; the map keeps the simulated day.',
  archive: 'The Insight files are packed into insight.tgz; the map keeps the simulated day.',
  magneton: 'Magneton ranks the sites by how well they explain the alarms. Its answer appears on the page Analyse.',
};
export const meaning = stage => MEANING[stage] || '';

/* ---------------------------------------------------------------- names */
const pl = (n, one, many = one + 's') => `${fmt.int(n)} ${n === 1 ? one : many}`;
export const plural = pl;
/** simulated seconds as 14:05:00; the end of the first day is 24:00:00, later days are +1d 02:13:00 */
export const clock = t => t === 86400 ? '24:00:00' : fmt.clock(t);

/** The severities from the lowest to the highest; GRADES[0] = no severity. */
export const GRADES = [null, 'WARNING', 'MINOR', 'MAJOR', 'CRITICAL'];

/** Reads the model of a case aloud.  graph can come later (setGraph); style = operator whose severities count. */
export class Speaker {
  constructor(model) { this.m = model; this.style = ''; this.graded = ['', []]; this.setGraph(null) }
  setGraph(g) { this.graph = g; this.nodes = new Map(g ? g.nodes.map(n => [n.id, n]) : []); this.links = new Map(g ? g.links.map(l => [l.id, l]) : []) }

  /** false until the titles of the alarms are there */
  alarmsKnown() { return Object.keys(catalogue).length > 0 }
  /** for every alarm key of the model its place in GRADES */
  grades() {
    const l = this.m.keys.list, k = [this.style, l.length, l[0], this.alarmsKnown()].join();
    if (k !== this.graded[0]) this.graded = [k, l.map(x => Math.max(0, GRADES.indexOf(alarmInfo(x, this.style).sev || null)))];
    return this.graded[1];
  }
  site(id) { const n = this.nodes.get(id); return n ? n.name : 'site ' + id }
  /** 'S0011 to S0012' */
  link(id) { const [a, b] = String(id).split('-').map(Number); return this.nodes.has(a) && this.nodes.has(b) ? `${this.site(a)} to ${this.site(b)}` : 'link ' + id }
  /** Target of a fault string as an element of the map: '37' -> {node}, '4-18#1' -> {link}, a group -> {} */
  place(target) { return /^\d+$/.test(target) ? { node: +target } : /^\d+-\d+/.test(target) ? { link: target.split('#')[0] } : {} }
  /** '11-12#1' -> 'S0011 to S0012, carrier 1', '37' -> 'S0037', 'g:all' -> 'group all' */
  where(target) {
    const p = this.place(String(target)), [, car] = String(target).split('#');
    return p.node !== undefined ? this.site(p.node) : p.link ? this.link(p.link) + (car ? ', carrier ' + car : '') : String(target).replace(/^g:/, 'group ');
  }
  fault(i) {
    const f = this.m.faults.find(x => x.i === i);
    if (!f) return { label: 'fault ' + i, title: '', target: '' };
    const s = state.meta && (state.meta.scenarios || []).find(x => x.id === f.id), target = (/^[^:]+:(g:[^:@]+|[^:@]+)/.exec(f.spec || '') || [])[1] || '';
    return { ...f, label: fmt.scen(f.id), title: s ? s.title : '', target, where: this.where(target) };
  }
  alarm(i) {
    const A = this.m.alarms, link = A.link[i] < 0 ? null : this.m.links.list[A.link[i]];
    return { ...alarmInfo(this.m.keys.list[A.key[i]], this.style), key: this.m.keys.list[A.key[i]], node: A.ne[i], link, car: A.car[i], t0: A.t0[i], t1: A.inst[i] ? null : A.t1[i], inst: !!A.inst[i] };
  }
  /** One entry of the log in words: {t, kind, what, where, note, node | link, cls, word} */
  entry(i) { return this.describe(this.m.entry(i)) }
  describe(e) {
    if (e.kind === 'al' || e.kind === 'cl') {
      const a = this.alarm(e.alarm), where = this.site(a.node) + (a.link ? `, ${this.link(a.link)}${a.car ? ', carrier ' + a.car : ''}` : '');
      return { ...e, node: a.node, link: a.link, key: a.key, what: a.title, where, note: e.kind === 'cl' ? e.t === a.t0 ? 'cleared at once' : `cleared after ${fmt.dur(e.t - a.t0)}` : a.inst ? 'event' : 'raised', cls: e.kind === 'cl' ? 'ok' : a.cls, word: e.kind === 'cl' ? 'cleared' : a.word };
    }
    const c = e.change, up = c.on === 1;
    if (e.kind === 'ln') return { ...e, link: c.id, what: up ? 'Routing uses the link again' : 'Routing drops the link', where: this.link(c.id), note: up ? 'the adjacency is back' : 'the adjacency is lost; the radio itself can be up', cls: up ? 'ok' : 'crit', word: 'routing' };
    if (e.kind === 're') return { ...e, node: c.id, what: up ? 'Site can be managed again' : 'Site is out of reach', where: this.site(c.id), note: up ? 'the management system gets through' : 'the management system cannot get to it', cls: up ? 'ok' : 'major', word: 'reach' };
    if (e.kind === 'pw') return { ...e, node: c.id, what: up ? 'Power is back' : 'Site has no power', where: this.site(c.id), note: '', cls: up ? 'ok' : 'crit', word: 'power' };
    const f = this.fault(c.id);
    return { ...e, ...this.place(f.target), what: `${up ? 'Fault starts' : 'Fault ends'}: ${f.label}${f.title ? ' ' + f.title : ''}`, where: f.where || f.target, note: up ? 'the root cause is active' : '', cls: 'truth', word: 'fault' };
  }
  /** One line of text for the log console. */
  line(x) { const e = this.describe(x); return `${clock(e.t)}  ${e.what}, ${e.where}${e.note && e.note !== 'raised' ? ' (' + e.note + ')' : ''}` }

  /** A tick of the engine in one sentence. */
  tick(i) {
    const m = this.m, v = k => m.val(k, i), prev = i > 0 ? i - 1 : null, d = k => v(k) - (prev === null ? 0 : m.val(k, prev) || 0), out = [];
    if (v('on') !== null) {
      const bad = [v('ld') && pl(v('ld'), 'link') + ' out of routing', v('un') && pl(v('un'), 'site') + ' out of reach', v('off') && pl(v('off'), 'site') + ' without power'].filter(Boolean);
      out.push(pl(v('on'), 'alarm') + ' active', bad.length ? bad.join(', ') : 'all links in routing, all sites in reach');
      if (v('offered') !== null) out.push(`${fmt.num(v('delivered'), 1)} of ${fmt.num(v('offered'), 1)} Mbit/s delivered`);
      if (v('tx') !== null) out.push(`${fmt.int(d('tx'))} packets sent, ${fmt.int(d('rx'))} received, ${fmt.int(d('drop'))} dropped, ${fmt.int(v('q'))} in queues, ${fmt.int(v('tcp'))} TCP connections`);
      if (v('ns') !== null) out.push(`${fmt.int(d('ns'))} ns-3 events`);
    }
    return `${clock(v('t'))}  after ${fmt.num(v('w'), 1)} s: ${out.join(', ') || 'the log names only the simulated hours'}`;
  }
}

/** {what: 'R-1 + R-2 (TWO)', 'R-1, seed 2' or 'BASE (no fault)', text: the same with network and fidelity, topo, fid, tag}; as caseLabel of core.js. */
export function caseName(row) {
  const { topo, fid, tag } = caseParts(row.case_id), f = caseFaults(row), seed = /^(?:[PN]-?\d+|BASE)_s(\d+)$/.exec(tag), what = f + (seed ? `, seed ${seed[1]}` : /^([PN]-?\d+|BASE)$/.test(tag) || tag === f ? '' : ` (${tag})`);
  return { topo, fid, tag, what, text: `${topo} ${what}${fid === 'high' ? ', high fidelity' : ''}` };
}
export { DASH };
