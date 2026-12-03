/* New run (DESIGN.md 9.1): #/setup[?from=<experiment>|&topo=<set/name>].  Left the form in sections, right the map and
   the time of the run, below the verdict.  This file holds the settings (P) and what happens after a change; the parts:
   setup/model.js     settings, request, draft, estimate      setup/frame.js    sections, spine, search
   setup/networks.js  section Network                         setup/args.js     sections of the catalogue (fields.js, lists.js)
   setup/faults.js    section Faults (pick.js, choose.js, editor.js, guide.js)
   setup/stage.js     map, sketches, time (time.js)           setup/bar.js      verdict, problems, name, "Create and check" */
import { api, exp, fmt, go, link, mem } from '../core.js';
import { h, fill, btn, confirmBox, field, menu, note, splitter, toast } from '../ui.js';
import * as M from './setup/model.js';
import { argSections } from './setup/args.js';
import { networkSection } from './setup/networks.js';
import { faultSection, blockedBy } from './setup/faults.js';
import { sectionFrame } from './setup/frame.js';
import { stage, graphStore } from './setup/stage.js';
import { verdictBar } from './setup/bar.js';

/* ---------------------------------------------------------------- the settings and what all parts share */
function settings(meta, sets, algos) {
  const groups = meta.arguments.map(g => ({ ...g, args: g.args.map(a => ({ ...a })) })), scen = new Map(meta.scenarios.map(s => [s.id, s])), asked = new Map();
  /* the versions of Magneton change while the dashboard is open; the one in use is the one of a new run */
  const version = groups.flatMap(g => g.args).find(a => a.key === 'algorithm_version');
  if (version && algos) Object.assign(version, { default: algos.active, choices: algos.versions.map(v => ({ value: v.name, label: v.builtin ? 'Built-in' : v.name })) });
  const P = {
    meta, sets, algos, groups, args: new Map(groups.flatMap(g => g.args).map(a => [a.key, a])),
    topos: new Map(sets.flatMap(s => s.items.map(i => [`${s.id}/${i.name}`, { ...i, key: `${s.id}/${i.name}`, set: s.id }]))),
    s: null,                                       // the settings themselves (model.js)
    view: { topo: null }, sel: null, addTo: null,  // the network on the map, the open case, the case that gets the next fault
    place: null,                                   // the choice of a target in progress (pick.js)
    checked: new Map(), checking: new Set(), problems: [], measured: [],
    scen: id => scen.get(id), label: id => (scen.get(id) || { label: id }).label, blocked: s => blockedBy(P, s),
    selected: () => P.s.cases.find(c => c.key === P.sel && P.s.topos.includes(c.topo)) || null,

    /** the default of an argument; that of the analysis window is 12 h after the start of the run, as in prepare_cases.py */
    default: a => a.key === 'win_start_utc' ? M.utcText(M.epochOf(P.get('start_epoch')) + 43200) : a.default,
    get(k) { const a = P.args.get(k); return k in P.s.v ? P.s.v[k] : a ? P.default(a) : undefined },
    put(k, v) {
      const a = P.args.get(k), old = k === 'start_epoch' && 'win_start_utc' in P.s.v ? M.epochOf(P.get('win_start_utc')) - M.epochOf(P.get(k)) : null;
      if (v === null || v === undefined || (a && M.same(v, P.default(a)))) delete P.s.v[k]; else P.s.v[k] = v;
      if (old !== null) P.put('win_start_utc', M.utcText(M.epochOf(P.get(k)) + old));      // a chosen window keeps its place in the run
      P.changed(k);
    },
    putAll(o) { for (const [k, v] of Object.entries(o)) P.put(k, v) },
    touch: () => P.changed('touch'),
    /** does the argument belong to the present settings; can this image do it as well */
    shown: a => Object.entries(a.only_if || {}).every(([k, vs]) => !P.args.has(k) || vs.some(v => M.same(v, P.get(k)))),
    used: a => !a.unavailable && P.shown(a),
    moveFault(key, t0, t1) {
      const end = (+P.get('sim_hours') || 24) * 3600;
      for (const f of P.s.cases.flatMap(c => c.faults)) if (f.key === key) { f.t0 = t0; f.t1 = f.t1 === null && t1 >= end ? null : t1 }
      P.changed('times');
    },
    plan: () => M.plan(P.s, P.get, k => (P.topos.get(k) || {}).sites),
    show(k) { P.view.topo = k; P.stage.show(k); P.changed('view') },
    algorithms: v => api.get('algorithms', { version: v }),

    /** what decides about the management tree, the valid targets and the answer of the simulator */
    simOptions() { const old = P.get('model') === 'batch2'; return { model: old ? 'batch2' : null, calib: P.get('calib'), seed: P.get('seed'), realism_skip: old ? null : P.get('realism_skip') } },
    /** GET topology/targets, asked once; the graph with the levels comes along, the list of targets shows them */
    targets(topo, id) {
      const q = { ...P.graphs.parts(topo), scenario: id, ...P.simOptions(), p14_kind: id === 'P-14' ? P.get('p14_kind') : null }, k = JSON.stringify(q);
      if (!asked.has(k)) asked.set(k, Promise.all([api.get('topology/targets', q), P.graph(topo, true).catch(() => null)]).then(r => r[0]).catch(e => { asked.delete(k); throw e }));
      return asked.get(k);
    },
    /** what an empty argument means for the network on the map */
    hints: {
      seeds: () => Array.isArray(P.get('seeds')) ? `The copied run has the seeds ${P.get('seeds').join(', ')}; a number here replaces them.` : '',
      seed() { const g = P.graphs.last(P.view.topo); return g && P.get('seed') === null ? `${g.name} has the seed ${g.defaults.seed}.` : '' },
      calib() {
        const g = P.graphs.last(P.view.topo), own = P.get('calib'), c = meta.calibrations.find(x => x.id === (own || (g && g.defaults.calib)));
        return own ? (c ? c.note : '') : g ? `${g.name} uses ${c ? c.label : g.defaults.calib}: ${g.defaults.calib_why}.` : '';
      },
      /* sim_wrap.py: 60 s before the first fault of a case until 300 s after its start; BASE takes the faults of the experiment */
      ns3_log_from: () => logPeriod('ns3_log_from', t => t - 60, 'starts 60 s before the first fault'),
      ns3_log_to: () => logPeriod('ns3_log_to', t => t + 300, 'ends 300 s after the start of the first fault'),
    },
  };
  function logPeriod(key, at, rule) {
    if (M.given(P.get(key))) return '';
    const cases = P.s.cases.filter(c => P.s.topos.includes(c.topo)).map(c => Math.min(...c.faults.map(f => f.t0))), t = [...new Set([...(P.s.scenarios.length ? [+P.get('fault_t0')] : []), ...cases])];
    return t.length < 2 ? `Automatic: ${M.clockText(Math.max(0, at(t.length ? t[0] : 0)))}.` : `Automatic: ${rule} of each case.`;
  }
  P.graphs = graphStore(P);
  P.graph = P.graphs.get;

  /* the simulator's word on an own case; the times of the faults do not change it */
  const flags = () => M.toConfig(P.s, P.args, P.used).sim_flags;
  const sig = c => JSON.stringify([c.topo, c.faults.map(f => M.faultString({ ...f, t0: 0, t1: 1 })), P.simOptions(), flags()]);
  P.answer = c => { const k = P.checked.get(c.key); return k && k.sig === sig(c) ? k.res : null };
  P.check = async c => {
    if (P.checking.has(c.key)) return;
    const was = sig(c);
    P.checking.add(c.key);
    P.changed('check');
    let res;
    try {
      res = await api.post('topology/try-fault', { ...P.graphs.parts(c.topo), faults: c.faults.map(M.plainFault), sim_flags: flags(), ...P.simOptions() });
      res.truth = (res.truth || []).map(M.scored);
    } catch (e) { res = { ok: false, error: true, message: e.message, truth: [], seconds: null } }
    P.checking.delete(c.key);
    P.checked.set(c.key, { sig: was, res });
    P.changed('check');
  };
  return P;
}

