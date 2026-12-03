/* The run as it happens (DESIGN.md 9.3).

   The stream of the server (stream() of core.js) brings snapshots of all cases, the trace records of the shown case and the
   logs.  Records wait in a queue; every frame takes at most 6 ms of them into the model (live/model.js), and the page is
   drawn at most ten times a second from model.at(second).  The player (live/player.js) says which second that is: the
   newest one, or one of the replay.  The map animates on its own. */
import { api, exp, bus, state, stream, setQuery, link, loadExp, caseParts, fmt, mem, DASH } from '../core.js';
import { h, fill, panel, linkBtn, btn, tabs, note, emptyState, spinner } from '../ui.js';
import { netPanel } from '../parts/netpanel.js';
import { logConsole } from '../parts/console.js';
import { timeBands } from '../charts.js';
import { TraceModel, after } from './live/model.js';
import { network } from './live/network.js';
import { Speaker, GRADES, alarmCatalogue, clock, plural } from './live/words.js';
import { topBar, stageRunning } from './live/top.js';
import { head } from './live/head.js';
import { player } from './live/player.js';
import { jobs } from './live/jobs.js';
import { lineGate } from './live/lines.js';
import { feed, latest } from './live/feed.js';
import { expect } from './live/expect.js';
import { plots } from './live/plots.js';
import { engine, radioAt, receiver, without } from './live/engine.js';

/** ms between two drawings, between two drawings of the tables, for records per frame; rings per drawing */
const FRAME = 100, SLOW = 320, BUDGET = 6, PULSES = 16;
const TABS = [['log', 'Log'], ['events', 'Events'], ['charts', 'Charts'], ['ns3', 'ns-3']];
const calm = matchMedia('(prefers-reduced-motion: reduce)');
const isSim = r => !!r && r.state === 'running' && r.stage === 'sim';
/** Case to show first: one that is simulated now (with a fault before BASE), one that runs, a failed one, one with a fault, any. */
const choose = rows => [r => isSim(r) && r.faults, isSim, r => r.state === 'running', r => r.state === 'failed', r => r.faults && r.state === 'done', r => r.faults, () => true].map(f => rows.find(f)).find(Boolean);

