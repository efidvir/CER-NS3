/* The grid of sketches above the map when several networks are chosen: every card shows the network with its planned faults and
   says which ones get an automatic target.  A click shows the network on the map.
   sketchGrid(P, {truth(key, graph), shown()}) -> {el, refresh, destroy}; the graphs are read when a card comes into view. */
import { fmt } from '../../core.js';
import { h, fill, panel } from '../../ui.js';
import { sketch } from '../../map.js';

const AT_ONCE = 3;

export function sketchGrid(P, { truth, shown }) {
  const box = h('div.sketches', { role: 'group', 'aria-label': 'chosen networks' }), el = panel({ cls: 'many', bodyCls: 'scroll', body: box }), cards = new Map(), wait = [];
  let busy = 0;
  const next = () => {
    while (busy < AT_ONCE && wait.length) {
      const c = wait.shift();
      if (!c.el.isConnected) continue;
      busy++;
      P.graph(c.key).then(g => { c.graph = g; draw(c) }).catch(e => fill(c.pic, h('span.dim.xs', e.message))).finally(() => { busy--; next() });
    }
  };
  const eye = new IntersectionObserver(list => {
    for (const e of list) { const c = e.isIntersecting && [...cards.values()].find(x => x.el === e.target); if (c && !c.asked) { c.asked = true; wait.push(c) } }
    next();
  }, { root: el.bodyEl, rootMargin: '120px' });

  function draw(c) {
    const own = P.s.cases.filter(x => x.topo === c.key), auto = P.s.scenarios, sig = JSON.stringify([own.map(x => x.faults.map(f => f.id + f.target)), auto, !!c.graph]);
    c.el.setAttribute('aria-pressed', String(c.key === shown()));
    if (sig === c.sig) return;
    c.sig = sig;
    if (c.graph) try { sketch(c.canvas, c.graph, { faults: truth(c.key, c.graph) }) } catch (e) { console.error(e) }       // the links and sites are drawn by then
    fill(c.chips, own.flatMap(x => x.faults).slice(0, 4).map(f => h('span.chip.fa', `${P.label(f.id)} ${f.target}`)),
      auto.length > 0 && h('span.chip', { title: `automatic targets: ${auto.map(P.label).join(', ')}. Their places are chosen when the case list is built.` }, `${auto.length === 1 ? P.label(auto[0]) : auto.length} automatic`));
  }
  function card(key) {
    const t = P.topos.get(key) || {}, name = fmt.topo(key), c = { key, canvas: h('canvas', { role: 'img', 'aria-label': `sketch of ${name}` }), chips: h('span.chips') };
    c.pic = h('span.pic', c.canvas);
    c.el = h('button.sk', { type: 'button', title: `${name}: show on the map`, onclick: () => P.show(key) }, c.pic,
      h('span.txt', h('span.ell.mono', name), h('span.dim.xs.ell', `${fmt.int(t.sites)} sites${t.where ? ', ' + t.where : ''}`), c.chips));
    box.append(c.el);
    eye.observe(c.el);
    return c;
  }
  return {
    el,
    refresh() {
      const keys = P.s.topos;
      el.hidden = keys.length < 2;
      if (el.hidden) return;
      for (const [k, c] of cards) if (!keys.includes(k)) { eye.unobserve(c.el); c.el.remove(); cards.delete(k) }
      for (const k of keys) { if (!cards.has(k)) cards.set(k, card(k)); draw(cards.get(k)) }
    },
    destroy() { eye.disconnect(); wait.length = 0 },
  };
}
