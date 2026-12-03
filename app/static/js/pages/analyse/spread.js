/* Tab "Spread": how far and how fast the fault-caused alarms travel.  One point per site: time of its first fault-caused alarm
   after the start of the fault against its distance in hops from the nearest true root. */
import { fmt } from '../../core.js';
import { h, fill, emptyState, kv, table } from '../../ui.js';
import { scatter } from '../../charts.js';
import { clockSpan, dur, median, plural, whyEmpty } from './words.js';

const after = t => t < 1 ? 'at once' : dur(t);

export function spreadTab(s) {
  const el = h('div.stack.lg'), head = h('div'), box = h('div'), sum = h('div');
  let chart = null, shown = false;
  el.append(head, box, sum);
  const clean = () => { if (chart) chart.destroy(); chart = null };
  const none = (title, text) => { clean(); fill(head); fill(sum); fill(box, emptyState({ icon: 'target', title, text })) };

  function draw() {
    if (!shown || !s.data) return;
    const d = s.data, a = d.alarms;
    if (!a) return none('No alarms', d.have.events_error || whyEmpty(s.caseState()));
    if (!d.case.faults) return none('No fault, no spread', 'This is the no-fault case (BASE).');
    if (a.fault_caused === null) return none('The fault-caused alarms are unknown', 'They are the rows that the no-fault case (BASE) with the same seed does not have. Run the BASE case of this network.');
    if (!a.fault_caused) return none('The fault caused no alarm', 'Look at the tab Radio: this scenario shows in the traffic and radio series only, or stays below every alarm limit.');
    if (!d.label.scoreable) return none('No root cause to measure from', 'This scenario has no single root.');
    const hit = a.by_node.filter(n => n.fault), pts = hit.map(n => ({ id: n.id, hop: s.hops(n.id), t: n.first_fault_t - s.origin(n.id, n.first_fault_t).t0, n: n.fault })).filter(p => p.hop !== null);
    text(pts);
    plot(pts);
    byDistance(pts);
    /* two different times: when the equipment raised the alarm, and when it reached the management system, which Magneton reads */
    const raised = hit.filter(n => n.first_fault_t >= d.times.onset[0] && n.first_fault_t < d.times.onset[1]), file = d.have.deviation ? s.input('onset') : { error: 'Magneton has no input yet' };
    const read = file && file.all ? `${hit.filter(n => file.all.nodes.has(n.id)).length} of ${plural(hit.length, 'site')} with fault-caused alarms. The file holds ${plural(file.n, 'alarm')} of ${plural(file.all.nodes.size, 'site')}, background included, by the time they reached the management system.`
      : file ? file.error : 'reading the file';
    sum.append(kv([
      ['Raised in the onset slice', `at ${raised.length} of ${plural(hit.length, 'site')} (${clockSpan(...d.times.onset)})`], ["In Magneton's input, Onset", read],
      ['Delay', 'the network management polls and synchronises the sites one after the other, so an alarm can arrive minutes after its cause']]));
  }

  function text(pts) {
    const d = s.data, t = pts.map(p => p.t), last = Math.max(...t), mid = median(t), span = d.times.fault[1] - d.times.fault[0];
    const late = pts.filter(p => p.t > span).length, early = pts.filter(p => p.t < 0).length;
    fill(head, d.truth.length > 1 && h('p.small.mut', 'Several faults: the delay of a site counts from the start of the nearest fault that had begun.'),
      h('p', `${plural(pts.length, 'site')} raised alarms because of the fault. Half of them did so ${mid < 1 ? 'at once' : 'within ' + dur(mid)}, the last one ${last < 1 ? 'too' : 'after ' + dur(last)}. `
        + `The farthest is ${plural(Math.max(...pts.map(p => p.hop)), 'hop')} from the true root cause.`),
      late > 0 && h('p.small.mut', `${plural(late, 'site')} raised the first one after the fault had ended (return of the link, buffered alarms).`),
      early > 0 && h('p.small.mut', `${plural(early, 'site')} differ from the no-fault case before the fault began.`));
  }

  function plot(pts) {
    const d = s.data, roots = new Set(d.label.root_nodes), last = Math.max(...pts.map(p => p.t)), wide = last > 180, k = wide ? 60 : 1;
    const span = d.times.fault[1] - d.times.fault[0], onset = d.times.onset[1] - d.times.fault[0], log = last > 3600 && last > 40 * Math.max(1, median(pts.map(p => p.t)));
    const pt = p => ({ id: p.id, x: Math.max(0, p.t) / k, y: p.hop, label: s.nodeName(p.id), tip: plural(p.n, 'fault-caused alarm'), r: s.sel && s.sel.node === p.id ? 8 : undefined });
    const opt = {
      title: 'Hops against delay', sub: 'every point is a site; a click selects it on the map', height: 300, file: 'spread_' + d.case.topo, onClick: p => s.select({ node: p.id }, 'spread'),
      xLabel: 'first fault-caused alarm after the start of the fault', yLabel: 'hops from the true root cause',
      fmtX: v => v && v * k < 60 ? fmt.num(v * k, 0) + ' s' : v * k < 3600 ? fmt.num(v * k / 60, 1) + ' min' : fmt.num(v * k / 3600, 1) + ' h', logX: log, zeroX: true, zero: true, y1: Math.max(...pts.map(p => p.hop)) + 1, x1: log ? undefined : 1.4 * Math.max(last, onset) / k,
      series: [{ name: 'true root cause', color: '--truth', shape: 'diamond', points: pts.filter(p => roots.has(p.id)).map(pt) },
        { name: 'other site', color: '--mark', shape: 'circle', points: pts.filter(p => !roots.has(p.id)).map(pt) }].filter(q => q.points.length),
      refs: d.truth.length > 1 ? [] : [{ x: onset / k, label: 'end of the onset slice' }, last > .8 * span && { x: span / k, label: 'end of the fault', color: '--truth' }].filter(Boolean),
    };
    if (chart) chart.update(opt); else { fill(box); chart = scatter(box, opt) }
  }

  function byDistance(pts) {
    const all = Object.values(s.data.hops), rows = [...new Set(pts.map(p => p.hop))].sort((a, b) => a - b).map(hop => {
      const q = pts.filter(p => p.hop === hop), t = q.map(p => p.t);
      return { hop, n: q.length, of: all.filter(v => v === hop).length, alarms: q.reduce((z, p) => z + p.n, 0), first: Math.min(...t), med: median(t), last: Math.max(...t) };
    });
    fill(sum, h('h3', 'By distance'), table({
      caption: 'spread by hops', rows, key: r => r.hop, columns: [{ key: 'hop', label: 'Hops', num: true }, { key: 'n', label: 'Sites with alarms', num: true, fmt: (v, r) => `${v} of ${r.of}` },
        { key: 'alarms', label: 'Alarms', num: true, fmt: fmt.int }, { key: 'first', label: 'First', num: true, fmt: after }, { key: 'med', label: 'Median', num: true, fmt: after }, { key: 'last', label: 'Last', num: true, fmt: after }],
    }));
  }
  s.on('case', () => { clean(); draw() });
  s.on('sel', draw);
  s.on('alarms', draw);
  return { el, show() { shown = true; draw() }, hide() { shown = false }, destroy: clean };
}
