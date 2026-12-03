/* Everything about one scenario in a drawer: what happens, the alarms to expect, the true root cause, where it can be placed,
   its parameters, and its section of the shipped documentation.  Also the groups of scenarios and the icons of target kinds. */
import { api, fmt, DASH } from '../../core.js';
import { h, fill, btn, drawer, fileLink, icon, note, pill, spinner, table } from '../../ui.js';

/* ---------------------------------------------------------------- words for groups and target kinds */
const KIND = { node: ['antenna', 'site'], link: ['wave', 'link'], carrier: ['layers', 'carrier'], group: ['box', 'group'] };
const kindOf = t => KIND[t] || ['target', t];
const GROUPS = [
  ['one-element', 'One element', 'one hop, one radio unit, one port or one function of a site'], ['site', 'Site', 'a whole site goes dark'],
  ['traffic/control', 'Traffic and control', 'a data, control or management fault with clean radio'], ['network-wide', 'Network-wide', 'one root with many dependents'],
  ['silent', 'Silent', 'no alarm: only the PM shows it'], ['no-fault', 'No fault', 'no root cause, the case is not scored']];
/** Scenarios in their groups; a group the list above does not know comes last under its own name. */
export function grouped(scens) {
  const known = GROUPS.map(g => g[0]), more = [...new Set(scens.map(s => s.group))].filter(g => !known.includes(g)).map(g => [g, g || 'Other', '']);
  return [...GROUPS, ...more].map(([id, title, text]) => ({ id, title, text, items: scens.filter(s => s.group === id) })).filter(g => g.items.length);
}
export const kinds = s => h('span.kinds', { title: 'placed on: ' + s.targets.map(t => kindOf(t)[1]).join(', ') }, s.targets.map(t => icon(kindOf(t)[0], 12)));

/* ---------------------------------------------------------------- the few Markdown forms of the shipped documents, as nodes */
const CODE = '`';
const piece = x => x[0] === CODE ? h('code', x.slice(1, -1)) : x.startsWith('**') ? h('b', x.slice(2, -2)) : x[0] === '[' && x.includes('](') ? x.slice(1, x.indexOf('](')) : x;
const inline = t => t.split(/(`[^`]+`|[*]{2}[^*]+[*]{2}|\[[^\]]+\]\([^)]+\))/).filter(Boolean).map(piece);
const cells = l => l.trim().replace(/^[|]|[|]$/g, '').split('|').map(c => c.trim());
function markdown(text) {
  const root = h('div.md'), lists = [];
  let para = null, rows = null;
  for (const l of text.split(/\r?\n/)) {
    const li = /^(\s*)- (.*)/.exec(l);
    if (!l.startsWith('|')) rows = null;
    if (!l.trim()) { para = null; continue }
    if (l.startsWith('|')) {
      para = null; lists.length = 0;
      if (/^[|][-| :]+$/.test(l)) continue;
      const head = !rows;
      if (head) { rows = h('tbody'); root.append(h('div.tw', h('table.t', rows))) }
      rows.append(h('tr', cells(l).map(c => h(head ? 'th' : 'td', inline(c)))));
    } else if (li) {
      const d = Math.floor(li[1].length / 2);
      lists.length = Math.min(lists.length, d + 1);
      if (lists.length <= d) { const ul = h('ul'), up = lists[lists.length - 1]; (up ? up.lastElementChild || up : root).append(ul); lists.push(ul) }
      para = h('li', inline(li[2]));
      lists[lists.length - 1].append(para);
    } else if (para && !l.startsWith('#')) para.append(' ', ...inline(l.trim()));       // the paragraph or the point goes on
    else {
      lists.length = 0;
      para = l.startsWith('#') ? null : h('p', inline(l.trim()));
      root.append(para || h('h4', inline(l.replace(/^#+\s*/, ''))));
    }
  }
  return root;
}
/** A section of a shipped document (GET docs) as a block: title, link to the file, text. */
export function docBlock(page, id) {
  const el = h('div.stack', spinner('reading the documentation'));
  api.get('docs', { page, id }).then(d => fill(el, h('div.row', h('h4', { style: { flex: 1 } }, d.title), fileLink({ root: d.root, path: d.file, label: d.file })), markdown(d.text.replace(/^#.*/, ''))))
    .catch(e => fill(el, note('warn', 'The documentation cannot be shown: ' + e.message)));
  return el;
}

/* ---------------------------------------------------------------- the drawer */
const range = p => (p.choices || []).length ? p.choices.map(c => c.value === '' ? 'unset' : c.value).join(', ') : p.type === 'bool' ? 'on, off' : p.min === null || p.min === undefined ? 'any'
  : `${fmt.num(p.min, 3)} to ${p.max === null || p.max === undefined ? 'any' : fmt.num(p.max, 3)}`;
const paramTable = s => s.params.length ? table({ caption: 'parameters of ' + s.label, wrap: true, rows: s.params, key: p => p.name, columns: [
  { key: 'name', label: 'Parameter', render: v => h('code', v) },
  { key: 'default', label: 'Default', render: (v, p) => v === null || v === '' ? 'unset' : String(v) === '-1' ? 'drawn' : `${v}${p.unit ? ' ' + p.unit : ''}` },
  { key: 'min', label: 'Values', sortable: false, render: (v, p) => range(p) },
  { key: 'help', label: 'Meaning', sortable: false, render: v => h('span.mut', v || DASH) }] }) : h('p.dim', 'This scenario has no parameters.');

/** actions: [{text, icon, cls, run}] close the drawer and run. */
export function guide(s, actions = []) {
  const part = (title, ...body) => h('section.stack', h('h3', title), body), quiet = !(s.signature || []).length;
  const tools = actions.length ? actions.map(a => btn(a.text, () => { d.close(); a.run() }, { cls: a.cls, icon: a.icon })) : null;
  const d = drawer({ title: `${s.label}  ${s.title}`, width: 660, actions: tools, body: h('div.stack.lg.pg-setup',
    h('div.row', h('span.chip', (GROUPS.find(g => g[0] === s.group) || [0, s.group])[1]), s.targets.map(t => h('span.chip', icon(kindOf(t)[0], 12), kindOf(t)[1])),
      h('span.chip.mono', s.id), s.needs_realism && h('span.chip', 'realism model only')),
    part('What happens', h('p', s.mechanism || `The catalogue has no text yet. The simulator calls it: ${s.text || s.title}.`)),
    part('Alarms to expect', quiet ? h('div.row', pill('info', 'silent'), h('span.mut', 'The fault raises no alarm by itself; the PM carries it.'))
      : h('div.chips', s.signature.map(x => h('span.chip', icon('bolt', 11), x))), s.signature_note && h('p.mut.small', s.signature_note)),
    part('True root cause', h('div.row.top', pill('truth', 'root'), h('span', { style: { flex: 1 } }, s.root_rule || DASH))),
    part('Where it can be placed', h('p', s.target_rule || DASH)),
    part('Parameters', paramTable(s)),
    part('From the documentation', docBlock('scenarios', s.id))) });
  return d;
}
