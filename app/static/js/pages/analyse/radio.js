/* Tab "Radio": the 15-minute series of the selected link with the fault window behind them, and the link budget of a faded hop.
   One chart per measure, one line per carrier and direction, all with the same time axis; a click on a chart moves the time of
   the map.  A row of the PM files belongs to the equipment at one end: what it receives (levels, errors, modulation) comes from
   the other end, what it sends (transmit level, Ethernet) goes there.  The names of the lines say the direction. */
import { api, exp, fmt, link } from '../../core.js';
import { h, fill, btn, emptyState, linkBtn, note, seg, spinner } from '../../ui.js';
import { timeBands, timeSeries } from '../../charts.js';
import { place, whyEmpty } from './words.js';

const S15 = 's per 15 min', has = v => v !== null && v !== undefined;
const ref = (y, label, color = '--ink-3') => has(y) ? [{ y, label, color }] : [];
const levels = d => [...ref(d.designed_rsl_dbm, d.atpc === 1 ? 'designed level at full power' : 'designed level'), ...ref(d.rx_threshold_dbm, 'receiver threshold', '--crit')];
const profiles = d => ref(d.planned_max_profile, 'planned highest profile');
/** The end of the scale: the far transmitter is off, or a fade takes the level below it */
const NO_SIGNAL = -99;
/** One chart per entry.  tab: table and column of GET pm.  low: of many carriers the lowest value counts as the worst.
    sent: a value of the sending equipment.  level: the axis follows the values instead of starting at 0.
    quiet: only with "All charts", or for a fault of the list in `for`. */
const CHARTS = [
  { id: 'rsl', title: 'Receive level', unit: 'dBm', tab: 'radio', col: 'rsl_min', sub: 'lowest value of each 15 minutes; -99 is the end of the scale: far transmitter off, or a fade that deep', low: true, level: true, refs: levels },
  { id: 'rslmax', title: 'Receive level, highest', unit: 'dBm', tab: 'radio', col: 'rsl_max', sub: 'the distance to the lowest level is the spread inside the 15 minutes', level: true, refs: levels, quiet: true, for: ['P-29'] },
  { id: 'tsl', title: 'Transmit level', unit: 'dBm', tab: 'radio', col: 'tsl_max', sent: true, sub: 'highest value; -99 means transmitter off; ATPC raises it during a fade', level: true, refs: d => ref(d.tx_power_dbm, 'planned power') },
  { id: 'mse', title: 'Modulation error (MSE)', unit: 'dB', tab: 'radio', col: 'mse_max', sub: 'worst value; 0 means no lock', level: true },
  { id: 'prof', title: 'Lowest modulation profile', unit: 'profile', tab: 'radio', col: 'prof_min', sub: 'while the receiver was locked; 15 minutes without lock keep the last one', low: true, refs: profiles },
  { id: 'profmax', title: 'Highest modulation profile', unit: 'profile', tab: 'radio', col: 'prof_max', sub: 'a distance to the lowest profile at a normal level means that the modulation switches', low: true, refs: profiles, quiet: true, for: ['P-29'] },
  { id: 'cap', title: 'Capacity with the modulation in use', unit: 'Mbit/s', tab: 'eth', col: 'cap_avg', sub: 'mean of each 15 minutes', low: true, y0: 0, refs: d => ref(d.capacity_mbps, 'planned capacity') },
  { id: 'es', title: 'Errored seconds', unit: S15, tab: 'radio', col: 'es', y0: 0 },
  { id: 'ses', title: 'Severely errored seconds', unit: S15, tab: 'radio', col: 'ses', y0: 0, quiet: true },
  { id: 'uas', title: 'Unavailable seconds', unit: S15, tab: 'radio', col: 'uas', y0: 0 },
  { id: 'bbe', title: 'Background block errors', unit: 'blocks', tab: 'radio', col: 'bbe', y0: 0, quiet: true },
  { id: 'xpi', title: 'Cross-polar discrimination (XPI)', unit: 'dB', tab: 'radio', col: 'xpi_min', sub: 'lowest value; 0 means XPIC lost', low: true, level: true, quiet: true },
  { id: 'tput', title: 'Traffic', unit: 'Mbit/s', tab: 'eth', col: 'tput_avg', sub: 'mean of each 15 minutes', y0: 0 },
  { id: 'peak', title: 'Traffic, highest second', unit: 'Mbit/s', tab: 'eth', col: 'tput_peak', y0: 0, quiet: true },
  { id: 'util', title: 'Utilisation', unit: '%', tab: 'eth', col: 'util_avg', y0: 0, quiet: true },
];
/** more lines than colours: then the worst value over the carriers, one line per direction */
const MAX_LINES = 8;
/** direction in which the value of a row travels: 'AZ' = from the first site of the link to the second */
const way = (c, r) => (c.tab === 'eth' || !!c.sent) === (r.side === 'A') ? 'AZ' : 'ZA';

