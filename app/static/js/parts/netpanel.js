/* The network panel of every page: the map, its layer switches, its legend and the card of the selected element.
   netPanel({...}) -> {el, map, graph, setGraph, setTruth, setRanks, setAlarms, setLayer, layer, select, card, empty, destroy}
   The panel owns the meaning of shapes and colours (DESIGN.md section 7); pages only hand over data. */
import { fmt, DASH, mem } from '../core.js';
import { h, fill, icon, panel, pill, kv, seg, btn, emptyState } from '../ui.js';
import { NetMap } from '../map.js';

const has = v => v !== null && v !== undefined, GHZ = f => f ? fmt.num(f / 1000, 2) + ' GHz' : null;

/** Facts of a site or link as [label, value] pairs. */
export function nodeFacts(n, g) {
  const kids = g.nodes.filter(x => x.father === n.id).length, f = n.father !== null && n.father !== undefined ? g.nodes.find(x => x.id === n.father) : null;
  return [['Site', `${n.name} (id ${n.id})`], ['Role', n.core ? 'management core' : n.role], ['Links', fmt.int(n.degree)],
    ['Managed through', n.core ? 'core' : f ? `${f.name} (${f.id})` : null], kids ? ['Sites managed below', fmt.int(kids)] : null, ['Hops to the core', n.depth],
    ['Device', n.device_type], ['Management group', n.mgmt_group], ['Power group', n.power_group], ['Position', `${fmt.num(n.lat, 4)}, ${fmt.num(n.lon, 4)}${g.coords === 'shifted' ? ' (shifted)' : ''}`]].filter(Boolean);
}
export function linkFacts(l, g) {
  const nm = id => (g.nodes.find(n => n.id === id) || { name: id }).name;
  return [['Link', `${nm(l.a)} to ${nm(l.b)} (${l.id})`], ['Type', l.type === 'radio' ? 'microwave radio' : 'leased line'], ['Length', l.km === null ? null : fmt.num(l.km, 1) + ' km'],
    ...(l.type === 'radio' ? [['Frequency', GHZ(l.freq_mhz)], ['Bandwidth', l.bw_mhz ? fmt.num(l.bw_mhz, 1) + ' MHz' : null], ['Carriers', l.carriers ? `${l.carriers}${l.protection ? ' (' + l.protection + ')' : ''}${l.xpic ? ', XPIC' : ''}` : null],
      ['Transmit power', has(l.tx_dbm) ? fmt.num(l.tx_dbm, 1) + ' dBm' : null], ['Designed receive level', has(l.rsl_dbm) ? fmt.num(l.rsl_dbm, 1) + ' dBm' + (l.atpc ? ' at full power' : '') : null],
      ['Receiver threshold', has(l.rx_th_dbm) ? fmt.num(l.rx_th_dbm, 1) + ' dBm' : null], ['Fade margin', has(l.margin_db) ? fmt.num(l.margin_db, 1) + ' dB above the threshold' : null],
      ['ACM', l.acm ? { Adaptive: 'adaptive modulation', Fixed: 'fixed modulation' }[l.acm] || l.acm : null], ['ATPC', has(l.atpc) ? l.atpc ? 'on: lower power and level in clear air' : 'off' : null], ['Devices', l.device_a || l.device_b ? `${l.device_a || DASH} / ${l.device_b || DASH}` : null]] : []),
    ['Capacity', l.cap_mbps ? fmt.num(l.cap_mbps, 0) + ' Mbit/s' : null], ['In the network', [l.tree && 'management tree', l.bridge && 'bridge (no other path)'].filter(Boolean).join(', ') || 'on a ring']].filter(Boolean);
}

/** What the diamonds stand for: filled once a run has written its truth, hollow before that. */
const TRUTH = { true: ['root', 'true root cause'], planned: ['fault', 'planned root cause'], target: ['fault', 'target of the fault'] };
/** The links that are the root of a fault.  The weather field R-14 moves over many links: its root, in the labels and in the
    scores, is the centre site alone, and the links under the cell count as affected. */
export const rootLinks = t => t.id === 'P-14' ? [] : t.root_links || [];
const touchedLinks = truth => new Set((truth || []).flatMap(t => [...(t.affected_links || []), ...(t.id === 'P-14' ? t.root_links || [] : [])]));

