#!/usr/bin/env python3
"""Topology-disjoint train/test split.

Supervised isolation learns P(distance | alarm) from labelled fault
locations. A file-level split lets the same topology sit in both sides, so
the test alarms are scored with a model that has already seen that graph's
alarm geography. Splitting on the topology id closes that leak. Every cell
of a topology goes to one side.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from .base import Case


def topology_of(case: Case) -> str:
    return case.case_id.split('/', 1)[0]


def topology_split(cases: list[Case], ratio: float = 0.8, seed: int = 42
                   ) -> tuple[list[Case], list[Case]]:
    """Hold out whole topologies. ``ratio`` is the training share.

    At least one topology stays in each side when there are two or more.
    """
    if not 0 < ratio < 1:
        raise ValueError('ratio must be between 0 and 1')
    groups: dict[str, list[Case]] = {}
    for case in cases:
        groups.setdefault(topology_of(case), []).append(case)
    names = sorted(groups)
    if len(names) < 2:
        raise ValueError('a topology split needs at least two topologies, '
                         f'found {len(names)}')
    rng = random.Random(seed)
    rng.shuffle(names)
    n_train = round(len(names) * ratio)
    n_train = max(1, min(n_train, len(names) - 1))
    train_names = set(names[:n_train])
    train, test = [], []
    for name in sorted(groups):
        (train if name in train_names else test).extend(groups[name])
    return train, test


def dump_split(train: list[Case], test: list[Case], path: str | Path,
               ratio: float, seed: int) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        'seed': seed,
        'ratio': ratio,
        'train_topologies': sorted({topology_of(c) for c in train}),
        'test_topologies': sorted({topology_of(c) for c in test}),
        'train': [c.case_id for c in train],
        'test': [c.case_id for c in test],
    }, indent=1), encoding='utf-8')
    return path


def load_split(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding='utf-8'))
