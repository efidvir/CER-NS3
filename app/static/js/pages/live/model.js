/* The network of one case, made from the records of its live trace (DESIGN.md section 5).

   push(records) takes them in file order, at(t) gives the state at a simulated second.  The live view, a new connection
   (reset, then the history again), a change of the case and the replay all use these two calls, so they agree.
   Alarms are columns of numbers: 100,000 alarms need 4 MB, and one at(t) takes less than a millisecond for them. */

const OPEN = 0x7fffffff;
/** More alarms than this are counted and left out; events.csv.gz of the case has them all. */
const MAX_ALARMS = 1500000;
/** What happened, in the order of the log; KIND[n] is the record name of the trace. */
export const KIND = ['al', 'cl', 'ln', 're', 'pw', 'fa'];
const TICK = ['t', 'w', 'ev', 'on', 'ld', 'un', 'off', 'offered', 'delivered', 'rc', 'ns', 'tx', 'rx', 'drop', 'tcp', 'q', 'shed'];

/** Typed columns that double their size when they are full. */
class Cols {
  constructor(shape) { this.shape = shape; this.n = 0; this.cap = 1024; for (const [k, T] of Object.entries(shape)) this[k] = new T(this.cap) }
  next() {
    if (this.n === this.cap) {
      this.cap *= 2;
      for (const [k, T] of Object.entries(this.shape)) { const a = new T(this.cap); a.set(this[k]); this[k] = a }
    }
    return this.n++;
  }
}
/** Index of the first value of a sorted list that is larger than t. */
export function after(list, t, n = list.length) {
  let a = 0, b = n;
  while (a < b) { const m = (a + b) >> 1; if (list[m] <= t) a = m + 1; else b = m }
  return a;
}
/** Short names for texts of the trace (alarm keys, link ids). */
class Names {
  constructor() { this.list = []; this.map = new Map() }
  id(s) { let i = this.map.get(s); if (i === undefined) { i = this.list.length; this.list.push(s); this.map.set(s, i) } return i }
}

export class TraceModel {
  constructor() { this.reset() }

  reset() {
    /** the records init and end, null until they come */
    this.init = null; this.end = null;
    /** newest simulated second of the trace */
    this.now = 0;
    this.records = 0; this.cut = 0;
    this.keys = new Names(); this.links = new Names();
    this.alarms = new Cols({ t0: Int32Array, t1: Int32Array, ne: Int32Array, link: Int32Array, key: Uint16Array, car: Uint8Array, inst: Uint8Array });
    this.open = new Map();
    this.log = new Cols({ t: Int32Array, kind: Uint8Array, ref: Int32Array });
    this.changes = [];
    this.ticks = Object.fromEntries(TICK.map(k => [k, []]));
    this.track = { ln: new Map(), re: new Map(), pw: new Map(), fa: new Map() };
    this.rf = new Map();
    this.perMin = [];
    this.peak = { on: 0, t: 0 };
  }
  get simS() { return this.init ? this.init.sim_s : null }
  get faults() { return this.init ? this.init.faults || [] : [] }
  get high() { return !!this.init && this.init.fidelity === 'high' }

  push(recs) { for (const r of recs) this.take(r) }
  take(r) {
    this.records++;
    if (r.t > this.now) this.now = this.init ? Math.min(r.t, this.init.sim_s) : r.t;
    switch (r.k) {
      case 'al': return this.raise(r);
      case 'cl': {
        const i = this.open.get(r.i);
        if (i === undefined) return;
        this.open.delete(r.i);
        this.alarms.t1[i] = r.t;
        return this.note(r.t, 1, i);
      }
      case 'tick': {
        for (const k of TICK) this.ticks[k].push(r[k] ?? null);
        if (r.on > this.peak.on) this.peak = { on: r.on, t: r.t };
        return;
      }
      case 'rf': {
        const id = r.l + '|' + r.d;
        let c = this.rf.get(id);
        if (!c) this.rf.set(id, c = { link: r.l, d: r.d, t: [], rsl: [], mse: [], prof: [], br: [], tp: [] });
        for (const k of ['t', 'rsl', 'mse', 'prof', 'br', 'tp']) c[k].push(r[k] ?? null);
        return;
      }
      case 'ln': return this.change('ln', r.t, r.l, r.up);
      case 're': return this.change('re', r.t, r.ne, r.up);
      case 'pw': return this.change('pw', r.t, r.ne, r.on);
      case 'fa': return this.change('fa', r.t, r.i, r.on);
      case 'init': this.init = r; return;
      case 'end': this.end = r; this.now = this.init ? this.init.sim_s : r.t; return;
      default: // a record of a newer simulator build
    }
  }
  raise(r) {
    const A = this.alarms;
    if (A.n >= MAX_ALARMS) { this.cut++; return }
    const i = A.next();
    A.t0[i] = r.t; A.t1[i] = r.inst ? r.t : OPEN; A.ne[i] = r.ne; A.link[i] = r.l === undefined ? -1 : this.links.id(r.l);
    A.key[i] = this.keys.id(r.key); A.car[i] = r.c || 0; A.inst[i] = r.inst ? 1 : 0;
    if (!r.inst) this.open.set(r.i, i);
    const m = Math.max(0, Math.floor(r.t / 60));
    while (this.perMin.length <= m) this.perMin.push(0);
    this.perMin[m]++;
    this.note(r.t, 0, i);
  }
  change(k, t, id, on) {
    const m = this.track[k], c = m.get(id);
    if (c) c.push(t, on); else m.set(id, [t, on]);
    this.changes.push({ k, t, id, on });
    this.note(t, KIND.indexOf(k), this.changes.length - 1);
  }
  /** The log is sorted by the time of the event itself: an alarm can be written some seconds after its own time. */
  note(t, kind, ref) {
    const L = this.log;
    let i = L.next();
    for (; i > 0 && L.t[i - 1] > t; i--) { L.t[i] = L.t[i - 1]; L.kind[i] = L.kind[i - 1]; L.ref[i] = L.ref[i - 1] }
    L.t[i] = t; L.kind[i] = kind; L.ref[i] = ref;
  }

