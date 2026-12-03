/* Start of the dashboard: navigation, header, page loading.  A page is js/pages/<id>.js (DESIGN.md section 6). */
import { api, bus, state, loadExp, openExp, parseHash, link, go, fmt } from './core.js';
import { h, fill, icon, pill, btn, spinner, note, toast, tip, meter, closeLayers } from './ui.js';

const RAIL = [['overview', 'Overview', 'overview'], ['setup', 'New run', 'plus'], ['library', 'Networks', 'map'], ['algorithms', 'Magneton', 'algo'], ['help', 'Help', 'help']];
/** tabs of an open experiment, in the order of the work */
const TABS = [['check', 'Check'], ['live', 'Live'], ['analyse', 'Analyse'], ['files', 'Files']];
const isTab = id => TABS.some(t => t[0] === id);
const view = document.getElementById('view'), cache = new Map();
let page = null, seq = 0, poll = null, broken = false;       // broken: the page could not be loaded
let now = { id: 'overview', name: null }, last = null;       // page and experiment of the address; the experiment opened last

/* ---------------------------------------------------------------- frame: built once and updated in place, so the keyboard focus stays */
const rail = (() => {
  const theme = () => {
    const t = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem('mwdash.theme', t) } catch (e) { /* storage blocked */ }
    bus.emit('theme', t);
  };
  const items = RAIL.map(([p, label, ic]) => h('a', { href: link(p), dataset: { p } }, icon(ic, 20), label));
  const name = h('span'), mine = h('a.exp', { hidden: true }, icon('wave', 20), name);
  fill(document.getElementById('rail'), h('div.logo', { title: 'Magneton simulator' }, icon('antenna', 26)), items, mine,
    h('span.sp'), h('button', { type: 'button', title: 'light or dark theme', 'aria-label': 'switch between light and dark theme', onclick: theme }, icon('sun', 18)));
  const mark = (a, on) => on ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current');
  /** the experiment opened last has its own entry, so one click leads back to it */
  return () => {
    for (const a of items) mark(a, a.dataset.p === now.id);
    mine.hidden = !last;
    if (!last) return;
    name.textContent = last.name;
    mine.title = 'experiment ' + last.name;
    mine.href = link(['exp', last.name, last.id]);
    mark(mine, isTab(now.id));
  };
})();
bus.on('gone', name => { if (last && last.name === name) { last = null; rail() } });

/** Lamp of a tab: '', running, done, warn or failed. */
function stageDot(e, tab) {
  const of = id => ((e.stages || {})[id] || {}).state, some = s => (e.cases || []).some(c => c.state === s);
  const s = {
    check: () => ['cases', 'check'].some(x => of(x) === 'running') ? 'running' : e.preflight ? { ready: 'done', warnings: 'warn', blocked: 'failed' }[e.preflight.verdict] : of('check') || of('cases'),
    live: () => of('run') === 'done' && some('failed') ? (some('done') ? 'warn' : 'failed') : of('run') || (some('done') ? 'done' : ''),
    analyse: () => ['magneton', 'report', 'dataset'].some(x => of(x) === 'running') ? 'running' : some('done') ? 'done' : '',
    files: () => '',
  }[tab]();
  return s === 'interrupted' || s === 'stopped' ? 'warn' : s || '';
}
const WORK = { cases: 'building the case list', check: 'checking', run: 'simulating', magneton: 'running Magneton', dataset: 'building the dataset', report: 'building the reports' };
const sysBox = h('div#sys.row');
/** drawTop(title) after a page change, drawTop() when a stage changed */
const drawTop = (() => {
  const title = h('h1.ell'), work = h('span'), tabs = TABS.map(([t, l]) => { const dot = h('i'); return { t, dot, a: h('a', dot, l) } });
  const nav = h('nav.steps', { 'aria-label': 'Experiment' }, tabs.map(x => x.a));
  fill(document.getElementById('top'), h('div.crumb', title), nav, h('span.sp'), work, sysBox);
  return text => {
    const { id, name } = now, e = name && state.name === name ? state.exp : null, q = parseHash().q.case;
    if (name || text) { title.textContent = name || text; title.title = name || '' }
    nav.hidden = !name;
    for (const x of tabs) {
      x.a.href = link(['exp', name || '', x.t], q && x.t !== 'files' ? { case: q } : {});
      x.t === id ? x.a.setAttribute('aria-current', 'page') : x.a.removeAttribute('aria-current');
      x.dot.className = 'dot ' + (e ? stageDot(e, x.t) : '');
    }
    const run = e && Object.entries(e.stages || {}).find(([, s]) => s.state === 'running');
    if (work.dataset.v !== (run ? run[0] : '')) { work.dataset.v = run ? run[0] : ''; fill(work, run && pill('running', WORK[run[0]] || run[0])) }
  };
})();

