/* The time below the map: whole run, the input file of Magneton, or one moment with a slider and a player.  The ruler is the
   shared timeline with the alarms of the chosen set behind it. */
import { fmt, mem } from '../../core.js';
import { h, fill, icon, btn, panel, seg, tip } from '../../ui.js';
import { timeline } from '../../parts/timeline.js';
import { RECENT } from './store.js';
import { clockSpan, dur, plural, protoText, protoTitle, whyEmpty } from './words.js';

/** simulated seconds per second of playing */
const SPEEDS = [[60, '1 min/s'], [300, '5 min/s'], [900, '15 min/s'], [3600, '1 h/s']];
/** the player starts so many seconds before the fault; the ruler shows about so many columns of alarms */
const LEAD = 600, COLUMNS = 100;
/** at most ten pictures a second: the map draws thousands of elements */
const FRAME_MS = 95;

/** Returns {el, stop(), destroy()} */
export function timeBar(s) {
  const host = h('div.an-ruler'), clock = h('span.an-clock.num'), count = h('div.an-count');
  let ruler = null, playing = 0, last = 0, drawn = -1;
  const mode = seg({
    label: 'which alarms the map shows', value: 'run', onChange: m => { stop(); s.setTime(m) },
    items: [{ value: 'run', label: 'Whole run', title: 'all alarms of the simulation' }, { value: 'input', label: "Magneton's input", title: 'the alarms in the input file that Magneton reads, by the time they reached the management system' },
      { value: 'at', label: 'At a time', title: 'the alarms active at one moment; drag the cursor or use the arrow keys' }],
  });
  const speed = h('select', { 'aria-label': 'speed of the player', onchange: () => mem.set('an.speed', +speed.value) }, SPEEDS.map(([value, t]) => h('option', { value }, t)));
  speed.value = String(SPEEDS.some(x => x[0] === mem.get('an.speed')) ? mem.get('an.speed') : 300);
  const play = btn('Play', () => playing ? stop() : start(), { icon: 'play', cls: 'sm an-play' });
  const el = panel({ cls: 'an-time', body: [h('div.row', play, speed, mode, h('span.sp'), clock), host, count] });

  /* ---------- player */
  function look() {
    fill(play, icon(playing ? 'pause' : 'play', 13), playing ? 'Pause' : 'Play');
    play.setAttribute('aria-pressed', String(!!playing));
  }
  function start() {
    const { sim_s: end, fault } = s.data.times;
    if (s.mode !== 'at') s.setTime('at', fault ? Math.max(0, fault[0] - LEAD) : 0);
    else if (s.t >= end - 1) s.setTime('at', 0);
    last = performance.now();
    playing = requestAnimationFrame(step);
    look();
  }
  /** ends the player; the time stays where it is and goes into the address */
  function stop() {
    if (!playing) return;
    cancelAnimationFrame(playing);
    playing = 0;
    look();
    if (s.mode === 'at') s.setTime('at', s.t);
  }
  function step(now) {
    playing = requestAnimationFrame(step);
    if (now - last < FRAME_MS) return;
    const end = s.data.times.sim_s, t = Math.min(end, s.t + Math.min(.5, (now - last) / 1000) * +speed.value);
    last = now;
    if (s.replay) s.emit('step', { nodes: s.replay.raised(s.t, t, s.faultOnly()), faults: (s.data.truth || []).filter(f => f.t0 > s.t && f.t0 <= t) });
    s.setTime('at', t, true);
    if (t >= end) stop();
  }

  /* ---------- ruler */
  function build() {
    const d = s.data, t = d.times;
    stop();
    if (ruler) ruler.destroy();
    fill(host);
    ruler = timeline(host, {
      simS: t.sim_s, startEpoch: t.start_epoch, now: null, marks: marks(), onSeek: x => { stop(); s.setTime('at', x) },
      faults: (d.truth || []).map((f, id) => ({ id, label: `${f.label} ${f.target}`, t0: f.t0, t1: f.t1 })), bands: { baseline: t.baseline, window: t.win, onset: d.case.faults ? t.onset : null },
    });
    show();
  }
  /** alarms raised per time slot, relative to the highest slot; of the input file: when they arrived */
  function marks() {
    const a = s.data.alarms && s.data.alarms.timeline, i = s.mode === 'input' && s.input();
    let v = a && ((s.faultOnly() && a.fault) || a.all);
    if (!v) return null;
    if (i && i.rows) {
      v = v.map(() => 0);
      for (const r of i.rows) v[Math.max(0, Math.min(v.length - 1, Math.floor(r.t / a.bin_s)))]++;
    }
    const k = Math.ceil(v.length / COLUMNS), sums = Array.from({ length: Math.ceil(v.length / k) }, (_, i) => v.slice(i * k, (i + 1) * k).reduce((x, y) => x + y, 0)), max = Math.max(...sums);
    return max ? sums.map((n, i) => [i * k * a.bin_s, n / max]) : null;
  }

  /* ---------- what is true in the time shown */
  function show() {
    const d = s.data, t = d.times, at = s.mode === 'at', input = s.mode === 'input', done = s.caseState() === 'done';
    mode.set(s.mode);
    play.disabled = !d.have.events;
    if (ruler && (!at || s.t !== drawn)) { ruler.setNow(at ? s.t : null); drawn = s.t }
    fill(clock, at ? fmt.utc(t.start_epoch + s.t) + ' UTC' : input ? `${protoTitle(s.proto)}: ${clockSpan(...s.range())}` : dur(t.sim_s) + (done ? ' simulated' : ' planned'));
    if (!d.have.events) return fill(count, h('span.dim', d.have.events_error ? 'The alarms of this case cannot be read.' : whyEmpty(s.caseState())));
    const bit = (n, text) => h('span.an-bit', { class: n ? '' : 'dim' }, text), why = () => tip(h('button.q', { type: 'button', 'aria-label': 'what this time means' }, '?'), () => protoText(s.proto, t));
    if (input) {
      const i = s.input();
      if (!i) return fill(count, h('span.dim', "reading Magneton's input"));
      if (i.error) return fill(count, h('span.dim', "Magneton's input cannot be shown: " + i.error), why());
      return fill(count, bit(i.n, plural(i.n, 'alarm') + ' in the input file'), bit(i.all.nodes.size, 'on ' + plural(i.all.nodes.size, 'site')),
        i.skipped > 0 && bit(0, `${fmt.int(i.skipped)} more of equipment outside the network were left out`), why());
    }
    if (!s.replay) return fill(count, h('span.dim', s.replayError ? 'The alarms did not load: ' + s.replayError : 'reading the alarms'));
    const a = s.shown(), st = at ? s.replay.state(s.t) : {}, late = at ? s.replay.recent(s.t, s.faultOnly()) : 0;
    fill(count,
      at && (d.truth || []).filter(f => f.t0 <= s.t && (f.t1 ?? Infinity) > s.t).map(f => h('span.pill.truth', icon('diamond', 12), f.label + ' active')),
      bit(a.n, plural(a.n, s.faultOnly() ? 'fault-caused alarm' : 'alarm') + (at ? ' active' : '')), bit(a.nodes.size, 'on ' + plural(a.nodes.size, 'site')),
      late > 0 && bit(1, `${plural(late, 'short event')} in the last ${dur(RECENT)}`),
      st.down && bit(st.down.size, plural(st.down.size, 'link') + ' out of routing'), st.dark && bit(st.dark.size, plural(st.dark.size, 'site') + ' out of reach'),
      st.off && bit(st.off.size, plural(st.off.size, 'site') + ' without power'), at && !st.down && bit(0, 'link states were not kept'));
  }
  const remark = () => { if (ruler) ruler.update({ marks: marks() }); drawn = -1; show() };
  let wasInput = false;
  s.on('case', build);
  s.on('time', () => { const i = s.mode === 'input', same = i === wasInput; wasInput = i; same ? show() : remark() });
  s.on('answer', () => { if (s.data) s.mode === 'input' ? remark() : show() });
  s.on('alarms', remark);
  return { el, stop, destroy() { stop(); if (ruler) ruler.destroy() } };
}
