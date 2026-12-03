/* Start page: the way through the dashboard, what is running, all experiments, the trash, every network on the world map. */
import { api, bus, go, link, fmt, exp, mem } from '../core.js';
import { h, add, fill, icon, panel, pill, btn, linkBtn, seg, kpis, table, emptyState, progress, note, plural, confirmBox, menu, modal, spinner, tip, toast } from '../ui.js';
import { NetMap, sketch } from '../map.js';

const WORK = { cases: 'building cases', check: 'checking', run: 'simulating', magneton: 'Magneton', dataset: 'dataset', report: 'reports' };
/** fill() that gives the keyboard focus back to the control at the same place */
function refill(el, ...kids) {
  const list = () => [...el.querySelectorAll('a, button')], i = list().indexOf(document.activeElement);
  fill(el, kids);
  if (i >= 0 && list()[i]) list()[i].focus({ preventScroll: true });
}
const working = e => (Object.entries(e.stages || {}).find(([, s]) => s.state === 'running') || [])[0];

/** The page to open for an experiment in its present state. */
const nextTab = e => working(e) === 'run' ? 'live' : e.done ? 'analyse' : 'check';
/** An experiment made by hand has no stages: its cases tell. */
const stateOf = e => {
  const s = e.stages || {}, w = working(e), ended = e.n_cases && e.done + e.failed === e.n_cases;
  if (w) return pill('running', WORK[w] || w);
  if ((s.run || {}).state && s.run.state !== 'done') return pill(s.run.state);
  const left = e.n_cases - e.done - e.failed;
  if ((s.run || {}).state === 'done' && left > 0) return pill('waiting', `${fmt.int(left)} waiting`);          // edited after the run
  if ((s.run || {}).state === 'done' || ended) return e.failed ? pill(e.done ? 'warn' : 'failed', `${fmt.int(e.failed)} failed`) : pill('done');
  const cut = ['cases', 'check'].find(x => ['failed', 'interrupted', 'stopped'].includes((s[x] || {}).state));
  if (cut) return pill(s[cut].state, `${cut === 'cases' ? 'case list' : 'check'} ${s[cut].state}`);
  return pill(e.verdict || 'waiting', { ready: 'ready to run', warnings: 'ready, with warnings', blocked: 'blocked' }[e.verdict] || 'not run');
};
/** Scores of Magneton's answer of this experiment (field "answer"), null without a scored case. */
const score = (e, proto) => { const x = ((e.scores || {})[proto + '/all'] || {}).magneton; return x && x.n ? x : null };
/** "13 %  1 of 8": a share never stands without the number of cases */
function shareCell(e, proto) {
  const x = score(e, proto), who = (e.answer || {}).label;
  if (!x) return null;
  const el = h('span.ov-share', { tabindex: who ? 0 : null }, fmt.pct(x.top1), h('span.dim.xs', `${Math.round(x.top1 * x.n)} of ${fmt.int(x.n)}`));
  return who ? tip(el, `Answer of Magneton: ${who}`) : el;
}

/* ---------------------------------------------------------------- the way through the dashboard, for a first visit */
/** The steps in the middle lead to the pages of one experiment: the newest one that has got that far. */
function guide(rows) {
  const of = f => (rows.find(f) || {}).name, to = (name, tab) => name ? link(['exp', name, tab]) : null;
  const steps = [
    ['Network and fault', 'Choose a network, place a fault on its map or let the runner place it, and set every argument.', link('setup'), 'map'],
    ['Check', 'Settings, input files and fault targets are tested before anything runs.', to(of(() => true), 'check'), 'check'],
    ['ns-3 live', 'The simulator plays the day: alarms, radio values and traffic as they happen.', to(of(e => working(e) === 'run') || of(e => e.done), 'live'), 'wave'],
    ['Analysis on the map', "The true root cause, the alarms it caused and Magneton's ranked answer.", to(of(e => e.done), 'analyse'), 'target'],
    ['Change Magneton', 'Copy the algorithm, edit it, run it again on the same cases and compare.', link('algorithms'), 'algo'],
  ];
  return h('ol.ov-steps', steps.map(([title, text, href, ic], i) => {
    const body = [h('span.ic', icon(ic, 18)), h('b', `${i + 1}  ${title}`), h('span.small.mut', text), !href && h('span.xs.dim', 'opens with the first run')];
    return h('li', href ? h('a', { href }, body) : h('div', body));
  }));
}

