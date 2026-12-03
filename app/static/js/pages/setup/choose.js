/* The two ways to add faults: palette() has a tile for every scenario and starts the choice of a target on the map,
   automatic() has a box for every scenario and leaves the place to the runner. */
import { h, btn, pill, toast } from '../../ui.js';
import { grouped, guide, kinds } from './guide.js';

const cap = t => t.charAt(0).toUpperCase() + t.slice(1);
const found = (s, q) => !q || [s.id, s.label, s.title, s.mechanism, ...(s.signature || []), ...s.params.map(p => p.name)].join(' ').toLowerCase().includes(q);
/** Does a scenario or a group contain the text of the search? */
export const anyFault = (P, q) => P.meta.scenarios.some(s => found(s, q)) || grouped(P.meta.scenarios).some(g => g.title.toLowerCase().includes(q));
const groups = (P, q) => grouped(P.meta.scenarios).map(g => ({ ...g, items: g.title.toLowerCase().includes(q) ? g.items : g.items.filter(s => found(s, q)) })).filter(g => g.items.length);

/** Ticks or clears scenarios with automatic targets; the list keeps the order of the simulator. */
export function tick(P, ui, ids, on) {
  const set = new Set(P.s.scenarios);
  for (const i of [].concat(ids)) on ? set.add(i) : set.delete(i);
  P.s.scenarios = P.meta.scenarios.map(s => s.id).filter(i => set.has(i));
  P.changed('scenarios');
  ui.draw(true);
}
/** The help drawer with the two ways to use the scenario. */
export function about(P, ui, s) {
  const has = P.s.scenarios.includes(s.id);
  return guide(s, P.blocked(s) ? [] : [{ text: has ? 'Remove the automatic target' : 'Use an automatic target', run: () => tick(P, ui, s.id, !has) },
    { text: 'Place it on the map', cls: 'pri', icon: 'target', run: () => ui.start(s.id) }]);
}

export function palette(P, ui) {
  const rest = 'Choose a fault. The map then shows where it can be placed.', say = h('div.readout.small', { 'aria-live': 'polite' }, rest), to = P.s.cases.find(c => c.key === P.addTo);
  const tile = s => {
    const why = P.blocked(s), tell = () => say.replaceChildren(h('b', `${s.label} ${s.title}. `), why || s.mechanism || '');
    return h('div.tile', { dataset: { id: s.id }, class: why ? 'off' : '', onpointerenter: tell, onfocusin: tell },
      h('button.go', { type: 'button', 'aria-disabled': why ? 'true' : null, 'aria-label': `place ${s.label} ${s.title} on the map`, onclick: () => ui.start(s.id, { caseKey: P.addTo }) }, h('b', s.label), h('span', s.title)), kinds(s),
      h('button.q', { type: 'button', 'aria-label': `about ${s.label}`, title: 'what it does, alarms, parameters, documentation', onclick: () => about(P, ui, s) }, '?'));
  };
  return h('div.stack', to && h('div.row', pill('truth', 'one more fault'), h('span', `The next fault joins the case ${to.tag}.`), h('span.sp'), btn('A case of its own instead', () => { P.addTo = null; ui.draw(true) }, { cls: 'sm' })),
    h('div.palette', { onpointerleave: () => say.replaceChildren(rest) }, groups(P, ui.q).map(g => h('section', { 'aria-label': g.title, style: { '--n': String(Math.min(4, g.items.length)) } },
      h('h4', { title: g.text }, g.title), h('div.tiles', g.items.map(tile))))), say);
}

export function automatic(P, ui) {
  const can = s => !P.blocked(s), on = s => P.s.scenarios.includes(s.id);
  /** the places from which the runner would choose light up on the map; a second click ends it */
  const where = async (s, b) => {
    if (ui.preview && ui.preview.id === s.id) { ui.endPreview(); return ui.draw(true) }
    if (!P.view.topo) return toast('Choose a network first.', 'warn');
    b.disabled = true;
    try { const t = await P.targets(P.view.topo, s.id); ui.preview = { id: s.id, notes: t.notes }; P.stage.preview(t, s.label); ui.draw(true); P.stage.reveal() } finally { b.disabled = false }
  };
  const row = s => {
    const why = P.blocked(s), open = ui.preview && ui.preview.id === s.id, rule = (s.target_rule || '').replace(/ By hand:.*$/, '').replace(/^By the runner and by hand: /, '');
    return h('div.arow', { dataset: { auto: s.id }, class: why ? 'off' : '' },
      h('label', h('input', { type: 'checkbox', 'aria-label': `automatic ${s.label} ${s.title}`, checked: on(s), disabled: !!why && !on(s), onchange: e => tick(P, ui, s.id, e.target.checked) }),
        h('b.lab', s.label), h('span.t', s.title), kinds(s)),
      h('span.row.tight', s.id === 'P-14' && btn(`kind: ${P.get('p14_kind')}`, () => P.openField('p14_kind'), { cls: 'sm', title: 'change the kind of weather' }),
        btn('', e => where(s, e.currentTarget), { cls: 'ghost sm icon' + (open ? ' on' : ''), icon: 'eye', label: `show on the map where ${s.label} can go` }),
        btn('', () => about(P, ui, s), { cls: 'ghost sm icon', icon: 'info', label: `about ${s.label}` })),
      h('div.rule.xs', why || cap(rule)), open && h('ul.notes.xs', ui.preview.notes.map(n => h('li', n))));
  };
  const group = g => {
    const ids = g.items.filter(can).map(s => s.id), n = g.items.filter(on).length;
    const c = h('input', { type: 'checkbox', checked: n > 0 && n >= ids.length, disabled: !ids.length, 'aria-label': `all faults of the group ${g.title}`, onchange: e => tick(P, ui, ids, e.target.checked) });
    c.indeterminate = n > 0 && n < ids.length;
    return h('section', h('label.ahead', c, h('h4', g.title), h('span.dim.xs', g.text), h('span.sp'), h('span.badge', `${n} of ${g.items.length}`)), g.items.map(row));
  };
  return h('div.stack', h('div.row', h('span.mut.small', { style: { flex: '1 1 220px' } }, 'For each ticked fault the runner picks a suitable place on every chosen network and makes one case.'),
    btn('Tick all', () => tick(P, ui, P.meta.scenarios.filter(can).map(s => s.id), true), { cls: 'sm' }), btn('Clear', () => tick(P, ui, P.s.scenarios, false), { cls: 'sm' })), h('div.auto', groups(P, ui.q).map(group)));
}
