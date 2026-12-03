#!/usr/bin/env python3
"""Template for adding an algorithm to the runner.

Copy this file anywhere -- it does not need to live in this repository --
fill in :meth:`MyRCA.run`, and score it::

    python -m magneton_runner.run --algorithm magneton_runner/example_external_algorithm.py:MyRCA \\
        --cases outputs/P-02

Nothing needs to be registered, imported or edited elsewhere. If you would
rather have a short name on the command line, drop the file into
``magneton_runner/adapters/`` and add ``@register('my-rca')`` above the class; it
is then discovered automatically.

The ranker below is deliberately trivial -- it orders devices by how many
alarms they raised. It is a useful sanity floor in its own right, and it shows the three things any adapter has to do: read the contract,
produce a ranking, and never raise.
"""
from __future__ import annotations

from typing import Any

from magneton_runner.base import Case, RCAAlgorithm
from magneton_runner.schema import AlgorithmResult, Candidate


class MyRCA(RCAAlgorithm):
    """Ranks devices by alarm count. Replace with the real algorithm."""

    # Shown by --list and recorded in every result file.
    name = 'example-alarm-count'
    VARIANTS = ('default', 'causal-weighted')
    DEFAULT_VARIANT = 'default'

    def __init__(self, variant: str | None = None, **options: Any) -> None:
        super().__init__(variant, **options)
        # Read your own tunables out of self.options, e.g.
        # self.threshold = float(options.get('threshold', 0.5))

    def prepare(self, cases: list[Case]) -> None:
        """Optional training hook, called once with every case to be scored.

        Inference-only algorithms can delete this. If your algorithm trains,
        respect the protocol: never fit on a case's own labels, and on real
        data honour the held-out split. Training time is recorded separately
        from inference time, so do the work here rather than in ``run``.
        """

    def run(self, case: Case) -> AlgorithmResult:
        """Score one case. Must not raise.

        ``case.load()`` returns the parsed ``algorithm_input.json``:
        ``SD.links``, ``SD.vpns[*].devices``, ``COMPS``, ``OBS[*].symptoms``,
        and on enriched inputs ``DEVICE_KPIS``, ``DEVICE_DEVIATIONS``,
        ``KPI_CORRELATIONS``, ``CORRELATED_NEIGHBOURS`` and
        ``KPI_TEMPORAL_EVENTS``.

        ``root_causes`` is always empty by design -- ground truth reaches
        the scorer, never the algorithm.
        """
        try:
            data = case.load()
            names = case.node_names()

            counts: dict[int, int] = {}
            for entry in data.get('OBS') or []:
                for sym in entry.get('symptoms') or []:
                    loc = sym.get('location')
                    if isinstance(loc, int) and loc in names:
                        counts[loc] = counts.get(loc, 0) + 1

            if not counts:
                return self._result(case, status='degenerate',
                                    universe_size=len(names),
                                    notes='no symptoms at a known device')

            ranking = [
                Candidate(id=node, name=names.get(node, str(node)), score=float(n),
                          evidence={'alarm_count': n})
                for node, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            ]
            return self._result(case, status='ok', ranking=ranking,
                                universe_size=len(names), scorable_size=len(counts),
                                notes=f'{sum(counts.values())} symptoms over '
                                      f'{len(counts)} devices')

        except Exception as exc:
            # A crash is an outcome that belongs in the denominator, so
            # report it rather than letting it abort the batch.
            return self._result(case, status='crashed',
                                notes=f'{type(exc).__name__}: {exc}')