/* ---------------------------------------------------------------- state of this machine, and a server that does not answer */
let sys = null;
const bars = [['CPU', () => sys.cpu, () => `Processor: ${fmt.pct(sys.cpu)} of ${sys.cpus} cores in use`],
  ['MEM', () => sys.mem_total && 1 - sys.mem_available / sys.mem_total, () => `Memory: ${fmt.bytes(sys.mem_available)} of ${fmt.bytes(sys.mem_total)} free`],
  ['DISK', () => sys.disk_total && 1 - sys.disk_free / sys.disk_total, () => `Disk: ${fmt.bytes(sys.disk_free)} free`]].map(([l, share, text]) => {
  const m = meter(0, l), el = tip(h('span.row', { tabindex: 0, hidden: true, style: { gap: '6px', width: '86px', flexWrap: 'nowrap' } }, h('span.dim.xs', l), h('div', { style: { flex: 1 } }, m)), text);
  return { el, draw() { const v = share(); el.hidden = v === null || v === undefined; if (!el.hidden) m.set(v) } };
});
const build = h('span.chip', { tabindex: 0, hidden: true });
tip(build, () => { const b = state.meta.build; return `${b.simulator}\nns-3 ${b.ns3 || ''} ${b.profile || ''}\nlive trace ${b.trace ? 'on' : 'not in this build'}` });
fill(sysBox, bars.map(b => b.el), build);
function drawSys() {
  const b = (state.meta || {}).build || {};
  if (sys) for (const x of bars) x.draw();
  build.hidden = !b.simulator;
  build.textContent = 'ns-3 ' + (b.ns3 || '3.45') + ' · ' + (/v\d+\w*/.exec(b.simulator) || ['build'])[0];
}
const lostBox = document.getElementById('lost');
function lost(is) {
  if (is !== lostBox.hidden) return;
  lostBox.hidden = !is;
  fill(lostBox, is && [icon('warn', 15), 'The dashboard server does not answer. This page shows the last known state and goes on by itself when the server is back.']);
  if (is) return;
  if (broken) render(); else refresh();
}
let asking = false;
async function tickSys() {
  if (asking || document.hidden) return;
  asking = true;
  const t = setTimeout(() => lost(true), 12e3);
  try { sys = await api.get('sysinfo'); lost(false); drawSys() } catch (e) { lost(true) }
  clearTimeout(t);
  asking = false;
}
let hush = null;        // takes the message away
bus.on('slow', n => {
  if (n && !hush) hush = toast('The server is still working on this request.', 'info', 0);
  if (!n && hush) { hush(); hush = null }
});

let paused = null;      // takes the message away
bus.on('yield', is => {
  if (paused) paused();
  paused = is ? toast('Other windows of this browser have the live data now. A click into this window brings it back here.', 'info', 0) : null;
});

/* ---------------------------------------------------------------- pages */
async function load(id) {
  if (!cache.has(id)) cache.set(id, import(`./pages/${id}.js`).then(m => m.default));
  try { return await cache.get(id) } catch (e) {
    cache.delete(id);
    throw /dynamically imported|importing a module/.test(e.message) ? Error('The program of this page did not arrive. Is the container running?') : e;
  }
}
let reading = 0;
/** Reads the open experiment again and hands it to the page. */
async function refresh() {
  const my = seq, name = now.name;
  if (!name || reading === my) return;
  reading = my;
  const d = await loadExp(name).catch(() => null);       // the next round tries again
  if (reading === my) reading = 0;
  if (!d || my !== seq) return;
  drawTop();
  if (page && page.update) page.update(state.exp);
}
async function render() {
  const my = ++seq, { parts, q } = parseHash();
  let id = parts[0] || 'overview', name = null;
  if (id === 'exp') { name = parts[1]; id = parts[2] || 'check' }
  if (name ? !isTab(id) : !RAIL.some(r => r[0] === id)) { id = 'overview'; name = null }
  if (page && page.unmount) { try { page.unmount() } catch (e) { console.error(e) } }
  page = null; broken = false;
  closeLayers();
  clearInterval(poll);
  now = { id, name };
  if (name) last = { name, id };
  openExp(name);
  rail();
  drawTop(([...RAIL, ...TABS].find(x => x[0] === id) || [])[1]);
  fill(view, h('div.page', spinner('loading')));
  try {
    if (!state.meta) { state.meta = await api.get('meta'); drawSys() }
    if (name) await loadExp(name);
    const m = await load(id);
    if (my !== seq) return;
    document.title = (name ? name + ' · ' : '') + m.title + ' · Magneton simulator';
    drawTop(m.title);
    const el = h('div.page');
    fill(view, el);
    view.scrollTop = 0;
    page = await m.mount(el, { name, params: q, state, bus }) || {};
    if (my !== seq) { if (page.unmount) page.unmount(); return }
    /* keeps the header, and pages without their own stream, current while a stage runs */
    if (name) poll = setInterval(() => {
      if (document.hidden) return;
      const was = JSON.stringify(state.exp && state.exp.stages);
      if (!/"running"|"queued"/.test(was) && Math.random() > .2) return;
      refresh();
    }, 3000);
  } catch (e) {
    if (my !== seq) return;
    console.error(e);
    broken = true;
    if (name && !state.exp && last && last.name === name) { last = null; rail() }
    document.title = 'Magneton simulator';
    fill(view, h('div.page', note('fail', h('p', String(e.message || e)), h('div.row', btn('Try again', () => render(), { icon: 'refresh' }), btn('Overview', () => go('overview'))))));
  }
}
addEventListener('hashchange', () => render());
bus.on('reload', () => render());
bus.on('stages', () => drawTop());
document.getElementById('skip').addEventListener('click', () => view.focus());
addEventListener('unhandledrejection', e => { console.error(e.reason); if (e.reason && e.reason.message) toast(e.reason.message, 'fail') });
tickSys(); setInterval(tickSys, 4000);
document.addEventListener('visibilitychange', () => tickSys());
render();
