#!/usr/bin/env python3
"""Equivalence tests for the two Magneton internals that were reimplemented.

Both reimplementations exist for tractability, not for behaviour, so each
one is pinned against the vendored implementation it replaces:

* :func:`magneton_runner.adapters.magneton._fuzzy_likelihood` against
  ``alg_sfl_based.sfl_based_fuzzy_ranking_function.fuzzy_ranking_function``
  (SymPy).
* :func:`magneton_runner.hitting_sets.enumerate_minimal` against
  ``alg_sfl_based.sfl_based_staccato.staccato``, on inputs small enough for
  the unbounded version to finish.

Run directly (``python -m magneton_runner.tests.test_magneton_internals``) or
under pytest.
"""
from __future__ import annotations

import math
import random

from ..adapters.magneton import _fuzzy_likelihood, _fuzzy_log_likelihood
from ..hitting_sets import enumerate_minimal, is_minimal, reduce_rows
from ..repo import ensure_paths

ensure_paths()

from alg_sfl_based.sfl_based_fuzzy_ranking_function import fuzzy_ranking_function  # noqa: E402
from alg_sfl_based.sfl_based_staccato import staccato  # noqa: E402

TOL = 1e-9


def _spectrum(n_components: int, n_rows: int, seed: int) -> list[list[float]]:
    """A spectrum in the vendored layout: activity row + trailing error."""
    rng = random.Random(seed)
    rows = []
    for _ in range(n_rows):
        row = [1 if rng.random() < 0.45 else 0 for _ in range(n_components)]
        if not any(row):
            row[rng.randrange(n_components)] = 1
        row.append(round(rng.choice([0.0, 0.25, 0.5, 0.75, 1.0]), 4))
        rows.append(row)
    return rows


def _as_rows(spectrum: list[list[float]]) -> list[tuple[list[int], float]]:
    return [([j for j, on in enumerate(r[:-1]) if on], float(r[-1])) for r in spectrum]


def test_fuzzy_likelihood_matches_sympy() -> None:
    """The numeric likelihood reproduces the SymPy gradient ascent."""
    checked = 0
    for seed in range(6):
        spectrum = _spectrum(n_components=6, n_rows=5, seed=seed)
        rows = _as_rows(spectrum)
        diagnoses = [[0], [1], [0, 2], [1, 3], [2, 4, 5]]
        expected = fuzzy_ranking_function(spectrum, diagnoses, 0.5)
        for (diagnosis, reference, _h) in expected:
            got = _fuzzy_likelihood(diagnosis, rows, step=0.5)
            assert abs(got - float(reference)) < TOL, (
                f'seed={seed} diagnosis={diagnosis}: numeric {got!r} != sympy {reference!r}')
            checked += 1
    assert checked == 30, f'expected 30 comparisons, made {checked}'


def test_log_likelihood_is_the_same_objective() -> None:
    """The log form computes ``log`` of the linear form's objective.

    Evaluated at a fixed ``h`` (``step=0`` freezes the ascent at the shared
    starting point) so this pins the arithmetic rather than the optimizer.
    The two ascents legitimately stop at different iterates -- see
    ``_fuzzy_log_likelihood`` -- so equality is asserted where it is claimed:
    on the objective, not on the search.
    """
    checked = 0
    for seed in range(8):
        rows = _as_rows(_spectrum(n_components=6, n_rows=5, seed=seed))
        for d in ([0], [1], [0, 2], [1, 3], [2, 4, 5]):
            lin = _fuzzy_likelihood(d, rows, step=0.0, max_iter=1)
            log = _fuzzy_log_likelihood(d, rows, step=0.0, max_iter=1)
            if lin > 0.0:
                assert abs(log - math.log(lin)) < 1e-9, (
                    f'seed={seed} diagnosis={d}: log {log!r} != log(linear) '
                    f'{math.log(lin)!r}')
            else:
                assert log == float('-inf'), f'seed={seed} diagnosis={d}: {log!r}'
            checked += 1
    assert checked == 40, f'expected 40 comparisons, made {checked}'


def test_log_likelihood_survives_underflow() -> None:
    """Where the linear product underflows to zero, log space still ranks.

    Reproduces the measured failure: enough uncovered rows below one that
    their product is 0.0 in float64, so every diagnosis ties at zero and the
    linear form yields no ranking at all.
    """
    rows: list[tuple[list[int], float]] = [([0], 0.9), ([1], 0.6)]
    rows += [([2 + i], 0.75) for i in range(1400)]  # uncovered by [0] or [1]

    assert _fuzzy_likelihood([0], rows, step=0.5) == 0.0, 'expected underflow'
    assert _fuzzy_likelihood([1], rows, step=0.5) == 0.0, 'expected underflow'

    a = _fuzzy_log_likelihood([0], rows, step=0.5)
    b = _fuzzy_log_likelihood([1], rows, step=0.5)
    assert a > float('-inf') and b > float('-inf'), 'log space underflowed too'
    assert a != b, 'log space failed to separate the two diagnoses'


def test_log_likelihood_zero_on_unexplained_saturated_row() -> None:
    """A refutation must stay a refutation, not become a small number."""
    rows = [([0], 1.0), ([1], 0.5)]
    assert _fuzzy_log_likelihood([1], rows, step=0.5) == float('-inf')
    assert _fuzzy_log_likelihood([0], rows, step=0.5) > float('-inf')


def test_reduce_rows_preserves_hitting_sets() -> None:
    """Dropping superset rows must not change which sets are hitting sets."""
    rows = [{1, 2, 3}, {2, 3}, {2, 3, 4}, {5}, {5}]
    reduced = reduce_rows(rows)
    assert sorted(map(sorted, reduced)) == [[2, 3], [5]]


def test_bounded_enumeration_matches_staccato() -> None:
    """Bounded search agrees with unbounded STACCATO where both are feasible.

    Only sets within the cardinality bound can be compared, so the
    assertion is that the bounded result equals exactly the subset of
    STACCATO's output at or below that bound.
    """
    cases = [
        [[0, 1, 2], [1, 3], [2, 3]],
        [[0], [0, 1], [1, 2, 3]],
        [[0, 1], [2, 3], [4, 5]],
        [[1, 2], [2, 3], [3, 4], [4, 1]],
    ]
    for conflicts in cases:
        reference = {frozenset(int(c) for c in d) for d in staccato(conflicts)}
        bound = max(len(d) for d in reference)
        got = enumerate_minimal(conflicts, max_cardinality=bound, max_sets=10_000)
        assert set(got.sets) == reference, (
            f'{conflicts}: bounded {sorted(map(sorted, got.sets))} != '
            f'staccato {sorted(map(sorted, reference))}')
        for s in got.sets:
            assert is_minimal(s, reduce_rows(conflicts)), f'{s} is not minimal'


def test_forced_singletons_are_in_every_diagnosis() -> None:
    """A singleton conflict names a component nothing else can explain."""
    got = enumerate_minimal([[7], [1, 2], [2, 3]], max_cardinality=3)
    assert got.forced == frozenset({7})
    assert got.sets, 'expected at least one diagnosis'
    assert all(7 in s for s in got.sets)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as exc:
            failed += 1
            print(f'FAIL {fn.__name__}: {exc}')
        else:
            print(f'pass {fn.__name__}')
    print(f'\n{len(tests) - failed}/{len(tests)} passed')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
