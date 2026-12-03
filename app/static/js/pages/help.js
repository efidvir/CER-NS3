/* Help (DESIGN.md 9.8): the documents of the dashboard and of the simulator.
   Address: #/help?page=<guide|design|scenarios|realism|algorithms>&id=<section>
   Left the documents and the contents of the open one, right its text with a search; the guide starts with a glossary. */
import { api, link, fmt } from '../core.js';
import { h, add, fill, btn, icon, note, panel, spinner, fileLink, viewer } from '../ui.js';
import { markdown, finder } from '../parts/markdown.js';

/** id, name, what it answers, file name of the links between the documents */
const DOCS = [
  ['guide', 'Guide', 'start, pages, export, own networks, problems', 'README.md'],
  ['scenarios', 'Faults', 'every scenario: what happens, its alarms, its root cause', 'SCENARIOS.md'],
  ['realism', 'Realism steps', 'what each step of the model changes, and how to switch it', 'REALISM.md'],
  ['algorithms', 'Magneton', 'the algorithms, their input, the scores and their limits', 'ALGORITHMS_AND_EVALUATION.md'],
  ['design', 'Inside the dashboard', 'API, files, how to change and test it', 'DESIGN.md'],
];
/** The words that a reader of the pages needs first: [word, meaning, [link text, page parts, query]] */
const WORDS = [
  ['Magneton', 'The algorithm under test. It reads the alarms of the sites and the service paths and ranks the sites: the first one is the most likely root cause.', ['How it works', 'algorithms', { view: 'method' }]],
  ['ns-3', 'The open network simulator that plays the network second by second. The microwave network, its faults and its alarms are a program on top of it.'],
  ['Root cause, affected', 'The site or link where the fault was placed, as the simulator writes it into truth.json: the amber diamond. Affected sites (amber ring) and links only feel it.'],
  ['R-x, N-x', 'The numbers of the scenarios, for example R-1, a fade on a hop, and N-1, a cut of the management tree. Fault strings and files use the code ids P-1 to P-29: R-1 is P-1.', ['All scenarios', 'help', { page: 'scenarios', id: '2' }]],
  ['BASE (no fault)', 'The same network with the same seed and background and without the fault. Every other case is compared with it.'],
  ['Fault-caused', 'An alarm of a fault case that its BASE does not have. Everything else is background: fades, chronic faults, nuisance alarms.'],
  ['Window', 'One of the two inputs: Magneton reads every alarm of the analysis window without knowing when the fault began, as an operator would.'],
  ['Onset', 'The other input: only the alarms of the 15 minutes after the start of the fault. It uses the known start, which nobody has in the field. It is usually easier, and worse for faults that act later than 15 minutes or whose alarms reach the management system later.'],
  ['Place, top 1', 'The place of the true root cause in the ranking. Top 1 is the share of cases in which it stands first; top 3 and top 10 count in the same way. "Not ranked": Magneton does not name it at all.'],
  ['NMS', 'The network management system that collects the alarms. An alarm can reach it minutes after the equipment raised it.'],
  ['Insight', "Ceragon's management data. The simulator's result is written as such an export, and a translator turns the export into Magneton's input, as it would with a real one."],
  ['Management tree', 'The paths on which the NMS reaches every site, from the core outwards. When a site of a path fails, the NMS loses the sites behind it.'],
  ['ACM', 'Adaptive coding and modulation: with a worse signal the radio steps down to a more robust profile and carries less traffic.'],
  ['ATPC', 'Automatic transmit power control: the transmitter lowers its power in good weather. That is why the measured level is below the designed level at full power.'],
  ['XPIC', 'Cross polarisation interference cancelling: two carriers share one frequency on crossed polarisations. When one fails, the other loses the help too.'],
  ['Fluid or packet level', 'Low fidelity calculates traffic as flows and takes minutes. High fidelity sends packets through ns-3 devices, queues and TCP and takes many times longer, about 60 times with 70 sites; only the Ethernet counters differ.', ['High fidelity', 'help', { page: 'guide', id: '7' }]],
  ['Out of routing', 'Routing does not use this link now. The radio can be up (R-19, R-26), and a failed radio stays in routing until the dead interval has passed.'],
];
const glossary = () => panel({ title: 'Words on the pages', cls: 'hp-words', body: h('dl', WORDS.map(([w, t, l]) => h('div', h('dt', w), h('dd', t, l && [' ', h('a', { href: link(l[1], l[2]) }, l[0])])))) });

