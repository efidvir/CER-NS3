/* Components of the dashboard (DESIGN.md section 6).  Everything is built with DOM nodes; data is always set as
   text, never as HTML.  Classes are in css/app.css, colours in css/tokens.css. */
import { api, apiUrl, fmt, DASH } from './core.js';

/* ---------------------------------------------------------------- DOM builder */
/** h('div.panel#main', {onclick, title, dataset:{}, style:{}, ...}, children...)  null and false children are skipped */
export function h(tag, props, ...kids) {
  const m = /^([a-z0-9-]*)((?:[.#][\w-]+)*)$/i.exec(tag);
  const el = document.createElement(m[1] || 'div');
  for (const x of m[2].match(/[.#][\w-]+/g) || []) x[0] === '.' ? el.classList.add(x.slice(1)) : el.id = x.slice(1);
  if (props && (props instanceof Node || typeof props !== 'object' || Array.isArray(props))) { kids.unshift(props); props = null }
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.classList.add(...String(v).split(/\s+/).filter(Boolean));
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k === 'style') for (const [a, b] of Object.entries(v)) a.startsWith('--') ? el.style.setProperty(a, b) : el.style[a] = b;
    else if (k in el && !k.startsWith('aria') && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  return add(el, kids);
}
export function add(el, ...kids) {
  for (const k of kids.flat(9)) if (k !== null && k !== undefined && k !== false) el.append(k instanceof Node ? k : String(k));
  return el;
}
export function fill(el, ...kids) { el.replaceChildren(); return add(el, kids) }

/* ---------------------------------------------------------------- icons (24 px grid, 1.6 px stroke) */
const I = {
  overview: 'M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z', plus: 'M12 5v14M5 12h14',
  map: 'M12 21s7-6.3 7-12a7 7 0 1 0-14 0c0 5.7 7 12 7 12zM12 11.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z',
  algo: 'M9 3v5l-5 9a3 3 0 0 0 2.6 4.5h10.8A3 3 0 0 0 20 17l-5-9V3M8 3h8M7 15h10', files: 'M4 6a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z',
  antenna: 'M12 13v8M8 21h8M12 13a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM7.8 15.2a6 6 0 0 1 0-8.4M16.2 6.8a6 6 0 0 1 0 8.4M5 18a10 10 0 0 1 0-14M19 4a10 10 0 0 1 0 14',
  check: 'M5 12.5l4.5 4.5L19 7.5', x: 'M6 6l12 12M18 6L6 18', warn: 'M12 4L2.8 20h18.4zM12 10v4.5M12 17.2v.3', info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5.5M12 7.6v.3',
  run: 'M12 3a9 9 0 1 0 9 9', play: 'M7 4.5v15l12-7.5z', pause: 'M8 5v14M16 5v14', stop: 'M6 6h12v12H6z', down: 'M12 4v11M7 11l5 5 5-5M5 20h14', eye: 'M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
  file: 'M6 3h8l4 4v14H6zM14 3v4h4', copy: 'M9 9h11v11H9zM5 15H4V4h11v1', trash: 'M5 7h14M10 4h4M7 7l1 13h8l1-13M10 11v5M14 11v5', sun: 'M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M5 5l1.8 1.8M17.2 17.2L19 19M19 5l-1.8 1.8M6.8 17.2L5 19',
  help: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM9.3 9.4a2.8 2.8 0 1 1 4.3 2.4c-1.1.7-1.6 1.2-1.6 2.3M12 17.2v.3',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20.5 20.5L16 16', target: 'M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM12 1.5V5M12 19v3.5M1.5 12H5M19 12h3.5', diamond: 'M12 3l8 9-8 9-8-9z', bolt: 'M13 2L5 13.5h6L10 22l8.5-12H12z',
  edit: 'M4 20l1-4.5L16.5 4 20 7.5 8.5 19z', refresh: 'M20 5v5h-5M4 19v-5h5M19 10a7.5 7.5 0 0 0-13.5-2.5M5 14a7.5 7.5 0 0 0 13.5 2.5', layers: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5', more: 'M5 12h.01M12 12h.01M19 12h.01', back: 'M15 5l-7 7 7 7', next: 'M9 5l7 7-7 7', wave: 'M2 12h3l2.5-7 4 14 4-11 2 4H22', clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5.5l3.5 2', upload: 'M12 16V5M7 9l5-5 5 5M5 20h14', box: 'M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8',
};
export function icon(name, size = 16) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  for (const [k, v] of Object.entries({ viewBox: '0 0 24 24', width: size, height: size, fill: 'none', stroke: 'currentColor', 'stroke-width': name === 'more' ? 3 : 1.7, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) s.setAttribute(k, v);
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', I[name] || I.info);
  s.append(p);
  return s;
}

/* ---------------------------------------------------------------- small pieces */
const PILL = { pass: ['ok', 'check'], done: ['ok', 'check'], ready: ['ok', 'check'], ok: ['ok', 'check'], fail: ['fail', 'x'], failed: ['fail', 'x'], blocked: ['fail', 'x'], crashed: ['fail', 'x'], warn: ['warn', 'warn'], warnings: ['warn', 'warn'], interrupted: ['warn', 'warn'], stopped: ['warn', 'stop'], running: ['run', 'run'], info: ['', 'info'], waiting: ['', 'clock'], queued: ['', 'clock'], truth: ['truth', 'diamond'], algo: ['algo', 'target'] };
/** 1 case, 12 cases */
export const plural = (n, one, many = one + 's') => `${fmt.int(n)} ${n === 1 ? one : many}`;
/** A state with icon and word: pill('done'), pill('running', 'simulating') */
export function pill(st, text) {
  const [c, i] = PILL[st] || ['', 'info'];
  return h('span.pill', { class: c }, icon(i, 12), text || st || 'waiting');
}
export const btn = (text, onclick, o = {}) => h('button.btn', { type: o.type || 'button', class: o.cls, disabled: !!o.disabled, title: o.title, 'aria-label': o.label, onclick: onclick && guard(onclick) }, o.icon && !o.end && icon(o.icon, o.cls && o.cls.includes('sm') ? 13 : 15), text, o.end && icon(o.icon, 13));
export const linkBtn = (text, href, o = {}) => h('a.btn', { href, class: o.cls, title: o.title, download: o.download, target: o.target, rel: o.target && 'noopener' }, o.icon && icon(o.icon, 15), text);
export const kpi = ({ label, value, unit, sub, hero, title }) => h('div.kpi', { class: hero && 'hero', title }, h('div.l', label), h('div.v', value ?? DASH, unit && h('small', unit)), h('div.s', sub || ''));
export const kpis = list => h('div.kpis', list.filter(Boolean).map(kpi));
export const note = (kind, ...body) => h('div.note', { class: kind, role: kind === 'fail' ? 'alert' : null }, icon({ fail: 'x', warn: 'warn', ok: 'check' }[kind] || 'info'), h('div', body.map(b => typeof b === 'string' ? h('p', b) : b)));
export const spinner = text => h('span.row', h('span.spinner'), text || '');
export const emptyState = ({ icon: i = 'info', title, text, action }) => h('div.empty', icon(i, 34), h('h3', title), text && h('p', text), action);
export const kv = pairs => h('dl.kv', pairs.filter(Boolean).map(([k, v]) => [h('dt', k), h('dd', v === null || v === undefined || v === '' ? DASH : v)]));
/** a share from 0 to 1.  A high load turns yellow and red; plain: a progress, which does not.  .set(share) changes it */
export function meter(share, label, { plain } = {}) {
  const i = h('i'), el = h('div.meter', { role: 'meter', 'aria-label': label, 'aria-valuemin': 0, 'aria-valuemax': 100 }, i);
  el.set = x => { i.style.width = Math.min(100, Math.max(0, x * 100)) + '%'; el.setAttribute('aria-valuenow', Math.round(x * 100)); el.classList.toggle('crit', !plain && x > .92); el.classList.toggle('warn', !plain && x > .8 && x <= .92) };
  el.set(share);
  return el;
}
/** done / failed / running out of total.  The running part is striped: it has begun and is not done. */
export function progress({ done = 0, failed = 0, running = 0, total = 0 }) {
  const w = n => ({ style: { width: (total ? 100 * n / total : 0) + '%' } });
  return h('div.progress', { role: 'img', 'aria-label': `${done} done, ${failed} failed, ${running} running of ${total}` }, done ? h('i.done', w(done)) : null, failed ? h('i.failed', w(failed)) : null, running ? h('i.running', w(running)) : null);
}

export function panel({ title, sub, actions, body, cls, bodyCls, id, level = 2 }) {
  const b = h('div.body', { class: bodyCls }, body);
  const el = h('section.panel', { class: cls, id }, title && h('header', h('h' + level, title), sub && h('span.dim.small', sub), h('span.sp'), actions), b);
  el.set = (...k) => fill(b, k);
  el.bodyEl = b;
  return el;
}
export function fold(summary, body, open) { return h('details.fold', { open: !!open }, h('summary', summary), body) }

/** Single choice from a few options. */
export function seg({ items, value, onChange, label }) {
  const el = h('div.seg', { role: 'group', 'aria-label': label });
  el.set = v => { value = v; for (const b of el.children) b.setAttribute('aria-pressed', String(b.dataset.v === String(v))) };
  for (const it of items) el.append(h('button', { type: 'button', dataset: { v: String(it.value) }, title: it.title, disabled: !!it.disabled, onclick: () => { el.set(it.value); onChange(it.value) } }, it.label ?? it.value));
  el.set(value);
  return el;
}
export function tabs({ items, value, onChange, label }) {
  const el = h('div.tabs', { role: 'tablist', 'aria-label': label });
  el.set = v => { for (const b of el.children) { const s = b.dataset.v === v; b.setAttribute('aria-selected', String(s)); b.tabIndex = s ? 0 : -1 } };
  for (const it of items) el.append(h('button', { type: 'button', role: 'tab', dataset: { v: it.id }, onclick: () => { el.set(it.id); onChange(it.id) } }, it.label, it.badge !== undefined && h('span.badge', it.badge)));
  el.addEventListener('keydown', e => {
    const i = [...el.children].indexOf(document.activeElement), d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (i >= 0 && d) { const b = el.children[(i + d + el.children.length) % el.children.length]; b.focus(); b.click() }
  });
  el.set(value);
  return el;
}

/* ---------------------------------------------------------------- table */
/** columns: {key, label, num, fmt(v,row)->text, render(v,row)->Node, sort(v,row)->value, title, width}.
    Long tables draw only the visible rows (29 px each); set wrap for tables with tall rows.
    Keyboard, with onRow: the table is one tab stop.  Arrow keys, Page up and down, Home and End move between the rows, Enter
    opens a row, Space ticks its check box (without one it opens the row), Tab goes to the controls of that row. */
export function table({ columns, rows = [], key = r => r.id, onRow, selected, empty = 'Nothing to show.', height, sort, wrap, caption }) {
  const tb = h('tbody'), thead = h('thead'), el = h('div.tw', { style: height ? { maxHeight: typeof height === 'number' ? height + 'px' : height } : null, tabindex: onRow ? null : 0, role: 'region', 'aria-label': caption || 'table' }, h('table.t', thead, tb));
  const RH = 29;
  let cur = rows, sk = sort && sort.key, desc = !!(sort && sort.desc), act = selected;      // act = key of the row that is the tab stop
  const drawn = new Map(), info = new WeakMap();                                            // key -> tr; tr -> {k, ctl: its controls}
  const val = (c, r) => c.sort ? c.sort(r[c.key], r) : r[c.key];
  const order = () => {
    const c = columns.find(x => x.key === sk);
    if (!c) return rows;
    return [...rows].sort((a, b) => {
      const x = val(c, a), y = val(c, b), nx = x === null || x === undefined || x === '', ny = y === null || y === undefined || y === '';
      if (nx || ny) return nx - ny;
      const d = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'en', { numeric: true });
      return desc ? -d : d;
    });
  };
  const cell = (c, r) => {
    const v = r[c.key], td = h('td', { class: c.num ? 'n' : null });
    const x = c.render ? c.render(v, r) : c.fmt ? c.fmt(v, r) : v;
    return add(td, x === null || x === undefined || x === '' ? DASH : x);
  };
  /** makes a row the tab stop, or takes it and its controls out of the tab order */
  const stop = (tr, on) => { if (tr) { tr.tabIndex = on ? 0 : -1; for (const x of info.get(tr).ctl) x.tabIndex = on ? 0 : -1 } };
  const activate = k => { if (k !== act) stop(drawn.get(act), false); act = k; stop(drawn.get(k), true) };
  const goRow = i => {
    i = Math.max(0, Math.min(cur.length - 1, i));
    const k = key(cur[i]);
    if (!drawn.has(k)) { el.scrollTop = i * RH - el.clientHeight / 2; window_(true) }
    activate(k);
    drawn.get(k).focus();
  };
  const row = r => {
    const k = key(r), is = selected !== undefined && selected === k, tr = h('tr', { class: (onRow ? 'click ' : '') + (is ? 'sel' : ''), 'aria-current': is ? 'true' : null }, columns.map(c => cell(c, r)));
    if (!onRow) return tr;
    drawn.set(k, tr);
    info.set(tr, { k, ctl: [...tr.querySelectorAll('button,a[href],input,select,[tabindex]')].filter(x => x.tabIndex >= 0) });
    stop(tr, k === act);
    tr.addEventListener('click', e => { if (!e.target.closest('button,a,input,select')) { el.select(k); onRow(r) } });
    tr.addEventListener('focusin', () => activate(k));
    tr.addEventListener('keydown', e => {
      if (e.target !== tr) return;
      const i = cur.indexOf(r), page = Math.max(1, Math.floor(el.clientHeight / RH) - 2);
      const to = { ArrowDown: i + 1, ArrowUp: i - 1, PageDown: i + page, PageUp: i - page, Home: 0, End: cur.length - 1 }[e.key];
      if (to === undefined && e.key !== 'Enter' && e.key !== ' ') return;
      e.preventDefault();
      if (to !== undefined) return goRow(to);
      const box = e.key === ' ' && tr.querySelector('input[type=checkbox]');
      if (box) box.click(); else { el.select(k); onRow(r) }
    });
    return tr;
  };
  /** draws again and puts the keyboard focus back on the same row, control or column head */
  const keep = fn => {
    const a = document.activeElement, tr = tb.contains(a) && a.closest('tr'), at = tr && info.get(tr), n = at ? at.ctl.indexOf(a) : -1, th = thead.contains(a) ? [...thead.querySelectorAll('button')].indexOf(a) : -1;
    drawn.clear();
    fn();
    if (onRow && cur.length && !drawn.has(act)) activate(wrap || cur.length <= 300 ? key(cur[0]) : key(cur[Math.min(cur.length - 1, Math.ceil(el.scrollTop / RH))]));
    const now = at && drawn.get(at.k), b = th >= 0 && thead.querySelectorAll('button')[th];
    if (now) (info.get(now).ctl[n] || now).focus({ preventScroll: true }); else if (b) b.focus({ preventScroll: true });
  };
  const spacer = px => h('tr', { 'aria-hidden': 'true' }, h('td', { colspan: columns.length, style: { height: px + 'px', padding: 0, border: 0 } }));
  let from = -1;
  const window_ = force => {
    if (wrap || cur.length <= 300) return;
    const a = Math.max(0, Math.floor(el.scrollTop / RH) - 20);
    if (!force && Math.abs(a - from) < 10) return;
    from = a;
    const b = Math.min(cur.length, a + Math.ceil((el.clientHeight || 600) / RH) + 50);
    keep(() => tb.replaceChildren(spacer(a * RH), ...cur.slice(a, b).map(row), spacer((cur.length - b) * RH)));
  };
  const draw = () => keep(() => {
    fill(thead, h('tr', columns.map(c => h('th', { class: c.num ? 'n' : null, scope: 'col', style: c.width ? { width: c.width } : null, title: c.title, 'aria-sort': c.key === sk ? (desc ? 'descending' : 'ascending') : null },
      c.sortable === false ? c.label : h('button', { type: 'button', onclick: () => { desc = c.key === sk ? !desc : !!c.num; sk = c.key; draw() } }, c.label)))));
    cur = order();
    if (!cur.length) tb.replaceChildren(h('tr', h('td.dim', { colspan: columns.length }, empty)));
    else if (wrap || cur.length <= 300) tb.replaceChildren(...cur.map(row));
    else window_(true);
  });
  el.addEventListener('scroll', () => window_());
  el.set = r => { rows = r || []; draw() };
  el.select = k => {
    selected = k;
    const i = cur.findIndex(r => key(r) === k);
    if (i >= 0 && onRow && !tb.contains(document.activeElement)) activate(k);
    if (!wrap && cur.length > 300) return window_(true);
    [...tb.children].forEach((tr, j) => { tr.classList.toggle('sel', i === j); i === j ? tr.setAttribute('aria-current', 'true') : tr.removeAttribute('aria-current') });
  };
  el.rows = () => cur;
  draw();
  return el;
}

/* ---------------------------------------------------------------- form fields */
/** One argument of the catalogue (DESIGN.md 4.1) as a control with label, unit, help, default mark and reset.
    Returns {el, value(), set(v), valid(), arg}; onChange(value, key) is called with a parsed value. */
export function field(arg, value, onChange = () => {}) {
  const def = arg.default ?? null, id = 'f_' + (arg.key || arg.name) + '_' + Math.random().toString(36).slice(2, 7);
  let v = value === undefined ? def : value, ctl, read, write;
  const err = h('div.err', { hidden: true, role: 'alert' }), dot = h('span.changed', { title: 'changed from the default' });
  const reset = h('button.btn.ghost.sm.icon', { type: 'button', title: `back to the default (${def === null || def === '' ? 'drawn or unset' : def})`, 'aria-label': 'reset ' + (arg.label || arg.name), onclick: () => { write(def); take() } }, icon('refresh', 12));
  const choices = (arg.choices || []).map(c => typeof c === 'object' ? c : { value: c, label: String(c) });
  const t = arg.type || (choices.length ? 'enum' : 'text');
  if (t === 'bool') {
    const on = x => x === true || x === 1 || x === '1' || x === 'true', isNum = typeof def === 'number';
    ctl = h('input', { type: 'checkbox', id, onchange: () => take() });
    read = () => isNum ? +ctl.checked : typeof def === 'string' ? String(ctl.checked) : ctl.checked;
    write = x => { ctl.checked = on(x) };
  } else if (t === 'enum' && choices.length && choices.length <= 4 && choices.every(c => String(c.label).length < 22)) {
    ctl = seg({ items: choices, value: v, label: arg.label || arg.name, onChange: x => { v = x; take() } });
    read = () => v; write = x => { v = x; ctl.set(x) };
  } else if (t === 'enum') {
    ctl = h('select', { id, onchange: () => take() }, choices.map(c => h('option', { value: String(c.value) }, c.label)));
    read = () => { const c = choices.find(o => String(o.value) === ctl.value); return c ? c.value : ctl.value }; write = x => { ctl.value = String(x) };
  } else if (t === 'number' || t === 'int') {
    ctl = h('input', { type: 'number', id, step: arg.step || (t === 'int' ? 1 : 'any'), min: arg.min ?? null, max: arg.max ?? null, placeholder: def === null || def === '' ? 'default' : String(def), inputmode: 'decimal', oninput: () => take() });
    read = () => ctl.value === '' ? null : Number(ctl.value); write = x => { ctl.value = x ?? '' };
  } else {
    ctl = h('input', { type: 'text', id, placeholder: arg.placeholder || (def === null || def === '' ? '' : String(def)), spellcheck: 'false', oninput: () => take() });
    read = () => ctl.value.trim(); write = x => { ctl.value = x ?? '' };
  }
  /** " dBm", " 1 seed", " 5 seeds": a counted noun loses its s for one */
  const unit = n => !arg.unit ? '' : ' ' + (n === 1 && /^[a-z]{3,}s$/.test(arg.unit) ? arg.unit.slice(0, -1) : arg.unit);
  const check = x => {
    if (t === 'number' || t === 'int') {
      if (x === null) return arg.required ? 'Enter a number.' : '';
      if (Number.isNaN(x) || (ctl.validity && ctl.validity.badInput)) return 'Enter a number.';
      if (t === 'int' && !Number.isInteger(x)) return 'Enter a whole number.';
      if (arg.min !== null && arg.min !== undefined && x < arg.min) return `The smallest value is ${arg.min}${unit(arg.min)}.`;
      if (arg.max !== null && arg.max !== undefined && x > arg.max) return `The largest value is ${arg.max}${unit(arg.max)}.`;
    }
    if (t === 'datetime' && x && !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?$/.test(x)) return 'Write the time as YYYY-MM-DD hh:mm (UTC).';
    if (arg.required && (x === '' || x === null)) return 'This value is needed.';
    return arg.check ? arg.check(x) || '' : '';
  };
  const same = (a, b) => (a ?? '') === (b ?? '') || String(a ?? '') === String(b ?? '');
  const mark = () => { const ch = !same(read(), def); dot.hidden = !ch; reset.style.visibility = ch ? '' : 'hidden'; const e = check(read()); err.textContent = e; err.hidden = !e; el.classList.toggle('bad', !!e); return !e };
  const take = () => { v = read(); mark(); onChange(v, arg.key || arg.name) };
  const more = arg.help && h('div.help', { id: id + '_help' }, arg.help);
  const el = h('div.field', { dataset: { key: arg.key || arg.name } },
    h('label.lab', { for: id }, arg.label || arg.name, arg.unit && h('span.unit', '(' + arg.unit + ')'), dot),
    h('div.ctl', t === 'bool' ? h('label.switch', ctl, h('span.small', arg.on_label || '')) : ctl, reset), err, more);
  if (more) {
    ctl.setAttribute('aria-describedby', more.id);
    tip(more, () => more.scrollHeight > more.clientHeight + 2 ? arg.help : null, { focus: el, below: true });   // app.css shows two lines of it
  }
  write(v);
  mark();
  return { el, arg, value: read, set: x => { write(x); mark() }, valid: () => !check(read()), error: () => check(read()) };
}

/* ---------------------------------------------------------------- layers */
const layers = () => document.getElementById('layers');
/** A message in the corner.  action = {label, run}: a button in it, such as Undo.  Returns a function that takes it away. */
export function toast(msg, kind = 'info', ms = 7000, action) {
  let box = layers().querySelector('.toast');
  if (!box) layers().append(box = h('div.toast', { 'aria-live': 'polite' }));
  const n = note(kind, String(msg && msg.message || msg));
  add(n, action && btn(action.label, () => { n.remove(); return action.run() }, { cls: 'sm' }), h('button.btn.ghost.sm.icon', { type: 'button', 'aria-label': 'close message', onclick: () => n.remove() }, icon('x', 12)));
  box.append(n);
  if (ms) setTimeout(() => n.remove(), kind === 'fail' ? ms * 2 : ms);
  return () => n.remove();
}
/** Wraps an event handler: an error becomes a message on the page. */
export const guard = fn => async (...a) => { try { return await fn(...a) } catch (e) { if (e && e.name !== 'AbortError') { console.error(e); toast(e, 'fail') } } };
const open_ = [];   /* dialogs and drawers, the last one is on top and gets the keys */
addEventListener('keydown', e => { if (e.key === 'Escape') hideTip(); const t = open_[open_.length - 1]; if (t) t.key(e) }, true);
/** Closes every dialog and drawer, the top one first, and the tooltip; the router calls it when the page changes. */
export const closeLayers = () => { hideTip(); for (const l of [...open_].reverse()) l.close() };
/** keep(): true keeps the dialog open when Escape is pressed, for a page that uses the key itself (choosing on the map).  Such a
    drawer works together with the page; every other dialog and drawer keeps the Tab key inside. */
function layer(cls, { title, body, actions, width, onClose, keep }) {
  const last = document.activeElement, trap = cls === 'modal' || !keep;
  const box = h('div', { class: cls, role: 'dialog', 'aria-modal': trap ? 'true' : null, 'aria-label': typeof title === 'string' ? title : 'dialog', tabindex: -1, style: width ? { '--w': width + 'px' } : null });
  const root = cls === 'modal' ? h('div.veil', { onpointerdown: e => { if (e.target === root) close() } }, box) : box;
  const me = {
    key(e) {
      if (e.key === 'Escape') { if (keep && keep(e)) return; e.stopPropagation(); e.preventDefault(); close() }
      const a = document.activeElement;
      if (e.key !== 'Tab' || !trap || (cls !== 'modal' && a !== document.body && !box.contains(a))) return;     // a click has moved to the page beside the drawer
      const f = [...box.querySelectorAll('button,[href],input,select,textarea,[tabindex]')].filter(x => !x.disabled && x.tabIndex >= 0 && x.offsetParent);
      const end = e.shiftKey ? f[0] : f[f.length - 1];
      if (f.length && (a === end || a === box && e.shiftKey || !box.contains(a))) { e.preventDefault(); f[e.shiftKey ? f.length - 1 : 0].focus() }
    },
  };
  const close = me.close = () => { const i = open_.indexOf(me); if (i < 0) return; open_.splice(i, 1); root.remove(); if (onClose) onClose(); if (last && last.isConnected) last.focus() };
  const b = h('div.body', body);
  add(box, h('header', h('h2.ell', title), h('button.btn.ghost.icon', { type: 'button', 'aria-label': 'close', onclick: () => close() }, icon('x'))), b, actions && h('footer', actions));
  layers().append(root);
  open_.push(me);
  box.focus();
  return { el: box, body: b, close, set: (...k) => fill(b, k) };
}
export const modal = o => layer('modal', o);
export const drawer = o => layer('drawer', o);
export function confirmBox({ title, text, ok = 'Continue', danger }) {
  return new Promise(res => {
    let r = false;
    const m = modal({ title, width: 480, body: typeof text === 'string' ? h('p', text) : text, onClose: () => res(r), actions: [btn('Cancel', () => m.close()), btn(ok, () => { r = true; m.close() }, { cls: danger ? 'danger' : 'pri' })] });
  });
}
export function promptBox({ title, label, value = '', ok = 'Continue', help, check }) {
  return new Promise(res => {
    let r = null;
    const f = field({ key: 'prompt', label, type: 'text', default: '', help, required: true, check }, value);
    const done = () => { if (f.valid()) { r = f.value(); m.close() } };
    const m = modal({ title, width: 480, body: h('form', { onsubmit: e => { e.preventDefault(); done() } }, f.el), onClose: () => res(r), actions: [btn('Cancel', () => m.close()), btn(ok, done, { cls: 'pri' })] });
    const i = f.el.querySelector('input'); i.focus(); i.select();
  });
}
/* one tooltip at a time: {node, el, of: element it describes, timer} */
let shown = null;
export function hideTip() {
  if (!shown) return;
  clearInterval(shown.timer);
  shown.node.remove();
  if (shown.of && shown.of.getAttribute('aria-describedby') === 'tip') shown.of.removeAttribute('aria-describedby');
  shown = null;
}
/** Tooltip of an element on hover and keyboard focus; text may be a function.  focus: another element whose focus shows it;
    below: it stands below the element.  It goes with its element, and with Escape. */
export function tip(el, text, { focus = el, below } = {}) {
  const show = e => {
    const s = typeof text === 'function' ? text() : text;
    hideTip();
    if (!s || !el.isConnected) return;
    const node = h('div.tip', { role: 'tooltip', id: 'tip' }, s), of = e.type === 'focusin' ? e.target : focus === el ? el : null;
    layers().append(node);
    const r = el.getBoundingClientRect(), w = node.offsetWidth, hh = node.offsetHeight, up = r.top > hh + 12 && (!below || r.bottom + hh + 12 > innerHeight);
    node.style.left = Math.max(6, Math.min(innerWidth - w - 6, below ? r.left : r.left + r.width / 2 - w / 2)) + 'px';
    node.style.top = (up ? r.top - hh - 7 : r.bottom + 7) + 'px';
    const says = of && (of.hasAttribute('aria-describedby') || String(of.getAttribute('aria-label')).includes(s));
    if (of && !says) of.setAttribute('aria-describedby', 'tip');
    shown = { node, el, of, timer: setInterval(() => { if (!el.isConnected) hideTip() }, 300) };
  };
  const hide = () => { if (shown && shown.el === el) hideTip() };
  el.addEventListener('pointerenter', show); el.addEventListener('pointerleave', hide); focus.addEventListener('focusin', show); focus.addEventListener('focusout', hide);
  return el;
}
/* the pointer moves on while a page scrolls below it: a tip never stays behind (a log that scrolls elsewhere leaves it alone) */
addEventListener('wheel', hideTip, { capture: true, passive: true });
addEventListener('scroll', e => { if (shown && e.target.contains && e.target.contains(shown.el)) hideTip() }, true);
export const help = text => tip(h('button.q', { type: 'button', 'aria-label': 'help: ' + text }, '?'), text);
export function menu(anchor, items) {
  const r = anchor.getBoundingClientRect(), m = h('div.menu', { role: 'menu' }, items.filter(Boolean).map(i => h('button', { type: 'button', role: 'menuitem', onclick: () => { close(); anchor.focus(); guard(i.run)() } }, i.label)));
  const close = () => { m.remove(); document.removeEventListener('pointerdown', out, true); document.removeEventListener('keydown', esc, true) };
  const out = e => { if (!m.contains(e.target)) close() }, esc = e => { if (e.key === 'Escape') { close(); anchor.focus() } };
  m.addEventListener('keydown', e => {
    const b = [...m.children], i = b.indexOf(document.activeElement), to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: -1 }[e.key];
    if (to !== undefined) { e.preventDefault(); b[(to + b.length) % b.length].focus() }
    if (e.key === 'Tab') { close(); anchor.focus() }
  });
  layers().append(m);
  m.style.left = Math.min(innerWidth - m.offsetWidth - 8, r.left) + 'px';
  m.style.top = Math.min(innerHeight - m.offsetHeight - 8, r.bottom + 4) + 'px';
  document.addEventListener('pointerdown', out, true); document.addEventListener('keydown', esc, true);
  m.querySelector('button').focus();
}
/** Two panes with a draggable bar; keyboard: arrow keys on the bar. */
export function splitter(left, right, { share = .5, min = 300, store } = {}) {
  try { if (store) share = +localStorage.getItem('mwdash.split.' + store) || share } catch (e) { /* no storage */ }
  const bar = h('div.bar', { role: 'separator', tabindex: 0, 'aria-orientation': 'vertical', 'aria-label': 'width of the left side' }), el = h('div.split', left, bar, right);
  const set = s => { const w = el.clientWidth || 1200; share = Math.min(1 - min / w, Math.max(min / w, s)); el.style.gridTemplateColumns = `minmax(0, ${share}fr) 12px minmax(0, ${1 - share}fr)`; try { if (store) localStorage.setItem('mwdash.split.' + store, share) } catch (e) { /* no storage */ } };
  bar.addEventListener('pointerdown', e => { bar.setPointerCapture(e.pointerId); const mv = x => set((x.clientX - el.getBoundingClientRect().left) / el.clientWidth); bar.addEventListener('pointermove', mv); bar.addEventListener('pointerup', () => bar.removeEventListener('pointermove', mv), { once: true }) });
  bar.addEventListener('keydown', e => { const d = { ArrowLeft: -.03, ArrowRight: .03 }[e.key]; if (d) set(share + d) });
  el.style.gridTemplateColumns = `minmax(0, ${share}fr) 12px minmax(0, ${1 - share}fr)`;
  return el;
}

/* ---------------------------------------------------------------- file links and the viewer */
/** A file the user can open and download: fileLink({root:'exp:e2e', path:'cases.csv'}) */
export function fileLink({ root, path, label, size, entry }) {
  return h('span.file', icon('file', 14), h('button.name.mono', { type: 'button', title: 'show ' + path, onclick: () => viewer(root, path, entry) }, label || path.split('/').pop()),
    size !== undefined && size !== null && h('span.dim.xs.nowrap', fmt.bytes(size)),
    h('a.btn.ghost.sm.icon', { href: apiUrl('raw', { root, path, entry, dl: 1 }), download: '', title: 'download', 'aria-label': 'download ' + path }, icon('down', 13)));
}
export function codeView(text, { from = 1, height, cls, mark } = {}) {
  return h('div.code', { style: height ? { maxHeight: height } : null, tabindex: 0 }, String(text).replace(/\n$/, '').split('\n').map((l, i) => h('div.ln', { class: cls ? cls(l, i) : mark && l.includes(mark) ? 'hit' : null }, h('i', from + i), h('span', l))));
}
export function jsonTree(v, open = 2) {
  const leaf = x => x === null ? h('span.z', 'null') : typeof x === 'string' ? h('span.s', JSON.stringify(x)) : typeof x === 'number' ? h('span.d', String(x)) : h('span.b', String(x));
  const node = (k, x, d) => {
    const key = k === null ? null : h('span.k', k + ': ');
    if (x === null || typeof x !== 'object') return h('div.leaf', key, leaf(x));
    const ar = Array.isArray(x), n = ar ? x.length : Object.keys(x).length, body = h('div');
    if (!n) return h('div.leaf', key, h('span.z', ar ? '[ ]' : '{ }'));
    if (ar && n <= 12 && x.every(y => y === null || typeof y !== 'object')) return h('div.leaf', key, '[ ', x.map((y, i) => [i ? ', ' : '', leaf(y)]), ' ]');
    let done = false;
    const build = () => { if (done) return; done = true; const e = ar ? x.map((y, i) => [i, y]) : Object.entries(x); let at = 0; const more = () => { for (const [a, b] of e.slice(at, at += 200)) body.append(node(a, b, d + 1)); if (at < e.length) { const b = btn(`show ${Math.min(200, e.length - at)} more of ${e.length - at}`, () => { b.remove(); more() }, { cls: 'sm' }); body.append(b) } }; more() };
    const det = h('details', { ontoggle: build }, h('summary', key, h('span.z', ar ? `[${n}]` : `{${n}}`)), body);
    if (d < open) { det.open = true; build() }
    return det;
  };
  return h('div.json', node(null, v, 0));
}
/** Opens any file of the dashboard (experiment, shipped code, algorithm version) in a drawer. */
export function viewer(root, path, entry) {
  const d = drawer({ title: (entry ? entry.split('/').pop() + ' in ' : '') + path.split('/').pop(), width: 980, body: spinner('reading the file'), actions: [h('span.dim.small.mono.ell', { style: { marginRight: 'auto' } }, root.replace(/^exp:/, '') + ' / ' + path), linkBtn('Download', apiUrl('raw', { root, path, entry, dl: 1 }), { icon: 'down', download: '' })] });
  const PAGE = 200;
  const show = guard(async (offset = 0) => {
    let r;
    try { r = await api.get('view', { root, path, entry, offset, limit: PAGE }) } catch (e) { return d.set(note('fail', e.message)) }
    const pager = total => total !== null && total !== undefined && total <= PAGE ? h('span.dim.small', plural(total, r.kind === 'text' ? 'line' : 'row')) : h('div.row', btn('Previous', () => show(Math.max(0, offset - PAGE)), { cls: 'sm', disabled: !offset, icon: 'back' }), h('span.small.num', `${fmt.int(offset + 1)} to ${fmt.int(offset + (r.rows || r.lines || []).length)}${total ? ' of ' + fmt.int(total) : ''}`), btn('Next', () => show(offset + PAGE), { cls: 'sm', disabled: r.more === false || (total ? offset + PAGE >= total : false), icon: 'next', end: true }));
    const size = h('span.dim.small', fmt.bytes(r.size));
    if (r.kind === 'json') return d.set(h('div.stack', size, jsonTree(r.data)));
    if (r.kind === 'csv') return d.set(h('div.stack', h('div.row', pager(r.total), size), table({ columns: r.columns.map((c, i) => ({ key: i, label: c, num: r.rows.length > 0 && r.rows.every(x => x[i] === '' || x[i] === null || !Number.isNaN(Number(x[i]))), sort: v => v === '' || v === null || Number.isNaN(Number(v)) ? v : Number(v) })), rows: r.rows, key: x => x, height: '70vh', caption: path })));
    if (r.kind === 'jsonl') return d.set(h('div.stack', h('div.row', pager(r.total), size), h('div.jl', r.rows.map((x, i) => fold(h('span.mono.small.ell', `${offset + i + 1}  ` + JSON.stringify(x).slice(0, 250)), jsonTree(x, 1))))));
    if (r.kind === 'text') return d.set(h('div.stack', h('div.row', pager(r.total), size), codeView(r.lines.join('\n'), { from: offset + 1 })));
    if (r.kind === 'image') return d.set(h('img', { src: apiUrl('raw', { root, path, entry }), alt: path, style: { maxWidth: '100%' } }));
    if (r.kind === 'archive') return d.set(h('div.stack', h('span.dim.small', `${r.entries.length} files in the archive, ${fmt.bytes(r.size)}`), table({ columns: [{ key: 'name', label: 'File', render: (v, x) => fileLink({ root, path, entry: x.name, label: x.name }) }, { key: 'size', label: 'Size', num: true, fmt: fmt.bytes }], rows: r.entries, key: x => x.name, caption: 'archive' })));
    d.set(emptyState({ icon: 'file', title: 'This file type is not shown here', text: `${path.split('/').pop()}, ${fmt.bytes(r.size)}. Download it to open it with its own program.` }));
  });
  show();
  return d;
}
