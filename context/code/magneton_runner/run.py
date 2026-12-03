#!/usr/bin/env python3
"""Run one algorithm over a set of cases and write the common result files.

Examples
--------
List what is available::

    python -m magneton_runner.run --list

Score the Magneton diagnoser on one simulated scenario::

    python -m magneton_runner.run --algorithm magneton --cases outputs/P-02

Reproduce the vendored behaviour, including its failures::

    python -m magneton_runner.run --algorithm magneton --variant as-vendored --cases outputs/P-02

Admit graded fuzzy errors as conflicts instead of only saturated ones::

    python -m magneton_runner.run --algorithm magneton --cases outputs/P-01 \\
        --set conflict_gate=threshold --set tau=0.4

Score an algorithm that lives outside this repository::

    python -m magneton_runner.run --algorithm C:/work/my_rca.py:MyRCA --cases outputs/P-02
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import cases as case_discovery
from . import registry
from .repo import COMPARISON_OUT


def _coerce(value: str) -> Any:
    """Parse a ``--set key=value`` payload into a scalar."""
    low = value.strip().lower()
    if low in ('true', 'false'):
        return low == 'true'
    if low in ('none', 'null'):
        return None
    for cast in (int, float):
        try:
            return cast(value)
        except ValueError:
            pass
    return value


def _slug(case_id: str) -> str:
    return case_id.replace('/', '__').replace('\\', '__')


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__.split('\n')[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__[__doc__.index('Examples'):])
    ap.add_argument('--list', action='store_true',
                    help='list registered algorithms and exit')
    ap.add_argument('--algorithm', help='registry name, or "module:Class" / "file.py:Class" '
                                       'for an algorithm outside this package')
    ap.add_argument('--variant', help="algorithm variant (default: the algorithm's own)")
    ap.add_argument('--set', dest='options', action='append', default=[], metavar='KEY=VALUE',
                    help='algorithm option; repeatable')
    ap.add_argument('--cases', nargs='+', default=[],
                    help='algorithm_input.json files, scenario directories, or trees to search')
    ap.add_argument('--domain', choices=('sim', 'real'),
                    help='override domain inference for the given cases')
    ap.add_argument('--limit', type=int, help='score at most this many cases')
    ap.add_argument('--out', help=f'output directory (default: {COMPARISON_OUT}/<domain>)')
    ap.add_argument('--quiet', action='store_true', help='only print the final summary')
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.list:
        print('registered algorithms:')
        for name in registry.available():
            cls = registry.get(name)
            summary = (cls.__doc__ or '').strip().splitlines()[0] if cls.__doc__ else ''
            print(f'  {name:<14} variants={list(cls.VARIANTS)}')
            if summary:
                print(f'  {"":<14} {summary}')
        print('\nAn external algorithm needs no registration: pass '
              '--algorithm path/to/file.py:ClassName')
        return 0

    if not args.algorithm:
        print('error: --algorithm is required (or use --list)', file=sys.stderr)
        return 2
    if not args.cases:
        print('error: --cases is required', file=sys.stderr)
        return 2

    options: dict[str, Any] = {}
    for item in args.options:
        if '=' not in item:
            print(f'error: --set expects KEY=VALUE, got {item!r}', file=sys.stderr)
            return 2
        key, _, value = item.partition('=')
        options[key.strip()] = _coerce(value)

    discovered = []
    for spec in args.cases:
        discovered.extend(case_discovery.discover(spec, domain=args.domain))
    # De-duplicate while preserving order; overlapping --cases specs are easy
    # to produce by accident and would otherwise double-count.
    seen: set[Path] = set()
    selected = []
    for case in discovered:
        if case.input_path in seen:
            continue
        seen.add(case.input_path)
        selected.append(case)
    if args.limit:
        selected = selected[:args.limit]

    try:
        algo = registry.build(args.algorithm, variant=args.variant, **options)
    except (KeyError, ValueError, TypeError, ImportError, FileNotFoundError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

    domains = {c.domain for c in selected}
    out_root = Path(args.out) if args.out else COMPARISON_OUT / (
        domains.pop() if len(domains) == 1 else 'mixed')
    out_dir = out_root / f'{algo.name}__{algo.variant}'
    out_dir.mkdir(parents=True, exist_ok=True)

    if not args.quiet:
        print(f'{algo.name} [{algo.variant}] over {len(selected)} case(s) -> {out_dir}')
        if options:
            print(f'  options: {options}')

    train_started = time.perf_counter()
    algo.prepare(selected)
    algo.train_runtime_s = round(time.perf_counter() - train_started, 3)

    results = []
    by_status: dict[str, int] = {}
    for case in selected:
        result = algo.run(case)
        result.write(out_dir / 'per_case' / f'{_slug(case.case_id)}.json')
        results.append(result)
        by_status[result.status] = by_status.get(result.status, 0) + 1
        if not args.quiet:
            top = result.ranking[0] if result.ranking else None
            head = f'{top.name}({top.score:.3f})' if top else '-'
            print(f'  {case.case_id:<28} {result.status:<10} top={head:<22} '
                  f'{result.runtime_s:>7.2f}s  {result.notes}')

    index = {
        'algorithm': algo.name,
        'variant': algo.variant,
        'options': options,
        'n_cases': len(results),
        'by_status': dict(sorted(by_status.items())),
        'train_runtime_s': algo.train_runtime_s,
        'total_runtime_s': round(sum(r.runtime_s for r in results), 3),
        'cases': [{'case_id': r.case_id, 'status': r.status, 'runtime_s': r.runtime_s,
                   'top': r.ranking[0].name if r.ranking else None,
                   'universe_size': r.universe_size, 'scorable_size': r.scorable_size}
                  for r in results],
    }
    index_path = out_dir / 'index.json'
    index_path.write_text(json.dumps(index, indent=1), encoding='utf-8')
    print(f'\n{len(results)} case(s): {index["by_status"]}  -> {index_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
