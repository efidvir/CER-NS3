#!/usr/bin/env python3
"""Bounded minimal-hitting-set enumeration for the Magneton diagnoser.

Why this is needed
------------------
``alg_sfl_based/sfl_based_staccato.py`` states its own configuration:

    This version computes _all_ solutions, i.e. lambda = 1, L = infinity.

STACCATO defines those two cutoffs precisely so the search stays tractable,
and the port pins both to "no cutoff".  On a 78-component spectrum with a
handful of conflict rows of a few dozen components each, the number of
minimal hitting sets is astronomical and enumeration does not finish --
observed directly: one simulated scenario ran 11 minutes inside
``staccato()`` without returning.

Three reductions, in order of how much they matter:

*Superset rows are dropped* (:func:`reduce_rows`).  If one conflict is a
subset of another, hitting the smaller always hits the larger, so the
hitting sets of the family are unchanged.  Exact, not a heuristic, and it
matters here because conflict rows are prefixes of shared service paths and
therefore heavily nested.

*Singleton conflicts are forced* (:func:`enumerate_minimal`).  A component
that reports an error while sharing no service path with any upstream
component is its own only explanation, so it appears in *every* diagnosis.
This is STACCATO's ``in_all`` case.  It is common in practice: a spoke at
the origin of its paths has no upstream, so an aggregation-hub outage
produces one forced singleton per affected spoke.  Extracting them first is
what makes the cardinality bound below mean something.

*Cardinality is bounded* over what remains.  The bound applies to the
*free* choices beyond the forced core, so it reads as "how many independent
faults beyond those that are structurally unavoidable", not "how many
components may be named".  Bounding this is a documented deviation from
"all solutions" rather than a different algorithm, and the diagnoses that
survive are the ones the ranking keeps anyway: the vendored driver orders by
cardinality and the adapter ranks only the smallest.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable


@dataclass
class Enumeration:
    """Result of a bounded search."""

    #: Minimal hitting sets found, ordered by cardinality then content.
    sets: list[frozenset[int]] = field(default_factory=list)
    #: Why the search stopped: ``complete`` when the bounded space was
    #: exhausted, otherwise the bound that stopped it.
    reason: str = 'complete'
    #: Components forced into every diagnosis by a singleton conflict.
    forced: frozenset[int] = frozenset()
    #: Conflict rows remaining after reduction and forcing.
    free_rows: int = 0

    def __bool__(self) -> bool:
        return bool(self.sets)


def reduce_rows(rows: Iterable[Iterable[int]]) -> list[frozenset[int]]:
    """Drop duplicate and superset rows. Hitting sets are preserved exactly."""
    unique = {frozenset(r) for r in rows}
    if frozenset() in unique:
        # An empty conflict cannot be hit by anything.
        return [frozenset()]
    ordered = sorted(unique, key=len)
    minimal: list[frozenset[int]] = []
    for row in ordered:
        if not any(kept <= row for kept in minimal):
            minimal.append(row)
    return minimal


def is_minimal(candidate: Iterable[int], rows: list[frozenset[int]]) -> bool:
    """True when every element of ``candidate`` is critical.

    An element is critical if some row is hit by it alone; if none is, that
    element can be dropped and the candidate was not minimal.
    """
    chosen = set(candidate)
    for c in chosen:
        if not any(row & chosen == {c} for row in rows):
            return False
    return True


def enumerate_minimal(conflicts: Iterable[Iterable[int]], *, max_cardinality: int = 3,
                      max_sets: int = 5000, budget_s: float | None = None) -> Enumeration:
    """Minimal hitting sets of ``conflicts``, bounded as described above.

    ``max_cardinality`` bounds the free choices beyond the forced core.
    Branches on the smallest uncovered row and forbids already-tried
    elements at each level, so each set is generated once.
    """
    rows = reduce_rows(conflicts)
    if not rows:
        return Enumeration(reason='no-conflicts')
    if rows == [frozenset()]:
        return Enumeration(reason='unhittable-conflict')

    forced = frozenset(next(iter(r)) for r in rows if len(r) == 1)
    free_rows = [r for r in rows if not (r & forced)]

    results: list[frozenset[int]] = []
    seen: set[frozenset[int]] = set()
    deadline = None if budget_s is None else time.perf_counter() + budget_s
    reason = 'complete'

    class _Stop(Exception):
        pass

    def record(chosen: list[int]) -> None:
        nonlocal reason
        candidate = forced | frozenset(chosen)
        if candidate in seen or not candidate:
            return
        if not is_minimal(candidate, rows):
            return
        seen.add(candidate)
        results.append(candidate)
        if len(results) >= max_sets:
            reason = f'max_sets={max_sets}'
            raise _Stop

    def search(remaining: list[frozenset[int]], chosen: list[int],
               forbidden: frozenset[int]) -> None:
        nonlocal reason
        if not remaining:
            record(chosen)
            return
        if len(chosen) >= max_cardinality:
            if reason == 'complete':
                reason = f'max_cardinality={max_cardinality}'
            return
        if deadline is not None and time.perf_counter() > deadline:
            reason = f'budget_s={budget_s}'
            raise _Stop
        pivot = min(remaining, key=len)
        blocked = set(forbidden)
        for c in sorted(pivot):
            if c in blocked:
                continue
            search([r for r in remaining if c not in r], chosen + [c], frozenset(blocked))
            blocked.add(c)

    try:
        search(free_rows, [], frozenset())
    except _Stop:
        pass

    results.sort(key=lambda s: (len(s), sorted(s)))
    return Enumeration(sets=results, reason=reason, forced=forced,
                       free_rows=len(free_rows))