/* ---------------------------------------------------------------- what the page opens with: ?from, ?topo, the draft or the example */
async function opening(P, params) {
  const old = M.draft.load(), fresh = M.example(P.sets, P.meta);
  let from = null;
  if (params.from) {
    try { const cfg = await api.post(exp(params.from) + '/duplicate', {}); P.s = M.fromConfig(cfg, P.args); from = { kind: 'from', name: params.from, old, lost: cfg.lost || [] } }
    catch (e) { from = { kind: 'error', text: `The settings of ${params.from} cannot be read: ${e.message}` } }
  }
  if (!P.s && old) { P.s = { ...fresh, ...old.s }; from = from || { kind: 'draft', t: old.t } }
  P.s = P.s || M.example(P.sets, P.meta);
  if (params.topo && !P.topos.has(params.topo)) from = { kind: 'error', text: `There is no network ${params.topo} in this image.` };
  else if (params.topo) { P.s.topos = P.s.topos.length > 1 ? [...new Set([...P.s.topos, params.topo])] : [params.topo]; from = { kind: 'topo', name: params.topo, t: old && old.t } }
  /* the address loses the values, so that a reload opens the draft with the changes made since */
  if (params.from || params.topo) { M.draft.save(P.s); history.replaceState(null, '', link('setup')) }
  return { from, fresh };
}
const when = t => t ? new Date(t).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
const FROM = {
  draft: o => `Your draft of ${when(o.t)} is open again.`, from: o => `These are the settings of ${o.name}. The new run gets its own name.`, error: o => o.text,
  topo: o => `${fmt.topo(o.name)} is the network of this run.${o.t ? ` The other settings come from your draft of ${when(o.t)}.` : ''}`,
};

