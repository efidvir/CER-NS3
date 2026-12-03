/* Four cards above the map, read from left to right: where was the fault, what did it cause, what did Magneton answer, was
   it right.  The headings are buttons that show their part on the map or in its tab. */
import { api, exp, fmt, DASH } from '../../core.js';
import { h, fill, icon, tip } from '../../ui.js';
import { clockSpan, dur, faultPlaces, faultTitle, found, judge, paramText, place, plural, protoText, protoTitle, rankText, runTitle, whyEmpty } from './words.js';

const VERDICT_ICON = { ok: 'check', warn: 'warn', fail: 'x' };
/** faults that can stay below every alarm limit and show in the radio series of their own link; the others stop or shift traffic */
const RADIO = ['P-1', 'P-5', 'P-6', 'P-12', 'P-15', 'P-16', 'P-29'];

/** s = store, go(tab) opens a tab, showRoot() moves the map to the true root, measure(id) colours the links of the map */
export function story(s, { go, showRoot, measure }) {
  const el = h('div.an-story');
  let quiet = null;         // {cid, text, why, show()}: what changed on the links, for a fault without an alarm
  const card = (kind, shape, head, onHead, main, ...sub) => h('section.an-card', { class: kind, 'aria-label': head },
    h('span.an-shape', shape),
    h('div.an-txt', onHead ? h('button.an-go', { type: 'button', onclick: onHead }, head) : h('span.an-go', head),
      h('div.an-main', { title: main }, main), h('div.an-sub', sub)));
  const line = (...k) => h('div.ell', { title: k.join('') }, k);

  function fault() {
    const d = s.data, t = d.truth || [], bg = (d.background || []).length, head = d.truth_from === 'preview' ? 'The planned fault' : 'The fault';
    const put = (main, on, ...sub) => card('truth', icon('diamond', 20), head, on, main, ...sub);
    if (!d.case.faults) return put('No fault', null, line('The no-fault twin (BASE) of this network:'), line('same seed, same background'));
    if (!t.length) return put(DASH, null, line('truth.json is missing in this case.'));
    /* what the run drew or changed: the texts of truth.json, the part of the equipment, the VPN services that stop */
    const vpns = f => (f.vpn_ids || []).length, more = f => [...((f.notes || []).length ? f.notes : [f.component && 'part of the equipment: ' + String(f.component).replace(/_/g, ' ')]), vpns(f) && plural(vpns(f), 'VPN service') + ' affected'].filter(Boolean);
    if (t.length > 1) {
      const span = clockSpan(Math.min(...t.map(x => x.t0)), Math.max(...t.map(x => x.t1 ?? d.times.sim_s)));
      const extra = t.flatMap(f => more(f).map(x => `${f.label}: ${x}`)).join('; ');
      return put(`${t.length} faults`, showRoot, line(t.map(x => `${x.label} ${x.target}`).join(', ')), line(span, bg ? `, ${fmt.int(bg)} background effects` : ''), extra && line(extra));
    }
    const f = t[0], end = f.t1 ?? d.times.sim_s, p = paramText(f), extra = more(f).join('; ');
    return put(faultTitle(f), showRoot, line(place(f.target, s.graph)), line(`${clockSpan(f.t0, f.t1)} (${dur(end - f.t0)})`, p ? ', ' + p : ''), extra && line(extra));
  }

  /** What a fault without an alarm changed, against the no-fault case; drawn when the answer has come. */
  async function askQuiet() {
    const d = s.data, cid = s.cid, f = (d.truth || [])[0];
    if (quiet && quiet.cid === cid) return;
    quiet = { cid };
    if (!d.have.pm || !f) return;
    try {
      const x = await (RADIO.includes(f.id) && f.root_links.length && d.have.twin_pm ? radioOf(f) : trafficOf());
      if (cid === s.cid) { quiet = { cid, ...x }; draw() }
    } catch (e) { /* the card stays without this line */ }
  }
  async function trafficOf() {
    const k = await api.get(exp(s.name) + '/linkkpi', { case: s.cid, metric: 'tput_drop' }), l = Object.entries(k.values).filter(x => x[1] !== null).sort((a, b) => b[1] - a[1])[0];
    const w = l && k.worst[l[0]], where = w && w.dir ? `${s.nodeName(w.dir[0])} to ${s.nodeName(w.dir[1])}` : l && s.linkName(l[0]);
    return { text: !l || l[1] < .05 ? 'traffic lost: none on any link' : `traffic lost: up to ${fmt.num(l[1], 1)} ${k.unit} on ${where}`, show: () => measure('tput_drop'),
      why: `Mean of the fault window, against ${k.basis === 'before' ? 'the time before the fault' : 'the no-fault case'}. A click colours the links.` };
  }
  /** receive and transmit level, errored seconds, MSE and modulation of the faulted link, every carrier and direction against the same one without the fault */
  async function radioOf(f) {
    const d = s.data, link = f.root_links[0], ask = c => api.get(exp(s.name) + '/pm', { case: c, link }), [now, was] = await Promise.all([ask(s.cid), ask(d.twin)]), t1 = f.t1 ?? d.times.sim_s;
    const bins = now.t.map((t, i) => t + now.bin_s > f.t0 && t < t1 ? i : -1).filter(i => i >= 0);
    let es = 0, mse = 0, rsl = 0, tsl = 0, prof = null;
    for (const r of now.radio) {
      const q = was.radio.find(x => x.side === r.side && x.carrier === r.carrier);
      for (const i of q ? bins : []) {
        es += (r.es[i] || 0) - (q.es[i] || 0);
        if (r.rsl_min[i] !== null && q.rsl_min[i] !== null) rsl = Math.max(rsl, q.rsl_min[i] - r.rsl_min[i]);
        if (r.tsl_max[i] !== null && q.tsl_max[i] !== null) tsl = Math.max(tsl, r.tsl_max[i] - q.tsl_max[i]);
        if (r.mse_max[i] && q.mse_max[i]) mse = Math.max(mse, r.mse_max[i] - q.mse_max[i]);
        if (r.prof_min[i] !== null && r.prof_min[i] < q.prof_min[i] && (!prof || r.prof_min[i] < prof[0])) prof = [r.prof_min[i], q.prof_min[i]];
      }
    }
    const l = [rsl >= 2 && `receive level down by up to ${fmt.num(rsl, 1)} dB`, tsl >= 2 && `transmit level up by up to ${fmt.num(tsl, 1)} dB (ATPC)`, es > 0 && plural(es, 'more errored second'), prof && `modulation down to profile ${prof[0]} (${prof[1]} without the fault)`, mse >= 1 && `MSE up to ${fmt.num(mse, 1)} dB higher`].filter(Boolean);
    return { text: l.length ? l.join(', ') : 'levels, errors and modulation of the link: no change', show: () => { s.select({ link }, 'story'); go('radio') },
      why: `${s.linkName(link)}, all carriers and both directions, against the no-fault case. A click opens the radio series.` };
  }

  function effect() {
    const d = s.data, a = d.alarms, head = d.case.faults ? 'What it caused' : 'What happened';
    const put = (main, ...sub) => card('cause', icon('bolt', 20), head, a && (() => go('alarms')), main, ...sub);
    if (!a) return put(DASH, d.have.events_error ? line('The alarms cannot be read: ', d.have.events_error) : whyEmpty(s.caseState()));
    const time = dur(d.times.sim_s), gone = a.suppressed ? `${plural(a.suppressed, 'background alarm')} of BASE (no fault) missing here` : '';
    const all = `of ${fmt.int(a.total)} in ${time}`;
    if (!d.case.faults) return put(plural(a.total, 'alarm'), line(`on ${plural(a.by_node.length, 'site')} in ${time}, all of them background`));
    if (a.fault_caused === null) return put(plural(a.total, 'alarm'), line('Which of them the fault caused is unknown:'), line(d.twin ? 'the no-fault case (BASE) is not finished.' : 'no BASE (no fault) has the same seed, calibration, times and realism steps. Copy BASE on the page Check and give it the same ones.'));
    if (!a.fault_caused) {
      askQuiet();
      const q = quiet && quiet.text && h('button.an-more', { type: 'button', title: `${quiet.text}. ${quiet.why}`, onclick: quiet.show }, quiet.text);
      return put('No alarm', line(`${all}; all of them also appear without the fault`), gone && line(gone), q);
    }
    const sites = a.by_node.filter(n => n.fault), [t0, t1] = d.times.fault;
    const first = Math.min(...sites.map(n => n.first_fault_t)) - t0, far = Math.max(...sites.map(n => s.hops(n.id) ?? 0));
    const hit = new Set(d.truth.flatMap(t => t.affected_nodes)), lost = s.replay ? [...s.replay.dark(t0, t1).keys()].filter(n => hit.has(n)).length : 0;
    return put(`${plural(a.fault_caused, 'alarm')} on ${plural(sites.length, 'site')}`, line(all, lost ? `; ${plural(lost, 'site')} out of reach` : ''),
      line(first < 1 ? 'the first at once' : 'the first after ' + dur(first), !d.label.scoreable ? '' : far ? `, up to ${plural(far, 'hop')} away` : ', at the true root only'), gone && line(gone));
  }

  function answer() {
    const m = s.answer(), r = m ? m.ranking : [];
    const put = (main, ...sub) => card('algo', h('span.an-ring', r.length ? '1' : '?'), "Magneton's answer", () => go('magneton'), main, ...sub);
    if (!m) return put(DASH, line('Magneton has not run on this case.'));
    const how = `${runTitle(m.run)}, ${protoTitle(m.protocol)}`;
    const largest = (/^no conflicts.*max component error (\d+(?:\.\d+)?)/.exec(m.notes || '') || [])[1];
    if (!r.length) return put('No site named', line(how), line(m.status === 'ok' ? 'The ranking is empty.' : largest ? `largest error of a site ${largest}, a conflict needs ${m.options.conflict_gate === 'strict' ? 1 : m.options.tau}` : m.notes || m.status));
    const hop = s.data.label.scoreable && r[0].node !== null ? s.hops(r[0].node) : null;
    return put(r[0].name, line(r.length > 1 ? 'then ' + r.slice(1, 4).map(x => x.name).join(', ') : 'no other site', `; ${plural(r.length, 'site')} ranked`),
      line(hop ? `${plural(hop, 'hop')} from the true root; ` : '', how));
  }

  function verdict() {
    const d = s.data, j = judge(s.answer(), d.label, d.truth, d.times), old = s.compared();
    const short = x => {
      if (!x) return 'not run';
      if (!d.label.scoreable) return x.ranking.length ? x.ranking[0].name : 'none';
      if (x.status !== 'ok') return 'no answer';
      const all = faultPlaces(x, d.truth);
      return all.length > 1 ? all.map(f => f.rank === null ? DASH : '#' + f.rank).join(' ') : found(x) ? '#' + x.rank : 'not ranked';
    };
    /* one button per protocol, so both results are always in view */
    const chips = s.protocols().map(p => tip(
      h('button.chip', { type: 'button', class: p === s.proto ? 'on' : '', 'aria-pressed': String(p === s.proto), onclick: () => s.setAnswer({ proto: p }) },
        protoTitle(p), h('b', short(s.find(s.run, p)))), protoText(p, d.times)));
    const was = old && d.label.scoreable && h('span.small.mut.ell', { title: `${runTitle(old.run)}, ${protoTitle(old.protocol)}` }, `${protoTitle(old.protocol)} was ${rankText(old)}`);
    return card('verdict ' + j.st, icon(VERDICT_ICON[j.st] || 'info', 20), 'Was it right?', null, j.word, h('div.an-why', { title: [j.text, j.tip].filter(Boolean).join('. ') }, j.text), h('div.chips', chips, was));
  }

  const draw = () => { if (s.data) fill(el, fault(), effect(), answer(), verdict()) };
  for (const ev of ['case', 'answer', 'alarms']) s.on(ev, draw);
  return el;
}
