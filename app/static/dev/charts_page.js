/* Test page of js/charts.js (not shipped).  All numbers come from dev/charts_*.json, exported from the e2e experiment. */
import { timeSeries, bars, heatmap, gantt, scatter, spark, ring, segbar, timeBands } from '/js/charts.js';

const get = n => fetch(`/dev/charts_${n}.json`).then(r => r.json());
const dev = document.getElementById('dev'), C = window.C = {};
function panel(title, wide) {
  const p = document.createElement('section'), hd = document.createElement('header'), t = document.createElement('h2'), b = document.createElement('div');
  p.className = 'panel' + (wide ? ' w' : ''); b.className = 'body'; t.textContent = title;
  hd.append(t); p.append(hd, b); dev.append(p);
  return () => b.appendChild(document.createElement('div'));
}
const log = [];
window.LOG = log;
const say = k => (...a) => { log.push([k, ...a.map(x => x && x.id !== undefined ? x.id : x)]); if (log.length > 400) log.shift(); };

const [K, H, S] = await Promise.all(['case', 'heat', 'scores'].map(get));
const bands = timeBands({ baseline: K.baseline, win: K.win, onset: K.onset }, K.truth.map(t => ({ ...t, label: 'R-1' })));
const T = { start_epoch: K.start_epoch, x0: 0, x1: K.sim_s, group: 'case' };

