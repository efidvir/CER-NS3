/* Networks (DESIGN.md 9.6): all topologies as sketches with filters, and one network large.
   Address: #/library?set=<set> = the gallery, #/library?set=<set>&topo=<name> = one network.
   The gallery asks for a graph only when its card comes near the screen, at most four at a time, and keeps a small copy. */
import { api, link, fmt, DASH } from '../core.js';
import { h, add, fill, icon, panel, pill, btn, linkBtn, kpis, table, tabs, seg, field, fold, note, spinner, emptyState, splitter, jsonTree, fileLink, toast } from '../ui.js';
import { sketch } from '../map.js';
import { bars } from '../charts.js';
import { netPanel } from '../parts/netpanel.js';

/** Small copies of the graphs for the sketches, "set/name" -> {nodes, links}; the last networks with simulator values; filters and
    scroll position of the gallery. */
const MINI = new Map(), PROBED = new Map(), F = { set: '', q: '', size: '', place: '', sort: 'name', top: 0 };
/** The order of the gallery, for the buttons "previous" and "next" of one network. */
const ORDER = { list: null };
const SIZES = [['', 'any size', 0, 1e9], ['s', 'up to 100', 0, 100], ['m', '101 to 250', 101, 250], ['l', '251 to 500', 251, 500], ['xl', 'over 500', 501, 1e9]];
const SORTS = { name: ['Name', (a, b) => a.name.localeCompare(b.name, 'en', { numeric: true })], small: ['Smallest first', (a, b) => a.sites - b.sites], large: ['Largest first', (a, b) => b.sites - a.sites], mesh: ['Most links per site', (a, b) => b.links / b.sites - a.links / a.sites] };
const plural = (n, one, many = one + 's') => `${fmt.int(n)} ${n === 1 ? one : many}`;
/** The size in the name when it is not the number of sites: the original generator was asked for that many (meta.requested_num_nodes). */
const asked = t => { const m = /_n(\d+)$/.exec(t.name); return m && +m[1] !== t.sites ? +m[1] : null };
const keyOf = t => `${t.set}/${t.name}`, href = t => link('library', { set: t.set, topo: t.name });
/** "Andalusia, Spain" -> "Spain"; networks whose only place is a position count as one group */
const ONLY_POS = 'position only', country = w => !w ? 'unknown' : /^\d/.test(w) ? ONLY_POS : w.split(',').pop().trim();

async function catalogue() {
  const { sets } = await api.get('topologies');
  return { sets, items: sets.flatMap(s => s.items.map(i => ({ ...i, set: s.id, setTitle: s.title, coords: s.coords, country: country(i.where) }))) };
}
async function mini(t, signal) {
  const k = keyOf(t);
  if (!MINI.has(k)) {
    const g = await api.get('topology', { set: t.set, name: t.name }, signal);
    MINI.set(k, { nodes: g.nodes.filter(n => n.lat !== null && n.lon !== null).map(({ id, lat, lon, role, core, degree }) => ({ id, lat, lon, role, core, degree })), links: g.links.map(({ id, a, b, type }) => ({ id, a, b, type })) });
  }
  return MINI.get(k);
}

