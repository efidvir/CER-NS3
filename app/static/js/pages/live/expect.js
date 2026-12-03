/* Beside the events: the alarm types that the scenario of the fault should raise, and how many have come until the shown second
   (signature of the catalogue, DESIGN.md 4.1).
     a finished case with a finished BASE case beside it: the alarms that BASE does not have, as on the page Analyse
     every other case: all alarms of these types at the root and affected sites, background included, and the list says so */
import { api, exp, state } from '../../core.js';
import { h, fill, pill, help } from '../../ui.js';
import { alarmInfo, clock, plural } from './words.js';

const PAGE = 20000;

export function expect({ name, onChange }) {
  const el = h('div.expect');
  /* own = the alarms beyond BASE of case `own.id`, {t: sorted times, title}, null while they are unknown */
  let sig = '', own = { id: null, rows: null };

  /** Asks once for each finished case with a twin. */
  async function load(id) {
    const mine = own = { id, rows: null };
    try {
      const rows = [];
      for (let total = 1; rows.length < total;) {
        const d = await api.get(exp(name) + '/events', { case: id, fault: 1, offset: rows.length, limit: PAGE });
        if (own !== mine) return;
        total = d.total;
        if (!d.rows.length) break;
        for (const r of d.rows) rows.push({ t: r.t, title: r.title });
      }
      mine.rows = rows;
      onChange();
    } catch (e) { /* the counts with background stay */ }
  }

  return {
    el,
    /** truth = list of Truth (DESIGN.md 4.2) of the shown case; row = its row, info = GET case or null */
    draw(m, say, t, truth, row, info) {
      const A = m.alarms, hasFault = !!row.faults, twin = hasFault && row.state === 'done' && !!info && !!info.have.base_twin;
      if (!twin) own = { id: null, rows: null }; else if (own.id !== row.case_id) load(row.case_id);
      const caused = own.rows, all = new Map(), parts = [];
      if (caused) for (const r of caused) if (r.t <= t) all.set(r.title, (all.get(r.title) || 0) + 1);
      for (const x of truth) {
        const s = (state.meta.scenarios || []).find(y => y.id === x.id);
        if (!s) continue;
        const at = new Set([...x.root_nodes || [], ...x.affected_nodes || [], ...(x.root_links || []).flatMap(l => l.split('-').map(Number))]), per = new Map(), seen = caused ? all : new Map();
        if (!caused) {
          for (let i = 0; i < A.n; i++) if (A.t0[i] >= x.t0 && A.t0[i] <= t && (!at.size || at.has(A.ne[i]))) per.set(A.key[i], (per.get(A.key[i]) || 0) + 1);
          for (const [k, n] of per) { const a = alarmInfo(m.keys.list[k], say.style).title; seen.set(a, (seen.get(a) || 0) + n) }
        }
        parts.push({ x, s, sites: at.size, rows: (s.signature || []).map(a => [a, seen.get(a) || 0]) });
      }
      const k = JSON.stringify([hasFault, twin, !!caused, parts.map(p => [p.x.spec, p.rows, t >= p.x.t0, p.sites])]);
      if (k === sig) return;
      sig = k;
      const where = p => t < p.x.t0 ? `starts at ${clock(p.x.t0)}` : caused ? `until ${clock(t)}, at all sites` : `since ${clock(p.x.t0)}${p.sites ? ` at ${plural(p.sites, 'root or affected site')}` : ''}, background included`;
      fill(el, h('div.row', h('h3', caused ? 'Alarms of the fault' : 'Alarm types of the fault'), parts.length > 0 && help(caused ? `Alarms that the BASE case (no fault) does not have, as on the page Analyse.${parts.length > 1 ? ' The faults of this case are counted together.' : ''}` : 'Background alarms of the same type count here too, so a number does not prove the fault. The separation needs the finished case and its finished BASE case (no fault); then this list shows it by itself.')),
        !parts.length && h('p.small.mut', hasFault ? 'The expected alarms of this fault are not known.' : 'This case has no fault: every alarm here is background.'), parts.map(p => h('div.stack.tight',
          h('div.row', pill('truth', p.x.label), h('b', p.s.title)), h('span.dim.xs', where(p)),
          p.rows.length ? p.rows.map(([a, n]) => h('div.exp', { class: !n ? '' : caused ? 'caused' : 'seen', title: n ? (caused ? `${plural(n, 'alarm')} of the fault` : `${plural(n, 'alarm')} at these sites, background included`) : 'none so far' }, h('i'), h('span', a), h('b.num', n || ''))) : h('p.small', 'This fault raises no alarm of its own. It shows in the 15-minute measurements: traffic and errored seconds.'), p.s.signature_note && h('p.dim.xs', p.s.signature_note))));
    },
  };
}
