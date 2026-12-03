/* View "All cases": how often Magneton found the true root cause, with counts and intervals, the rank matrix, the ranks per
   scenario, two runs compared, the time of the stages and the format check.  One row of filters scopes everything. */
import { api, caseLabel, caseParts, exp, fmt, link, setQuery, state, DASH } from '../../core.js';
import { h, fill, btn, codeView, emptyState, fileLink, fold, help, linkBtn, modal, note, panel, pill, seg, spinner, table } from '../../ui.js';
import { bars, heatmap, segbar } from '../../charts.js';
import { ARMS, BUILTIN, CLASSES, armTitle, classOf, intervalText, jobTitle, ownRun, plural, protoText, protoTitle, rankText, runTitle, shareText, stageTitle } from './words.js';
import { experimentData } from './data.js';
import { rerunForm } from './rerun.js';

/** the classes of the matrix have the names and colours of the panel beside it */
const RANK_CLASSES = [['r1', 1], ['r3', 3], ['r10', 10], ['rx', 1e9]].map(([id, to]) => { const { label, color } = CLASSES.find(c => c.id === id); return { to, label, color } });
const KS = [1, 3, 10];
const sum = l => l.reduce((a, b) => a + b, 0);
/** the two protocols that stand side by side: both with or both without the original alarm codes */
const twins = p => p.endsWith('_orig') ? ['window_orig', 'onset_orig'] : ['window', 'onset'];
const better = v => h('span', { class: v ? 'an-up' : 'dim' }, v), worse = v => h('span', { class: v ? 'an-down' : 'dim' }, v);