/* ---------------------------------------------------------------- all networks */
function gallery(el, { sets, items }) {
  const view = el.closest('#view') || document.getElementById('view'), ctl = new AbortController(), cards = new Map(), queue = [], grid = h('div.lb-grid'), count = h('span.num.mut', { 'aria-live': 'polite' });
  let active = 0;
  /** what is nearest to the middle of the screen goes first */
  const off = c => { const r = c.pic.getBoundingClientRect(), v = view.getBoundingClientRect(); return Math.abs(r.top + r.height / 2 - v.top - v.height / 2) + r.left / 1000 };
  const pump = () => {
    if (active < 4 && queue.length > 1) { const d = new Map(queue.map(c => [c, off(c)])); queue.sort((a, b) => d.get(b) - d.get(a)) }
    while (active < 4 && queue.length) {
      const c = queue.pop();
      c.queued = false;
      if (!c.near) continue;
      active++;
      mini(c.t, ctl.signal).then(() => paint(c), e => noSketch(c, e)).finally(() => { active--; pump() });
    }
  };
  const paint = c => {
    if (!c.near || c.pic.firstChild instanceof HTMLCanvasElement) return;
    const cv = h('canvas', { role: 'img', 'aria-label': `sketch of ${c.t.name}` });
    fill(c.pic, cv); sketch(cv, MINI.get(keyOf(c.t)));
  };
  const noSketch = (c, e) => { if (e.name !== 'AbortError') fill(c.pic, h('div.dim.xs.lb-no', `No sketch: ${e.message}`)) };
  const io = new IntersectionObserver(list => {
    for (const e of list) {
      const c = cards.get(e.target.dataset.k);
      c.near = e.isIntersecting;
      if (!c.near) { c.pic.replaceChildren(); continue }             /* far away: the picture is given back */
      if (MINI.has(keyOf(c.t))) paint(c); else if (!c.queued) { c.queued = true; queue.push(c) }
    }
    pump();
  }, { root: view, rootMargin: '500px 0px' });
  const card = t => {
    const k = keyOf(t);
    if (!cards.has(k)) {
      const pic = h('div.lb-pic'), a = h('a.lb-card', { href: href(t), dataset: { k }, title: `${t.name}, ${t.setTitle}` }, pic,
        h('div.lb-cap', h('b.ell', t.name), h('span.small.mut.num', `${plural(t.sites, 'site')}, ${plural(t.links, 'link')}`), h('span.xs.dim.ell', { title: t.where }, [t.where, t.setTitle].filter(Boolean).join(' · '))));
      cards.set(k, { t, pic, el: a, near: false, queued: false });
      io.observe(a);
    }
    return cards.get(k).el;
  };

  /* ---------- filters */
  const hit = (t, skip) => (skip === 'set' || !F.set || t.set === F.set) && (skip === 'size' || (z => t.sites >= z[2] && t.sites <= z[3])(SIZES.find(z => z[0] === F.size))) && (skip === 'place' || !F.place || t.country === F.place) && (!F.q || `${t.name} ${t.where}`.toLowerCase().includes(F.q));
  const bar = h('div.lb-bar'), n = fn => items.filter(fn).length;
  const search = h('input', { type: 'search', placeholder: 'name or place', 'aria-label': 'search by name or place', value: F.q, oninput: () => { F.q = search.value.trim().toLowerCase(); draw(true) } });
  const pick = (label, opts, value, set) => { const s = h('select', { 'aria-label': label, onchange: () => { set(s.value); draw(true) } }, opts.map(([v, l]) => h('option', { value: v }, l))); s.value = value; return s };
  const drawBar = () => {
    const places = new Map();
    for (const t of items) if (hit(t, 'place')) places.set(t.country, (places.get(t.country) || 0) + 1);
    if (F.place && !places.has(F.place)) places.set(F.place, 0);
    const on = F.set || F.q || F.size || F.place;
    const focus = document.activeElement && bar.contains(document.activeElement) ? [...bar.querySelectorAll('button,select')].indexOf(document.activeElement) : -1;
    fill(bar, seg({ label: 'set', items: [{ value: '', label: `All (${n(t => hit(t, 'set'))})` }, ...sets.map(s => ({ value: s.id, label: `${s.title} (${n(t => hit(t, 'set') && t.set === s.id)})`, title: s.note }))], value: F.set, onChange: v => { F.set = v; draw(true) } }),
      search, seg({ label: 'number of sites', items: SIZES.map(([v, l, a, b]) => ({ value: v, label: l, title: v && `${n(t => hit(t, 'size') && t.sites >= a && t.sites <= b)} networks` })), value: F.size, onChange: v => { F.size = v; draw(true) } }),
      pick('place', [['', 'every place'], ...[...places].sort((a, b) => b[1] - a[1]).map(([p, c]) => [p, `${p} (${c})`])], F.place, v => { F.place = v }), pick('order', Object.entries(SORTS).map(([k, v]) => [k, v[0]]), F.sort, v => { F.sort = v }),
      h('span.sp'), count, on ? btn('Clear filters', () => { Object.assign(F, { set: '', q: '', size: '', place: '' }); search.value = ''; draw(true) }, { cls: 'sm', icon: 'x' }) : null);
    if (focus >= 0) { const b = [...bar.querySelectorAll('button,select')][focus]; if (b) b.focus() }
  };
  const about = h('p.mut.small');
  let shown = [];
  const draw = changed => {
    const typing = document.activeElement === search;
    shown = items.filter(t => hit(t)).sort((a, b) => SORTS[F.sort][1](a, b) || SORTS.name[1](a, b));
    count.textContent = shown.length === items.length ? plural(items.length, 'network') : `${fmt.int(shown.length)} of ${plural(items.length, 'network')}`;
    about.textContent = (F.set ? sets.find(s => s.id === F.set).note : 'Ready to simulate. Click a network for its map, sites, links and source file.') + (shown.some(asked) ? ' Where the number in a name differs from the number of sites, it is the size that was asked of the generator.' : '');
    drawBar();
    if (typing) search.focus();
    if (shown.length) grid.replaceChildren(...shown.map(card)); else fill(grid, emptyState({ icon: 'search', title: 'No network matches', text: 'Change the search or clear the filters.' }));
    history.replaceState(null, '', link('library', { set: F.set }));
    ORDER.list = shown;
    if (changed) view.scrollTop = 0;
  };
  add(el, bar, about, grid);
  draw();
  requestAnimationFrame(() => { view.scrollTop = F.top });
  return { unmount() { F.top = view.scrollTop; ctl.abort(); io.disconnect(); cards.clear() } };
}