export function radioTab(s) {
  const el = h('div.stack'), top = h('div.an-filter'), facts = h('div.small.mut'), budgetBox = h('div'), box = h('div.an-charts');
  let cur = null, pm = null, dir = 'both', more = false, charts = [], shown = false, asked = 0;
  el.append(top, facts, budgetBox, box);
  const clean = () => { for (const c of charts) c.destroy(); charts = [] };

  /* ---------- which link: the selected one, else one of the selected site, else the one of the fault */
  function choose() {
    const all = s.graph ? s.graph.links : [], t = (s.data.truth || [])[0];
    const of = n => { const l = all.filter(x => x.a === n || x.b === n); return (l.find(x => x.id === cur) || l.find(x => x.type === 'radio') || l[0] || {}).id || null };
    if (s.sel) return s.sel.link || of(s.sel.node);
    if (all.some(l => l.id === cur)) return cur;
    /* the weather field R-14 lists every link under the cell as a root: there the centre decides */
    if (t) return (t.id !== 'P-14' && t.root_links[0]) || (t.root_nodes.length ? of(t.root_nodes[0]) : null);
    return (all.find(l => l.type === 'radio') || {}).id || null;
  }
  function bar() {
    const all = s.graph.links, l = all.find(x => x.id === cur), n = s.sel ? s.sel.node : undefined;
    const hit = new Set((s.data.truth || []).flatMap(t => [...t.root_links, ...t.affected_links]));
    const near = n === undefined ? [] : all.filter(x => x.a === n || x.b === n), fault = all.filter(x => hit.has(x.id) && !near.includes(x));
    const group = (label, list) => list.length > 0 && h('optgroup', { label },
      list.map(x => h('option', { value: x.id, selected: x.id === cur }, `${s.linkName(x.id)} (${x.id})${x.type === 'radio' ? '' : ', leased'}`)));
    const one = (v, a, b) => ({ value: v, label: `${s.nodeName(a)} to ${s.nodeName(b)}`, title: `what ${s.nodeName(a)} sends and ${s.nodeName(b)} receives` });
    fill(top,
      h('label.an-pick.wide', h('span.dim.xs', 'Link'), h('select', { onchange: e => s.select({ link: e.target.value }, 'radio') },
        group('at ' + s.nodeName(n), near), group('fault: root cause and affected', fault), group('all other links', all.filter(x => !near.includes(x) && !fault.includes(x))))),
      l && l.type === 'radio' && seg({ label: 'direction of the link', value: dir, items: [{ value: 'both', label: 'Both' }, one('AZ', l.a, l.b), one('ZA', l.b, l.a)], onChange: v => { dir = v; draw() } }),
      btn(more ? 'Fewer charts' : 'All charts', () => { more = !more; bar(); draw() }, { cls: 'sm' }));
  }

  async function load() {
    if (!shown || !s.data) return;
    const my = ++asked, d = s.data;
    cur = choose();
    fill(budgetBox);
    if (!cur) { clean(); fill(top); fill(facts); return fill(box, emptyState({ icon: 'wave', title: 'No link', text: s.error || 'This case has no network.' })) }
    bar();
    if (!d.have.pm) return missing();
    for (const c of charts) c.update({ busy: true });
    if (!charts.length) fill(box, spinner('reading the radio series'));
    try {
      const r = await api.get(exp(s.name) + '/pm', { case: s.cid, link: cur });
      if (my === asked) { pm = r; draw() }
    } catch (e) { if (my === asked) { clean(); fill(box, note('fail', e.message)) } }
  }
  function missing() {
    clean();
    fill(facts, place(cur, s.graph));
    if (!s.data.have.events) return fill(box, emptyState({ icon: 'wave', title: 'No radio series yet', text: s.data.have.events_error || whyEmpty(s.caseState()) }));
    fill(box, emptyState({
      icon: 'wave', title: 'The radio series were not kept', action: linkBtn('Use these settings for a new run', link('setup', { from: s.name }), { icon: 'plus' }),
      text: 'This case has no PM files (pm_radio.csv, pm_eth.csv). Cases of the first dashboard version kept only the alarms. A new run of the same settings keeps the series.',
    }));
  }

  /* ---------- link budget of a hop with a fade of known depth, in dBm on one scale */
  function budget() {
    const g = pm.design, d = s.data, f = (d.truth || []).find(t => t.id !== 'P-14' && t.root_links.some(l => l === cur)), depth = f && +(f.params.depth_db ?? f.params.extra_db ?? NaN);
    if (!f || !(depth > 0) || !has(g.designed_rsl_dbm) || !has(g.rx_threshold_dbm) || !(pm.radio || []).length) return fill(budgetBox);
    const t1 = f.t1 ?? d.times.sim_s, carrier = +(String(f.target).split('#')[1] || 0), rows = pm.radio.filter(r => !carrier || r.carrier === carrier);
    const low = (a, b, how) => { const v = rows.flatMap(r => r.rsl_min.filter((x, i) => x !== null && pm.t[i] >= a && pm.t[i] + pm.bin_s <= b)); return v.length ? how(v) : null };
    const before = low(0, f.t0, v => v.sort((a, b) => a - b)[v.length >> 1]), least = low(f.t0 - f.t0 % pm.bin_s, Math.ceil(t1 / pm.bin_s) * pm.bin_s, v => v.reduce((a, b) => Math.min(a, b)));
    const want = g.designed_rsl_dbm, th = g.rx_threshold_dbm, margin = want - th, after = want - depth;
    const lo = 5 * Math.floor(Math.min(th, after, least ?? th) / 5) - 5, hi = 5 * Math.ceil(Math.max(want, before ?? want) / 5) + 5, X = v => 100 * (v - lo) / (hi - lo) + '%', W = (a, b) => 100 * Math.abs(a - b) / (hi - lo) + '%';
    const dbm = v => fmt.num(v, 1) + ' dBm', row = (name, value, kind, a, b) => [h('span.mut', name), h('div.an-lb', h('i.th', { style: { left: X(th) } }), b === undefined ? h('i.pt', { class: kind, style: { left: X(a) } }) : h('i.rng', { class: kind, style: { left: X(Math.min(a, b)), width: W(a, b) } })), h('b.num', value)];
    const rest = after - th, atpc = g.atpc === 1;
    fill(budgetBox, h('div.an-budget', { role: 'group', 'aria-label': 'link budget' },
      h('h3', `Link budget in the fade of ${f.label}`), h('div.an-lbs',
        row(atpc ? 'Designed level, full power' : 'Designed level', dbm(want), 'plan', want), row('Receiver threshold', dbm(th), 'crit', th), row('Fade margin', fmt.num(margin, 1) + ' dB', 'plan', th, want),
        row(`Fade of ${f.label}`, fmt.num(depth, 1) + ' dB', 'truth', after, want), row(atpc ? 'Level in the fade, full power' : 'Level in the fade, calculated', dbm(after), rest < 0 ? 'crit' : 'truth', after),
        has(before) && row('Measured before, median', dbm(before), 'meas', before), has(least) && row('Measured in the fade, lowest', dbm(least) + (least <= NO_SIGNAL ? ' or lower' : ''), 'meas', least)),
      h('p.small.mut', `${rest < 0 ? `The fade takes ${fmt.num(-rest, 1)} dB more than the margin: the receiver falls below its threshold.` : `${fmt.num(rest, 1)} dB of the margin remain at the bottom of the fade${atpc ? ' when the transmitter sends at full power' : ''}.`}`
        + (atpc ? ' ATPC holds the level below the designed one and makes up for the first part of a fade with more transmit power.' : '') + ' Measured values are 15-minute lows and hold the background fades too.')));
  }

  /* ---------- charts */
  function linesOf(c, rows) {
    const several = new Set(rows.map(r => r.carrier)).size > 1, l = s.graph.links.find(x => x.id === cur), name = r => (way(c, r) === 'AZ' ? [l.a, l.b] : [l.b, l.a]).map(s.nodeName).join(' to ');
    if (rows.length <= MAX_LINES) return rows.map(r => ({ id: r.side + (r.carrier ?? ''), name: `${several ? `carrier ${r.carrier}, ` : ''}${name(r)}`, y: r[c.col] }));
    return ['A', 'Z'].map(z => rows.filter(r => r.side === z)).filter(q => q.length).map(q => ({
      id: q[0].side, name: `${c.low ? 'lowest' : 'highest'} of ${q.length} carriers, ${name(q[0])}`,
      y: pm.t.map((_, i) => { const v = q.map(r => r[c.col][i]).filter(x => x !== null); return v.length ? Math[c.low ? 'min' : 'max'](...v) : null }),
    }));
  }
  /** axis of a level: the values and the reference lines with a little room */
  function axis(c, series, refs) {
    const v = c.level ? [...series.flatMap(q => q.y), ...refs.map(r => r.y)].filter(x => x !== null) : [];
    if (!v.length) return { y0: c.y0 };
    const y0 = 5 * Math.floor((Math.min(...v) - 2) / 5);
    return { y0, y1: Math.max(5 * Math.ceil(Math.max(...v) / 5), y0 + 5) };
  }
  function draw() {
    if (!pm || !shown) return;
    const d = s.data, g = pm.design, radio = pm.type === 'radio', rowsOf = c => (pm[c.tab] || []).filter(r => dir === 'both' || way(c, r) === dir);
    const fact = (v, t) => has(v) && t, kinds = new Set((d.truth || []).map(t => t.id));
    clean();
    fill(facts, [place(cur, s.graph), fact(g.distance_km, fmt.num(g.distance_km, 1) + ' km'), radio && fact(g.freq_mhz, fmt.num(g.freq_mhz / 1000, 2) + ' GHz'),
      radio && fact(g.n_carriers, g.n_carriers === 1 ? '1 carrier' : g.n_carriers + ' carriers'), fact(g.capacity_mbps, fmt.num(g.capacity_mbps, 0) + ' Mbit/s planned'),
      radio && fact(g.acm_mode, g.acm_mode === 'Adaptive' ? 'adaptive modulation (ACM)' : `modulation ${String(g.acm_mode).toLowerCase()}`),
      radio && g.atpc === 1 && 'ATPC: the level is held below the designed one, the transmitter makes up for fades first'].filter(Boolean).join(', '));
    budget();
    fill(box);
    const list = CHARTS.filter(c => (more || !c.quiet || (c.for || []).some(x => kinds.has(x))) && rowsOf(c).some(r => (r[c.col] || []).some(v => v !== null)));
    if (!list.length) {
      return fill(box, emptyState({ icon: 'wave', title: 'No series for this link', text: radio ? 'The PM files have no row for it.' : 'A leased line has no radio series, and no Ethernet series was written for it.' }));
    }
    const bands = timeBands({ win: d.times.win, onset: d.case.faults ? d.times.onset : null }, d.truth || []);
    charts = list.map((c, i) => {
      const host = h('div.an-chart'), series = linesOf(c, rowsOf(c)), refs = c.refs ? c.refs(g) : [];
      box.append(host);
      return timeSeries(host, {
        title: c.title, unit: c.unit, sub: c.sub, series: series.map(q => ({ ...q, x: pm.t, dx: pm.bin_s, step: true })), dx: pm.bin_s, x0: 0, x1: d.times.sim_s, ...axis(c, series, refs),
        start_epoch: d.times.start_epoch, height: i < 2 ? 170 : 140, group: 'an-case', last: false, endLabels: false, bands, bandLabels: i === 0 ? undefined : false, refs,
        onClick: x => s.setTime('at', x), file: `${c.id}_${cur}`,
      });
    });
    cursor();
  }
  const cursor = () => { for (const c of charts) c.setCursor(s.mode === 'at' ? s.t : null) };
  s.on('case', () => { cur = pm = null; clean(); load() });
  s.on('sel', () => { if (s.sel || !cur) load() });
  s.on('time', cursor);
  return { el, show() { shown = true; if (!pm || choose() !== cur) load(); else draw() }, hide() { shown = false; clean() }, destroy: clean };
}
