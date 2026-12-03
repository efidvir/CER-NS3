/* Magneton (DESIGN.md 9.5): versions of the algorithm, and the way from a change to its use in one bar of steps:
   copy, change, review, test, run, compare, use.
   Address: #/algorithms?v=<version>&view=<method|change|review|test|run|compare>&file=<path>&exp=<experiment>&a=<run>&b=<run>
   Parts: line comparison, code colours, code editor, the views of the steps, the page. */
import { api, exp, link, parseHash, setQuery, fmt, mem, stream, apiUrl, caseLabel, DASH } from '../core.js';
import { h, add, fill, icon, panel, pill, btn, linkBtn, table, seg, field, fold, note, kv, spinner, emptyState, modal, confirmBox, promptBox, menu, toast, guard, tip, progress } from '../ui.js';
import { logConsole } from '../parts/console.js';

const BUILTIN = 'builtin', RUNNER = 'runner';
const NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,50}$/;
const base = p => p.split('/').pop(), folder = p => p.split('/').slice(0, -1).join('/');
const plural = (n, one, many = one + 's') => `${fmt.int(n)} ${n === 1 ? one : many}`;
const title = v => v === BUILTIN ? 'Built-in' : v;
/** the input of Magneton, and the two symptom models (the list of alarm types that Magneton knows) */
const PROTO = { window: ['Window', 'every alarm of the analysis window, without knowing when the fault began'], window_orig: ['Window + codes', 'the window with the alarm codes of the original simulator'],
  onset: ['Onset', 'the alarms of the 15 minutes after the start of the fault. It uses the known start of the fault, which nobody has in the field. It is usually easier, and worse for faults that act later than 15 minutes or whose alarms reach the management system later'],
  onset_orig: ['Onset + codes', 'the onset with the alarm codes of the original simulator'] };
const ARM = { magneton: ['standard', "the project's alarm types, 72 of them (the published model knows packet loss only)"], magneton_insight: ['with Insight types', 'the same method, with the alarm types that only Insight reports added'] };

/** Texts that are not saved yet, "<version>:<path>" -> {text, md5}.  They outlive the page, and a reload of this browser tab. */
const DRAFTS = new Map();
try { for (const [k, v] of JSON.parse(sessionStorage.getItem('mwdash.drafts') || '[]')) DRAFTS.set(k, v) } catch (e) { /* no storage */ }
const keepDrafts = () => { try { sessionStorage.setItem('mwdash.drafts', JSON.stringify([...DRAFTS].filter(([, v]) => v.text.length < 400000))) } catch (e) { /* storage full or blocked: they stay in memory */ } };
/** Asks before the browser tab closes, whatever page of the dashboard is open. */
addEventListener('beforeunload', e => { if (DRAFTS.size) { keepDrafts(); e.preventDefault(); e.returnValue = '' } });
const draftsOf = v => [...DRAFTS.keys()].filter(k => k.startsWith(v + ':')).map(k => k.slice(v.length + 1));

/** Hands a text to the browser as a file. */
function download(name, text) {
  const a = h('a', { href: URL.createObjectURL(new Blob([text], { type: 'text/plain' })), download: name });
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

/* ---------------------------------------------------------------- line comparison */
/** Edit script from line list a to b: [[' ' | '-' | '+', index in a, index in b], ...] (Myers); null when more than `limit` lines differ. */
function lineDiff(a, b, limit = 1500) {
  let p = 0, q = 0;
  while (p < a.length && p < b.length && a[p] === b[p]) p++;
  while (q < a.length - p && q < b.length - p && a[a.length - 1 - q] === b[b.length - 1 - q]) q++;
  const n = a.length - p - q, m = b.length - p - q, max = Math.min(n + m, limit), O = max + 1, V = new Int32Array(2 * max + 3), steps = [], mid = [];
  const down = (W, o, k, d) => k === -d || (k !== d && W[o + k - 1] < W[o + k + 1]);
  let done = false;
  for (let d = 0; d <= max && !done; d++) {
    steps.push(V.slice(O - d - 1, O + d + 2));
    for (let k = -d; k <= d && !done; k += 2) {
      let x = down(V, O, k, d) ? V[O + k + 1] : V[O + k - 1] + 1, y = x - k;
      while (x < n && y < m && a[p + x] === b[p + y]) { x++; y++ }
      V[O + k] = x;
      done = x >= n && y >= m;
    }
  }
  if (!done) return null;
  for (let x = n, y = m, d = steps.length - 1; d >= 0; d--) {
    const W = steps[d], o = d + 1, k = x - y, pk = down(W, o, k, d) ? k + 1 : k - 1, px = W[o + pk], py = px - pk;
    while (x > px && y > py && x > 0 && y > 0) mid.push([' ', p + --x, p + --y]);
    if (d > 0) mid.push(x === px ? ['+', p + x, p + --y] : ['-', p + --x, p + y]);
  }
  const out = [];
  for (let i = 0; i < p; i++) out.push([' ', i, i]);
  out.push(...mid.reverse());
  for (let i = q; i > 0; i--) out.push([' ', a.length - i, b.length - i]);
  return out;
}
/** Marks for the editor: line of b -> 'add' | 'mod' | 'del' (lines were removed above it). */
function lineMarks(a, b) {
  let p = 0, q = 0;
  while (p < a.length && p < b.length && a[p] === b[p]) p++;
  while (q < a.length - p && q < b.length - p && a[a.length - 1 - q] === b[b.length - 1 - q]) q++;
  const ops = (lineDiff(a.slice(p, a.length - q), b.slice(p, b.length - q)) || []).map(([k, x, y]) => [k, x + p, y + p]), out = new Map();
  for (let i = 0; i < ops.length;) {
    if (ops[i][0] === ' ') { i++; continue }
    let del = 0; const plus = [], at = ops[i][2];
    for (; i < ops.length && ops[i][0] !== ' '; i++) ops[i][0] === '-' ? del++ : plus.push(ops[i][2]);
    for (const l of plus) out.set(l, del ? 'mod' : 'add');
    if (!plus.length) out.set(Math.min(at, b.length - 1), 'del');
  }
  return out;
}
/** Rows for diffView from an edit script with 3 lines around each change: {k: ' ' | '-' | '+' | '@', a, b, text}. */
function diffRows(a, b) {
  const ops = lineDiff(a, b), rows = [];
  if (!ops) return [{ k: '@', text: 'The texts differ too much for a line by line comparison.' }];
  const near = new Uint8Array(ops.length);
  ops.forEach((o, i) => { if (o[0] !== ' ') near.fill(1, Math.max(0, i - 3), i + 4) });
  ops.forEach((o, i) => {
    if (!near[i]) return;
    if (i && !near[i - 1]) rows.push({ k: '@', text: `line ${o[2] + 1}` });
    rows.push({ k: o[0], a: o[0] === '+' ? null : o[1] + 1, b: o[0] === '-' ? null : o[2] + 1, text: o[0] === '-' ? a[o[1]] : b[o[2]] });
  });
  return rows;
}
/** The same rows from a unified diff of the server. */
function unifiedRows(text) {
  const rows = []; let a = 0, b = 0;
  for (const l of text.split('\n')) {
    const m = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)/.exec(l);
    if (m) { a = +m[1]; b = +m[2]; rows.push({ k: '@', text: `line ${b}${m[3] ? ' ' + m[3].trim() : ''}` }) }
    else if (l.startsWith('@@')) rows.push({ k: '@', text: l.replace(/@@/g, '').trim() });
    else if (!rows.length || l.startsWith('\\')) continue;        /* the two file name lines, "no newline" notes */
    else if (l[0] === '-') rows.push({ k: '-', a: a++, b: null, text: l.slice(1) });
    else if (l[0] === '+') rows.push({ k: '+', a: null, b: b++, text: l.slice(1) });
    else rows.push({ k: ' ', a: a++, b: b++, text: l.slice(1) });
  }
  return rows;
}
/** Rows as text with two line number columns; the part of a changed line that differs is marked.  onLine(line of b) makes the numbers buttons. */
function diffView(rows, onLine) {
  const twin = new Map(), out = [];
  for (let i = 0; i < rows.length;) {
    let j = i, k;
    while (j < rows.length && rows[j].k === '-') j++;
    for (k = j; k < rows.length && rows[k].k === '+'; k++);
    if (j > i && j - i === k - j) for (let x = 0; x < j - i; x++) { twin.set(i + x, rows[j + x].text); twin.set(j + x, rows[i + x].text) }
    i = Math.max(k, i + 1);
  }
  const body = (t, o) => {
    if (o === undefined) return t;
    let s = 0, e = 0;
    while (s < t.length && s < o.length && t[s] === o[s]) s++;
    while (e < t.length - s && e < o.length - s && t[t.length - 1 - e] === o[o.length - 1 - e]) e++;
    return s + e < t.length && s + e > t.length * .3 ? [t.slice(0, s), h('b', t.slice(s, t.length - e)), t.slice(t.length - e)] : t;
  };
  rows.slice(0, 4000).forEach((r, i) => out.push(r.k === '@' ? h('div.ln.hunk', h('i'), h('i'), h('i'), h('span', r.text))
    : h('div.ln', { class: { '+': 'add', '-': 'del' }[r.k] }, h('i', r.a ?? ''), r.b && onLine ? h('button', { type: 'button', title: 'open this line in the editor', onclick: () => onLine(r.b) }, r.b) : h('i', r.b ?? ''), h('i', r.k), h('span', body(r.text, twin.get(i))))));
  if (rows.length > 4000) out.push(h('div.ln.hunk', h('i'), h('i'), h('i'), h('span', `${fmt.int(rows.length - 4000)} more lines are not shown here.`)));
  return h('div.code.dv', { tabindex: 0, role: 'region', 'aria-label': 'changed lines' }, out);
}

const STATE = { added: 'new file', changed: 'changed', deleted: 'removed' };
/** What happened to a file between two versions: new or removed, and the number of lines (a very long file comes without one). */
const fileChange = f => [f.state !== 'changed' && pill('info', STATE[f.state] || f.state), f.added || f.removed ? h('span.small.num', h('span.plus', `+${fmt.int(f.added)}`), ' ', h('span.minus', `−${fmt.int(f.removed)}`)) : h('span.small.dim', 'lines not counted')];

/* ---------------------------------------------------------------- code colours */
const WORDS = new Set('False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield'.split(' '));
const PY = /(#.*)|([rbfuRBFU]{0,2}("""|'''))|([rbfuRBFU]{0,2}(?:"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?))|(\d[\w.]*)|([A-Za-z_]\w*)|(\s+|[^\sA-Za-z_\d#"']+)/y;
const JSN = /("(?:\\.|[^"\\])*"?)(\s*:)?|(-?\d[\d.eE+-]*)|([A-Za-z]+)|(\s+|[^\s"A-Za-z\d-]+|-)/y;
/** [[class, text], ...] of one Python line and the triple quote that is open after it. */
function pyTokens(s, open) {
  const out = []; let def = false;
  PY.lastIndex = 0;
  if (open) {
    const e = s.indexOf(open);
    if (e < 0) return [[['s', s]], open];
    out.push(['s', s.slice(0, e + 3)]); PY.lastIndex = e + 3;
  }
  while (PY.lastIndex < s.length) {
    const at = PY.lastIndex, m = PY.exec(s);
    if (!m) { out.push(['', s.slice(at)]); break }
    if (m[2]) {
      const e = s.indexOf(m[3], PY.lastIndex);
      if (e < 0) { out.push(['s', s.slice(at)]); return [out, m[3]] }
      out.push(['s', s.slice(at, e + 3)]); PY.lastIndex = e + 3;
    } else if (m[6]) { out.push([WORDS.has(m[6]) ? 'k' : def ? 'f' : '', m[0]]); def = m[6] === 'def' || m[6] === 'class' }
    else out.push([m[1] ? 'c' : m[4] ? 's' : m[5] ? 'n' : '', m[0]]);
  }
  return [out, ''];
}
function jsonTokens(s) {
  const out = [];
  for (JSN.lastIndex = 0; JSN.lastIndex < s.length;) {
    const at = JSN.lastIndex, m = JSN.exec(s);
    if (!m) { out.push(['', s.slice(at)]); break }
    if (m[1]) { out.push([m[2] ? 'f' : 's', m[1]]); if (m[2]) out.push(['', m[2]]) } else out.push([m[3] ? 'n' : m[4] ? 'k' : '', m[0]]);
  }
  return out;
}

/* ---------------------------------------------------------------- code editor */
const LH = 19, PAD = 8;       /* line height and top padding in px, as in css/page-algorithms.css */
/** A textarea per open file, with its own undo list.  Line numbers, colours, marks of changed lines, matches of the search and errors are
    drawn for the visible lines only.  doc() makes a file, show(doc) puts it on screen. */
