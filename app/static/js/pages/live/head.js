/* The instrument strip: the simulated clock in large figures, speed, progress, remaining time and the counters.
   The elements are made once; a frame only changes texts, so the strip costs nothing while thousands of records arrive. */
import { fmt, DASH } from '../../core.js';
import { h, fill, kpi } from '../../ui.js';
import { spark } from '../../charts.js';
import { after } from './model.js';
import { clock } from './words.js';

const put = (n, s) => { s = String(s); if (n.textContent !== s) n.textContent = s };
/** Growth from tick to tick of a counter that only rises. */
export const steps = a => a.map((v, i) => i && v !== null && a[i - 1] !== null ? v - a[i - 1] : i ? null : 0);

/** Each counter: value and second line at the shown second, and the column of the ticks behind its small curve.
    tick: the value is the one of the last tick, so the tile shows the time of that tick when it is an earlier second. */
const names = (set, say, one) => { const a = [...set]; return a.length ? (a.length > 2 ? `${say[one](a[0])} and ${a.length - 1} more` : a.map(x => say[one](x)).join(', ')) : '' };
const TILES = [
  { k: 'on', label: 'Active alarms', color: '--s1', v: s => s.st.on, sub: s => `${fmt.int(s.m.raised(s.t - 3600, s.t))} in the last hour`, tip: 'Alarms that are raised and not cleared. Below: how many were raised in the last simulated hour.', y: m => m.ticks.on },
  { k: 'ev', label: 'Alarms so far', color: '--s1', v: s => s.st.ev, sub: s => `${fmt.num(s.m.raised(s.t - 900, s.t) / 15, 1)} per minute`, tip: 'All alarms and events since the start of the simulation. Below: the rate of the last 15 minutes. The curve shows the alarms per tick.', y: m => steps(m.ticks.ev), curve: 'alarms raised per tick' },
  { k: 'ld', label: 'Links out of routing', tip: s => `The routing adjacency of these links is lost. ${s.legacy ? 'A dead link leaves routing at once and returns after 10 clean seconds.' : 'After a radio failure it goes after its dead interval (median 42 s, up to 3 min) and returns after a hold (median 2 min, up to 15 min).'} So a radio can be dead while its link still counts as in routing, and a link can be out of routing while its radio is up (R-19, R-26).`, color: '--s2', v: s => s.st.down.size, sub: s => names(s.st.down, s.say, 'link') || `all ${fmt.int(s.m.init.links)} in routing`, y: m => m.ticks.ld },
  { k: 'un', label: 'Sites out of reach', tip: 'Sites that the management system cannot get to along the management tree.', color: '--s3', v: s => s.st.dark.size, sub: s => names(s.st.dark, s.say, 'site') || `all ${fmt.int(s.m.init.nes)} in reach`, y: m => m.ticks.un },
  { k: 'off', label: 'Without power', tip: 'Sites that have no power.', color: '--s5', v: s => s.st.off.size, sub: s => names(s.st.off, s.say, 'site') || 'none', y: m => m.ticks.off },
  { k: 'delivered', label: 'Delivered', tick: true, tip: s => `Mean from the tick before to this tick, over all flows and VPNs.${s.m.high ? ' At high fidelity it is counted from the packets that arrived, so one tick can be above or below the offered rate. Mbit/s are multiplied back by the packet rate divider.' : ''}`, unit: 'Mbit/s', color: '--s1', v: s => s.m.val('delivered', s.st.tick), sub: s => { const o = s.m.val('offered', s.st.tick); return o === null ? '' : `of ${fmt.num(o, 1)} offered` }, y: m => m.ticks.delivered, f: v => fmt.num(v, 1) },
  { k: 'rc', label: 'Route changes', tick: true, tip: 'How often the routes of the network were computed again.', color: '--s3', v: s => s.m.val('rc', s.st.tick), sub: s => { const j = after(s.m.ticks.t, s.t - 3600) - 1; return s.st.tick === null ? '' : `${fmt.int(s.m.val('rc', s.st.tick) - (j < 0 ? 0 : s.m.val('rc', j)))} in the last hour` }, y: m => steps(m.ticks.rc), curve: 'route changes per tick' },
  { k: 'ns', label: 'ns-3 events', tick: true, tip: 'Events that the ns-3 scheduler has executed. At low fidelity that is one engine step per simulated second.', color: '--s6', v: s => s.m.val('ns', s.st.tick), sub: s => { const i = s.st.tick, n = i === null || i < 1 ? null : (s.m.val('ns', i) - s.m.val('ns', i - 1)) / (s.m.val('t', i) - s.m.val('t', i - 1)); return n === null ? '' : `${fmt.num(n, 1)} per simulated s` }, y: m => steps(m.ticks.ns), curve: 'ns-3 events per tick' },
  { k: 'tx', label: 'Packets sent', tick: true, color: '--s6', high: true, tip: s => `Packets that the applications handed to ns-3 since the start.${s.scale ? ` One packet stands for ${fmt.int(s.scale)}: packet rates and port speeds are divided by the packet rate divider, and Mbit/s are multiplied back.` : ''}`, v: s => s.m.val('tx', s.st.tick), sub: s => `${fmt.int(s.m.val('rx', s.st.tick))} received${s.scale ? `; 1 stands for ${fmt.int(s.scale)}` : ''}`, y: m => steps(m.ticks.tx), curve: 'packets sent per tick' },
  { k: 'drop', label: 'Packets dropped', tick: true, tip: 'Packets thrown away at the receiving end of a link: bit errors of the radio, a dead link that routing still uses, and the drops of R-9, R-10 and R-11. Every hop counts, also for the answers and repetitions of TCP, so this can be more than sent minus received. Packets that a full queue rejects are not in it. Below: packets that an application had and could not send (connection down, full send buffer, no path).', color: '--s6', high: true, v: s => s.m.val('drop', s.st.tick), sub: s => `${fmt.int(s.m.val('shed', s.st.tick))} never sent`, y: m => steps(m.ticks.drop), curve: 'packets dropped per tick' },
  { k: 'tcp', label: 'TCP connections', tick: true, color: '--s6', high: true, v: s => s.m.val('tcp', s.st.tick), sub: s => `${fmt.int(s.m.val('q', s.st.tick))} in queues`, tip: 'TCP connections that are open. Below: packets that wait in the queues of the links.', y: m => m.ticks.tcp },
];

