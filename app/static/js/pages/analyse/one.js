/* View "One case": four cards with the story, left the map with the time below it, right the tabs.  The state is in store.js;
   the parts talk to each other through it only. */
import { bus, caseLabel, link, mem, setQuery, state } from '../../core.js';
import { h, fill, btn, drawer, linkBtn, note, pill, spinner, splitter, table, tabs } from '../../ui.js';
import { failureNote } from '../../parts/failure.js';
import { createStore } from './store.js';
import { story } from './story.js';
import { mapView } from './mapview.js';
import { timeBar } from './timebar.js';
import { storyboard } from './board.js';
import { magnetonTab } from './magneton.js';
import { alarmsTab } from './alarms.js';
import { radioTab } from './radio.js';
import { spreadTab } from './spread.js';
import { dataTab } from './data.js';
import { rankText, runTitle, ownRun, stageTitle } from './words.js';

const TABS = [['magneton', 'Magneton', magnetonTab], ['alarms', 'Alarms', alarmsTab], ['radio', 'Radio', radioTab], ['spread', 'Spread', spreadTab], ['data', 'Data', dataTab]];

/** The case list as a drawer: search, state, ranks; a row opens the case. */
function caseList(current, open) {
  const all = state.exp.cases, find = h('input', { type: 'search', placeholder: 'network, scenario or state', 'aria-label': 'search the cases' });
  const rank = p => c => ((c.ranks || {})[p] || {}).magneton;
  const place = (p, label, title) => ({ key: p, label, num: true, title, sort: (v, c) => rank(p)(c), fmt: (v, c) => rankText({ status: 'ok', rank: rank(p)(c), universe: c.universe }) });
  const tb = table({
    caption: 'cases', rows: all, key: c => c.case_id, selected: current, height: 'calc(100vh - 190px)', empty: 'No case matches.', onRow: c => { d.close(); open(c.case_id) },
    columns: [{ key: 'case_id', label: 'Case', render: (v, c) => h('span', { title: v }, caseLabel(c)) }, { key: 'target', label: 'Fault at', fmt: v => v ? String(v).replace(/^g:/, 'group ').split(':')[0] : 'none' },
      { key: 'state', label: 'State', render: v => pill(v || 'waiting') }, place('window', 'Window', `place of the true root cause in the answer of ${runTitle(ownRun())}`), place('onset', 'Onset', 'the same with the input Onset, which uses the known start of the fault')],
  });
  const text = c => [c.case_id, caseLabel(c), c.state, c.target, c.faults].join(' ').toLowerCase();
  find.addEventListener('input', () => { const q = find.value.trim().toLowerCase(); tb.set(all.filter(c => text(c).includes(q))) });
  const d = drawer({ title: `Cases of ${state.name}`, width: 680, body: h('div.stack', find, tb) });
  find.focus();
}

