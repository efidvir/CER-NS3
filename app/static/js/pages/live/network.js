/* The network of a case as the simulator fills it in.  The topology file leaves the management tree, device types and levels
   open in some sets; make_cases.py has asked the simulator for them (probe/<set>/<topology>/ of the experiment, same seed), and
   its nodes.csv and links.csv close the gaps of the graph here.  Values of the topology file are kept. */
import { api, apiUrl } from '../../core.js';

const num = x => x === undefined || x === '' || Number.isNaN(Number(x)) ? null : Number(x);
/** Rows of a CSV file as objects; names can be quoted. */
function rows(text) {
  const line = l => { const out = [], re = /("(?:[^"]|"")*"|[^,]*)(,|$)/g; let m; while ((m = re.exec(l))) { out.push(m[1][0] === '"' ? m[1].slice(1, -1).replace(/""/g, '"') : m[1]); if (!m[2]) break } return out };
  const [head, ...l] = text.split(/\r?\n/).filter(Boolean).map(line);
  return l.map(x => Object.fromEntries(head.map((k, i) => [k, x[i]])));
}
const csv = async (root, path) => { const r = await fetch(apiUrl('raw', { root, path })); if (!r.ok) throw Error(path); return rows(await r.text()) };

/** Graph of DESIGN.md 4.2, completed from the files of the experiment when they are there. */
export async function network(name, set, topo) {
  const g = await api.get('topology', { set, name: topo });
  if (g.nodes.every(n => n.core || n.father !== null) && g.links.every(l => l.type !== 'radio' || l.rsl_dbm !== null && l.device_a !== null)) return g;
  try {
    const dir = `probe/${set}/${topo}/`, root = 'exp:' + name, [ns, ls] = await Promise.all([csv(root, dir + 'nodes.csv'), csv(root, dir + 'links.csv')]), by = new Map(ns.map(r => [+r.id, r])), lk = new Map(ls.map(r => [r.link_id, r]));
    const set_ = (o, k, x) => { if ((o[k] === null || o[k] === undefined) && x !== null && x !== undefined && x !== '') o[k] = x };
    for (const n of g.nodes) {
      const r = by.get(n.id);
      if (!r) continue;
      set_(n, 'father', num(r.father_id));
      if (n.core === null) n.core = n.father === null;
      for (const k of ['role', 'mgmt_group', 'power_group', 'device_type']) set_(n, k, r[k]);
    }
    const far = new Map(g.nodes.map(n => [n.id, n.father]));
    for (const n of g.nodes) { let d = 0, x = n.id; while (far.get(x) !== null && far.get(x) !== undefined && d < g.nodes.length) { x = far.get(x); d++ } set_(n, 'depth', d) }
    for (const l of g.links) {
      const r = lk.get(l.id);
      set_(l, 'tree', far.get(l.a) === l.b || far.get(l.b) === l.a);
      if (!r || l.type !== 'radio') continue;
      for (const [k, c] of [['freq_mhz', 'freq_mhz'], ['bw_mhz', 'bandwidth_mhz'], ['carriers', 'n_carriers'], ['rsl_dbm', 'designed_rsl_dbm'], ['tx_dbm', 'tx_power_dbm'], ['rx_th_dbm', 'rx_threshold_dbm'], ['cap_mbps', 'capacity_mbps']]) set_(l, k, num(r[c]));
      if (l.rsl_dbm !== null && l.rx_th_dbm !== null) set_(l, 'margin_db', Math.round(10 * (l.rsl_dbm - l.rx_th_dbm)) / 10);
      for (const [k, c] of [['acm', 'acm_mode'], ['protection', 'protection'], ['device_a', 'device_type_a'], ['device_b', 'device_type_z']]) set_(l, k, r[c]);
    }
  } catch (e) { /* an experiment without probe files: the topology file alone */ }
  return g;
}
