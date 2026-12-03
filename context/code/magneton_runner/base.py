#!/usr/bin/env python3
"""The interface an algorithm must implement to run here.

Adding an algorithm means writing one subclass of :class:`RCAAlgorithm`.
Nothing else in the package changes -- see ``magneton_runner/registry.py``.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .schema import AlgorithmResult


@dataclass
class Case:
    """One scoring unit: an ``algorithm_input.json`` plus its identity.

    Deliberately label-free.  Ground truth is loaded separately by
    ``magneton_runner.labels`` and never reaches an algorithm.
    """

    case_id: str
    input_path: Path
    #: ``sim`` or ``real`` -- affects which algorithm configuration is
    #: valid, not the input contract, which is identical.
    domain: str = 'sim'
    universe: str = 'device'
    meta: dict[str, Any] = field(default_factory=dict)

    _cached: dict[str, Any] | None = field(default=None, repr=False, compare=False)

    def load(self) -> dict[str, Any]:
        """Parse and memoize the input contract."""
        if self._cached is None:
            self._cached = json.loads(Path(self.input_path).read_text(encoding='utf-8'))
        return self._cached

    def node_names(self) -> dict[int, str]:
        """``id -> name`` from ``COMPS``.

        A NOC engineer must see ``R1S001``, not ``217``, so every
        algorithm renders names through this rather than inventing its own
        mapping.
        """
        out: dict[int, str] = {}
        for comp in self.load().get('COMPS', []):
            try:
                out[int(comp['id'])] = str(comp.get('name') or comp['id'])
            except (KeyError, TypeError, ValueError):
                continue
        return out


class RCAAlgorithm(ABC):
    """Base class for every algorithm the runner scores.

    Contract:

    * ``name`` is the registry key used on the command line.
    * ``VARIANTS`` lists selectable behaviours.  Use a variant whenever a
      change alters published semantics, so the original stays
      reproducible instead of being silently replaced.
    * ``prepare`` is the training hook.  Inference-only algorithms leave it
      alone; the base implementation does nothing and reports zero training
      cost, which is recorded rather than folded into inference time.
    * ``run`` must not raise.  Convert failure into a result with
      ``status='crashed'`` and a note -- a crash is an outcome that belongs
      in the denominator, not an excluded case.
    """

    #: Registry key.  Set by subclasses.
    name: str = ''
    VARIANTS: tuple[str, ...] = ('default',)
    DEFAULT_VARIANT: str = 'default'
    #: True when ``prepare`` fits on case labels.  The benchmark then feeds
    #: it the training split only.  Unsupervised preparation stays False and
    #: receives the cases that will actually be scored.
    uses_case_labels: bool = False

    def __init__(self, variant: str | None = None, **options: Any) -> None:
        variant = variant or self.DEFAULT_VARIANT
        if variant not in self.VARIANTS:
            raise ValueError(f'{self.name}: unknown variant {variant!r}; '
                             f'expected one of {self.VARIANTS}')
        self.variant = variant
        self.options = options
        self.train_runtime_s = 0.0

    # -- optional hooks ---------------------------------------------------

    def prepare(self, cases: list[Case]) -> None:
        """Fit whatever must be fitted before scoring.

        Called once with every case that will be scored, so a trained
        algorithm can group by topology or network.  Implementations must
        respect the train/score separation the protocol requires: never fit
        on a case's own labels, and on real data honour the held-out split.
        """

    def describe(self) -> dict[str, Any]:
        """Provenance recorded next to every result."""
        return {'algorithm': self.name, 'variant': self.variant, 'options': dict(self.options)}

    # -- required ---------------------------------------------------------

    @abstractmethod
    def run(self, case: Case) -> AlgorithmResult:
        """Score one case.  Must not raise."""

    # -- helper for subclasses -------------------------------------------

    def _result(self, case: Case, **kwargs: Any) -> AlgorithmResult:
        kwargs.setdefault('candidate_universe', case.universe)
        kwargs.setdefault('train_runtime_s', self.train_runtime_s)
        kwargs.setdefault('options', dict(self.options))
        return AlgorithmResult(algorithm=self.name, variant=self.variant,
                               case_id=case.case_id, **kwargs)
