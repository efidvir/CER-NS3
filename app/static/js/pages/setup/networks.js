/* Section Network: one or several topologies from the sets of this image.  A click on a row takes this network alone, the
   boxes collect several; with several chosen, a click shows the network on the map and leaves the choice as it is. */
import { fmt, mem, DASH } from '../../core.js';
import { h, fill, btn, icon, seg, table } from '../../ui.js';
import { keepFocus } from './frame.js';

const SIZES = [{ value: '', label: 'Any size' }, { value: '0-100', label: 'to 100' }, { value: '101-250', label: 'to 250' }, { value: '251-99999', label: 'larger', title: 'more than 250 sites' }];
const WORDS = 'network topology sites links place';

export function networkSection(P) {
  let set = (P.s.topos[0] || '').split('/')[0] || mem.get('setup.set', ''), q = '', size = '', rows = [], sig = '', at = null;
  if (set !== '*' && !P.sets.some(s => s.id === set)) set = P.sets[0].id;
  const sites = k => (P.topos.get(k) || {}).sites || 0, has = (r, t) => `${r.name} ${r.where}`.toLowerCase().includes(t);

  const toggle = (k, on) => { const s = new Set(P.s.topos); on ? s.add(k) : s.delete(k); P.setTopos([...s], on ? k : null) };
  const take = r => P.s.topos.length > 1 ? P.show(r.key) : P.setTopos([r.key], r.key);
  const tbl = table({
    caption: 'networks', height: 252, rows: [], key: r => r.key, onRow: take, empty: 'No network fits the filter.', sort: { key: 'sites' },
    columns: [
      { key: 'on', label: '', sortable: false, width: '28px', render: (v, r) => h('input', {
        type: 'checkbox', checked: P.s.topos.includes(r.key), dataset: { k: r.key }, 'aria-label': 'add ' + r.name, onchange: e => toggle(r.key, e.target.checked) }) },
      { key: 'name', label: 'Network', render: v => h('span.mono.ell.name', { title: v }, v) }, { key: 'sites', label: 'Sites', num: true, fmt: fmt.int },
      { key: 'links', label: 'Links', num: true, fmt: fmt.int }, { key: 'where', label: 'Place', render: v => v || DASH }],
  });
  const chips = h('div.chips'), about = h('p.dim.small'), hint = h('span.dim.small');
  const all = btn('', () => P.setTopos([...new Set([...P.s.topos, ...rows.map(r => r.key)])]), { cls: 'sm', title: 'adds every network of the list below' });
  const search = h('input', { type: 'search', placeholder: 'name or place', 'aria-label': 'search the networks', oninput: () => { q = search.value.trim().toLowerCase(); draw() } });
  const sel = h('select', { 'aria-label': 'set of networks', onchange: () => { set = sel.value; mem.set('setup.set', set); draw() } },
    P.sets.map(s => h('option', { value: s.id, selected: s.id === set }, `${s.title} (${s.n})`)), P.sets.length > 1 && h('option', { value: '*', selected: set === '*' }, `All sets (${fmt.int(P.topos.size)})`));

  /** the list itself: after a change of set, size or search */
  function draw() {
    const [a, b] = size ? size.split('-').map(Number) : [0, Infinity], s = P.sets.find(x => x.id === set);
    rows = [...P.topos.values()].filter(r => (set === '*' || r.set === set) && r.sites >= a && r.sites <= b && (!q || has(r, q)));
    about.textContent = s ? s.note : 'Every set of this image and of the attached topology folder.';
    all.textContent = `Add all ${fmt.int(rows.length)}`; all.disabled = !rows.length;
    tbl.set(rows);
    marks(true);
  }
  const chip = k => h('span.chip.x', { class: k === P.view.topo && P.s.topos.length > 1 ? 'on' : '' },
    h('button.pick', { type: 'button', title: 'show on the map', onclick: () => P.show(k) }, fmt.topo(k)),
    h('button', { type: 'button', 'aria-label': 'remove ' + fmt.topo(k), onclick: () => toggle(k, false) }, icon('x', 11)));
  /** when the map shows another network, its row comes into the view of the list */
  const reveal = () => {
    if (!el.isConnected || at === P.view.topo) return;
    at = P.view.topo;
    const i = tbl.rows().findIndex(r => r.key === P.view.topo), y = 29 * i;          // the height of a row in ui.js
    if (i >= 0 && (y < tbl.scrollTop || y > tbl.scrollTop + tbl.clientHeight - 60)) tbl.scrollTop = y - 60;
  };
  /** what depends on the choice only */
  function marks(force) {
    const t = P.s.topos, now = JSON.stringify([t, P.view.topo]);
    if (now === sig && !force) return;
    sig = el.isConnected ? now : '';
    keepFocus(el, () => {
      for (const c of tbl.querySelectorAll('input[data-k]')) c.checked = t.includes(c.dataset.k);
      tbl.select(P.view.topo || undefined);
      fill(chips, t.slice(0, 12).map(chip), t.length > 12 && h('span.dim.small', `and ${t.length - 12} more`), !t.length && h('span.dim.small', 'No network chosen yet.'));
    });
    reveal();
    hint.textContent = t.length > 1 ? 'A click on a row shows the network; the boxes add and remove.' : 'A click takes one network; tick boxes to take several.';
  }
  const el = h('div.stack', chips, h('div.netbar', sel, search), about,
    h('div.row', seg({ items: SIZES, value: size, label: 'number of sites', onChange: v => { size = v; draw() } }), h('span.sp'), all, btn('Clear', () => P.setTopos([]), { cls: 'sm' })), tbl, hint);
  draw();

  return {
    id: 'network', title: 'Network', el, refresh: () => marks(false), changed: () => 0,
    summary() { const t = P.s.topos; return !t.length ? 'none' : `${t.length === 1 ? fmt.topo(t[0]) : `${t.length} networks`}, ${fmt.int(t.reduce((a, k) => a + sites(k), 0))} sites` },
    problems() {
      const gone = P.s.topos.filter(k => !P.topos.has(k)), out = [];
      if (!P.s.topos.length) out.push({ level: 'fail', text: 'Choose at least one network.', focus: () => search.focus() });
      const names = gone.slice(0, 2).map(fmt.topo).join(', ') + (gone.length > 2 ? ` and ${gone.length - 2} more` : ''), first = () => { const b = chips.querySelector('button'); if (b) b.focus() };
      if (gone.length) out.push({ level: 'fail', text: `${names}: not in this image. Remove ${gone.length > 1 ? 'them' : 'it'}.`, focus: first });
      return out;
    },
    filter: (t, only) => !only && (!t || WORDS.includes(t) || [...P.topos.values()].some(r => has(r, t))),
  };
}