{
  const at = panel('One case on one time axis (shared cursor, drag to select a range)', true);
  C.raised = timeSeries(at(), { ...T, title: 'Alarms raised', unit: 'per 15 min', dx: 900, bands, brush: true, onBrush: say('brush'), onHover: () => {},
    series: [{ name: 'all alarms', y: K.timeline.all, kind: 'area', step: true }, { name: 'fault-caused', y: K.timeline.fault, kind: 'area', step: true, color: '--truth' }], log: true });
  C.active = timeSeries(at(), { ...T, title: 'Active alarms', unit: 'alarms', dx: K.active.dx, bands, bandLabels: false, height: 170, series: [{ name: 'all alarms', y: K.active.all }, { name: 'fault-caused', y: K.active.fault, color: '--truth' }] });
  const p = K.pm['11-12'];
  C.rsl = timeSeries(at(), { ...T, title: 'Received level of link 11-12, carrier 1', unit: 'dBm', x: p.t, bands, bandLabels: false, height: 170, refs: [{ y: -72, label: 'receiver threshold -72 dBm' }],
    series: [{ name: 'side A, lowest to highest', kind: 'band', step: true, dx: 900, lo: p.radio.A.rsl_min, hi: p.radio.A.rsl_max }, { name: 'side A, lowest', step: true, dx: 900, y: p.radio.A.rsl_min }] });
  C.tput = timeSeries(at(), { ...T, title: 'Traffic of link 11-12, side A', unit: 'Mbit/s', x: p.t, bands, bandLabels: false, height: 170, series: [{ name: 'average', y: p.eth.A.tput_avg_mbps }, { name: 'peak', y: p.eth.A.tput_peak_mbps }, { name: 'average, side Z', y: p.eth.Z.tput_avg_mbps }] });
  C.hour = heatmap(at(), { title: 'Alarms per site and hour', unit: 'alarms', group: 'case', rows: H.ids.map(i => ({ id: i, label: `site ${i}` })), cols: [...Array(24)].map((_, i) => `${String(i).padStart(2, '0')}:00`), colX: [...Array(24)].map((_, i) => i * 3600),
    values: H.hour, log: true, maxHeight: 300, onClick: say('cell') });
  const sites = [...new Set(K.alarms.map(a => a[2]))].sort((a, b) => a - b);
  C.alarms = gantt(at(), { ...T, title: 'Alarms per site', sub: `${K.alarms.length.toLocaleString('en-US')} intervals`, bands, brush: true, onBrush: say('gbrush'), maxHeight: 300, kinds: [{ id: 0, name: 'background', color: '--other' }, { id: 1, name: 'fault-caused', color: '--truth' }],
    lanes: sites.map(n => ({ id: n, label: `site ${n}`, items: K.alarms.filter(a => a[2] === n).map(a => ({ t0: a[0], t1: a[1], kind: a[5], label: K.keys[a[4]], tip: a[3] && `link ${a[3]}` })) })), onClick: say('alarm') });
}
{
  const at = panel('Bars');
  C.keys = bars(at(), { title: 'Alarms by type', unit: 'alarms', names: ['all', 'fault-caused'], colors: ['--s1', '--truth'], items: K.by_key.map(k => ({ id: k.key, label: k.key, value: k.n, value2: k.fault })), maxHeight: 330, onClick: say('bar'), selected: 'lost_contact' });
  const at2 = panel('Columns');
  C.col = bars(at2(), { dir: 'v', title: 'Alarms per hour', unit: 'alarms', items: H.hour[0].map((_, i) => ({ id: i, label: `${String(i).padStart(2, '0')}:00`, value: H.hour.reduce((a, r) => a + r[i], 0) })), onClick: say('col') });
  const cs = [...new Set(S.ranks.map(r => `${r.topo} ${r.scenario}`))], rk = (run, c) => S.ranks.find(r => r.run === run && r.arm === 'magneton' && r.protocol === 'window' && `${r.topo} ${r.scenario}` === c)?.rank;
  C.neg = bars(at2(), { title: 'Rank change with tau 0.4', sub: 'negative = nearer to rank 1, protocol window', unit: 'places', items: cs.map(c => ({ id: c, label: c, value: rk('tau04', c) - rk('release', c), color: rk('tau04', c) > rk('release', c) ? '--dp' : '--dn' })), axis: true });
  C.col2 = bars(at2(), { dir: 'v', title: 'Fault-caused alarms by type', unit: 'alarms', height: 190, colors: ['--truth'], items: K.by_key.filter(k => k.fault).map(k => ({ id: k.key, label: k.key, value: k.fault })) });
}
{
  const at = panel('Rank of the true root cause (Magneton)', true), R = S.ranks.filter(r => r.arm === 'magneton'), rows = [...new Set(R.map(r => `${r.run}|${r.protocol}|${r.topo}`))], cols = [...new Set(R.map(r => r.scenario))];
  C.rank = heatmap(at(), { title: 'Rank of the true root', sub: 'per Magneton run, protocol and topology', scale: 'rank', rows: rows.map(r => r.replace(/\|/g, ' · ')), cols: [...cols.map(c => c.replace(/P-0?/, 'R-')), 'P-26 (not run)'],
    values: (r, c) => { const q = R.find(x => `${x.run}|${x.protocol}|${x.topo}` === rows[r] && x.scenario === cols[c]); return !q ? null : q.rank > q.universe ? Infinity : q.rank; }, onClick: say('rank') });
  C.diff = heatmap(at(), { title: 'P-17 minus the no-fault twin, alarms per site and hour', unit: 'alarms', scale: 'div', rows: H.ids.map(i => `site ${i}`), cols: [...Array(24)].map((_, i) => `${String(i).padStart(2, '0')}:00`), values: H.diff, maxHeight: 240 });
  C.big = heatmap(at(), { title: 'Alarms per site and 5 minutes', sub: `${H.big.rows.length.toLocaleString('en-US')} sites of ten cases, ${H.big.rows[0].length} bins`, unit: 'alarms', rows: H.big.labels, cols: H.big.rows[0].map((_, i) => `${String(Math.floor(i / 12)).padStart(2, '0')}:${String(i % 12 * 5).padStart(2, '0')}`),
    values: H.big.rows, log: true, maxHeight: 380 });
}
{
  const at = panel('Stages per case, wall clock', true), kind = { sim: 'simulator', writer: 'Insight writer', validate: 'format check', translator: 'translator', archive: 'archive', magneton: 'Magneton' }, t0 = Math.min(...S.cases.map(c => c.started));
  C.stages = gantt(at(), { title: 'Stages per case', sub: 'time since the first case started', kinds: Object.entries(kind).map(([id, name]) => ({ id, name })), onClick: say('stage'),
    lanes: S.cases.map(c => { let t = c.started - t0; return { id: c.case_id, label: c.case_id.split('/').slice(1).join(' ').replace('low ', ''), items: Object.entries(c.stages_s).map(([k, v]) => { const q = { t0: t, t1: t + v, kind: kind[k] ? k : 'magneton', label: `${v.toFixed(v < 10 ? 1 : 0)} s`, tip: k }; t += v; return q; }) }; }) });
}
{
  const at = panel('Scatter'), tp = [...new Set(S.links.map(l => l.topo))];
  C.links = scatter(at(), { title: 'Designed receive level against link length', unit: 'dBm', xUnit: 'km', xLabel: 'link length', yLabel: 'designed RSL', height: 300, onClick: say('link'), series: tp.map(t => ({ name: t, points: S.links.filter(l => l.topo === t).map(l => ({ x: l.km, y: l.rsl, id: l.link, label: `link ${l.link}`, tip: `${l.mhz} MHz, ${l.cap} Mbit/s` })) })) });
  const at2 = panel('Dense scatter, logarithmic'), D = K.alarms.filter(a => a[1] > a[0]);
  C.dense = scatter(at2(), { title: 'Alarm duration against start time', unit: 's', xLabel: 'start', xUnit: 'h', yLabel: 'duration', log: true, height: 300, series: [0, 1].map(f => ({ name: f ? 'fault-caused' : 'background', color: f ? '--truth' : '--s1', shape: f ? 'diamond' : 'circle', points: D.filter(a => a[5] === f).map(a => ({ x: +(a[0] / 3600).toFixed(3), y: a[1] - a[0], label: `${K.keys[a[4]]}, site ${a[2]}` })) })) });
}
{
  const at = panel('Ranks of two Magneton runs'), P = S.ranks.filter(r => r.run === 'release' && r.arm === 'magneton');
  C.vs = scatter(at(), { title: 'Rank with tau 0.4 against the release', unit: 'rank', log: true, logX: true, diagonal: true, xLabel: 'release', yLabel: 'tau 0.4', height: 300, series: ['window', 'onset'].map(p => ({ name: p, points: P.filter(r => r.protocol === p).map(r => ({ x: r.rank, y: S.ranks.find(q => q.run === 'tau04' && q.arm === 'magneton' && q.protocol === p && q.topo === r.topo && q.scenario === r.scenario).rank, label: `${r.topo} ${r.scenario}` })) })) });
  const at2 = panel('Packed lanes and gaps'), A = K.alarms.filter(a => a[2] === 11), ks = [...new Set(A.map(a => K.keys[a[4]]))];
  C.pack = gantt(at2(), { start_epoch: K.start_epoch, x0: 0, x1: K.sim_s, title: 'Alarms of site 11', now: 61200, bands: bands.slice(2), lanes: [['11-12', 'link 11-12'], ['10-11', 'link 10-11'], ['', 'site']].map(([l, label]) => ({ id: l, label, items: A.filter(a => l ? a[3] === l : !['11-12', '10-11'].includes(a[3])).map(a => ({ t0: a[0], t1: a[1], kind: a[5], label: K.keys[a[4]] })) })), kinds: [{ id: 0, name: 'background', color: '--other' }, { id: 1, name: 'fault-caused', color: '--truth' }] });
  const q = K.pm['11-12'].radio.A;
  C.gap = timeSeries(at2(), { start_epoch: K.start_epoch, title: 'Worst MSE of link 11-12, side A', sub: 'no value in bins without a working link', unit: 'dB', x: K.pm['11-12'].t, dx: 900, series: [{ name: 'MSE', y: q.mse_max.map((v, i) => q.uas[i] >= 900 ? null : v), step: true }], height: 150 });
}
{
  const at = panel('Small charts', true), box = document.createElement('div');
  box.className = 'tiles';
  at().append(box);
  const tile = t => { const d = document.createElement('div'), l = document.createElement('div'), c = document.createElement('div'); l.className = 'xs dim'; l.textContent = t; d.append(l, c); box.append(d); return c; };
  C.sp1 = spark(tile('Alarms per 15 min'), { title: 'Alarms per 15 min', unit: 'alarms', y: K.timeline.all, dx: 900, start_epoch: K.start_epoch });
  C.sp2 = spark(tile('Received level, side A'), { title: 'Lowest received level', unit: 'dBm', y: K.pm['11-12'].radio.A.rsl_min, dx: 900, start_epoch: K.start_epoch, color: '--s3' });
  const done = S.cases.filter(c => c.state === 'done').length;
  C.ring = ring(tile('Cases done'), { value: done, max: S.cases.length, label: `of ${S.cases.length}`, title: 'Cases done' });
  C.ring2 = ring(tile('Share of simulator time'), { value: S.cases.reduce((a, c) => a + c.stages_s.sim, 0) / S.cases.reduce((a, c) => a + Object.values(c.stages_s).reduce((x, y) => x + y, 0), 0), label: 'simulator', title: 'Share of simulator time', color: '--s1' });
  C.ring3 = ring(tile('Format check'), { title: 'Format check', parts: [{ name: 'pass', value: K.validate.n_pass, color: '--ok' }, { name: 'warning', value: K.validate.n_warn, color: '--warn' }, { name: 'fail', value: K.validate.n_fail, color: '--crit' }], label: 'checks' });
  const st = K.stages_s, parts = [['simulator', st.sim], ['Insight writer', st.writer], ['format check', st.validate], ['translator', st.translator], ['other', st.archive + st.magneton + st.magneton_insight + st.magneton_onset + st.magneton_insight_onset]].map(([name, value]) => ({ name, value }));
  C.seg1 = segbar(at(), { title: 'Wall time of case R-1', unit: 's', tall: true, parts, onClick: say('seg') });
  C.seg2 = segbar(at(), { title: 'Format check of case R-1', unit: 'checks', parts: [{ name: 'pass', value: K.validate.n_pass, color: '--ok' }, { name: 'warning', value: K.validate.n_warn, color: '--warn' }, { name: 'fail', value: K.validate.n_fail, color: '--crit' }] });
}
{
  const at = panel('Live append: the 5,000 real values of "Active alarms" arrive one block at a time'), y = [], f = [];
  C.live = timeSeries(at(), { start_epoch: K.start_epoch, x0: 0, x1: K.sim_s, title: 'Active alarms', unit: 'alarms', dx: K.active.dx, bands, series: [{ name: 'all alarms', y }, { name: 'fault-caused', y: f, color: '--truth' }], empty: 'Press "Start live append".' });
  const btn = document.getElementById('live'), stat = document.getElementById('stat'), tm = [], draw = C.live.chart.draw.bind(C.live.chart);
  C.live.chart.draw = () => { const t = performance.now(); draw(); tm.push(performance.now() - t); };
  let id = 0;
  window.startLive = (block = 25, ms = 50) => {
    clearInterval(id); y.length = f.length = tm.length = 0;
    btn.textContent = 'Stop';
    id = setInterval(() => {
      const n = y.length;
      y.push(...K.active.all.slice(n, n + block)); f.push(...K.active.fault.slice(n, n + block));
      C.live.update({ now: y.length * K.active.dx });
      if (n % 500 === 0 || y.length >= 5000) { const q = [...tm].sort((a, b) => a - b); window.LIVE = { points: y.length, draws: q.length, median_ms: q[q.length >> 1], p95_ms: q[Math.floor(q.length * .95)], max_ms: q[q.length - 1] }; stat.textContent = q.length ? `${y.length} points, ${q.length} draws, median ${window.LIVE.median_ms.toFixed(1)} ms, 95 % below ${window.LIVE.p95_ms.toFixed(1)} ms` : ''; }
      if (y.length >= 5000) { clearInterval(id); id = 0; btn.textContent = 'Start live append'; }
    }, ms);
  };
  btn.onclick = () => id ? (clearInterval(id), id = 0, btn.textContent = 'Start live append') : window.startLive();
  const at2 = panel('Empty, loading and broken data');
  C.e1 = timeSeries(at2(), { title: 'No data', unit: 'dBm', empty: 'This case has no PM files. Experiments of version 1 did not save them.', height: 90, series: [] });
  C.e2 = bars(at2(), { title: 'Dimmed while new data loads', busy: true, items: K.by_key.slice(5, 9).map(k => ({ label: k.key, value: k.n })) });
  C.e3 = heatmap(at2(), { title: 'A value function that fails', height: 80, rows: ['a'], cols: ['b'], values: () => { throw Error('row 1 has no values'); } });
  C.e4 = ring(at2(), { title: 'ring without a value', value: null });
}
/* Checks without a picture: states that the real data above does not reach.  Returns the failures, [] when all passed. */
window.runChecks = async () => {
  const out = [], ok = (name, v) => { out.push([name, !!v]); if (!v) console.warn('failed:', name); }, host = document.createElement('div');
  host.style.cssText = 'width:500px;position:absolute;left:0;top:0;visibility:hidden';
  document.body.append(host);
  const on = (fn, o) => { const d = host.appendChild(document.createElement('div')); return { d, c: fn(d, o) }; }, txt = d => d.textContent;
  // every chart of the page: table and back, files
  for (const [k, c] of Object.entries(C)) if (c.chart.ok) {
    const q = c.chart, D = q.data();
    ok(`${k}: table has the rows`, D.n > 0 && D.row(0).length === D.head.length && D.row(D.n - 1).length === D.head.length);
    if (!q.mini) { q.showTable(true); ok(`${k}: table view`, !q.tab.hidden && q.body.hidden && q.tab.querySelectorAll('tbody tr').length === Math.min(100, D.n)); q.showTable(false); ok(`${k}: back to the chart`, q.tab.hidden && !q.body.hidden); }
    ok(`${k}: name for screen readers`, q.body.getAttribute('aria-label'));
  }
  const bad = '<img src=x onerror="window.HACK=1">';
  let t = on(timeSeries, { title: bad, unit: bad, sub: bad, note: bad, series: [{ name: bad, y: [1, 2, 3] }, { name: 'b', y: [3, null, 1] }], bands: [{ x0: 0, x1: 1, kind: 'fault', label: bad }], x0: 0, x1: 2 });
  t.c.chart.point(t.c.chart.X(1), { clientX: 10, clientY: 10 });
  ok('names stay text', !t.d.querySelector('img') && !document.querySelector('.ch-tip img') && txt(t.d).includes('<img') && !window.HACK);
  ok('null breaks the line', /M.*M/.test(t.c.chart.path.get('b').line.getAttribute('d')));
  ok('null in the tooltip is a dash', document.querySelector('.ch-tip').textContent.includes('–'));
  t = on(timeSeries, { series: [{ name: 'a', y: [1, Infinity, NaN, undefined, 5] }, { name: 'a', y: [2, 2, 2, 2, 2] }], x0: Infinity, x1: -5, log: true });
  ok('endless values and ranges are survived, equal names stay apart', t.c.chart.ok && t.c.chart.path.size === 2 && !/NaN|Infinity/.test(t.d.innerHTML));
  t = on(timeSeries, { dx: 60, x0: 0, x1: 86400, series: [{ name: 'a', y: [0, 0, 0] }], bands: [...Array(25)].map((_, i) => ({ x0: i * 900, x1: i * 900 + 3600, kind: 'fault', label: `R-${i}` })) });
  ok('25 faults take three label rows at most', t.c.chart.edge[0] <= 46);
  ok('a constant zero has an axis', t.c.chart.Y.t.length > 1 && !/NaN/.test(t.d.innerHTML));
  const y = [1, 2], n0 = t.c.chart.path.get('a').line.getAttribute('d'); let draws = 0;
  t = on(timeSeries, { dx: 1, series: [{ name: 'a', y }] });
  const dr = t.c.chart.draw.bind(t.c.chart); t.c.chart.draw = () => { draws++; dr(); };
  for (let i = 0; i < 50; i++) { y.push(i); t.c.update(); }
  ok('50 updates wait for one drawing', draws === 0 && n0); t.c.chart.draw(); ok('the drawing has all values', t.c.chart.all[0].n === 52);
  t.c.setCursor(10); ok('setCursor shows a playhead', t.d.querySelector('.ch-pinhead')); t.c.setCursor(null); ok('setCursor(null) clears it', !t.d.querySelector('.ch-pinhead'));
  let a = on(timeSeries, { group: 'g1', dx: 1, series: [{ name: 'a', y: [1, 2, 3] }] }), b = on(timeSeries, { group: 'g1', dx: 1, series: [{ name: 'b', y: [100000, 200000, 300000] }] });
  a.c.chart.draw(); a.c.chart.point(a.c.chart.X(1), { clientX: 5, clientY: 5 });
  ok('charts of a group line up and share the cursor', a.c.chart.L === b.c.chart.L && b.c.chart.fol === 1 && b.d.querySelector('.ch-cross'));
  b.c.destroy(); ok('destroy empties the element', !b.d.firstChild && b.c.chart.grp === null);
  t = on(gantt, { lanes: [{ id: 1, label: 'x', items: [{ t0: 5, t1: -1, kind: 'k' }, { t0: 1, t1: 2, kind: 'k' }, { t0: 1.5, t1: Infinity, kind: 'z' }] }, { id: 2 }], x1: 10 });
  ok('gantt: open ends run to the end, lanes without items are drawn', t.c.chart.lanes[0].items[0].b > 0 && t.c.chart.lanes.length === 2 && !/NaN|Infinity/.test(t.d.innerHTML) && txt(t.c.chart.fig) && t.c.chart.data().row(0)[4] === 'still open');
  t = on(gantt, { lanes: [] }); ok('gantt without lanes says so', t.d.querySelector('.ch-empty').textContent);
  t = on(bars, { items: [{ label: 'a', value: 0 }, { label: 'b', value: 0 }] }); ok('bars of zero', t.c.chart.ok && !/NaN/.test(t.d.innerHTML));
  t = on(bars, { items: [{ label: 'a', value: 1000, value2: 2 }, { label: 'b', value: 10, value2: 1 }], names: ['all', 'fault'] }); t.d.querySelectorAll('.ch-legend button')[1].click();
  ok('bars: the legend shows the second value alone on its own scale', t.c.chart.it[0].v === 2 && +t.c.chart.geo[1].g.querySelector('path').getBBox().width > 50 && t.c.chart.data().row(0)[1] === 1000);
  t = on(bars, { dir: 'v', items: [{ label: 'a', value: -3 }, { label: 'b', value: null }, { label: 'c', value: 4 }] }); ok('columns below zero and without a value', txt(t.d).includes('–') && !/NaN/.test(t.d.innerHTML));
  t = on(heatmap, { rows: ['r'], cols: ['a', 'b', 'c'], values: new Float32Array([1, 2, 3]) }); ok('heatmap from a flat typed array', t.c.chart.hi === 3 && t.c.chart.data().row(0)[3] === 3);
  t = on(heatmap, { rows: ['r', 's'], cols: ['a', 'b'], values: [[1, null], [Infinity, 40]], scale: 'rank' }); ok('rank heatmap: missing and not ranked', t.c.chart.miss === 1 && t.c.chart.worst === 1 && txt(t.d).includes('no data') && txt(t.d).includes('not ranked'));
  t = on(timeSeries, { series: [{ name: 'a', y: [-50, -84, -51] }], dx: 900, y0: -86, y1: -45, height: 140, unit: 'dBm', refs: [{ y: -70, label: 'threshold' }] }); ok('given ends of the axis leave at least three ticks, and a reference line names its value', t.c.chart.Y.t.length >= 3 && txt(t.d).includes('threshold -70 dBm'));
  t = on(scatter, { series: [{ name: 'a', points: [{ x: 1, y: 1 }, { x: 1, y: 1 }, { x: null, y: 2 }] }] }); ok('scatter counts points that cover each other', txt(t.d).includes('×2') && t.c.chart.pts.length === 2);
  t = on(segbar, { parts: [{ name: 'a', value: 1 }, { name: 'b', value: 0 }, { name: 'c', value: 100000 }] }); ok('segbar: zero draws nothing, a tiny part stays visible', t.c.chart.geo.length === 2 && +t.c.chart.geo[0].getBBox().width >= 2.9);
  t = on(ring, { value: 2, max: 1 }); ok('ring above its maximum', t.c.chart.ok && t.c.chart.p[0].v === 1);
  const lone = document.createElement('div'); let l = spark(lone, { y: [1, 2, 3] }); ok('a chart outside the page waits', !l.chart.svg.firstChild); host.append(lone); l.chart.w = 200; l.chart.draw(); ok('and draws later', l.chart.svg.firstChild); l.destroy();
  for (const w of [60, 120, 250]) { host.style.width = w + 'px'; for (const [fn, o] of [[timeSeries, C.raised.chart.o], [gantt, C.stages.chart.o], [bars, C.keys.chart.o], [bars, C.col.chart.o], [heatmap, C.rank.chart.o], [scatter, C.vs.chart.o], [segbar, C.seg1.chart.o], [ring, C.ring.chart.o]]) { const q = on(fn, { ...o, group: null }); ok(`${q.c.chart.kind} at ${w} px`, q.c.chart.ok && !/NaN|Infinity/.test(q.d.innerHTML)); q.c.destroy(); } }
  for (const k of ['raised', 'alarms', 'rank', 'keys', 'ring3']) for (const f of ['png', 'svg', 'csv']) ok(`${k} as ${f}`, (await C[k].toBlob(f)).size > 60);
  host.remove();
  document.getElementById('stat').textContent = `${out.filter(x => x[1]).length} of ${out.length} checks passed`;
  return out.filter(x => !x[1]).map(x => x[0]);
};
document.getElementById('check').onclick = () => window.runChecks();
document.getElementById('theme').onclick = () => { document.documentElement.dataset.theme = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light'; };
window.READY = true;
