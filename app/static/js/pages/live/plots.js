/* The tab Charts: the counters of the trace over simulated time, with one shared cursor.  A click moves the page to that second. */
import { h, emptyState } from '../../ui.js';
import { timeSeries } from '../../charts.js';
import { steps } from './head.js';

/** Rate of a rising counter between two ticks, per simulated second or (by = 'w') per second of real time. */
const rate = (m, k, by = 't') => { const d = steps(m.ticks[k]), w = m.ticks[by]; return d.map((v, i) => i && v !== null && w[i] > w[i - 1] ? v / (w[i] - w[i - 1]) : null) };
/** Alarms raised per minute in columns of `step` seconds, up to the newest second. */
function perMinute(m, step) {
  const n = step / 60, x = [], y = [];
  for (let i = 0; i < m.perMin.length; i += n) { const p = m.perMin.slice(i, i + n); x.push(i * 60); y.push(p.reduce((a, b) => a + b, 0) / p.length) }
  return { x, y };
}
const SET = [
  { title: 'Active alarms', unit: 'alarms', of: m => [{ name: 'active alarms', x: m.ticks.t, y: m.ticks.on, kind: 'area', color: '--s1' }] },
  { title: 'Alarms raised per minute', unit: 'per minute', of: m => { const s = m.simS > 172800 ? 900 : 300, p = perMinute(m, s); return [{ name: `mean of ${s / 60} minutes`, ...p, step: true, kind: 'area', color: '--s1' }] } },
  { title: 'Network state', unit: 'count', of: m => [{ name: 'links out of routing', x: m.ticks.t, y: m.ticks.ld, step: true, color: '--s2' }, { name: 'sites out of reach', x: m.ticks.t, y: m.ticks.un, step: true, color: '--s3' }, { name: 'sites without power', x: m.ticks.t, y: m.ticks.off, step: true, color: '--s5' }] },
  { title: 'Traffic', unit: 'Mbit/s', zero: true, of: m => [{ name: 'offered', x: m.ticks.t, y: m.ticks.offered, color: '--s3' }, { name: 'delivered', x: m.ticks.t, y: m.ticks.delivered, color: '--s1' }] },
  { title: 'Packets', unit: 'per simulated second', high: true, of: m => [{ name: 'sent', x: m.ticks.t, y: rate(m, 'tx'), color: '--s3' }, { name: 'received', x: m.ticks.t, y: rate(m, 'rx'), color: '--s1' }, { name: 'dropped at a link', x: m.ticks.t, y: rate(m, 'drop'), color: '--s2' }] },
  { title: 'TCP connections and queues', unit: 'count', high: true, of: m => [{ name: 'TCP connections open', x: m.ticks.t, y: m.ticks.tcp, color: '--s6' }, { name: 'packets in queues', x: m.ticks.t, y: m.ticks.q, color: '--s2' }] },
  { title: 'Speed of the simulation', unit: 'times real time', zero: true, of: m => [{ name: 'simulated seconds per second', x: m.ticks.t, y: rateOfTime(m), color: '--s6' }] },
];
/** Simulated seconds per second of real time, smoothed over the last two seconds of real time. */
function rateOfTime(m) {
  const { t, w } = m.ticks;
  let j = 0;
  return t.map((x, i) => { while (w[i] - w[j + 1] > 2) j++; return i && w[i] > w[j] ? (x - t[j]) / (w[i] - w[j]) : null });
}

export function plots({ onSeek }) {
  const el = h('div.plots'), all = [];
  let sig = '', last = 0, seen = '';
  const clear = () => { for (const c of all.splice(0)) c.chart.destroy(); el.replaceChildren() };
  return {
    el,
    /** bands = timeBands(...) of the case; t = shown second.  The curves get new values twice a second at most; true = they
        are behind, draw again soon. */
    draw(m, t, bands, ts) {
      const k = m.init ? [m.init.src, m.high, m.simS, m.init.start_epoch].join() : 'none';
      if (k !== sig) {
        sig = k; last = 0; seen = '';
        clear();
        if (!m.init || m.init.src !== undefined) { el.append(emptyState({ icon: 'wave', title: m.init ? 'This case has no live trace' : 'No data yet', text: m.init ? 'The curves come from the ticks of the live trace. The page Analyse has the alarms over time and the 15-minute radio measurements of this case.' : 'The curves grow while the case is simulated.' })); return false }
        for (const c of SET.filter(x => !x.high || m.high)) {
          const box = h('div');
          el.append(box);
          all.push({ ...c, chart: timeSeries(box, { title: c.title, unit: c.unit, series: c.of(m), zero: c.zero, height: 150, group: 'live', x0: 0, x1: m.simS, start_epoch: m.init.start_epoch, bands, bandLabels: false, onClick: onSeek, endLabels: false, file: c.title.toLowerCase().replace(/\W+/g, '_') }) });
        }
      }
      for (const c of all) c.chart.setCursor(t);
      const now = m.ticks.t.length + '|' + m.records;
      if (now === seen) return false;
      if (ts - last < 500) return true;
      last = ts; seen = now;
      for (const c of all) c.chart.update({ series: c.of(m), bands });
      return false;
    },
    redraw() { seen = '' },
    destroy: clear,
  };
}
