/* Test page of js/map.js (not in the image): generated networks, the truth and Magneton answer of the experiment e2e, and switches
   for looks.  A "look" switch paints styles to judge the drawing; it shows no measured data.
   #graph=<n>&theme=light&looks=alarms,flow  in the address opens a state directly. */
import { NetMap, sketch } from '../js/map.js';

const FILES = ['map_real_s001_n70.json', 'map_resilient__s002_n190.json', 'map_real_s040_n987.json', 'map_scale2026__s020_n939.json'];
const $ = s => document.querySelector(s), bar = $('#bar');
const q = new URLSearchParams(location.hash.slice(1));
if (q.get('theme')) document.documentElement.dataset.theme = q.get('theme');
const map = window.map = new NetMap($('#map'), { basemap: 'vector', legend: true, controls: true });
const looks = new Set((q.get('looks') || '').split(',').filter(Boolean));
let graph = null;
const graphs = window.graphs = {};

const button = (text, fn) => { const b = document.createElement('button'); b.className = 'btn sm'; b.textContent = text; b.onclick = () => fn(b); bar.append(b); return b };
const get = async u => { const r = await fetch(u); if (!r.ok) throw Error(u + ' ' + r.status); return r.json() };

async function load(i) {
  if (i === 'stress') {
    /* two networks side by side: more sites than any shipped network, for the frame time only */
    const a = await one(2), b = await one(3), n = 100000, dx = 4 - b.bbox[0] + a.bbox[0], dy = a.bbox[1] - b.bbox[1];
    graph = { ...a, name: 'stress', bbox: null, nodes: [...a.nodes, ...b.nodes.map(x => ({ ...x, id: x.id + n, father: x.father && x.father + n, lon: x.lon + dx, lat: x.lat + dy }))],
      links: [...a.links, ...b.links.map(l => ({ ...l, id: `${l.a + n}-${l.b + n}`, a: l.a + n, b: l.b + n }))] };
  } else graph = await one(i);
  map.setGraph(graph);
  apply();
}
async function one(i) { return graphs[i] ??= await get('/dev/' + FILES[i]) }