/* ---------------------------------------------------------------- the trash */
const KIND = { experiment: 'experiment', algorithm: 'Magneton version', other: 'other file' };
/** changed() is called after something came back */
function trashBox(changed) {
  let t = { items: [], bytes: 0 };
  const list = h('div.stack'), all = btn('Empty the trash', () => drop(t.items), { cls: 'danger', icon: 'trash' });
  const drop = async items => {
    const n = plural(items.length, 'item'), size = fmt.bytes(items.reduce((a, x) => a + x.bytes, 0));
    if (!await confirmBox({ title: 'Delete for good', ok: 'Delete for good', danger: true, text: `${items.length === 1 ? items[0].name : n} (${size}) will be deleted from the disk. This cannot be undone.` })) return;
    const r = await api.post('trash/empty', { ids: items.map(x => x.id) });
    toast(`${plural(r.removed, 'item')} deleted, ${fmt.bytes(r.bytes)} free again.`, 'ok');
    await draw();
  };
  const back = async x => { await api.post('trash/restore', { id: x.id }); toast(`${x.name} is back.`, 'ok'); await Promise.all([draw(), changed()]) };
  const draw = async () => {
    t = await api.get('trash');
    all.disabled = !t.items.length;
    fill(list, !t.items.length ? emptyState({ icon: 'trash', title: 'The trash is empty', text: 'Experiments and Magneton versions that you remove wait here until you delete them for good.' })
      : [h('span.mut.small', `${plural(t.items.length, 'item')}, ${fmt.bytes(t.bytes)}`), table({ caption: 'trash', height: '55vh', wrap: true, rows: t.items, key: x => x.id, sort: { key: 'when', desc: true }, columns: [
        { key: 'name', label: 'Name', render: v => h('b.wrap-any', v) }, { key: 'kind', label: 'What', fmt: v => KIND[v] || v }, { key: 'bytes', label: 'Size', num: true, fmt: fmt.bytes }, { key: 'when', label: 'Removed (UTC)', render: v => v && h('span.nowrap', v.slice(0, 16)) },
        { key: 'id', label: '', sortable: false, render: (v, x) => h('div.row', { style: { flexWrap: 'nowrap', margin: '-3px 0', justifyContent: 'flex-end' } }, x.kind !== 'other' && btn('Restore', () => back(x), { cls: 'sm', icon: 'refresh' }), btn('', () => drop([x]), { cls: 'sm icon ghost', icon: 'trash', label: `delete ${x.name} for good` })) }] })]);
  };
  const m = modal({ title: 'Trash', width: 780, body: list, onClose: changed, actions: [all, btn('Close', () => m.close())] });
  fill(list, spinner('reading the trash'));
  return draw().catch(e => fill(list, note('fail', e.message)));
}

/** small drawing of a network, for the newest experiment */
async function drawCard(el, key) {
  if (!key) return fill(el);
  const [set, name] = key.split('/'), c = h('canvas', { width: 560, height: 300, role: 'img', 'aria-label': 'sketch of the network ' + name });
  fill(el, c);
  try { sketch(c, await api.get('topology', { set, name })) } catch (e) { fill(el, h('p.dim.small', 'No sketch: ' + e.message)) }
}