/** Markers of planned faults or of the truth: diamond = root cause, ring = affected.  Several faults at one place share a
    marker that names them all.  mode: a key of TRUTH */
export function truthMarkers(truth, mode = 'true') {
  const all = new Map(), [kind, says] = TRUTH[mode];
  for (const t of truth || []) {
    const name = t.label || fmt.scen(t.id), push = (id, m) => {
      const was = all.get(id);
      if (!was) all.set(id, { id, ...m }); else if (!was.tip.includes(m.tip)) { was.tip += '; ' + m.tip; if (m.text) was.text += ' + ' + m.text }
    };
    for (const l of rootLinks(t)) push('rl' + l, { kind, link: l, text: name, tip: `${name}: ${says}, link ${l}` });
    for (const n of t.root_nodes || []) push('rn' + n, { kind, node: n, text: name, tip: `${name}: ${says}, site ${n}` });
    for (const n of t.affected_nodes || []) if (!(t.root_nodes || []).includes(n)) push('an' + n, { kind: 'affected', node: n, tip: `affected by ${name}` });
  }
  return [...all.values()];
}
/** The weather field of R-14 as a circle around its centre site.  Rain and storm: where the first cell starts; its attenuation is
    37 % of the centre value at the radius, and it moves with speed_kmh in a drawn direction.  A storm has three cells of 1.5 times
    the radius.  Heat and mains loss: the sites inside are hit, and the circle stays. */
export const truthRings = truth => (truth || []).filter(t => t.id === 'P-14' && t.params && +t.params.radius_km).map(t => {
  const p = t.params, km = +p.radius_km * (p.kind === 'storm' ? 1.5 : 1), size = fmt.num(km, 1) + ' km', moves = +p.speed_kmh ? `, then moves ${fmt.num(+p.speed_kmh, 0)} km/h` : '';
  return { node: +(t.root_nodes || [])[0] || +t.target, km, kind: 'fault',
    text: { rain: `rain cell at the start, ${size}${moves}`, storm: `first of 3 storm cells at the start, ${size}${moves}`, temp: `sites in the heat, ${size}`, mains: `sites of the mains loss, ${size}` }[p.kind] || `weather field, ${size}` };
}).filter(r => r.node);
/** colour and word of an alarm severity, the worst one first; null = the alarm has none */
const SEVERITY = [['CRITICAL', '--crit', 'critical'], ['MAJOR', '--major', 'major'], ['MINOR', '--minor', 'minor'], ['WARNING', '--sev-warning', 'warning'], [null, '--sev-none', 'without severity']];
const sevOf = a => a.sev === undefined ? SEVERITY[0] : SEVERITY.find(s => s[0] === a.sev) || SEVERITY[4];
/** Colours of link measures from the lowest to the highest value.  The lowest is the normal link colour, so that a healthy network
    stays visible; .an-scale of the page Analyse shows the same list. */
export const LINK_RAMP = ['--net-link', '--q3', '--q4', '--q5', '--q6'];

const LAYERS = {
  truth: ['Root cause', 'the fault that was placed, and what it affects'], ranks: ['Magneton', "Magneton's answer: numbered rings, 1 is the first choice"], alarms: ['Alarms', 'halo with the number of alarms of a site, in the colour of the worst severity'],
  kpi: ['Link quality', 'links coloured by the chosen measure'], tree: ['Management tree', 'the path on which the network management reaches a site'], names: ['Names', 'names of the sites'],
};

/** layers: which switches to show, e.g. ['truth','alarms','tree','names']; store remembers them in this browser.
    onSelect(sel) after every choice on the map and after the card was closed; extra(sel, element) = what the page knows about
    the chosen site or link, shown above its facts. */