function codeEditor({ onEdit, onSave, onLocked }) {
  let d = null, from = -1, q = '', exact = false, hits = [], hit = -1, free = false, later = 0, cw = 7, quiet = false, win = { y: 0, x: 0, H: 500, W: 800 };
  const under = h('div.ed-l'), over = h('div.ed-l.top', { 'aria-hidden': 'true' }), nums = h('div.ed-l'), gutter = h('div.ed-g', { 'aria-hidden': 'true' }, nums), ruler = h('div.ed-r', { 'aria-hidden': 'true' }), slot = h('div');
  const box = h('div.ed-b', under, slot, over, gutter, ruler), pos = h('span.num'), hint = h('span.sp.dim.ell');
  const count = h('span.small.num.nowrap', { 'aria-live': 'polite' }), what = h('input', { type: 'search', placeholder: 'search in this file', 'aria-label': 'search in this file' }), by = h('input', { type: 'text', placeholder: 'replace with', 'aria-label': 'replace with' });
  const small = (text, fn, o = {}) => btn(text, fn, { ...o, cls: 'sm ' + (o.cls || '') });
  const caseB = small('Aa', () => { exact = !exact; caseB.classList.toggle('on', exact); caseB.setAttribute('aria-pressed', exact); search(); if (hits.length) showHit(hit) }, { title: 'match upper and lower case', label: 'match upper and lower case' });
  const repl = [by, small('Replace', () => replace(false)), small('Replace all', () => replace(true))];
  const bar = h('div.ed-find', { hidden: true, role: 'search' }, what, caseB, count, small('', () => showHit(hit - 1), { icon: 'back', cls: 'icon', label: 'previous match' }), small('', () => showHit(hit + 1), { icon: 'next', cls: 'icon', label: 'next match' }), repl, h('span.sp'), small('', () => closeFind(), { icon: 'x', cls: 'ghost icon', label: 'close the search' }));
  const el = h('div.ed', bar, box, h('div.ed-st.xs', pos, hint));

  const lineOf = o => { let a = 0, b = d.starts.length - 1; while (a < b) { const m = (a + b + 1) >> 1; d.starts[m] <= o ? a = m : b = m - 1 } return a };
  /** the triple quote that is open after line l, when `open` is open before it */
  const after = (l, open) => open || /"""|'''/.test(l) ? pyTokens(l, open)[1] : '';
  /* a change of the text area's style makes the browser lay out the whole text again, so it is set only when it differs */
  const dress = () => {
    const w = Math.max(3, String(d.lines.length).length) + 2 + 'ch';
    if (d.ta.classList.contains('plain') !== d.plain) d.ta.classList.toggle('plain', d.plain);
    if (box.style.getPropertyValue('--gw') !== w) box.style.setProperty('--gw', w);
  };
  /** lines, their offsets and, for Python, the triple quote that is open at the start of each line */
  const read = () => {
    d.text = d.ta.value; d.lines = d.text.split('\n');
    d.starts = new Array(d.lines.length); d.open = null;
    let o = 0, st = '', long = false;
    for (let i = 0; i < d.lines.length; i++) { d.starts[i] = o; o += d.lines[i].length + 1; long = long || d.lines[i].length > 3000 }
    if (d.kind === 'python' && !long) d.open = d.lines.map(l => { const was = st; st = after(l, st); return was });
    d.plain = long || d.kind === 'text';
    dress();
  };
  /** The same after a small change {at, del, ins}: only the changed lines are read again. */
  const patch = (text, s) => {
    const a = lineOf(s.at), b = lineOf(s.at + s.del.length), neu = (d.lines[a].slice(0, s.at - d.starts[a]) + s.ins + d.lines[b].slice(s.at + s.del.length - d.starts[b])).split('\n'), more = s.ins.length - s.del.length;
    if (neu.some(l => l.length > 3000)) return read();
    d.text = text;
    d.lines = d.lines.slice(0, a).concat(neu, d.lines.slice(b + 1));
    let o = d.starts[a];
    d.starts = d.starts.slice(0, a).concat(neu.map(l => { const x = o; o += l.length + 1; return x }), d.starts.slice(b + 1).map(x => x + more));
    if (d.open) {
      const rest = d.open.slice(b + 1), out = d.open.slice(0, a);
      let st = d.open[a], i = 0;
      for (const l of neu) { out.push(st); st = after(l, st) }
      for (; i < rest.length && rest[i] !== st; i++) { out.push(st); st = after(d.lines[a + neu.length + i], st) }
      d.open = out.concat(rest.slice(i));
    }
    dress();
  };
  const compare = () => { d.marks = d.base === null || d.base === undefined ? new Map() : lineMarks(d.base.split('\n'), d.lines); draw(true); drawRuler() };
  const problemAt = i => d.problems.find(p => p.line === i + 1);

  function draw(force) {
    if (!d) return;
    /* all reads come before the first write: a read after a write makes the browser lay out the whole text again */
    const { scrollTop: y, scrollLeft: x } = d.ta, n = d.lines.length, a = Math.max(0, Math.floor((y - PAD) / LH) - 12);
    win = { y, x, H: box.clientHeight, W: box.clientWidth - 40 - cw * 8 };
    under.style.transform = over.style.transform = `translate(${-x}px, ${-y}px)`;
    nums.style.transform = `translateY(${-y}px)`;
    if (!force && from >= 0 && Math.abs(a - from) < 6) return;
    from = a;
    const b = Math.min(n, a + Math.ceil(win.H / LH) + 26), cur = lineOf(d.ta.selectionStart), key = exact ? q : q.toLowerCase(), U = [], T = [], N = [];
    for (let i = a; i < b; i++) {
      const s = d.lines[i], top = { style: { top: PAD + i * LH + 'px' } }, bad = problemAt(i);
      if (i === cur || bad || i === d.flash) U.push(h('div.band', { ...top, class: bad ? 'bad' : i === d.flash ? 'flash' : '' }));
      if (key && s.length < 3000) {
        const low = exact ? s : s.toLowerCase(), m = h('div.mk', top);
        let at = 0;
        for (let j = low.indexOf(key); j >= 0; j = low.indexOf(key, j + key.length)) { add(m, s.slice(at, j), h('mark', { class: hits[hit] === d.starts[i] + j ? 'now' : null }, s.slice(j, j + key.length))); at = j + key.length }
        if (at) U.push(m);
      }
      if (!d.plain && s) T.push(h('div', top, (d.kind === 'json' ? jsonTokens(s) : pyTokens(s, d.open[i])[0]).map(([c, t]) => c ? h('span.tk-' + c, t) : t), bad && h('span.errm', bad.text)));
      else if (bad) T.push(h('div', top, h('span.ghost', s), h('span.errm', bad.text)));
      N.push(h('div', { ...top, class: [i === cur && 'cur', bad && 'bad', d.marks.has(i) && 'm-' + d.marks.get(i)].filter(Boolean).join(' ') || null }, i + 1));
    }
    under.replaceChildren(...U); over.replaceChildren(...T); nums.replaceChildren(...N);
  }
  /** the whole file as a strip on the right: changed lines, matches, errors */
  function drawRuler() {
    const n = d.lines.length, rows = [...d.marks].map(([l, k]) => [l, 'm-' + k]);
    for (const x of hits.slice(0, 400)) rows.push([lineOf(x), 'hit']);
    for (const p of d.problems) rows.push([p.line - 1, 'bad']);
    const seen = new Set();
    ruler.replaceChildren(...rows.filter(([l, c]) => { const k = c + Math.round(400 * l / n); return !seen.has(k) && seen.add(k) }).map(([l, c]) => h('i', { class: c, style: { top: (100 * l / n).toFixed(2) + '%' } })));
  }
  const cursor = drawn => {
    if (!d) return;
    const o = d.ta.selectionStart, l = lineOf(o), len = d.ta.selectionEnd - o;
    if (l !== d.at) { d.at = l; if (!drawn) draw(true) }
    pos.textContent = `Line ${fmt.int(l + 1)} of ${fmt.int(d.lines.length)}, column ${o - d.starts[l] + 1}${len ? `, ${fmt.int(len)} selected` : ''}`;
  };
  const tell = t => { hint.textContent = t || (d && d.readonly ? 'Read only. Ctrl+F searches, Ctrl+G goes to a line.' : 'Ctrl+S saves, Ctrl+F searches, Ctrl+G goes to a line, Ctrl+/ comments. Tab indents; Esc, then Tab leaves the editor.') };

  /* ---------- editing */
  /** What changed between two texts: {at, del, ins}.  Both ends are compared in blocks, so a long file costs little. */
  const change = (old, neu) => {
    const n = Math.min(old.length, neu.length), B = 4096, O = old.length, N = neu.length;
    let a = 0, b = 0;
    while (a + B <= n && old.slice(a, a + B) === neu.slice(a, a + B)) a += B;
    while (a < n && old[a] === neu[a]) a++;
    while (b + B <= n - a && old.slice(O - b - B, O - b) === neu.slice(N - b - B, N - b)) b += B;
    while (b < n - a && old[O - 1 - b] === neu[N - 1 - b]) b++;
    return { at: a, del: old.slice(a, O - b), ins: neu.slice(a, N - b) };
  };
  /** Adds a change to the undo list; typing and deleting within a second join the last step. */
  const remember = c => {
    const to = d.ta.selectionStart, s = { ...c, to, from: Math.max(0, to - c.ins.length + c.del.length), t: performance.now() }, p = d.undo[d.undo.length - 1], quick = p && s.t - p.t < 900;
    d.redo = [];
    if (quick && !s.del && s.at === p.at + p.ins.length && s.ins !== '\n') { p.ins += s.ins; p.t = s.t; p.to = s.to } else if (quick && !s.ins && !p.ins && s.at + s.del.length === p.at) { p.del = s.del + p.del; p.at = s.at; p.t = s.t; p.to = s.to } else d.undo.push(s);
    if (d.undo.length > 1000) d.undo.shift();
  };
  const step = back => {
    const s = (back ? d.undo : d.redo).pop();
    if (!s) return tell(back ? 'Nothing more to undo in this file.' : 'Nothing to redo.');
    const [x, y, o] = back ? [s.ins, s.del, s.from] : [s.del, s.ins, s.to];
    (back ? d.redo : d.undo).push(s); s.t = 0;
    quiet = true;
    try { d.ta.setSelectionRange(s.at, s.at + x.length); put(y) } finally { quiet = false }
    d.ta.setSelectionRange(o, o); cursor(); reveal(lineOf(o), o - d.starts[lineOf(o)]);
  };
  const edited = () => {
    const neu = d.ta.value, s = change(d.text, neu);
    if (!s.del && !s.ins) return;
    if (!quiet) remember(s);
    if (s.ins.length + s.del.length > 100000) read(); else patch(neu, s);
    /* an error moves with its line and goes when that line changes */
    d.problems = d.problems.filter(p => { for (let k = 0; k < 60; k++) for (const s of [k, -k]) if (d.lines[p.line - 1 + s] === p.src) { p.line += s; return true } return false });
    if (q) search(true);
    draw(true); cursor(true);
    clearTimeout(later); later = setTimeout(compare, 250);
    onEdit(d);
  };
  /** Replaces the selection.  insertText changes the browser's layout in place, which is four times faster in a long file than setRangeText;
      for a long new text it is the other way round. */
  const put = t => {
    const { ta } = d, at = ta.selectionStart;
    if (!t && at === ta.selectionEnd) return;
    ta.focus({ preventScroll: true });
    if (t.length > 20000 || !document.execCommand(t ? 'insertText' : 'delete', false, t)) { ta.setRangeText(t, at, ta.selectionEnd, 'end'); edited() }
  };
  const insert = t => { put(t); const o = d.ta.selectionStart, l = lineOf(o); reveal(l, o - d.starts[l]) };
  const block = fn => {
    const { selectionStart: s, selectionEnd: e } = d.ta, a = lineOf(s), b = lineOf(Math.max(s, e - (e > s && d.text[e - 1] === '\n' ? 1 : 0))), p = d.starts[a], old = d.lines.slice(a, b + 1), neu = old.map(fn).join('\n');
    if (neu === old.join('\n')) return;
    d.ta.setSelectionRange(p, p + old.join('\n').length); insert(neu);
    if (a === b && s === e) { const c = Math.max(p, s + neu.length - old[0].length); d.ta.setSelectionRange(c, c) } else d.ta.setSelectionRange(p, p + neu.length);
  };
  function key(e) {
    const mod = (e.ctrlKey || e.metaKey) && !e.altKey, k = e.key, { ta } = d;
    const stop = fn => { e.preventDefault(); fn() };
    if (mod && k.toLowerCase() === 's') return stop(onSave);
    if (mod && k.toLowerCase() === 'f') return stop(openFind);
    if (mod && k.toLowerCase() === 'g') return stop(askLine);
    if (k === 'F3') return stop(() => q ? showHit(hit + (e.shiftKey ? -1 : 1)) : openFind());
    if (k === 'Escape') { if (!bar.hidden) return closeFind(); free = true; return tell('Tab now moves on to the next control.') }
    if (d.readonly) { if (k.length === 1 && !mod && !e.altKey) onLocked(d); return }
    if (mod && (k.toLowerCase() === 'z' || k.toLowerCase() === 'y')) return stop(() => step(k.toLowerCase() === 'z' && !e.shiftKey));
    const unit = d.kind === 'json' ? 1 : 4;
    if (k === 'Tab' && !free) return stop(() => {
      const { selectionStart: s, selectionEnd: f } = ta, l = lineOf(s);
      if (e.shiftKey) block(x => x.replace(new RegExp(`^(\\t| {1,${unit}})`), '')); else if (lineOf(f) === l) insert(' '.repeat(unit - (s - d.starts[l]) % unit)); else block(x => x ? ' '.repeat(unit) + x : x);
    });
    if (k === 'Enter' && !mod && !e.shiftKey) {
      const s = ta.selectionStart, l = lineOf(s), left = d.lines[l].slice(0, s - d.starts[l]), ind = /^\s*/.exec(left)[0] + (d.kind === 'python' && /:\s*(#.*)?$/.test(left) && !d.open[l] ? '    ' : d.kind === 'json' && /[[{]\s*$/.test(left) ? ' ' : '');
      if (ind) stop(() => insert('\n' + ind));
    }
    if (mod && k === '/' && d.kind === 'python') return stop(() => {
      const a = lineOf(ta.selectionStart), b = lineOf(Math.max(ta.selectionStart, ta.selectionEnd - 1)), on = d.lines.slice(a, b + 1).filter(x => x.trim()).every(x => /^\s*#/.test(x));
      block(x => !x.trim() ? x : on ? x.replace(/^(\s*)# ?/, '$1') : x.replace(/^(\s*)/, '$1# '));
    });
    if (free && k !== 'Tab') { free = false; tell() }
  }

  /* ---------- position and search */
  const reveal = (l, col = 0, mid) => {
    const { ta } = d, y = PAD + l * LH, x = col * cw, { H, W } = win;
    if (mid || y < win.y + LH || y > win.y + H - 3 * LH) ta.scrollTop = Math.max(0, y - H * .38);
    if (x < win.x || x > win.x + W) ta.scrollLeft = Math.max(0, x - W / 2);
  };
  /** Puts the cursor on a line (from 1); the line lights up for a moment. */
  const goto = line => {
    if (!d) return;
    const l = Math.max(0, Math.min(d.lines.length - 1, line - 1)), ind = /^\s*/.exec(d.lines[l])[0].length;
    d.ta.setSelectionRange(d.starts[l] + ind, d.starts[l] + ind);
    reveal(l, 0, true);
    d.ta.focus({ preventScroll: true });
    d.flash = l; draw(true); cursor();
    const was = d; setTimeout(() => { was.flash = -1; if (was === d) draw(true) }, 1400);
  };
  const askLine = async () => { const n = await promptBox({ title: 'Go to a line', label: `Line, 1 to ${d.lines.length}`, value: String(lineOf(d.ta.selectionStart) + 1), ok: 'Go', check: x => /^\d+$/.test(x) && +x >= 1 && +x <= d.lines.length ? '' : `Enter a number from 1 to ${d.lines.length}.` }); if (n) goto(+n) };
  function search(keep) {
    hits = [];
    const t = exact ? d.text : d.text.toLowerCase(), k = exact ? q : q.toLowerCase();
    if (k) for (let i = t.indexOf(k); i >= 0 && hits.length < 20000; i = t.indexOf(k, i + k.length)) hits.push(i);
    const s = d.ta.selectionStart; hit = hits.findIndex(x => x >= s); if (hit < 0) hit = 0;
    count.textContent = !q ? '' : hits.length ? `${fmt.int(hit + 1)} of ${fmt.int(hits.length)}` : 'no match';
    count.classList.toggle('none', !!q && !hits.length);
    if (!keep) { draw(true); drawRuler() }
  }
  function showHit(i) {
    if (!hits.length) return;
    hit = (i + hits.length) % hits.length;
    const o = hits[hit], l = lineOf(o);
    d.ta.setSelectionRange(o, o + q.length); reveal(l, o - d.starts[l]);
    count.textContent = `${fmt.int(hit + 1)} of ${fmt.int(hits.length)}`;
    draw(true); cursor();
  }
  function openFind() {
    const s = d.text.slice(d.ta.selectionStart, d.ta.selectionEnd);
    bar.hidden = false; for (const r of repl) r.hidden = d.readonly;
    if (s && !s.includes('\n')) { what.value = s; q = s }
    what.focus(); what.select(); search();
  }
  function closeFind() { bar.hidden = true; q = ''; search(); d.ta.focus({ preventScroll: true }) }
  function replace(all) {
    if (!hits.length) return;
    const t = by.value;
    if (all) {
      const n = hits.length; let out = '', at = 0;
      for (const o of hits) { out += d.text.slice(at, o) + t; at = o + q.length }
      const y = d.ta.scrollTop;
      d.ta.setSelectionRange(0, d.text.length); insert(out + d.text.slice(at)); d.ta.scrollTop = y;
      search(); toast(`${plural(n, 'place')} replaced. Ctrl+Z takes it back.`, 'ok');
    } else { const o = hits[hit]; d.ta.setSelectionRange(o, o + q.length); insert(t); d.ta.setSelectionRange(o + t.length, o + t.length); search(); showHit(hit) }
    what.focus({ preventScroll: true });
  }
  what.addEventListener('input', () => { q = what.value; search(); if (hits.length) showHit(hit) });
  bar.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); closeFind() } else if (e.key === 'F3' || (e.key === 'Enter' && e.target === what)) { e.preventDefault(); showHit(hit + (e.shiftKey ? -1 : 1)) } else if (e.key === 'Enter' && e.target === by) { e.preventDefault(); replace(false) } });
  gutter.addEventListener('pointerdown', e => { e.preventDefault(); const l = Math.floor((e.clientY - box.getBoundingClientRect().top + d.ta.scrollTop - PAD) / LH); if (l >= 0 && l < d.lines.length) { d.ta.focus({ preventScroll: true }); d.ta.setSelectionRange(d.starts[l], d.starts[l] + d.lines[l].length + 1); cursor() } });
  const onSel = () => { if (d && document.activeElement === d.ta) cursor() };
  document.addEventListener('selectionchange', onSel);
  const ro = new ResizeObserver(() => draw(true));
  ro.observe(box);

  return {
    el, goto, openFind,
    /** f: answer of GET algorithms/{v}/file; text: a draft that replaces it */
    doc(f, text) {
      const ta = h('textarea.ed-t', { wrap: 'off', spellcheck: 'false', autocapitalize: 'off', autocomplete: 'off', 'aria-label': 'text of ' + f.path, readOnly: f.readonly || f.text === null });
      ta.value = text ?? f.text ?? f.base_text ?? '';
      ta.setSelectionRange(0, 0);
      const o = { undo: [], redo: [], path: f.path, kind: f.kind, about: f.about, readonly: ta.readOnly, saved: f.text ?? '', md5: f.md5, size: f.size, base: f.state === 'added' ? null : f.base_text ?? f.text, ta, problems: [], marks: new Map(), flash: -1, at: -1 };
      ta.addEventListener('input', edited); ta.addEventListener('keydown', key); ta.addEventListener('scroll', () => draw());
      return o;
    },
    show(x) {
      const place = () => { if (d.scroll) [d.ta.scrollTop, d.ta.scrollLeft] = d.scroll };
      if (d === x && d && slot.firstChild) { place(); return compare() }
      this.park();
      d = x; from = -1;
      if (!d) { slot.replaceChildren(); return }
      slot.replaceChildren(d.ta);
      const probe = h('span', { style: { position: 'absolute', visibility: 'hidden' } }, '0'.repeat(50)); box.append(probe); cw = probe.offsetWidth / 50 || 7; probe.remove();
      read();
      place();
      for (const r of repl) r.hidden = d.readonly;
      search(true); compare(); d.at = -1; cursor(); tell();
    },
    line: () => d ? lineOf(d.ta.selectionStart) + 1 : 0,
    /** remembers the place: a text area that leaves the page forgets it */
    park() { if (d && d.ta.isConnected) d.scroll = [d.ta.scrollTop, d.ta.scrollLeft] },
    problems(x, list) { x.problems = list.map(p => ({ ...p, src: x.ta.value.split('\n')[p.line - 1] })); if (x === d) { draw(true); drawRuler() } },
    destroy() { clearTimeout(later); ro.disconnect(); document.removeEventListener('selectionchange', onSel) },
  };
}

/* ---------------------------------------------------------------- texts of the method */
/** The five stages of the method, with the options that steer them and the places in the code: [file, text to look for, label]. */
const STAGES = [
  { t: 'Alarms become errors', x: 'An alarm of a known type becomes an error between 0 and 1. A measured value decides when the alarm has one, else its duration, as with most alarms of Insight: up to 60 s counts 0, from 15 minutes on 1, between them in proportion. Without both, severity and type decide. A site gets the mean error of its alarms; unknown types and alarms that only clear another one are left out.', o: [], at: [['magneton_runner/symptom_model.json', '"modelled_symptoms"', 'alarm types'], ['magneton_runner/symptom_model.py', 'def fuzzy_error', 'fuzzy_error'], ['unified_sim/translate/symptom_model_extra.json', '', 'extra types']] },
  { t: 'Service paths connect sites', x: 'Service paths list sites in order. The export of the management system has no service list and no leased lines. So the translator takes every part of the network that radio links hold together, starts at the management core or, in a part without it, at the site with the most links, builds the shortest path from there to every other site of the part, and adds the simulated VPNs. The error at a site can come from the site itself or from a site before it on the same path.', o: [], at: [['magneton_runner/adapters/magneton.py', 'def _activity_matrix', '_activity_matrix'], ['magneton_runner/adapters/magneton.py', 'def _error_vector', '_error_vector']] },
  { t: 'Conflicts need an explanation', x: 'A site with a large enough error is a conflict: one of the sites that can cause it must be the root cause.', o: ['conflict_gate', 'tau'], at: [['magneton_runner/adapters/magneton.py', 'def _conflicts', '_conflicts']] },
  { t: 'Diagnoses explain all conflicts', x: 'A diagnosis is a minimal set of sites: together they explain every conflict, and none of them can be left out. The search starts with single sites, so sets of one, two and three sites can stand side by side.', o: ['hitting_sets', 'max_cardinality', 'max_diagnoses', 'budget_s'], at: [['magneton_runner/hitting_sets.py', 'def enumerate_minimal', 'enumerate_minimal'], ['magneton_runner/adapters/magneton.py', 'def _diagnose', '_diagnose']] },
  { t: 'Likelihood gives the ranking', x: 'Each diagnosis gets a probability from its likelihood and the position of its sites on the paths. A site scores the sum over the diagnoses that name it.', o: ['interaction', 'step', 'max_ranked', 'log_domain'], at: [['magneton_runner/adapters/magneton.py', 'def _fuzzy_log_likelihood', '_fuzzy_log_likelihood'], ['magneton_runner/adapters/magneton.py', 'def _discount_factors', '_discount_factors'], ['magneton_runner/schema.py', 'def ranking_from_diagnoses', 'ranking_from_diagnoses']] },
];
const val = v => typeof v === 'number' ? fmt.num(v, 6) : raw(v);
const raw = v => v === true ? 'on' : v === false ? 'off' : v === null || v === undefined || v === '' ? DASH : String(v);
const same = (a, b) => String(a ?? '') === String(b ?? '');
const armName = a => (ARM[a] || [a])[0];

/* ---------------------------------------------------------------- page */
export default {
  id: 'algorithms', title: 'Magneton',
  async mount(el, { params, state }) {
    el.classList.add('pg-algorithms', 'fill');
    const head = h('div.al-head'), steps = h('nav.al-steps', { 'aria-label': 'from a change to its use' }), side = h('aside.al-side'), main = h('section.al-main');
    /* list: GET algorithms; files: GET algorithms/<v>/files; docs: open files; close: ends the view on screen; runs: GET exp/<name> of the chosen experiment */
    const S = { list: null, v: null, view: null, files: null, docs: new Map(), path: null, opt: [], exps: [], exp: null, detail: null, close: null, gone: false };
    el.append(head, steps, h('div.al-body', side, main));
    fill(head, spinner('reading the versions of Magneton'));
    const row = (...v) => S.list.versions.find(x => x.name === (v.length ? v[0] : S.v)), key = p => `${S.v}:${p}`, alg = (x, v = S.v) => `algorithms/${v}/${x}`;
    const locked = () => S.v === BUILTIN;

    /* ---------------------------------------------------------------- data */
    /** The form of a new run reads the versions and the default from the catalogue that the browser loaded at the start. */
    function tellForm() {
      if (!state.meta) return;
      state.meta.active_algorithm = S.list.active;
      for (const a of (state.meta.arguments || []).flatMap(g => g.args || [])) if (a.key === 'algorithm_version') { a.default = S.list.active; a.choices = S.list.versions.map(v => ({ value: v.name, label: title(v.name) })) }
    }
    const put = r => { const i = S.list.versions.findIndex(x => x.name === r.name); i < 0 ? S.list.versions.push(r) : S.list.versions[i] = r; frame() };
    async function load() { S.list = await api.get('algorithms', S.v ? { version: S.v } : {}); S.opt = S.list.options.map(words); tellForm() }
    /** an option of the version with the words of the catalogue */
    function words(o) {
      const c = ((state.meta || {}).arguments || []).flatMap(g => g.id === 'magneton' ? g.args : []).find(x => x.key === o.key);
      if (!c) return o;
      const known = new Map((c.choices || []).map(x => [x.value, x.label]));
      return { ...o, label: c.label || o.label, help: c.help || o.help, unit: c.unit || o.unit, choices: (o.choices || []).map(x => ({ value: x.value, label: known.get(x.value) || x.label })), default: o.default ?? c.default };
    }
    async function loadExps() {
      S.exps = (await api.get('experiments')).filter(e => e.done > 0);
      if (!S.exps.some(e => e.name === S.exp)) {
        if (S.exp && S.exps.length && params.exp === S.exp) toast(`${S.exp} has no finished case yet. ${S.exps[0].name} is shown.`, 'warn');
        S.exp = (S.exps[0] || {}).name || null;
      }
      S.detail = S.exp ? await api.get(exp(S.exp)) : null;
    }
    const runsOf = v => ((S.detail || {}).magneton_runs || []).filter(r => r.version === v);
    const byTime = list => [...list].sort((a, b) => String(a.finished || '').localeCompare(String(b.finished || '')));
    /** What a run is compared with: the last earlier run that found an answer at all, else the simulation stage. */
    const beforeOf = run => { const l = byTime(S.detail.magneton_runs || []), i = l.findIndex(r => r.run === run), x = l.slice(0, i < 0 ? l.length : i).reverse().find(r => Object.values(r.results || {}).some(y => y.answered)); return x ? x.run : RUNNER };

    /* ---------------------------------------------------------------- frame: version in use, steps, versions */
    /** Draws a part again and gives the keyboard focus back to the control at the same place. */
    const keep = (box, fn) => { const f = () => [...box.querySelectorAll('button,a[href],select,input')], i = f().indexOf(document.activeElement); fn(); const x = i >= 0 && f()[i]; if (x) x.focus({ preventScroll: true }) };
    function frame() {
      if (S.gone) return;
      keep(head, drawHead); keep(steps, drawSteps); keep(side, drawSide);
    }
    function drawHead() {
      const act = S.list.active, prev = mem.get('algo.prev', null), back = act !== BUILTIN && prev && prev !== act && prev !== BUILTIN && row(prev) ? prev : null;
      fill(head, icon('algo', 18), h('span.mut', 'New runs use'), pill('algo', title(act)), act === BUILTIN && state.meta.build.magneton === false && pill('warn', 'this image holds no Magneton'),
        act !== BUILTIN && btn('Go back to the built-in version', () => use(BUILTIN), { cls: 'sm', icon: 'back' }), back && btn(`Go back to ${back}`, () => use(back), { cls: 'sm', icon: 'back' }),
        h('span.sp'), how());
    }
    /** opens the explanation; where it is open already, it comes into view and lights up */
    const how = () => {
      const on = S.view === 'method', b = btn('How Magneton works', async () => {
        if (S.view !== 'method') return show('method');
        const p = main.querySelector('.al-flow');
        if (!p) return;
        p.scrollIntoView({ block: 'center', behavior: 'smooth' });
        p.classList.remove('lit'); void p.offsetWidth; p.classList.add('lit');
      }, { cls: 'sm' + (on ? ' on' : ''), icon: 'info' });
      b.setAttribute('aria-pressed', String(on));
      return b;
    };
    function drawSteps() {
      const r = row(), t = r.tests, mine = byTime(runsOf(r.name)), open = draftsOf(r.name).length, last = mine[mine.length - 1], cmp = S.cmp && S.cmp.b === (last || {}).run ? S.cmp : null;
      const list = [
        { id: 'copy', l: 'Copy', st: r.builtin ? 'now' : 'done', s: r.builtin ? 'make your own version' : `of ${title(r.base)}`, run: () => newVersion() },
        { id: 'change', l: 'Change', st: open ? 'warn' : r.changed ? 'done' : r.builtin ? '' : 'now', s: open ? `${plural(open, 'file')} not saved` : r.builtin ? 'read only' : r.changed ? `${plural(r.changed, 'file')} changed` : 'edit or upload', run: () => show('change') },
        { id: 'review', l: 'Review', st: r.changed ? 'done' : '', s: r.changed ? 'see the lines' : 'no change yet', run: () => show('review') },
        { id: 'test', l: 'Test', st: t.state === 'running' ? 'run' : t.stale || t.state === 'none' ? (r.changed ? 'now' : '') : t.state === 'passed' ? 'done' : 'fail', s: t.state === 'running' ? 'running' : t.state === 'none' ? 'not tested' : t.stale ? 'code changed since' : t.state, run: () => show('test') },
        { id: 'run', l: 'Run', st: !mine.length ? '' : (last.crashes || []).length ? 'warn' : 'done', s: !mine.length ? 'on finished cases' : (last.crashes || []).length ? 'last run had crashes' : `${plural(mine.length, 'run')} on ${S.exp}`, run: () => show('run') },
        { id: 'compare', l: 'Compare', st: cmp ? 'done' : '', s: !cmp ? 'with another answer' : cmp.n ? `${cmp.better} better, ${cmp.worse} worse` : 'no scored case', run: () => show('compare') },
        { id: 'use', l: 'Use', st: S.list.active === r.name ? 'done' : '', s: S.list.active === r.name ? 'in use for new runs' : 'for new runs', run: () => useBox() }];
      fill(steps, list.map((x, i) => h('button.st', { type: 'button', class: [x.st, S.view === x.id && 'on'].filter(Boolean).join(' '), 'aria-current': S.view === x.id ? 'step' : null, onclick: guard(x.run) },
        h('span.no', x.st === 'done' ? icon('check', 13) : x.st === 'fail' ? icon('x', 13) : x.st === 'run' ? h('span.spinner') : i + 1), h('span.tx', h('b', x.l), h('small.ell', { title: x.s }, x.s)))));
    }
    const testPill = r => r.tests.state === 'none' ? pill('waiting', 'not tested') : r.tests.state === 'running' ? pill('running', 'testing') : r.tests.stale ? pill('warn', 'changed since the test') : r.tests.state === 'passed' ? pill('done', 'test passed') : pill('failed', 'test failed');
    function drawSide() {
      const at = side.querySelector('.al-vers'), y = at ? at.scrollTop : 0;
      const p = panel({ title: 'Versions', sub: String(S.list.versions.length), actions: btn('New version', () => newVersion(), { cls: 'sm', icon: 'plus' }), bodyCls: 'flush al-vers', body: S.list.versions.map(r => {
        const pick = guard(() => choose(r.name));
        return h('div.al-ver', { class: r.name === S.v ? 'sel' : null, onclick: e => { if (!e.target.closest('button')) pick() } },
          h('div.row', h('button.al-nm.wrap-any', { type: 'button', 'aria-pressed': String(r.name === S.v), onclick: pick }, title(r.name)), h('span.sp'), S.list.active === r.name && pill('algo', 'in use'), btn('', e => actions(e.currentTarget, r), { cls: 'ghost sm icon', icon: 'more', label: 'actions for ' + title(r.name) })),
          h('div.dim.xs', r.builtin ? 'the code of this image, read only' : `copy of ${title(r.base)}, ${String(r.created || '').slice(0, 16)} UTC`),
          h('div.row.small', testPill(r), r.changed ? h('span.mut', `${plural(r.changed, 'file')} changed`) : !r.builtin && !draftsOf(r.name).length && h('span.dim', 'no change'), draftsOf(r.name).length ? h('span.warnt', 'not saved') : null),
          r.notes && !r.builtin && h('div.xs.mut.notes', { title: r.notes }, r.notes));
      }) });
      fill(side, p);
      p.bodyEl.scrollTop = y;
    }
    const actions = (a, r) => menu(a, [
      S.list.active !== r.name && { label: 'Use for new runs', run: () => use(r.name) }, { label: 'Make a copy', run: () => newVersion({ from: r.name }) },
      { label: 'Test', run: async () => { await choose(r.name); await show('test'); await startTest() } },
      !r.builtin && { label: 'Download the files (.tar.gz)', run: () => { location.href = apiUrl('export', { root: 'algo:' + r.name, path: 'code' }) } },
      !r.builtin && { label: 'Move to the trash', run: () => trash(r) }].filter(Boolean));

    async function choose(v, view) {
      if (v !== S.v) {
        if (S.close) { S.close(); S.close = null; fill(main, h('div.al-wait', spinner(`opening ${title(v)}`))) }
        if (ed) ed.show(null);
        S.v = v; S.files = null; S.docs.clear(); S.path = null;
        S.list = await api.get('algorithms', { version: v }); S.opt = S.list.options.map(words);
        setQuery({ v, file: null });
        view = view || (v === BUILTIN && S.view === 'change' ? 'method' : S.view || 'change');
        return show(view);
      }
      return view ? show(view) : frame();
    }
    /** Puts the view of a step on screen. */
    async function show(view, o = {}) {
      if (S.close) S.close();
      S.close = null; S.view = view;
      setQuery({ view });
      frame();
      fill(main, h('div.al-wait', spinner('loading')));
      const my = S.turn = {};
      let made;
      try { made = await VIEWS[view](o) } catch (e) {
        if (S.gone || my !== S.turn) return;
        console.error(e);
        made = { el: note('fail', h('p', String(e.message || e)), h('div.row', btn('Try again', () => show(view, o), { icon: 'refresh' }))) };
      }
      if (S.gone || my !== S.turn) { if (made && made.close) made.close(); return }
      fill(main, made.el);
      S.close = made.close || null;
      if (made.ready) made.ready();
    }

    /* ---------------------------------------------------------------- actions of the steps */
    function newVersion({ from = S.v, files = [] } = {}) {
      const names = S.list.versions.map(x => x.name), stem = from === BUILTIN ? 'magneton' : from.replace(/_\d+$/, '').slice(0, 44);
      let n = 1, send = files; while (names.includes(`${stem}_${n}`)) n++;
      const name = field({ key: 'name', label: 'Name', type: 'text', default: `${stem}_${n}`, required: true, help: 'Letters, digits, _ and -.', check: x => !NAME.test(x) ? 'Use letters, digits, _ and -, up to 51 characters.' : names.includes(x) || ['active', RUNNER].includes(x) ? 'This name is taken.' : '' }, `${stem}_${n}`);
      const src = h('select', { id: 'al_from' }, S.list.versions.map(x => h('option', { value: x.name }, title(x.name)))), line = S.view === 'change' && ed ? ed.line() : 0;
      src.value = from;
      const notes = h('textarea', { rows: 2, id: 'al_notes', placeholder: 'What will be different?' }), drop = dropZone(x => { send = x }, files);
      const go = guard(async () => {
        if (!name.valid()) return name.el.querySelector('input').focus();
        const v = name.value();
        const r = await api.post(alg('duplicate', src.value), { name: v, notes: notes.value.trim() });
        S.list.versions.push(r.version); tellForm(); m.close();
        const path = src.value === S.v ? S.path : null;
        await choose(v, 'change');
        toast(`${v} is ready. Change a file and save it.`, 'ok');
        if (send.length) await upload(send); else if (path) await openFile(path, line > 1 ? { line } : {});
      });
      const m = modal({ title: 'New version', width: 560, body: h('form.stack.lg', { onsubmit: e => { e.preventDefault(); go() } }, h('p.mut', 'A version is a complete copy of the algorithm. The version it comes from stays as it is.'), h('div.form', name.el, h('div.field', h('label.lab', { for: 'al_from' }, 'Copy of'), src)),
        h('div.field', h('label.lab', { for: 'al_notes' }, 'Notes'), notes), fold('Put changed files into it at once', drop, files.length > 0)), actions: [btn('Cancel', () => m.close()), btn('Make the copy', go, { cls: 'pri', icon: 'copy' })] });
      const i = name.el.querySelector('input'); i.focus(); i.select();
    }
    /** File choice by click or drop; set(files) is called with the list. */
    function dropZone(set, start = []) {
      const list = h('div.small'), inp = h('input', { type: 'file', multiple: true, accept: '.py,.json,.md,.zip,.gz,.tgz', 'aria-label': 'files to upload', onchange: () => take([...inp.files]) });
      const z = h('label.al-drop', icon('upload', 22), h('span', 'Drop files here or choose them'), h('span.dim.xs', '.py, .json or .md replaces the file with the same name. A .zip or .tar.gz can hold the whole code tree, as the download of a version does.'), inp, list);
      const take = f => { fill(list, f.map(x => h('div', `${x.name}, ${fmt.bytes(x.size)}`))); set(f) };
      for (const ev of ['dragover', 'dragleave', 'drop']) z.addEventListener(ev, e => { e.preventDefault(); e.stopPropagation(); z.classList.toggle('over', ev === 'dragover'); if (ev === 'drop') take([...e.dataTransfer.files]) });
      if (start.length) take(start);
      return h('div.pg-algorithms', z);      /* a window stands outside the page element */
    }
    function uploadBox(files = []) {
      if (locked()) return newVersion({ files });
      let send = files;
      const m = modal({ title: `Upload into ${S.v}`, width: 560, body: h('div.stack', dropZone(f => { send = f }, files), h('p.mut.small', 'Every file is checked before it is written. When one file has an error, nothing is written. A text that is replaced stays in the folder old/ of the version.')), actions: [btn('Cancel', () => m.close()), btn('Upload', async () => { if (!send.length) throw Error('Choose a file first.'); if (await mayReplace(send)) { await upload(send); m.close() } }, { cls: 'pri', icon: 'upload' })] });
    }
    /** Asks before an upload replaces files that the user changed or has not saved; an archive can hold any of them. */
    async function mayReplace(files) {
      const mine = (await getFiles()).filter(f => f.state === 'changed' || f.state === 'added' || DRAFTS.has(key(f.path))), any = files.some(f => /\.(zip|gz|tgz)$/i.test(f.name));
      const hit = mine.filter(f => any || files.some(x => x.name === base(f.path)));
      if (!hit.length) return true;
      return confirmBox({ title: 'Replace your changes?', danger: true, ok: 'Upload and replace', text: h('div.stack',
        h('p', any ? `The archive replaces every file that it holds. ${hit.length === 1 ? 'This file has' : 'These files have'} changes of yours:` : `The upload replaces ${hit.length === 1 ? 'this file, which has' : 'these files, which have'} changes of yours:`),
        h('ul', hit.slice(0, 12).map(f => h('li', h('span.mono.wrap-any', f.path), h('span.dim', DRAFTS.has(key(f.path)) ? ' text that is not saved: it is lost' : ' saved changes: the text moves to the folder old/')))), hit.length > 12 ? h('p.dim', `and ${hit.length - 12} more`) : null) });
    }
    const b64 = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(Error(`${f.name} cannot be read.`)); r.readAsDataURL(f) });
    async function upload(files) {
      const got = { added: [], changed: [], same: 0, ignored: [] };
      for (const f of files) {
        const body = { name: f.name, data_base64: await b64(f) };
        let r;
        try { r = await api.post(alg('upload'), body) } catch (e) {
          if (!/has no file|several files/.test(e.message)) throw e;
          const path = await promptBox({ title: `Where does ${f.name} go?`, label: 'Path in the code tree', value: `magneton_runner/adapters/${f.name}`, ok: 'Upload', help: e.message });
          if (!path) continue;
          r = await api.post(alg('upload'), { ...body, path });
        }
        for (const k of ['added', 'changed', 'ignored']) got[k].push(...(r[k] || []));
        got.same += r.same || 0;
        for (const p of [...r.added, ...r.changed]) { DRAFTS.delete(key(p)); S.docs.delete(p) }
        if (r.kept) got.kept = r.kept;
        put(r.version);
      }
      keepDrafts(); S.files = null;
      const n = got.added.length + got.changed.length;
      toast(`${n ? `${plural(n, 'file')} written` : 'Nothing changed'}${got.same ? `, ${got.same} the same as before` : ''}${got.ignored.length ? `, ${got.ignored.length} left out (${got.ignored.slice(0, 3).map(x => `${x.path}: ${x.why}`).join('; ')})` : ''}.${got.kept ? ` The replaced text is kept in ${S.v}/${got.kept}.` : ''}`, n ? 'ok' : 'warn', 12000);
      await show(n ? 'review' : 'change');
    }
    /** Saves every file with unsaved text; false when one has an error or the user says no. */
    async function saveAll(why) {
      const open = draftsOf(S.v);
      if (!open.length) return true;
      if (why && !await confirmBox({ title: 'Save first?', text: `${open.length === 1 ? base(open[0]) + ' has' : open.length + ' files have'} text that is not saved. ${why}`, ok: 'Save and continue' })) return false;
      for (const p of open) { await getDoc(p); if (!await save(p)) return false }
      return true;
    }
    async function use(v) {
      const r = row(v), ok = v === BUILTIN || (r.tests.state === 'passed' && !r.tests.stale);
      if (v === S.v && !await saveAll('New runs use the saved files.')) return;
      if (!ok) {
        const go = await new Promise(res => {
          let a = null;
          const m = modal({ title: `Use ${v} for new runs?`, width: 520, onClose: () => res(a), body: h('div.stack', note('warn', r.tests.state === 'failed' && !r.tests.stale ? 'The last test of this version failed.' : 'This code has not passed a test yet.'), h('p', 'The test takes a few seconds and runs the version on one finished case.')), actions: [btn('Cancel', () => m.close()), btn('Use it without a test', () => { a = 'use'; m.close() }), btn('Test it first', () => { a = 'test'; m.close() }, { cls: 'pri', icon: 'check' })] });
        });
        if (!go) return;
        if (go === 'test') { await choose(v); await show('test'); return startTest() }
      }
      const was = S.list.active, a = await api.post(alg('activate', v));
      S.list.active = a.active; tellForm();
      if (was !== a.active) mem.set('algo.prev', was);
      toast(`New runs use ${title(a.active)}.`, 'ok');
      frame();
    }
    function useBox() {
      const r = row(), on = S.list.active === S.v;
      const m = modal({ title: on ? `${title(S.v)} is in use` : `Use ${title(S.v)} for new runs`, width: 560, body: h('div.stack',
        h('p', 'The page New run starts with the version in use. After the simulation, that version analyses the finished cases; its answer appears next to the built-in one, which is always made during the run.'),
        h('p', 'Experiments that exist already keep the version they were made with.'), kv([['In use now', title(S.list.active)], ['This version', title(S.v)], ['Changed files', r.builtin ? 'none, it is the original' : fmt.int(r.changed)], ['Test', h('span', testPill(r))]])),
        actions: [btn('Close', () => m.close()), on && !r.builtin && btn('Go back to the built-in version', async () => { m.close(); await use(BUILTIN) }, { icon: 'back' }), linkBtn('New run', link('setup'), { icon: 'plus' }), !on && btn('Use this version', async () => { m.close(); await use(S.v) }, { cls: 'pri', icon: 'check' })].filter(Boolean) });
    }
    async function trash(r) {
      const { experiments: by } = await api.get(alg('used', r.name)), more = by.length - 6;
      if (!await confirmBox({ title: `Move ${r.name} to the trash`, ok: 'Move to the trash', danger: true, text: h('div.stack',
        by.length ? note('warn', h('p', `${plural(by.length, 'experiment')} ${by.length === 1 ? 'names' : 'name'} this version: ${by.slice(0, 6).join(', ')}${more > 0 ? ` and ${more} more` : ''}. ${by.length === 1 ? 'Its' : 'Their'} check loads it, and it runs after a new simulation.`)) : h('p', 'No experiment names this version.'),
        h('p', `The page Overview shows the trash and can put the version back. Finished runs keep their own copy of the code.${S.list.active === r.name ? ' New runs go back to the built-in version.' : ''}`)) })) return;
      const a = await api.post(alg('trash', r.name));
      for (const p of draftsOf(r.name)) DRAFTS.delete(`${r.name}:${p}`);
      keepDrafts();
      S.list.versions = S.list.versions.filter(x => x.name !== r.name); S.list.active = a.active; tellForm();
      toast(`${r.name} is in the trash. The page Overview can put it back.`, 'ok');
      if (S.v === r.name) await choose(BUILTIN, 'method'); else frame();
    }

    /* ---------------------------------------------------------------- files and the editor */
    let ed = null;
    const kindOf = p => ({ py: 'python', json: 'json' }[p.split('.').pop()] || 'text');
    async function getFiles() {
      if (!S.files) {
        const v = S.v, list = (await api.get(alg('files'))).files;
        if (v !== S.v) return getFiles();
        /* a file with unsaved text that was removed meanwhile: saving writes it again */
        for (const p of draftsOf(v)) if (!list.some(f => f.path === p)) list.push({ path: p, size: 0, kind: kindOf(p), state: 'added', used: false, about: 'Only in this browser: save it to write it into the version' });
        S.files = list;
      }
      return S.files;
    }
    async function getDoc(path) {
      if (!S.docs.has(path)) {
        const dr = DRAFTS.get(key(path)), gone = { path, kind: kindOf(path), readonly: false, text: '', md5: null, size: 0, state: 'added', base_text: null, about: '' };
        const f = await api.get(alg('file'), { path }).catch(e => { if (dr && /has no file/.test(e.message)) return gone; throw e });
        ed = ed || codeEditor({ onEdit, onSave: guard(() => save(S.path)), onLocked: guard(lockedHint) });
        const d = ed.doc(f, dr && dr.text);
        if (dr) d.md5 = dr.md5;
        S.docs.set(path, d);
      }
      return S.docs.get(path);
    }
    const isDirty = d => !d.readonly && (d.md5 === null || d.ta.value !== d.saved);
    function onEdit(d) {
      const was = DRAFTS.has(key(d.path));
      isDirty(d) ? DRAFTS.set(key(d.path), { text: d.ta.value, md5: d.md5 }) : DRAFTS.delete(key(d.path));
      clearTimeout(S.keep); S.keep = setTimeout(keepDrafts, 400);
      if (was !== DRAFTS.has(key(d.path))) { frame(); if (S.redraw) S.redraw() }
    }
    const lockedHint = async () => { if (S.asked) return; S.asked = true; setTimeout(() => { S.asked = false }, 4000); if (await confirmBox({ title: 'This file is read only', text: 'It belongs to the built-in version. Make a copy to change it; the file opens in the copy.', ok: 'Make a copy' })) newVersion() };
    async function save(path, over) {
      const d = S.docs.get(path);
      if (!d || !isDirty(d)) { if (d && !d.readonly) toast('This file has no changes to save.', 'info', 2500); return true }
      const text = d.ta.value;
      try {
        const r = await api.post(alg('save'), { path, text, md5: over ? null : d.md5 });
        d.saved = text; d.md5 = r.md5; d.size = new Blob([text]).size;
        DRAFTS.delete(key(path)); keepDrafts(); ed.problems(d, []);
        S.files = null;
        put(r.version);
        if (S.redraw) { await getFiles(); S.redraw() }
        toast(`${base(path)} is saved`, 'ok', 3000);
        return true;
      } catch (e) {
        const p = /line (\d+): ([\s\S]*)$/.exec(e.message);
        if (p && e.message.startsWith('nothing was saved')) {
          await openFile(path);
          ed.problems(d, [{ line: +p[1], text: p[2].replace(/: [^:]*$/, '') || p[2] }]); ed.goto(+p[1]);
          toast(`${base(path)} is not saved: line ${p[1]}, ${p[2]}`, 'fail');
          if (S.redraw) S.redraw();
        } else if (/another window/.test(e.message)) {
          const m = modal({ title: 'The file changed on the server', width: 560, body: h('div.stack', note('warn', `${path} was saved from another window or by an upload after you opened it.`), h('p', 'Load the saved text to see it (your text is discarded), or replace it with yours.')), actions: [btn('Cancel', () => m.close()), btn('Load the saved text', async () => { m.close(); DRAFTS.delete(key(path)); keepDrafts(); S.docs.delete(path); S.files = null; await openFile(path); await load(); frame() }), btn('Replace it with mine', async () => { m.close(); await save(path, true) }, { cls: 'pri' })] });
        } else throw e;
        return false;
      }
    }
    async function revert(path) {
      const f = (await getFiles()).find(x => x.path === path), dirty = DRAFTS.has(key(path));
      if (f.state === 'same' && !dirty) return toast('This file is the same as in the version it comes from.', 'info', 3000);
      if (!await confirmBox({ title: f.state === 'added' ? `Remove ${base(path)}` : `Put ${base(path)} back`, text: f.state === 'added' ? 'The version this one comes from has no such file, so it is removed.' : `The file gets the text of ${title(row().base)} again. Your changes in it are lost.`, ok: f.state === 'added' ? 'Remove the file' : 'Put back', danger: true })) return;
      const r = await api.post(alg('revert'), { path });
      DRAFTS.delete(key(path)); keepDrafts(); S.docs.delete(path); S.files = null;
      put(r.version);
      if (r.removed && S.path === path) S.path = null;
      await show(S.view);
    }
    /** Opens a file in the editor, at a line or at the first line that holds the text `find`. */
    async function openFile(path, o = {}) {
      S.path = path;
      if (S.view !== 'change') return show('change', o);
      await S.open(path, o);
    }
    /** "File .../code/<path>, line 12" of a traceback and "(<path> line 12: ...)" of a check, as a button that opens the line */
    const places = t => [...String(t).matchAll(/(?:\/code\/([\w./-]+\.(?:py|json))", line (\d+))|(?:\(([\w./-]+\.(?:py|json)) line (\d+))/g)].map(m => ({ path: m[1] || m[3], line: +(m[2] || m[4]) }));
    const placeBtn = p => btn(`${base(p.path)} line ${p.line}`, () => openFile(p.path, { line: p.line }), { cls: 'sm', icon: 'edit', title: p.path });
    const logView = text => h('div.code', { tabindex: 0, role: 'region', 'aria-label': 'output' }, String(text).replace(/\n$/, '').split('\n').map((l, i) => { const p = places(l)[0]; return h('div.ln', { class: /^(failed|FAILED)|Error\b|Traceback/.test(l) ? 'del' : null }, h('i', i + 1), h('span', l, p && [' ', placeBtn(p)])) }));

    /* ---------------------------------------------------------------- the views */
    const VIEWS = {
      /* ---------- how it works, and the options in plain words */
      async method() {
        const D = row(BUILTIN).defaults || {}, has = new Set((await getFiles()).filter(f => f.state !== 'deleted').map(f => f.path)), byKey = new Map(S.opt.map(o => [o.key, o]));
        const opts = table({ caption: 'options of Magneton', wrap: true, rows: S.opt, key: o => o.key, columns: [
          { key: 'label', label: 'Option', width: '190px', render: (v, o) => h('div', h('b', v), h('div.mono.xs.dim', o.key), !(o.key in D) && pill('info', 'only in this version')) },
          { key: 'default', label: 'Default', width: '130px', render: (v, o) => h('div', h('span.mono', val(v)), o.unit && h('span.dim', ' ' + o.unit), !locked() && !same(v, D[o.key]) && o.key in D && D[o.key] !== null && h('div.xs.warnt', `built-in: ${val(D[o.key])}`)) },
          { key: 'choices', label: 'Values', width: '190px', sortable: false, render: (v, o) => o.type === 'bool' ? 'on, off' : v && v.length ? v.map(c => c.label).join(', ') : o.min !== null && o.min !== undefined ? `${fmt.num(o.min, 2)} to ${fmt.num(o.max, 2)}` : o.type === 'number' || o.type === 'int' ? 'number' : 'text' },
          { key: 'help', label: 'What it does', sortable: false, render: (v, o) => h('div', v, Object.entries(o.only_if || {}).map(([k, x]) => h('div.xs.dim', `Counts only when ${((byKey.get(k) || {}).label || k).toLowerCase()} is ${x.join(' or ')}.`))) }] });
        const mark = k => { const i = opts.rows().findIndex(o => o.key === k), tr = opts.querySelectorAll('tbody tr')[i]; if (!tr) return; tr.scrollIntoView({ block: 'center', behavior: 'smooth' }); opts.select(k) };
        const flow = h('ol.al-flow', STAGES.map((s, i) => h('li', h('div.hd', h('span.no', i + 1), h('h3', s.t)), h('p.small', s.x),
          h('div.chips', s.o.filter(k => byKey.has(k)).map(k => h('button.chip', { type: 'button', title: 'what this option does', onclick: () => mark(k) }, `${byKey.get(k).label}: ${val(byKey.get(k).default)}${byKey.get(k).unit === 's' ? ' s' : ''}`))),
          h('div.at', s.at.filter(([f]) => has.has(f)).map(([f, t, l]) => h('button.mono.xs', { type: 'button', title: `open ${f}`, onclick: guard(() => openFile(f, { find: t })) }, icon('edit', 11), l))))));
        return { el: h('div.stack.al-scroll', locked() && note('info', h('div.row', h('span', 'This is the code of the image. Make a copy to change it: every button below opens the place in the code.'), h('span.sp'), btn('Make a copy', () => newVersion(), { cls: 'pri sm', icon: 'copy' }))),
          panel({ title: 'From alarms to the root cause', sub: 'what Magneton does with one case', body: flow }),
          panel({ title: 'Options', sub: `defaults of ${title(S.v)}; each run can set its own`, bodyCls: 'flush', body: opts, actions: btn('Run with other options', () => show('run'), { cls: 'sm', icon: 'play' }) })) };
      },

      /* ---------- files and editor */
      async change(o) {
        const files = await getFiles();
        let only = mem.get('algo.used', true), q = '';
        const list = h('div.al-files', { role: 'group', 'aria-label': 'files of this version' }), bar = h('div.al-bar'), about = h('div.dim.xs.ell'), body = h('div.al-ed');
        ed = ed || codeEditor({ onEdit, onSave: guard(() => save(S.path)), onLocked: guard(lockedHint) });
        const drawFiles = () => {
          const want = S.files.filter(f => (q ? f.path.toLowerCase().includes(q) : !only || f.used || f.state !== 'same' || f.path === S.path || DRAFTS.has(key(f.path)))), dirs = new Map();
          for (const f of want) { const d = folder(f.path); if (!dirs.has(d)) dirs.set(d, []); dirs.get(d).push(f) }
          const y = list.scrollTop;
          fill(list, [...dirs].map(([d, fs]) => [h('div.dir.xs.dim.ell', { title: d }, d + '/'), fs.map(f => h('button.fl', { type: 'button', class: f.path === S.path ? 'sel' : null, title: `${f.path}\n${f.about}`, 'aria-current': f.path === S.path ? 'true' : null, onclick: guard(() => S.open(f.path)) },
            h('span.ell.mono', base(f.path)), DRAFTS.has(key(f.path)) ? h('span.tag.warnt', { title: 'not saved' }, 'not saved') : f.state !== 'same' && h('span.tag', { class: f.state }, STATE[f.state] || f.state)))]), !want.length && h('div.dim.small', { style: { padding: '10px' } }, 'No file has this name.'));
          list.scrollTop = y;
        };
        const drawBar = () => {
          const d = S.docs.get(S.path), f = S.files.find(x => x.path === S.path) || {};
          if (!d) return;
          const dirty = DRAFTS.has(key(d.path));
          about.textContent = f.about || '';
          fill(bar, h('div.al-nm', h('div.row', h('b.mono.wrap-any', base(d.path)), dirty ? pill('warn', 'not saved') : f.state === 'deleted' ? pill('failed', 'removed') : f.state && f.state !== 'same' ? pill('info', STATE[f.state] || f.state) : null, locked() && pill('info', 'read only')), about), h('span.sp'),
            btn('Search', () => ed.openFind(), { cls: 'sm', icon: 'search', title: 'Ctrl+F' }), btn('Upload', () => uploadBox(), { cls: 'sm', icon: 'upload' }),
            btn('', () => download(base(d.path), d.ta.value), { cls: 'sm icon', icon: 'down', title: 'download the text shown here', label: 'download ' + base(d.path) }),
            locked() ? btn('Make a copy to change it', () => newVersion(), { cls: 'sm pri', icon: 'copy' }) : [
              btn('See changes', () => mineBox(d), { cls: 'sm', icon: 'eye', disabled: !dirty && f.state === 'same' }), btn('Put back', () => revert(d.path), { cls: 'sm', icon: 'refresh', disabled: !dirty && f.state === 'same' }), btn('Save', () => save(d.path), { cls: 'sm pri', icon: 'check', disabled: !dirty, title: 'Ctrl+S' })]);
        };
        S.redraw = () => { drawFiles(); drawBar() };
        S.open = async (path, x = {}) => {
          const turn = S.opening = {}, d = await getDoc(path); await getFiles();
          if (S.opening !== turn || S.view !== 'change') return;
          S.path = path; setQuery({ file: path });
          ed.show(d); S.redraw();
          const at = x.line || (x.find && d.ta.value.split('\n').findIndex(l => l.includes(x.find)) + 1);
          if (at) ed.goto(at);
        };
        const start = [S.path, 'magneton_runner/adapters/magneton.py'].find(p => files.some(f => f.path === p)) || (files[0] || {}).path;
        if (!start) return { el: panel({ title: 'Files', body: emptyState({ icon: 'file', title: 'This version has no files', text: 'Upload a .zip or .tar.gz of the code tree, or make a new copy of the built-in version.', action: btn('Upload', () => uploadBox(), { icon: 'upload' }) }) }) };
        const mode = seg({ label: 'which files', items: [{ value: 'used', label: `Used (${files.filter(f => f.used).length})`, title: 'the files that a run opens' }, { value: 'all', label: `All (${files.length})` }], value: only ? 'used' : 'all', onChange: v => { only = v === 'used'; mem.set('algo.used', only); drawFiles() } });
        const find = h('input', { type: 'search', placeholder: 'file name', 'aria-label': 'filter the files', oninput: e => { q = e.target.value.trim().toLowerCase(); drawFiles() } });
        add(body, bar, ed.el);
        const wrap = h('div.al-code', h('div.al-tree', h('div.tools', mode, find), list), body);
        for (const ev of ['dragover', 'dragleave', 'drop']) wrap.addEventListener(ev, e => { if (![...e.dataTransfer.types].includes('Files')) return; e.preventDefault(); wrap.classList.toggle('over', ev === 'dragover'); if (ev === 'drop') uploadBox([...e.dataTransfer.files]) });
        return { el: panel({ cls: 'al-full', bodyCls: 'flush', body: wrap }), ready: guard(() => S.open(start, o)), close: () => { S.redraw = null; ed.park() } };
      },

      /* ---------- changed lines against the base or another version */
      async review(o) {
        if (draftsOf(S.v).length) toast('Files that are not saved show their saved text here.', 'warn');
        const other = o.against || '', d = await api.get(alg('diff'), { against: other }), vs = S.list.versions.filter(x => x.name !== S.v);
        const pick = h('select', { 'aria-label': 'compare with', style: { width: 'auto' }, onchange: guard(() => show('review', { against: pick.value })) }, !locked() && h('option', { value: '' }, `where it started: ${title(row().base)}`), locked() && h('option', { value: '' }, 'choose a version'), vs.map(x => h('option', { value: x.name }, `${title(x.name)} as it is now`)));
        pick.value = other;
        const plus = d.files.reduce((a, f) => a + f.added, 0), minus = d.files.reduce((a, f) => a + f.removed, 0);
        return { el: h('div.stack.al-scroll',
          panel({ title: 'Changes', sub: d.files.length ? `${plural(d.files.length, 'file')}: ${plural(plus, 'line')} added, ${fmt.int(minus)} removed` : '', actions: [h('span.small.mut', 'compared with'), pick, d.files.length ? btn('Download as a patch', () => download(`${S.v}.patch`, d.text + '\n'), { cls: 'sm', icon: 'down' }) : null],
            body: d.files.length ? h('div.row', h('span.mut.small', 'A number on the right opens the line in the editor.'), h('span.sp'), !locked() && btn('Test this version', async () => { await show('test'); await startTest() }, { cls: 'pri', icon: 'check' }))
              : emptyState({ icon: 'check', title: locked() && !other ? 'The built-in version is the starting point' : 'No difference', text: locked() && !other ? 'Choose a version above to see how it differs, or make a copy and change it.' : `${title(S.v)} has the same files as ${title(other || d.base)}.`, action: locked() ? btn('Make a copy', () => newVersion(), { cls: 'pri', icon: 'copy' }) : btn('Change a file', () => show('change'), { icon: 'edit' }) }) }),
          d.files.map(f => panel({ level: 3, title: h('span.mono.wrap-any', f.path), actions: [...fileChange(f), f.state !== 'deleted' && btn('Open', () => openFile(f.path), { cls: 'sm', icon: 'edit' }), !locked() && !other && btn(f.state === 'added' ? 'Remove' : 'Put back', () => revert(f.path), { cls: 'sm', icon: f.state === 'added' ? 'trash' : 'refresh' })], bodyCls: 'flush', body: diffView(unifiedRows(f.diff), f.state === 'deleted' ? null : guard(line => openFile(f.path, { line }))) }))) };
      },

      /* ---------- test */
      async test() {
        const box = h('div.stack.al-scroll');
        let timer = 0, sig = '';
        const draw = t => {
          const s = JSON.stringify(t);
          if (s === sig) return;
          sig = s;
          const run = t.state === 'running', n = k => (t.checks || []).filter(c => c.state === k).length, order = { failed: 0, skipped: 1, passed: 2 };
          const bad = (t.checks || []).filter(c => c.state === 'failed');
          fill(box, panel({ title: `Test of ${title(S.v)}`, actions: [run ? pill('running', 'running') : t.state === 'none' ? pill('waiting', 'not tested') : pill(t.state === 'passed' ? 'done' : 'failed', t.state), btn(t.state === 'none' ? 'Run the test' : 'Run the test again', () => startTest(), { cls: 'sm pri', icon: 'check', disabled: run })], body: h('div.stack',
            h('p.mut', 'The test imports the version, runs its unit tests (magneton_runner/tests) and lets it analyse one finished case. It takes a few seconds and changes nothing.'),
            t.stale && !run && note('warn', 'The code changed after this test. Run it again.'),
            !run && t.state === 'failed' && note('fail', h('p', t.summary || 'The test failed.'), bad.length ? h('div.row', bad.flatMap(c => places(c.detail)).slice(0, 4).map(placeBtn)) : null),
            !run && t.state === 'passed' && note('ok', t.summary),
            t.state !== 'none' && h('div.small.mut.num', [...(run && !(t.checks || []).length ? ['no result yet'] : [`${fmt.int(n('passed'))} passed`, `${fmt.int(n('failed'))} failed`, `${fmt.int(n('skipped'))} skipped`]), t.when && `started ${t.when} UTC`, t.seconds !== undefined && !run && `took ${fmt.dur(t.seconds)}`].filter(Boolean).join(', '))) }),
            (t.checks || []).length ? panel({ title: 'Checks', bodyCls: 'flush', body: table({ caption: 'checks', wrap: true, rows: t.checks.map((c, i) => ({ ...c, i })), key: c => c.i, sort: bad.length ? { key: 'state' } : null, columns: [
              { key: 'state', label: 'Result', width: '110px', sort: v => order[v] ?? 3, render: v => pill(v === 'passed' ? 'pass' : v === 'failed' ? 'fail' : 'info', v) },
              { key: 'name', label: 'Check', width: '40%', render: v => { const [m, f] = v.split('.'); return h('div', h('span', (f || m).replace(/^test_/, '').replace(/_/g, ' ')), f && h('div.mono.xs.dim', m)) } },
              { key: 'detail', label: 'Detail', render: v => v && h('div.wrap-any.small', v, places(v).slice(0, 2).map(p => [' ', placeBtn(p)])) }, { key: 's', label: 'Time', num: true, width: '74px', render: v => h('span.nowrap', fmt.num(v, 2) + ' s') }] }) }) : null,
            t.log ? panel({ title: 'Output', bodyCls: 'flush', body: logView(t.log) }) : null);
        };
        const poll = async () => {
          const t = await api.get(alg('tests'));
          draw(t);
          if (t.state === 'running') timer = setTimeout(guard(poll), 600);
          else if (row() && (row().tests.state !== t.state || row().tests.stale !== t.stale)) { S.list = await api.get('algorithms', { version: S.v }); frame() }
        };
        S.poll = poll;
        await poll();
        return { el: box, close: () => { clearTimeout(timer); S.poll = null } };
      },

      /* ---------- a run on finished cases */
      async run() {
        await loadExps(); frame();
        if (!S.exps.length) return { el: panel({ title: 'Run on an experiment', body: emptyState({ icon: 'wave', title: 'No finished case yet', text: 'Magneton analyses simulated cases. Make an experiment and run it first.', action: linkBtn('New run', link('setup'), { cls: 'pri', icon: 'plus' }) }) }) };
        return runView();
      },
      async compare(o) {
        await loadExps();
        if (!S.exps.length) return { el: panel({ title: 'Compare', body: emptyState({ icon: 'wave', title: 'No finished case yet', text: 'A comparison needs an experiment with finished cases.', action: linkBtn('New run', link('setup'), { cls: 'pri', icon: 'plus' }) }) }) };
        return compareView(o);
      },
    };
    const startTest = guard(async () => {
      if (!await saveAll('The test uses the saved files.')) return;
      await api.post(alg('test'));
      row().tests = { ...row().tests, state: 'running', stale: false };
      frame();
      if (S.poll) await S.poll(); else await show('test');
    });
    /** what would change with the text on screen, against the text the version started from */
    const mineBox = d => { const rows = d.base === null ? d.ta.value.split('\n').map((t, i) => ({ k: '+', a: null, b: i + 1, text: t })) : diffRows(d.base.split('\n'), d.ta.value.split('\n')); const m = modal({ title: `Changes in ${base(d.path)}`, width: 1060, body: h('div.pg-algorithms', rows.length ? diffView(rows, line => { m.close(); ed.goto(line) }) : note('info', 'The text on screen is the same as at the start of this version.')) }) };
    const expPick = fn => { const s = h('select', { 'aria-label': 'experiment', onchange: guard(async () => { S.exp = s.value; S.detail = await api.get(exp(S.exp)); setQuery({ exp: S.exp, a: null, b: null }); S.cmp = null; frame(); await fn() }) }, S.exps.map(e => h('option', { value: e.name }, `${e.name} (${plural(e.done, 'finished case')})`))); s.value = S.exp; return s };

    /* ---------------------------------------------------------------- view "run" */
    function runView() {
      const cases = S.detail.cases.filter(c => c.state === 'done'), rest = S.detail.cases.length - cases.length, runs = S.detail.magneton_runs || [], taken = runs.map(r => r.run);
      let n = 1; const stem = S.v.slice(0, 44); while (taken.includes(`${stem}_${n}`)) n++;
      const name = field({ key: 'run', label: 'Name of this run', type: 'text', default: `${stem}_${n}`, required: true, check: x => !NAME.test(x) ? 'Use letters, digits, _ and -.' : taken.includes(x) || x === RUNNER ? 'This name is taken.' : '' }, `${stem}_${n}`);
      const set = {}, fields = [], advanced = S.opt.filter(o => o.advanced), plain = S.opt.filter(o => !o.advanced);
      const mk = o => { const f = field(o, o.default, v => { set[o.key] = v; hide() }); fields.push(f); return f.el };
      const now = k => k in set ? set[k] : (S.opt.find(o => o.key === k) || {}).default;
      const hide = () => { for (const f of fields) f.el.hidden = Object.entries(f.arg.only_if || {}).some(([k, v]) => !v.map(String).includes(String(now(k)))) };
      const proto = new Set(['window', 'onset']), picked = new Set(cases.map(c => c.case_id));
      const tick = (on, fn, ...label) => h('label', h('input', { type: 'checkbox', checked: on, onchange: e => { fn(e.target.checked); count() } }), h('span', label));
      const num = h('span.small.mut'), list = h('div.checklist', { style: { maxHeight: '190px' } });
      const count = () => { num.textContent = `${picked.size} of ${plural(cases.length, 'finished case')}`; go.disabled = !picked.size || !proto.size };
      const drawList = () => fill(list, cases.map(c => tick(picked.has(c.case_id), on => on ? picked.add(c.case_id) : picked.delete(c.case_id), caseLabel(c), c.scenario === 'BASE' ? h('span.dim', ' no fault, not scored') : null)));
      const con = logConsole({ height: '300px', name: 'magneton', sources: ['stage:magneton'] }), prog = h('div'), result = h('div.stack');
      const busy = () => Object.entries(S.detail.stages || {}).find(([, s]) => s.state === 'running' || s.state === 'queued');
      const start = async () => {
        if (!name.valid() || fields.some(f => !f.el.hidden && !f.valid())) throw Error('Correct the marked fields first.');
        if (!await saveAll('The run uses the saved files.')) return;
        const options = Object.fromEntries(Object.entries(set).filter(([k, v]) => !same(v, (S.opt.find(o => o.key === k) || {}).default)));
        const r = await api.post(exp(S.exp) + '/magneton', { run: name.value(), version: S.v, options, protocols: [...proto], cases: picked.size === cases.length ? null : [...picked] });
        S.mine = r.run; con.clear(); fill(result); go.disabled = true;
        S.detail.stages = { ...S.detail.stages, magneton: { state: 'running' } };
        follow();
      };
      const go = btn('Run', start, { cls: 'pri sm', icon: 'play' });
      /* ---------- progress: the log of the stage, and the state of the experiment every second.  The log has no times of its own and the
         console shows when a line arrived, so the column is left out (al-old) for a run that had ended before */
      let timer = 0, es = null, done = 0, total = 0;
      const drawProg = st => fill(prog, h('div.row', pill(st.state, { done: 'last run finished', failed: 'last run failed', stopped: 'last run stopped' }[st.state] || st.state), h('span.small.num', total ? `${done} of ${plural(total, 'case')}` : st.state === 'running' ? 'starting' : ''), st.state !== 'running' && st.finished && h('span.small.dim.num', `ended ${st.finished} UTC${st.seconds ? ', after ' + fmt.dur(st.seconds) : ''}`), h('span.sp'), st.state === 'running' && btn('Stop', async () => { await api.post(exp(S.exp) + '/stop') }, { cls: 'sm', icon: 'stop' })), st.state === 'running' || total ? progress(st.state === 'failed' ? { failed: 1, total: 1 } : { done: st.state === 'done' ? total : done, total: total || 1 }) : null);
      const take = (lines, old) => { for (const l of lines) { const m = /^\[(\d+)\/(\d+)\]/.exec(l); if (m) { done = +m[1]; total = +m[2] } } con.push('stage:magneton', lines, null, old ? '' : undefined) };
      const listen = () => { if (es) es.close(); const who = S.exp; es = stream(who, null, { log: x => { if (x.src !== 'stage:magneton' || who !== S.exp) return; const st = (S.detail.stages || {}).magneton || {}; if (x.reset) { con.clear(); done = total = 0; con.el.classList.toggle('al-old', st.state !== 'running') } take(x.lines, x.old); if (st.state) drawProg(st) } }) };
      const follow = () => { done = total = 0; listen(); drawProg({ state: 'running' }); clearTimeout(timer); timer = setTimeout(guard(look), 700) };
      const look = async () => {
        const who = S.exp, d = await api.get(exp(who));
        if (who !== S.exp || S.view !== 'run') return;
        S.detail = d;
        const st = d.stages.magneton || {};
        drawProg(st);
        if (st.state === 'running') { timer = setTimeout(guard(look), 1000); return }
        frame(); go.disabled = false; drawRuns(); ended(st);
      };
      const ended = st => {
        const r = (S.detail.magneton_runs || []).find(x => x.run === S.mine);
        if (st.state === 'failed' || !r) { fill(result, note(st.state === 'stopped' ? 'warn' : 'fail', h('p', `The run ${st.state === 'stopped' ? 'was stopped' : 'failed'}${st.error ? ': ' + st.error : '.'}`), h('div.row', places(st.error || '').map(placeBtn)))); return }
        const before = beforeOf(r.run);
        fill(result, note('ok', h('div.row', h('span', `${r.run} is finished: ${plural(r.n_cases, 'case')} in ${fmt.dur(r.seconds)}.`), h('span.sp'), btn(`Compare with ${before === RUNNER ? 'the built-in answer' : before}`, () => show('compare', { a: before, b: r.run }), { cls: 'pri sm', icon: 'next' }))),
          (r.crashes || []).length ? note('warn', h('p', `${plural(r.crashes.length, 'result')} crashed or ran out of time, which counts as a miss. First: ${r.crashes[0].error || ''}`), h('div.row', places(r.crashes.map(c => c.error).join('\n')).filter((p, i, a) => a.findIndex(x => x.path === p.path && x.line === p.line) === i).slice(0, 4).map(placeBtn))) : null);
        let k = 1; while ((S.detail.magneton_runs || []).some(x => x.run === `${stem}_${k}`)) k++;
        taken.push(r.run); name.set(`${stem}_${k}`);
      };
      const share = (r, p) => { const x = (r.results || {})[p + '/magneton']; return x && x.n ? x.top1 : null };
      const past = h('div');
      const drawRuns = () => { const rs = byTime(S.detail.magneton_runs || []).reverse(); fill(past, rs.length ? table({ caption: 'runs of this experiment', wrap: true, rows: rs, key: r => r.run, selected: S.mine, columns: [
        { key: 'run', label: 'Run', width: '34%', render: (v, r) => h('div.al-rn', h('b.wrap-any', v), h('div.xs.dim', r.finished ? r.finished + ' UTC' : 'made by the first version of the dashboard')) }, { key: 'version', label: 'Version', width: '20%', render: v => v ? h('span.wrap-any', title(v)) : DASH },
        { key: 'options', label: 'Options', sortable: false, render: (v, r) => { const D = row(BUILTIN).defaults || {}, o = Object.entries(r.options || {}).filter(([k, x]) => !['variant', 'symptom_model_extra'].includes(k) && !same(x, D[k])); return o.length ? h('div.chips', o.map(([k, x]) => h('span.chip.mono', `${k}=${raw(x)}`))) : h('span.dim', 'defaults') } },
        { key: 'w', label: 'Top 1, window', num: true, sort: (v, r) => share(r, 'window'), render: (v, r) => fmt.pct(share(r, 'window')) }, { key: 'o', label: 'Top 1, onset', num: true, sort: (v, r) => share(r, 'onset'), render: (v, r) => fmt.pct(share(r, 'onset')) },
        { key: 'x', label: '', sortable: false, render: (v, r) => btn('Compare', () => show('compare', { b: r.run }), { cls: 'sm' }) }] }) : h('p.dim.small', { style: { padding: '12px' } }, 'No run yet. Every case has the built-in answer that was made during the run; a run here adds another one.')) };
      drawList(); count(); hide();
      const el = h('div.al-run.al-scroll', panel({ title: `Run ${title(S.v)}`, sub: 'on finished cases', actions: go, body: h('div.stack.lg',
        h('div.form', h('div.field', h('span.lab', 'Experiment'), expPick(() => show('run'))), name.el),
        h('div.field', h('span.lab', 'Input'), h('div.row', ['window', 'onset'].map(p => [p, PROTO[p]]).map(([p, [l, t]]) => tip(h('label.row', h('input', { type: 'checkbox', checked: true, onchange: e => { e.target.checked ? proto.add(p) : proto.delete(p); count() } }), l), t))), h('div.xs.dim', `Window: ${PROTO.window[1]}. Onset: ${PROTO.onset[1]}.`)),
        fold(h('span', 'Cases'), h('div.stack', h('div.row', num, h('span.sp'), btn('All', () => { for (const c of cases) picked.add(c.case_id); drawList(); count() }, { cls: 'sm' }), btn('None', () => { picked.clear(); drawList(); count() }, { cls: 'sm' })), list, rest ? h('p.small.mut', `${plural(rest, 'other case')} of this experiment ${rest === 1 ? 'is' : 'are'} not finished. `, h('a', { href: link(['exp', S.exp, 'live']) }, 'See the simulation')) : null)),
        h('div.form', plain.map(mk)), advanced.length ? fold('More options', h('div.form', advanced.map(mk))) : null,
        h('span.small.mut', 'Earlier answers stay as they are; a run adds one more.')) }),
        h('div.stack', panel({ title: 'Progress', body: h('div.stack', prog, result, con.el) }), panel({ title: `Runs of ${S.exp}`, bodyCls: 'flush', body: past })));
      hide(); drawRuns();
      const b = busy();
      if (b && b[0] === 'magneton') { go.disabled = true; follow() } else if (b) { go.disabled = true; fill(prog, note('info', `The experiment is busy (stage ${b[0]}). Start the run when it has finished.`)); timer = setTimeout(guard(() => show('run')), 4000) } else if (S.detail.stages.magneton) { drawProg(S.detail.stages.magneton); listen() } else fill(prog, h('p.dim.small', 'The log of the run appears here.'));
      return { el, close: () => { clearTimeout(timer); if (es) es.close() } };
    }

    /* ---------------------------------------------------------------- view "compare" */
    async function compareView(o) {
      const runs = byTime(S.detail.magneton_runs || []), names = [RUNNER, ...runs.map(r => r.run)], q = parseHash().q, mine = byTime(runsOf(S.v)).pop();
      let b = [o.b, q.b, (mine || {}).run, (runs[runs.length - 1] || {}).run, RUNNER].find(x => names.includes(x)), a = [o.a, q.a].find(x => names.includes(x) && x !== b) || beforeOf(b);
      const label = r => r === RUNNER ? 'built-in, during the run' : `${r}${((runs.find(x => x.run === r) || {}).version) ? ' (' + title(runs.find(x => x.run === r).version) + ')' : ''}`;
      const box = h('div.stack'), pickRun = (name, get, set) => { const s = h('select', { 'aria-label': name, onchange: guard(async () => { set(s.value); await draw() }) }, names.map(r => h('option', { value: r }, label(r)))); s.value = get(); return s };
      const sa = pickRun('answer before, A', () => a, v => { a = v }), sb = pickRun('answer after, B', () => b, v => { b = v });
      const draw = async () => {
        setQuery({ exp: S.exp, a, b });
        if (names.length < 2) { fill(box, panel({ body: emptyState({ icon: 'algo', title: 'Only one answer so far', text: `${S.exp} has the built-in answer that was made during the run. Run a version on its cases to compare.`, action: btn('Run a version', () => show('run'), { cls: 'pri', icon: 'play' }) }) })); return }
        if (a === b) { fill(box, note('info', 'Choose two different answers.')); return }
        const d = await api.get(exp(S.exp) + '/magneton/compare', { a, b });
        if (S.view !== 'compare') return;
        const sum = k => d.summary.filter(s => s.arm === 'magneton').reduce((x, s) => x + s[k], 0);
        S.cmp = { b, n: sum('n'), better: sum('better'), worse: sum('worse') };
        keep(steps, drawSteps);
        fill(box, !mine && !locked() ? note('info', h('div.row', h('span', `${S.v} has no finished run on ${S.exp} yet. These are the answers of other versions.`), h('span.sp'), btn(`Run ${S.v}`, () => show('run'), { cls: 'sm', icon: 'play' }))) : null,
          ...[['A', d.a], ['B', d.b]].filter(x => (x[1].outdated || []).length).map(([k, x]) => note('warn', `${k}: ${plural(x.outdated.length, 'case')} of this answer ${x.outdated.length === 1 ? 'was' : 'were'} simulated again afterwards. Those answers belong to the earlier simulation and are left out; run Magneton again to include them.`)),
          summary(d), d.summary.length ? rowsPanel(d) : null, codePanel(d));
      };
      const swap = btn('', () => { [a, b] = [b, a]; sa.value = a; sb.value = b; return draw() }, { icon: 'refresh', cls: 'icon', label: 'swap the two answers' });
      const el = h('div.stack.al-scroll', panel({ title: 'Compare two answers', sub: 'the place of the true root cause in the ranking', body: h('div.al-ab', h('div.field', h('span.lab', 'Experiment'), expPick(() => show('compare'))), h('div.field', h('span.lab', 'Before (A)'), sa), swap, h('div.field', h('span.lab', 'After (B)'), sb)) }), box);
      await draw();
      return { el };

      function summary(d) {
        const cell = (x, y, f, up) => { const c = x === null || y === null || x === undefined || y === undefined || x === y ? '' : (y > x) === up ? 'good' : 'badt'; return [h('td.n', f(x)), h('td.n', { class: c }, f(y), c && h('span.sr', c === 'good' ? ' better' : ' worse'))] };
        if (!d.summary.length) return note('info', 'The two answers have no scored case in common.' + ([d.a, d.b].some(x => (x.outdated || []).length) ? '' : ' Cases without a fault get an answer and no score.'));
        return h('div.cols.al-cards', d.summary.map(s => panel({ level: 3, title: (PROTO[s.protocol] || [s.protocol])[0], sub: `symptom model ${armName(s.arm)}, ${plural(s.n, 'case')}`, body: h('div.stack',
          h('table.ab.num', h('thead', h('tr', h('th'), h('th.n', 'A'), h('th.n', 'B'))), h('tbody', [['True root first', 'top1', fmt.pct, true], ['In the first 3', 'top3', fmt.pct, true], ['In the first 10', 'top10', fmt.pct, true], ['Median rank', 'median_rank', x => fmt.num(x, 1), false], ['With an answer', 'answered', fmt.int, true]].map(([l, k, f, up]) => h('tr', h('th', { scope: 'row' }, l), cell(s.a[k], s.b[k], f, up))))),
          h('div.al-bar3', { role: 'img', 'aria-label': `${s.better} better, ${s.same} same, ${s.worse} worse` }, [['good', s.better], ['', s.same], ['badt', s.worse]].map(([c, n]) => n ? h('i', { class: c, style: { flexGrow: n } }) : null)),
          h('div.row.small', h('span', icon('check', 12), ` ${fmt.int(s.better)} better`), h('span.mut', `${fmt.int(s.same)} same`), h('span', icon('x', 12), ` ${fmt.int(s.worse)} worse`))) })));
      }
      function rowsPanel(d) {
        const out = x => x.rank > x.universe, rk = x => !x ? DASH : out(x) ? (x.status === 'ok' ? 'not ranked' : x.status) : '#' + x.rank;
        const all = d.rows.filter(r => r.a || r.b), arms = [...new Set(all.map(r => r.arm))], ps = [...new Set(all.map(r => r.protocol))];
        let arm = arms.includes('magneton') ? 'magneton' : arms[0], p = '', kind = '';
        const t = table({ caption: 'cases', height: '60vh', wrap: true, rows: [], key: r => [r.case_id, r.protocol, r.arm].join('|'), columns: [
          { key: 'case_id', label: 'Case', render: (v, r) => h('div', h('b', r.scenario ? fmt.scen(r.scenario) : r.tag), h('div.xs.dim.wrap-any', r.topo + (r.fidelity === 'high' ? ', high fidelity' : '') + (/^(P|N)-?\d+$/.test(r.tag) ? '' : ', ' + r.tag))) },
          { key: 'protocol', label: 'Input', fmt: v => (PROTO[v] || [v])[0] }, { key: 'arm', label: 'Symptom model', fmt: armName },
          { key: 'a', label: 'Rank A', num: true, sort: v => v && v.rank, render: rk }, { key: 'b', label: 'Rank B', num: true, sort: v => v && v.rank, render: rk },
          { key: 'delta', label: 'Change', sort: v => v, render: (v, r) => v === null ? h('span.dim', 'only one answer') : v < 0 ? pill('done', out(r.a) ? 'now in the ranking' : `${plural(-v, 'place')} up`) : v > 0 ? pill('failed', out(r.b) ? 'no longer in the ranking' : `${plural(v, 'place')} down`) : h('span.dim', 'same') },
          { key: 'x', label: '', sortable: false, render: (v, r) => linkBtn('Show on the map', link(['exp', S.exp, 'analyse'], { case: r.case_id, run: b === RUNNER ? null : b, proto: r.protocol }), { cls: 'sm', icon: 'map' }) }], empty: 'No case in this selection.' });
        const draw_ = () => t.set(all.filter(r => (!arm || r.arm === arm) && (!p || r.protocol === p) && (!kind || (kind === 'better' ? r.delta < 0 : kind === 'worse' ? r.delta > 0 : r.delta !== 0))));
        draw_();
        return panel({ title: 'Case by case', bodyCls: 'flush', actions: [
          arms.length > 1 && seg({ label: 'symptom model', items: [...arms.map(x => ({ value: x, label: armName(x), title: (ARM[x] || ['', ''])[1] })), { value: '', label: 'both models' }], value: arm, onChange: v => { arm = v; draw_() } }),
          ps.length > 1 && seg({ label: 'input', items: [{ value: '', label: 'both inputs' }, ...ps.map(x => ({ value: x, label: (PROTO[x] || [x])[0], title: (PROTO[x] || ['', ''])[1] }))], value: p, onChange: v => { p = v; draw_() } }),
          seg({ label: 'which cases', items: [{ value: '', label: 'all' }, { value: 'diff', label: 'changed' }, { value: 'better', label: 'better' }, { value: 'worse', label: 'worse' }], value: kind, onChange: v => { kind = v; draw_() } })], body: t });
      }
      function codePanel(d) {
        const oa = d.a.options || {}, ob = d.b.options || {}, all = !!(d.a.code_md5 && d.b.code_md5);      /* only runs of this page list all their options */
        const opts = [...new Set([...Object.keys(oa), ...Object.keys(ob)])].filter(k => k !== 'symptom_model_extra' && !same(oa[k], ob[k]) && (all || (k in oa && k in ob)));
        const vb = row((runs.find(x => x.run === b) || {}).version), act = h('div.row'), mark = () => fill(act, vb && (S.list.active === vb.name ? pill('algo', `new runs use ${title(vb.name)}`) : btn(`Use ${title(vb.name)} for new runs`, async () => { await use(vb.name); mark() }, { cls: 'pri', icon: 'check' })));
        mark();
        return panel({ title: 'What differs between A and B', body: h('div.stack', kv([['Version', `${d.a.version ? title(d.a.version) : DASH} and ${d.b.version ? title(d.b.version) : DASH}`], ['Options', opts.length ? h('div.chips', opts.map(k => h('span.chip.mono', `${k}: ${raw(oa[k])} → ${raw(ob[k])}`))) : 'the same'], ['Code', d.code ? (d.code.same ? 'the same' : plural(d.code.files.length, 'file')) : vb && !vb.builtin ? btn(`See the changes of ${vb.name}`, () => choose(vb.name, 'review'), { cls: 'sm', icon: 'eye' }) : 'no record: the built-in answer of the run and the runs of the first dashboard keep no copy of their code']]),
          d.code && d.code.files.map(f => fold([h('span.mono.small.wrap-any', f.path), fileChange(f)], diffView(unifiedRows(f.diff)))),
          act) });
      }
    }

    /* ---------------------------------------------------------------- start */
    S.exp = params.exp || mem.get('algo.exp', null); S.path = params.file || null;
    await load();
    S.v = params.v && row(params.v) ? params.v : mem.get('algo.v', null) && row(mem.get('algo.v')) ? mem.get('algo.v') : S.list.active;
    if (params.v && !row(params.v)) toast(`There is no version ${params.v}. ${title(S.v)} is shown.`, 'warn');
    if (S.v !== S.list.active) await load();
    if (draftsOf(S.v).length) toast(`${plural(draftsOf(S.v).length, 'file')} with text that is not saved yet ${draftsOf(S.v).length === 1 ? 'is' : 'are'} back on this page.`, 'info');
    loadExps().then(() => frame()).catch(() => { /* the views run and compare show the error */ });
    frame();
    await show(VIEWS[params.view] ? params.view : S.v === BUILTIN ? 'method' : 'change', { a: params.a, b: params.b });
    return {
      unmount() {
        S.gone = true; S.turn = null;
        if (S.close) S.close();
        if (ed) ed.destroy();
        clearTimeout(S.keep); keepDrafts();
        mem.set('algo.v', S.v); if (S.exp) mem.set('algo.exp', S.exp);
        if (DRAFTS.size) toast(`${plural(DRAFTS.size, 'file')} on the Magneton page ${DRAFTS.size === 1 ? 'has' : 'have'} text that is not saved. It is kept until this browser tab closes.`, 'warn');
      },
    };
  },
};
