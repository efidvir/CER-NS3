/* Markdown of the shipped documents as DOM nodes: headings, paragraphs, lists, tables, quotes, code with a copy button, links.
   Nothing of the text is ever read as HTML.  Styles: css/page-help.css, every rule below .md-doc. */
import { h, btn, toast } from '../ui.js';

/** The id that GitHub gives a heading: "5. Live trace and `sim_wrap.py`" -> "5-live-trace-and-sim_wrappy" */
export const slug = text => text.replace(/[`*]/g, '').trim().toLowerCase().replace(/[^\p{L}\p{N}_\- ]/gu, '').replace(/ /g, '-');

/* ---------------------------------------------------------------- words inside a line */
const INLINE = /(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)|\*\*([\s\S]+?)\*\*|(?<![\w*/])\*([^\s*](?:[^*]*[^\s*])?)\*(?![\w*])|\[((?:[^[\]]|\[[^\]]*\])*)\]\(([^\s()]*(?:\([^()]*\)[^\s()]*)*)\)|<(https?:[^\s>]+)>|\\([\\`*_{}[\]()#+.!|<>-])/g;
/** Text with code, bold, italics, links and escapes as a list of nodes and texts; link(href, label nodes) draws a link. */
function inline(text, link) {
  const out = [];
  let at = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > at) out.push(text.slice(at, m.index));
    at = m.index + m[0].length;
    if (m[1]) out.push(h('code', m[2]));
    else if (m[3] !== undefined) out.push(h('b', inline(m[3], link)));
    else if (m[4] !== undefined) out.push(h('em', inline(m[4], link)));
    else if (m[6] !== undefined) out.push(link(m[6], inline(m[5], link)));
    else out.push(m[7] ? link(m[7], null) : m[8]);
  }
  out.push(text.slice(at));
  return out.filter(x => x !== '');
}
/** A link that this page cannot follow: its words and its address as text. */
const asText = (href, label) => h('span', label, label && ' ', h('span.mono.dim.wrap-any', label ? `(${href})` : href));

async function copy(text) {
  try { await navigator.clipboard.writeText(text) } catch (e) { throw Error('The browser does not allow copying. Select the text and press Ctrl+C.') }
  toast('Copied.', 'ok', 1800);
}

/* ---------------------------------------------------------------- blocks */
const FENCE = /^(\s*)(```+|~~~+)\s*(\S*)/, ITEM = /^(\s*)([-*+]|\d+[.)])(\s+)(.*)/, RULE = /^\s*([-*_])(?:\s*\1){2,}\s*$/, HEAD = /^(#{1,6})\s+(.*?)\s*#*$/;
const startsBlock = l => FENCE.test(l) || HEAD.test(l) || ITEM.test(l) || l.startsWith('|') || l.startsWith('>') || RULE.test(l);
/** cells of a table row; a bar inside of code, or written as "\|", belongs to the cell */
const cells = l => l.trim().replace(/`[^`]*`/g, c => c.replace(/\?\|/g, '\|')).replace(/^\|/, '').replace(/(?<!\\)\|$/, '').split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, '|'));

/** Draws a document.  sections: the headings of GET docs in their order, their ids are kept.  link(href, label) returns a node, or
    null when the page has no place for it; then the address stands there as text.
    Returns {el, heads: [{el, id, slug, title, level}]} */
