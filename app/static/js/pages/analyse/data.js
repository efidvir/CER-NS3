/* Tab "Data": every file of the case with what it is, to show and to download, and the dataset and the reports of the whole
   experiment (also a panel of the view "All cases"). */
import { api, apiUrl, bus, exp, fmt, loadExp, state } from '../../core.js';
import { h, fill, btn, fileLink, icon, linkBtn, note, pill, spinner, table } from '../../ui.js';
import { jobTitle } from './words.js';

const GROUPS = ['Generated data', 'Magneton: input and answer', 'Truth and network', 'Settings, checks and logs'];
/** [group, pattern, what it is]; the first hit counts */
const ABOUT = [
  [0, /^events\.csv/, 'Every alarm: site, link, type, raised, cleared'],
  [0, /^reach\.csv/, 'Times in which a site was out of reach of the management'],
  [0, /^pm_radio/, 'Radio counters of every carrier, every 15 minutes'],
  [0, /^pm_eth/, 'Ethernet counters of every link, every 15 minutes'],
  [0, /^vpn_paths/, 'Path of every VPN service, with every change'],
  [0, /^vpns/, 'VPN services: ends and share of the traffic'],
  [0, /^1s_/, 'Values of every second (option emit1s)'],
  [0, /^live\.jsonl/, 'Live trace of the simulator: ticks, alarms, links, levels'],
  [0, /^alarms_orig/, 'Alarms with the codes of the original simulator'],
  [0, /^insight\.tgz/, "The Insight files, as the operator's system exports them"],
  [1, /^algorithm_input/, 'What Magneton reads, Window'],
  [1, /^onset\/algorithm_input/, 'What Magneton reads, Onset'],
  [1, /^orig(_onset)?\/algorithm_input/, 'The same input with the original alarm codes'],
  [1, /^results\/.*insight/, "Magneton's answer, Window, with the Insight types"],
  [1, /^results\//, "Magneton's answer, Window"],
  [1, /^results_onset\/.*insight/, "Magneton's answer, Onset, with the Insight types"],
  [1, /^results_onset\//, "Magneton's answer, Onset"],
  [1, /^results_orig/, "Magneton's answer with the original alarm codes"],
  [1, /^score\.json/, 'True root sites and the ranks'],
  [2, /^truth\.json/, 'The faults with their true root cause, and the background'],
  [2, /^nodes\.csv/, 'Sites as simulated'],
  [2, /^links\.csv/, 'Links as simulated'],
  [2, /^ne_map\.csv/, 'Equipment addresses of each site'],
  [3, /^manifest\.json/, 'Settings and build of the simulator run'],
  [3, /^provenance\.json/, 'Case row with checksums of code and calibration'],
  [3, /^sim_build\.json/, 'The simulator build that ran this case'],
  [3, /^status\.json/, 'State, time and size of every stage'],
  [3, /^validate/, 'Format check of the Insight files'],
  [3, /\.log(\.gz)?$/, 'Log of the stage'],
];
const FOLDERS = /^(onset|orig|orig_onset|results|results_onset|results_orig|results_orig_onset)$/;

export function dataTab(s) {
  const el = h('div.stack.lg'), files = h('div.stack'), whole = experimentData(s.name), root = 'exp:' + s.name;
  let cid = null, shown = false;
  el.append(files, h('h3', 'The whole experiment'), whole.el);

  async function listing(path) {
    const top = await api.get('ls', { root, path }), file = f => !f.dir;
    const sub = async d => (await api.get('ls', { root, path: `${path}/${d.name}` })).filter(file).map(f => ({ ...f, name: `${d.name}/${f.name}` }));
    const all = [...top.filter(file), ...(await Promise.all(top.filter(f => f.dir && FOLDERS.test(f.name)).map(sub))).flat()];
    return all.map(f => { const a = ABOUT.find(x => x[1].test(f.name)) || [3, null, '']; return { ...f, path: `${path}/${f.name}`, group: a[0], what: a[2] } });
  }
  async function load() {
    if (!shown || !s.data || cid === s.cid) return;
    const id = cid = s.cid, path = 'cases/' + id, have = s.data.have;
    fill(files, spinner('reading the folder'));
    let rows;
    try { rows = await listing(path) } catch (e) { if (id === s.cid) { cid = null; fill(files, note('fail', e.message)) } return }
    if (id !== s.cid) return;
    const miss = [!have.pm && 'radio and Ethernet counters', !have.live && 'live trace', !have.insight && 'Insight files'].filter(Boolean);
    const part = i => table({
      caption: GROUPS[i], wrap: true, rows: rows.filter(f => f.group === i), key: f => f.path,
      columns: [{ key: 'name', label: 'File', width: '54%', render: (v, f) => fileLink({ root, path: f.path, label: v, size: f.size }) }, { key: 'what', label: 'What it is', render: v => h('span.small.mut', v) }],
    });
    fill(files,
      h('div.row', h('span.small.mut', `${fmt.int(rows.length)} files, ${fmt.bytes(rows.reduce((a, f) => a + f.size, 0))}`), h('span.sp'),
        linkBtn('Download the case (.tar.gz)', apiUrl('export', { root, path }), { cls: 'sm', icon: 'down' })),
      miss.length > 0 && s.caseState() === 'done' && note('info', `Not kept in this case: ${miss.join(', ')}.`),
      GROUPS.map((g, i) => rows.some(f => f.group === i) && h('div.an-files', h('h4', g), part(i))));
  }
  s.on('case', load);
  s.on('answer', () => { cid = null; load() });
  return { el, show() { shown = true; load(); whole.update() }, hide() { shown = false }, update: () => whole.update() };
}

/** Dataset archive and reports of the experiment, with the buttons that build them. */
export function experimentData(name) {
  const el = h('div.stack'), root = 'exp:' + name;
  const build = what => async () => {
    await api.post(`${exp(name)}/${what}`, {});
    await loadExp(name);
    bus.emit('stages');
    update();
  };
  const open = x => x.endsWith('.html') ? h('a.btn.sm', { href: `/api/${exp(name)}/site/${x}`, target: '_blank', rel: 'noopener' }, icon('eye', 13), x.split('/').pop()) : fileLink({ root, path: x });
  function update() {
    const e = state.exp;
    if (!e) return;
    const st = e.stages || {}, busy = Object.keys(st).find(k => st[k].state === 'running');
    const why = busy ? `${jobTitle(busy)} is running.` : e.cases.some(c => c.state === 'done') ? '' : 'No case is finished yet.';
    const part = (stage, title, text, first, again, files) => {
      const x = st[stage] || {};
      return h('div.an-part', h('div.row', h('h4', title), x.state ? pill(x.state) : pill('waiting', 'not built'), x.finished && h('span.dim.xs', x.finished + ' UTC')), h('p.small.mut', text),
        x.state === 'failed' && note('fail', x.error || 'The stage failed.', h('p', fileLink({ root, path: `logs/stage_${stage}.log` }))),
        h('div.row', btn(files.length ? again : first, build(stage), { cls: 'sm', icon: 'box', disabled: !!why, title: why }), files.map(open)));
    };
    fill(el,
      part('dataset', 'Dataset', 'Results tables, the input of Magneton, the true root causes and the kept Insight files of every finished case.', 'Build the dataset', 'Build it again', e.exports.map(x => 'exports/' + x)),
      part('report', 'Reports', 'Word summary, figures, tables and a page with every case, made by the report tools of the repository.', 'Build the reports', 'Build them again', e.reports),
      why && h('span.small.mut', why));
  }
  update();
  return { el, update };
}
