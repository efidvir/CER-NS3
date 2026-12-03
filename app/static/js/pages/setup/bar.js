/* The bar below the form: is it valid, how many cases, how long, what is wrong (a click opens the field), the name of the run
   and the button that creates it. */
import { fmt, DASH } from '../../core.js';
import { h, fill, btn, field, icon, menu, pill, tip } from '../../ui.js';
import { NAME, about, given } from './model.js';

const some = (n, one, many = one + 's') => `${fmt.int(n)} ${n === 1 ? one : many}`;

export function verdictBar(P) {
  const nameError = x => !x ? 'Give the run a name.' : !NAME.test(x) ? 'Use letters, digits, _ and -, up to 51 characters.' : P.taken.has(x) ? 'A run with this name exists.' : '';
  const state = h('div.verdict'), figs = h('div.figs'), list = h('div.probs', { role: 'status', 'aria-label': 'problems of the form' });
  const name = field({ key: 'name', label: 'Name of the run', type: 'text', default: '', required: true, check: x => nameError(x) }, P.s.name, v => { P.s.name = v; P.s.auto = !v; P.changed('name') });
  const create = btn('Create and check', () => P.create(), { cls: 'pri go', icon: 'check', title: 'Builds the case list, lets the simulator check every fault and opens the check page. Nothing is simulated yet.' });
  const el = h('section.setupbar.panel', { 'aria-label': 'verdict of the form' }, state, figs, list, h('div.send', name.el, create));
  name.el.querySelector('.lab').append(h('span.sp'), h('button.auto', { type: 'button', title: 'let the page find a name from the settings', onclick: () => { P.s.auto = true; P.changed('name') } }, 'auto'));

  const fig = (value, label, text) => tip(h('div.fig', { tabindex: 0 }, h('b', value), h('span', label)), text);
  function draw(problems, plan, est) {
    const bad = problems.filter(p => p.level === 'fail'), warn = problems.length - bad.length;
    fill(state, bad.length ? pill('fail', some(bad.length, 'problem')) : warn ? pill('warn', `ready, ${some(warn, 'warning')}`) : pill('pass', 'ready'));
    const where = P.s.topos.length, wall = est.wall === null || !plan.total ? null : est.wall, parts = [`${some(plan.base, 'case')} BASE (no fault)`,
      plan.auto && `${some(plan.auto, 'automatic fault case')} (a network without a suitable place is left out)`,
      plan.own && some(plan.own, 'case') + ' placed by hand', plan.seeds > 1 && `${plan.seeds} seeds each`, plan.fidelities.join(' and ') + ' fidelity'].filter(Boolean);
    fill(figs, fig(fmt.int(plan.total), plan.total === 1 ? 'case' : 'cases', parts.join('\n')),
      fig(fmt.int(where), where === 1 ? 'network' : 'networks', P.s.topos.slice(0, 8).map(fmt.topo).join('\n') || 'none chosen'),
      plan.total && given(est.prepare) ? fig('~ ' + about(est.prepare), 'case list', 'Time before the check: the simulator loads every network, the fault places are chosen and every fault is tried.') : null,
      fig(wall === null ? DASH : '~ ' + about(wall), `run, ${est.jobs} parallel`, [est.basis, wall !== null && `${fmt.dur(est.serial)} of work on ${some(est.jobs, 'parallel case')}.`, given(est.disk) && `Disk: about ${fmt.bytes(est.disk * 1e6)}.`, ...(est.notes || [])].filter(Boolean).join('\n')));
    figs.classList.toggle('loading', !!est.old);
    fill(list, problems.slice(0, problems.length > 3 ? 2 : 3).map(p => h('button.prob', { type: 'button', class: p.level, title: p.text, onclick: () => P.fix(p) }, icon(p.level === 'fail' ? 'x' : 'warn', 13), h('span.ell', p.text))),
      problems.length > 3 && h('button.prob.more', { type: 'button', onclick: e => menu(e.currentTarget, problems.slice(2).map(p => ({ label: p.text, run: () => P.fix(p) }))) }, icon('more', 13), `${problems.length - 2} more`));
    list.hidden = !problems.length;
    if (name.value() !== P.s.name && (!name.el.contains(document.activeElement) || document.activeElement.classList.contains('auto'))) name.set(P.s.name);
    name.el.classList.toggle('isauto', !!P.s.auto);
  }
  const focusName = () => { const i = name.el.querySelector('input'); i.focus(); i.select() };
  return {
    el, draw, focusName, problems: () => { const e = nameError(P.s.name); return e ? [{ level: 'fail', text: e, focus: focusName }] : [] },
    busy: on => { create.disabled = on; fill(create, on ? h('span.spinner') : icon('check', 15), on ? 'Creating' : 'Create and check') },
  };
}
