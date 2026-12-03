/* Tab "Magneton": which answer is shown (run, input, symptom model, compared run), how the method got there, the ranking with its
   evidence and the distance from the true root, the diagnoses, and the form that runs Magneton again. */
import { fmt, link, DASH } from '../../core.js';
import { h, fill, icon, note, pill, seg, table, tip, fold, kv, emptyState } from '../../ui.js';
import { ARMS, BUILTIN, armTitle, judge, plural, protoText, protoTitle, rankText, runTitle, statusText, ties, whyEmpty } from './words.js';
import { rerunForm } from './rerun.js';

const MAX_DIAGNOSES = 12;

/** Numbers that the adapter writes into the notes of a result; what is not there stays null. */
function readNotes(t) {
  const n = rx => { const m = rx.exec(t || ''); return m ? +m[1] : null };
  return {
    used: n(/symptoms used (\d+)/), clears: n(/clears (\d+)/), unknown: n(/unmodelled (\d+)/), off: n(/off-path (\d+)/), lost: n(/no-location (\d+)/),
    covered: n(/path coverage (\d+)\//), sites: n(/path coverage \d+\/(\d+)/), error: n(/max component error (\d+(?:\.\d+)?)/),
    conflicts: /no conflicts/.test(t || '') ? 0 : n(/(\d+) conflicts/), diagnoses: /no minimal hitting set/.test(t || '') ? 0 : n(/(\d+) minimal diagnoses/),
    search: (/search ([\w=]+)/.exec(t || '') || [])[1] || null,
  };
}
/** 0.9984, <0.0001, 0 */
const scoreText = v => v > 0 && v < .0001 ? '<0.0001' : v ? v.toFixed(4) : v === 0 ? '0' : DASH;
const words = l => (l || []).map(x => x.replace(/_/g, ' ')).join(', ');
const score = m => m.status === 'ok' ? m.rank : Infinity;

/** map = mapView() of the same case */
export function magnetonTab(s, map) {
  const el = h('div.stack.lg'), pick = h('div.an-answer'), verdict = h('div'), steps = h('div.an-funnel'), rank = h('div'), diag = h('div'), foot = h('div');
  const form = rerunForm(s.name, { row: () => s.data && s.data.case, shown: () => s.run, done: finished });
  const again = fold('Run Magneton again', form.el);
  let tb = null;
  again.classList.add('an-again');
  again.addEventListener('toggle', () => { if (again.open) form.open() });
  el.append(pick, verdict, steps, again, rank, diag, foot);

  /** A run has ended: show its answer, compared with the one that was in view. */
  async function finished(run, before) {
    await s.reload();
    s.setAnswer({ run, cmp: before === run ? BUILTIN : before });
    const a = s.find(before), b = s.find(run);
    if (!b) return { kind: 'ok', text: `${run} is done. It has no result for this case.` };
    if (!a || !s.data.label.scoreable) return { kind: 'ok', text: `${run} is done and shown on the map.` };
    const t = m => m.status !== 'ok' ? 'no answer' : m.rank > m.universe ? 'not ranked' : 'place ' + m.rank;
    return { kind: score(b) > score(a) ? 'warn' : 'ok', text: `${run} is done and shown on the map. True root cause: ${t(a)} in ${runTitle(before)}, ${t(b)} now.` };
  }

  /* ---------- which answer */
  function picker() {
    const select = (label, list, value, on) => h('label.an-pick', h('span.dim.xs', label),
      h('select', { onchange: e => on(e.target.value) }, list.map(([v, t]) => h('option', { value: v, selected: v === value }, t))));
    const choice = (label, value, items, on) => h('div.an-pick', h('span.dim.xs', label), seg({ label, value, items, onChange: on }));
    const runs = s.runs().map(r => [r, runTitle(r)]);
    fill(pick, select('Answer of', runs, s.run, run => s.setAnswer({ run })),
      choice('Input', s.proto, s.protocols().map(p => ({ value: p, label: protoTitle(p), title: protoText(p, s.data.times) })), proto => s.setAnswer({ proto })),
      choice('Symptom model', s.arm, s.arms().map(a => ({ value: a, label: armTitle(a), title: (ARMS[a] || {}).text })), arm => s.setAnswer({ arm })),
      runs.length > 1 && select('Compare with', [['', 'nothing'], ...runs.filter(r => r[0] !== s.run)], s.cmp || '', v => s.setAnswer({ cmp: v || null })));
  }

  /* ---------- from the alarms to the sites, in four numbers */
  function funnel(m) {
    const n = readNotes(m.notes), o = m.options || {}, limit = o.tau !== undefined && o.conflict_gate !== 'strict' ? `tau ${o.tau}` : 'error 1';
    const step = (v, one, many, ...why) => tip(h('div.an-step', { tabindex: 0 }, h('b.num', fmt.int(v)), h('span', v === 1 ? one : many)), why.filter(Boolean).join(' '));
    const all = n.used === null ? null : n.used + n.clears + n.unknown + n.off + n.lost;
    const parts = [
      all !== null && tip(h('button.an-step', { type: 'button', onclick: () => s.setTime('input') }, h('b.num', fmt.int(all)), h('span', 'in the input')), `All alarms of the input file, ${protoTitle(m.protocol)}. A click shows them on the map and in the tab Alarms.`),
      step(n.used, 'alarm used', 'alarms used', 'Alarms that the symptom model turns into an error between 0 and 1. For most of them the duration decides: up to 60 s counts 0, from 15 minutes on 1.',
        n.clears && `${fmt.int(n.clears)} more only clear an alarm and are left out.`, n.unknown && `${fmt.int(n.unknown)} have a type the model does not know.`,
        n.off && `${fmt.int(n.off)} lie off the service paths.`, n.lost && `${fmt.int(n.lost)} name no site.`),
      step(n.conflicts, 'conflict', 'conflicts', `Sites whose mean error reaches the limit (${limit}). Each one must be explained by a site on the service paths that lead to it.`,
        n.error !== null && `The largest error of a site is ${n.error}.`),
      step(n.diagnoses ?? (m.status === 'ok' ? m.n_diagnoses : null), 'diagnosis', 'diagnoses', 'Minimal sets of sites: together they explain every conflict, and none of them can be left out.',
        n.search && `Search: ${n.search.replace('=', ' ')}.`),
      step(m.ranking.length, 'site ranked', 'sites ranked', `Sites that a diagnosis names, of ${fmt.int(m.universe)} in the network.`,
        n.covered !== null && `${n.covered} of ${n.sites} sites lie on a service path.`)].filter(Boolean);
    fill(steps, parts.flatMap((p, i) => i ? [icon('next', 14), p] : [p]));
  }

  /* ---------- ranking */
  function evidence(v, r) {
    const e = r.evidence || {}, small = (text, why) => h('span', { title: why }, text);
    const own = !e.alarm_count ? 'no alarm of its own' : `${plural(e.alarm_count, 'alarm')}: ${words(e.alarm_types) || DASH}`;
    return h('div.an-ev', h('div', e.alarm_count === undefined ? DASH : own), h('div.dim.xs',
      e.error !== undefined && small('error ' + fmt.num(e.error, 3), 'mean error of its alarms, 0 to 1'),
      e.discount_factor !== undefined && small('position ' + fmt.num(e.discount_factor, 3), 'factor from the place of the site on the service paths, relative to the sites with alarms'),
      e.n_diagnoses !== undefined && small('in ' + plural(e.n_diagnoses, 'diagnosis', 'diagnoses'), 'number of diagnoses that name the site')));
  }
  function ranking(m, old) {
    const roots = new Set(s.data.label.root_nodes), before = new Map((old ? old.ranking : []).map(r => [r.node, r.rank]));
    const rows = m.ranking.map(r => ({
      ...r, tied: ties(m, r).length, key: r.node ?? 'x' + r.site, root: roots.has(r.node), hop: r.node === null ? null : s.hops(r.node), was: before.get(r.node) ?? null, n: (r.evidence || {}).alarm_count,
    }));
    const move = r => {
      if (r.was === null || r.was === r.rank) return h('span.dim', r.was === null ? 'new' : 'same');
      return r.rank < r.was ? h('span.an-up.nowrap', 'up from ' + r.was) : h('span.an-down.nowrap', 'down from ' + r.was);
    };
    tb = table({
      caption: "Magneton's ranking", rows, key: r => r.key, height: '360px', wrap: true, sort: { key: 'rank' }, empty: 'Magneton names no site.',
      selected: s.sel ? s.sel.node : undefined, onRow: r => r.node !== null && s.select({ node: r.node }, 'magneton'),
      columns: [
        { key: 'rank', label: '#', num: true, title: 'a place with = shares its score with other sites: their order is the order of the site numbers',
          render: (v, r) => h('span.nowrap', { title: r.tied ? `same score as ${plural(r.tied, 'other site')}` : null }, h('span.an-rank', { class: v === 1 ? 'first' : '' }, v), r.tied > 0 && ' =') },
        { key: 'name', label: 'Site', render: (v, r) => h('span.an-site', r.root && tip(h('span.an-root', { tabindex: 0, role: 'img', 'aria-label': 'true root cause' }, icon('diamond', 13)), 'true root cause'), h('span', v)) },
        old && { key: 'was', label: 'Change', title: 'against ' + runTitle(old.run), sort: v => v ?? 1e9, render: (v, r) => move(r) },
        { key: 'score', label: 'Score', num: true, title: 'sum of the probabilities of the diagnoses that name the site',
          render: v => h('span.an-score', h('span', v > 0 && h('i', { style: { width: Math.max(1, 46 * Math.min(1, v)) + 'px' } })), h('span.num', scoreText(v))) },
        { key: 'hop', label: 'Hops', num: true, title: 'links between this site and the nearest true root', fmt: fmt.int },
        { key: 'n', label: 'Evidence', title: 'sorted by the number of alarms that entered the error of the site', render: evidence },
      ].filter(Boolean),
    });
    map.follow(tb, r => r.node);
    const left = s.data.label.scoreable ? [...roots].filter(n => !rows.some(r => r.node === n)) : [];
    fill(rank, h('h3', 'Ranking'), tb, left.length > 0 && h('div.an-left', icon('diamond', 13),
      h('span', rows.some(r => r.root) ? 'Also a true root, not ranked: ' : 'True root, not ranked: '),
      left.map(n => h('button.chip', { type: 'button', onclick: () => s.select({ node: n }, 'magneton') }, s.nodeName(n)))));
  }

  /* ---------- diagnoses */
  function diagnoses(m) {
    if (!m.diagnoses.length) return fill(diag);
    const roots = s.data.label.root_nodes, show = d => () => map.pulse(d.components);
    const site = (n, name) => h('button.chip', { type: 'button', disabled: n === null, class: roots.includes(n) ? 'an-true' : '', onclick: () => s.select({ node: n }, 'magneton') },
      roots.includes(n) && icon('diamond', 11), name);
    const row = d => h('div.an-d', { onpointerenter: show(d), onfocusin: show(d) },
      h('span.num.an-p', fmt.pct(d.probability, d.probability > 0 && d.probability < .1 ? 2 : 0)), h('div.chips', d.components.map((n, i) => site(n, d.names[i]))));
    fill(diag, h('h3', `Diagnoses (${fmt.int(m.n_diagnoses)})`),
      h('p.small.mut', 'Each line is one set of sites that together explain every conflict. Pointing at a line shows its sites on the map.'),
      h('div.an-diag', m.diagnoses.slice(0, MAX_DIAGNOSES).map(row)),
      m.n_diagnoses > MAX_DIAGNOSES && h('span.dim.small', `The ${MAX_DIAGNOSES} most probable of ${fmt.int(m.n_diagnoses)} are shown; the result file has all.`));
  }

  /* ---------- all of it */
  function draw() {
    if (!s.data) return;
    const st = s.caseState(), m = s.answer(), late = s.data.outdated || [];
    again.hidden = st !== 'done';
    form.update();
    for (const x of [pick, steps, rank, diag, foot]) fill(x);
    if (!s.answers().length) {
      const text = st === 'done' ? 'Run it below on this finished case.' : whyEmpty(st) + ' Magneton is its last stage.';
      return fill(verdict, emptyState({ icon: 'target', title: 'Magneton has not answered yet', text }));
    }
    picker();
    if (!m) return fill(verdict, note('info', 'This run has no result for the chosen input and symptom model.'));
    const old = s.compared(), j = judge(m, s.data.label, s.data.truth, s.data.times), a = old && score(old), b = score(m);
    fill(verdict, late.length > 0 && note('warn', `${late.map(runTitle).join(', ')} answered an earlier simulation of this case. Run Magneton again to see its answer to this one.`),
      h('div.row', pill({ ok: 'ok', warn: 'warn', fail: 'fail' }[j.st] || 'info', j.word), h('span', j.text)), j.tip && h('p.small.mut', j.tip),
      old && h('div.row.an-cmp', icon('refresh', 14), h('span', `${runTitle(old.run)}: ${rankText(old)}. ${runTitle(m.run)}: ${rankText(m)}.`),
        s.data.label.scoreable && pill(b < a ? 'ok' : b > a ? 'fail' : 'info', b < a ? 'better' : b > a ? 'worse' : 'same place')),
      h('p.small.mut', protoText(m.protocol, s.data.times)),
      m.status !== 'ok' && m.status !== 'degenerate' && m.notes && note('fail', h('p.mono.wrap-any', m.notes)));
    funnel(m); ranking(m, old); diagnoses(m);
    const opts = Object.entries(m.options || {}).filter(([, v]) => v !== null && v !== undefined).map(([k, v]) => [k.replace(/_/g, ' '), typeof v === 'number' ? fmt.num(v, 4) : String(v)]);
    fill(foot, fold('Version, options and notes of this answer', kv([
      ['Version', m.version === 'builtin' ? 'built-in' : h('a', { href: link('algorithms', { v: m.version }) }, m.version)], ['Run time', fmt.num(m.runtime_s, 2) + ' s'],
      ['Status', [m.status, statusText(m)].filter(Boolean).join(': ')], ...opts, ['Notes', m.notes]])));
  }
  s.on('case', draw); s.on('answer', draw);
  s.on('sel', from => { if (tb && from !== 'magneton') tb.select(s.sel ? s.sel.node : undefined) });
  draw();
  return {
    el,
    /** opens the form, for the button at the top of the page */
    again() { again.open = true; form.open(); again.scrollIntoView({ block: 'nearest' }); form.focus() },
    update: () => form.update(), destroy: () => form.destroy(),
  };
}
