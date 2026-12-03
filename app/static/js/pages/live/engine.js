/* The tab ns-3: what the simulator is made of for this case, what it does in every simulated second, the receive level and
   modulation of the faulted links, its ticks in plain words, the files and the command of the run, and its own output (with
   the NS_LOG lines when the ns-3 log is on). */
import { api, fmt, DASH, state } from '../../core.js';
import { h, fill, kv, note, help, btn, fileLink, fold, emptyState, toast } from '../../ui.js';
import { timeSeries } from '../../charts.js';
import { logConsole } from '../../parts/console.js';
import { after } from './model.js';
import { lineGate } from './lines.js';
import { showAt } from './nslog.js';
import { plural, clock } from './words.js';

const short = s => String(s || '').replace(/^ns3::/, '');
/** What one can open about a run, in the order of their use. */
const FILES = [['sim.log', 'output of the simulator'], ['sim.log.gz', 'the same with the ns-3 log'], ['live.jsonl.gz', 'live trace'], ['sim_build.json', 'program that ran, its command, exit code'], ['provenance.json', 'command, inputs and checksums'], ['manifest.json', 'what the simulator did, all counters'], ['truth.json', 'true root causes and background'], ['events.csv.gz', 'all alarms']];

/** Routing and LOST CONTACT as in the earlier model: --legacy=1, or their realism step switched off. */
export const without = (m, cfg, step) => !!(m.init && m.init.legacy) || String(cfg.realism_skip || '').split(',').includes(step);
/** The folder of the ns-3 libraries, without which the program does not start. */
const libs = prog => `LD_LIBRARY_PATH=${prog.replace(/bin\/[^/]+$/, prog.endsWith('-debug') ? 'ns3-debug' : 'ns3')}/build/lib`;
/** One word of a shell command. */
const quoted = x => /^[\w@%+=:,./-]+$/.test(x) ? x : `'${x.replace(/'/g, "'\\''")}'`;

/** Site that receives direction c of a watched link. */
export const receiver = c => +c.link.split('-')[c.d ? 0 : 1];
/** Values of direction c of a watched link at its tick i.  A receiver without power has none (older traces carry the calculated
    ones), and without a frame the profile means nothing: the simulator keeps the last one. */
export function radioAt(m, c, i) {
  if (i < 0) return {};
  const s = m.since('pw', receiver(c), c.t[i]);
  /* a dead radio unit gives no level and 0 dB; a site without power gives neither value */
  if (s && !s.on || c.rsl[i] === null && c.mse[i] === null) return { off: true, rsl: null, mse: null, prof: null, br: null, tp: null };
  const frame = c.mse[i] !== 0 && c.br[i] !== 0;
  return { rsl: c.rsl[i], mse: c.mse[i], prof: frame ? c.prof[i] : null, br: c.br[i], tp: c.tp[i], frame };
}

/** The steps of Engine::Step in mw-unified.cc with the amounts of this case. */
function stepsOf(m, cfg) {
  const n = m.init, x = n.ns3 || {}, f = fmt.int;
  return [
    ['Faults and background', `${m.faults.length ? plural(m.faults.length, 'fault') : 'No fault'} and the background events (fades, nuisance alarms, missing measurements) change the conditions of sites and links.`],
    ['Power', `The power state of ${plural(n.nes, 'site')}.`],
    ['Radio', `${f(n.carriers * 2)} carrier directions get a receive level, a modulation error (MSE), a modulation profile and errored seconds.`],
    ['Links', `${plural(n.links, 'link')} get their capacity and packet errors. ${without(m, cfg, '6.1') ? 'Routing drops a dead link at once and takes it back after 10 clean seconds.' : 'After a radio failure routing keeps the link for its dead interval (median 42 s, the traffic over it is lost) and takes it back after a hold (median 2 min, up to 15 min). A port or cable fault drops it at once.'}`],
    ['Reach', `A site that the management system cannot get to along the management tree raises LOST CONTACT ${without(m, cfg, '1.1') ? 'at the next poll.' : 'after a detection delay of some minutes, and clears it in a cycle of about 20 minutes.'}`],
    ['Site alarms', 'Synchronisation, temperature, voltage, ports and scheduled operations.'],
    m.high ? ['Traffic', `${f(n.flows)} flows, ${f(x.tcp_flows)} of them over TCP, send packets through ${f(x.nodes)} ns-3 nodes and ${f(x.devices)} devices. Queues and losses come from the packets.`]
      : ['Traffic', `${f(n.flows)} flows (${f(n.vpns)} VPNs) are routed and share the capacities fairly. They are computed as fluid, without packets.`],
    ['Counters', `Every 900 simulated seconds the measurements (PM) are written: ${f(n.bins)} intervals in this case.`],
  ];
}