export default {
  id: 'live', title: 'Live',
  async mount(el, { name, params }) {
    const model = new TraceModel(), say = new Speaker(model), graphs = new Map();
    /** what the parts of the page share: the rows of all cases, the shown one, the experiment, the newest snapshot and
        the newest state of every case (later snapshots bring only the rows that changed) */
    const v = { name, model, say, rows: [], row: null, detail: state.exp, snap: null, states: new Map(), info: null, lost: false, get stages() { return (this.snap || this.detail).stages || {} } };
    let conn = null, retry = 0, settle = 0, dead = false, queue = [], raf = 0, spare = 0, drawn = 0, slow = 0, late = false, force = true;
    /* hist: the history of the case is arriving; placed: the replay has its start position; touched: the user moved the time */
    let hist = true, placed = false, touched = false, blind = false, shown = -1, sel = null, follow = true, truthSig = '', cardSig = '', told = { tick: 0, change: 0 }, bands = [], moving = false, tab = mem.get('live.tab', 'log'), tall = mem.get('live.tall', false);
    const now = () => { force = true; wake() }, traced = () => !!model.init && model.init.src === undefined;

    /* ---------------------------------------------------------------- parts */
    const bar = topBar(v, { showLog: () => openTab('log'), onStart: () => { follow = true }, onUpdate: d => page.update(d) }), hero = head(), con = logConsole({ height: '100%', name: name + '_live' }), log = lineGate(con);
    const play = player({ model, onMove: () => { touched = play.mode !== 'live'; now() } });
    const jobsView = jobs({ onFocus: id => { follow = false; focus(id); drawJobs() }, onFollow: () => { follow = !follow; newest(); drawJobs() } });
    const traffic = h('button.btn.sm', { type: 'button', onclick: () => { mem.set('live.traffic', !mem.get('live.traffic', true)); trafficOn() } }, 'Traffic');
    const trafficOn = () => {
      const on = !calm.matches && mem.get('live.traffic', true);
      traffic.disabled = calm.matches;
      traffic.classList.toggle('on', on);
      traffic.setAttribute('aria-pressed', String(on));
      traffic.title = calm.matches ? 'Off, because this computer is set to show less motion' : 'Dashes move along every link that routing uses, while the time moves. On the links of the fault their number follows the traffic in each direction; the live trace has no traffic values for the other links.';
      now();
    };
    const net = netPanel({ title: 'Network', store: 'live', cls: 'map', actions: traffic, layers: ['truth', 'alarms', 'tree', 'names'], onSelect: s => { sel = s; cardSig = ''; now() }, extra: s => card(s) });
    const select = t => { sel = t; net.select(t); cardSig = ''; now() };
    /* the looks of the panel, and the traffic on top of them */
    const looks = net.map.style.bind(net.map);
    net.map.style = f => looks({ ...f, link: l => ({ ...f.link(l), flow: flowOf(l.id) }) });
    const news = latest({ onSelect: select, onSeek: t => play.seek(t), onChange: () => now() });
    const events = feed({ onSelect: select, onSeek: t => play.seek(t), onChange: () => now() }), want = expect({ name, onChange: () => now() }), charts = plots({ onSeek: t => play.seek(t) }), ns3 = engine({ name, onSelect: select });
    const panes = { log: con.el, events: h('div.twocol', events.el, want.el), charts: charts.el, ns3: ns3.el };
    const tabBar = tabs({ label: 'details of the case', value: tab, items: TABS.map(([id, label]) => ({ id, label })), onChange: id => openTab(id) });
    const openTab = id => { tab = id; mem.set('live.tab', id); tabBar.set(id); for (const [k, p] of Object.entries(panes)) p.hidden = k !== id; log.show(id === 'log'); ns3.show(id === 'ns3'); now() };
    const size = btn('', () => { tall = !tall; mem.set('live.tall', tall); setTall(); if (tall) low.scrollIntoView({ block: 'end', behavior: 'smooth' }) }, { cls: 'ghost sm' });
    const low = h('section.panel.low', h('div.lowbar', tabBar, size), h('div.pane', Object.values(panes)));
    const main = h('div.grid', hero.el, h('div.mid', net.el, h('div.right', jobsView.lanes, jobsView.cases, news.el)), low);
    const setTall = () => { main.classList.toggle('tall', tall); el.classList.toggle('tall', tall); size.textContent = tall ? 'Smaller' : 'Larger'; size.title = tall ? 'Fit everything into the window' : 'More room for the log, the events and the charts' };
    const faultLine = h('span.faultline.ell');
    net.el.querySelector('header h2').after(faultLine);
    net.el.append(play.el);
    net.map.tooltip(t => t && t.kind && traced() ? facts({ [t.kind]: t.id }).map(([a, b]) => [`${a} at ${clock(play.t)}`, b]) : null);

    /* ---------------------------------------------------------------- the shown case */
    const rowOf = id => v.rows.find(r => r.case_id === id);
    async function loadGraph() {
      const id = v.row.case_id, { set, topo, key } = caseParts(id), mine = () => !dead && v.row && caseParts(v.row.case_id).key === key;
      if (!graphs.has(key)) graphs.set(key, network(name, set, topo));
      if (!net.graph) net.empty('Reading the network', topo);
      try {
        const g = await graphs.get(key);
        if (!mine() || say.graph === g) return;
        say.setGraph(g);
        if (net.graph !== g) net.setGraph(g);
        truthSig = '';
        day();
        tell();
        now();
      } catch (e) { graphs.delete(key); if (mine()) { blind = true; tell(); net.empty('The network cannot be shown', e.message, btn('Try again', () => loadGraph(), { icon: 'refresh' })) } }
    }
    /** Windows and truth of the case: the planned truth before the run, truth.json after it. */
    async function loadInfo() {
      const id = v.row.case_id;
      try {
        const d = await api.get(exp(name) + '/case', { case: id });
        if (dead || !v.row || v.row.case_id !== id) return;
        v.info = d; truthSig = ''; say.style = d.case.writer_style || '';
        day();
        now();
      } catch (e) { /* the map works with the planned truth of the case list */ }
    }
    /** Without a planned truth the place of a fault is known from its text alone. */
    const fromSpec = () => model.faults.map(f => { const x = say.fault(f.i), l = /^\d+-\d+/.exec(x.target); return { id: f.id, label: x.label, spec: f.spec, target: x.target, params: {}, t0: f.t0, t1: f.t1, root_nodes: /^\d+$/.test(x.target) ? [+x.target] : [], root_links: l ? [l[0]] : [], affected_nodes: [], affected_links: [] } });
    const truth = () => [(v.info || {}).truth, (v.row || {}).preview].find(x => x && x.length) || fromSpec();
    /** Length, fault bars and windows for the slider and the charts. */
    function day() {
      const t = (v.info || {}).times || {}, r = v.row, f = (model.faults.length ? model.faults.map(x => ({ ...x, target: say.fault(x.i).target })) : truth()).map((x, i) => ({ id: String(i), label: `${fmt.scen(x.id)} on ${/^\d+$/.test(x.target) ? say.where(x.target) : x.target}`, t0: x.t0, t1: x.t1 }));
      const onset = f.length ? t.onset : null;
      play.setDay({ simS: model.simS || t.sim_s || Math.round((parseFloat(r.sim_hours) || 24) * 3600), startEpoch: model.init ? model.init.start_epoch : t.start_epoch ?? +r.start_epoch, faults: f, bands: { baseline: t.baseline, window: t.win, onset } });
      bands = timeBands({ ...t, onset }, f);
      charts.redraw();
      /* the faults of the case in words, next to the name of the network */
      const title = x => ((state.meta.scenarios || []).find(s => s.id === x.id) || {}).title || '', words = truth().map(x => `${x.label || fmt.scen(x.id)} ${title(x)}, ${say.where(x.target)}, ${clock(x.t0).slice(0, -3)} to ${clock(x.t1).slice(0, -3)}`);
      faultLine.textContent = words.length ? words.join('; ') : r.faults || model.init && model.faults.length ? '' : 'BASE (no fault), background only';
      faultLine.title = words.join('\n');
      faultLine.classList.toggle('on', words.length > 0);
    }
    function focus(id) {
      const r = rowOf(id);
      if (!r || v.row && v.row.case_id === id) return;
      Object.assign(v, { row: r, info: null });
      sel = null; truthSig = cardSig = ''; shown = -1; queue = []; hist = true; placed = touched = blind = false; told = { tick: 0, change: 0 };
      setQuery({ case: id });
      bus.emit('stages');               // the links of the header point to this case now
      model.reset();
      say.setGraph(null);
      net.setTitle('Network ' + caseParts(id).topo);
      play.open(isSim(r), 0);
      day();
      connect();
      loadGraph();
      loadInfo();
      bar.draw();
      jobsView.select(id, true);
      now();
    }
    /** The page goes on with the case that started last when the shown one is no longer simulated. */
    function newest() {
      const sims = v.rows.filter(isSim).sort((a, b) => (b.stage_since || 0) - (a.stage_since || 0));
      if (follow && sims.length && !isSim(v.row) && !play.slow && (!touched || play.t >= model.now - 1)) focus(sims[0].case_id);
    }

    /* ---------------------------------------------------------------- the stream */
    function connect() {
      if (conn) conn.close();
      clearTimeout(retry);
      const id = v.row.case_id;
      conn = stream(name, id, {
        open() { log.clear(); ns3.clearLog(); told = { tick: 0, change: 0 }; hist = true; setLost(false) },
        error(closed) {
          setLost(true);
          if (!closed) return;          // the browser connects again by itself
          clearTimeout(retry);
          retry = setTimeout(async () => { try { page.update(await loadExp(name)) } catch (e) { if (/no experiment/i.test(e.message)) return gone() } if (!dead && v.row && v.row.case_id === id) connect() }, 3000);
        },
        snapshot(s) { setLost(false); takeSnapshot(s) },
        trace(d) { if (d.case_id === id) { queue.push(d); document.hidden ? drain(Infinity) : wake() } },
        log(d) { const tm = d.old ? '' : undefined; log.push(d.src, d.lines, d.case_id, tm); if (d.src === 'sim') ns3.log(d.lines, d.case_id, tm) },
      });
    }
    /** The experiment is not there any more: nothing on this page can go on. */
    function gone() {
      if (dead) return;
      page.unmount();
      fill(el, panel({ title: 'Live', body: emptyState({ icon: 'trash', title: 'This experiment is not here any more', text: `${name} was moved to the trash, or its folder has another name now. The overview shows the experiments and the trash.`, action: linkBtn('Overview', link('overview')) }) }));
    }
    function setLost(x) { if (x !== v.lost) { v.lost = x; bar.draw(); now() } }
    function takeSnapshot(s) {
      const was = v.snap && JSON.stringify(v.snap.stages), sim = isSim(v.row);
      v.snap = s;
      if (!s.partial) v.states = new Map();
      for (const c of s.cases) v.states.set(c.case_id, c);
      merge();
      if (v.row && sim !== isSim(v.row)) { if (sim) { play.setRunning(false); loadInfo() } else play.open(true) }
      /* ranks, scores and the case list come with the experiment, not with the stream */
      if (was && was !== JSON.stringify(s.stages) || (s.n_cases ?? s.cases.length) !== (v.detail.cases || []).length) loadExp(name).then(d => { page.update(d); bus.emit('stages') }, () => {});
      newest();
      bar.draw();
      drawJobs();
      now();
    }
    /** Rows of the experiment with the newest state of the stream. */
    function merge() {
      v.rows = (v.detail.cases || []).map(c => { const s = v.states.get(c.case_id); return s ? { ...c, ...s, error: s.error || c.error } : c });
      if (v.row) v.row = rowOf(v.row.case_id) || null;
      if (!v.row && v.rows.length && el.isConnected && conn) focus(choose(v.rows).case_id);
    }
    function drawJobs() {
      const p = (v.snap || {}).progress || {}, running = stageRunning(v.stages) === 'run';
      jobsView.draw(v.rows, v.snap ? v.snap.t_wall : Date.now() / 1000, { nJobs: p.jobs || v.detail.config.jobs, running, from: (v.stages.run || {}).started, follow, answer: (v.detail.answer || {}).label });
    }

    /* ---------------------------------------------------------------- frames */
    /** One frame soon.  The timer serves windows that get no animation frames although they are open. */
    const wake = () => {
      if (raf || dead) return;
      const go = () => { cancelAnimationFrame(raf); clearTimeout(spare); raf = 0; frame(performance.now()) };
      raf = requestAnimationFrame(go);
      spare = setTimeout(go, 400);
    };
    /** Takes queued records into the model for at most ms milliseconds; a long history needs several frames. */
    function drain(ms) {
      const end = performance.now() + ms;
      let n = 0;
      while (queue.length && performance.now() < end) {
        const d = queue[0], fresh = !model.init;
        /* the model of a lost connection stays until the history comes again */
        if (d.reset && d.recs.length) { d.reset = false; model.reset(); told = { tick: 0, change: 0 } }
        const part = d.recs.length > 500 ? d.recs.splice(0, 500) : (queue.shift(), d.recs);
        model.push(part);
        n += part.length;
        if (hist && (!placed || play.mode === 'live')) play.jump();
        if (fresh && model.init) { day(); bar.draw() }
      }
      if (n && !queue.length) tell();
      /* the history comes without a pause, the news of a running simulation twice a second */
      if (n && hist) { clearTimeout(settle); if (model.end) settled(); else settle = setTimeout(settled, 400) }
      return n;
    }
    /** The history has arrived.  A finished case waits at the start of its fault, a broken one at its last second. */
    function settled() {
      clearTimeout(settle);
      if (dead || !hist) return;
      hist = false;
      if (!placed && !isSim(v.row) && model.init) play.open(false, !traced() ? 0 : model.end ? (model.faults[0] || { t0: 0 }).t0 : model.now);
      placed = true;
      now();
    }
    /** Ticks and changes also go into the log, as the voice of the engine. */
    function tell() {
      const i = model.init, T = model.ticks.t, x = (i && i.ns3) || {}, out = [];
      if (!traced() || !say.graph && !blind) return;          // with the graph come the names of the sites
      const old = hist || !told.tick || !isSim(v.row);        // history: the time of day of these lines is unknown
      if (!told.tick && T.length) out.push([-1, `${plural(i.nes, 'site')}, ${plural(i.links, 'link')}, ${plural(i.flows, 'flow')}; ${model.high ? `${fmt.int(x.nodes)} ns-3 nodes with ${fmt.int(x.devices)} devices and ${fmt.int(x.apps)} applications` : 'fluid traffic, ns-3 calls one engine step per simulated second'}`]);
      if (T.length - told.tick > 1000) { out.push([-.5, `${fmt.int(T.length - 1000 - told.tick)} earlier ticks are left out here; the tab ns-3 and the charts have them`]); told.tick = T.length - 1000 }
      for (; told.tick < T.length; told.tick++) out.push([T[told.tick] + .5, say.tick(told.tick)]);
      for (; told.change < model.changes.length; told.change++) { const c = model.changes[told.change]; out.push([c.t, say.line({ t: c.t, kind: c.k, change: c })]) }
      if (out.length) log.push('trace', out.sort((a, b) => a[0] - b[0]).map(x => x[1]), v.row.case_id, old ? '' : undefined);
    }
    function frame(ts) {
      if (dead) return;
      const n = drain(BUDGET), moved = play.frame(ts);
      late = late || !!n || moved;
      if (force || late && ts - drawn >= FRAME) { drawn = ts; draw(ts) }
      if (queue.length || moved || late || play.mode === 'play') wake();
    }
    function draw(ts) {
      const all = force || ts - slow > SLOW, ok = traced(), t = ok ? play.t : model.now, st = ok ? model.at(t, say.grades()) : null;
      late = force = false;
      if (!v.row) return;
      hero.el.hidden = v.row.state === 'waiting' && !model.init;
      late = hero.draw(status(t, st), ts) || late;
      play.draw(ts);
      if (say.graph) drawMap(t, st);
      if (tab === 'charts') late = charts.draw(model, t, bands, ts) || late;
      if (tab === 'events' || tab === 'ns3') {
        if (!all) late = true;
        else if (tab === 'events') { events.draw(model, say, t, sel); want.draw(model, say, t, truth(), v.row, v.info) } else ns3.draw(v, t, bands, ts);
      }
      if (all) { slow = ts; news.el.hidden = !ok; if (ok) news.draw(model, say, t) }
      shown = t;
    }

    /* ---------------------------------------------------------------- map */
    /** Traffic on a link for the map: shares of its capacity in both directions where the trace has them. */
    function flowOf(id) {
      if (!moving || moving.down.has(id)) return 0;
      const part = d => {
        const c = model.rf.get(id + '|' + d), x = c ? radioAt(model, c, after(c.t, moving.t) - 1) : {};
        return !c ? .25 : x.br > 0 ? Math.max(.02, Math.min(1, x.tp / x.br)) * (x.tp > 0) : 0;
      };
      return { ab: part(0), ba: part(1) };
    }
    function drawMap(t, st) {
      traffic.hidden = !st;
      moving = st && play.mode !== 'hold' && traffic.classList.contains('on') && st;
      const list = truth(), past = st ? list.some(x => t >= x.t0) : !!v.info && v.info.truth_from === 'run', k = [list.length, past, !!v.info, v.row.case_id].join();
      if (k !== truthSig) { truthSig = k; net.setTruth(list, past ? 'true' : 'planned'); if (!st) { net.setAlarms(null); net.setState({ down: new Set(), dark: new Set(), off: new Set() }) } }
      if (!st) return;
      net.setAlarms(new Map([...st.per].map(([id, a]) => [id, { n: a.n, sev: GRADES[a.sev] || 'INDETERMINATE' }])), 'active alarms');
      net.setState({ down: st.down, dark: st.dark, off: st.off });
      if (t > shown && shown >= 0 && t - shown < 7200) pulses(shown, t);
      const s = sel && JSON.stringify([sel, st.down.has(sel.link), st.dark.has(sel.node), st.off.has(sel.node), model.active(t, sel, 0).n]);
      if (s && s !== cardSig && !net.el.querySelector('.netcard:hover')) { cardSig = s; net.card() }
    }
    /** Rings for what happened between two drawn seconds: faults and changes first, then alarms, one per site. */
    function pulses(a, b) {
      const [i, j] = model.span(a, b), rank = { fa: 0, pw: 1, ln: 1, re: 2, al: 3, cl: 4 }, hit = new Set(), list = [];
      for (let k = Math.max(i, j - 400); k < j; k++) list.push(model.entry(k));
      for (const e of list.sort((x, y) => rank[x.kind] - rank[y.kind])) {
        if (hit.size >= PULSES) break;
        const c = e.change, p = !c ? { node: model.alarms.ne[e.alarm], kind: e.kind === 'al' ? 'alarm' : 'clear' } : e.kind === 'fa' ? { ...say.place(say.fault(c.id).target), kind: 'fault' } : { [e.kind === 'ln' ? 'link' : 'node']: c.id, kind: c.on ? 'clear' : 'alarm' };
        const id = `${p.node}|${p.link}`;
        if (!hit.has(id)) { hit.add(id); net.map.pulse(p) }
      }
    }
    /** Live facts of a site or link at the shown second: for the tooltip of the map and for its card. */
    function facts(s) {
      const t = play.t, st = model.at(t), since = (k, id) => clock((model.since(k, id, t) || {}).t), out = [];
      if (st.off.has(s.node)) out.push(['Power', 'off since ' + since('pw', s.node)]);
      if (st.dark.has(s.node)) out.push(['Management', 'out of reach since ' + since('re', s.node)]);
      if (st.down.has(s.link)) out.push(['Routing', 'link out of routing since ' + since('ln', s.link)]);
      for (const d of [0, 1]) {
        const c = s.link && model.rf.get(s.link + '|' + d), x = c && radioAt(model, c, after(c.t, t) - 1);
        if (c) out.push([`Received at ${say.site(receiver(c))}`, st.off.has(receiver(c)) ? 'site without power' : (x.rsl ?? null) === null ? DASH : `${fmt.num(x.rsl, 1)} dBm${x.frame ? `, ${fmt.num(x.br, 0)} Mbit/s left` : ', no frame'}`]);
      }
      return [...out, ['Active alarms', fmt.int(model.active(t, s, 0).n)]];
    }
    function card(s) {
      if (!traced()) return null;
      const a = model.active(play.t, s, 8);
      return h('div.livecard', h('h4', `At ${clock(play.t)}`), facts(s).map(([k, x]) => h('div.row.small', h('span.dim', k), h('b', x))),
        a.rows.map(i => { const x = say.alarm(i); return h('div.al', { class: x.cls, title: `${x.key}${x.word ? ', ' + x.word : ''}` }, h('i.mark'), h('span', x.title), h('span.dim.num', clock(x.t0))) }), a.n > a.rows.length && h('span.dim.xs', `and ${a.n - a.rows.length} more`));
    }

    /* ---------------------------------------------------------------- the strip */
    /** The lamp, the speed and, for a case without a trace, the facts that are known. */
    function status(t, st) {
      const { row: r, info } = v, T = model.ticks, n = T.t.length, run = isSim(r), ok = traced(), w = model.end ? model.end.w : n ? T.w[n - 1] : null, s = { m: model, t, st, say, facts: [], legacy: without(model, v.detail.config, '6.1'), scale: model.high ? +r.rate_scale || null : null };
      [s.lamp, s.word] = run ? (v.lost ? ['wait', 'connection lost'] : play.mode === 'live' ? ['live', play.slow ? `slow at the fault, run at ${clock(model.now)}` : 'live'] : play.mode === 'play' ? ['play', 'replay, the run goes on'] : ['hold', 'paused, the run goes on'])
        : r.state === 'failed' ? ['fail', 'failed'] : !model.init ? ['wait', { running: 'starting', done: 'loading' }[r.state] || r.state || 'waiting']
          : !ok ? ['off', 'simulated, no live trace'] : play.mode === 'play' ? ['play', 'replay'] : play.mode === 'live' && t < model.now - 1 ? ['live', play.slow ? 'slow at the fault, run complete' : 'live'] : t < model.now - 1 ? ['hold', 'replay, paused'] : model.end ? ['off', 'simulation complete'] : ['off', 'end of the trace'];
      if (run && n > 1) { let j = n - 2; while (j > 0 && w - T.w[j] < 4) j--; if (w > T.w[j]) s.rate = (T.t[n - 1] - T.t[j]) / (w - T.w[j]) } else if (w) s.rate = model.now / w;
      if (w) s.used = run ? `${fmt.dur(w)} of real time so far` : `${fmt.dur(model.now)} in ${fmt.dur(w)} of real time`;
      s.left = run ? s.rate && `${fmt.dur((model.simS - model.now) / s.rate)} left` : model.end && 'complete';
      if (!ok) {
        const a = (info || {}).alarms, total = model.end ? model.end.ev : a ? a.total : null;
        s.facts = [{ label: 'Sites', value: fmt.int(r.n_sites ? +r.n_sites : null), sub: 'of the network' }, { label: 'Links', value: fmt.int(r.n_links ? +r.n_links : null), sub: 'of the network' },
          total !== null && { label: 'Alarms', value: fmt.int(total), sub: 'in the whole case' }, a && a.fault_caused !== null && r.faults && { label: 'Caused by the fault', value: fmt.int(a.fault_caused), sub: 'alarms beyond the case without a fault' }].filter(Boolean);
      }
      return s;
    }

    /* ---------------------------------------------------------------- page */
    const key = e => { const a = document.activeElement; if (!e.ctrlKey && !e.altKey && !e.metaKey && (!a || a === document.body || a.id === 'view') && play.key(e)) e.preventDefault() };
    const back = () => { if (!document.hidden) now() };
    const page = {
      update(d) {
        if (dead || !d) return;
        v.detail = d;
        merge();
        if (!v.rows.length) return waiting();
        if (main.hidden) { main.hidden = false; fill(bar.notice); focus(choose(v.rows).case_id) }
        bar.draw(); drawJobs(); now();
      },
      unmount() {
        if (dead) return;
        dead = true;
        cancelAnimationFrame(raf); clearTimeout(spare); clearTimeout(retry); clearTimeout(settle);
        if (conn) conn.close();
        document.removeEventListener('keydown', key); document.removeEventListener('visibilitychange', back); calm.removeEventListener('change', trafficOn);
        for (const x of [hero, log, jobsView, charts, ns3, play, net, news]) x.destroy();
      },
    };
    /** There is no case yet: the list is being built, or it failed. */
    function waiting() {
      const c = v.stages.cases || {}, bad = ['failed', 'stopped', 'interrupted'].includes(c.state);
      main.hidden = true; bar.notice.hidden = false;
      fill(bar.notice, bad ? note('fail', h('p.wrap-any', `The case list was not built: ${c.error || 'the stage was ' + c.state}. The page Check has the log and the button "Build the list again"; a new run takes over the settings for a correction.`), h('div.row', linkBtn('Open the check', link(['exp', name, 'check'])), linkBtn('New run with these settings', link('setup', { from: name }), { icon: 'plus' })))
        : panel({ title: 'Live', body: emptyState({ icon: 'antenna', title: 'The case list is being built', text: 'It takes some seconds per network, more for a large one. The page goes on by itself; the page Check shows the log.', action: h('div.row', spinner(''), linkBtn('Open the check', link(['exp', name, 'check']))) }) }));
    }
    el.classList.add('pg-live');
    fill(el, bar.el, bar.notice, main);
    setTall();
    openTab(tab);
    document.addEventListener('keydown', key);
    document.addEventListener('visibilitychange', back);
    calm.addEventListener('change', trafficOn);
    trafficOn();
    alarmCatalogue().then(now);
    merge();
    if (!v.rows.length) { waiting(); return page }
    const first = rowOf(params.case) || choose(v.rows);
    follow = !params.case || isSim(first);
    focus(first.case_id);
    drawJobs();
    return page;
  },
};
