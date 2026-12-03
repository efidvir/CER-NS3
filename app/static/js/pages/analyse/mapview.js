/* The map of the case: true root and affected sites, alarms of the chosen set and time, Magneton's ranking, a measure of the
   links or sites, management tree.  Everything comes from the store; a click on the map goes back to it. */
import { api, exp, fmt, state, DASH } from '../../core.js';
import { h, fill, kv, btn, guard, seg } from '../../ui.js';
import { netPanel, rootLinks } from '../../parts/netpanel.js';
import { clockSpan, dur, paramText, plural, protoTitle, runTitle } from './words.js';

/** link measures of GET linkkpi, and the site measure of GET nodekpi, which needs no PM files */
const MEASURES = {
  uas: 'Unavailable seconds', es: 'Errored seconds', rsl_drop: 'Fall of receive level', mse: 'Modulation error (MSE)', util: 'Utilisation', tput_drop: 'Traffic lost', deviation: 'Sites: KPI deviation',
};
const RAMP = ['--q1', '--q2', '--q3', '--q4', '--q5', '--q6'];
/** sites of the ranking with a ring, a true root always has one; pulses per picture of the player; so many alarms can mark their links */
const TOP = 10, PULSES = 24, FEW = 300;

/** go(tab) opens a tab.  Returns {el, net, pulse(sites), follow(table, row -> site), showRoot(), destroy()}; net = the network panel */
export function mapView(s, { go }) {
  let kpi = null, dev = null, asked = 0, mine = false, hot = new Set(), later = 0;
  /* the VPN paths of the selected site: answers of GET vpns by second, what the select says, and the links that are marked */
  let vpns = new Map(), vpnPick = '', vpnLinks = null;
  const which = seg({
    label: 'alarms on the map', value: 'fault', onChange: v => s.setFault(v === 'fault'),
    items: [{ value: 'fault', label: 'Fault-caused', title: 'only alarms that the same network without the fault does not have' },
      { value: 'all', label: 'All alarms', title: 'also the background: fades, chronic faults, nuisance alarms' }],
  });
  const pick = h('select', { 'aria-label': 'measure that colours the links or sites', onchange: guard(() => measure(pick.value)) });
  const np = netPanel({ title: 'Map', store: 'analyse', cls: 'an-map', layers: ['truth', 'ranks', 'alarms', 'kpi', 'tree', 'names'], actions: [which, pick], onSelect: x => s.select(x, 'map'), extra: card });
  const scale = h('div.an-scale', { hidden: true });
  np.el.bodyEl.append(scale);
  np.onLayer = guard((k, on) => {
    if (k === 'kpi' && !mine) return measure(!on ? '' : pick.value || (s.data.have.pm ? 'uas' : 'deviation'));
  });
  const layer = on => { if (np.layer('kpi') !== on) { mine = true; np.setLayer('kpi', on); mine = false } };

  /* ---------- measure: of the fault window, or of the time that Magneton reads */
  async function measure(m) {
    const my = ++asked, input = s.mode === 'input', [from, to] = input ? s.range() : [null, null], base = exp(s.name), at = { case: s.cid };
    pick.value = m;
    const r = !m ? null : m === 'deviation' ? await api.get(base + '/nodekpi', at) : await api.get(base + '/linkkpi', { ...at, metric: m, from, to });
    if (my !== asked) return;
    dev = m === 'deviation' ? r : null;
    kpi = r && !dev ? { ...r, input } : null;
    looks();
    np.setKpi(kpi && linkColours(kpi));
    if (dev) legend(dev.title, '0', '1', 'window against the baseline of the site');
    scale.hidden = !m;
    layer(!!m);
    np.card();
  }
  /** netPanel scales from 0 to the largest value.  The MSE is negative, so it is shown as the distance to the best link; a link
      that gained level or traffic counts as 0. */
  function linkColours(k) {
    const v = Object.values(k.values).filter(x => x !== null), lo = k.metric === 'mse' ? Math.min(0, ...v) : 0, name = MEASURES[k.metric];
    const against = { twin: ', against the no-fault case', before: ', against the time before' }[k.basis] || '';
    legend(k.title, `${fmt.num(lo, 1)} ${k.unit}`, `${fmt.num(Math.max(lo, ...v), 1)} ${k.unit}`, clockSpan(k.from, k.to) + against);
    const values = Object.fromEntries(Object.entries(k.values).map(([id, x]) => [id, x === null ? null : Math.max(0, x - lo)]));
    return { metric: k.metric, unit: k.unit, label: lo < 0 ? name + ' above the best link' : name, values };
  }
  const legend = (title, lo, hi, sub) => fill(scale, h('b', title), h('div.row', h('span.num', lo), h('i'), h('span.num', hi)), h('span.dim.xs', sub));

  /* ---------- looks of single elements */
  const looks = () => np.setCustom({ node: dev && devLook, link: l => vpnLinks ? vpnLook(l.id) : hot.has(l.id) && np.layer('alarms') && !kpi ? { color: '--crit', width: 2.2, glow: true } : null });
  const vpnLook = id => vpnLinks.now.has(id) ? { color: '--accent', width: 3.2, glow: true } : vpnLinks.old.has(id) ? { color: '--crit', width: 2.6, dash: [5, 4] } : { alpha: .3 };
  function devLook(n) {
    const v = dev.values[n.id];
    if (v === null || v === undefined) return { alpha: .4 };
    return { fill: RAMP[Math.min(5, Math.floor(v * 6))], stroke: '--panel', r: 4 + 7 * v, label: np.layer('names') ? undefined : '', badge: v >= .5 ? { text: fmt.num(v, 2), color: '--q4' } : undefined };
  }

  /* ---------- card of the selected element: what this case knows about it */
  function card(sel) {
    if (!s.data) return null;
    const more = (text, tab, icon) => btn(text, () => go(tab), { cls: 'sm', icon }), rows = sel.node !== undefined ? siteRows(sel.node) : linkRows(sel.link);
    const a = more('Its alarms', 'alarms', 'bolt'), r = more(sel.node !== undefined ? 'Its links' : 'Its radio charts', 'radio', 'wave');
    return [rows.length ? kv(rows) : null, h('div.row', sel.node !== undefined ? [a, r] : [r, a])];
  }

  /* ---------- VPN paths through the selected site, at the moment shown or at the end of the fault, against the second before the fault */
  const vpnTime = () => Math.round(s.mode === 'at' ? s.t : s.data.times.fault ? s.data.times.fault[1] - 1 : s.data.times.sim_s);
  /** {t, vpns}, or null while it loads or when the case kept no paths */
  function vpnsAt(t) {
    const all = vpns, put = x => { all.set(t, x); if (all === vpns) np.card() };         // an error leaves the row out
    if (!all.has(t)) { all.set(t, null); api.get(exp(s.name) + '/vpns', { case: s.cid, t }).then(put, () => {}) }
    return all.get(t);
  }
  function vpnRow(id) {
    if (!s.data.have.vpns || !s.data.have.events) return null;
    const t = vpnTime(), f = s.data.times.fault, since = f && t >= f[0], now = vpnsAt(t), then = since ? vpnsAt(Math.max(0, f[0] - 1)) : now;
    if (!now || !then) return null;
    const through = v => !!v && v.path.includes(id), was = new Map(then.vpns.map(v => [v.id, v])), same = (a, b) => a.path.join() === b.path.join();
    /* lost: no path now; left: the path goes around this site now; came: it goes through this site since the fault */
    const list = now.vpns.filter(v => through(v) || through(was.get(v.id))).map(v => {
      const w = was.get(v.id) || v;
      return { ...v, was: w, how: !v.path.length ? 'lost' : same(v, w) ? '' : !through(v) ? 'left' : through(w) ? 'moved' : 'came' };
    }).sort((a, b) => !a.how - !b.how);
    if (!list.length) { mark(null); return ['VPN paths', `none through this site at ${fmt.clock(t)}`] }
    const n = how => list.filter(v => v.how === how).length, here = list.filter(through).length;
    const diff = [n('lost') && `${n('lost')} lost`, n('left') && `${n('left')} now around it`, n('moved') && `${n('moved')} changed`, n('came') && `${n('came')} new here`].filter(Boolean).join(', ');
    const hit = new Set((s.data.truth || []).flatMap(x => x.vpn_ids || [])), served = list.filter(v => hit.has(v.id)).length;
    mark(vpnPick === 'all' ? list : list.filter(v => String(v.id) === vpnPick));
    const name = v => `${s.nodeName(v.src ?? v.was.path[0])} to ${s.nodeName(v.dst ?? v.was.path[v.was.path.length - 1])}, ${{ lost: 'no path now', left: 'now around this site', moved: 'changed path', came: 'new here' }[v.how] || plural(v.path.length - 1, 'hop')}${v.share ? `, ${fmt.pct(v.share)} of the traffic of ${s.nodeName(v.src)}` : ''}`;
    const pickVpn = h('select', { 'aria-label': 'VPN paths on the map', onchange: () => { vpnPick = pickVpn.value; np.card() } },
      [['', 'not on the map'], ['all', list.length === 1 ? 'the one path' : `all ${list.length} paths`], ...list.map(v => [String(v.id), name(v)])].map(([value, text]) => h('option', { value, selected: value === vpnPick }, text)));
    return ['VPN paths', h('div.an-vpn', h('span', `${here} through this site at ${fmt.clock(t)}${since ? `; since the fault: ${diff || 'no change'}` : ''}${served ? `; the fault stops ${served} of these services` : ''}`), pickVpn)];
  }
  /** marks the paths of a list of VPNs: the links in use, and dashed the ones that only the path before the fault had */
  function mark(list) {
    const links = p => p.slice(1).map((b, i) => `${Math.min(p[i], b)}-${Math.max(p[i], b)}`), was = vpnLinks;
    vpnLinks = list && list.length ? { now: new Set(list.flatMap(v => links(v.path))), old: new Set(list.flatMap(v => links(v.was.path))) } : null;
    if (vpnLinks || was) looks();
  }
  /** w = kpi.worst of a link with the value -99 dBm, which is no measured level */
  const noSignal = w => { const n = Math.round((kpi.to - kpi.from) / 900); return w.dark_bins < n ? `-99 dBm in ${w.dark_bins} of ${n} intervals` : '-99 dBm all the time' };
  const alarmsOf = id => s.data.alarms && s.data.alarms.by_node.find(x => x.id === id);
  const placeOf = id => { const m = s.answer(); return m && m.ranking.find(x => x.node === id) };
  function siteRows(id) {
    const d = s.data, m = s.answer(), a = alarmsOf(id), r = placeOf(id), hop = s.hops(id), v = dev && dev.values[id], f0 = (d.times.fault || [])[0], out = [];
    if (d.label.scoreable) out.push(['From the true root', d.label.root_nodes.includes(id) ? 'true root' : hop === null ? 'no path' : plural(hop, 'hop')]);
    if (d.alarms) out.push(['Alarms', !a ? '0' : fmt.int(a.n) + (a.fault === null ? '' : `, ${fmt.int(a.fault)} fault-caused`)]);
    if (a && a.first_fault_t !== null && f0 !== undefined) out.push(['First fault-caused alarm', `${fmt.clock(a.first_fault_t)}, ${a.first_fault_t - f0 < 1 ? 'at once' : dur(a.first_fault_t - f0) + ' after the start'}`]);
    if (m) out.push([`Magneton, ${protoTitle(m.protocol).toLowerCase()}`, r ? `place ${r.rank}, score ${fmt.num(r.score, 3)}` : 'not ranked']);
    if (v !== null && v !== undefined) out.push(['KPI deviation', `${fmt.num(v, 2)} of 1; ${(dev.top[id] || []).map(k => `${k.kpi} ${fmt.num(k.before, 1)} to ${fmt.num(k.window, 1)}`).join('; ') || 'no KPI stands out'}`]);
    return [...out, vpnRow(id)].filter(Boolean);
  }
  function linkRows(id) {
    const d = s.data, end = d.times.sim_s, v = kpi && kpi.values[id], w = kpi && kpi.worst[id], out = [];
    if (kpi) {
      const where = w && w.dir ? `, ${w.dir.map(s.nodeName).join(' to ')}${w.carrier ? ', carrier ' + w.carrier : ''}` : '';
      const ref = w && w.ref !== null && w.ref !== undefined ? ` (${fmt.num(w.ref, 1)} ${kpi.basis === 'twin' ? 'without the fault' : 'before'}, ${fmt.num(w.now, 1)} now)` : '';
      out.push([MEASURES[kpi.metric], w && w.signal === false ? `${noSignal(w)}: the far transmitter is off or the fade goes below the scale${where}` : v === null || v === undefined ? DASH : `${fmt.num(v, 1)} ${kpi.unit}${where}${ref}`]);
    }
    const r = s.replay && s.replay.r, li = r ? r.links.indexOf(id) : -1, turns = li < 0 ? [] : r.alarms.filter(a => a[3] === li && r.keys[a[4]].startsWith('protection_switch'));
    if (turns.length) out.push(['Protection switchovers', `${turns.length}: ${turns.slice(0, 4).map(a => `${fmt.clock(a[0])} at ${s.nodeName(a[2])}`).join(', ')}${turns.length > 4 ? ', ...' : ''}`]);
    for (const t of d.truth || []) if (t.root_links.includes(id)) out.push([t.label, [t.id === 'P-14' ? 'under the moving field' : 'true root cause', paramText(t)].filter(Boolean).join(', ')]);
    const bg = (d.background || []).filter(b => String(b.target).split('#')[0] === id);
    const when = b => b.t0 <= 0 && b.t1 >= end ? 'all the time' : clockSpan(b.t0, b.t1 >= end ? null : b.t1);
    if (bg.length) out.push(['Background', bg.slice(0, 3).map(b => `${String(b.kind).replace(/_/g, ' ')} ${when(b)}`).join('; ') + (bg.length > 3 ? `; ${bg.length - 3} more` : '')]);
    return out;
  }
  /** more lines in the tooltip of the map */
  np.map.tooltip(t => {
    const out = [];
    if (!s.data || !t) return null;
    if (t.kind === 'node') {
      const a = alarmsOf(t.id), r = placeOf(t.id), hop = s.hops(t.id);
      if (a) out.push(['Alarms in the run', fmt.int(a.n) + (a.fault ? `, ${fmt.int(a.fault)} fault-caused` : '')]);
      if (s.data.label.scoreable && hop) out.push(['From the true root', plural(hop, 'hop')]);
      if (r) out.push(['Magneton', `place ${r.rank}, score ${fmt.num(r.score, 3)}`]);
    } else {
      const n = s.shown().links.get(t.id), v = kpi && kpi.values[t.id];
      if (n) out.push([s.faultOnly() ? 'Fault-caused alarms' : 'Alarms', fmt.int(n)]);
      if (v !== null && v !== undefined) out.push([MEASURES[kpi.metric], (kpi.worst[t.id] || {}).signal === false ? noSignal(kpi.worst[t.id]) : `${fmt.num(v, 1)} ${kpi.unit}`]);
    }
    return out.length ? out : null;
  });

  /* ---------- layers from the store */
  function network() {
    const d = s.data, can = m => m === 'deviation' ? d.have.deviation : d.have.pm;
    asked++;
    kpi = dev = vpnLinks = null;
    vpns = new Map();
    vpnPick = '';
    if (!s.graph) return np.empty('No map', s.error || 'The topology of this case is not available.', btn('Try again', () => s.open(s.cid, state.exp.config), { icon: 'refresh', cls: 'sm' }));
    np.setTitle(s.graph.name);
    looks();
    np.setKpi(null);
    layer(false);
    np.setGraph(s.graph);
    np.setTruth(d.truth, d.truth_from === 'preview' ? 'planned' : 'true');
    fill(pick, h('option', { value: '' }, 'no measure'), Object.entries(MEASURES).map(([m, t]) => h('option', { value: m, disabled: !can(m) }, t + (can(m) || m === 'deviation' ? '' : ' (no PM files)'))));
    pick.title = d.have.pm ? 'colours the links by a measure of the fault window, or the sites by their deviation'
      : 'The PM files of this case were not kept, so the link measures are missing. The deviation of the sites comes from the input of Magneton.';
    scale.hidden = true;
    ranks(); alarms();
  }
  function ranks() {
    const m = s.answer(), old = s.compared(), named = a => a ? a.ranking.filter(r => r.node !== null) : [], at = (a, id) => named(a).find(x => x.node === id);
    const list = named(m).filter((r, i) => i < TOP || s.data.label.root_nodes.includes(r.node)).map(r => {
      const was = old && (at(old, r.node) ? `; place ${at(old, r.node).rank} in ${runTitle(old.run)}` : `; not ranked in ${runTitle(old.run)}`);
      return { id: r.node, rank: r.rank, tip: `${r.name}: place ${r.rank} in ${runTitle(m.run)}, score ${fmt.num(r.score, 3)}${was || ''}` };
    });
    /* sites that only the compared answer names carry their place in brackets */
    for (const r of named(old).slice(0, 3)) {
      if (!list.some(x => x.id === r.node)) list.push({ id: r.node, rank: `(${r.rank})`, tip: `${r.name}: place ${r.rank} in ${runTitle(old.run)}, ${at(m, r.node) ? 'lower' : 'not ranked'} in the answer shown` });
    }
    np.setRanks(list);
    np.card();
  }
  function alarms() {
    const a = s.shown(), f = s.faultOnly(), now = s.mode === 'at', st = now && s.replay ? s.replay.state(s.t) : {}, weight = f || now ? .34 : .2;
    which.hidden = s.mode === 'input' || !s.canFault();
    which.set(f ? 'fault' : 'all');
    np.setAlarms(new Map([...a.nodes].map(([id, n]) => [id, { n, weight, sev: a.sev.get(id) }])), f ? `fault-caused alarms${now ? ', active' : ''}` : s.mode === 'input' ? 'alarms of the input' : now ? 'active alarms' : 'alarms');
    /* links with alarms glow, unless the trace knows that they are down; all alarms of a day would mark almost every link */
    hot = new Set(f || now || (s.mode === 'input' && a.n < FEW) ? [...a.links.keys()].filter(l => !(st.down && st.down.has(l))) : []);
    np.setState({ down: st.down || new Set(), dark: st.dark || new Set(), off: st.off || new Set() });
  }
  /** the card of a site says which VPN paths there are at the moment shown; the player asks when it stops for a while */
  const cardSoon = () => { if (s.sel && s.sel.node !== undefined) { clearTimeout(later); later = setTimeout(() => np.card(), 350) } };
  /** the link measure follows the time that the other layers show */
  const again = () => { if (kpi) measure(kpi.metric).catch(() => {}) };

  s.on('case', network);
  s.on('answer', () => { ranks(); alarms(); if (s.mode === 'input') again() });
  s.on('time', () => { alarms(); cardSoon(); if (kpi && s.mode !== 'at' && kpi.input !== (s.mode === 'input')) { kpi.input = !kpi.input; again() } });
  s.on('alarms', alarms);
  s.on('sel', from => {
    vpnPick = '';
    mark(null);
    if (from !== 'map') np.select(s.sel); else np.card();
  });
  s.on('step', ({ nodes, faults }) => {
    if (np.layer('alarms')) for (const node of [...nodes].slice(0, PULSES)) np.map.pulse({ node, kind: 'alarm' });
    for (const f of faults) for (const t of [...f.root_nodes.map(node => ({ node })), ...f.root_links.map(link => ({ link }))]) np.map.pulse({ ...t, kind: 'fault' });
  });

  return {
    el: np.el, net: np, measure: guard(measure),
    pulse(ids) { for (const node of ids) if (node !== null) np.map.pulse({ node, kind: 'rank' }) },
    /** rows of a table mark their site on the map while the pointer or the focus is on them */
    follow(tb, site) {
      const mark = e => {
        const tr = e.target.closest('tbody tr'), r = tr && tb.rows()[[...tr.parentNode.children].indexOf(tr)], node = r && site(r);
        np.map.highlight(node === null || node === undefined ? null : { node });
      };
      for (const ev of ['pointerover', 'focusin']) tb.addEventListener(ev, mark);
      for (const ev of ['pointerleave', 'focusout']) tb.addEventListener(ev, () => np.map.highlight(null));
      return tb;
    },
    showRoot() {
      const t = (s.data.truth || [])[0], l = t && rootLinks(t);
      if (!t || !s.graph) return;
      if (!np.layer('truth')) np.setLayer('truth', true);
      s.select(l.length ? { link: l[0] } : t.root_nodes.length ? { node: t.root_nodes[0] } : null);
      const ids = [...new Set([...s.data.label.root_nodes, ...t.affected_nodes])];
      if (ids.length) np.map.fit(ids.map(node => ({ node })));
    },
    destroy() { clearTimeout(later); np.destroy() },
  };
}
