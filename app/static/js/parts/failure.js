/* What a failed case means and what to do about it, for every page.  The texts of the runner are in launch.py and run_case.py;
   a row has state "failed", stage (the stage that failed) and error ("sim: rc=-9 ..." with the last lines of its log). */
import { h, note } from '../ui.js';

const STAGES = { sim: 'ns-3', writer: 'Insight writer', validate: 'format check', orig_alarms: 'original alarms', translator: 'translator', translator_orig: 'translator 2', archive: 'archive', magneton: 'Magneton' };

/** One or two sentences. */
export function failureText(r) {
  const e = r.error || '', rc = +(/rc=(-?\d+)/.exec(e) || [])[1], limit = /killed after (\d+) s/.exec(e), stage = r.stage || (/^(\w+):/.exec(e) || [])[1];
  if (limit) return `The case reached its time limit of ${limit[1]} s. Run the remaining cases again with a larger limit.`;
  if (rc === -9) return 'The system ended the program, most often because the memory was full. Run fewer cases in parallel.';
  if (rc === -15) return 'The program was stopped from outside.';
  if (rc < 0) return `The program crashed (signal ${-rc}). The trace and the log show how far it came; the same seed gives the same run again.`;
  if (stage === 'sim') return 'The simulator refused its arguments or the fault. The last lines of its log name the reason.';
  if (stage === 'validate') return 'The format check found something that real exports do not have. The log lists it; the setting "Format check" can log it without stopping the case.';
  return stage ? `The stage "${STAGES[stage] || stage}" ended with an error. Its log has the reason.` : 'The case ended with an error.';
}
/** The sentence with the lines of the runner below it; more = further lines or buttons. */
export const failureNote = (r, ...more) => note('fail', h('p', failureText(r)), r.error && h('pre.cmd', r.error.trim()), ...more);