export function head() {
  const lamp = h('i.lamp'), word = h('span.word'), big = h('div.clock', DASH), utc = h('div.small.mut.num'), bar = h('i'), track = h('div.track', { role: 'progressbar', 'aria-label': 'simulated share of the case', 'aria-valuemin': 0, 'aria-valuemax': 100 }, bar, h('b'));
  const done = h('span.num'), left = h('span.num'), speed = h('span.num.big'), used = h('span.dim.xs'), grid = h('div.tiles');
  const el = h('section.hero', { 'aria-label': 'state of the simulation' },
    h('div.time', h('div.row.state', lamp, word), big, utc),
    h('div.pace', h('div', h('div.l', 'Speed'), speed, used), h('div', h('div.row', done, h('span.sp'), left), track)), grid);
  let tiles = [], sig = '', drawn = 0, curves = -1;

  /** The counters that the trace of this case has; without a trace the facts that the log and the case list know. */
  const build = (m, facts) => {
    for (const t of tiles) if (t.chart) t.chart.destroy();
    tiles = m.init && m.init.src === undefined ? TILES.filter(t => !t.high || m.high).map(t => {
      const e = kpi({ label: h('span.ell', t.label), value: DASH, unit: t.unit, sub: '' }), box = h('div.sp-box'), when = h('span.when.num');
      e.querySelector('.l').append(when);
      e.append(box);
      return { ...t, el: e, when, val: e.querySelector('.v').firstChild, subEl: e.querySelector('.s'), box };
    }) : [];
    grid.classList.toggle('high', m.high);
    fill(grid, tiles.length ? tiles.map(t => t.el) : facts.map(kpi));
    /* the curves need a place on the page before they are made */
    for (const t of tiles) t.chart = spark(t.box, { y: [], x: [], color: t.color, height: 20, area: true, title: t.curve || t.label, unit: t.unit, x0: 0, start_epoch: m.init.start_epoch, empty: ' ', tools: false });
  };

  return {
    el,
    /** s = {m: model, t, st: model.at(t), say, lamp, word, facts, rate, used, left, legacy: routing of the earlier model,
        scale: packet rate divider or null}; ts = time of the frame.  The curves are
        drawn twice a second at most; true = they are behind, draw again soon. */
    draw(s, ts) {
      const { m, t } = s, k = [m.init && m.init.src, m.high, m.simS, m.init && m.init.seed, s.facts.map(f => f.label + f.value).join('|')].join();
      if (k !== sig) { sig = k; build(m, s.facts); drawn = 0; curves = -1 }
      lamp.className = 'lamp ' + s.lamp;
      put(word, s.word);
      put(big, m.init ? clock(t) : DASH);
      put(utc, m.init && m.init.start_epoch !== null ? fmt.utc(m.init.start_epoch + t) + ' UTC' : 'simulated time');
      const share = m.simS ? m.now / m.simS : 0, at = m.simS ? t / m.simS : 0;
      bar.style.width = 100 * share + '%';
      track.lastChild.style.left = 100 * at + '%';
      track.setAttribute('aria-valuenow', Math.round(100 * share));
      put(done, m.simS ? `${fmt.pct(share)} simulated` : '');
      put(left, s.left || '');
      put(speed, s.rate ? `${fmt.int(s.rate)} ×` : DASH);
      put(used, s.used || '');
      if (!tiles.length || !s.st) return false;
      const tick = m.val('t', s.st.tick), old = tick !== null && tick < t ? clock(tick).replace(/:00$/, '') : '';
      for (const x of tiles) {
        const v = x.v(s), txt = v === null || v === undefined ? DASH : (x.f || fmt.int)(v);
        if (x.val.data !== txt) x.val.data = txt;
        put(x.subEl, x.sub(s));
        const say = typeof x.tip === 'function' ? x.tip(s) : x.tip || '', tipText = `${say}${x.tick && old ? ` Value of the tick at ${clock(tick)}, the last one before the shown second.` : ''}`;
        if (x.el.title !== tipText) x.el.title = tipText;
        x.subEl.title = x.subEl.textContent;
        if (x.tick) put(x.when, old);
        x.el.classList.toggle('hot', ['ld', 'un', 'off'].includes(x.k) && v > 0);
      }
      const n = (s.st.tick ?? -1) + 1;
      if (n === curves) return false;
      if (ts - drawn < 450) return true;
      drawn = ts; curves = n;
      const x = m.ticks.t.slice(0, n);
      for (const c of tiles) c.chart.update({ x, y: c.y(m).slice(0, n), x1: x[n - 1] || 1 });
      return false;
    },
    destroy() { for (const t of tiles) if (t.chart) t.chart.destroy() },
  };
}
