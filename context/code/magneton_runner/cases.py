#!/usr/bin/env python3
"""Discovery of scoring cases.

A case is just an ``algorithm_input.json`` plus an identity, so anything
that produces the contract can be scored: simulated scenario directories,
or windows of a real network.
"""
from __future__ import annotations

import re
from pathlib import Path

from .base import Case

INPUT_NAME = 'algorithm_input.json'

#: ``algorithm_input_<network>_<date>_<time>.json``
_REAL_RE = re.compile(r'^algorithm_input_(?P<network>[A-Z]{2,4})_(?P<stamp>\d{8}_\d{4})\.json$')


def _sim_case_id(path: Path) -> str:
    """``<scenario-dir>`` qualified by its parent, e.g. ``s001_n1379/P-02``."""
    parent = path.parent
    grand = parent.parent.name
    if re.fullmatch(r'P-\d+|BASELINE', parent.name) and grand:
        return f'{grand}/{parent.name}'
    return parent.name or path.stem


def sim_case(path: str | Path) -> Case:
    """Build a simulated case from a scenario directory or its input file."""
    path = Path(path)
    if path.is_dir():
        path = path / INPUT_NAME
    if not path.is_file():
        raise FileNotFoundError(f'no {INPUT_NAME} at {path}')
    return Case(case_id=_sim_case_id(path), input_path=path, domain='sim',
                universe='device')


def real_case(path: str | Path) -> Case:
    """Build a real-data case from a per-network window input file."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    m = _REAL_RE.match(path.name)
    meta = {}
    if m:
        case_id = f'{m.group("network")}/{m.group("stamp")}'
        meta = {'network': m.group('network'), 'window': m.group('stamp')}
    else:
        case_id = path.stem
    return Case(case_id=case_id, input_path=path, domain='real', universe='site',
                meta=meta)


def discover(spec: str | Path, domain: str | None = None) -> list[Case]:
    """Resolve a path, directory tree or file into cases.

    ``spec`` may be an ``algorithm_input.json``, a scenario directory, or a
    tree to search recursively.  ``domain`` is inferred when not given: a
    file matching the real-window naming convention, or anything under
    a folder ``real_data``, is treated as real.
    """
    path = Path(spec)
    if not path.exists():
        raise FileNotFoundError(f'no such path: {path}')

    def infer(p: Path) -> str:
        if domain:
            return domain
        if _REAL_RE.match(p.name) or 'real_data' in p.parts:
            return 'real'
        return 'sim'

    if path.is_file():
        return [real_case(path) if infer(path) == 'real' else sim_case(path)]

    if (path / INPUT_NAME).is_file():
        return [sim_case(path)]

    cases: list[Case] = []
    for p in sorted(path.rglob(INPUT_NAME)):
        cases.append(sim_case(p))
    for p in sorted(path.glob('algorithm_input_*.json')):
        if _REAL_RE.match(p.name):
            cases.append(real_case(p))
    if not cases:
        raise FileNotFoundError(f'found no algorithm inputs under {path}')
    return cases