/** q = query of the address, onCase(case id) is told about every other case; returns {el, bar, open, update, destroy} */
export function oneCase(name, q, { onCase }) {
  const s = createStore(name, q), bar = h('div.an-pickcase'), notes = h('div.an-state'), body = h('div.an-tab'), el = h('div.an-one');
  const map = mapView(s, { go: openTab }), time = timeBar(s), board = storyboard(s, map, { stop: time.stop }), made = {};
  let tab = [q.tab, mem.get('an.tab'), 'magneton'].find(t => TABS.some(x => x[0] === t)), cur = null, seen = '';
  const tabBar = tabs({ label: 'analysis of the case', value: tab, onChange: openTab, items: TABS.map(([id, label]) => ({ id, label })) });
  body.append(h('div.an-first', spinner('reading the case')));
  el.append(notes, story(s, { go: openTab, showRoot: map.showRoot, measure: map.measure }),
    splitter(h('div.an-left-side', map.el, time.el), h('section.panel.an-right', tabBar, body), { share: .56, min: 380, store: 'analyse' }));

  /** Tabs are built when they are first opened. */
  function openTab(id) {
    tab = id;
    tabBar.set(id);
    mem.set('an.tab', id);
    setQuery({ tab: id });
    if (cur && cur.hide) cur.hide();
    cur = made[id] = made[id] || TABS.find(x => x[0] === id)[2](s, map);
    fill(body, cur.el);
    if (cur.show) cur.show();
  }

  /* ---------- the bar above the cards */
  function pickers() {
    const all = state.exp.cases, i = all.findIndex(c => c.case_id === s.cid), by = new Map(), ready = s.data && s.caseState() === 'done';
    for (const c of all) {
      const k = `${c.set}/${c.topo}${c.fidelity === 'high' ? ' (high fidelity)' : ''}`;
      by.set(k, [...(by.get(k) || []), c]);
    }
    const option = c => h('option', { value: c.case_id, selected: c.case_id === s.cid }, caseLabel(c) + (c.state === 'done' ? '' : ', ' + (c.state || 'waiting')));
    const step = (d, ic, label) => btn('', () => open(all[(i + d + all.length) % all.length].case_id), { cls: 'icon', icon: ic, label, title: label });
    fill(bar, step(-1, 'back', 'previous case'),
      h('select', { 'aria-label': 'case', onchange: e => open(e.target.value) }, [...by].map(([label, l]) => h('optgroup', { label }, l.map(option)))),
      step(1, 'next', 'next case'), btn('List', () => caseList(s.cid, open), { icon: 'search' }), h('span.sp'),
      btn('Storyboard', board.open, { icon: 'play', disabled: !board.ready(), title: board.ready() ? 'the case in four pictures: fault, first alarm, the widest effect, the answer of Magneton' : 'this needs a finished case with a fault and its no-fault case (BASE)' }),
      btn('Run Magneton again', () => { openTab('magneton'); cur.again() }, { cls: 'pri', icon: 'target', disabled: !ready, title: ready ? 'with another version or other options' : 'this needs a finished case' }));
  }
  /** What is special about this case: waiting, running, failed, no management tree. */
  function special() {
    const c = state.exp.cases.find(x => x.case_id === s.cid) || {}, st = s.caseState(), to = (text, page, ic) => linkBtn(text, link(['exp', name, page], { case: s.cid }), { cls: 'sm', icon: ic });
    seen = st + (c.stage || '');
    fill(notes,
      st === 'failed' ? failureNote(c, h('p.small', 'What was finished before is shown below. The logs are in the tab Data.'))
        : st === 'running' ? note('info', h('div.row', spinner(`This case is running${c.stage ? ', stage: ' + stageTitle(c.stage) : ''}.`), to('Watch it live', 'live', 'wave')))
          : st !== 'done' && note('warn', h('div.row', h('span', `This case is ${st}. The map shows the planned fault.`), to('Check and run', 'check', 'play'))),
      s.data.have.events_error && note('fail', h('p', 'The alarms of this case cannot be read; the rest is shown. ' + s.data.have.events_error)),
      s.graph && s.graph.probe_error && note('warn', `The network is shown without the management tree: ${s.graph.probe_error}`));
    notes.hidden = !notes.childElementCount;
  }

  async function open(cid) {
    time.stop();
    board.close();
    onCase(cid);
    el.classList.add('loading');
    try { await s.open(cid, state.exp.config) } catch (e) {
      notes.hidden = false;
      fill(notes, note('fail', h('p', e.message), btn('Try again', () => open(cid), { icon: 'refresh', cls: 'sm' })));
    } finally { el.classList.remove('loading') }
    pickers();
  }
  s.on('case', () => {
    special();
    setQuery({ view: 'case', case: s.cid, t: null, ...s.query() });
    bus.emit('stages');          // the links of the header carry the case
    if (!cur) openTab(tab);
    if (q.t) s.setTime(q.t === 'input' ? 'input' : 'at', +q.t || 0);
    q.t = null;
  });
  s.on('alarms', () => { if (!bar.contains(document.activeElement)) pickers() });        // the replay has come: the storyboard is ready
  return {
    el, bar, open,
    /** a new answer of GET exp/<name>; the results are read again when the case has ended */
    update(e) {
      const c = e.cases.find(x => x.case_id === s.cid);
      if (c && s.data && s.caseState() + (c.stage || '') !== seen) {
        special();
        if (c.state === 'done' || c.state === 'failed') s.open(s.cid, e.config).catch(() => {});
        else for (const ev of ['answer', 'alarms']) s.emit(ev);
      }
      if (!bar.contains(document.activeElement)) pickers();
      for (const t of Object.values(made)) if (t.update) t.update();
    },
    destroy() {
      s.close();
      for (const p of [time, board, map, ...Object.values(made)]) if (p.destroy) p.destroy();
    },
  };
}
