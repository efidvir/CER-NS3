/* The kept ns-3 log of a case from one simulated second on.  The lines of an ns-3 component begin with "+<seconds>s", in the order
   of time, so a few pages of GET view are enough to find the place in a file of 64 MB. */
import { api, apiUrl, fmt } from '../../core.js';
import { h, btn, codeView, drawer, linkBtn, note, spinner } from '../../ui.js';
import { clock } from './words.js';

const PAGE = 200, PROBE = 60, MANY = 2000;
const time = l => { const m = /^\+(\d+(?:\.\d+)?)s /.exec(l); return m ? +m[1] : null };
const name = path => path.split('/').pop();

/** Opens the lines of root/path from the simulated second t on. */
export function showAt(root, path, t) {
  const d = drawer({ title: `ns-3 log at ${clock(t)}`, width: 1080, body: spinner('looking for this second'), actions: [h('span.dim.small.mono.ell', { style: { marginRight: 'auto' } }, path), linkBtn('Download', apiUrl('raw', { root, path, dl: 1 }), { icon: 'down', download: '' })] });
  const page = (offset, limit = PAGE) => api.get('view', { root, path, offset, limit });
  /** {at: the line, t: its time} of the first line with a time from offset on */
  async function first(offset) {
    for (const n of [PROBE, MANY]) {
      const { lines } = await page(offset, n), i = lines.findIndex(l => time(l) !== null);
      if (i >= 0) return { at: offset + i, t: time(lines[i]) };
    }
    return null;
  }
  async function find() {
    let lo = 0, hi = (await page(0, 1)).total, hit = null;
    while (lo < hi) {
      const mid = (lo + hi) >> 1, x = await first(mid);
      if (!x || x.t >= t) { hi = mid; hit = x || hit } else lo = x.at + 1;
    }
    return { at: hit ? hit.at : lo, t: hit ? hit.t : null };
  }
  async function draw(offset, said) {
    const r = await page(offset), from = fmt.int(offset + 1), to = fmt.int(offset + r.lines.length), move = (label, n, off, o) => btn(label, () => draw(Math.max(0, offset + n)), { cls: 'sm', disabled: off, ...o });
    d.set(h('div.pg-live.nslog', said && note('info', said),
      h('div.row', move('Earlier', -PAGE, !offset, { icon: 'back' }), h('span.small.num', `lines ${from} to ${to} of ${fmt.int(r.total)}`), move('Later', PAGE, !r.more, { icon: 'next', end: true })),
      codeView(r.lines.join('\n'), { from: offset + 1 })));
  }
  (async () => {
    try {
      const x = await find(), late = x.t !== null && x.t - t > 1;
      await draw(Math.max(0, x.at - (x.t === null ? PAGE : 0)), x.t === null ? `The kept log has no line at ${clock(t)} or later. These are its last lines.` : late ? `${name(path)} has no line at ${clock(t)}. The next one is of ${clock(x.t)}: choose a second inside the period of the log.` : '');
    } catch (e) { d.set(note('fail', e.message)) }
  })();
  return d;
}
