/* API access, router, shared state, formatting and the event stream (DESIGN.md section 6). */

/* ---------------------------------------------------------------- API */
const SLOW = 20e3, LONGEST = 600e3;      // ms until the page says that a request takes long, and until a GET is given up
let nSlow = 0;
/** bus event "slow": the number of requests that wait for more than 20 s, at every change */
async function call(url, opt = {}) {
  const stop = new AbortController(), outer = opt.signal, cut = () => stop.abort();
  let slow = false, late = false, r, j = null;
  if (outer) outer.aborted ? cut() : outer.addEventListener('abort', cut, { once: true });
  const t1 = setTimeout(() => { slow = true; bus.emit('slow', ++nSlow) }, SLOW);
  const t2 = opt.method ? 0 : setTimeout(() => { late = true; cut() }, LONGEST);
  try {
    r = await fetch(url, { ...opt, signal: stop.signal });
    j = await r.json();
  } catch (e) {
    if (late) throw Error('The server gave no answer within 10 minutes. Look at the log of the container.');
    if (e.name === 'AbortError') throw e;
    throw Error(r ? `The server answered ${r.status} without JSON` : 'The dashboard server does not answer. Is the container running?');
  } finally {
    clearTimeout(t1); clearTimeout(t2);
    if (outer) outer.removeEventListener('abort', cut);
    if (slow) bus.emit('slow', --nSlow);
  }
  if (!r.ok) throw Error((j && j.error) || `The server answered ${r.status}`);
  return j;
}
/** '/api/<path>?<params>'; null, undefined and '' values are left out */
export function apiUrl(path, params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) if (v !== null && v !== undefined && v !== '') q.set(k, v);
  const s = q.toString();
  return '/api/' + path + (s ? '?' + s : '');
}
export const api = {
  get: (path, params, signal) => call(apiUrl(path, params), { signal }),
  post: (path, body) => call('/api/' + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
  }),
};
export const exp = name => 'exp/' + encodeURIComponent(name);

/* ---------------------------------------------------------------- events and state */
const subs = new Map();
export const bus = {
  on(ev, fn) {
    if (!subs.has(ev)) subs.set(ev, new Set());
    subs.get(ev).add(fn);
    return () => subs.get(ev).delete(fn);
  },
  emit(ev, data) { for (const fn of [...(subs.get(ev) || [])]) { try { fn(data) } catch (e) { console.error(ev, e) } } },
};
/** meta = GET meta; name / exp = the open experiment and its details (GET exp/<name>) */
export const state = { meta: null, name: null, exp: null };

let open = null;
/** The router says which experiment the page belongs to (null = none). */
export function openExp(name) {
  open = name;
  if (state.name !== name) { state.name = null; state.exp = null }
}
/** Reads an experiment.  An answer that comes after the page has changed leaves the shared state alone. */
export async function loadExp(name) {
  const d = await api.get(exp(name));
  if (name !== open) return d;
  state.name = name;
  state.exp = d;
  bus.emit('exp', d);
  return d;
}

