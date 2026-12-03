/* Storyboard of a case: the fault, its first alarm, its widest effect and the answer of Magneton as four captions on the map.
   It moves the time and the alarm set of the page, plays by itself on request, and saves the four pictures as one PNG. */
import { fmt, state } from '../../core.js';
import { h, fill, btn, toast } from '../../ui.js';
import { clockSpan, dur, faultTitle, judge, paramText, place, plural, protoTitle, rootSites, runTitle } from './words.js';

/** seconds for one caption while it plays */
const PAGE_S = 5;

/** map = mapView(), stop() ends the player of the time bar.  Returns {open, close, ready, destroy} */
export function storyboard(s, map, { stop }) {
  const box = h('div.an-board', { hidden: true, role: 'group', 'aria-label': 'storyboard' });
  let pages = [], at = 0, timer = 0, before = null;
  const ready = () => !!(s.data && s.replay && s.graph && s.canFault() && (s.data.truth || []).length && s.data.magneton.length);

  /* ---------- the four pages: {head, text, show(), pulse: sites, kind of the pulse} */
  function write() {
    const d = s.data, f = [...d.truth].sort((a, b) => a.t0 - b.t0)[0], [t0, t1] = d.times.fault, r = s.replay, own = r.r.alarms.filter(a => a[5] === 1 && a[0] >= t0);
    const first = own.reduce((z, a) => !z || a[0] < z[0] ? a : z, null), m = s.answer(), j = judge(m, d.label, d.truth, d.times);
    /* the widest effect: most affected sites out of reach (the background makes others); without any, most fault-caused alarms at once */
    const hit = new Set(d.truth.flatMap(t => t.affected_nodes || [])), times = [...new Set([...(r.r.reach || []).filter(x => hit.has(x[0])).map(x => x[1]), ...own.map(a => a[0])])].filter(t => t >= t0 && t < t1).sort((a, b) => a - b), step = Math.ceil(times.length / 400);
    const width = t => { const st = r.state(t); return [st.dark ? [...st.dark].filter(n => hit.has(n)).length : 0, r.at(t, true).n] };
    let peak = null;
    for (const t of times.filter((_, i) => i % step === 0)) { const w = width(t); if (!peak || w[0] > peak.w[0] || (w[0] === peak.w[0] && w[1] > peak.w[1])) peak = { t, w } }
    const time = t => () => { s.setFault(true); s.setTime('at', t) };
    return [
      { head: 'The fault', text: `${fmt.clock(f.t0)}  ${faultTitle(f)} at ${place(f.target, s.graph)}${paramText(f) ? ', ' + paramText(f) : ''}. ${d.truth.length > 1 ? `It is the first of ${d.truth.length} faults. ` : ''}${clockSpan(f.t0, f.t1)}.`, show: time(f.t0), pulse: rootSites(f), kind: 'fault' },
      first ? { head: 'The first alarm', text: `${fmt.clock(first[0])}  ${first[0] - t0 < 1 ? 'At once' : dur(first[0] - t0) + ' later'}: "${r.r.key_info[first[4]].title}" at ${s.nodeName(first[2])}.`, show: time(first[0]), pulse: [first[2]], kind: 'alarm' }
        : { head: 'No alarm', text: 'The fault raises no alarm. It shows in the traffic and radio series only.', show: time(t0) },
      peak ? { head: 'The widest effect', text: `${fmt.clock(peak.t)}  ${peak.w[0] ? plural(peak.w[0], 'affected site') + ' out of reach of the management, ' : ''}${plural(peak.w[1], 'fault-caused alarm')} active.`, show: time(peak.t) }
        : { head: 'The widest effect', text: 'No site was out of reach and no fault-caused alarm was active during the fault.', show: time(t0) },
      { head: "Magneton's answer", text: !m ? 'Magneton has not run on this case.' : `${m.ranking.length ? `${m.ranking[0].name} on the first place` : 'No site named'}. ${j.word}: ${j.text.replace(/\.$/, '')}. (${runTitle(m.run)}, ${protoTitle(m.protocol)})`,
        show: () => s.setTime('input'), pulse: m ? m.ranking.slice(0, 1).map(x => x.node) : [], kind: 'rank' }];
  }

  function show(i) {
    at = i;
    const p = pages[i];
    p.show();
    for (const node of p.pulse || []) if (node !== null) map.net.map.pulse({ node, kind: p.kind });
    draw();
  }
  function draw() {
    const p = pages[at], focus = box.contains(document.activeElement) ? document.activeElement.dataset.k : null;
    const b = (k, text, fn, o) => { const x = btn(text, fn, { cls: 'sm', ...o }); x.dataset.k = k; return x };
    fill(box, h('div.an-btxt', { 'aria-live': 'polite' }, h('b', `${at + 1} of ${pages.length}  ${p.head}`), h('span', p.text)),
      h('div.row', b('back', 'Back', () => { pause(); show(at - 1) }, { icon: 'back', disabled: !at }), b('next', 'Next', () => { pause(); show(at + 1) }, { icon: 'next', disabled: at === pages.length - 1 }),
        b('play', timer ? 'Pause' : 'Play', () => timer ? (pause(), draw()) : play(), { icon: timer ? 'pause' : 'play' }), b('save', 'Save as PNG', save, { icon: 'down', title: 'the four pictures with their captions in one file' }),
        h('span.sp'), b('close', '', close, { cls: 'sm ghost icon', icon: 'x', label: 'close the storyboard' })));
    const f = focus && box.querySelector(`[data-k="${focus}"]`);
    if (f) (f.disabled ? box.querySelector('[data-k="play"]') : f).focus();
  }
  const pause = () => { clearInterval(timer); timer = 0 };
  function play() {
    pause();
    timer = setInterval(() => { if (at < pages.length - 1) show(at + 1); else { pause(); draw() } }, PAGE_S * 1000);
    show(at === pages.length - 1 ? 0 : at);
  }

  /* ---------- the four pictures in one */
  async function save() {
    pause();
    const here = at, pics = [];
    for (let i = 0; i < pages.length; i++) {
      show(i);
      for (let k = 0; k < 40 && s.mode === 'input' && !s.input(); k++) await new Promise(ok => setTimeout(ok, 250));      // the input file is read
      await new Promise(ok => setTimeout(ok, 700));
      pics.push(await createImageBitmap(await map.net.map.toBlob({ legend: false })));
    }
    show(here);
    /* the head of the map can wrap, so the pictures can differ in height */
    const w = pics[0].width, k = w / map.net.map.W, band = Math.round(74 * k), head = Math.round(46 * k), gap = Math.round(10 * k), ph = Math.max(...pics.map(p => p.height)) + band;
    const c = h('canvas', { width: 2 * w + 3 * gap, height: head + 2 * (ph + gap) + Math.round(24 * k) }), x = c.getContext('2d'), css = getComputedStyle(document.documentElement), col = t => css.getPropertyValue(t).trim();
    const text = (t, px, y, size, color, weight = 400, wide = w - 2 * gap) => {
      x.font = `${weight} ${size * k}px ${col('--f-head')}`; x.fillStyle = col(color); x.textBaseline = 'top';
      let l = '', line = 0;
      for (const word of t.split(' ')) { if (l && x.measureText(l + ' ' + word).width > wide) { x.fillText(l, px, y + line++ * size * 1.3 * k); l = word } else l = l ? l + ' ' + word : word }
      x.fillText(l, px, y + line * size * 1.3 * k);
    };
    x.fillStyle = col('--bg'); x.fillRect(0, 0, c.width, c.height);
    text(`${state.name}: ${s.cid}`, gap, 14 * k, 17, '--ink', 600, c.width);
    pics.forEach((pic, i) => {
      const px = gap + (i % 2) * (w + gap), py = head + (i >> 1) * (ph + gap);
      x.fillStyle = col('--panel'); x.fillRect(px, py, w, ph);
      x.drawImage(pic, px, py + band);
      text(`${i + 1}  ${pages[i].head}`, px + gap, py + 8 * k, 15, '--ink', 600);
      text(pages[i].text, px + gap, py + 29 * k, 12.5, '--ink-2');
    });
    /* one legend for all four */
    let lx = gap;
    for (const [color, t] of [['--truth', 'true root cause'], ['--affected', 'affected by the fault'], ['--algo', "Magneton's ranking"], ['--crit', 'critical'], ['--major', 'major'], ['--minor', 'minor'], ['--sev-warning', 'warning'], ['--sev-none', 'alarms without severity']]) {
      const y = c.height - 24 * k;
      x.fillStyle = col(color); x.beginPath(); x.arc(lx + 5 * k, y + 8 * k, 4.5 * k, 0, 7); x.fill();
      text(t, lx + 14 * k, y, 12.5, '--ink-2', 400, c.width);
      lx += 14 * k + x.measureText(t).width + 18 * k;
    }
    const url = URL.createObjectURL(await new Promise(ok => c.toBlob(ok, 'image/png'))), a = h('a', { href: url, download: `storyboard_${state.name}_${s.cid.split('/').slice(1).join('_')}.png` });
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    toast('The storyboard is saved as PNG.', 'ok', 3000);
  }

  function open() {
    if (!ready()) return;
    stop();
    if (!box.isConnected) map.net.el.bodyEl.append(box);
    before = before || { mode: s.mode, t: s.t, fault: s.fault };
    pages = write();
    box.hidden = false;
    for (const l of ['truth', 'ranks', 'alarms']) if (!map.net.layer(l)) map.net.setLayer(l, true);
    const ids = new Set([...s.data.label.root_nodes, ...s.data.truth.flatMap(t => t.affected_nodes || []), ...((s.answer() || { ranking: [] }).ranking.slice(0, 3).map(r => r.node).filter(n => n !== null))]);
    s.select(null);
    if (ids.size) map.net.map.fit([...ids].map(node => ({ node })), { animate: false });
    show(0);
    box.querySelector('[data-k="next"]').focus();
  }
  /** back to the time and the alarm set that were shown before */
  function close() {
    pause();
    if (box.hidden) return;
    box.hidden = true;
    if (before && s.data) { s.setFault(before.fault); s.setTime(before.mode, before.t) }
    before = null;
  }
  box.addEventListener('keydown', e => {
    const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (d && pages[at + d]) { e.preventDefault(); pause(); show(at + d) } else if (e.key === 'Escape') { e.preventDefault(); close() }
  });
  return { open, close, ready, destroy() { pause(); box.remove() } };
}
