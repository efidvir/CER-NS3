/* Analyse (DESIGN.md 9.4): the generated data on the map, Magneton's answer on the same map, and all cases of the
   experiment at a glance.  Two views: "One case" (analyse/one.js) and "All cases" (analyse/all.js).
   Address: #/exp/<name>/analyse?view=all|case&case=&run=&cmp=&proto=&arm=&t=<seconds|input>&tab= */
import { bus, link, parseHash, state } from '../core.js';
import { h, fill, emptyState, linkBtn, note, seg, fileLink } from '../ui.js';
import { allCases } from './analyse/all.js';
import { oneCase } from './analyse/one.js';
import { plural } from './analyse/words.js';

/** the case to open first: a finished fault case, else any finished one, else one that runs, else the first with a fault */
function firstCase(all) {
  const tests = [c => c.state === 'done' && c.faults, c => c.state === 'done', c => c.state === 'running' && c.faults, c => c.faults, () => true];
  return tests.map(t => all.find(t)).find(Boolean).case_id;
}

/** An experiment without a case list: it is being made, or it failed. */
function empty(el, name, e) {
  const c = (e.stages || {}).cases || {}, text = c.state === 'running' ? 'The case list is being made.' : 'This experiment has no case list.';
  fill(el, c.state === 'failed' && note('fail', h('p', `The case list could not be made: ${c.error || 'see the log'}`), fileLink({ root: 'exp:' + name, path: 'logs/stage_cases.log' })),
    emptyState({ icon: 'wave', title: 'Nothing to analyse yet', text, action: linkBtn('Open the check', link(['exp', name, 'check']), { cls: 'pri' }) }));
  return { update(x) { if (x.cases.length) bus.emit('reload') } };
}

export default {
  id: 'analyse', title: 'Analyse',
  async mount(el, { name, params }) {
    const all = state.exp.cases, head = h('div.an-bar'), host = h('div.an-host');
    el.classList.add('pg-analyse');
    if (!all.length) return empty(el, name, state.exp);
    /* one fault case has no overview: it opens directly */
    let view = params.view || (params.case || all.filter(c => c.faults).length < 2 ? 'case' : 'all'), cur = null, last = params.case || null;
    const sw = seg({ label: 'view', value: view, items: [{ value: 'all', label: 'All cases' }, { value: 'case', label: 'One case' }], onChange: v => show(v, {}) });
    el.append(head, host);

    /** A new entry in the history, so that the back button of the browser leads to the view before. */
    const address = x => { const r = parseHash(); history.pushState(null, '', link(r.parts, { ...r.q, ...x })) };
    /** change: what is new in the address; null = the page has just been opened with its address */
    function show(v, change) {
      view = v;
      sw.set(v);
      if (cur) cur.destroy();
      if (!all.some(c => c.case_id === last)) last = firstCase(all);
      if (change) address(v === 'all' ? { view: v, case: null, t: null, cmp: null } : { view: v, case: last, ...change });
      const q = parseHash().q;
      el.classList.toggle('an-fill', v === 'case');
      if (v === 'all') {
        cur = allCases(name, q, { show: (cid, x) => { last = cid; show('case', x) } });
        fill(head, sw, h('span.mut.small', `${plural(all.length, 'case')} on ${plural(state.exp.config.topos.length, 'network')}`));
      } else {
        cur = oneCase(name, q, { onCase: cid => { if (cid !== last) { last = cid; address({ case: cid, t: null }) } } });
        fill(head, sw, cur.bar);
        cur.open(last);
      }
      fill(host, cur.el);
    }
    show(view, null);
    return { update: x => cur.update(x), unmount: () => cur.destroy() };
  },
};