export default {
  id: 'setup', title: 'New run',
  async mount(el, { params, state, bus }) {
    el.classList.add('pg-setup', 'fill');
    const [topologies, exps, algos] = await Promise.all([api.get('topologies'), api.get('experiments').catch(() => []), api.get('algorithms').catch(() => null)]);
    if (!topologies.sets.some(s => s.n)) { fill(el, note('fail', 'This image holds no network. Put a set folder with its index.csv into topologies and restart the container.')); return {} }
    const P = settings(state.meta, topologies.sets, algos);
    let dead = false, frameId = 0, saver = null, served = '', sim = '', simTimer = null;
    P.taken = new Set(exps.map(e => e.name));
    P.changed = () => {};
    const { from, fresh } = await opening(P, params), plain = s => JSON.stringify({ ...s, name: '' });

    P.stage = { refresh() {}, show() {}, pick() {}, preview() {} };      // the sections are drawn before the map exists
    const faults = faultSection(P), sections = [networkSection(P), faults, ...argSections(P, P.groups)], frame = sectionFrame(P, sections), bar = verdictBar(P);
    P.placeAt = faults.placeAt;
    P.setTopos = (list, show) => {
      P.s.topos = list;
      if (P.place && !list.includes(P.place.topo)) faults.cancel();
      if (show || !list.includes(P.view.topo)) P.show(show || list[0] || null);
      P.changed('topos');
    };
    P.stage = stage(P);

    /* ---------------------------------------------------------------- above the sections: where the settings come from, tools, notes */
    const said = h('div'), notes = field({ key: 'notes', label: 'Notes', type: 'text', default: '', placeholder: 'what this run is for (optional)' }, P.s.notes, v => { P.s.notes = v; P.changed('notes') });
    const restart = async () => {
      if (plain(P.s) !== plain(fresh) && !await confirmBox({ title: 'Start again', text: 'All settings of this page go back to the example: one network and an automatic R-1.', ok: 'Start again', danger: true })) return;
      M.draft.drop();
      bus.emit('reload');
    };
    const say = (kind, text, closed, ...tools) => fill(said, note(kind, h('div.row', h('span.grow', text), tools,
      btn('', () => { fill(said); closed() }, { cls: 'ghost sm icon', icon: 'x', label: 'close this message' }))));
    /* the welcome is there until somebody closes it or creates a run */
    const known = () => mem.set('setup.known', true), what = () => `${fmt.topo(P.s.topos[0])} with ${P.s.scenarios.map(P.label).join(', ')}`;
    /* the server names cases and columns of cases.csv; here they get the words of the form */
    const inWords = t => t.replace(/\b[PN]-0*\d+\b/g, x => fmt.scen(x.replace(/-0+/, '-'))).replace(/\b[a-z]+(_[a-z]+)*\b/g, x => (P.args.get(x === 'calib_pop' ? 'calib' : x) || { label: x }).label);
    const lost = from && from.lost && from.lost.length ? ` Changes of its case list that this form cannot take over: ${from.lost.map(inWords).join('; ')}. Make them again in the case list after "Create and check".` : '';
    if (from) say(from.kind === 'error' || lost ? 'warn' : 'info', FROM[from.kind](from) + lost, () => {},
      from.old && btn(`Open the draft of ${when(from.old.t)} instead`, () => { M.draft.save(from.old.s); bus.emit('reload') }, { cls: 'sm' }),
      from.kind !== 'error' && btn('Discard and start again', restart, { cls: 'sm' }));
    else if (!mem.get('setup.known', false) && P.s.topos.length) {
      say('info', `The page starts with an example that is ready to run: ${what()} on a place that the runner chooses. Change what you like; the map and the bar at the bottom follow at once.`, known);
    }
    const rest = { label: `All ${exps.length} runs on the Overview page`, run: () => go('overview') };
    const names = exps.slice(0, 14).map(x => ({ label: x.name, run: () => go('setup', { from: x.name }) }));
    const take = e => exps.length ? menu(e.currentTarget, [...names, exps.length > 14 && rest]) : toast('There is no other run yet.');
    const tools = h('div.tools', frame.tools, h('span.sp'),
      btn('Copy from a run', take, { cls: 'sm', icon: 'copy', title: 'take over the settings of another run' }),
      btn('', restart, { cls: 'sm icon', icon: 'refresh', label: 'start again with the example', title: 'start again with the example' }));

    /* ---------------------------------------------------------------- the server's estimate, 0.7 s after the last change */
    let est = { sig: '', res: null, refused: '' }, estTimer = null, reading = null;
    /** -> the estimate of these settings.  While the question is open the last answer stands; without one, and for settings that are
        not complete, the page estimates from the newest finished runs. */
    function estimate(plan, valid) {
      const num = k => +P.get(k), cfg = valid && M.toConfig(P.s, P.args, P.used), now = cfg ? JSON.stringify({ ...cfg, name: '', notes: '' }) : '';
      if (cfg && est.sig !== now) {
        clearTimeout(estTimer);
        estTimer = setTimeout(async () => {
          const next = { sig: now, res: null, refused: '' };
          try { next.res = M.asEstimate(await api.post('experiments/estimate', cfg)) } catch (e) { next.refused = /^(no such address|The server|The dashboard)/.test(e.message) ? '' : e.message }
          if (dead) return;
          est = next;
          P.touch();
        }, 700);
      }
      if (cfg && est.res) return { ...est.res, old: est.sig !== now };
      if (!reading && (!cfg || est.sig === now)) reading = M.measured(exps).then(m => { P.measured = m; P.touch() });
      return M.estimate(plan, P.measured, { hours: num('sim_hours') || 24, jobs: num('jobs') || 1, rate: num('rate_scale'), debug: M.same(P.get('ns3_log_on'), true) });
    }
    /* ---------------------------------------------------------------- one round after every change */
    function round() {
      frameId = 0;
      if (dead) return;
      if (P.s.auto) P.s.name = M.autoName(P.s, P.label, P.taken);
      const all = served ? [{ level: 'fail', text: served, focus: () => answerTo(served) }] : [];
      for (const s of sections) {
        s.refresh();
        const l = s.problems().map(p => ({ ...p, sec: s.id }));
        frame.mark(s, l, s.changed());
        all.push(...l);
      }
      const plan = P.plan(), now = JSON.stringify(P.simOptions()), cost = estimate(plan, !all.some(p => p.level === 'fail'));
      if (est.refused && !all.some(p => p.level === 'fail')) all.push({ level: 'warn', text: est.refused, focus: () => answerTo(est.refused) });
      P.problems = [...all, ...bar.problems()].sort((a, b) => (a.level === 'warn') - (b.level === 'warn'));
      bar.draw(P.problems, plan, cost);
      P.stage.refresh();
      if (sim && now !== sim) { clearTimeout(simTimer); simTimer = setTimeout(() => P.stage.show(P.view.topo), 700) }      // another tree, other levels
      sim = now;
    }
    /** what: the argument, or what else changed; a look at something leaves the draft alone */
    P.changed = what => {
      if (!['view', 'sel', 'check', 'touch'].includes(what)) {
        served = '';
        clearTimeout(saver);
        saver = setTimeout(() => plain(P.s) === plain(fresh) ? M.draft.drop() : M.draft.save(P.s), 400);
      }
      if (!frameId && !dead) frameId = requestAnimationFrame(round);
    };

    /** A refusal of the server names the argument, the case or the name; its field opens. */
    function answerTo(text) {
      const c = P.s.cases.find(x => text.includes(`own case ${x.tag}`)), a = [...P.args.values()].find(x => text.includes(x.key) || text.startsWith(x.label));
      if (/exists already|experiment name/.test(text)) return bar.focusName();
      if (c) return P.fix({ sec: 'faults', focus: () => faults.openCase(c.key) });
      if (a) P.openField(a.key); else P.openSection(/topolog|network/.test(text) ? 'network' : 'faults');
    }
    P.create = async () => {
      round();
      const bad = P.problems.find(p => p.level === 'fail' && p.text !== served);
      if (bad) return P.fix(bad);
      bar.busy(true);
      try {
        const r = await api.post('experiments', M.toConfig(P.s, P.args, P.used));
        clearTimeout(saver);
        M.draft.drop();
        known();
        dead = true;
        go(['exp', r.name, 'check']);
      } catch (e) { served = e.message; bar.busy(false); P.touch(); answerTo(served) }
    };

    el.append(splitter(h('div.left', said, tools, h('div.cols2', frame.spine, h('div.form-side', h('div.about.panel', notes.el), frame.body))), P.stage.el, { share: .47, min: 340, store: 'setup' }), bar.el);
    frame.filter();
    P.show(P.s.topos[0] || null);
    round();
    return { unmount() { dead = true; cancelAnimationFrame(frameId); clearTimeout(simTimer); clearTimeout(estTimer); P.stage.destroy() } };
  },
};