export function markdown(text, { sections = [], link = () => null } = {}) {
  const heads = [], to = (href, label) => (href[0] === '#' || !/^[a-z]+:/i.test(href) ? link(href, label) : null) || asText(href, label), words = t => inline(t, to);
  function blocks(lines, box) {
    for (let i = 0; i < lines.length;) {
      const l = lines[i];
      let m;
      if (!l.trim()) { i++; continue }
      if ((m = FENCE.exec(l))) {
        const code = [], pad = m[1].length;
        for (i++; i < lines.length && !lines[i].trim().startsWith(m[2]); i++) code.push(lines[i].slice(Math.min(pad, /^\s*/.exec(lines[i])[0].length)));
        i++;
        const t = code.join('\n');
        box.append(h('div.md-code', h('pre', { tabindex: 0, 'aria-label': m[3] ? `${m[3]} code` : 'code' }, t), btn('', () => copy(t), { cls: 'sm icon', icon: 'copy', label: 'copy this code', title: 'copy' })));
      } else if ((m = HEAD.exec(l))) {
        const s = sections[heads.length] || {}, name = m[2].replace(/[`*]/g, ''), el = h('h' + Math.min(6, m[1].length), { tabindex: -1 }, words(m[2]));
        heads.push({ el, id: s.id || slug(m[2]), slug: slug(m[2]), title: s.title || name, level: m[1].length });
        el.dataset.id = heads[heads.length - 1].id;
        box.append(el);
        i++;
      } else if (l.startsWith('|')) {
        const rows = [];
        for (; i < lines.length && lines[i].startsWith('|'); i++) rows.push(lines[i]);
        const ruled = rows[1] && /^[|\s:-]+$/.test(rows[1]), right = ruled ? cells(rows[1]).map(c => /^-+:$/.test(c)) : [], row = (r, tag) => h('tr', cells(r).map((c, k) => h(tag, { class: right[k] ? 'n' : null }, words(c))));
        const top = ruled && cells(rows[0]).some(c => c) ? h('thead', row(rows[0], 'th')) : null;
        box.append(h('div.tw', { tabindex: 0, role: 'region', 'aria-label': 'table' }, h('table.t', top, h('tbody', rows.slice(ruled ? 2 : 0).map(r => row(r, 'td'))))));
      } else if (l.startsWith('>')) {
        const q = [];
        for (; i < lines.length && lines[i].startsWith('>'); i++) q.push(lines[i].replace(/^> ?/, ''));
        box.append(blocks(q, h('blockquote')));
      } else if (RULE.test(l)) { box.append(h('hr')); i++ }
      else if ((m = ITEM.exec(l))) {
        const deep = m[1].length, ordered = /\d/.test(m[2]), list = h(ordered ? 'ol' : 'ul', ordered && parseInt(m[2]) !== 1 ? { start: parseInt(m[2]) } : null);
        while (i < lines.length && (m = ITEM.exec(lines[i])) && m[1].length <= deep + 1 && m[1].length >= deep && /\d/.test(m[2]) === ordered) {
          const body = [m[4]], pad = m[1].length + m[2].length + Math.min(4, m[3].length);
          /* what belongs to the point: deeper lines, and a sentence that goes on without an indent */
          for (i++; i < lines.length; i++) {
            const x = lines[i], own = /^\s*/.exec(x)[0].length;
            if (!x.trim()) { if (lines[i + 1] !== undefined && /^\s*/.exec(lines[i + 1])[0].length >= pad && lines[i + 1].trim()) { body.push(''); continue } break }
            if (own >= Math.min(pad, deep + 2)) body.push(x.slice(Math.min(own, pad))); else if (lines[i - 1].trim() && !startsBlock(x)) body.push(x); else break;
          }
          while (i < lines.length && !lines[i].trim() && ITEM.test(lines[i + 1] || '') && ITEM.exec(lines[i + 1])[1].length === deep) i++;
          const li = blocks(body, h('li')), p = li.firstChild;
          if (p && p.nodeName === 'P') p.replaceWith(...p.childNodes);              // a point is one line, not a paragraph
          list.append(li);
        }
        box.append(list);
      } else {
        const p = [l.trim()];
        for (i++; i < lines.length && lines[i].trim() && !startsBlock(lines[i]); i++) p.push(lines[i].trim());
        box.append(h('p', words(p.join(' '))));
      }
    }
    return box;
  }
  const el = h('div.md-doc');
  blocks(String(text).split(/\r?\n/), el);
  return { el, heads };
}

/* ---------------------------------------------------------------- search in the drawn text */
/** Marks every place of a text in an element.  Returns {n, go(step) -> place from 1, clear()} */
export function finder(el) {
  let hits = [], at = -1;
  const clear = () => { for (const m of hits) { const p = m.parentNode; if (!p) continue; m.replaceWith(...m.childNodes); p.normalize() } hits = []; at = -1 };
  const go = step => {
    if (!hits.length) return 0;
    if (at >= 0) hits[at].classList.remove('now');
    at = at < 0 ? 0 : (at + step + hits.length) % hits.length;
    hits[at].classList.add('now');
    hits[at].scrollIntoView({ block: 'center' });
    return at + 1;
  };
  return {
    clear, go,
    find(text) {
      clear();
      const want = text.trim().toLowerCase();
      if (want.length < 2) return 0;
      const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), list = [];
      while (walk.nextNode()) if (walk.currentNode.data.toLowerCase().includes(want)) list.push(walk.currentNode);
      for (const t of list) {
        const s = t.data, low = s.toLowerCase(), out = [];
        let p = 0;
        for (let i = low.indexOf(want); i >= 0; i = low.indexOf(want, i + want.length)) { const m = h('mark', s.slice(i, i + want.length)); hits.push(m); out.push(s.slice(p, i), m); p = i + want.length }
        out.push(s.slice(p));
        t.replaceWith(...out.filter(x => x !== ''));
      }
      return hits.length;
    },
  };
}
