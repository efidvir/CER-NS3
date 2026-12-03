/* Section Faults: the planned cases on top (BASE, the automatic faults, the cases placed by hand), below the two ways to add
   faults or, while a target is chosen, the list of valid targets.  Own cases live in P.s.cases, automatic ones in P.s.scenarios.
   pick.js chooses targets, choose.js has palette and automatic list, editor.js edits a case. */
import { fmt } from '../../core.js';
import { h, fill, btn, icon, note, pill, tabs } from '../../ui.js';
import { anyFaults, clockText } from './model.js';
import { picker } from './pick.js';
import { anyFault, automatic, palette, tick } from './choose.js';
import { caseEditor, caseProblems } from './editor.js';
import { keepFocus } from './frame.js';

const cases = n => h('span.badge', `${fmt.int(n)} ${n === 1 ? 'case' : 'cases'}`);

export function faultSection(P) {
  const list = h('div.cases'), box = h('div'), el = h('div.stack', list, box);
  let sig = null, gone = null;
  /** what the parts of this section share; live = functions that renew texts without a new drawing (fields keep the cursor) */
  const ui = {
    el, tab: 'place', q: '', live: [], preview: null, draw,
    endPreview() { if (ui.preview) { ui.preview = null; P.stage.preview(null) } },
    addTo(c) { P.addTo = c.key; ui.tab = 'place'; draw(true); box.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); const b = box.querySelector('.tile .go'); if (b) b.focus({ preventScroll: true }) },
    focusCase(key, show) { const b = list.querySelector(`[data-case="${key}"] .case-head`); if (b) { if (show) b.closest('.case').scrollIntoView({ block: 'nearest', behavior: 'smooth' }); b.focus({ preventScroll: true }) } },
    drop(c) {
      const i = P.s.cases.indexOf(c);
      P.s.cases.splice(i, 1);
      if (P.sel === c.key) P.sel = null;
      if (P.addTo === c.key) P.addTo = null;
      gone = { c, i };
      P.changed('cases');
      draw(true);
    },
  };
  P.endPreview = () => { if (ui.preview) { ui.endPreview(); draw(true) } };
  const pick = picker(P, ui);
  ui.start = (id, o) => { ui.endPreview(); return pick.start(id, o) };
  const chosen = c => P.s.topos.includes(c.topo), own = () => P.s.cases.filter(chosen);

  /* ---------------------------------------------------------------- planned cases */
  const open = c => { P.sel = P.sel === c.key ? null : c.key; if (P.sel && chosen(c) && P.view.topo !== c.topo) P.show(c.topo); P.changed('sel'); draw(true); ui.focusCase(c.key) };
  const state = c => {
    const a = P.answer(c);
    return !chosen(c) ? pill('warn', 'network not chosen') : P.checking.has(c.key) ? pill('running', 'checking') : !a ? pill('', 'not checked') : a.ok ? pill('pass', 'accepted') : pill('fail', a.error ? 'check failed' : 'refused');
  };
  const words = c => c.faults.map(f => `${P.label(f.id)} ${f.target}, ${clockText(f.t0)} to ${f.t1 === null ? 'the end' : clockText(f.t1)}`).join('; ') + (P.s.topos.length > 1 ? `; ${fmt.topo(c.topo)}` : '');
  function card(c) {
    const on = P.sel === c.key, st = h('span.row.tight'), sum = h('span.ell.small.mut.grow'), tag = h('b.mono.ell');
    const refresh = () => { tag.textContent = c.tag || '(no name)'; sum.textContent = sum.title = words(c); fill(st, state(c)) };
    ui.live.push(refresh); refresh();
    const parked = () => h('div.case-body', note('warn', `This case belongs to ${fmt.topo(c.topo)}, which is not chosen. It is left out of the run.`),
      h('div.row', btn('Choose the network again', () => P.setTopos([...P.s.topos, c.topo], c.topo), { cls: 'sm' }), btn('Remove the case', () => ui.drop(c), { cls: 'sm danger' })));
    return h('div.case', { class: on ? 'open' : '', dataset: { case: c.key } },
      h('button.case-head', { type: 'button', 'aria-expanded': String(on), onclick: () => open(c) }, h('i.dia'), tag, sum, st), on && (chosen(c) ? caseEditor(P, ui, c) : parked()));
  }
  const autoRow = n => h('div.case.line', h('i.dia.au'), h('b.nowrap', 'Automatic'), h('div.chips.grow',
    P.s.scenarios.slice(0, 14).map(i => h('span.chip.x', { title: (P.scen(i) || {}).title }, P.label(i),
      h('button', { type: 'button', 'aria-label': `remove the automatic ${P.label(i)}`, onclick: () => tick(P, ui, i, false) }, icon('x', 11)))),
    P.s.scenarios.length > 14 && h('span.dim.small', `and ${P.s.scenarios.length - 14} more`)), cases(n));
  /** BASE is in every run.  Without a fault it can also be the whole run. */
  const baseRow = n => {
    const alone = !anyFaults(P.s), box = alone && h('input', { type: 'checkbox', checked: P.s.base, onchange: e => { P.s.base = e.target.checked; P.changed('scenarios') } });
    return h('div.case.line', h('i.dia.no'), h('b.nowrap', 'BASE (no fault)'), h('span.small.mut.grow', alone ? 'normal operation with its background alarms' : 'the twin with which every fault case is compared'),
      alone && h('label.switch.small', box, 'run it alone'), cases(n));
  };
  const undo = () => h('div.case.line.undo', h('span.small.mut.grow', `The case ${gone.c.tag} is removed.`),
    btn('Undo', () => { P.s.cases.splice(gone.i, 0, gone.c); P.sel = gone.c.key; gone = null; P.changed('cases'); draw(true) }, { cls: 'sm' }),
    btn('', () => { gone = null; draw(true) }, { cls: 'ghost sm icon', icon: 'x', label: 'close this message' }));
  const ways = () => tabs({
    label: 'how to choose faults', value: ui.tab,
    items: [{ id: 'place', label: 'Place on the map', badge: own().length || undefined }, { id: 'auto', label: 'Automatic targets', badge: P.s.scenarios.length || undefined }],
    onChange: v => { ui.tab = v; ui.endPreview(); draw(true); const b = box.querySelector('[role=tab][aria-selected=true]'); if (b) b.focus({ preventScroll: true }) },
  });

  /** Draws everything when the structure changed, else only renews the texts. */
  function draw(force) {
    const now = JSON.stringify([P.s.base, P.s.cases.map(c => [c.key, c.topo, c.faults.map(f => f.key + f.target)]), P.s.topos, P.s.scenarios, P.sel, P.addTo, ...['model', 'realism_skip', 'p14_kind', 'fidelity', 'seeds'].map(P.get)]);
    if (!force && now === sig) { for (const f of ui.live) f(); return }
    sig = now; ui.live = [];
    const n = P.plan();
    keepFocus(el, () => {
      fill(list, baseRow(n.base),
        P.s.scenarios.length > 0 && autoRow(n.auto), P.s.cases.map(card), gone && undo());
      fill(box, P.place ? pick.box() : [ways(), ui.tab === 'place' ? palette(P, ui) : automatic(P, ui)]);
    });
  }

  /* ---------------------------------------------------------------- for the frame of the page */
  /** opens the case and puts the cursor into the field that is wrong */
  const goTo = (key, at) => () => {
    if (P.sel !== key) { P.sel = key; P.changed('sel'); draw(true) }
    const x = el.querySelector(`[data-at="${at}"] :is(input, select, button)`) || el.querySelector(`[data-case="${key}"] .case-head`);
    if (x) { x.scrollIntoView({ block: 'center' }); x.focus({ preventScroll: true }) }
  };
  return {
    id: 'faults', title: 'Faults', el, refresh: () => draw(false), changed: () => 0,
    cancel: pick.cancel, openCase: key => goTo(key, '')(), placeAt: (id, at) => ui.start(id, { at }),
    summary() { const a = P.s.scenarios.length, o = own().length; return [a && `${a === 1 ? P.label(P.s.scenarios[0]) : a + ' faults'} automatic`, o && `${o} placed`].filter(Boolean).join(', ') || (P.s.base ? 'BASE only' : 'none') },
    problems() {
      const out = [], left = P.s.cases.filter(c => !chosen(c));
      if (!anyFaults(P.s) && !P.s.base) out.push({ level: 'fail', text: 'Place a fault on the map, tick an automatic one, or run BASE alone.', focus: () => { const b = el.querySelector('.tile button'); if (b) b.focus() } });
      for (const i of P.s.scenarios) {
        const s = P.scen(i), why = s ? P.blocked(s) : `This simulator has no scenario ${i}.`, go = () => { ui.tab = 'auto'; draw(true); const r = box.querySelector(`[data-auto="${i}"] input`); if (r) r.focus() };
        if (why) out.push({ level: 'fail', text: `${P.label(i)}: ${why}`, focus: go });
      }
      for (const c of own()) out.push(...caseProblems(P, c).map(p => ({ ...p, focus: goTo(c.key, p.at) })));
      if (left.length) out.push({ level: 'warn', text: `${left.length === 1 ? `The case ${left[0].tag} is` : `${left.length} placed cases are`} left out: the network is not chosen.`, focus: goTo(left[0].key, '') });
      return out;
    },
    filter(q, only) { const was = ui.q; ui.q = q; box.hidden = only && !P.place; if (was !== q) draw(true); return only ? P.s.cases.length + P.s.scenarios.length > 0 : !q || anyFault(P, q) },
  };
}

/** Why a scenario cannot be used with the present model, or ''. */
export function blockedBy(P, s) {
  const step = s.step, skip = String(P.get('realism_skip') || P.meta.default_skip || '').split(',');
  if (s.needs_realism && P.get('model') === 'batch2') return 'Only the realism model has this fault.';
  return step && skip.includes(step) ? `This fault needs the realism step ${step}, which is switched off.` : '';
}
