/* Between the stream and a log console (js/parts/console.js).  An ns-3 log brings thousands of lines a second, more than the
   page can draw and anybody can read.  Lines wait here and go on five times a second while the console is visible.  When too
   many wait, the oldest of them are left out and a line says how many; the log file of the case has them.  The lines of the
   simulator itself and of its start program ([MWU], [sim_wrap]: which part of the ns-3 log is kept) always stay. */
const TURN = 200, PART = 150, FULL = 900, KEEP = 300, HIDDEN = 3000;

/** a line of an ns-3 component, not of a program around it */
const bulk = x => x.src === 'sim' && !/^\[[A-Za-z][\w-]*\] /.test(x.l);

export function lineGate(con) {
  let wait = [], timer = 0, on = false, left = 0;
  const drop = keep => {
    let n = wait.filter(bulk).length - keep;
    if (n <= 0) return;
    left += n;
    wait = wait.filter(x => !bulk(x) || n-- <= 0);
  };
  const turn = () => {
    timer = 0;
    if (!on) { if (wait.length > HIDDEN) drop(KEEP); return }
    if (wait.length > FULL) drop(KEEP);
    if (left) { wait.unshift({ src: 'sim', cid: null, l: `[... ${left.toLocaleString('en-GB')} lines came faster than they can be shown and are left out here; the log file of the case has them]` }); left = 0 }
    const part = wait.splice(0, PART);
    for (let i = 0; i < part.length;) {
      let j = i;
      while (j < part.length && ['src', 'cid', 'tm'].every(k => part[j][k] === part[i][k])) j++;
      con.push(part[i].src, part.slice(i, j).map(x => x.l), part[i].cid, part[i].tm);
      i = j;
    }
    if (wait.length) soon();
  };
  const soon = () => { timer = timer || setTimeout(turn, TURN) };
  return {
    /** tm as in the console: '' for the history of a log */
    push(src, lines, cid, tm) { for (const l of lines) wait.push({ src, l, cid, tm }); soon() },
    /** The console is on the page; lines that waited are shown now. */
    show(v) { on = v; if (v && wait.length) soon() },
    clear() { wait = []; left = 0; con.clear() },
    destroy() { clearTimeout(timer) },
  };
}
