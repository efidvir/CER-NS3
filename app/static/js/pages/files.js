/* Files (DESIGN.md 9.7): the folder of an experiment with show and download, search, the dataset and the reports.
   Data: GET ls, view, raw and export (4.8); the stages "dataset" and "report" with their logs from the stream.
   The address holds the open folder (?path=cases/...); an address of a file opens its folder and shows the file. */
import { api, apiUrl, exp, state, bus, fmt, link, stream, caseLabel, loadExp, DASH } from '../core.js';
import { h, add, fill, icon, panel, pill, btn, linkBtn, note, table, fileLink, viewer, spinner, toast, tip, emptyState } from '../ui.js';
import { logConsole } from '../parts/console.js';

const DOING = { cases: 'The case list is being built', check: 'The check runs', run: 'The simulation runs', magneton: 'Magneton runs', dataset: 'The dataset is being built', report: 'The reports are being built' };
const many = (n, one, more = one + 's') => `${fmt.int(n)} ${n === 1 ? one : more}`;
const busy = x => (Object.entries(x.stages).find(([, s]) => s.state === 'running') || [])[0];

/* ---------------------------------------------------------------- what the runner writes: path below the experiment -> text */
const ABOUT = [
  [/^experiment\.json$/, 'Settings of the experiment'], [/^cases\.csv$/, 'Case list, one row per case'], [/^cases\.orig\.csv$/, 'Case list before the first edit'], [/^cases_manifest\.json$/, 'How targets, seeds and calibrations were chosen, and what was left out'],
  [/^stages\.json$/, 'State of the stages'], [/^preflight\.json$/, 'Result of the check before the run'], [/^progress\.jsonl?$/, 'Progress of the simulation stage'], [/^scores\.csv$/, 'Rank of the true root cause, one row per case, protocol and variant'], [/^scores_summary\.json$/, 'Shares of top 1, 3 and 10'],
  [/^score\.log$/, 'Log of the scoring'], [/^sim\.sh$/, 'Starts the simulator for this experiment'], [/^launch\.pid$/, 'Process of the running simulation stage'],
  [/^replaced$/, 'Results of cases that were edited or removed afterwards'], [/^replaced\/[^/]+$/, 'Results of a case before it was edited or removed, with the time'],
  [/^cases$/, 'One folder per case: results, inputs, truth, logs'], [/^cases\/[^/]+$/, 'Cases of one topology set'], [/^cases\/[^/]+\/[^/]+$/, 'Cases of one network'], [/^cases(\/[^/]+){3}$/, 'Fidelity of the traffic simulation'], [/^cases(\/[^/]+){4}$/, 'One case'],
  [/^calib$/, 'Calibrations with the alarm keys of the catalogue'], [/^calib\//, 'Calibration as the simulator reads it'], [/^logs$/, 'One log per stage and per case'], [/^logs\/stage_/, 'Log of a stage'], [/^logs\/topo__/, 'Log of the scoring of one network'], [/^logs\//, 'Log of a case'],
  [/^preview$/, 'Planned root causes and affected elements'], [/^preview\//, 'Planned truth of one network'], [/^probe$/, '15 simulated minutes of every network without a fault'], [/^probe_bg$/, 'The same with everyday events'], [/^seeds$/, 'Runs of the further seeds'], [/^topos$/, 'Scoring record per network'],
  [/^magneton_runs$/, 'Magneton runs with other versions or options'], [/^magneton_runs\/[^/]+$/, 'One Magneton run'], [/^dataset$/, 'Tables of the dataset'], [/^dataset\/index\.csv$/, 'Finished cases with true root sites and file names'], [/^exports$/, 'Archives to download'], [/^exports\//, 'The dataset in one file'],
  [/^reports$/, 'Report page, Word documents, figures'], [/^reports\/dashboard\.html$/, 'Report page with all results'], [/^reports\/summary\.docx$/, 'Summary with tables and figures'], [/^reports\/case_docs/, 'Word documents of the cases'], [/^reports\/figures/, 'Maps and figures'], [/^reports\/data/, 'Tables behind the reports'],
  [/(^|\/)results\.(csv|parquet)$/, 'All results, one row per case, protocol and variant'], [/(^|\/)cases_table\.csv$/, 'The cases with their faults'], [/(^|\/)collect_meta\.json$/, 'What was collected'],
  [/\/truth\.json$/, 'True root cause and background, written by the simulator; the algorithms never see it'], [/\/status\.json$/, 'State, seconds per step, sizes and scores of the case'], [/\/manifest\.json$/, 'What the simulator ran with'], [/\/provenance\.json$/, 'Command and checksums of every program and input'], [/\/sim_build\.json$/, 'Which simulator build ran'],
  [/\/events\.csv(\.gz)?$/, 'All alarms, raised and cleared'], [/\/pm_radio\.csv(\.gz)?$/, 'Radio PM per 15 minutes'], [/\/pm_eth\.csv(\.gz)?$/, 'Ethernet PM per 15 minutes'], [/\/vpn_paths\.csv(\.gz)?$/, 'Paths of the VPN flows'], [/\/vpns\.csv(\.gz)?$/, 'The VPN flows: ends and traffic'], [/\/live\.jsonl\.gz$/, 'Live trace of the simulator'], [/\/1s_\w+\.csv\.gz$/, 'Values of every simulated second (option emit1s); the dataset leaves them out'], [/\/sim\.log\.gz$/, 'ns-3 log of the case, complete as it was kept'],
  [/\/insight\.tgz$/, 'Insight files as a real export'], [/\/algorithm_input\.json(\.gz)?$/, 'What Magneton gets'], [/\/onset$/, 'Input with the 15 minutes after the fault start'], [/\/results(_\w+)?$/, "Magneton's answers"], [/\/magneton(_insight)?\.json$/, 'Ranking and diagnoses'], [/\/score\.json$/, 'Rank of the true root cause'],
  [/\/nodes\.csv$/, 'Sites with role, father and device'], [/\/links\.csv$/, 'Links with levels and thresholds'], [/\/ne_map\.csv$/, 'Sites and their network elements in Insight'], [/\/reach\.csv$/, 'When sites were out of reach'], [/\/validate\.(json|log)$/, 'Format check of the Insight files'], [/\/(sim|writer|translator)\.log$/, 'Log of this step'], [/\/summary\.json$/, 'Options and scores of the run'], [/\/scores\.csv$/, 'Ranks of the run'],
];
const about = p => (ABOUT.find(([rx]) => rx.test(p)) || [0, ''])[1];
/** Tables of the dataset that the panel names, when they exist. */
const DATASET = ['dataset/index.csv', 'dataset/results.csv', 'dataset/results.parquet', 'dataset/cases_table.csv'];

/* ---------------------------------------------------------------- dataset and reports */
/** Panel of a stage that builds something from the finished cases: state, results, button, the reason when it failed. */
function buildPanel(P, { stage, title, text, button, options, results, after }) {
  const el = panel({ title, cls: 'build', body: spinner('reading the folder') }), slot = h('span');
  let sig = '';
  el.querySelector('header').append(slot);
  const opt = options && h('label.switch', h('input', { type: 'checkbox' }), h('span.small', options.label));
  const run = async () => { await api.post(`${exp(P.name)}/${stage}`, opt && opt.firstChild.checked ? options.body : {}); await P.reload() };
  const stop = async () => { await api.post(exp(P.name) + '/stop', {}); toast('The stage is stopped. Build it again when you like.', 'ok'); await P.reload() };
  return { el, async draw() {
    const x = P.exp, st = x.stages[stage] || {}, b = busy(x), done = x.cases.filter(c => c.state === 'done').length, s = JSON.stringify([st, b, done, x.exports, x.reports, (x.magneton_runs || []).length]);
    if (s === sig) return;
    sig = s;
    fill(slot, st.state ? pill(st.state, { done: 'built' }[st.state]) : null);
    const list = await results(x).catch(e => [note('warn', e.message)]);
    if (s !== sig) return;
    el.set(h('p.mut.small', text), after && after(x), list.length ? h('div.stack.out', list) : h('p.small.dim', done ? 'Nothing built yet.' : 'Needs at least one finished case.'),
      st.state === 'failed' && note('fail', h('p.wrap-any', st.error || 'The stage ended with an error.'), fileLink({ root: P.root, path: `logs/stage_${stage}.log`, label: 'whole log' })),
      h('div.row', btn(list.length ? button.again : button.first, run, { icon: 'box', cls: list.length ? '' : 'pri', disabled: !!b || !done, title: b ? `${DOING[b]}; wait for the end.` : done ? `uses ${many(done, 'finished case')}` : 'Run the simulation first.' }), b === stage && btn('Stop', stop, { icon: 'stop', cls: 'danger' }), opt));
  } };
}
/** Files of one folder by name, {} when it does not exist.  The way down from the top tells that, so no request fails. */
async function folder(P, path) {
  const named = l => Object.fromEntries(l.map(f => [f.name, f]));
  let files = named(await P.top()), at = '';
  for (const part of path.split('/')) {
    if (!files[part]) return {};
    at += (at && '/') + part;
    files = named(await api.get('ls', { root: P.root, path: at }));
  }
  return files;
}
const when = f => f && h('span.xs.dim.num', fmt.utc(f.modified, false));
const line = (P, path, f) => h('div.row.res', fileLink({ root: P.root, path, size: f && f.size }), h('span.sp'), when(f));

/* ---------------------------------------------------------------- the page */
export default {
  id: 'files', title: 'Files',
  async mount(el, { name, params }) {
    el.classList.add('pg-files');
    const P = { name, root: 'exp:' + name, exp: state.exp, path: '' };
    P.reload = async () => { first = null; P.exp = await loadExp(name).catch(() => loadExp(name)); P.draw(); bus.emit('stages') };
    /** the top folder, read once and again after a stage */
    let first = null;
    P.top = () => first ||= api.get('ls', { root: P.root }).catch(e => { first = null; throw e });

    /* ---------- what can be built, and everything in one file */
    const dataset = buildPanel(P, { stage: 'dataset', title: 'Dataset', button: { first: 'Build the dataset', again: 'Build the dataset again' }, text: 'Results tables, algorithm inputs, true root causes, PM, live traces and kept Insight files of all finished cases in one archive.',
      results: async x => {
        const [a, d] = await Promise.all([folder(P, 'exports'), folder(P, 'dataset')]);
        return [...(x.exports || []).map(f => h('div.row.res', linkBtn(x.exports.length > 1 ? `Download ${f}` : 'Download the dataset', apiUrl('raw', { root: P.root, path: 'exports/' + f, dl: 1 }), { icon: 'down', cls: 'sm pri', download: f, title: f }), h('span.sp'), a[f] && h('span.small.num', fmt.bytes(a[f].size)), when(a[f]))), ...DATASET.filter(f => d[f.split('/')[1]]).map(f => line(P, f, d[f.split('/')[1]]))];
      } });
    const report = buildPanel(P, { stage: 'report', title: 'Reports', button: { first: 'Build the reports', again: 'Build the reports again' }, text: 'Results table, maps of every case, a report page and Word documents. Their scores are those of the simulation stage (built-in Magneton).',
      after: x => (x.magneton_runs || []).length > 0 && h('p.small', `${many(x.magneton_runs.length, 'other Magneton run')}: `, h('a', { href: link(['exp', name, 'analyse'], { view: 'all' }) }, 'compare the scores in Analyse'), '. Their tables are in the dataset.'), options: { label: 'without the Word documents of the cases', body: { skip_case_docs: true } },
      results: async x => {
        const [r, docs] = await Promise.all([folder(P, 'reports'), folder(P, 'reports/case_docs')]), at = f => r[f.split('/').pop()];
        return [...(x.reports || []).map(f => f.endsWith('.html') ? h('div.row.res', linkBtn('Open the report page', `/api/${exp(name)}/site/${f}`, { icon: 'next', cls: 'sm pri', target: '_blank' }), h('a.btn.ghost.sm.icon', { href: apiUrl('raw', { root: P.root, path: f, dl: 1 }), download: '', title: 'download', 'aria-label': 'download ' + f }, icon('down', 13)), h('span.sp'), when(at(f))) : line(P, f, at(f))),
          ...Object.values(docs).filter(d => d.name.endsWith('.docx')).slice(0, 6).map(d => line(P, 'reports/case_docs/' + d.name, d)), r.figures && h('div.row.res', btn('Maps and figures', () => open('reports/figures'), { cls: 'ghost sm', icon: 'map' }))].filter(Boolean);
      } });
    const all = panel({ title: 'Everything', cls: 'build', body: '' });
    const drawAll = () => {
      const x = P.exp, n = x.cases.filter(c => c.state === 'done').length, b = busy(x);
      all.set(h('p.mut.small', 'The whole folder of the experiment in one .tar.gz file: settings, cases, results, logs and reports. It is a normal work folder of the runner, so its programs also work on it outside the dashboard.'),
        h('p.small', x.cases.length ? `${fmt.int(n)} of ${many(x.cases.length, 'case')} finished.` : 'There is no case list yet.'), b && note('info', `${DOING[b]}. The archive holds what is there now.`), h('div.row', linkBtn('Download everything', apiUrl('export', { root: P.root }), { icon: 'down', cls: 'pri', download: '' })));
    };

    /* ---------- log of a build while it runs */
    const con = logConsole({ title: 'log of the stage', name: name + '_build', height: '190px' }), logBox = panel({ title: 'Building', cls: 'hot', body: con.el });

    /* ---------- the browser */
    const crumbs = h('nav.crumbs', { 'aria-label': 'folder' }), side = h('div.side'), info = h('span.small.dim'), search = h('input', { type: 'search', 'aria-label': 'search in this folder', placeholder: 'search in this folder', oninput: () => soon() }), deep = h('input', { type: 'checkbox', onchange: () => soon() }), tar = h('span');
    let rows = [], deepRows = null, token = 0, timer = 0;
    const full = r => (P.path ? P.path + '/' : '') + r.name;
    const t = table({ caption: 'files', wrap: true, rows: [], key: r => r.name, onRow: r => r.dir ? open(full(r)) : viewer(P.root, full(r)), empty: 'Nothing here.', columns: [
      { key: 'name', label: 'Name', sort: (v, r) => (r.dir ? '0' : '1') + v, render: (v, r) => r.dir ? h('span.file.dir', icon('files', 15), h('button.name', { type: 'button', onclick: () => open(full(r)) }, v + '/')) : fileLink({ root: P.root, path: full(r), label: v }) },
      { key: 'about', label: 'What it is', sort: (v, r) => about(full(r)), render: (v, r) => h('span.small.mut', about(full(r)) || (r.dir ? '' : DASH)) },
      { key: 'size', label: 'Size', num: true, render: (v, r) => r.dir ? h('span.dim', { title: 'the size of a folder is not counted' }, DASH) : fmt.bytes(v) },
      { key: 'modified', label: 'Changed (UTC)', num: true, render: v => h('span.num.nowrap', fmt.utc(v)) },
      { key: 'x', label: '', sortable: false, render: (v, r) => r.dir ? h('a.btn.ghost.sm.icon', { href: apiUrl('export', { root: P.root, path: full(r) }), download: '', title: 'download the folder as .tar.gz', 'aria-label': `download the folder ${r.name}` }, icon('down', 13)) : ' ' }] });
    const show = () => {
      const q = search.value.trim().toLowerCase(), far = deep.checked && q && deepRows, l = (far ? deepRows : rows).filter(r => !q || r.name.toLowerCase().includes(q)), files = l.filter(r => !r.dir);
      info.textContent = `${many(l.length - files.length, 'folder')}, ${many(files.length, 'file')}${files.length ? ', ' + fmt.bytes(files.reduce((a, r) => a + r.size, 0)) : ''}${far && deepRows.cut ? '; the search stopped after 400 folders' : ''}`;
      t.set(l);
    };
    /** The folders below are read once, when they are searched, and forgotten with the next folder. */
    async function walk() {
      const my = token, out = [], todo = rows.filter(r => r.dir).map(r => r.name), from = P.path ? P.path + '/' : '';
      let n = 0, open_ = 0;
      fill(info, spinner('reading the folders below'));
      const worker = async () => {
        while ((todo.length || open_) && n < 400 && my === token) {
          if (!todo.length) { await new Promise(r => setTimeout(r, 30)); continue }
          const d = todo.shift();
          n++; open_++;
          try { for (const r of await api.get('ls', { root: P.root, path: from + d })) { const x = { ...r, name: d + '/' + r.name }; out.push(x); if (r.dir) todo.push(x.name) } } finally { open_-- }
        }
      };
      await Promise.all([1, 2, 3, 4].map(worker));
      if (my !== token) return;
      deepRows = [...rows, ...out].sort((a, b) => b.dir - a.dir || a.name.localeCompare(b.name, 'en', { numeric: true }));
      deepRows.cut = todo.length > 0;
      show();
    }
    const soon = () => { clearTimeout(timer); timer = setTimeout(() => { if (deep.checked && search.value.trim() && !deepRows) walk().catch(e => { toast(e, 'fail'); show() }); else show() }, 150) };
    async function open(path, push = true) {
      const my = ++token;
      path = String(path || '').replace(/^\/+|\/+$/g, '');
      let l;
      try { l = await api.get('ls', { root: P.root, path }) } catch (e) {
        if (my !== token) return;
        if (/\.[^/]+$/.test(path)) { await open(path.split('/').slice(0, -1).join('/'), false); viewer(P.root, path); return }     // the address of a file
        if (path) { toast(`${e.message}. The list shows the whole experiment.`, 'warn'); return open('', push) }
        return fill(list, note('fail', e.message), h('div', btn('Try again', () => bus.emit('reload'), { icon: 'refresh' })));
      }
      if (my !== token) return;
      P.path = path; rows = l; deepRows = null; search.value = '';
      const u = link(['exp', name, 'files'], { path }), parts = path ? path.split('/') : [];
      if (push && location.hash !== u) history.pushState(null, '', u);
      fill(crumbs, parts.length ? btn('', () => open(parts.slice(0, -1).join('/')), { cls: 'sm icon', icon: 'back', label: 'one folder up', title: 'one folder up' }) : null, [name, ...parts].map((p, i, a) => [i ? h('span.dim', '/') : null, i === a.length - 1 ? h('b.ell', { 'aria-current': 'page', title: p }, p) : h('button.linkish', { type: 'button', onclick: () => open(parts.slice(0, i).join('/')) }, p)]));
      fill(tar, linkBtn(path ? 'Download this folder' : 'Download all folders', apiUrl('export', { root: P.root, path }), { icon: 'down', cls: 'sm', download: '' }));
      drawSide(); show();
    }
    const JUMP = [['', 'files', 'All folders'], ['cases', 'antenna', 'Cases'], ['logs', 'wave', 'Logs'], ['preview', 'diamond', 'Planned truth'], ['magneton_runs', 'algo', 'Magneton runs'], ['dataset', 'box', 'Dataset'], ['reports', 'overview', 'Reports'], ['exports', 'down', 'Archives'], ['replaced', 'clock', 'Earlier results'], ['calib', 'target', 'Calibration'], ['probe', 'map', 'Probes']];
    const drawSide = async () => {
      const top = new Set((await P.top().catch(() => [])).map(r => r.name)), cs = P.exp.cases, at = cs.find(c => (P.path + '/').startsWith(`cases/${c.case_id}/`)), idle = c => !c.state || c.state === 'waiting';
      fill(side, JUMP.filter(([p]) => !p || top.has(p)).map(([p, i, l]) => h('button.jump', { type: 'button', 'aria-current': (p ? (P.path + '/').startsWith(p + '/') : !P.path) ? 'true' : null, onclick: () => open(p) }, icon(i, 15), l)),
        cs.length ? h('label.field', h('span.lab', 'Files of one case'), h('select', { onchange: e => e.target.value && open('cases/' + e.target.value) }, h('option', { value: '' }, 'choose a case'), cs.map(c => h('option', { value: c.case_id, selected: c === at, disabled: idle(c) }, caseLabel(c) + (idle(c) ? ' (not run)' : ''))))) : null,
        at && linkBtn('Show in Analyse', link(['exp', name, 'analyse'], { case: at.case_id }), { cls: 'sm', icon: 'target' }));
    };
    const list = h('div.stack', h('div.row.tools', search, tip(h('label.switch', deep, h('span.small', 'folders below')), 'Searches in all folders below this one as well.'), info, h('span.sp'), tar), t);
    const browser = panel({ title: 'Folder', cls: 'browser', bodyCls: 'grid', body: [side, list] });
    browser.querySelector('header').replaceChildren(crumbs);

    P.draw = () => { dataset.draw(); report.draw(); drawAll(); const b = busy(P.exp); logBox.hidden = !['dataset', 'report'].includes(b); if (!logBox.hidden) logBox.querySelector('h2').textContent = DOING[b] };
    add(el, h('div.cols.cols-3.builds', dataset.el, report.el, all), logBox, browser);
    P.draw();
    await open(params.path, false);
    /* ---------- the stream brings the log; a stage that ended refreshes the panels and the list */
    let was = JSON.stringify(Object.values(state.exp.stages).map(s => s.state));
    const gone = async () => {
      const e = await api.get(exp(name)).catch(e => e);
      if (!(e instanceof Error) || !/^no experiment/.test(e.message)) return;
      st.close();
      fill(el, emptyState({ icon: 'trash', title: `${name} is not here any more`, text: 'This experiment was moved to the trash. The Overview page can bring it back from there.', action: linkBtn('Overview', link('overview'), { cls: 'pri', icon: 'overview' }) }));
    };
    const st = stream(name, null, {
      open: () => con.clear(),
      error: closed => { if (closed) gone() },
      log: e => { if (/^stage:(dataset|report)$/.test(e.src)) { if (e.reset) con.clear(e.src); con.push(e.src, e.lines, null, e.old ? '' : undefined) } },
      snapshot: s => { const now = JSON.stringify(Object.values(s.stages).map(x => x.state)); if (now !== was) { was = now; P.reload().then(() => { if (!search.value) return open(P.path, false) }).catch(() => {}) } },
    });
    return { update: x => { P.exp = x; P.draw() }, unmount() { token++; clearTimeout(timer); st.close() } };
  },
};