export function engine({ name, onSelect }) {
  const facts = h('div'), count = h('div'), what = h('div'), files = h('div.stack.tight'), ticks = h('div.ticks', { tabindex: 0, role: 'log', 'aria-label': 'ticks of the engine in words, newest first', 'aria-live': 'off' }), radio = h('div.stack'), con = logConsole({ height: '240px', sources: ['sim'], title: 'output of the simulator', name: name + '_ns3' }), out = lineGate(con);
  const logNote = h('span.dim.small'), logAt = h('span'), logNow = h('p.small.lognow', { hidden: true }), tab = h('tbody'), plot1 = h('div'), plot2 = h('div'), pick = h('select', { 'aria-label': 'faulted link', onchange: () => { link = pick.value; sigR = ''; onSelect({ link }) } });
  const when = h('th', { scope: 'col', title: 'the values belong to this tick' }), head = h('thead', h('tr', when, ['Level', 'MSE', 'Profile', 'Capacity left'].map(x => h('th.n', { scope: 'col' }, x))));
  const el = h('div.engine', h('div.col', h('h3', 'This run'), facts, count, files), h('div.col', h('div.row', h('h3', 'Links of the fault'), pick, help('Radio links of the faults at every tick, in both directions. The weakest carrier counts; the capacity is what is left of the whole link.')), radio),
    h('div.col', h('h3', 'In every simulated second'), what, h('h3', 'Ticks in words'), ticks), h('div.wide.stack', h('div.row', h('h3', 'Output of the simulator'), logNote, logAt), logNow, con.el));
  let sig = '', sigR = '', sigT = '', sigF = '', link = null, charts = [], last = 0, shown = 0, live = false;
  const drop = () => { for (const c of charts) c.destroy(); charts = [] };

  /** What of the ns-3 log is kept (DESIGN.md 5, sim_wrap.py); null = automatic.  ran = the period that the program worked out. */
  function period(row, log, ran) {
    if (log.from_s === undefined && log.to_s === undefined) return '';
    const l = [...String(row.faults || '').matchAll(/@(\d+(?:\.\d+)?)/g)].map(x => +x[1]), t0 = l.length ? Math.min(...l) : null, at = t => clock(t).replace(/:00$/, '');
    const [a, b] = ran || [log.from_s ?? (t0 === null ? null : Math.max(0, t0 - 60)), log.to_s ?? (t0 === null ? null : t0 + 300)];
    return `Period: ${a === null ? '60 s before the first fault of the experiment' : at(a)} to ${b === null ? '300 s after its start' : at(b)}${(log.from_s ?? null) === null && (log.to_s ?? null) === null ? ' (automatic, around the start of the fault)' : ''}.`;
  }
  function drawFacts(m, cfg, row) {
    const n = m.init, b = (state.meta || {}).build || {}, x = (n && n.ns3) || {}, log = cfg.ns3_log || {}, ok = n && n.src === undefined;
    fill(facts, !ok && note('info', n ? 'This case has no live trace, so the engine facts are not recorded. The rest comes from sim.log.' : 'The facts come with the first record of the simulator.'),
      kv(ok ? [['ns-3', `${x.version || b.ns3}, ${log.on ? 'debug build with log' : (b.profile || 'release') + ' build'}`], ['Simulator', b.simulator], ['Engine', short(x.impl)], ['Event scheduler', short(x.scheduler)], ['Traffic', m.high ? 'high fidelity: packets' : 'low fidelity: fluid flows'],
        ['ns-3 nodes', x.nodes ? fmt.int(x.nodes) : '0 (packets exist at high fidelity)'], ['Network devices', fmt.int(x.devices)], ['Applications', fmt.int(x.apps)], m.high && ['TCP flows', fmt.int(x.tcp_flows)], m.high && ['Packet rate divider', +row.rate_scale ? `${fmt.int(+row.rate_scale)} (one packet stands for ${fmt.int(+row.rate_scale)})` : null], ['Network', `${plural(n.nes, 'site')}, ${plural(n.links, 'link')}, ${plural(n.carriers, 'carrier')}`],
        ['Flows', `${fmt.int(n.flows)}, VPNs ${fmt.int(n.vpns)}`], ['Model', n.legacy ? 'earlier model' : 'realism'], ['Seed', String(n.seed)], ['Simulated time', fmt.dur(n.sim_s)]]
        : [['Simulator', b.simulator], ['ns-3', b.ns3 && `${b.ns3}, ${log.on ? 'debug build with log' : (b.profile || 'release') + ' build'}`], n && ['Simulated time', fmt.dur(n.sim_s)], n && ['Network', `${fmt.int(n.nes)} sites, ${fmt.int(n.links)} links`], n && ['Seed', String(n.seed)]]));
    fill(what, ok ? [h('p.small', m.high ? 'ns-3 runs the packets, queues, routing tables and TCP connections. Once per simulated second it also calls the engine step:' : 'At low fidelity ns-3 is the clock: one event per simulated second calls the engine step:'),
      h('ol.steps-list', stepsOf(m, cfg).map(([a, t]) => h('li', h('b', a), ' ', t)))] : h('p.dim.small', 'The steps of a simulated second appear with the live trace.'));
  }

  /** The counters of the scheduler and of the packets at the shown second. */
  function drawCount(m, i) {
    const v = (k, j = i) => m.val(k, j), j = i > 0 ? i - 1 : null, per = k => j === null || !(v(k) > v(k, j)) ? null : (v('ns') - v('ns', j)) / (v(k) - v(k, j));
    fill(count, i === null || v('ns') === null ? null : [h('h3', `At tick ${clock(v('t'))}`), kv([['Events executed', fmt.int(v('ns'))], ['per simulated second', fmt.num(per('t'), 1)], ['per second of real time', fmt.int(per('w'))], ['Route computations', fmt.int(v('rc'))],
      ...(m.high ? [['Packets sent', fmt.int(v('tx'))], ['Packets received', fmt.int(v('rx'))], ['Dropped at a link', fmt.int(v('drop'))], ['Never sent', fmt.int(v('shed'))], ['In queues', fmt.int(v('q'))], ['TCP connections open', fmt.int(v('tcp'))]] : [])])]);
  }

  /** The line above the output: what the ns-3 log has, and for a finished run the way to the lines of the shown second. */
  function drawNote(log, row, got, ran) {
    const zip = got.has('sim.log.gz'), file = zip ? 'sim.log.gz' : 'sim.log';
    logNow.hidden = !live || !logNow.textContent;
    logNote.textContent = log.on ? [`The ns-3 log is on for ${log.components}.`, period(row, log, ran), zip ? `Its lines are in ${file}; below are the simulator's own.` : 'Its lines stand between the lines of the simulator.'].filter(Boolean).join(' ') : 'The ns-3 log is off for this experiment. A new run can switch it on (debug build); then the messages of single ns-3 components appear here.';
    fill(logAt, log.on && !live && got.has(file) && btn('ns-3 lines at the shown second', () => showAt('exp:' + name, `cases/${row.case_id}/${file}`, Math.floor(shown)), { cls: 'sm', icon: 'search', title: 'opens the kept ns-3 log at the second of the map and the slider' }));
  }

  /** Files of the case folder that exist, and the exact command; read again when the stage changes. */
  async function drawFiles(log, row) {
    const dir = 'cases/' + row.case_id, root = 'exp:' + name, mine = sigF;
    const l = row.state === 'waiting' ? [] : await api.get('ls', { root, path: dir }).catch(() => []), got = new Map(l.map(x => [x.name, x]));
    /* sim_build.json has the command that ran with every option; provenance.json of older cases has the one of the runner */
    const json = async f => got.has(f) ? (await api.get('view', { root, path: `${dir}/${f}` }).catch(() => ({}))).data || {} : {}, b = await json('sim_build.json'), cmd = b.cmd || (await json('provenance.json')).sim_cmd;
    if (mine !== sigF) return;
    drawNote(log, row, got, b.ns_log_period);
    const words = cmd && [b.cmd && libs(cmd[0]), b.cmd && b.ns_log && 'NS_LOG=' + quoted(b.ns_log), ...cmd.map(quoted)].filter(Boolean);
    fill(files, h('h3', 'Files of this run'), FILES.some(([f]) => got.has(f)) ? FILES.filter(([f]) => got.has(f)).map(([f, t]) => h('div.row', fileLink({ root, path: `${dir}/${f}`, size: got.get(f).size }), h('span.dim.xs', t))) : h('p.dim.small', 'The folder of the case is empty until the run starts.'),
      cmd && fold('Command of the simulator', h('div.stack.tight', h('pre.cmd', words.join(' \\\n  ')), btn('Copy', async () => { await navigator.clipboard.writeText(words.join(' ')); toast('The command is in the clipboard.', 'ok') }, { cls: 'sm', icon: 'copy' }))));
  }

  /* ---------- receive level and modulation */
  function drawRadio(m, say, t, bands, ts) {
    const links = [...new Set([...m.rf.values()].map(c => c.link))];
    if (!links.length) {
      const k = 'none' + (m.init ? m.faults.length : '');
      if (k === sigR) return;
      sigR = k; link = null; pick.hidden = true;
      drop();
      fill(radio, emptyState({ icon: 'wave', title: 'No radio values', text: !m.init || m.init.src ? 'They come with the live trace.' : m.faults.length ? 'The faults of this case touch no radio link.' : 'This case has no fault. The trace follows the radio links of the faults.' }));
      return;
    }
    if (!links.includes(link)) link = links[0];
    const dirs = [0, 1].map(d => m.rf.get(link + '|' + d)).filter(Boolean), g = say.links.get(link), k = [links.join(), link, !!g, m.simS].join('|'), [a, b] = g ? [say.site(g.a), say.site(g.b)] : link.split('-').map(x => 'site ' + x), nm = d => d ? `${b} to ${a}` : `${a} to ${b}`;
    const series = key => dirs.map(c => ({ name: nm(c.d), x: c.t, y: c.t.map((_, i) => radioAt(m, c, i)[key] ?? null), step: key === 'prof', color: c.d ? '--s2' : '--s1' }));
    if (k !== sigR) {
      sigR = k; last = ts; pick.hidden = false;
      drop();
      fill(pick, links.map(l => h('option', { value: l }, `${l}, ${say.link(l)}`)));
      pick.value = link;
      fill(radio, h('div.tw', h('table.t', head, tab)), plot1, plot2);
      const o = { height: 118, group: 'live', x0: 0, x1: m.simS, start_epoch: m.init.start_epoch, bands, bandLabels: false, endLabels: false, last: false };
      charts = [timeSeries(plot1, { ...o, title: 'Receive level', unit: 'dBm', series: series('rsl'), refs: g && g.rx_th_dbm !== null && g.rx_th_dbm !== undefined ? [{ y: g.rx_th_dbm, label: 'threshold', color: '--crit' }] : [] }), timeSeries(plot2, { ...o, title: 'Modulation profile', unit: '0 = most robust', series: series('prof'), legend: false })];
    } else if (ts - last > 500) { last = ts; charts[0].update({ series: series('rsl'), bands }); charts[1].update({ series: series('prof'), bands }) }
    const tick = after(dirs[0].t, t) - 1;          // the table and the curves show the same tick
    for (const c of charts) c.setCursor(tick < 0 ? null : dirs[0].t[tick]);
    when.textContent = tick < 0 ? 'Direction' : `At tick ${clock(dirs[0].t[tick])}`;
    const show = (x, unit, d = 1) => x === null || x === undefined ? DASH : `${fmt.num(x, d)}${unit}`;
    fill(tab, dirs.map(c => { const n = radioAt(m, c, after(c.t, t) - 1); return h('tr', h('td', nm(c.d)), n.off ? h('td.off', { colspan: 4 }, 'site without power') : [h('td.n', show(n.rsl, ' dBm')), h('td.n', { title: n.frame === false ? 'no frame' : null }, show(n.mse, ' dB')), h('td.n', { title: n.frame === false ? 'no frame' : null }, show(n.prof, '', 0)), h('td.n', show(n.br, ' Mbit/s', 0))]) }));
  }

  return {
    el,
    /** lines of the simulator's own output */
    log(lines, cid, tm) {
      const w = lines.findLast(l => l.startsWith('[sim_wrap] '));
      if (w) { logNow.textContent = w.slice(11); logNow.title = 'newest message of the program that starts the simulator and keeps the ns-3 log'; logNow.hidden = !live }
      out.push('sim', lines, cid, tm);
    },
    clearLog() { out.clear(); logNow.textContent = ''; logNow.hidden = true },
    show(v) { out.show(v) },
    /** v = the live state of the page (live.js) */
    draw(v, t, bands, ts) {
      const { model: m, say, row } = v, cfg = v.detail.config, k = [row.case_id, m.init && m.init.seed, m.init && m.init.src, m.high, m.simS].join(), f = [row.case_id, row.state, row.stage].join();
      shown = t; live = row.state === 'running' && row.stage === 'sim';
      if (k !== sig) { sig = k; sigR = ''; drawFacts(m, cfg, row) }
      if (f !== sigF) { sigF = f; drawFiles(cfg.ns3_log || {}, row) }
      drawRadio(m, say, t, bands, ts);
      const i = after(m.ticks.t, t) - 1, s = `${row.case_id}|${i}|${!!say.graph}`;
      if (s === sigT || ticks.matches(':hover')) return;
      sigT = s;
      drawCount(m, i < 0 ? null : i);
      const rows = [];
      for (let j = i; j >= 0 && rows.length < 80; j--) rows.push(h('p', say.tick(j)));
      fill(ticks, rows.length ? rows : h('p.dim', 'The first tick comes after the first simulated second.'));
    },
    destroy() { drop(); out.destroy() },
  };
}
