/* The frame around the sections: numbered heads that open and close, the spine on the left with their state, the search over
   all arguments and "Only changed".  It adds P.openSection(id), P.openField(key) and P.fix(problem).
   sectionFrame(P, sections) -> {spine, body, tools, filter(), mark(section, problems, changed)}; keepFocus(root, draw) */
import { mem } from '../../core.js';
import { h, fill, icon, note, tip } from '../../ui.js';

const label = x => x.tagName + (x.getAttribute('aria-label') || x.textContent);
/** Runs a drawing function and gives the cursor back to the same control, which it finds by label or text. */
export function keepFocus(root, draw) {
  const a = document.activeElement, was = root.contains(a) && a !== root ? label(a) : null;
  draw();
  if (!was || root.contains(document.activeElement)) return;
  const b = [...root.querySelectorAll('button, input, select, [tabindex]')].find(x => label(x) === was && x.offsetParent);
  if (b) b.focus({ preventScroll: true });
}

export function sectionFrame(P, sections) {
  const open = new Set(mem.get('setup.open', ['network', 'faults'])), frames = new Map(), none = h('div', { hidden: true }), found = h('span.dim.small.num');
  const spine = h('nav.spine', { 'aria-label': 'sections of the form' }), scroll = h('div.sections', { tabindex: -1 });
  let q = '', only = false, last = null;

  const draw = () => {
    for (const s of sections) {
      const x = frames.get(s.id), on = q || only ? x.hit : open.has(s.id);
      x.el.hidden = !x.hit; x.item.disabled = !x.hit; x.body.hidden = !on; x.sum.hidden = !!on;
      x.head.setAttribute('aria-expanded', String(!!on));
    }
  };
  const keep = () => { mem.set('setup.open', [...open]); draw() };
  /** the glowing places on the map belong to the section Faults; work in another one ends them */
  const leave = id => { if (id !== 'faults') P.endPreview() };
  sections.forEach((s, i) => {
    const id = 'sec-' + s.id, no = String(i + 1), sum = h('span.sum.ell'), marks = h('span.marks');
    const toggle = () => { if (q || only) return; open.has(s.id) ? open.delete(s.id) : open.add(s.id); last = open.has(s.id) ? s.id : null; leave(s.id); keep(); spy() };
    const head = h('button.sec-head', { type: 'button', 'aria-controls': id, onclick: toggle }, h('span.no', no), h('span.t', s.title), sum, marks), body = h('div.body', { id }, s.el);
    const el = h('section.panel.sec', { dataset: { sec: s.id } }, h('h2', head), body), item = h('button.sp', { type: 'button', title: s.title, onclick: () => P.openSection(s.id) }, h('i.node', no), h('span', s.title));
    frames.set(s.id, { el, head, body, sum, marks, item, hit: true });
    scroll.append(el); spine.append(item);
  });
  spine.append(h('button.sp.tomap', { type: 'button', title: 'to the map', 'aria-label': 'to the map', onclick: () => P.stage.reveal(true) }, h('i.node', icon('map', 12)), h('span', 'Map')));

  /* ---------------------------------------------------------------- search */
  function filter() {
    const withFields = sections.filter(s => s.fields), all = withFields.flatMap(s => s.fields()).filter(f => P.shown(f.arg)).length;
    let n = 0;
    for (const s of sections) { const hits = s.filter(q, only); frames.get(s.id).hit = !!hits; if (s.fields) n += +hits }
    found.textContent = q || only ? `${n} of ${all}` : '';
    none.hidden = sections.some(s => frames.get(s.id).hit);
    if (!none.hidden) fill(none, note('info', only ? 'Every argument has its default value.' : `No argument, fault or network contains "${q}".`));
    draw();
  }
  const search = h('input', { type: 'search', placeholder: 'search arguments, faults', 'aria-label': 'search all arguments, faults and steps', oninput: () => { q = search.value.trim().toLowerCase(); filter() } });
  const box = h('input', { type: 'checkbox', 'aria-label': 'only changed arguments', onchange: () => { only = box.checked; filter() } });
  const clear = () => { if (!q && !only) return; q = ''; only = false; search.value = ''; box.checked = false; filter() };

  /* ---------------------------------------------------------------- opening a section, a field, a problem */
  P.openSection = id => { leave(id); clear(); open.add(id); last = id; keep(); const x = frames.get(id); x.el.scrollIntoView({ block: 'start', behavior: 'smooth' }); x.head.focus({ preventScroll: true }) };
  P.openField = key => {
    const s = sections.find(x => x.fields && x.fields().some(f => f.arg.key === key));
    if (!s) return;
    leave(s.id); clear(); open.add(s.id); last = s.id; keep();
    const f = s.fields().find(x => x.arg.key === key);
    for (const p of s.parts) if (p.x.fields.includes(f)) p.x.open(f);
    f.el.scrollIntoView({ block: 'center' });
    f.focus();
    f.el.classList.remove('blink'); void f.el.offsetWidth; f.el.classList.add('blink');
  };
  P.fix = p => { if (p.sec) { clear(); open.add(p.sec); last = p.sec; keep() } p.focus() };

  /** the current one of the spine: the section opened last while it is in view, else the one at the top of the scrolled form */
  const spy = () => {
    const box = scroll.getBoundingClientRect(), at = s => frames.get(s.id).el.getBoundingClientRect(), seen = sections.filter(s => !frames.get(s.id).el.hidden), mine = seen.find(s => s.id === last);
    const cur = mine && at(mine).top < box.bottom - 60 && at(mine).bottom > box.top + 60 ? mine : seen.filter(s => at(s).top <= box.top + 60).pop() || seen[0];
    for (const s of sections) frames.get(s.id).item.toggleAttribute('aria-current', s === cur);
  };
  scroll.addEventListener('scroll', spy, { passive: true });
  requestAnimationFrame(spy);

  return {
    spine, body: [none, scroll], filter,
    tools: [h('div.find', icon('search', 14), search), tip(h('label.switch.small', box, 'Only changed'), 'shows the arguments that differ from their default'), found],
    mark(s, problems, changed) {
      const x = frames.get(s.id), bad = problems.some(p => p.level === 'fail');
      x.sum.textContent = x.sum.title = s.summary();
      fill(x.marks, problems.length > 0 && h('span.badge', { class: bad ? 'bad' : 'warn', title: problems.map(p => p.text).join('\n') }, icon(bad ? 'x' : 'warn', 10), String(problems.length)),
        changed > 0 && h('span.badge.mod', `${changed} changed`));
      x.item.className = 'sp' + (bad ? ' bad' : problems.length ? ' warn' : changed ? ' mod' : '');
      x.item.title = [s.title, problems.length && `${problems.length} to look at`, changed && `${changed} changed`].filter(Boolean).join(', ');
    },
  };
}
