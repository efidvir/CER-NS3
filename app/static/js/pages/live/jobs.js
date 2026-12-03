/* The parallel cases as lanes over real time, coloured by the stage of every case, and the list of all cases. */
import { fmt, DASH, state } from '../../core.js';
import { h, panel, pill, table, tip } from '../../ui.js';
import { gantt } from '../../charts.js';
import { STAGES, stageOf, caseName } from './words.js';

/** Order of work inside a case; the colour of a stage is the same in every lane.  Violet is Magneton on every page, so
    the colours close to it and to the amber of the root cause (--s7, --s4) stay out.  Every two stages that can follow each other
    pass the checks of the palette validator in both themes. */
const KINDS = [['sim', '--s1', 'ns-3'], ['writer', '--s3', 'writer'], ['validate', '--s2', 'check'], ['orig_alarms', '--q2', 'original alarms'], ['translator', '--q6', 'translator'], ['translator_orig', '--s6', 'translator 2'], ['archive', '--other', 'archive'], ['magneton', '--algo', 'Magneton']];
/** '2026-12-02 14:09:25' of the container's clock (UTC) as Unix seconds. */
const wall = s => s ? Date.parse(s.replace(' ', 'T') + 'Z') / 1000 : null;

/** Cases as intervals {row, t0, parts: [{kind, t0, t1}]}; the stages follow each other from the start of the case. */
function spans(cases, now) {
  const out = [];
  for (const c of cases) {
    const t0 = wall(c.started);
    if (t0 === null || Number.isNaN(t0)) continue;
    const parts = [];
    let t = t0;
    for (const [k, s] of Object.entries(c.stages_s || {})) {
      const kind = stageOf(k), last = parts[parts.length - 1];
      if (last && last.kind === kind) last.t1 += s; else parts.push({ kind, t0: t, t1: t + s });
      t += s;
    }
    if (c.state === 'running') { const a = Math.max(t, Math.min(c.stage_since ?? t, now)); parts.push({ kind: c.stage || 'sim', t0: a, t1: Math.max(now, a + .1), open: true }); t = now }
    if (parts.length) out.push({ c, t0, t1: t, parts });
  }
  return out.sort((a, b) => a.t0 - b.t0 || String(a.c.case_id).localeCompare(b.c.case_id));
}

/** '#2 / not ranked'; the same word twice would only make the column wide. */
const ranks = (w, o, u) => { const [a, b] = [fmt.rank(w, u), fmt.rank(o, u)]; return a === b && a === 'not ranked' ? 'not ranked (both)' : `${a} / ${b}` };
/** Simulated share of a running case. */
const part = x => h('div.meter', { role: 'progressbar', 'aria-label': 'simulated', 'aria-valuenow': Math.round(100 * x), 'aria-valuemin': 0, 'aria-valuemax': 100, title: fmt.pct(x) + ' simulated' }, h('i', { style: { width: 100 * x + '%' } }));

