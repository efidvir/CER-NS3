/* Choosing where a fault goes.  The server names the valid targets; they glow on the map and stand in a list next to it, so a
   click, the arrow keys on the map and the list all do the same.  picker(P, ui) -> {start, cancel, box}
   P.place = the choice in progress: {id, topo, targets, error, caseKey?, faultKey?, at?} */
import { fmt } from '../../core.js';
import { h, btn, icon, note, pill, seg, spinner, table, toast } from '../../ui.js';
import { uid, free, parseTarget, groupNodes, RESERVED } from './model.js';
import { targetWords } from './stage.js';

/** Up to this size the simulator checks a fault as soon as it is placed (about a second). */
const CHECK_SITES = 200;

/** A case name that says what happens where, as long as the user has not typed one: R17_12-11 */
export function rename(P, c) {
  if (!c.auto) return;
  const what = c.faults.map(f => P.label(f.id).replace('-', '')).join('_'), where = c.faults[0].target.replace(/[^A-Za-z0-9-]+/g, '_');
  c.tag = free(`${what}_${where}`.slice(0, 44), n => RESERVED.test(n) || P.s.cases.some(x => x !== c && x.topo === c.topo && x.tag === n));
}

/** Parameters that the runner sizes for the place it picks (make_cases.py: size_r1_depth, size_r14_depth); a place picked by
    hand gets the same value, with the reason for the form. */
function sized(id, target, g, params) {
  const t = parseTarget(target), out = { ...params }, why = {}, up = x => Math.ceil(x * 10 - 1e-6) / 10;
  const radio = g ? g.links.filter(l => l.type === 'radio' && l.margin_db !== null) : [];
  const set = (k, v, text) => { if (v === null) delete out[k]; else { out[k] = v; why[k] = text } };
  if (id === 'P-1' && t.kind === 'link') {
    const l = radio.find(x => x.id === t.id), d = l ? up(l.margin_db + 5) : 0;
    set('depth_db', d > 40 ? d : null, l && `the fade margin of this link (${fmt.num(l.margin_db)} dB) plus 5 dB, so that it loses frame`);
  }
  if (id === 'P-14' && t.kind === 'node' && (out.kind || 'rain') === 'rain') {
    const need = radio.filter(l => l.freq_mhz && (l.a === t.id || l.b === t.id)).map(l => (l.margin_db + 5) * 18000 / l.freq_mhz), d = need.length ? Math.min(100, up(Math.min(...need))) : 0;
    set('depth_db', d > 25 ? d : null, 'the depth at which at least one hop at the centre loses frame');
  }
  if (id === 'P-18') set('scope', t.kind === 'group' ? 'subnet' : out.scope === 'subnet' ? null : out.scope ?? null, 'subnet, because the target is a group');
  return { params: out, why };
}

