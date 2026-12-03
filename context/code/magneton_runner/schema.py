#!/usr/bin/env python3
"""The common output contract every algorithm must emit.

Metrics are computed from these files alone; ``magneton_runner.metrics`` never
imports an algorithm.  That separation is what makes the scoring
auditable, so keep this module free of algorithm-specific concepts.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

#: A case is scored over exactly one of these universes; top-k across
#: different universes is not comparable.
UNIVERSES = ('device', 'site', 'link')

#: ``ok``        - a usable ranking was produced
#: ``degenerate`` - the algorithm ran but produced no usable ranking
#:                 (e.g. no modelled symptom fired, no conflicts, empty
#:                 diagnosis set).  Counts in the denominator as a miss.
#: ``crashed``   - raised before producing a result.  Also a miss.
#: ``timeout``   - exceeded the per-case budget.  Also a miss.
STATUSES = ('ok', 'degenerate', 'crashed', 'timeout')


@dataclass
class Candidate:
    """One ranked root-cause candidate."""

    id: int
    name: str = ''
    score: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class Diagnosis:
    """A set-valued diagnosis with its probability mass.

    Only set-based diagnosers populate this.  It carries the cardinality
    information that a flat ranking discards, so set-level metrics are
    computed from here rather than from ``ranking``.
    """

    components: list[int]
    names: list[str] = field(default_factory=list)
    probability: float = 0.0


@dataclass
class AlgorithmResult:
    """One algorithm's answer for one case."""

    algorithm: str
    variant: str
    case_id: str
    candidate_universe: str
    status: str = 'ok'
    ranking: list[Candidate] = field(default_factory=list)
    diagnoses: list[Diagnosis] = field(default_factory=list)
    runtime_s: float = 0.0
    train_runtime_s: float = 0.0
    #: Size of the universe the algorithm could actually score, versus the
    #: declared universe.  For path-based diagnosers these differ, and the
    #: gap is a finding rather than a nuisance: it bounds what the
    #: algorithm can localise.
    universe_size: int = 0
    scorable_size: int = 0
    notes: str = ''
    options: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.candidate_universe not in UNIVERSES:
            raise ValueError(f'unknown universe {self.candidate_universe!r}; '
                             f'expected one of {UNIVERSES}')
        if self.status not in STATUSES:
            raise ValueError(f'unknown status {self.status!r}; expected one of {STATUSES}')

    def top(self, k: int = 10) -> list[Candidate]:
        return self.ranking[:k]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=1), encoding='utf-8')
        return path


def read_result(path: str | Path) -> AlgorithmResult:
    d = json.loads(Path(path).read_text(encoding='utf-8'))
    version = d.pop('schema_version', 0)
    if version != SCHEMA_VERSION:
        raise ValueError(f'{path}: schema version {version}, expected {SCHEMA_VERSION}')
    ranking = [Candidate(**c) for c in d.pop('ranking', [])]
    diagnoses = [Diagnosis(**g) for g in d.pop('diagnoses', [])]
    return AlgorithmResult(ranking=ranking, diagnoses=diagnoses, **d)


def ranking_from_diagnoses(diagnoses: list[Diagnosis],
                           names: dict[int, str] | None = None) -> list[Candidate]:
    """Flatten set-valued diagnoses into a node ranking by marginal mass.

    ``score(c) = sum of Pr(d) over all diagnoses d containing c`` -- the
    standard construction for comparing a set-based diagnoser against a
    per-node ranker.  Reported alongside, never instead of, the set
    metrics: a two-component diagnosis naming both endpoints of a broken
    link is arguably a better answer than two separate ranks, and
    flattening alone would hide that.
    """
    names = names or {}
    marginal: dict[int, float] = {}
    support: dict[int, int] = {}
    for g in diagnoses:
        for c in g.components:
            marginal[c] = marginal.get(c, 0.0) + g.probability
            support[c] = support.get(c, 0) + 1
    order = sorted(marginal, key=lambda c: (-marginal[c], c))
    return [Candidate(id=c, name=names.get(c, str(c)), score=marginal[c],
                      evidence={'n_diagnoses': support[c]}) for c in order]