function apply() {
  const on = k => looks.has(k), some = (id, m) => (typeof id === 'number' ? id * 2654435761 % 1000 : [...String(id)].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 9973, 7)) % m;
  const sev = ['--crit', '--major', '--minor', '--warn'];
  map.style({
    node: n => {
      const o = {};
      if (on('alarms') && some(n.id, 4) === 0) { o.halo = sev[some(n.id, 4)]; o.badge = 1 + some(n.id, 23) }
      if (on('states') && some(n.id, 9) === 3) o.state = 'dark'; else if (on('states') && some(n.id, 13) === 5) o.state = 'off';
      return o;
    },
    link: l => on('kpi') ? { color: ['--q1', '--q2', '--q3', '--q4', '--q5', '--q6'][some(l.id, 6)], width: 2.6, flow: on('flow') ? .5 : 0 }
      : on('down') && some(l.id, 11) === 2 ? { color: '--net-down', width: 2.4 } : on('halves') ? { ab: '--q' + (1 + some(l.id, 6)), ba: '--q' + (1 + some(l.id + 'x', 6)), width: 4 } : on('flow') ? { flow: some(l.id, 2) ? .6 : -.3 } : null,
  });
  const m = [];
  if (on('marks')) {
    const l = graph.links.find(x => x.type === 'radio' && !x.bridge) || graph.links[0], n = graph.nodes;
    m.push({ id: 'r', kind: 'root', link: l.id, text: 'R-1', tip: 'look test: root on a link' }, { id: 'r2', kind: 'root', node: n[Math.floor(n.length * .6)].id, text: 'R-9' }, { id: 'f', kind: 'fault', node: n[Math.floor(n.length * .3)].id, text: 'R-17' }, { id: 'p', kind: 'pin', node: n[Math.floor(n.length * .8)].id });
    for (const x of n.slice(5, 14)) m.push({ id: 'a' + x.id, kind: 'affected', node: x.id });
    [.6, .1, .5, .2, .7].forEach((k, i) => m.push({ id: 'k' + i, kind: 'rank', node: n[Math.floor(n.length * k)].id, text: String(i + 1) }));
  }
  map.markers(m);
  map.rings(on('rings') ? [{ node: graph.nodes[0].id, km: 10, kind: 'fault', text: 'rain, 10 km' }, { node: graph.nodes[0].id, km: 25, text: '25 km' }] : []);
  map.legend([on('kpi') && { ramp: ['--q1', '--q2', '--q3', '--q4', '--q5', '--q6'], text: 'look test: a measure', from: 'low', to: 'high' }, on('alarms') && { kind: 'alarm', text: 'look test: alarms' }, on('down') && { kind: 'down', text: 'out of routing' }]);
}
/** truth, alarms and ranking of a finished case of e2e, as the analysis API gives them */
async function real(tag) {
  const set = graph.set, c = await get(`/api/exp/e2e/case?case=${encodeURIComponent(`${set}/${graph.name}/low/${tag}`)}`);
  const m = [], t = c.truth || [];
  for (const x of t) { for (const l of x.root_links) m.push({ id: 'l' + l, kind: 'root', link: l, text: x.label }); for (const n of x.root_nodes) m.push({ id: 'n' + n, kind: 'root', node: n, text: x.label }); for (const n of x.affected_nodes) if (!x.root_nodes.includes(n)) m.push({ id: 'a' + n, kind: 'affected', node: n }) }
  const run = (c.magneton || []).find(r => (r.ranking || []).length);
  for (const r of (run ? run.ranking : []).slice(0, 5)) m.push({ id: 'k' + r.id, kind: 'rank', node: r.id, text: String(r.rank), tip: `Magneton place ${r.rank}` });
  const by = new Map(c.alarms.by_node.map(x => [String(x.id), x]));
  map.style({ node: n => { const a = by.get(String(n.id)); return a && a.fault ? { halo: '--crit', badge: a.fault } : null } });
  map.markers(m);
  window.realCase = c;
}
FILES.forEach((f, i) => button(f.slice(4, -5), () => load(i)));
button('stress', () => load('stress'));
for (const k of ['marks', 'alarms', 'states', 'kpi', 'halves', 'down', 'flow', 'rings']) { const b = button('look: ' + k, () => { looks.has(k) ? looks.delete(k) : looks.add(k); b.classList.toggle('on', looks.has(k)); apply() }); b.classList.toggle('on', looks.has(k)) }
button('real P-01', () => real('P-01').catch(e => alert(e.message)));
button('pick sites', () => map.pick({ nodes: new Set(graph.nodes.filter(n => n.degree > 1).map(n => n.id)), links: null, preferred: { nodes: graph.nodes.filter(n => n.role === 'hub').map(n => n.id) }, hint: 'Choose the site that fails', onPick: t => { window.picked = t; console.log('picked', t.kind, t.id) }, onCancel: () => { window.picked = 'cancel' } }));
button('pick links', () => map.pick({ nodes: null, links: graph.links.filter(l => l.type === 'radio').map(l => l.id), preferred: { links: graph.links.filter(l => l.bridge).slice(0, 5).map(l => l.id) }, hint: 'Choose the radio link that fails', onPick: t => { window.picked = t } }));
button('pulse', () => graph.nodes.slice(0, 12).forEach((n, i) => setTimeout(() => map.pulse(i % 4 === 3 ? { link: graph.links[i].id, kind: 'fault' } : { node: n.id, kind: ['alarm', 'clear', 'fault', 'rank'][i % 4] }), i * 120)));
button('theme', () => { const d = document.documentElement.dataset; d.theme = d.theme === 'light' ? 'dark' : 'light' });
button('sketches', async () => { let d = $('#sk'); if (d) return d.remove(); d = document.createElement('div'); d.id = 'sk'; d.style.cssText = 'position:absolute;left:10px;bottom:40px;display:flex;gap:8px;z-index:9;background:var(--panel);padding:8px;border:1px solid var(--line-2)'; $('#map').append(d); for (let i = 0; i < FILES.length; i++) { const g = await one(i), c = document.createElement('canvas'); c.style.cssText = 'width:240px;height:140px;border:1px solid var(--line)'; d.append(c); sketch(c, g, { roots: [g.nodes[20].id], faults: [g.links[30].id] }) } });
map.on('select', t => { window.selected = t });
window.apply = apply; window.load = load; window.looks = looks; window.real = real;
await load(+(q.get('graph') || 0));