export function netPanel({ title = 'Network', sub, layers = ['truth', 'tree', 'names'], store = 'net', cls, actions, height = '100%', minHeight = '302px', onSelect, extra, basemap } = {}) {
  const on = { truth: true, ranks: true, alarms: true, kpi: false, tree: false, names: true, ...mem.get('layers.' + store, {}) };
  const box = h('div', { style: { position: 'relative', height, minHeight } }), cardBox = h('div.netcard', { hidden: true });
  const bar = h('div.seg', { role: 'group', 'aria-label': 'layers of the map' });
  const p = panel({ title, sub, cls, bodyCls: 'flush', actions: [actions, bar], body: [box, cardBox] });
  p.bodyEl.style.position = 'relative';
  const s = { graph: null, truth: [], mode: 'true', touched: new Set(), ranks: [], alarms: new Map(), kpi: null, sel: null, down: new Set(), dark: new Set(), off: new Set(), custom: null };
  const map = new NetMap(box, { basemap: basemap || mem.get('basemap', 'vector'), view: 'geo', legend: true, controls: true });
  const api_ = { el: p, map, graph: null, setTitle: t => { p.querySelector('header h2').textContent = t } };

  /* ---------- style from the data */
  const ramp = x => LINK_RAMP[Math.max(0, Math.min(LINK_RAMP.length - 1, Math.floor(x * LINK_RAMP.length)))];
  const style = {
    node(n) {
      const c = s.custom && s.custom.node && s.custom.node(n);
      if (c) return c;
      const o = { label: on.names ? undefined : '' }, a = on.alarms && s.alarms.get(n.id);
      if (a && a.n) { o.halo = { color: sevOf(a)[1], r: 8 + Math.min(16, 4 * Math.log2(1 + a.n)), alpha: a.weight ?? .34 }; o.badge = a.badge === false ? undefined : String(a.n) }
      if (s.off.has(n.id)) Object.assign(o, { fill: '--panel-3', stroke: '--crit', shape: 'square' }); else if (s.dark.has(n.id)) Object.assign(o, { fill: '--panel-3', stroke: '--major' });
      return o;
    },
    link(l) {
      const c = s.custom && s.custom.link && s.custom.link(l);
      if (c) return c;
      if (s.down.has(l.id)) return { color: '--net-down', width: 2.4, dash: [5, 4] };
      if (on.kpi && s.kpi) {
        const { values, min, max } = s.kpi, v = values[l.id], x = max > min ? (v - min) / (max - min) : 0;
        return has(v) ? { color: ramp(x), width: 2 + 2.8 * x } : { color: '--net-link', alpha: .5, dash: [2, 4] };
      }
      if (on.truth && s.touched.has(l.id)) return { color: '--affected', width: 2.4 };
      if (on.tree && l.tree) return { color: '--net-tree', width: 2.2 };
      return null;
    },
  };
  const redraw = () => {
    map.style(style);
    const m = on.truth ? truthMarkers(s.truth, s.mode) : [], worst = new Set(on.alarms ? [...s.alarms.values()].filter(a => a.n).map(sevOf) : []);
    const bare = on.kpi && s.kpi && s.graph && s.graph.links.some(l => !has(s.kpi.values[l.id]));
    if (on.ranks) for (const r of s.ranks) if (r.id !== null && r.id !== undefined) m.push({ id: 'k' + r.id, kind: 'rank', node: r.id, text: String(r.rank), tip: r.tip || `Magneton: place ${r.rank}${r.score === null || r.score === undefined ? '' : ', score ' + fmt.num(r.score, 3)}` });
    map.markers(m);
    map.rings(on.truth ? truthRings(s.truth) : []);
    map.legend([on.truth && s.truth.length && { kind: TRUTH[s.mode][0], text: TRUTH[s.mode][1] },
      on.truth && (s.touched.size || s.truth.some(t => (t.affected_nodes || []).length)) && { kind: 'affected', text: 'affected by the fault' },
      on.ranks && s.ranks.length && { kind: 'rank', text: "Magneton's ranking" }, ...SEVERITY.filter(x => worst.has(x)).map(x => ({ kind: 'alarm', color: x[1], text: `${s.alarmText || 'alarms'}, worst: ${x[2]}` })),
      on.kpi && s.kpi && { ramp: LINK_RAMP, from: fmt.num(s.kpi.min, 1), to: `${fmt.num(s.kpi.max, 1)} ${s.kpi.unit || ''}`, text: s.kpi.label || s.kpi.metric }, bare && { kind: 'bare', text: 'link without a value' },
      s.down.size && { kind: 'down', text: 'out of routing' }, s.dark.size && { color: '--major', text: 'not reachable for the NMS' }, s.off.size && { color: '--crit', text: 'without power' },
      on.tree && { kind: 'tree', text: 'management tree' }].filter(Boolean));
  };
  const drawBar = () => fill(bar, layers.map(k => h('button', { type: 'button', title: LAYERS[k][1], 'aria-pressed': String(!!on[k]), onclick: () => api_.setLayer(k, !on[k]) }, LAYERS[k][0])));

  /* ---------- selection card */
  const drawCard = () => {
    const g = s.graph, el = s.sel && g && (s.sel.node !== undefined ? g.nodes.find(n => n.id === s.sel.node) : g.links.find(l => l.id === s.sel.link));
    cardBox.hidden = !el;
    if (!el) return;
    const isNode = s.sel.node !== undefined;
    fill(cardBox, h('div.row', icon(isNode ? 'antenna' : 'wave', 15), h('h3.ell', { style: { flex: 1 } }, isNode ? el.name : el.id), btn('', () => { api_.select(null); if (onSelect) onSelect(null) }, { cls: 'ghost sm icon', icon: 'x', label: 'close the card' })), extra && extra(s.sel, el), kv(isNode ? nodeFacts(el, g) : linkFacts(el, g)));
  };
  map.on('select', t => { s.sel = t && (t.node !== undefined || t.link !== undefined) ? { node: t.node && t.node.id !== undefined ? t.node.id : t.node, link: t.link && t.link.id !== undefined ? t.link.id : t.link } : null; if (s.sel && s.sel.node === undefined) delete s.sel.node; if (s.sel && s.sel.link === undefined) delete s.sel.link; drawCard(); if (onSelect) onSelect(s.sel) });

  const clearNote = () => { for (const x of box.querySelectorAll('.netempty')) x.remove() };
  return Object.assign(api_, {
    setGraph(g) { clearNote(); s.graph = api_.graph = g; s.sel = null; cardBox.hidden = true; map.setGraph(g); redraw() },
    /** truth: list of Truth (DESIGN.md 4.2); mode 'true' (written by a run), 'planned' (15 simulated minutes before the run) or
        'target' (only the text of the fault is known).  true and false stand for 'planned' and 'true'. */
    setTruth(t, mode = 'true') { s.truth = t || []; s.mode = mode === true ? 'planned' : mode || 'true'; s.touched = touchedLinks(t); redraw() },
    /** [{id: node id, rank, score, tip}] */
    setRanks(r) { s.ranks = r || []; redraw() },
    /** Map node id -> {n, weight?, badge?, sev?}; sev = worst severity (CRITICAL, MAJOR, MINOR, WARNING, else none of these),
        left out: critical */
    setAlarms(m, text) { s.alarms = m || new Map(); s.alarmText = text; redraw() },
    /** {metric, label, unit, values: {link id: number}}; the colours run from the smallest value below 0, else from 0, to the largest */
    setKpi(k) {
      if (k) { const v = Object.values(k.values).filter(x => x !== null && x !== undefined); k = { ...k, min: Math.min(0, ...v) }; k.max = v.length ? Math.max(...v) : 0; on.kpi = true }
      s.kpi = k; drawBar(); redraw();
    },
    /** live state: sets of link ids that are out of routing, node ids out of reach, node ids without power */
    setState({ down, dark, off }) { if (down) s.down = down; if (dark) s.dark = dark; if (off) s.off = off; redraw() },
    /** page styles that go first: {node(n), link(l)} returning null for the normal look */
    setCustom(c) { s.custom = c; redraw() },
    setLayer(k, v) { on[k] = v; mem.set('layers.' + store, on); drawBar(); redraw(); if (api_.onLayer) api_.onLayer(k, v) },
    layer: k => on[k],
    select(t) { s.sel = t; map.select(t); drawCard() },
    selected: () => s.sel,
    card: drawCard, redraw,
    destroy() { map.destroy() },
    /** instead of a map: what is missing, and a button that helps, for example btn('Try again', load, { icon: 'refresh' }) */
    empty(title_, text, action) { clearNote(); s.graph = null; fill(cardBox); cardBox.hidden = true; map.setGraph(null); box.append(h('div.netempty', emptyState({ icon: 'map', title: title_, text, action }))) },
  }, drawBar(), {});
}
