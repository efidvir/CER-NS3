#!/usr/bin/env python3
"""Diagnostic: dump the Magneton spectrum for one case.

Not part of the runner -- a lens for understanding why a case is
degenerate. ``python -m magneton_runner._inspect_spectrum outputs/P-02 --tau 0.5``
"""
from __future__ import annotations

import argparse

from .adapters.magneton import (_activity_matrix, _components_from_vpns,
                                _conflicts, _error_vector)
from .cases import discover
from .hitting_sets import reduce_rows
from .symptom_model import SymptomModel


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('case')
    ap.add_argument('--tau', type=float, default=0.5)
    args = ap.parse_args()

    case = discover(args.case)[0]
    data = case.load()
    names = case.node_names()
    components, idx = _components_from_vpns(data.get('SD') or {})
    activity = _activity_matrix(data.get('SD') or {}, idx, len(components))
    error, evidence, stats = _error_vector(data.get('OBS') or [], components, idx,
                                          SymptomModel())

    print(f'case {case.case_id}  components(on-path) {len(components)}  '
          f'COMPS {len(data.get("COMPS") or [])}')
    print(f'symptom accounting: {stats}')

    nonzero = [(error[idx[c]], c) for c in components if error[idx[c]] > 0]
    nonzero.sort(reverse=True)
    print(f'\ncomponents with error > 0: {len(nonzero)}')
    for err, c in nonzero:
        codes = sorted({str(e["type"]) for e in evidence[c]})
        row = [components[j] for j, on in enumerate(activity[idx[c]]) if on]
        print(f'  {names.get(c, c):<10} id={c:<5} error={err:.3f} '
              f'upstream_row={len(row):<3} codes={codes}')

    conflicts = _conflicts(activity, error, 'threshold', args.tau)
    reduced = reduce_rows(conflicts)
    print(f'\nconflicts at tau={args.tau}: {len(conflicts)} raw, {len(reduced)} after '
          f'superset reduction')
    for row in reduced:
        print(f'  size {len(row):<3} {sorted(components[j] for j in row)[:12]}'
              f'{" ..." if len(row) > 12 else ""}')

    if reduced:
        shared = set.intersection(*[set(r) for r in reduced])
        print(f'\ncomponents present in EVERY conflict (cardinality-1 diagnoses): '
              f'{sorted(components[j] for j in shared)}')
        counts: dict[int, int] = {}
        for row in reduced:
            for j in row:
                counts[j] = counts.get(j, 0) + 1
        top = sorted(counts.items(), key=lambda kv: -kv[1])[:8]
        print('most-shared components (component: conflicts hit):')
        for j, n in top:
            print(f'  {names.get(components[j], components[j]):<10} '
                  f'id={components[j]:<5} hits {n}/{len(reduced)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