/** "../unified_sim/report/common.py" seen from docs/REALISM.md -> "unified_sim/report/common.py"; null outside of the root */
function resolve(from, href) {
  const out = from.split('/').slice(0, -1);
  for (const p of href.split('/')) if (p === '..') { if (!out.length) return null; out.pop() } else if (p && p !== '.') out.push(p);
  return out.join('/');
}

export default {
  id: 'help', title: 'Help',
  async mount(el, { params }) {
    const page = (DOCS.find(d => d[0] === params.page) || DOCS[0])[0], me = DOCS.find(d => d[0] === page);
    el.classList.add('pg-help', 'fill');
    const toc = h('nav.hp-toc', { 'aria-label': 'contents of this document' }), text = h('article.hp-text', { tabindex: -1 }, spinner('reading the document')), bar = h('div.hp-bar');
    const side = h('aside.hp-side', h('nav.hp-docs', { 'aria-label': 'documents' }, DOCS.map(([id, name, says]) => h('a', { href: link('help', { page: id }), 'aria-current': id === page ? 'page' : null }, h('b', name), h('small', says)))), toc);
    el.append(side, h('section.hp-main', bar, text));
    let d;
    try { d = await api.get('docs', { page }) } catch (e) {
      fill(bar, h('h2', me[1]));
      fill(text, page === 'guide' && glossary(), note('warn', h('p', e.message), h('div.row', btn('Try again', () => dispatchEvent(new HashChangeEvent('hashchange')), { icon: 'refresh' }))));
      return {};
    }

    /* ---------- the text, its links, the contents */
    const files = [];                                                              /* links to files of the shipped code, checked below */
    const toLink = (href, label) => {
      const [path, hash] = href.split('#');
      if (!path) return h('a', { href: link('help', { page, id: hash }), onclick: e => { if (e.ctrlKey || e.metaKey || e.shiftKey) return; e.preventDefault(); open(hash, true) } }, label);
      const at = d.root ? resolve(d.file, path) : path, doc = DOCS.find(x => at === (d.root ? 'docs/' : '') + x[3]);
      if (doc) return h('a', { href: link('help', { page: doc[0], id: hash }) }, label);
      if (!d.root || !at) return null;
      const a = h('button.hp-file', { type: 'button', title: 'show ' + at, onclick: () => viewer(d.root, at) }, label);
      files.push([a, at]);
      return a;
    };
    const { el: doc, heads } = markdown(d.text, { sections: d.sections, link: toLink });
    const extra = h('div'), items = heads.filter(x => x.level > 1 && x.level < 4).map(x => [x, h('a', { href: link('help', { page, id: x.id }), class: 'l' + x.level, title: x.title, onclick: e => { if (e.ctrlKey || e.metaKey || e.shiftKey) return; e.preventDefault(); open(x.id, true) } }, x.title)]);
    fill(toc, items.map(x => x[1]));
    fill(text, extra, page === 'guide' && glossary(), doc);
    checkFiles();
    /** A file that this image does not hold is named and cannot be opened. */
    async function checkFiles() {
      const dirs = new Map();
      for (const [a, at] of files) {
        const dir = at.split('/').slice(0, -1).join('/');
        if (!dirs.has(dir)) dirs.set(dir, api.get('ls', { root: d.root, path: dir }).then(l => new Set(l.map(f => f.name)), () => new Set()));
        if (!(await dirs.get(dir)).has(at.split('/').pop())) a.replaceWith(h('span', { title: 'this file is not part of the image' }, ...a.childNodes, h('span.dim', ` (${at}, not in this image)`)));
      }
    }

    /* ---------- places in the document */
    const find = id => heads.find(x => x.id === id) || heads.find(x => x.slug === id) || heads.find(x => x.id.toLowerCase() === String(id).toLowerCase());
    let turn = 0;
    /** Goes to a section.  What is no heading, such as the realism step 2.4, is asked from the server and stands above the text. */
    async function open(id, push) {
      const my = ++turn, x = id && find(id);
      if (push) history.pushState(null, '', link('help', { page, id }));
      fill(extra);
      if (x) { x.el.scrollIntoView({ block: 'start' }); x.el.focus({ preventScroll: true }); return spy() }
      if (!id) return;
      try {
        const s = await api.get('docs', { page, id });
        if (my !== turn) return;
        const same = heads.find(y => y.title === s.title);
        if (same) { same.el.scrollIntoView({ block: 'start' }); return spy() }
        fill(extra, panel({ title: s.title, cls: 'hot', body: markdown(s.text.replace(/^#.*/, ''), { link: toLink }).el }));
        checkFiles();
      } catch (e) { if (my === turn) fill(extra, note('warn', h('p', e.message))) }
      text.scrollTop = 0;
    }
    /** marks the section at the top of the window in the contents */
    let was = null;
    const spy = () => {
      const top = text.getBoundingClientRect().top + 60;
      let now = null;
      for (const it of items) { if (it[0].el.getBoundingClientRect().top > top) break; now = it }
      if (now === was) return;
      if (was) was[1].removeAttribute('aria-current');
      was = now;
      if (now) { now[1].setAttribute('aria-current', 'true'); now[1].scrollIntoView({ block: 'nearest' }) }
    };
    let asked = 0;
    text.addEventListener('scroll', () => { if (!asked) asked = requestAnimationFrame(() => { asked = 0; spy() }) });

    /* ---------- search */
    const f = finder(text), count = h('span.small.num.nowrap.mut', { 'aria-live': 'polite' }), say = (i, n) => { count.textContent = n === null ? '' : n ? `${fmt.int(i)} of ${fmt.int(n)}` : 'no match' };
    let n = null, timer = 0;
    const step = s => { if (n) say(f.go(s), n) };
    const search = () => { const t = q.value.trim(); n = t.length < 2 ? (f.clear(), null) : f.find(t); if (n) step(1); else say(0, n) };
    const q = h('input', { type: 'search', placeholder: 'search in this document', 'aria-label': 'search in this document', oninput: () => { clearTimeout(timer); timer = setTimeout(search, 180) }, onkeydown: e => {
      if (e.key === 'Enter') { e.preventDefault(); step(e.shiftKey ? -1 : 1) } else if (e.key === 'Escape') { q.value = ''; search() }
    } });
    add(bar, h('h2.ell', { title: d.title }, d.title), h('span.sp'), count, btn('', () => step(-1), { cls: 'sm icon', icon: 'back', label: 'previous match' }), btn('', () => step(1), { cls: 'sm icon', icon: 'next', label: 'next match' }), h('div.hp-find', icon('search', 14), q),
      d.root ? fileLink({ root: d.root, path: d.file, label: 'file' }) : btn('Save', () => { const a = h('a', { href: URL.createObjectURL(new Blob([d.text], { type: 'text/markdown' })), download: me[3] }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000) }, { cls: 'sm', icon: 'down', title: 'save this document as ' + me[3] }));
    const onKey = e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f' && !document.querySelector('#layers .modal, #layers .drawer')) { e.preventDefault(); q.focus(); q.select() } };
    addEventListener('keydown', onKey);
    requestAnimationFrame(() => params.id ? open(params.id) : spy());
    return { unmount() { removeEventListener('keydown', onKey); clearTimeout(timer) } };
  },
};
