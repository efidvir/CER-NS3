/* Tab "Alarms": waterfall of the sites sorted by hops from the true root, alarms by type and by site, and the rows with
   filters.  The counts come from the replay arrays, the rows from GET events; in the mode "Magneton's input" both come from the
   input file.  The alarm set and the time are those of the map (in the waterfall the moment is a line); a selected site or link
   filters everything here. */
import { api, exp, fmt, DASH } from '../../core.js';
import { h, fill, icon, btn, emptyState, fileLink, note, seg, spinner, table } from '../../ui.js';
import { bars, gantt, timeBands } from '../../charts.js';
import { Replay } from './store.js';
import { SEVERITIES, clockSpan, plural, protoTitle, scenario, sevToken, sevWord, whyEmpty } from './words.js';

const VIEWS = [['fall', 'Waterfall'], ['type', 'By type'], ['site', 'By site'], ['rows', 'Table'], ['bg', 'Background']];
/** the waterfall draws at most so many sites and alarms; the note below it says what is missing */
const MAX_LANES = 120, MAX_ITEMS = 6000;
/** rows of the first answer of GET events, and the most that one answer holds */
const PAGE = 500, PAGE_MAX = 20000;

export function alarmsTab(s, map) {
  const el = h('div.stack'), top = h('div.an-filter'), say = h('div.small.mut'), box = h('div');
  let view = 'fall', key = '', sev = '', chart = null, asked = 0, limit = PAGE, shown = false, wait = 0, mode = s.mode, got = { key: '', r: null };
  el.append(top, say, box);
  const views = seg({ label: 'how the alarms are shown', value: view, items: VIEWS.map(([value, label]) => ({ value, label })), onChange: v => { view = v; draw() } });
  const keySel = h('select', { 'aria-label': 'alarm type', onchange: () => { key = keySel.value; draw() } });
  const sevSel = h('select', { 'aria-label': 'severity', onchange: () => { sev = sevSel.value; draw() } },
    h('option', { value: '' }, 'all severities'), SEVERITIES.map(x => h('option', { value: x }, sevWord(x))));
  const setSeg = seg({ label: 'alarm set', value: 'fault', items: [{ value: 'fault', label: 'Fault-caused' }, { value: 'all', label: 'All' }], onChange: v => s.setFault(v === 'fault') });
  const selBox = h('span.row');
  top.append(views, setSeg, keySel, sevSel, selBox);

  /* ---------- filter, the same for every view */
  const input = () => s.mode === 'input';
  /** the alarms of one moment, except in the waterfall, which shows the time itself */
  const moment = () => s.mode === 'at' && view !== 'fall';
  /** Every alarm of the chosen set as {t, end (null = open, t = one moment), node, link, key, title, sev, fault}. */
  function items() {
    if (input()) return s.input().rows.map(x => ({ ...x, end: x.t, key: x.name, title: x.name }));
    const r = s.replay.r, f = s.faultOnly();
    return r.alarms.filter(x => !f || x[5] === 1).map(x => ({
      t: x[0], end: Replay.end(x) === Infinity ? null : x[1], node: x[2], link: x[3] < 0 ? null : r.links[x[3]], key: r.keys[x[4]], title: r.key_info[x[4]].title, sev: r.key_info[x[4]].severity, fault: x[5] === 1,
    }));
  }
  function match(all) {
    const at = moment(), node = s.sel ? s.sel.node : undefined, link = s.sel ? s.sel.link : undefined;
    return all.filter(x => (!key || x.key === key) && (!sev || x.sev === sev) && (node === undefined || x.node === node) && (link === undefined || x.link === link)
      && (!at || (x.t <= s.t && (x.end === null || x.end > s.t))));
  }
  const why = all => [
    input() ? `alarms in Magneton's input, ${protoTitle(s.proto)}, by the time they reached the management system (${clockSpan(...s.range())})`
      : (s.faultOnly() ? 'fault-caused alarms' : 'alarms') + (moment() ? ` active at ${fmt.clock(s.t)}` : ' of the whole run'),
    s.selName(), key && (all.find(x => x.key === key) || { title: key }).title, sev && sevWord(sev)].filter(Boolean).join(', ');
  function filters(all) {
    const n = new Map();
    for (const a of all) { const q = n.get(a.key) || { n: 0, title: a.title }; q.n++; n.set(a.key, q) }
    if (all.length && key && !n.has(key)) key = '';
    fill(keySel, h('option', { value: '' }, 'all alarm types'),
      [...n].sort((a, b) => b[1].n - a[1].n).map(([k, q]) => h('option', { value: k, selected: k === key }, `${q.title} (${fmt.int(q.n)})`)));
    setSeg.set(s.faultOnly() ? 'fault' : 'all');
    fill(selBox, s.sel
      ? h('button.chip.on', { type: 'button', title: 'show all sites and links again', onclick: () => s.select(null, 'alarms') }, s.selName(), icon('x', 11))
      : h('span.dim.xs', 'a click on the map filters'));
    for (const x of [setSeg, keySel, sevSel]) x.hidden = view === 'bg' || (x === setSeg && (input() || !s.canFault()));
  }
  /** the alarms with original codes stand in a file of their own: only Magneton's input has both kinds */
  function codes() {
    const n = (s.data.orig_symptoms || {})[s.proto];
    return s.proto.endsWith('_orig') && !input() && h('div.row.small.mut', `${n === undefined ? 'The' : fmt.int(n)} alarms with original codes of this input are not in this list.`,
      btn("Show Magneton's input", () => s.setTime('input'), { cls: 'sm' }), fileLink({ root: 'exp:' + s.name, path: `cases/${s.cid}/alarms_orig.csv` }));
  }
  const clean = () => { if (chart) chart.destroy(); chart = null };

  /* ---------- waterfall */
  function waterfall(list) {
    const d = s.data, by = new Map(), f = d.times.fault;
    for (const a of list) { if (!by.has(a.node)) by.set(a.node, []); by.get(a.node).push(a) }
    const sites = [...by.keys()].sort((a, b) => (s.hops(a) ?? 99) - (s.hops(b) ?? 99) || by.get(a)[0].t - by.get(b)[0].t);
    const item = x => ({ t0: x.t, t1: x.end, kind: x.sev || 'INDETERMINATE', label: x.title, tip: x.link ? 'link ' + x.link : '' });
    let left = MAX_ITEMS, drawn = 0;
    const lanes = sites.slice(0, MAX_LANES).map(n => {
      const a = by.get(n).slice(0, Math.max(0, left));
      left -= a.length; drawn += a.length;
      return { id: n, label: (d.label.scoreable ? (s.hops(n) ?? '-') + ' · ' : '') + s.nodeName(n), items: a.map(item) };
    });
    /* fault-caused alarms: from shortly before the fault until the last one */
    const end = f && Math.min(d.times.sim_s, list.reduce((z, a) => Math.max(z, a.t), f[1]) + 1800);
    const [x0, x1] = f && s.faultOnly() ? [Math.max(0, f[0] - 900), end] : s.range();
    const kinds = SEVERITIES.filter(x => lanes.some(l => l.items.some(i => i.kind === x))).reverse().map(id => ({ id, name: sevWord(id), color: sevToken(id) }));
    const pick = (x, lane) => lane && s.select({ node: lane.id }, 'alarms');
    const opt = {
      title: 'Alarms per site over time', sub: d.label.scoreable ? 'number before the name: hops from the true root cause' : '', lanes, kinds, x0, x1,
      start_epoch: d.times.start_epoch, group: 'an-case', maxHeight: Math.max(230, (el.closest('.an-tab') || el).clientHeight - 315), file: 'alarms_' + d.case.topo,
      bands: timeBands({ onset: d.case.faults ? d.times.onset : null, win: input() ? null : d.times.win }, d.truth || []), onClick: pick, onPick: pick,
      note: drawn < list.length ? `${fmt.int(drawn)} of ${fmt.int(list.length)} alarms on ${lanes.length} of ${sites.length} sites are drawn. Choose a site, a type or the fault-caused alarms to see the rest.` : '',
    };
    if (chart && chart.fall) chart.update(opt);
    else { clean(); fill(box); chart = Object.assign(gantt(box, opt), { fall: true }) }
    line();
  }
  /** the moment of the map as a line; after the chart has drawn itself */
  const line = () => setTimeout(() => { if (chart && chart.fall) chart.setCursor(s.mode === 'at' ? s.t : null) }, 60);

  /* ---------- by type, with the alarms that the scenario should raise */
  function byType(list) {
    const n = new Map(), b = h('div');
    for (const a of list) n.set(a.key, { a, n: (n.get(a.key) || { n: 0 }).n + 1 });
    const rows = [...n.values()].sort((x, y) => y.n - x.n).map(({ a, n: value }) => (
      { id: a.key, label: a.title, value, color: sevToken(a.sev), tip: `${sevWord(a.sev)}, ${input() ? 'type in the symptom model' : 'key'} ${a.type || a.key}` }));
    clean();
    fill(box, s.faultOnly() && !s.sel && !moment() ? expected(list) : null, b);
    chart = bars(b, {
      title: 'Alarms by type', sub: 'a click filters by the type', items: rows, selected: key, names: ['alarms'], maxHeight: 460, file: 'alarm_types_' + s.data.case.topo,
      note: 'Colour: red critical, orange major, yellow minor, grey warning, blue without a severity.', onClick: q => { key = key === q.id ? '' : q.id; draw() },
    });
  }
  function expected(list) {
    const seen = new Map();
    for (const a of list) seen.set(a.title, (seen.get(a.title) || 0) + 1);
    const several = (s.data.truth || []).length > 1 && h('p.small.mut', 'The numbers count the alarms of all faults of this case together.');
    const chip = t => h('span.chip', { class: seen.has(t) ? 'an-seen' : 'an-not' }, icon(seen.has(t) ? 'check' : 'x', 11), t, seen.has(t) && h('b.num', fmt.int(seen.get(t))));
    return [several, ...[...new Set((s.data.truth || []).map(t => scenario(t.id)).filter(Boolean))].map(sc => h('div.an-expect', h('h3', `Expected of ${sc.label}`),
      (sc.signature || []).length ? h('div.chips', sc.signature.map(chip)) : h('p.small', 'This scenario raises no alarm: it shows in the traffic and radio series only.'),
      sc.signature_note && h('p.small.mut', sc.signature_note)))];
  }

  /* ---------- by site */
  function bySite(list) {
    const d = s.data, m = s.answer(), by = new Map(), f0 = (d.times.fault || [])[0], twin = d.have.base_twin && !input(), place = new Map((m ? m.ranking : []).map(x => [x.node, x.rank]));
    for (const a of list) {
      if (a.node === null) continue;
      const q = by.get(a.node) || { id: a.node, n: 0, f: 0, t: Infinity };
      q.n++;
      if (a.fault) { q.f++; q.t = Math.min(q.t, a.t) }
      by.set(a.node, q);
    }
    const rows = [...by.values()].map(q => ({ ...q, name: s.nodeName(q.id), hop: s.hops(q.id), after: q.f && f0 !== undefined ? q.t - f0 : null, rank: place.get(q.id) ?? null, root: d.label.root_nodes.includes(q.id) }));
    const max = Math.max(1, ...rows.map(q => q.n));
    clean();
    fill(box, map.follow(table({
      caption: 'alarms by site', rows, key: q => q.id, height: 'calc(100vh - 430px)', sort: { key: 'n', desc: true }, selected: s.sel ? s.sel.node : undefined, onRow: q => s.select({ node: q.id }, 'alarms'),
      columns: [
        { key: 'name', label: 'Site', render: (v, q) => h('span.an-site', q.root && icon('diamond', 13), v) },
        d.label.scoreable && { key: 'hop', label: 'Hops', num: true, title: 'from the nearest true root', fmt: fmt.int },
        { key: 'n', label: 'Alarms', num: true, render: v => h('span.an-score', h('span', h('i.red', { style: { width: Math.max(1, 46 * v / max) + 'px' } })), h('span.num', fmt.int(v))) },
        twin && { key: 'f', label: 'Fault-caused', num: true, fmt: fmt.int },
        twin && f0 !== undefined && { key: 'after', label: 'First after', num: true, title: 'time from the start of the fault to the first fault-caused alarm', fmt: v => v !== null && v < 1 ? 'at once' : fmt.dur(v) },
        m && { key: 'rank', label: 'Magneton', num: true, title: 'place in the answer shown', fmt: fmt.rank },
      ].filter(Boolean),
    }), q => q.id));
  }

  /* ---------- rows from the server */
  async function rowsView() {
    const my = ++asked, r0 = s.replay.r, at = s.mode === 'at';
    const keys = key || (sev ? r0.keys.filter((k, i) => r0.key_info[i].severity === sev).join(',') : null);
    if (!box.querySelector('table')) fill(box, spinner('reading the alarms'));
    /* at a moment all rows come once and the active ones are picked here, so that the player does not ask again and again */
    const ask = { case: s.cid, fault: s.faultOnly() ? 1 : null, node: s.sel && s.sel.node, link: s.sel && s.sel.link, key: keys, limit: at ? PAGE_MAX : limit }, id = JSON.stringify(ask);
    if (got.key !== id) { const x = await api.get(exp(s.name) + '/events', ask); if (my !== asked || view !== 'rows') return; got = { key: id, r: x } }
    const r = got.r, active = x => x.t <= s.t && (x.state === 'RAISED' || (x.t_end !== null && x.t_end > s.t));
    const rows = at ? r.rows.filter(active) : r.rows, more = r.total > r.rows.length;
    const tb = table({
      caption: 'alarm rows', rows, key: x => x, height: 'calc(100vh - 450px)', empty: 'No alarm passes the filter.', onRow: x => s.select(x.link ? { link: x.link } : { node: x.node }, 'alarms'),
      columns: [
        { key: 't', label: 'Raised', fmt: v => fmt.clock(v) },
        { key: 't_end', label: 'Cleared', title: 'event = one moment, open = not cleared before the end',
          sort: (v, x) => v ?? (x.state === 'EVENT' ? x.t : 1e12), fmt: (v, x) => v !== null ? fmt.clock(v) : x.state === 'EVENT' ? 'event' : 'open' },
        { key: 'node', label: 'Site', sort: s.nodeName, fmt: v => s.nodeName(v) },
        { key: 'link', label: 'Link', render: (v, x) => v && h('span.nowrap', v + (x.carrier ? ' #' + x.carrier : '')) },
        { key: 'title', label: 'Alarm', render: (v, x) => h('span', { title: x.key }, v) },
        { key: 'severity', label: 'Severity', sort: v => SEVERITIES.indexOf(v), render: v => h('span.an-sev', h('i', { style: { background: `var(${sevToken(v)})` } }), sevWord(v)) },
        s.canFault() && { key: 'fault', label: 'Fault', title: 'caused by the fault', render: v => v ? h('span.an-root', icon('diamond', 12)) : v === false && h('span.dim', 'no') },
      ].filter(Boolean),
    });
    const n = fmt.int(r.rows.length), cut = more ? `, among the first ${n} of ${fmt.int(r.total)} rows` : '';
    const text = at ? `${plural(rows.length, 'row')} active at this moment${cut}` : `${n} of ${plural(r.total, 'row')}`;
    fill(box, map.follow(tb, x => x.node), h('div.row', h('span.small.mut', text),
      more && !at && limit < PAGE_MAX && btn(`Show ${fmt.int(Math.min(limit * 10, r.total))}`, () => { limit = Math.min(PAGE_MAX, limit * 10); draw() }, { cls: 'sm' })));
  }

  /** the rows of Magneton's input file */
  function inputRows(list) {
    clean();
    fill(box, map.follow(table({
      caption: "alarms in Magneton's input", rows: list, key: x => x, height: 'calc(100vh - 450px)', empty: 'No alarm passes the filter.', onRow: x => s.select(x.link ? { link: x.link } : { node: x.node }, 'alarms'),
      columns: [
        { key: 't', label: 'Arrived', title: 'when the alarm reached the management system', fmt: v => fmt.clock(v) }, { key: 'node', label: 'Site', sort: v => v === null ? null : s.nodeName(v), fmt: v => v === null ? DASH : s.nodeName(v) },
        { key: 'link', label: 'Link', render: v => v && h('span.nowrap', v) }, { key: 'title', label: 'Alarm' }, { key: 'type', label: 'Type for Magneton', title: 'type in the symptom model', render: v => v && h('span.mono.small', v) },
        { key: 'sev', label: 'Severity', sort: v => SEVERITIES.indexOf(v), render: v => h('span.an-sev', h('i', { style: { background: `var(${sevToken(v)})` } }), sevWord(v)) }],
    }), x => x.node), h('span.small.mut', plural(list.length, 'row')));
  }

  /* ---------- what else happened: the background effects of truth.json */
  function background() {
    const bg = s.data.background, end = s.data.times.sim_s, sel = s.sel && (s.sel.link || String(s.sel.node)), at = b => String(b.target).split('#')[0];
    clean();
    if (!bg) return fill(box, emptyState({ icon: 'info', title: 'No list of the background', text: 'truth.json is missing in this case.' }));
    const go = b => { const t = at(b); s.select(/^\d+-\d+$/.test(t) ? { link: t } : /^\d+$/.test(t) ? { node: +t } : null, 'alarms') };
    fill(box, h('p.small.mut', 'Fades, chronic faults, stuck counters and scheduled work that the simulator adds with or without the fault. They explain the alarms that the fault did not cause.'),
      table({
        caption: 'background effects', rows: sel ? bg.filter(b => at(b) === sel || (s.sel.node !== undefined && at(b).split('-').includes(sel))) : bg, key: x => x,
        height: 'calc(100vh - 450px)', sort: { key: 't0' }, empty: 'No background effect at this element.', onRow: go,
        columns: [
          { key: 'kind', label: 'Effect', fmt: v => String(v || '').replace(/_/g, ' ') }, { key: 'target', label: 'Where' },
          { key: 't0', label: 'From', num: true, fmt: v => v <= 0 ? 'start' : fmt.clock(v) }, { key: 't1', label: 'To', num: true, fmt: v => v >= end ? 'end' : fmt.clock(v) },
          { key: 'params', label: 'Details', sortable: false, fmt: v => Object.entries(v || {}).map(([k, x]) => `${k} ${x}`).join(', ') }],
      }));
  }

  /* ---------- all of it */
  function draw() {
    if (!shown || !s.data) return;
    top.hidden = !s.data.have.events;
    if (s.data.have.events_error) { clean(); fill(say); return fill(box, note('fail', h('p', 'The alarms of this case cannot be read: ' + s.data.have.events_error))) }
    if (!s.data.have.events) { clean(); fill(say); return fill(box, emptyState({ icon: 'bolt', title: 'No alarms yet', text: whyEmpty(s.caseState()) })) }
    if (!s.replay) { clean(); fill(say); return fill(box, s.replayError ? note('fail', s.replayError) : spinner('reading the alarms')) }
    if (view === 'bg') { filters([]); fill(say, plural((s.data.background || []).length, 'background effect') + ' in this case'); return background() }
    const file = input() && s.input();
    if (input() && !(file && file.rows)) { asked++; clean(); filters([]); fill(say); return fill(box, file ? note('fail', h('p', "Magneton's input cannot be shown: " + file.error)) : spinner("reading Magneton's input")) }
    const all = items();
    filters(all);
    if (view === 'rows' && !input()) { fill(say, 'Rows: ' + why(all), codes()); clean(); return rowsView().catch(e => fill(box, note('fail', e.message))) }
    asked++;
    const list = match(all);
    fill(say, h('b.num', fmt.int(list.length)), ' ' + why(all), codes());
    if (list.length) return ({ fall: waterfall, type: byType, site: bySite, rows: inputRows })[view](list);
    clean();
    const text = s.faultOnly() ? 'The fault caused no alarm that passes this filter. Choose "All" to see the background, or look at the tab Radio.' : 'No alarm passes this filter.';
    fill(box, emptyState({ icon: 'bolt', title: 'No alarm here', text, action: s.sel && btn('Show all sites', () => s.select(null, 'alarms'), { cls: 'sm' }) }));
  }
  /** many changes a second while the player runs: at most eight pictures, or two questions to the server */
  const soon = () => { if (shown && !wait) wait = setTimeout(() => { wait = 0; draw() }, view === 'rows' ? 500 : 120) };
  s.on('case', () => { key = sev = sevSel.value = ''; limit = PAGE; got = { key: '', r: null }; clean(); soon() });
  s.on('time', () => {
    const same = mode === s.mode;
    mode = s.mode;
    if (same && view === 'fall') line(); else if (view !== 'bg') soon();
  });
  for (const ev of ['alarms', 'sel', 'answer']) s.on(ev, soon);
  return { el, show() { shown = true; draw() }, hide() { shown = false }, destroy() { clearTimeout(wait); clean() } };
}