/* ---------------------------------------------------------------- every network as a point on the world map */
/** Networks at the same place (one graph in two sets) share a point.  -> {el, use(experiments), destroy()} */
function worldMap(sets) {
  const at = new Map(), facts = h('div.row.small.ov-facts', { 'aria-live': 'polite' });
  for (const s of sets) for (const i of s.items) {
    if (i.lat === null || i.lat === undefined || s.coords === 'shifted') continue;
    const k = `${i.lat},${i.lon}`;
    if (!at.has(k)) at.set(k, { id: at.size + 1, name: i.name, lat: i.lat, lon: i.lon, role: 'leaf', items: [] });
    at.get(k).items.push({ ...i, key: `${s.id}/${i.name}`, title: s.title });
  }
  const nodes = [...at.values()], all = sets.reduce((a, s) => a + s.items.length, 0), box = h('div.ov-map');
  const near = nodes.filter(n => n.lat > 34 && n.lat < 61 && n.lon > -12 && n.lon < 33), part = near.length > nodes.length / 2 && near.length < nodes.length;
  const el = panel({ title: 'Networks at hand', sub: `${plural(all, 'network')} at ${plural(nodes.length, 'place')}, the size of a point is the number of sites`, bodyCls: 'flush', body: [box],
    actions: [part && seg({ label: 'part of the map', items: [{ value: 'near', label: 'Europe' }, { value: 'all', label: 'World' }], value: 'near', onChange: v => map.fit(v === 'near' ? near.map(n => n.id) : null) }), linkBtn('All networks', link('library'), { cls: 'sm' })] });
  const map = new NetMap(box, { legend: false });
  el.append(facts);
  let used = new Map(), busy = new Set();
  const usedBy = n => [...new Set(n.items.flatMap(i => used.get(i.key) || []))];
  const blank = () => fill(facts, h('span.dim', 'Click a point for its network. Points in this colour were used by an experiment:'), h('span.swatch', { style: { background: 'var(--accent)' } }));
  map.style({
    node(n) {
      const u = usedBy(n).length, b = n.items.some(i => busy.has(i.key)), r = 5 + Math.sqrt(Math.max(...n.items.map(i => i.sites || 0))) / 2.2;
      return { r, fill: u ? '--accent' : '--net-node', alpha: u ? 1 : .62, stroke: u ? '--panel' : null, label: u ? undefined : '', halo: b ? { color: '--accent', r: r + 10, alpha: .4 } : undefined };
    },
  });
  map.tooltip(t => t && t.kind === 'node' ? [['Sites', fmt.int(t.node.items[0].sites)], ['Place', t.node.items[0].where], usedBy(t.node).length ? ['Used by', usedBy(t.node).slice(0, 3).join(', ')] : null].filter(Boolean) : null);
  map.on('select', t => {
    if (!t || !t.node) return blank();
    const n = t.node;
    fill(facts, h('b', n.name), h('span.mut', `${fmt.int(n.items[0].sites)} sites, ${fmt.int(n.items[0].links)} links, ${n.items[0].where}`), h('span.sp'),
      n.items.map(i => h('span.row', n.items.length > 1 && h('span.dim', i.title), linkBtn('Show', link('library', { set: i.key.split('/')[0], topo: i.name }), { cls: 'sm' }), linkBtn('New run here', link('setup', { topo: i.key }), { cls: 'sm pri' }))));
  });
  map.setGraph({ set: 'all', name: 'Networks', says: `${plural(nodes.length, 'place')} with networks`, coords: 'real', nodes, links: [] });
  if (part) map.fit(near.map(n => n.id), { animate: false });
  blank();
  return {
    el,
    use(rows) {
      used = new Map(); busy = new Set();
      for (const e of rows) for (const t of e.topos) { used.set(t, [...(used.get(t) || []), e.name]); if (working(e)) busy.add(t) }
      map.redraw();
    },
    destroy: () => map.destroy(),
  };
}

