/* Which simulated second the page shows, with its buttons and the day as a slider.
     live   follows the newest second.  The records come twice a second; their time is played out evenly until the next
            ones arrive, so the map moves without jumps.  Every second that is shown was simulated, only a little earlier.
            With "Slow at the fault" the time around the start of a fault passes with one minute per second; the simulator
            goes on meanwhile, and the page then catches up.
     play   moves on with the chosen speed through what the trace has
     hold   stays where it is */
import { mem } from '../../core.js';
import { h, icon, btn, tip } from '../../ui.js';
import { timeline } from '../../parts/timeline.js';

/** Simulated seconds per second of real time; 0 = the complete run in 20 s. */
const SPEEDS = [[1, 'real time'], [10, '10 times real time'], [60, '1 minute per second'], [300, '5 minutes per second'], [900, '15 minutes per second'], [3600, '1 hour per second'], [0, 'whole run in 20 s']];

/** Slow at the fault: seconds before and after the start of a fault, simulated seconds per second, seconds to catch up. */
const BEFORE = 120, AFTER = 300, PACE = 60, CATCH = 1.5;

/** onMove(t) is called after every change of the shown second that the user makes. */
export function player({ model, onMove = () => {} }) {
  let mode = 'live', t = 0, last = 0, rate = 0, seen = 0, came = 0, gap = 600, jump = true, running = false, drag = false, sig = '', marked = -1, marks = 0;
  let speed = mem.get('live.speed', 300), opt = { simS: 86400, startEpoch: null, faults: [], bands: {} };
  if (!SPEEDS.some(s => s[0] === speed)) speed = 300;

  let slow = mem.get('live.slow', true), behind = false;
  const slowBtn = h('button.btn.sm.slowbtn', { type: 'button', 'aria-pressed': String(slow), onclick: () => { slow = !slow; mem.set('live.slow', slow); slowBtn.setAttribute('aria-pressed', String(slow)) } }, 'Slow at the fault');
  tip(slowBtn, `The page shows the time from ${BEFORE / 60} minutes before to ${AFTER / 60} minutes after the start of a fault with one minute per second. The simulator runs on at its own speed; afterwards the page catches up with it.`);
  /** the part around the start of a fault that holds second x */
  const zone = x => slow ? opt.faults.find(f => x >= f.t0 - BEFORE && x < f.t0 + AFTER) : null;
  const axis = h('div.axis');
  const play = btn('Play', () => mode === 'play' ? api.hold() : api.play(), { icon: 'play', cls: 'sm pri' });
  const live = h('button.btn.sm.livebtn', { type: 'button', 'aria-pressed': 'false', onclick: () => api.live() }, h('i.lamp'), 'Live');
  const sel = h('select', { 'aria-label': 'speed of the replay', onchange: () => { speed = +sel.value; mem.set('live.speed', speed) } }, SPEEDS.map(([v, l]) => h('option', { value: v }, l)));
  sel.value = speed;
  const go = (name, text, fn) => tip(btn('', fn, { icon: name, cls: 'sm icon', label: text }), text);
  const prev = go('back', 'Previous change of a link, site or fault (key: comma)', () => api.step(-1)), next = go('next', 'Next change of a link, site or fault (key: full stop)', () => api.step(1));
  const fault = go('diamond', 'Go to the start of the fault (key: F)', () => api.toFault());
  const el = h('div.player', h('div.keys', { role: 'group', 'aria-label': 'replay' }, play, live, prev, fault, next, sel, slowBtn), axis);
  const tl = timeline(axis, { ...opt, now: 0, marks: [], onSeek: x => api.seek(x) });
  axis.addEventListener('pointerdown', () => { drag = true; addEventListener('pointerup', () => { drag = false }, { once: true }) });

  const pace = () => speed || (model.simS || opt.simS) / 20;
  const setMode = m => { mode = m; last = 0; sig = '' };
  /** A redraw makes a new slider: the keyboard focus goes along. */
  const redraw = patch => {
    const had = axis.contains(document.activeElement) && document.activeElement.classList.contains('tl-cursor');
    tl.update(patch);
    if (had) { const c = axis.querySelector('.tl-cursor'); if (c) c.focus() }
  };

  const api = {
    el,
    get t() { return Math.floor(t) },
    get mode() { return mode },
    /** the live page shows the time around a fault slowly, or catches up after it */
    get slow() { return mode === 'live' && behind },
    /** A case is opened: live while it is simulated, else held at second `at`. */
    open(isRunning, at) { running = isRunning; setMode(running ? 'live' : 'hold'); t = running ? model.now : at || 0; jump = true; behind = false; gap = 600; marked = -1 },
    /** The next frame goes to the newest second at once: the history of a case is still arriving. */
    jump() { jump = true },
    /** The simulation of the case has started or ended. */
    setRunning(r) { running = r; sig = '' },
    /** Length, fault bars and windows of the case. */
    setDay(o) { const s = JSON.stringify(o); if (s === JSON.stringify(opt)) return; opt = o; redraw({ ...o, now: t }) },
    seek(x) { t = Math.max(0, Math.min(model.now, x)); setMode('hold'); onMove(t) },
    play() { if (t >= model.now - 1) t = 0; setMode('play'); onMove(t) },
    hold() { t = Math.floor(t); setMode('hold'); onMove(t) },
    live() { setMode('live'); jump = true; onMove(t) },
    toFault() { const f = opt.faults[0]; if (f) api.seek(f.t0) },
    step(d) {
      const c = model.changes;
      let best = null;
      for (const x of c) if (d > 0 ? x.t > t && (best === null || x.t < best) : x.t < Math.floor(t) && (best === null || x.t > best)) best = x.t;
      if (best !== null) api.seek(best);
    },
    /** Moves the shown second to the time ts (ms) of an animation frame; false when nothing moves. */
    frame(ts) {
      const dt = last ? (ts - last) / 1000 : 0, end = model.now;
      last = ts;
      if (mode === 'play') {
        t += Math.min(dt, 1) * pace();
        if (t >= end) { t = end; setMode(running ? 'live' : 'hold') }
        return true;
      }
      if (mode !== 'live') { last = 0; return false }
      if (end !== seen) {          // new records: spread their seconds over the time until the next ones
        if (came && ts - came < 5000) gap += .3 * (Math.max(200, Math.min(2500, ts - came)) - gap);
        came = ts; seen = end;
        rate = (end - t) / (gap / 1000 * 1.15);
      }
      if (t === end) { last = 0; behind = false; if (!running) setMode('hold'); return false }
      if (jump || dt > 1 || t > end) { t = end; behind = false }
      else if (zone(t)) { behind = end - t > 2 * PACE; t = Math.min(end, t + (behind ? PACE : Math.max(rate, 1)) * dt) }
      else {
        /* up to the next slow part at most */
        const next = slow ? Math.min(...opt.faults.map(f => f.t0 - BEFORE).filter(x => x > t), end) : end;
        t = Math.min(next, t + Math.max(behind ? (end - t) / CATCH + rate : rate, 1) * dt);
      }
      if (dt || jump) jump = false;
      return true;
    },
    /** Text, buttons and slider for the shown second; columns of alarms at most once a second. */
    draw(ts) {
      const can = !!model.init && model.init.src === undefined, m = model.perMin.length;
      tl.setNow(can ? t : null);
      if (!drag && (marked < 0 || ts - marked > 1000 && m !== marks)) { marked = ts; marks = m; redraw({ marks: model.marks(), now: can ? t : null }) }
      const k = [mode, running, can, model.changes.length > 0, opt.faults.length].join(), follows = running && mode === 'live' && opt.faults.length > 0;
      if (k === sig) return;
      sig = k;
      play.replaceChildren(icon(mode === 'play' ? 'pause' : 'play', 13), mode === 'play' ? 'Pause' : mode === 'live' && running ? 'Replay' : 'Play');
      play.title = mode === 'play' ? 'Stop at this second (space bar)' : 'Play the simulated time with the speed on the right (space bar)';
      for (const b of [play, sel]) b.disabled = !can;
      for (const b of [prev, next]) b.disabled = !can || !model.changes.length;
      fault.disabled = !can || !opt.faults.length;
      live.hidden = !running;
      /* the speed belongs to the replay; while the page follows the simulator its place has the other switch */
      sel.hidden = follows; slowBtn.hidden = !follows;
      live.setAttribute('aria-pressed', String(mode === 'live'));
      live.title = mode === 'live' ? 'The page follows the simulation' : 'Go to the newest second and follow the simulation (key: L)';
    },
    /** Keys of the page that work while no field or button has the focus. */
    key(e) {
      const f = { ' ': () => mode === 'play' ? api.hold() : api.play(), ',': () => api.step(-1), '.': () => api.step(1), f: () => api.toFault(), l: () => running && api.live() }[e.key.toLowerCase()];
      if (!f || play.disabled) return false;
      f();
      return true;
    },
    destroy() { tl.destroy() },
  };
  return api;
}