/* ---------------------------------------------------------------- one network */
/** What the file says and what the simulator fills in: [label, list, test] */
const PARTS = [
  ['Frequency', 'radio', l => l.freq_mhz], ['Bandwidth', 'radio', l => l.bw_mhz], ['Carriers', 'radio', l => l.carriers], ['Transmit power', 'radio', l => l.tx_dbm], ['Receive level', 'radio', l => l.rsl_dbm], ['Receive threshold', 'radio', l => l.rx_th_dbm], ['Fade margin', 'radio', l => l.margin_db],
  ['Modulation mode', 'radio', l => l.acm], ['Device types', 'radio', l => l.device_a], ['Capacity', 'links', l => l.cap_mbps], ['Managed through', 'sites', n => n.core ? 1 : n.father], ['Management group', 'sites', n => n.mgmt_group], ['Power group', 'sites', n => n.power_group], ['Site device', 'sites', n => n.device_type]];
const some = v => v !== null && v !== undefined && v !== '';
/** the band of a link as topo.py names it: the nearest nominal band on a logarithmic scale */
const BANDS = [6, 7, 8, 10, 11, 13, 15, 18, 23, 26, 28, 32, 38, 42, 60, 70, 80];
const bandOf = l => l.type === 'radio' && l.freq_mhz ? BANDS.reduce((a, b) => Math.abs(Math.log(l.freq_mhz / 1000 / b)) < Math.abs(Math.log(l.freq_mhz / 1000 / a)) ? b : a) + ' GHz' : null;
const tally = (list, fn) => { const m = new Map(); for (const x of list) { const k = fn(x); if (some(k)) m.set(k, (m.get(k) || 0) + 1) } return [...m] };
const csv = (name, cols, rows) => { const q = v => /[",\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v, a = h('a', { href: URL.createObjectURL(new Blob([[cols, ...rows].map(r => r.map(v => q(String(v ?? ''))).join(',')).join('\n') + '\n'], { type: 'text/csv' })), download: name }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000) };

async function one(el, cat, t, state) {
  const set = cat.sets.find(s => s.id === t.set), twin = cat.items.filter(x => x.name === t.name && x.set !== t.set), list = ORDER.list && ORDER.list.some(x => keyOf(x) === keyOf(t)) ? ORDER.list : cat.items.filter(x => x.set === t.set), at = list.findIndex(x => keyOf(x) === keyOf(t)), charts = [], ctl = new AbortController();
  let file = null, g = null, tab = 'facts', clock = 0;
  const step = (d, label, ic) => { const x = list[at + d]; return x ? linkBtn('', href(x), { icon: ic, cls: 'icon', title: `${label}: ${x.name}` }) : btn('', null, { icon: ic, cls: 'icon', disabled: true, label: label }) };
  const prev = step(-1, 'previous network', 'back'), next = step(1, 'next network', 'next');
  prev.setAttribute('aria-label', 'previous network'); next.setAttribute('aria-label', 'next network');
  const top = h('div'), lit = h('span.row'), net = netPanel({ title: 'Map', layers: ['tree', 'names'], store: 'library', height: '100%', cls: 'lb-map', actions: lit, onSelect: s => clicked(s) }), body = h('div.lb-tab');
  const bar = h('div'), right = panel({ cls: 'lb-right', bodyCls: 'flush', body: [bar, body] });
  add(el, h('div.page-head.lb-head', linkBtn('All networks', link('library', { set: F.set }), { icon: 'back', cls: 'sm' }), h('h2.wrap-any', t.name), h('span.chip', { title: set.note }, set.title), t.where && h('span.mut.small', icon('map', 12), ' ' + t.where), h('span.sp'),
    h('span.dim.small.num', `${at + 1} of ${list.length}`), prev, next, linkBtn('Use in a new run', link('setup', { topo: keyOf(t) }), { icon: 'plus', cls: 'pri' })), top, splitter(net.el, right, { share: .52, min: 340, store: 'library' }));
  fill(top, h('div', { style: { padding: '6px 0' } }, spinner('reading the topology file')));

  /* ---------- a bar of a chart lights up its links or sites on the map; a second click ends that */
  let light = null;
  const show = (key, text, kind, test) => {
    light = light && light.key === key ? null : { key, text };
    const on = kind === 'links' ? { node: () => ({ alpha: .45, label: '' }), link: l => test(l) ? { color: '--accent', width: 2.8 } : { alpha: .16 } } : { node: n => test(n) ? { fill: '--accent', r: 5 } : { alpha: .3 }, link: () => ({ alpha: .2 }) };
    net.setCustom(light ? on : null);
    fill(lit, light && h('button.chip.on', { type: 'button', title: 'show the whole network again', onclick: () => show(key) }, text, icon('x', 11)));
    for (const c of charts) c.update({ selected: light && light.key.startsWith(c.key + '|') ? light.key.slice(c.key.length + 1) : null });
  };

  /* ---------- tables that follow the map and the other way round */
  let grid = null, gridKind = '', names = new Map();
  const name = id => names.get(id) ?? id;
  const near = s => s.node !== undefined ? [s.node, ...g.links.filter(l => l.a === s.node || l.b === s.node).map(l => l.a === s.node ? l.b : l.a)] : [s.link];
  const show1 = s => { net.map.resize(); net.map.fit(near(s)) }, pickRow = s => { net.select(s); show1(s) };
  /* the facts of a selection open in a strip below the map and take some of its height: what was clicked near the edge of a zoomed
     map comes back into view */
  const strip = net.el.querySelector('.netcard');
  let edge = false;
  net.el.bodyEl.addEventListener('pointerdown', e => { const r = net.el.bodyEl.getBoundingClientRect(); edge = strip.hidden && Math.min(e.clientY - r.top, r.bottom - e.clientY) < 100 }, true);
  const clicked = s => { follow(s); if (s && edge && net.map.touched) show1(s); edge = false };
  const follow = s => {
    if (!s || !grid || (s.node !== undefined) !== (gridKind === 'sites')) return;
    const id = s.node ?? s.link, i = grid.rows().findIndex(r => r.id === id);
    if (i < 0) return;
    grid.select(id);
    const tr = [...grid.querySelectorAll('tbody tr')].find(x => x.classList.contains('sel'));
    if (tr) tr.scrollIntoView({ block: 'nearest' }); else grid.scrollTop = i * 29 - grid.clientHeight / 2;
  };
  function tableTab(kind, columns, rows, text, cells) {
    gridKind = kind;
    let q = '';
    const n = h('span.small.num.mut'), find = h('input', { type: 'search', placeholder: kind === 'sites' ? 'name, device, group' : 'site, type, device', 'aria-label': 'filter the table', style: { width: '190px' }, oninput: () => { q = find.value.trim().toLowerCase(); draw() } });
    const hov = e => { const x = e.target.closest('tr') && e.target.closest('tr').querySelector('[data-id]'); net.map.highlight(x ? kind === 'sites' ? { node: +x.dataset.id } : { link: x.dataset.id } : null) };
    const sel = net.selected();
    grid = table({ caption: kind, height: '100%', rows, key: r => r.id, columns, onRow: r => pickRow(kind === 'sites' ? { node: r.id } : { link: r.id }), selected: sel ? sel.node ?? sel.link : undefined, empty: 'Nothing matches the filter.' });
    grid.addEventListener('pointerover', hov); grid.addEventListener('pointerleave', () => net.map.highlight(null));
    const draw = () => { const r = rows.filter(x => !q || text(x).toLowerCase().includes(q)); grid.set(r); n.textContent = r.length === rows.length ? fmt.int(rows.length) : `${fmt.int(r.length)} of ${fmt.int(rows.length)}` };
    draw();
    const el_ = h('div.lb-table', h('div.row.lb-tools', find, n, h('span.sp'), btn('Download as CSV', () => csv(`${t.name}_${kind}.csv`, cells, grid.rows().map(r => cells.map(c => r[c]))), { cls: 'sm', icon: 'down' })), grid);
    queueMicrotask(() => follow(sel));
    return el_;
  }
  const idCell = v => h('span.num', { dataset: { id: v } }, v);

  /* ---------- tabs */
  const TABS = {
    facts() {
      const s = g.stats, radio = g.links.filter(l => l.type === 'radio'), depth = tally(g.nodes, n => n.depth).sort((a, b) => a[0] - b[0]), kms = radio.map(l => l.km).filter(some).sort((a, b) => a - b), out = h('div.stack.lg.lb-facts');
      /* test(id) gives the test for the elements behind a bar */
      const chart = (title, items, test, o = {}) => {
        const box = h('div'), unit = o.unit || 'links';
        out.append(box);
        const c = bars(box, { title, items: items.map(x => ({ ...x, id: String(x.id) })), unit, onClick: x => show(`${title}|${x.id}`, `${x.name || x.label}: ${fmt.int(x.value)} ${unit}`, unit, test(x)), selected: light && light.key.startsWith(title + '|') ? light.key.slice(title.length + 1) : null, ...o });
        c.key = title; charts.push(c);
      };
      add(out, probeBox(), h('p.dim.xs', 'Click a bar to light up its links or sites on the map.'));
      if (kms.length) {
        const max = kms[kms.length - 1], w = [1, 2, 5, 10, 20, 50].find(x => max / x <= 14) || 100, bins = Array.from({ length: Math.floor(max / w) + 1 }, (_, i) => ({ id: i, n: i, label: String(i * w), name: `${i * w} to ${(i + 1) * w} km`, value: kms.filter(k => Math.floor(k / w) === i).length, tip: `${i * w} to ${(i + 1) * w} km` }));
        chart('Length of the radio links', bins, x => l => l.type === 'radio' && some(l.km) && Math.floor(l.km / w) === x.n, { dir: 'v', height: 170, sub: `each column covers ${w} km; median ${fmt.num(kms[kms.length >> 1], 1)} km, longest ${fmt.num(max, 1)} km` });
      }
      if (s.bands.length) chart('Frequency bands', s.bands.map(b => ({ id: b.label, label: b.label, value: b.n })), x => l => bandOf(l) === x.label);
      if (s.devices.length) chart('Device types of the sites', s.devices.map(b => ({ id: b.label, label: b.label, value: b.n })), x => n => n.device_type === x.label, { unit: 'sites', maxHeight: 260 });
      if (depth.length) chart('Management tree', depth.map(([d, n]) => ({ id: d, n: d, label: String(d), name: `${d} ${d === 1 ? 'hop' : 'hops'}`, value: n, tip: d === 0 ? 'the management core' : `${d} ${d === 1 ? 'hop' : 'hops'} to the core` })), x => n => n.depth === x.n, { dir: 'v', height: 170, unit: 'sites', sub: 'sites by the number of hops to the management core' });
      const pr = tally(radio, l => l.protection).sort((a, b) => b[1] - a[1]);
      if (pr.length) chart('Carriers and protection', pr.map(([l, n]) => ({ id: l, label: l, value: n })), x => l => l.protection === x.label, { sub: 'working + standby carriers of a link' });
      return out;
    },
    sites: () => tableTab('sites', [{ key: 'id', label: 'ID', num: true, render: idCell }, { key: 'name', label: 'Name' }, { key: 'role', label: 'Role', sort: (v, n) => n.core ? ' ' : v, render: (v, n) => n.core ? 'management core' : v }, { key: 'degree', label: 'Links', num: true }, { key: 'depth', label: 'Hops', num: true, title: 'hops to the management core' },
      { key: 'father', label: 'Managed through', render: v => some(v) ? `${name(v)} (${v})` : null }, { key: 'device_type', label: 'Device' }, { key: 'mgmt_group', label: 'Mgmt group' }, { key: 'power_group', label: 'Power group' }], g.nodes, n => [n.id, n.name, n.role, n.core ? 'management core' : '', n.device_type, n.mgmt_group, n.power_group].join(' '), ['id', 'name', 'lat', 'lon', 'role', 'core', 'degree', 'depth', 'father', 'device_type', 'mgmt_group', 'power_group']),
    links: () => tableTab('links', [{ key: 'id', label: 'ID', render: idCell }, { key: 'a', label: 'Between', sort: v => name(v), render: (v, l) => `${name(l.a)} and ${name(l.b)}` }, { key: 'type', label: 'Type', fmt: v => v === 'radio' ? 'radio' : 'leased line' }, { key: 'km', label: 'km', num: true, fmt: v => fmt.num(v, 1) }, { key: 'freq_mhz', label: 'GHz', num: true, fmt: v => some(v) ? fmt.num(v / 1000, 2) : DASH },
      { key: 'bw_mhz', label: 'MHz', num: true, title: 'bandwidth of a carrier', fmt: v => fmt.num(v, 1) }, { key: 'carriers', label: 'Carriers', num: true, render: (v, l) => some(v) ? `${v}${l.protection ? ` (${l.protection})` : ''}` : null }, { key: 'rsl_dbm', label: 'Level dBm', num: true, title: 'designed receive level', fmt: v => fmt.num(v, 1) }, { key: 'margin_db', label: 'Margin dB', num: true, title: 'receive level minus receive threshold', fmt: v => fmt.num(v, 1) },
      { key: 'cap_mbps', label: 'Mbit/s', num: true, fmt: v => fmt.num(v, 0) }, { key: 'bridge', label: 'Other path', title: 'a link without another path cuts the network when it fails', fmt: v => v === null ? DASH : v ? 'none' : 'yes' }, { key: 'tree', label: 'Mgmt tree', fmt: v => v === null ? DASH : v ? 'yes' : 'no' }], g.links, l => [l.id, name(l.a), name(l.b), l.type, l.device_a, l.device_b, l.protection, l.acm].join(' '),
      ['id', 'a', 'b', 'type', 'km', 'freq_mhz', 'bw_mhz', 'carriers', 'protection', 'xpic', 'tx_dbm', 'rsl_dbm', 'rx_th_dbm', 'margin_db', 'cap_mbps', 'acm', 'atpc', 'device_a', 'device_b', 'tree', 'bridge']),
    file() {
      const box = h('div'), out = h('div.stack.lb-pad', h('div.row', fileLink({ root: g.file.root, path: g.file.path }), h('span.dim.small', 'the topology file the simulator reads')), box);
      fill(box, spinner('reading the file'));
      api.get('view', g.file, ctl.signal).then(r => fill(box, r.kind === 'json' ? h('div.stack', r.data.meta && [h('h3', 'About the network (meta)'), jsonTree(r.data.meta, 1)], h('h3', 'The complete file'), jsonTree(r.data, 1)) : note('info', `The file is ${fmt.bytes(r.size)} large. Open it with the link above.`)), e => { if (e.name !== 'AbortError') fill(box, note('fail', `The file cannot be shown: ${e.message}`)) });
      return out;
    },
  };
  const clean = () => { for (const c of charts.splice(0)) c.destroy(); grid = null; gridKind = '' };
  const drawTab = () => { clean(); body.className = 'lb-tab ' + tab; fill(body, TABS[tab]()); body.scrollTop = 0 };

  /* ---------- the probe: 15 simulated minutes fill in what the file leaves open */
  const opt = { model: 'realism', calib: '', seed: null };
  function probeBox() {
    const N = { radio: g.links.filter(l => l.type === 'radio'), links: g.links, sites: g.nodes }, B = { radio: file.links.filter(l => l.type === 'radio'), links: file.links, sites: file.nodes }, d = file.defaults || {}, p = g.probe;
    const rows = PARTS.map(([l, k, f]) => ({ l, k, all: N[k].length, was: B[k].filter(x => some(f(x))).length, now: N[k].filter(x => some(f(x))).length })).filter(r => r.all), miss = rows.filter(r => r.was < r.all).length;
    const list = h('div.lb-have', rows.map(r => [h('span', r.l), h('div.lb-two', { title: `${r.was} of ${r.all} in the file${p ? `, ${r.now} of ${r.all} with the simulator` : ''}` }, h('i.now', { style: { width: 100 * r.now / r.all + '%' } }), h('i.was', { style: { width: 100 * r.was / r.all + '%' } })), h('span.num.dim', `${fmt.int(p ? r.now : r.was)} of ${fmt.int(r.all)}`)]));
    const run = btn(p ? 'Run it again' : 'Read the values from the simulator', () => probe(run), { cls: p ? 'sm' : 'pri', icon: 'play' });
    const set_ = fold('Model, calibration and seed of the probe', h('div.form', field({ key: 'model', label: 'Model', type: 'enum', default: 'realism', choices: [{ value: 'realism', label: 'Realism' }, { value: 'batch2', label: 'Earlier' }] }, opt.model, v => { opt.model = v }).el,
      field({ key: 'calib', label: 'Calibration', type: 'enum', default: '', choices: [{ value: '', label: `automatic (${((state.meta.calibrations || []).find(c => c.id === d.calib) || {}).label || d.calib || 'by the rule'})` }, ...(state.meta.calibrations || []).map(c => ({ value: c.id, label: c.label }))], help: d.calib_why }, opt.calib, v => { opt.calib = v }).el, field({ key: 'seed', label: 'Seed', type: 'int', default: null, min: 0, max: 999999999, placeholder: String(d.seed ?? ''), help: `Empty: ${d.seed ?? 'the seed of the network'}, the seed every experiment uses for this network.` }, opt.seed, v => { opt.seed = v }).el), opt.model !== 'realism' || !!opt.calib || opt.seed !== null);
    return h('div.lb-probe.stack', h('div.row', h('h3', p ? 'Values from the file and the simulator' : 'Values in the file'), h('span.sp'), p && pill('done', p.cached ? 'from an earlier probe' : `simulated in ${fmt.dur(p.seconds)}`)),
      h('p.small.mut', p ? `Filled in by a 15-minute probe: seed ${p.seed}, calibration ${((state.meta.calibrations || []).find(c => c.id === p.calib) || {}).label || p.calib}, ${p.model === 'batch2' ? 'earlier model' : 'realism model'}.${p.seed === d.seed && p.calib === d.calib && p.model !== 'batch2' ? ' The case list of every experiment starts with the same probe.' : ''}`
        : miss ? `The topology file leaves ${plural(miss, 'kind')} of values open. The simulator chooses them when it loads the network. A probe runs it for 15 simulated minutes without a fault and reads them; it takes seconds and changes nothing.` : 'The file is complete. A probe runs the simulator for 15 minutes without a fault and shows the values it works with.'),
      list, p && h('div.row.xs.dim', h('span.row', h('i.lb-key.was'), 'in the file'), h('span.row', h('i.lb-key.now'), 'filled in by the simulator')), h('div.row', run, p && btn('Show the file only', () => { PROBED.delete(keyOf(t)); use(file) }, { cls: 'sm', icon: 'back' })), set_);
  }
  async function probe(b) {
    const t0 = performance.now(), say = () => fill(b, h('span.spinner'), ` The simulator is running, ${fmt.dur((performance.now() - t0) / 1000)}`);
    b.disabled = true; say(); clock = setInterval(say, 500);
    try {
      const x = await api.get('topology', { set: t.set, name: t.name, probe: 1, model: opt.model, calib: opt.calib, seed: opt.seed }, ctl.signal);
      PROBED.delete(keyOf(t)); PROBED.set(keyOf(t), x); if (PROBED.size > 6) PROBED.delete(PROBED.keys().next().value);
      use(x); toast(`The simulator filled in the values of ${t.name}.`, 'ok', 4000);
    } finally { clearInterval(clock); if (b.isConnected) drawTab() }
  }
  function use(x) {
    const sel = net.selected();
    g = x; names = new Map(g.nodes.map(n => [n.id, n.name]));
    const s = g.stats;
    if (!bar.firstChild) bar.append(tabs({ label: 'network', items: [{ id: 'facts', label: 'Facts' }, { id: 'sites', label: 'Sites', badge: fmt.int(s.sites) }, { id: 'links', label: 'Links', badge: fmt.int(s.links) }, { id: 'file', label: 'Source file' }], value: tab, onChange: v => { tab = v; drawTab() } }));
    if (light) { light = null; net.setCustom(null); fill(lit) }
    net.setGraph(g);
    if (sel) net.select(sel);
    const open = v => some(v) ? v : null;
    fill(top, kpis([{ label: 'Sites', value: fmt.int(s.sites), sub: some(s.cores) ? `${plural(s.cores, 'management core')}` : 'core: chosen by the simulator' }, { label: 'Links', value: fmt.int(s.links), sub: `${fmt.int(s.radio)} radio${s.leased ? `, ${fmt.int(s.leased)} leased` : ''}` },
      { label: 'Length in total', value: fmt.num(s.km_total, 0), unit: 'km', sub: s.links ? `${fmt.num(s.km_total / s.links, 1)} km per link` : '' }, { label: 'Management tree', value: open(s.trees_depth), unit: some(s.trees_depth) ? 'hops deep' : '', sub: some(s.trees_depth) ? (g.probe ? 'from the simulator' : 'from the file') : 'run the probe to see it' },
      { label: 'Radio bands', value: s.bands.length ? fmt.int(s.bands.length) : null, sub: s.bands.length > 1 ? `${s.bands[0].label} to ${s.bands[s.bands.length - 1].label}` : s.bands.length ? s.bands[0].label : 'no frequency in the file' },
      { label: 'Bridge links', value: fmt.int(s.bridges), sub: s.links ? fmt.pct(s.bridges / s.links) + ', no other path' : '', title: 'links without another path: the network falls apart when one of them fails' }, { label: 'Rings', value: fmt.int(s.cycles), sub: 'independent loops', title: 'links beyond the number a tree needs' },
      { label: 'Fade margin', value: fmt.num(median(g.links.map(l => l.margin_db)), 1), unit: some(median(g.links.map(l => l.margin_db))) ? 'dB' : '', sub: some(median(g.links.map(l => l.margin_db))) ? 'median of the radio links' : 'run the probe to see it' }]),
      g.coords === 'shifted' && note('info', g.coords_note || 'Positions are shifted: distances are right, places are not.'));
    drawTab();
  }
  const median = v => { const x = v.filter(some).sort((a, b) => a - b); return x.length ? x[x.length >> 1] : null };
  const keys = e => { const x = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (x && !e.ctrlKey && !e.metaKey && !e.altKey && (e.target === document.body || e.target.id === 'view' || e.target.closest('.lb-head')) && list[at + x]) { e.preventDefault(); location.hash = href(list[at + x]) } };
  document.addEventListener('keydown', keys);
  const end = () => { clearInterval(clock); ctl.abort(); clean(); net.destroy(); document.removeEventListener('keydown', keys) };
  try { file = await api.get('topology', { set: t.set, name: t.name }, ctl.signal) } catch (e) { end(); throw e }
  use(PROBED.get(keyOf(t)) || file);

  /* ---------- where it was used, and its twin in another set */
  const foot = h('div.row.small.lb-foot', asked(t) && h('span.dim', `The generator was asked for ${fmt.int(asked(t))} sites, as the name says, and placed ${fmt.int(t.sites)}.`), g.coords !== 'shifted' && g.coords_note && h('span.dim', `Positions: ${g.coords_note}`)); el.append(foot);
  api.get('experiments').then(x => { const u = x.filter(e => (e.topos || []).includes(keyOf(t))); add(foot, twin.map(w => h('span.row', h('span.mut', 'The same name is also in'), h('a', { href: href(w) }, w.setTitle))), u.length ? h('span.row', h('span.mut', 'Used in'), u.slice(0, 6).map(e => h('a', { href: link(['exp', e.name, e.done ? 'analyse' : 'check']) }, e.name)), u.length > 6 && h('span.mut', `and ${u.length - 6} more`)) : null) }).catch(() => { /* only extra links */ });
  return { unmount: end };
}

export default {
  id: 'library', title: 'Networks',
  async mount(el, { params, state }) {
    el.classList.add('pg-library');
    const wait = h('div', spinner('reading the list of networks'));
    el.append(wait);
    const cat = await catalogue();
    wait.remove();
    if (!cat.items.length) { el.append(emptyState({ icon: 'map', title: 'No networks', text: 'This image has no topology sets. Put a set folder with its index.csv into the folder topologies/ and restart the container.' })); return {} }
    if (params.topo) {
      const [a, b] = params.topo.includes('/') ? params.topo.split('/') : [params.set, params.topo], t = cat.items.find(x => x.name === b && (!a || x.set === a));
      if (t) return one(el, cat, t, state);
      el.append(note('warn', `There is no network ${params.topo}${params.set ? ` in the set ${params.set}` : ''}. All networks are below.`));
    } else if (params.set !== undefined && cat.sets.some(s => s.id === params.set)) F.set = params.set;
    return gallery(el, cat);
  },
};
