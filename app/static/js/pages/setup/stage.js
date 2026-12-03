/* The right side: sketches of all chosen networks (sketches.js), the map of one with its planned faults, and the time of the run
   (time.js).  stage(P) -> {el, net, show, refresh, pick, preview, highlight, fit, reveal, destroy} */
import { api, fmt } from '../../core.js';
import { h, fill, btn, icon, pill, plural, spinner, tip } from '../../ui.js';
import { netPanel } from '../../parts/netpanel.js';
import { groupNodes, plannedTruth, parseTarget } from './model.js';
import { sketchGrid } from './sketches.js';
import { timePanel } from './time.js';

/** Up to this size the management tree is read at once; larger networks wait for a click or for the first fault. */
const PROBE_SITES = 450;

export function stage(P) {
  const status = h('span.row.small.dim'), shows = h('div.shows', { hidden: true }), net = netPanel({ title: 'Network', store: 'setup', layers: ['truth', 'tree', 'names'], actions: status, extra: card });
  net.el.bodyEl.append(shows);
  let seq = 0, shown = null, graph = null, picking = null, targets = null, what = '';
  const grid = sketchGrid(P, { truth: (key, g) => truthOf(key, g, true), shown: () => shown }), time = timePanel(P, () => shown), el = h('div.stage', grid.el, net.el, time.el);

  /* ---------------------------------------------------------------- the map of one network */
  const isShown = key => graph && `${graph.set}/${graph.name}` === key, say = (...k) => fill(status, k);
  const blank = (title, text, action) => { graph = null; say(); net.empty(title, text, action) };
  /** a graph, or the same network again with what a probe knows: selection, choice and preview stay */
  const put = g => {
    const sel = net.selected(), same = graph && graph.name === g.name;
    graph = g;
    net.setGraph(g);
    if (sel && same) net.select(sel);
    if (picking) net.map.pick(picking);
    if (targets) preview(targets, what);
    truth();
  };
  async function show(key, probe) {
    const my = ++seq, t = P.topos.get(key) || {}, facts = `${fmt.int(t.sites)} sites, ${fmt.int(t.links)} links`;
    shown = key;
    net.setTitle(key ? fmt.topo(key) : 'Network');
    if (!key) { blank('No network chosen', 'Choose a network in the list. Its sites and links appear here.'); return refresh() }
    say(spinner());
    try {
      if (!isShown(key)) { const g = await P.graph(key); if (my !== seq) return; put(g) }
      if (!probe && t.sites > PROBE_SITES) return say(facts, btn('Read the management tree', () => show(key, true), { cls: 'sm', title: 'A run of 15 simulated minutes; a network of this size takes a while.' }));
      say(facts, spinner('management tree'));
      const g = await P.graph(key, true);
      if (my !== seq) return;
      if (g !== graph) put(g);
      const from = `Management tree, device types and levels come from 15 simulated minutes of this network (seed ${g.probe.seed}, calibration ${g.probe.calib}, ${fmt.dur(g.probe.seconds)}).`;
      say(facts, tip(h('span.chip', { tabindex: 0 }, icon('check', 11), 'tree known'), from));
    } catch (e) {
      if (my !== seq) return;
      if (isShown(key)) say(tip(h('span', { tabindex: 0 }, pill('warn', 'no management tree')), e.message), btn('Try again', () => show(key, true), { cls: 'sm' })); else blank('This network cannot be shown', e.message, btn('Try again', () => show(key, probe), { icon: 'refresh' }));
    }
  }

  /* ---------------------------------------------------------------- planned faults, targets, preview */
  /** the simulator's answer where a case is checked, the target otherwise; the open case alone, or all of the network */
  function truthOf(key, g, all) {
    const c = P.selected(), one = !all && c && c.topo === key;
    return P.s.cases.filter(x => x.topo === key && (!one || x === c)).flatMap(x => {
      const a = P.answer(x);
      return a && a.ok ? a.truth.map((t, i) => ({ ...t, ...(x.faults[i] && { t0: x.faults[i].t0, t1: x.faults[i].t1 }) })) : x.faults.map(f => plannedTruth(f, P.scen(f.id), g));
    });
  }
  function truth() { if (graph && shown) net.setTruth(truthOf(shown, graph), 'planned') }

  /** Under the facts of a selected element: the scenarios that can be placed on it. */
  function card(sel) {
    const kind = sel.node !== undefined ? 'node' : 'link', fits = s => s.targets.includes(kind) || (kind === 'link' && s.targets.includes('carrier'));
    return h('div.stack', h('div.small.mut', `Place a fault on this ${kind === 'node' ? 'site' : 'link'}`), h('div.chips', P.meta.scenarios.filter(fits).map(s => h('button.chip', {
      type: 'button', title: `${s.title}. ${P.blocked(s) || s.mechanism || ''}`, disabled: !!P.blocked(s), onclick: () => P.placeAt(s.id, { kind, id: sel[kind] }),
    }, s.label))));
  }
  /** The valid targets glow; opts as NetMap.pick, null ends it. */
  function pick(opts) { picking = opts; preview(null); net.map.pick(opts); if (opts) net.select(null) }
  /** Shows where automatic placement would go: {nodes, links, preferred} of GET topology/targets, or null.  The map says what
      glows: the places of the scenario named in label; its button ends the view. */
  function preview(t, label) {
    targets = t; what = label;
    shows.hidden = !t || !graph || !label;
    if (!t || !graph) return net.setCustom(null);
    const p = t.preferred, groups = p.groups || [], any = p.nodes.length + p.links.length + groups.length > 0;
    const nodes = new Set([...(any ? p.nodes : t.nodes), ...groups.flatMap(x => groupNodes(graph, x))]), links = new Set(any ? p.links : t.links);
    if (label) fill(shows, h('i.glow'), h('span', `Possible places for ${label}: ${[nodes.size && `${nodes.size} ${nodes.size === 1 ? 'site' : 'sites'}`, links.size && `${links.size} ${links.size === 1 ? 'link' : 'links'}`].filter(Boolean).join(', ') || 'none'}`),
      btn('', () => P.endPreview(), { cls: 'ghost sm icon', icon: 'x', label: `end the view of the places for ${label}` }));
    net.setCustom({
      node: n => nodes.has(n.id) ? { fill: '--accent', r: 6, halo: { color: '--accent', r: 12, alpha: .3 } } : { alpha: .45 },
      link: l => links.has(l.id) ? { color: '--accent', width: 3.6, glow: true } : { alpha: .35 },
    });
  }

  function refresh() { truth(); grid.refresh(); time.refresh() }
  /** brings the map into view, for a narrow window where it stands below the form */
  function reveal(always) { const r = net.el.getBoundingClientRect(); if (always || r.top < 40 || r.bottom > innerHeight - 20) net.el.scrollIntoView({ block: 'center', behavior: 'smooth' }) }
  return {
    el, net, show, refresh, pick, preview, reveal,
    highlight: t => net.map.highlight(t),
    /** root cause and affected elements of a Truth fill the map */
    fit(t) { net.map.fit([...t.root_nodes, ...t.affected_nodes].map(node => ({ node })).concat([...t.root_links, ...t.affected_links].map(link => ({ link })))); reveal() },
    destroy() { seq++; grid.destroy(); time.destroy(); net.destroy() },
  };
}