export function picker(P, ui) {
  const caseOf = key => P.s.cases.find(c => c.key === key);

  /** o: {caseKey} adds to a case, with {faultKey} it moves a fault, {at: {kind, id}} takes this element without a choice */
  async function start(id, o = {}) {
    const s = P.scen(id), why = P.blocked(s), topo = o.topo || (caseOf(o.caseKey) || { topo: P.view.topo }).topo;
    if (why) return toast(why, 'warn');
    if (!topo) { P.openSection('network'); return toast('Choose a network first.', 'warn') }
    const my = P.place = { ...o, id, topo, targets: null, error: null };
    ui.tab = 'place';
    ui.draw(true);
    if (P.view.topo !== topo) P.show(topo);
    P.stage.pick(null);
    try { my.targets = await P.targets(topo, id) } catch (e) { my.error = e.message }
    if (P.place !== my) return;
    ui.draw(true);
    const t = my.targets, first = ui.el.querySelector('.pickbox :is(input, .groups button, .note button)');
    /* the tile that had the cursor is gone: typing searches the targets, Tab reaches the list */
    if (first && document.activeElement === document.body && matchMedia('(pointer: fine)').matches) first.focus({ preventScroll: true });
    if (!t) return;
    if (o.at) {
      if (t[o.at.kind + 's'].includes(o.at.id)) return choose(o.at);
      toast(`${s.label} cannot be placed there. ${t.notes[0] || ''}`, 'warn');
      return cancel();
    }
    if (!t.nodes.length && !t.links.length) return;
    const what = [t.links.length && 'link', t.nodes.length && 'site'].filter(Boolean).join(' or ');
    P.stage.pick({ nodes: t.nodes.length ? new Set(t.nodes) : null, links: t.links.length ? new Set(t.links) : null, preferred: t.preferred, hint: `${s.label}: click a glowing ${what}`, onPick: choose, onCancel: cancel });
    P.stage.reveal();
  }

  function cancel() {
    if (!P.place) return;
    const { id } = P.place;
    P.place = null;
    P.stage.pick(null);
    ui.draw(true);
    const t = ui.el.querySelector(`.tile[data-id="${id}"] button`);
    if (t) t.focus({ preventScroll: true });
  }

  /** t = {kind: node | link | group, id} */
  function choose(t) {
    const p = P.place;
    if (!p) return;
    const g = P.graphs.last(p.topo), target = t.kind === 'group' ? 'g:' + t.id : t.kind === 'link' ? (p.targets.write_as || {})[t.id] || t.id : String(t.id);
    P.place = null;
    P.stage.pick(null);
    if (p.at) P.stage.net.select(null);
    let c = caseOf(p.caseKey);
    const old = c && c.faults.find(f => f.key === p.faultKey);
    if (old) Object.assign(old, { target }, sized(p.id, target, g, old.params));
    else {
      const f = { key: uid(), id: p.id, target, t0: P.get('fault_t0'), t1: P.get('fault_t1'), ...sized(p.id, target, g, {}) };
      if (c) c.faults.push(f); else P.s.cases.push(c = { key: uid(), tag: '', auto: true, topo: p.topo, fidelity: P.get('fidelity') === 'high' ? 'high' : 'low', faults: [f] });
    }
    P.addTo = null;
    P.sel = c.key;
    rename(P, c);
    P.changed('cases');
    ui.draw(true);
    ui.focusCase(c.key, true);
    if ((P.topos.get(c.topo) || {}).sites <= CHECK_SITES) P.check(c);
  }

  /* ---------------------------------------------------------------- the list next to the map */
  function targetList(t, g) {
    const pref = new Set([...t.preferred.links, ...t.preferred.nodes].map(String)), find = h('input', { type: 'search', placeholder: 'site, link, band', 'aria-label': 'search the targets', oninput: () => tbl.set(rows()) });
    const all = [...t.links.map(id => ({ kind: 'link', id, key: 'l' + id, what: targetWords((t.write_as || {})[id] || id, g) })), ...t.nodes.map(id => ({ kind: 'node', id, key: 'n' + id, what: targetWords(String(id), g) }))];
    if (!all.length) return null;
    let best = pref.size > 0;
    const good = r => pref.has(String(r.id)), rows = () => { const w = find.value.trim().toLowerCase(); return all.filter(r => (!best || good(r)) && (!w || `${r.id} ${r.what}`.toLowerCase().includes(w))) };
    const tbl = table({
      caption: 'valid targets', height: 196, rows: rows(), key: r => r.key, onRow: choose, empty: 'No target fits the search.',
      columns: [{ key: 'id', label: t.links.length ? t.nodes.length ? 'Target' : 'Link' : 'Site', render: (v, r) => h('span.mono.nowrap', { dataset: { t: r.key } }, good(r) && icon('diamond', 10), ' ', v) },
        { key: 'what', label: 'Where' }],
    });
    const over = e => {
      const tr = e.target.closest && e.target.closest('tr'), k = tr && tr.querySelector('[data-t]'), id = k && k.dataset.t.slice(1);
      P.stage.highlight(!k ? null : k.dataset.t[0] === 'l' ? { link: id } : { node: +id });
    };
    for (const ev of ['pointerover', 'focusin']) tbl.addEventListener(ev, over);
    tbl.addEventListener('pointerleave', () => P.stage.highlight(null));
    const which = pref.size > 0 && pref.size < all.length && seg({ label: 'which targets', value: 'best', onChange: v => { best = v === 'best'; tbl.set(rows()) },
      items: [{ value: 'best', label: `Best ${pref.size}`, title: 'the targets from which the automatic placement would choose' }, { value: 'all', label: `All ${all.length}` }] });
    return [h('div.row', h('span', 'Click a glowing target on the map, or choose one here.'), h('span.sp'), find, which), tbl];
  }
  function groupList(t, g, first) {
    if (!t.groups.length) return null;
    const good = new Set(t.preferred.groups || []), show = x => P.stage.preview(x && { nodes: [], links: [], groups: [], preferred: { nodes: [], links: [], groups: [x] } });
    return h('div.stack', h('div', first ? 'Choose a group of sites.' : 'Or choose a whole group.'), h('div.chips.groups', t.groups.map(x => h('button.chip', {
      type: 'button', class: good.has(x) ? 'on' : '', title: good.has(x) ? 'one of the groups from which the automatic placement would choose' : '',
      onpointerenter: () => show(x), onpointerleave: () => show(null), onfocus: () => show(x), onblur: () => show(null), onclick: () => choose({ kind: 'group', id: x }),
    }, `g:${x}`, g && h('span.dim', ` ${groupNodes(g, x).length}`)))));
  }
  function box() {
    const p = P.place, s = P.scen(p.id), t = p.targets, g = P.graphs.last(p.topo), first = s.targets[0] === 'group';
    const head = h('div.row', pill('truth', p.faultKey ? 'moving' : 'placing'), h('b', `${s.label} ${s.title}`), h('span.mut.small', `on ${fmt.topo(p.topo)}`), h('span.sp'), btn('Cancel', cancel, { cls: 'sm' }));
    if (p.error) return h('div.pickbox', head, note('fail', h('p', p.error), btn('Try again', () => start(p.id, p), { cls: 'sm', icon: 'refresh' })));
    if (!t) return h('div.pickbox', head, spinner('ns-3 works out where this fault can be placed (15 simulated minutes)'));
    const single = targetList(t, g), group = groupList(t, g, first);
    const lists = single || group ? first ? [group, single] : [single, group] : note('warn', 'This network has no place for this fault. Choose another fault or another network.');
    return h('div.pickbox', head, lists, h('ul.notes.small.mut', t.notes.map(n => h('li', n))));
  }
  return { start, cancel, box };
}