/* ---------------------------------------------------------------- the page */
export default {
  id: 'overview', title: 'Overview',
  async mount(el, { state }) {
    el.classList.add('pg-overview');
    const m = state.meta, b = m.build || {}, steps = h('div'), head = h('div'), run = h('div.cols.ov-run'), foot = h('div.row.ov-foot'), place = h('div', panel({ title: 'Networks at hand', body: spinner('reading the networks') }));
    const R = m.scenarios.filter(s => s.label.startsWith('R')).length, N = m.scenarios.length - R;
    let rows = [], sig = '', sets = null, world = null, trash = null, host = m.host || {}, drawnCard = '', gone = false, q = '', undo = null;       // undo takes its message away

    /* ------------------------------------------------ trash and actions of one experiment */
    const readTrash = async () => { trash = await api.get('trash').catch(() => null); drawFoot() };
    const noUndo = () => { if (undo) undo(); undo = null };
    const changed = () => { noUndo(); return Promise.all([load(), readTrash()]) };
    const toTrash = async e => {
      if (!await confirmBox({ title: 'Move to the trash', text: `${e.name} moves to the trash. The list "Trash" on this page brings it back or deletes it for good.`, ok: 'Move to the trash', danger: true })) return;
      const r = await api.post(exp(e.name) + '/trash', {});
      bus.emit('gone', e.name);
      await changed();
      undo = toast(`${e.name} is in the trash.`, 'ok', 15000, r.id && { label: 'Undo', run: async () => { await api.post('trash/restore', { id: r.id }); toast(`${e.name} is back.`, 'ok'); await changed() } });
    };
    const act = e => ev => menu(ev.currentTarget, [
      { label: 'Use these settings for a new run', run: () => go('setup', { from: e.name }) },
      { label: 'Export everything (.tar.gz)', run: () => { location.href = `/api/export?root=${encodeURIComponent('exp:' + e.name)}&path=` } },
      { label: 'Move to the trash', run: () => toTrash(e) }]);

    /* ------------------------------------------------ list of experiments, newest one, empty state */
    const cases = e => progress({ done: e.done, failed: e.failed, running: e.running, total: e.n_cases });
    const said = e => [`${fmt.int(e.done)} of ${fmt.int(e.n_cases)} done`, e.running && `${fmt.int(e.running)} running`].filter(Boolean).join(', ');
    const tbl = table({
      caption: 'experiments', wrap: true, rows: [], key: e => e.name, empty: 'No experiment matches the search.', onRow: e => go(['exp', e.name, nextTab(e)]), sort: { key: 'created', desc: true },
      columns: [{ key: 'name', label: 'Name', render: (v, e) => h('div.ov-name', h('b.wrap-any', v), e.notes && h('div.dim.xs', e.notes)) },
        { key: 'verdict', label: 'State', render: (v, e) => stateOf(e) },
        { key: 'topos', label: 'Networks', sort: v => v.length, render: v => v.length ? h('span.small', { title: v.map(fmt.topo).join(', ') }, fmt.topo(v[0]) + (v.length > 1 ? ` +${v.length - 1}` : '')) : null },
        { key: 'scenarios', label: 'Faults', sort: v => (v || []).length, render: v => (v || []).length ? h('div.chips', v.slice(0, 4).map(s => h('span.chip', fmt.scen(s))), v.length > 4 && h('span.dim.small', { title: v.slice(4).map(fmt.scen).join(', ') }, '+' + (v.length - 4))) : null },
        { key: 'done', label: 'Cases', render: (v, e) => e.n_cases ? h('div.ov-cases', h('span.small.num', said(e)), cases(e)) : null },
        { key: 'w1', label: 'Top 1, window', num: true, title: 'share of cases in which Magneton ranks the true root cause first; input: all alarms of the analysis window', sort: (v, e) => (score(e, 'window') || {}).top1, render: (v, e) => shareCell(e, 'window') },
        { key: 'o1', label: 'Top 1, onset', num: true, title: 'the same with the alarms of the 15 minutes after the start of the fault. It uses the known start of the fault, which nobody has in the field', sort: (v, e) => (score(e, 'onset') || {}).top1, render: (v, e) => shareCell(e, 'onset') },
        { key: 'created', label: 'Created (UTC)', render: v => v && h('span.nowrap', { title: v }, v.slice(0, 16)) },
        { key: 'x', label: '', sortable: false, render: (v, e) => btn('', act(e), { cls: 'ghost sm icon', icon: 'more', label: 'actions for ' + e.name }) }],
    });
    const find = h('input', { type: 'search', placeholder: 'search', 'aria-label': 'search the experiments', hidden: true, oninput: () => { q = find.value.trim().toLowerCase(); drawList() } });
    const pic = h('div.ov-pic'), about = h('div.stack.ov-about'), count = h('span.dim.small');
    const two = h('div.cols.ov-two', panel({ title: 'Latest', cls: 'ov-last', bodyCls: 'flush', body: [pic, about] }),
      panel({ title: 'Experiments', sub: count, cls: 'ov-list', bodyCls: 'flush', actions: [find, linkBtn('New run', link('setup'), { cls: 'sm pri', icon: 'plus' })], body: tbl }));
    const none = panel({ body: emptyState({ icon: 'antenna', title: 'No experiment yet', text: 'Choose a network, place a fault on its map, and watch ns-3 play it through.', action: linkBtn('New run', link('setup'), { cls: 'pri', icon: 'plus' }) }) });
    const words = e => [e.name, e.notes, ...e.topos, ...(e.scenarios || []).map(fmt.scen)].join(' ').toLowerCase();
    const drawList = () => { const l = rows.filter(e => !q || words(e).includes(q)); tbl.set(l); count.textContent = l.length < rows.length ? `${l.length} of ${rows.length}` : fmt.int(rows.length) };

    const drawFoot = () => fill(foot, !mem.get('overview.steps', true) && btn('Show the five steps', () => { mem.set('overview.steps', true); drawSteps(); drawFoot() }, { cls: 'sm ghost', icon: 'info' }),
      trash && trash.items.length ? btn(`Trash: ${plural(trash.items.length, 'item')}, ${fmt.bytes(trash.bytes)}`, () => trashBox(changed), { cls: 'sm ghost', icon: 'trash' }) : null);
    const drawSteps = () => {
      steps.hidden = !mem.get('overview.steps', true);
      if (!steps.hidden) refill(steps, panel({ title: 'From a fault to its root cause', sub: 'ns-3 simulates a fault in a microwave network, the alarms go to a management system, and Magneton names the cause', cls: 'ov-guide', actions: [linkBtn('Guide and words', link('help'), { cls: 'sm', icon: 'help' }),
        btn('', () => { mem.set('overview.steps', false); drawSteps(); drawFoot() }, { cls: 'ghost sm icon', icon: 'x', label: 'close the five steps', title: 'close; the line below the list brings them back' })], body: guide(rows) }));
    };
    const draw = () => {
      const busy = rows.filter(working), disk = fmt.bytes(host.disk_free).split(' '), sum = k => rows.reduce((a, e) => a + (e[k] || 0), 0);
      fill(head, kpis([
        { label: 'Experiments', value: fmt.int(rows.length), sub: busy.length ? `${busy.length} running` : 'none running' },
        { label: 'Simulated cases', value: fmt.int(sum('done')), sub: `of ${fmt.int(sum('n_cases'))} planned` },
        { label: 'Networks', value: sets ? fmt.int(sets.reduce((a, s) => a + s.items.length, 0)) : null, sub: 'ready to simulate' },
        { label: 'Fault types', value: fmt.int(m.scenarios.length), sub: `${R} of type R, ${N} of type N` },
        { label: 'Simulator', value: (/v\d+\w*/.exec(b.simulator || '') || ['build'])[0], sub: 'ns-3 ' + (b.ns3 || '') + (b.trace ? ', live trace' : '') },
        { label: 'Magneton', value: m.active_algorithm !== 'builtin' ? m.active_algorithm : b.magneton === false ? 'not included' : 'built-in', sub: b.magneton === false ? 'README section 6' : 'version for new runs', title: m.active_algorithm },
        { label: 'Free disk', value: disk[0], unit: disk[1], sub: 'of ' + fmt.bytes(host.disk_total) }]));
      run.hidden = !busy.length;
      refill(run, busy.map(e => panel({ title: e.name, level: 3, cls: 'hot', actions: stateOf(e), body: h('div.stack', e.n_cases ? cases(e) : null, h('div.row', h('span.small.mut', e.n_cases ? said(e) : 'the case list is being built'), h('span.sp'), working(e) === 'run' ? linkBtn('Watch live', link(['exp', e.name, 'live']), { cls: 'sm pri', icon: 'wave' }) : linkBtn('Open', link(['exp', e.name, nextTab(e)]), { cls: 'sm pri' }))) })));
      if (world) world.use(rows);
      drawSteps();
      two.hidden = !rows.length; none.hidden = !!rows.length;
      if (!rows.length) return;
      find.hidden = rows.length < 9;
      drawList();
      const last = rows[0], key = last.topos[0];
      refill(about, h('div.row', h('h3.wrap-any', last.name), stateOf(last)), h('span.small.mut', [key && fmt.topo(key) + (last.topos.length > 1 ? ` and ${last.topos.length - 1} more` : ''), plural(last.n_cases, 'case')].filter(Boolean).join(', ')), linkBtn('Open', link(['exp', last.name, nextTab(last)]), { cls: 'pri' }));
      if (key !== drawnCard) { drawnCard = key; drawCard(pic, key) }
    };
    const load = async () => {
      const r = await api.get('experiments'), s = JSON.stringify(r);
      if (s !== sig && !gone) { sig = s; rows = r.sort((x, y) => String(y.created || '').localeCompare(String(x.created || ''))); draw() }
    };
    add(el, !m.binary_ok && note('fail', 'The simulator program is missing in this container. Runs cannot start; build the image again.'), steps, head, run, two, none, foot, place);
    await load();
    readTrash();
    api.get('sysinfo').then(x => { host = x; draw() }).catch(() => {});
    api.get('topologies').then(t => {
      if (gone) return;
      sets = t.sets; world = worldMap(sets); place.replaceWith(world.el); draw();
    }).catch(e => { fill(place, note('fail', 'The networks cannot be shown: ' + e.message)) });
    const timer = setInterval(() => { if (!document.hidden) load().catch(() => {}) }, 4000);
    return { unmount() { gone = true; clearInterval(timer); noUndo(); if (world) world.destroy() } };
  },
};