/** Graphs of this visit: plain ones at once, with the probe after a simulator run; the same question is asked once.
    last(key) = the newest one, with the probe when there is one. */
export function graphStore(P) {
  const known = new Map(), last = new Map(), parts = k => ({ set: k.split('/')[0], name: k.split('/').slice(1).join('/') });
  const keep = (key, g) => { if (g.probe || !(last.get(key) || {}).probe) last.set(key, g); return g };
  const get = (key, probe) => {
    const q = { ...parts(key), ...(probe ? { probe: 1, ...P.simOptions() } : {}) }, k = JSON.stringify(q);
    if (!known.has(k)) known.set(k, api.get('topology', q).then(g => keep(key, g)).catch(e => { known.delete(k); throw e }));
    return known.get(k);
  };
  return { get, last: key => last.get(key), parts };
}

/** What a target is, in words: "S0012 to S0011, 14.2 km, 18 GHz, fade margin 31.2 dB". */
export function targetWords(target, g) {
  const t = parseTarget(target), node = i => g && g.nodes.find(x => x.id === i), name = i => (node(i) || { name: 'site ' + i }).name, num = (v, unit) => v === null || v === undefined ? null : `${fmt.num(v, 1)} ${unit}`;
  if (!t) return '';
  if (t.kind === 'node') { const n = node(t.id); return n ? [n.name, n.core ? 'management core' : n.role, n.device_type, plural(n.degree, 'link')].filter(Boolean).join(', ') : name(t.id) }
  if (t.kind === 'group') return (t.id === 'all' ? 'all sites' : g && (g.groups.mgmt || {})[t.id] ? 'management group' : 'power group') + (g ? `, ${groupNodes(g, t.id).length} sites` : '');
  const l = (g && g.links.find(x => x.id === t.id)) || {}, margin = num(l.margin_db, 'dB');
  return [`${name(t.a)} to ${name(t.b)}`, num(l.km, 'km'), l.freq_mhz && num(l.freq_mhz / 1000, 'GHz'), l.type === 'leased' && 'leased line', margin && `fade margin ${margin}`].filter(Boolean).join(', ');
}