/* ---------------------------------------------------------------- router: #/exp/<name>/<tab>?case=... */
const plain = s => { try { return decodeURIComponent(s) } catch (e) { return s } };    // a damaged address stays as it is
export function parseHash(hash = location.hash) {
  const [p, q] = hash.replace(/^#\/?/, '').split('?');
  return { parts: p.split('/').filter(Boolean).map(plain), q: Object.fromEntries(new URLSearchParams(q || '')) };
}
export function link(parts, q) {
  const s = new URLSearchParams(Object.entries(q || {}).filter(([, v]) => v !== null && v !== undefined && v !== '')).toString();
  return '#/' + [].concat(parts).map(encodeURIComponent).join('/') + (s ? '?' + s : '');
}
export function go(parts, q, replace) {
  const u = link(parts, q);
  if (replace) history.replaceState(null, '', u); else location.hash = u;
}
/** Changes query values of the current address without a page change (a selected case, a layer). */
export function setQuery(q) {
  const r = parseHash();
  history.replaceState(null, '', link(r.parts, { ...r.q, ...q }));
}

/* ---------------------------------------------------------------- live stream */
/** Four windows of this browser have a stream at a time, so two connections stay free for everything else.  A fifth takes the
    place of the window that was used longest ago; that one gets a place again as soon as it is used.  -> release() */
const PLACES = [0, 1, 2, 3].map(i => 'stream' + i);
async function place(lost) {
  if (!navigator.locks) return () => {};
  const take = (id, opt) => new Promise(ok => {
    navigator.locks.request('mwdash.' + id, opt, lock => lock ? new Promise(free => { mem.set(id, Date.now()); ok(free) }) : ok(null)).catch(lost);
  });
  for (const id of PLACES) { const free = await take(id, { ifAvailable: true }); if (free) return free }
  return take([...PLACES].sort((a, b) => mem.get(a, 0) - mem.get(b, 0))[0], { steal: true });
}
/** Server-sent events of an experiment.  The browser reconnects by itself; the server then sends the history again.
    A browser opens at most six connections to one server, so a hidden window gives its stream back after 5 s and opens it
    again when it is visible.  bus event "yield": true when another window took the place of this one, false when it is back. */
export function stream(name, caseId, on) {
  let es = null, timer = 0, free = null, asking = false, closed = false, gave = false;
  const start = async () => {
    if (asking || closed) return;
    asking = true;
    stop();
    let mine = null;
    mine = await place(() => { if (!mine || free !== mine) return; free = null; stop(); gave = true; bus.emit('yield', true) });
    asking = false;
    if (closed) return mine();
    free = mine;
    if (gave) { gave = false; bus.emit('yield', false) }
    es = new EventSource(apiUrl(exp(name) + '/stream', { case: caseId }));
    const me = es;
    for (const ev of ['snapshot', 'trace', 'log']) if (on[ev]) es.addEventListener(ev, e => on[ev](JSON.parse(e.data)));
    es.onerror = () => { if (on.error) on.error(me.readyState === 2) };
    es.onopen = () => { if (on.open) on.open() };
  };
  const stop = () => { if (es) es.close(); if (free) free(); es = free = null };
  const seen = () => {
    clearTimeout(timer);
    if (document.hidden) timer = setTimeout(stop, 5000);
    else if (!es || es.readyState === 2) start();
  };
  if (!document.hidden) start();
  const used = () => { if (!es && !document.hidden) start() };
  document.addEventListener('visibilitychange', seen);
  for (const ev of ['focus', 'pointerdown']) addEventListener(ev, used);
  return { close() {
    closed = true;
    clearTimeout(timer);
    document.removeEventListener('visibilitychange', seen);
    for (const ev of ['focus', 'pointerdown']) removeEventListener(ev, used);
    stop();
    if (gave) bus.emit('yield', false);
  } };
}

/* ---------------------------------------------------------------- formatting */
const nf = new Intl.NumberFormat('en-GB', { maximumFractionDigits: 0 });
const none = x => x === null || x === undefined || x === '' || Number.isNaN(x);
const p2 = n => String(n).padStart(2, '0');
export const DASH = '–';
export const fmt = {
  int: x => none(x) ? DASH : nf.format(x),
  num: (x, d = 1) => none(x) ? DASH : Number(x).toLocaleString('en-GB', { maximumFractionDigits: d, minimumFractionDigits: 0 }),
  pct: (x, d = 0) => none(x) ? DASH : (100 * x).toFixed(d) + ' %',
  bytes(b) {
    if (none(b)) return DASH;
    const u = ['B', 'kB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (b >= 1000 && i < 4) { b /= 1000; i++ }
    return (i && b < 100 ? b.toFixed(1) : Math.round(b)) + ' ' + u[i];
  },
  /** seconds as a duration: 7.2 s, 49 s, 3 min 20 s, 2 h 05 min, 24 h */
  dur(s) {
    if (none(s)) return DASH;
    s = Math.max(0, +s);
    if (s < 10) return s.toFixed(1) + ' s';
    s = Math.round(s);
    if (s < 90) return s + ' s';
    const [big, rest, a, b] = s < 3600 ? [Math.floor(s / 60), s % 60, 'min', 's'] : [Math.floor(s / 3600), Math.floor(s % 3600 / 60), 'h', 'min'];
    return `${big} ${a}` + (rest ? ` ${p2(rest)} ${b}` : '');
  },
  /** seconds from the start of the simulation as hh:mm[:ss]; days beyond 24 h are shown as +1d */
  clock(t, sec = true) {
    if (none(t)) return DASH;
    t = Math.round(t);
    const d = Math.floor(t / 86400), r = t - d * 86400;
    return (d ? `+${d}d ` : '') + p2(Math.floor(r / 3600)) + ':' + p2(Math.floor(r % 3600 / 60)) + (sec ? ':' + p2(r % 60) : '');
  },
  utc: (epoch, sec = true) => none(epoch) ? DASH : new Date(epoch * 1000).toISOString().replace('T', ' ').slice(0, sec ? 19 : 16),
  /** time of day in UTC, hh:mm:ss; ms as of Date.now() */
  utcClock: (ms = Date.now()) => none(ms) ? DASH : new Date(ms).toISOString().slice(11, 19),
  /** P-1 -> R-1 (documents and pages use R; fault strings keep the code id) */
  scen(id) {
    const s = state.meta && state.meta.scenarios.find(x => x.id === id);
    return s ? s.label : id;
  },
  rank: (r, u) => none(r) ? DASH : (u && r > u ? 'not ranked' : '#' + r),
  topo: t => String(t).split('/').pop(),
};
/** 'set/topo/low/P-01' -> its parts */
export function caseParts(id) {
  const [set, topo, fid, tag] = String(id).split('/');
  return { set, topo, fid, tag, key: set + '/' + topo };
}
/** All faults of a case in words: "R-1 + R-2", "BASE (no fault)".  c = a case row; rows without the column faults are looked up
    in the open experiment. */
export function caseFaults(c) {
  const id = c.case_id || String(c), { tag } = caseParts(id);
  const row = c.faults === undefined && state.exp ? (state.exp.cases || []).find(x => x.case_id === id) || c : c;
  const l = [...new Set([...String(row.faults || '').matchAll(/(?:^|,)\s*([PN]-\d+)[:@]/g)].map(m => fmt.scen(m[1])))];
  if (l.length) return l.join(' + ');
  if (row.scenario === 'BASE' || /^BASE(_|$)/.test(tag)) return 'BASE (no fault)';
  const t = /^([PN])-?0*(\d+)(_|$)/.exec(tag);
  return row.scenario ? fmt.scen(row.scenario) : t ? fmt.scen(`${t[1]}-${t[2]}`) : tag;
}
/** real_s001_n70 · R-1 + R-2 (TWO); the tag stands there when it says more than the faults */
export const caseLabel = c => {
  const { topo, fid, tag } = caseParts(c.case_id || c), what = caseFaults(c), seed = /^(?:[PN]-?\d+|BASE)_s(\d+)$/.exec(tag);
  return `${topo} · ${what}${seed ? `, seed ${seed[1]}` : /^([PN]-?\d+|BASE)$/.test(tag) || tag === what ? '' : ` (${tag})`}${fid === 'high' ? ' · high' : ''}`;
};

/** Remembered per browser; works without storage. */
export const mem = {
  get(k, d) { try { const v = localStorage.getItem('mwdash.' + k); return v === null ? d : JSON.parse(v) } catch (e) { return d } },
  set(k, v) { try { localStorage.setItem('mwdash.' + k, JSON.stringify(v)) } catch (e) { /* storage blocked */ } },
};
