/* Form "Run Magneton again": version, options and cases.  It starts the stage "magneton" and follows its log and state; the
   view that uses it decides what happens with the new answer.

   rerunForm(name, {row, shown, done}) -> {el, open, focus, update, destroy}
     row()              row of the case in view, null = none: the run then covers all finished cases
     shown()            name of the answer in view
     done(run, before)  async, called after a good end; returns {kind: 'ok'|'warn', text} for the message below the button */
import { api, bus, caseLabel, exp, fmt, link, loadExp, state, stream } from '../../core.js';
import { h, fill, btn, field, fold, guard, note, pill, spinner, toast } from '../../ui.js';
import { logConsole } from '../../parts/console.js';
import { jobTitle, plural } from './words.js';

const STAGE = 'stage:magneton';
const NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,50}$/;

export function rerunForm(name, { row = () => null, shown, done }) {
  const el = h('form.stack', { novalidate: true, onsubmit: e => { e.preventDefault(); guard(start)() } });
  const head = h('div.row'), bar = h('div.row.an-go-row'), out = h('div.stack'), main = h('div.form'), more = h('div.form');
  const moreFold = fold('More options', more);
  let info = null, version = null, fields = [], runName = null, all = false, busy = false;
  let con = null, es = null, poll = null, opened = false;
  el.append(head, bar, out, main, moreFold);
  moreFold.hidden = true;

  /* ---------- form */
  async function open() {
    if (opened) return;
    opened = true;
    fill(head, spinner('reading the versions'));
    try { await choose(null) } catch (e) { opened = false; fill(head, note('fail', e.message)) }
  }
  const testPill = v => {
    const t = v.tests || {};
    if (t.state === 'failed') return pill('failed', 'test failed');
    if (t.state === 'passed') return t.stale ? pill('warn', 'changed after its test') : pill('ok', 'test passed');
    return v.builtin ? null : pill('warn', 'not tested');
  };
  const versionText = v => [v.builtin ? 'built-in' : v.name, v.name === info.active && ' (in use)', v.changed && ', ' + plural(v.changed, 'changed file')].filter(Boolean).join('');

  /** Another version can know other options; values that were changed before stay. */
  async function choose(v) {
    const old = Object.fromEntries(fields.map(f => [f.arg.key, f.value()]));
    info = await api.get('algorithms', { version: v });
    version = v || info.active;
    const cur = info.versions.find(x => x.name === version) || info.versions[0];
    fill(head,
      h('label.an-pick', h('span.dim.xs', 'Version'),
        h('select', { onchange: e => guard(choose)(e.target.value) }, info.versions.map(x => h('option', { value: x.name, selected: x.name === version }, versionText(x))))),
      h('a.btn.sm', { href: link('algorithms', { v: version }) }, cur.builtin ? 'Show or copy the code' : 'Edit the code'), testPill(cur));
    fields = info.options.map(a => field(a, old[a.key] !== undefined && old[a.key] !== a.default ? old[a.key] : undefined, rules));
    runName = field({
      key: 'run', label: 'Name of the run', type: 'text', default: '', help: 'Letters, digits, _ and -. Empty uses the proposal.',
      check: x => x && !NAME.test(x) ? 'Use letters, digits, _ and - only.' : '',
    }, '');
    fill(main, fields.filter(f => !f.arg.advanced).map(f => f.el), runName.el);
    fill(more, fields.filter(f => f.arg.advanced).map(f => f.el));
    moreFold.hidden = !more.childElementCount;
    rules();
    buttons();
  }
  /** Options without effect at the present choice are dimmed, and the proposed name follows the options. */
  function rules() {
    const v = Object.fromEntries(fields.map(f => [f.arg.key, f.value()]));
    const off = ([k, ok]) => v[k] !== undefined && v[k] !== null && !ok.includes(v[k]);
    for (const f of fields) f.el.classList.toggle('an-off', Object.entries(f.arg.only_if || {}).some(off));
    if (runName) runName.el.querySelector('input').placeholder = proposal();
  }
  /** tau03, the name of the version, or run1, run2, ...; never a name that exists */
  function proposal() {
    const has = new Set(((state.exp || {}).magneton_runs || []).map(r => r.run)), tau = fields.find(f => f.arg.key === 'tau'), t = tau ? tau.value() : null;
    const base = t !== null && t !== tau.arg.default ? 'tau' + String(t).replace('.', '') : version && version !== 'builtin' ? version.slice(0, 44) : '';
    if (base && !has.has(base)) return base;
    let i = base ? 2 : 1;
    while (has.has(base ? `${base}_${i}` : 'run' + i)) i++;
    return base ? `${base}_${i}` : 'run' + i;
  }
  function buttons() {
    const e = state.exp || { cases: [], stages: {} }, ready = e.cases.filter(c => c.state === 'done'), c = row();
    const running = Object.keys(e.stages || {}).find(k => e.stages[k].state === 'running' && k !== 'magneton');
    if (!c || !ready.some(x => x.case_id === c.case_id)) all = true;
    const radio = (v, text) => h('label.row', h('input', { type: 'radio', name: 'scope', checked: all === v, onchange: () => { all = v } }), text);
    fill(bar,
      c ? h('span.row', radio(false, 'this case, ' + caseLabel(c)), radio(true, `all ${fmt.int(ready.length)} finished cases`)) : h('span', `on all ${plural(ready.length, 'finished case')}`),
      h('span.sp'),
      btn(busy ? 'Running' : 'Run Magneton', null, { type: 'submit', cls: 'pri', icon: 'play', disabled: busy || !!running || !ready.length || !info }),
      busy && btn('Stop', () => api.post(exp(name) + '/stop', {}), { icon: 'stop' }),
      running ? h('div.small.mut', `${jobTitle(running)} is running; Magneton can start when it has ended.`) : !ready.length && h('div.small.mut', 'No case is finished yet.'),
      e.config && e.config.orig_layer && h('div.small.mut', 'Inputs: Window and Onset, each without and with the codes of the original simulator.'));
  }

  /* ---------- run */
  async function start() {
    const bad = [...fields, runName].find(f => !f.valid());
    if (bad) {
      if (bad.arg.advanced) moreFold.open = true;
      bad.el.querySelector('input,select').focus();
      return toast(`${bad.arg.label}: ${bad.error()}`, 'warn');
    }
    const options = {}, before = shown();
    for (const f of fields) {
      const v = f.value();
      if (v !== null && v !== undefined && v !== '' && String(v) !== String(f.arg.default ?? '')) options[f.arg.key] = v;
    }
    const r = await api.post(exp(name) + '/magneton', { run: runName.value() || proposal(), version, options, cases: all ? null : [row().case_id] });
    busy = true;
    buttons();
    con = con || logConsole({ height: '150px', sources: [STAGE], name: 'magneton_' + r.run });
    con.clear();
    fill(out, spinner(`${r.run}: ${plural(r.cases, 'case')} with ${version === 'builtin' ? 'the built-in version' : version}`), con.el);
    follow(r.run, before);
  }
  /** The state comes from the experiment every second, the log from the stream; either works without the other. */
  function follow(run, before) {
    stopFollowing();
    es = stream(name, null, { log: l => { if (l.src === STAGE) { if (l.reset) con.clear(); con.push(l.src, l.lines, null, l.old ? '' : undefined) } } });
    poll = setInterval(async () => {
      let e;
      try { e = await loadExp(name) } catch (x) { return }
      bus.emit('stages');
      const stage = e.stages.magneton || {};
      if (stage.state === 'running' || stage.state === 'queued' || !poll) return;
      clearInterval(poll);
      poll = null;
      setTimeout(() => { if (es && !poll) { es.close(); es = null } }, 1200);      // the last lines of the log
      busy = false;
      await finish(run, before, stage);
    }, 1000);
  }
  async function finish(run, before, stage) {
    if (stage.state === 'stopped') fill(out, note('warn', `${run} was stopped. What was complete stays in magneton_runs/${run}.`), con.el);
    else if (stage.state !== 'done') fill(out, note('fail', `${run} ended with an error: ${stage.error || 'see the log below'}`), con.el);
    else {
      const r = await done(run, before);
      runName.set('');
      const end = `Finished in ${fmt.dur(stage.seconds)}. The answer before is kept; both stay in the list.`;
      fill(out, note(r.kind, h('p', r.text), h('p.small.mut', end)), fold('Log of the run', con.el));
    }
    rules();
    buttons();
  }
  function stopFollowing() {
    if (es) es.close();
    clearInterval(poll);
    es = poll = null;
  }

  return {
    el, open,
    focus() { const f = el.querySelector('select,input'); if (f) f.focus() },
    /** the experiment or the case in view changed */
    update() { if (info && !busy) buttons() },
    destroy: stopFollowing,
  };
}