/** q = query of the address, show(case id, {run, proto, arm, cmp}) opens one case; returns {el, update, destroy} */
export function allCases(name, q, { show }) {
  const el = h('div.stack.lg'), tell = h('div.stack'), filters = h('div.an-filter'), tops = h('div.cols.cols-2'), matrixBox = h('div'), scenarioBox = h('div');
  const pair = h('div.an-pair', matrixBox, scenarioBox), compareBox = h('div.stack'), costs = h('div.cols.cols-2'), list = h('div');
  const whole = experimentData(name), root = 'exp:' + name, charts = new Map();
  let want = { run: q.run || ownRun(), protocol: q.proto || 'window', arm: q.arm || 'magneton' }, pairs = { a: null, b: null };
  let m = null, both = null, counts = null, defaults = null, seq = 0;
  const form = rerunForm(name, { shown: () => m.run, done: finished }), again = fold('Run Magneton again on all finished cases', form.el);
  again.classList.add('an-again');
  again.addEventListener('toggle', () => { if (again.open) form.open() });
  compareBox.append(h('div'), again);
  el.append(tell, filters, tops, pair, compareBox, costs, list, panel({ title: 'Dataset and reports', body: whole.el }));
  /** the answer in view as the address names it; a case opens with the same one */
  const query = () => ({ run: want.run, proto: want.protocol, arm: want.arm === 'magneton' ? null : want.arm });
  const open = (cid, x) => show(cid, { ...query(), cmp: null, ...x });
  /** one chart per name; a new one replaces the old one */
  const chart = (k, c) => { if (charts.has(k)) charts.get(k).destroy(); charts.set(k, c) };

  for (const x of [filters, tops, pair, compareBox, costs, list]) x.hidden = true;      // until there is something to show

  /* ---------- data */
  async function load() {
    const my = ++seq, base = exp(name) + '/matrix';
    if (!m) fill(tell, spinner('reading the results'));
    /* a run, protocol or arm that this experiment does not have: take its defaults */
    const now = await api.get(base, want).catch(() => api.get(base)), two = { [now.protocol]: now };
    for (const p of twins(now.protocol)) if (now.protocols.includes(p) && !two[p]) two[p] = await api.get(base, { run: now.run, protocol: p, arm: now.arm });
    const c = await api.get(exp(name) + '/summary');
    if (my !== seq) return;
    m = now; both = two; counts = c;
    want = { run: m.run, protocol: m.protocol, arm: m.arm };
    setQuery(query());
    draw();
    if (c.pending) setTimeout(() => { if (my === seq) load().catch(() => {}) }, 2500);
  }
  const reload = () => load().catch(e => fill(tell, note('fail', h('p', e.message), btn('Try again', reload, { cls: 'sm', icon: 'refresh' })))).finally(() => el.classList.remove('loading'));
  function choose(x) {
    Object.assign(want, x);
    el.classList.add('loading');
    return reload();
  }
  async function finished(run, before) {
    pairs = { a: before === run ? BUILTIN : before, b: run };
    await choose({ run });
    const o = both[m.protocol].overall;
    return { kind: 'ok', text: `${run} is done: top 1 ${shareText(o.top1)}. All numbers on this page now show it; the comparison with ${runTitle(pairs.a)} is above.` };
  }

  /* ---------- what is shown */
  function draw() {
    const st = counts.states, n = state.exp.cases.length, done = st.done || 0, live = (state.exp.stages.run || {}).state === 'running', late = (m.outdated || []).length > 0;
    const parts = [`${done} of ${plural(n, 'case')} finished`, st.failed && `${st.failed} failed`, st.running && `${st.running} running`].filter(Boolean).join(', ');
    const watch = live && linkBtn('Watch live', link(['exp', name, 'live']), { cls: 'sm', icon: 'wave' });
    fill(tell, !done ? nothing() : done < n && note(st.failed ? 'warn' : 'info', h('div.row', h('span', `${parts}. The numbers below count the finished ones.`), watch)),
      done > 0 && !m.cells.length && !late && note('info', 'No finished case has a fault with a root cause, so there is nothing to score. The cases themselves open from the list below.'),
      done > 0 && aboutRun(done));
    for (const x of [tops, pair]) x.hidden = !m.cells.length;
    for (const x of [filters, compareBox]) x.hidden = !m.cells.length && !late;        // another run can have answers of the last simulation
    if (!filters.hidden) drawFilters();
    pair.classList.toggle('two', m.scenarios.length <= 5);
    costs.hidden = !done;
    list.hidden = false;
    if (m.cells.length) { drawTops(); drawMatrix(); drawScenarios(); compare() }
    if (done) { drawTimes(); drawChecks() }
    drawCases();
    whole.update();
    form.update();
  }
  /** Cases that were simulated again after this run of Magneton: their answers are left out. */
  const old = (run, ids) => (ids || []).length > 0 && note('warn', `${runTitle(run)} answered ${plural(ids.length, 'case')} before the last simulation of ${ids.length === 1 ? 'it' : 'them'}; ${ids.length === 1 ? 'that answer is' : 'those answers are'} left out. Run Magneton again to bring ${ids.length === 1 ? 'it' : 'them'} back.`);
  /** What limits the numbers of the chosen run: a part of the cases only, or crashes. */
  function aboutRun(done) {
    const r = state.exp.magneton_runs.find(x => x.run === m.run);
    if (!r) return null;
    return [old(m.run, m.outdated), r.n_cases < done && note('info', `${r.run} covers ${r.n_cases} of ${plural(done, 'finished case')}; the numbers below count these only.`),
      r.n_crashes > 0 && note('fail', h('p', `${r.run}: ${plural(r.n_crashes, 'result')} of ${plural(r.n_cases, 'case')} ended with an error, the first: ${r.crashes[0].error}`),
        linkBtn('Open the version', link('algorithms', { v: r.version }), { cls: 'sm' }))];
  }
  function nothing() {
    const e = state.exp, st = e.stages || {}, live = (st.run || {}).state === 'running', failed = Object.keys(st).find(k => st[k].state === 'failed'), bad = e.cases.filter(c => c.state === 'failed');
    const go = (text, page, icon, cls = 'pri') => linkBtn(text, link(['exp', name, page]), { cls, icon });
    if (live) return emptyState({ icon: 'wave', title: 'The first case is still running', text: 'Results appear here as soon as a case ends.', action: go('Watch live', 'live', 'wave') });
    if (bad.length) {
      const row = c => h('div.row', h('span.small', `${caseLabel(c)}: ${c.error || 'no message'}`), fileLink({ root, path: `logs/${c.case_id.replace(/\//g, '__')}.log` }));
      return note('fail', h('p', `${bad.length} of ${plural(e.cases.length, 'case')} failed, none finished.`), bad.slice(0, 6).map(row), h('p', go('Check and run again', 'check', 'play', 'sm')));
    }
    if (failed) return note('fail', h('p', `${jobTitle(failed)} failed: ${st[failed].error || 'see its log'}`), fileLink({ root, path: `logs/stage_${failed}.log` }));
    const busy = Object.keys(st).find(k => st[k].state === 'running');
    return emptyState({ icon: 'wave', title: 'No finished case yet', text: busy ? `${jobTitle(busy)} is running. After the run this page shows what the fault caused and what Magneton answered.` : 'Run the experiment first. This page then shows what the fault caused and what Magneton answered.', action: go('Check and run', 'check', 'play') });
  }

  /* ---------- one row of filters */
  function drawFilters() {
    const choice = (label, value, items, on, more) => h('div.an-pick', h('span.dim.xs', label, ' ', more), seg({ label, value, items, onChange: on }));
    fill(filters,
      h('label.an-pick', h('span.dim.xs', 'Answer of'), h('select', { onchange: e => choose({ run: e.target.value }) }, m.runs.map(r => h('option', { value: r, selected: r === m.run }, runTitle(r))))),
      choice('Input', m.protocol, m.protocols.map(p => ({ value: p, label: protoTitle(p), title: protoText(p) })), protocol => choose({ protocol }), help(`${protoText('window')}\n\n${protoText('onset')}`)),
      choice('Symptom model', m.arm, m.arms.map(a => ({ value: a, label: armTitle(a), title: (ARMS[a] || {}).text })), arm => choose({ arm })));
  }

  /* ---------- top-k with counts and intervals, both protocols side by side */
  function drawTops() {
    const row = (k, s) => h('div.an-k', h('span.an-kl', `Top ${k}`),
      h('div.an-ci', { role: 'img', 'aria-label': `top ${k}: ${shareText(s)}, ${intervalText(s)}`, title: intervalText(s) },
        s.n > 0 && [h('i.w', { style: { left: 100 * s.lo + '%', width: 100 * (s.hi - s.lo) + '%' } }), h('i.d', { style: { left: 100 * s.share + '%' } })]),
      h('b.num', fmt.pct(s.share)), h('span.small.mut.num', s.n > 0 && h('span', `${fmt.pct(s.lo).replace(' %', '')} to ${fmt.pct(s.hi)}`), h('span', `${s.k} of ${s.n}`)));
    const several = state.exp.cases.some(c => ((c.faults || '').match(/(^|,)[PN]-\d/g) || []).length > 1);
    const axis = () => h('div.an-k.an-axis', { 'aria-hidden': 'true' }, h('span'), h('div', [0, 25, 50, 75, 100].map(x => h('span', { style: { left: x + '%' } }, x + (x === 100 ? ' %' : '')))), h('span'), h('span'));
    const part = p => {
      const o = both[p].overall, on = p === m.protocol;
      return panel({
        title: protoTitle(p), sub: p.startsWith('onset') ? 'uses the known start of the fault' : p === 'window' ? 'what an operator has' : 'without the start of the fault', cls: on ? 'hot' : '',
        actions: on ? h('span.chip.on', 'shown below') : btn('Show below', () => choose({ protocol: p }), { cls: 'sm' }),
        body: h('div.stack', h('div.an-ks', KS.map(k => row(k, o['top' + k])), axis()),
          h('p.small.mut', `n = ${plural(o.n, 'case')} with a root cause, ${o.answered} answered. Median place ${fmt.num(o.median_rank, 1)}. The bar and the numbers beside the share are the 95 % interval; a case without an answer counts as a miss. Sites with the same score stand in the order of their numbers.${several ? ' In a case with several faults the one on the best place counts.' : ''}`),
          h('p.small.dim', protoText(p))),
      });
    };
    fill(tops, twins(m.protocol).filter(p => both[p]).map(part));
  }

  /* ---------- networks by scenarios */
  function drawMatrix() {
    const box = h('div'), at = (r, c) => m.cells.find(x => x.topo === m.topos[r].id && x.scenario === m.scenarios[c].id);
    const topo = t => { const [, n, f] = t.split('/'); return n + (f === 'high' ? ', high' : '') };
    const value = (r, c) => { const x = at(r, c); return !x ? null : x.rank > x.universe ? Infinity : x.rank };
    const text = (v, r, c) => { const x = at(r, c); return !x ? '' : v < Infinity ? (x.n > 1 ? 'median ' : '#') + fmt.num(v, 1) : x.cases.every(y => y.status !== 'ok') ? 'no answer' : 'not ranked' };
    const tip = (r, c) => { const x = at(r, c); return !x ? 'This network has no case of this scenario.' : `${x.n > 1 ? `median of ${x.n} cases; ` : ''}${x.universe} sites. Click ${x.n > 1 ? 'lists the cases' : 'opens the case'}.` };
    fill(matrixBox, panel({ title: 'Place of the true root cause', sub: `${protoTitle(m.protocol)}, ${runTitle(m.run)}; a click opens the case`, body: box }));
    chart('matrix', heatmap(box, {
      scale: 'rank', classes: RANK_CLASSES, rows: m.topos.map(t => ({ id: t.id, label: topo(t.id) })), cols: m.scenarios.map(s => ({ id: s.id, label: s.label })), values: value, text, tip,
      rowH: 30, colW: Math.min(130, 1200 / m.scenarios.length), maxHeight: 520, file: `${name}_ranks_${m.protocol}`,
      onClick: (r, c) => { const x = at(r, c); if (x) x.cases.length > 1 ? choice(x) : open(x.cases[0].case_id) },
    }));
  }
  /** several cases of one scenario on one network (seeds, own cases): which one? */
  function choice(x) {
    const label = id => caseLabel(state.exp.cases.find(c => c.case_id === id) || id);
    const d = modal({ title: `${m.scenarios.find(s => s.id === x.scenario).label} on ${x.topo.split('/')[1]}`, width: 520, body: table({
      caption: 'cases of this cell', rows: x.cases, key: c => c.case_id, onRow: c => { d.close(); open(c.case_id) },
      columns: [{ key: 'case_id', label: 'Case', render: v => h('span', { title: v }, label(v)) }, { key: 'rank', label: 'True root cause', num: true, render: (v, c) => rankText(c) }] }) });
  }

  /* ---------- places per scenario */
  function drawScenarios() {
    const rows = m.scenarios.map(s => {
      const n = Object.fromEntries(CLASSES.map(c => [c.id, 0]));
      for (const c of m.cells.filter(x => x.scenario === s.id).flatMap(x => x.cases)) n[classOf(c).id]++;
      return { ...s, parts: n, title: s.id.includes(' + ') ? 'several faults in one case, the best one counts' : (state.meta.scenarios.find(x => x.id === s.id) || {}).title };
    });
    const used = CLASSES.filter(c => rows.some(r => r.parts[c.id])), paint = c => ({ background: `var(${c.color})` });
    const split = (v, r) => h('div.an-seg', { role: 'img', 'aria-label': used.map(c => `${c.label}: ${v[c.id]}`).join(', ') },
      used.filter(c => v[c.id]).map(c => h('i', { title: `${c.label}: ${v[c.id]} of ${r.n}`, style: { flexGrow: v[c.id], ...paint(c) } })));
    const share = k => ({ key: 'top' + k, label: 'Top ' + k, num: true, sort: v => v.share, render: v => h('span.nowrap', { title: intervalText(v) }, shareText(v)) });
    fill(scenarioBox, panel({
      title: 'By scenario', sub: `${protoTitle(m.protocol)}, n next to every share`, bodyCls: 'flush', actions: h('div.an-legend', used.map(c => h('span.small.mut', h('i.swatch', { style: { ...paint(c), ...(c.id === 'r0' ? { boxShadow: 'inset 0 0 0 1px var(--ink-3)' } : {}) } }), c.label))),
      body: table({
        caption: 'places per scenario', wrap: true, rows, key: r => r.id,
        columns: [{ key: 'label', label: 'Scenario', sort: (v, r) => r.id, render: (v, r) => h('span', h('b', v), ' ', h('span.mut', r.title || '')) }, { key: 'n', label: 'Cases', num: true },
          { key: 'parts', label: 'Places of the true root cause', sortable: false, width: '18%', render: split }, ...KS.map(share),
          { key: 'median_rank', label: 'Median place', num: true, title: 'a miss counts as one place after the last', fmt: v => fmt.num(v, 1) }],
      }),
    }));
  }

  /* ---------- two runs side by side */
  async function compare() {
    const several = m.runs.length > 1, put = (...body) => compareBox.firstChild.replaceWith(panel({
      title: 'Compare two runs of Magneton', sub: several && 'the second run against the first',
      actions: several && h('div.row.an-two', select('a'), h('span.dim', 'with'), select('b')), body: h('div.stack', body),
    }));
    const select = k => h('select', { 'aria-label': k === 'a' ? 'first run' : 'second run', onchange: e => { pairs[k] = e.target.value; compare() } },
      m.runs.map(r => h('option', { value: r, selected: r === pairs[k], disabled: r === pairs[k === 'a' ? 'b' : 'a'] }, runTitle(r))));
    if (!several) return put(h('span.mut', 'There is one run so far. Run Magneton again below with another version or other options, then both runs appear here.'));
    if (!m.runs.includes(pairs.a) || !m.runs.includes(pairs.b) || pairs.a === pairs.b) pairs = { a: m.runs[0], b: m.run === m.runs[0] ? m.runs[m.runs.length - 1] : m.run };
    const my = { ...pairs };
    if (!compareBox.querySelector('table')) put(spinner('comparing'));
    let r, code;
    try {
      r = await api.get(exp(name) + '/magneton/compare', my);
      code = await codeDiff(r);
      defaults = defaults || Object.fromEntries((await api.get('algorithms')).versions.map(v => [v.name, v.defaults]));
    } catch (e) { return put(note('fail', e.message)) }
    if (my.a !== pairs.a || my.b !== pairs.b) return;
    put(h('p', h('b', runTitle(pairs.a)), h('span.dim', ' → '), h('b', runTitle(pairs.b))), h('p.small', settingsText(r)), old(pairs.a, r.a.outdated), old(pairs.b, r.b.outdated), code, totals(r.summary.filter(x => x.arm === m.arm)), h('h3', `Case by case, ${protoTitle(m.protocol)}`),
      perCase(r.rows.filter(x => x.arm === m.arm && x.protocol === m.protocol && (x.a || x.b))));
  }
  /** An option that a run does not name has the default of its version. */
  function settingsText(r) {
    const full = o => ({ ...(defaults[o.version || 'builtin'] || defaults.builtin), ...o.options, version: o.version || 'builtin', variant: o.variant || 'repaired' });
    const a = full(r.a), b = full(r.b), diff = [...new Set([...Object.keys(a), ...Object.keys(b)])].filter(k => String(a[k]) !== String(b[k]));
    if (!diff.length) return 'Both runs have the same settings.';
    return `Different settings, ${runTitle(pairs.a)} and ${runTitle(pairs.b)}: ${diff.map(k => `${k.replace(/_/g, ' ')} ${a[k]} and ${b[k]}`).join(', ')}.`;
  }
  /** A run keeps a copy of its code.  The simulation stage and runs of the first dashboard have none: then the present code of both versions counts. */
  async function codeDiff(r) {
    const [a, b] = [r.a.version || 'builtin', r.b.version || 'builtin'];
    const files = r.code ? r.code.files : a === b ? [] : await api.get(`algorithms/${b}/diff`, { against: a }).then(d => d.files, () => null);
    if (!files) return h('p.small.dim', `The code of ${a} or ${b} is no longer there to compare.`);
    if (!files.length) return null;
    const lines = { height: '320px', cls: (l, i) => i < 2 ? null : l[0] === '+' ? 'add' : l[0] === '-' ? 'del' : null };
    return fold(`The code differs in ${plural(files.length, 'file')}`, h('div.stack', !r.code && h('p.small.dim', 'Present code of both versions: one of the runs kept no copy of its code.'),
      files.map(f => fold(`${f.path}, ${plural(f.added, 'line')} added, ${f.removed} removed`, codeView(f.diff, lines)))));
  }
  /** 'before → after', and one value when nothing changed */
  const change = (a, b) => a === b ? a : h('span.nowrap', a, h('span.dim', ' → '), b);
  const totals = rows => {
    const top = k => ({ key: 't' + k, label: 'Top ' + k, num: true, sortable: false, render: (v, x) => change(fmt.pct(x.a['top' + k]), fmt.pct(x.b['top' + k])) });
    return table({
      caption: 'summary of both runs', rows, key: x => x.protocol,
      columns: [{ key: 'protocol', label: 'Input', fmt: protoTitle }, { key: 'n', label: 'Cases', num: true },
        { key: 'better', label: 'Better', num: true, title: `true root cause on a better place in ${runTitle(pairs.b)}`, render: better },
        { key: 'same', label: 'Same', num: true }, { key: 'worse', label: 'Worse', num: true, render: worse },
        ...KS.map(top), { key: 'med', label: 'Median place', num: true, sortable: false, render: (v, x) => change(fmt.num(x.a.median_rank, 1), fmt.num(x.b.median_rank, 1)) }],
    });
  };
  const perCase = rows => {
    const run = k => ({ key: k, label: runTitle(pairs[k]), num: true, sort: v => v ? v.rank : null, render: v => v ? rankText(v) : 'not run' });
    const move = v => v === null ? DASH : v === 0 ? h('span.dim', 'same') : h('span', { class: v < 0 ? 'an-up' : 'an-down' }, `${Math.abs(v)} ${v < 0 ? 'up' : 'down'}`);
    return table({
      caption: 'both runs case by case', height: 320, rows, key: x => x.case_id, onRow: x => open(x.case_id, { run: pairs.b, cmp: pairs.a }),
      columns: [{ key: 'case_id', label: 'Case', render: (v, x) => h('span', { title: v }, caseLabel(x)) }, run('a'), run('b'),
        { key: 'delta', label: 'Change', num: true, title: 'places that the true root cause moved; not ranked counts as one place after the last', render: move }],
    });
  };

  /* ---------- time of the stages, format check */
  const timeBox = h('div'), checkBox = h('div');
  costs.append(panel({ title: 'Time per stage', sub: 'mean of the finished cases', body: timeBox }), panel({ title: 'Format check of the Insight files', body: checkBox }));
  function drawTimes() {
    const g = {};
    for (const [k, x] of Object.entries(counts.stages_s)) {
      const t = g[k.startsWith('magneton') ? 'magneton' : k] = g[k.startsWith('magneton') ? 'magneton' : k] || { sum: 0, max: 0, n: 0 };
      t.sum += x.sum; t.max = Math.max(t.max, x.max); t.n = Math.max(t.n, x.n);
    }
    const items = Object.entries(g).map(([id, x]) => ({ id, label: stageTitle(id), value: +(x.sum / x.n).toFixed(1), tip: `${plural(x.n, 'case')}, longest ${fmt.dur(x.max)}, all together ${fmt.dur(x.sum)}` }));
    chart('times', bars(timeBox, { items: items.sort((a, b) => b.value - a.value), names: ['mean of the cases'], file: name + '_stage_times', fmt: x => fmt.num(x, 1) + ' s' }));
  }
  function drawChecks() {
    const l = counts.cases.filter(c => c.validate), bad = l.filter(c => c.validate.n_fail), warn = l.filter(c => !c.validate.n_fail && c.validate.n_warn), box = h('div');
    if (!l.length) return fill(checkBox, h('p.small.mut', 'The experiment ran with the check switched off.'));
    const total = k => fmt.int(sum(l.map(c => c.validate[k])));
    const row = c => h('div.row', pill('fail', `${c.validate.n_fail} failed`), h('span.small', caseLabel(c)), fileLink({ root, path: `cases/${c.case_id}/validate.log` }));
    fill(checkBox, h('div.stack', box,
      h('p.small.mut', 'Every generated Insight file is compared with the format of the real system: names, types, keys, values. Known gaps count as warnings.'),
      bad.length ? bad.slice(0, 5).map(row) : h('p.small', `${plural(l.length, 'case')}: ${total('n_pass')} single checks passed, ${total('n_warn')} warnings, none failed.`)));
    chart('checks', segbar(box, { tall: 'value', tools: false, head: false, parts: [{ name: 'passed', value: l.length - bad.length - warn.length, color: '--ok' },
      { name: 'passed, with warnings', value: warn.length, color: '--warn' }, { name: 'failed', value: bad.length, color: '--crit' }] }));
  }

  /* ---------- all cases as a table */
  function drawCases() {
    const by = new Map(state.exp.cases.map(c => [c.case_id, c])), rank = (p, c) => (((by.get(c.case_id) || {}).ranks || {})[p] || {}).magneton, base = c => c.tag === 'BASE';
    const place = p => ({ key: p, label: protoTitle(p), num: true, title: `place of the true root cause in the answer of ${runTitle(ownRun())}`, sort: (v, c) => rank(p, c),
      fmt: (v, c) => c.state !== 'done' || base(c) ? DASH : fmt.rank(rank(p, c), (by.get(c.case_id) || {}).universe) });
    const check = v => v && pill(v.n_fail ? 'fail' : v.n_warn ? 'warn' : 'ok', v.n_fail ? `${v.n_fail} failed` : v.n_warn ? plural(v.n_warn, 'warning') : 'passed'), time = v => sum(Object.values(v));
    fill(list, panel({
      title: 'Cases', sub: counts.pending ? `counting the fault-caused alarms of ${counts.pending} more` : 'a click opens the case', bodyCls: 'flush',
      body: table({
        caption: 'all cases', height: 460, rows: counts.cases, key: c => c.case_id, onRow: c => open(c.case_id),
        columns: [
          { key: 'topo', label: 'Network', fmt: (v, c) => caseParts(c.case_id).topo + (c.fidelity === 'high' ? ', high' : '') },
          { key: 'scenario', label: 'Case', render: (v, c) => h('span', { title: c.case_id }, base(c) ? 'BASE (no fault)' : caseLabel(by.get(c.case_id) || c).split(' · ')[1]) },
          { key: 'state', label: 'State', sort: (v, c) => (by.get(c.case_id) || {}).state, render: (v, c) => pill((by.get(c.case_id) || {}).state || v || 'waiting') },
          { key: 'sites', label: 'Sites', num: true }, { key: 'alarms', label: 'Alarms', num: true, fmt: fmt.int },
          { key: 'fault_caused', label: 'Fault-caused', num: true, title: 'alarms that the no-fault twin does not have; a dash: no twin yet', fmt: (v, c) => base(c) ? DASH : fmt.int(v) },
          { key: 'fault_nodes', label: 'on sites', num: true, fmt: (v, c) => base(c) ? DASH : fmt.int(v) },
          { key: 'suppressed', label: 'Missing', num: true, title: 'background alarms of the no-fault case that this case does not have', fmt: (v, c) => base(c) ? DASH : fmt.int(v) }, place('window'), place('onset'),
          { key: 'validate', label: 'Format', sort: v => v ? v.n_fail * 1000 + v.n_warn : null, render: check },
          { key: 'stages_s', label: 'Time', num: true, sort: time, fmt: v => time(v) ? fmt.dur(time(v)) : DASH }],
      }),
    }));
  }

  const signature = e => JSON.stringify([e.cases.map(c => c.state), e.magneton_runs.map(r => r.run), Object.values(e.stages).map(x => x.state)]);
  let last = signature(state.exp);
  reload();
  return {
    el,
    update(e) {
      const x = signature(e);
      whole.update();
      form.update();
      if (x !== last) { last = x; load().catch(() => {}) }
    },
    destroy() { seq++; form.destroy(); for (const c of charts.values()) c.destroy() },
  };
}
