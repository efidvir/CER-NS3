/* The line above the strip: the shown case, its state, one sentence on what the page shows now, start and stop of the run,
   and the messages (not started, failed, cut off, connection lost). */
import { api, exp, bus, state, link, loadExp, caseParts } from '../../core.js';
import { h, fill, panel, pill, btn, linkBtn, note, field, toast, confirmBox } from '../../ui.js';
import { failureNote } from '../../parts/failure.js';
import { STAGES, caseName, meaning, plural } from './words.js';

/** The stage of the experiment that runs, undefined when none does. */
export const stageRunning = stages => (Object.entries(stages || {}).find(([, s]) => s.state === 'running') || [])[0];

/** One sentence about what the page shows in the present stage of the case. */
function sentence(v) {
  const r = v.row, src = v.model.init && v.model.init.src, run = stageRunning(v.stages) === 'run';
  if (r.state === 'running') return r.stage === 'sim' && src ? 'ns-3 simulates this case without the live trace. The clock follows the hours in the log of the simulator, and the map stays still.' : meaning(r.stage);
  if (r.state === 'failed') return `This case stopped in the stage ${STAGES[r.stage] || r.stage || 'before the simulation'}. ${v.model.init && !src ? 'The trace goes as far as the simulator came.' : 'The log says why.'}`;
  if (r.state === 'interrupted') return 'This case was stopped before its end. Start the run again to finish it; finished cases are kept.';
  if (r.state === 'done') return !src ? 'This case is finished. Replay it here, or open its analysis.'
    : `${v.detail.config.version === 2 ? 'The image that simulated this case has no live trace' : 'An earlier version of the dashboard made this case without a live trace'}, so the map cannot replay it. It shows the true root cause; the log is complete, and Analyse shows the alarms over time.`;
  return run ? 'This case waits for a free lane. The map shows the planned fault.' : 'This case has not run yet. The map shows the planned fault.';
}

/** v = the live state of the page (live.js): name, row, rows, detail, stages, model, lost; showLog() opens the log. */
export function topBar(v, { showLog, onStart, onUpdate }) {
  /** The state after a click, without waiting for the stream. */
  const again = async () => { onUpdate(await loadExp(v.name)); bus.emit('stages') };
  const el = h('div.banner'), notice = h('div.stack', { hidden: true });
  let sig = '', form = null, formSig = '';

  const fields = () => {
    const cpus = ((state.meta || {}).host || {}).cpus || 1, c = v.detail.config;
    /* labels, limits and help are those of the New run page */
    const arg = key => ((state.meta || {}).arguments || []).flatMap(g => g.args).find(a => a.key === key) || { key, label: key, type: 'int', min: 1 };
    return [field({ ...arg('jobs'), max: cpus, default: c.jobs || Math.max(1, Math.floor(cpus / 2)), help: `Each case uses one processor core. This computer has ${cpus} cores.`, required: true }),
      field({ ...arg('timeout_min'), default: c.timeout_min || 7200, required: true })];
  };
  async function start(f) {
    if (!f.every(x => x.valid())) return toast('Correct the marked fields first.', 'warn');
    await api.post(exp(v.name) + '/run', Object.fromEntries(f.map(x => [x.arg.key, x.value()])));
    onStart();
    await again();
  }
  /** Kept until the case list or the verdict changes, so that a typed number survives the updates of the page. */
  function startPanel() {
    const n = v.rows.length, verdict = (v.detail.preflight || {}).verdict, k = n + '|' + verdict;
    if (form && k === formSig) return form;
    formSig = k;
    const f = fields(), b = btn('Start the run', async () => { b.disabled = true; try { await start(f) } finally { b.disabled = false } }, { cls: 'pri', icon: 'play' });
    return form = panel({ title: 'The run has not started', cls: 'hot', actions: verdict && pill(verdict, { ready: 'check: ready', warnings: 'check: ready, with warnings', blocked: 'check: blocked' }[verdict]),
      body: h('div.startrow', h('p.mut', `${plural(n, 'case')} on ${plural(new Set(v.rows.map(r => caseParts(r.case_id).key)).size, 'network')}. ${verdict === 'blocked' ? 'The check found a problem that will make cases fail; correct it first.' : 'The map and the timeline show the planned faults.'}`), f.map(x => x.el), b, linkBtn('Open the check', link(['exp', v.name, 'check']))) });
  }
  async function rest() {
    const f = fields();
    if (await confirmBox({ title: 'Run the remaining cases', text: h('div.stack', h('p', 'Finished cases are kept. Failed, stopped and waiting cases are simulated from their start.'), h('div.form', f.map(x => x.el))), ok: 'Start' })) await start(f);
  }
  async function stop() {
    const s = stageRunning(v.stages), run = s === 'run';
    if (!await confirmBox({ title: run ? 'Stop the run' : 'Stop the stage ' + s, text: run ? 'The running cases end now and lose their progress. Finished cases are kept, and the run can be continued later.' : 'The stage ends now. It can be started again.', ok: 'Stop', danger: true })) return;
    await api.post(exp(v.name) + '/stop', {});
    toast(run ? 'The run is stopped. Finished cases are kept.' : 'The stage is stopped.', 'ok');
    await again();
  }

  return {
    el, notice,
    /** Draws only when something on it has changed. */
    draw() {
      const r = v.row, st = v.stages, busy = stageRunning(st), left = v.rows.filter(x => x.state !== 'done').length, run = st.run || {};
      if (!r) return;
      const k = JSON.stringify([r.case_id, r.state, r.stage, r.error, busy, left, v.rows.length, v.lost, run.state, run.error, (v.detail.preflight || {}).verdict, !!v.model.init, v.model.init && v.model.init.src]);
      if (k === sig) return;
      sig = k;
      fill(el, h('div.what', h('h2', { title: r.case_id }, caseName(r).text), pill(r.state || 'waiting', r.state === 'running' ? STAGES[r.stage] || 'starts' : undefined), h('span.small.mut.say', sentence(v))),
        r.state === 'done' && linkBtn('Analyse', link(['exp', v.name, 'analyse'], { case: r.case_id }), { icon: 'wave', cls: 'sm' }),
        busy && btn(busy === 'run' ? 'Stop the run' : 'Stop the running stage', stop, { icon: 'stop', cls: 'sm danger' }),
        !busy && left > 0 && run.state && btn(`Run the remaining ${plural(left, 'case')}`, rest, { icon: 'play', cls: 'sm pri' }));
      fill(notice, v.lost && note('warn', 'The connection to the dashboard is interrupted. The page tries again by itself. A run goes on as long as the container runs.'),
        r.state === 'failed' && failureNote(r, h('div.row', btn('Show the log', showLog, { cls: 'sm' }), linkBtn('Files of the case', link(['exp', v.name, 'files'], { path: 'cases/' + r.case_id }), { cls: 'sm', icon: 'files' }))),
        run.state === 'failed' && note('fail', `The run ended with an error: ${run.error || 'the log of the launcher says why'}`),
        run.state === 'interrupted' && note('warn', 'The run was cut off by a restart of the container. Start it again; finished cases are kept.'),
        !run.state && !busy && left > 0 && startPanel());
      notice.hidden = !notice.childElementCount;
    },
  };
}