  /** Everything that holds at second t: alarms per site {n, sev}, links out of routing, sites out of reach or without power,
      faults, last tick.  sev = the highest of the numbers that `grade` has for the alarm keys (by their number). */
  at(t, grade = []) {
    const A = this.alarms, per = new Map();
    let on = 0, ev = 0;
    for (let i = 0; i < A.n; i++) {
      if (A.t0[i] > t) continue;
      ev++;
      if (A.t1[i] <= t) continue;
      on++;
      let s = per.get(A.ne[i]);
      if (!s) per.set(A.ne[i], s = { n: 0, sev: 0 });
      s.n++;
      s.sev = Math.max(s.sev, grade[A.key[i]] || 0);
    }
    const set = (k, v) => {
      const s = new Set();
      for (const [id, c] of this.track[k]) for (let j = c.length - 2; j >= 0; j -= 2) if (c[j] <= t) { if (c[j + 1] === v) s.add(id); break }
      return s;
    };
    const i = after(this.ticks.t, t) - 1;
    return { t, on, ev, per, down: set('ln', 0), dark: set('re', 0), off: set('pw', 0), faults: set('fa', 1), tick: i < 0 ? null : i };
  }
  /** Entries of the log in (a, b] as a range of indexes. */
  span(a, b) { const L = this.log; return [after(L.t, a, L.n), after(L.t, b, L.n)] }
  /** One entry of the log: {t, kind, alarm: row number} or {t, kind, change: {k, id, on}}. */
  entry(i) {
    const L = this.log, kind = KIND[L.kind[i]];
    return kind === 'al' || kind === 'cl' ? { i, t: L.t[i], kind, alarm: L.ref[i] } : { i, t: L.t[i], kind, change: this.changes[L.ref[i]] };
  }
  /** Alarms raised in (a, b]. */
  raised(a, b) {
    let n = 0;
    const [i, j] = this.span(a, b), L = this.log;
    for (let k = i; k < j; k++) if (L.kind[k] === 0) n++;
    return n;
  }
  /** Alarms of a site or link that are active at t, newest first. */
  active(t, { node, link }, max = 12) {
    const A = this.alarms, l = link === undefined ? null : this.links.map.get(link), out = [];
    let n = 0;
    for (let i = A.n - 1; i >= 0; i--) {
      if (A.t0[i] > t || A.t1[i] <= t || (l === null ? A.ne[i] !== node : A.link[i] !== l)) continue;
      if (n++ < max) out.push(i);
    }
    return { n, rows: out };
  }
  /** Since when a site, link or fault is in its present state; null when it never changed before t. */
  since(k, id, t) {
    const c = this.track[k].get(id);
    if (c) for (let j = c.length - 2; j >= 0; j -= 2) if (c[j] <= t) return { t: c[j], on: c[j + 1] };
    return null;
  }
  /** Value of a tick column at tick i. */
  val(k, i) { return i === null || i === undefined ? null : this.ticks[k][i] ?? null }
  /** Alarms raised over the whole run as at most 120 columns for the timeline: [[t, 0..1]]. */
  marks() {
    const end = this.simS || 0, step = [60, 300, 900, 1800, 3600, 7200, 21600].find(x => end / x <= 120) || 86400, out = [];
    let max = 0;
    for (let t = 0; t < end; t += step) {
      let n = 0;
      for (let i = t / 60; i < Math.min((t + step) / 60, this.perMin.length); i++) n += this.perMin[i];
      out.push([t, n]);
      max = Math.max(max, n);
    }
    return max ? out.map(([t, n]) => [t, n / max]) : [];
  }
}