export function jobs({ onFocus, onFollow }) {
  const box = h('div.lanes'), sub = h('span.dim.small');
  const follow = h('button.btn.sm', { type: 'button', 'aria-pressed': 'true', onclick: () => onFollow() }, 'Follow the newest case');
  tip(follow, 'When the simulation of the shown case ends, the page moves on to the case that started last.');
  const lanes = panel({ title: 'Parallel cases', cls: 'jobs', bodyCls: 'lanes-body', actions: follow, body: box });
  lanes.querySelector('header h2').after(sub);
  const list = table({
    caption: 'cases of the experiment', key: r => r.case_id, rows: [], empty: 'The case list is being built.', height: '100%', onRow: r => onFocus(r.case_id),
    columns: [
      { key: 'case_id', label: 'Case', render: (v, r) => { const n = caseName(r); const sc = ((state.meta || {}).scenarios || []).find(x => x.id === r.scenario); return h('div.casename.ell', { title: `${v}\n${sc ? `${sc.label} ${sc.title}, ${r.target}` : 'no fault, background only'}` }, h('b', n.what), n.fid === 'high' && h('span.chip', 'high'), one ? null : h('span.dim.xs', n.topo)) } },
      { key: 'state', label: 'State', sort: (v, r) => ['running', 'failed', 'interrupted', 'waiting', 'done'].indexOf(v || 'waiting') * 100 + (r.sim ? r.sim.t / r.sim.sim_s : 0), render: (v, r) => v === 'running' ? h('div.runs', pill('running', STAGES[r.stage] || r.stage || 'starts'), r.stage === 'sim' && r.sim ? part(r.sim.t / r.sim.sim_s) : null) : v === 'failed' ? tip(pill('failed', STAGES[r.stage] ? 'failed: ' + STAGES[r.stage] : 'failed'), r.error || 'The log of the case says why.') : pill(v || 'waiting') },
      { key: 'total', label: 'Time', num: true, title: 'real time of all stages of the case', sort: (v, r) => Object.values(r.stages_s || {}).reduce((a, b) => a + b, 0) || null, render: (v, r) => { const s = Object.values(r.stages_s || {}).reduce((a, b) => a + b, 0); return s ? h('span.nowrap', { title: Object.entries(r.stages_s).map(([k, x]) => `${k} ${fmt.num(x, 1)} s`).join('\n') }, fmt.dur(s)) : DASH } },
      { key: 'rank', label: 'Rank (window / onset)', num: true, title: 'Magneton: place of the true root cause with the analysis window / with the 15 minutes after the fault start; not ranked = not in the answer', sort: (v, r) => ((r.ranks || {}).window || {}).magneton ?? null, render: (v, r) => { const a = r.ranks || {}, w = (a.window || {}).magneton, o = (a.onset || {}).magneton; return w === undefined && o === undefined || w === null && o === null ? DASH : h('span.num.nowrap', { title: answer ? `answer of Magneton: ${answer}` : null }, ranks(w, o, r.universe)) } }],
  });
  const cases = panel({ title: 'Cases', cls: 'cases', bodyCls: 'flush', body: list }), count = h('span.dim.small');
  cases.querySelector('header h2').after(count);
  let chart = null, sig = '', sigL = '', one = true, shown = null, answer = '';

  /** brings the shown case into view */
  const view = () => { const tr = list.querySelector('tr.sel'); if (tr) list.scrollTop = Math.max(0, Math.min(list.scrollTop, tr.offsetTop - 31), tr.offsetTop + tr.offsetHeight - list.clientHeight) };

  const sized = new ResizeObserver(view);          // the lanes and the events take their place after the first rows
  sized.observe(list);

  return {
    lanes, cases,
    /** Marks the shown case; with scroll it also comes into view. */
    select(id, scroll) { shown = id; list.select(id); if (scroll) view() },
    /** rows = rows of GET exp/<name> with the newest state of the stream; now = Unix seconds of the server;
        from = start of the last run: the lanes leave out what an earlier run has done; on = the page follows the newest case;
        answer = which run of Magneton the ranks come from */
    draw(r, now, { nJobs, running, from, follow: on, answer: a = '' }) {
      answer = a;
      follow.setAttribute('aria-pressed', String(on)); follow.classList.toggle('on', on); follow.hidden = !running;
      one = new Set(r.map(c => c.set + '/' + c.topo)).size < 2;
      const s = JSON.stringify(r.map(c => [c.case_id, c.state, c.stage, c.sim && c.stage === 'sim' && Math.round(200 * c.sim.t / c.sim.sim_s), c.stages_s, c.ranks, c.faults]).concat(answer));
      if (s !== sigL) {
        sigL = s;
        /* rows are drawn again: the keyboard focus stays on the same line */
        const a = document.activeElement, i = list.contains(a) && a.tagName === 'TR' ? a.sectionRowIndex : -1;
        list.set(r);
        list.select(shown);
        if (i >= 0 && list.querySelectorAll('tbody tr')[i]) list.querySelectorAll('tbody tr')[i].focus({ preventScroll: true });
        const n = k => r.filter(c => c.state === k).length;
        count.textContent = [`${n('done')} of ${r.length} done`, n('running') && n('running') + ' running', n('failed') && n('failed') + ' failed'].filter(Boolean).join(', ');
      }
      const every = spans(r, now), last = every.filter(x => x.t0 >= (wall(from) || 0) - 3), all = last.length ? last : every, k = JSON.stringify(all.map(x => [x.c.case_id, x.parts.length, x.c.state])) + (running ? Math.floor(now) : '');
      if (k === sig) return;
      sig = k;
      if (!all.length) { box.replaceChildren(h('p.dim.small', from ? 'No case has finished a stage yet.' : 'The lanes appear when the first case starts.')); chart = null; return }
      const zero = all[0].t0, ends = [], out = [];
      for (const x of all) {
        let i = ends.findIndex(e => e <= x.t0 + .5);
        if (i < 0) { i = ends.length; ends.push(0); out.push({ id: i, label: 'Lane ' + (i + 1), items: [] }) }
        ends[i] = x.t1;
        const n = caseName(x.c);
        out[i].items.push(...x.parts.map(p => ({ t0: p.t0 - zero, t1: p.open && running ? null : p.t1 - zero, kind: p.kind, id: x.c.case_id, label: p.kind === 'sim' ? n.what : '', tip: n.text })));
      }
      const used = new Set(out.flatMap(l => l.items.map(i => i.kind)));
      sub.textContent = `${running ? `${out.length} of ${nJobs || out.length} in use` : `${out.length} used`}, real time since ${fmt.utcClock(zero * 1000).slice(0, 5)} UTC`;
      const o = { lanes: out, kinds: KINDS.filter(([i]) => used.has(i)).map(([id, color, nm]) => ({ id, color, name: nm })), x0: 0, x1: Math.max(...all.map(x => x.t1)) - zero, now: running ? now - zero : undefined, laneH: out.length > 8 ? 13 : 17, maxHeight: 150 };
      if (chart && box.firstElementChild) chart.update(o);
      else { box.replaceChildren(); chart = gantt(box, { ...o, pack: false, tools: false, head: false, file: 'jobs', onClick: i => onFocus(i.id) }) }
    },
    destroy() { sized.disconnect(); if (chart) chart.destroy() },
  };
}
