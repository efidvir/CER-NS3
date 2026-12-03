#!/usr/bin/env python3
"""Scoring. Reads results + labels only -- never imports an algorithm.

Conventions are fixed here so numbers are comparable across runs:

* **Full-depth ranks**.  A miss at rank 41 is recorded as 41,
  not as "not found".  Truncating the list silently flatters whichever algorithm
  returns the shorter list.
* **Best-endpoint rank** (strict).  A link fault labels both endpoints;
  ``rank`` is the best rank achieved over the label set, so naming either end
  of the broken link counts.  This is the published per-incident metric.
* **Any-root / set metrics** (section 10.2).  ``any_root@k`` asks whether
  *any* labelled node is in the top k -- identical to strict here, but
  ``precision@k`` and ``recall@k`` describe multi-node labels (SRLG, power
  groups) that a single rank cannot.
* **Non-answers count as misses.**  ``degenerate``, ``crashed`` and
  ``timeout`` results stay in the denominator at rank ``universe+1``.  An
  algorithm that declines to answer must not score better than one that
  answers imperfectly.
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .labels import Label
from .schema import AlgorithmResult

KS = (1, 3, 5, 10)


@dataclass
class CaseScore:
    """Per-case outcome for one algorithm."""

    case_id: str
    algorithm: str
    variant: str
    status: str
    pattern: str = ''
    rank: int = 0                # best-endpoint rank, 1-based; miss => universe+1
    universe_size: int = 0
    n_labels: int = 0
    hits_at: dict[int, int] = field(default_factory=dict)
    reciprocal_rank: float = 0.0
    runtime_s: float = 0.0
    train_runtime_s: float = 0.0
    #: Rank of the first diagnosis whose component set equals ``Label.exact``.
    #: 0 when the case is not strict-scored (group faults, incomplete labels).
    #: A miss is ``universe + 1``, same convention as ``rank``.
    strict_rank: int = 0
    strict_scored: bool = False
    #: Set-diagnosis view, only for algorithms that emit diagnoses.
    diag_rank: int = 0
    diag_size: int = 0
    diag_exact: bool = False
    notes: str = ''

    def top(self, k: int) -> bool:
        return 0 < self.rank <= k

    def precision_at(self, k: int) -> float:
        return self.hits_at.get(k, 0) / k if k else 0.0

    def recall_at(self, k: int) -> float:
        return self.hits_at.get(k, 0) / self.n_labels if self.n_labels else 0.0


def _strict_rank(result: AlgorithmResult, label: Label, miss_rank: int) -> tuple[int, bool]:
    """Rank of the first candidate whose component set equals ``label.exact``.

    Set diagnoses are the native answer (a link is a two-node set). A node
    ranking has no sets, so it can satisfy the strict metric only for a
    single-node fault, where each ranked node is a one-element set.
    """
    if not label.strict_applicable or not label.exact:
        return 0, False
    if result.status != 'ok':
        return miss_rank, True
    target = set(label.exact)
    if result.diagnoses:
        for i, group in enumerate(result.diagnoses):
            if set(group.components) == target:
                return i + 1, True
        return miss_rank, True
    if len(target) == 1:
        only = next(iter(target))
        for i, cand in enumerate(result.ranking):
            if cand.id == only:
                return i + 1, True
    return miss_rank, True


def score_case(result: AlgorithmResult, label: Label) -> CaseScore:
    """Score one result against its label."""
    universe = max(result.universe_size, len(result.ranking), 1)
    miss_rank = universe + 1
    labels = set(label.nodes)

    order = [c.id for c in result.ranking]
    rank_of = {}
    for i, cid in enumerate(order):
        rank_of.setdefault(cid, i + 1)   # first occurrence wins

    if result.status == 'ok' and labels:
        rank = min((rank_of.get(t, miss_rank) for t in labels), default=miss_rank)
    else:
        # Declining to answer is a miss, not an exclusion.
        rank = miss_rank

    hits = {}
    for k in KS:
        topk = set(order[:k]) if result.status == 'ok' else set()
        hits[k] = len(topk & labels)

    strict_rank, strict_scored = _strict_rank(result, label, miss_rank)

    diag_rank, diag_size, diag_exact = 0, 0, False
    if result.diagnoses and result.status == 'ok':
        for i, g in enumerate(result.diagnoses):
            comps = set(g.components)
            if comps & labels:
                diag_rank = i + 1
                diag_size = len(comps)
                diag_exact = comps == labels
                break
        if diag_rank == 0:
            diag_rank = len(result.diagnoses) + 1
        diag_size = diag_size or (len(result.diagnoses[0].components))

    return CaseScore(
        case_id=result.case_id, algorithm=result.algorithm, variant=result.variant,
        status=result.status, pattern=label.pattern, rank=int(rank),
        universe_size=universe, n_labels=len(labels), hits_at=hits,
        reciprocal_rank=(1.0 / rank) if rank <= universe else 0.0,
        runtime_s=result.runtime_s, train_runtime_s=result.train_runtime_s,
        strict_rank=strict_rank, strict_scored=strict_scored,
        diag_rank=diag_rank, diag_size=diag_size, diag_exact=diag_exact,
        notes=result.notes)


def summarize(scores: Iterable[CaseScore]) -> dict[str, Any]:
    """Aggregate per-case scores into the reported table row."""
    scores = list(scores)
    n = len(scores)
    if not n:
        return {'n': 0}
    answered = [s for s in scores if s.status == 'ok']
    ranks = [s.rank for s in scores]

    out: dict[str, Any] = {
        'n': n,
        'algorithm': scores[0].algorithm,
        'variant': scores[0].variant,
        'n_ok': len(answered),
        'n_degenerate': sum(1 for s in scores if s.status == 'degenerate'),
        'n_crashed': sum(1 for s in scores if s.status == 'crashed'),
        'n_timeout': sum(1 for s in scores if s.status == 'timeout'),
        'answer_rate': len(answered) / n,
        'mrr': sum(s.reciprocal_rank for s in scores) / n,
        'median_rank': statistics.median(ranks),
        'mean_rank': sum(ranks) / n,
        'worst3_ranks': sorted(ranks)[-3:],
        'median_universe': statistics.median([s.universe_size for s in scores]),
        'mean_runtime_s': sum(s.runtime_s for s in scores) / n,
        'median_runtime_s': statistics.median([s.runtime_s for s in scores]),
    }
    # Training is per topology, not per case: count each topology's cost once.
    per_topo: dict[str, float] = {}
    for s in scores:
        per_topo.setdefault(s.case_id.split('/')[0], s.train_runtime_s)
    out['total_train_s'] = sum(per_topo.values())

    for k in KS:
        out[f'top{k}'] = sum(1 for s in scores if s.top(k))
        out[f'top{k}_rate'] = out[f'top{k}'] / n
        out[f'precision@{k}'] = sum(s.precision_at(k) for s in scores) / n
        out[f'recall@{k}'] = sum(s.recall_at(k) for s in scores) / n

    strict = [s for s in scores if s.strict_scored]
    out['strict_n'] = len(strict)
    if strict:
        out['strict_mrr'] = sum((1.0 / s.strict_rank) if 0 < s.strict_rank <= s.universe_size
                                else 0.0 for s in strict) / len(strict)
        out['strict_median_rank'] = statistics.median([s.strict_rank for s in strict])
        for k in KS:
            hits = sum(1 for s in strict if 0 < s.strict_rank <= k)
            out[f'strict_top{k}'] = hits
            out[f'strict_top{k}_rate'] = hits / len(strict)

    diag = [s for s in scores if s.diag_size]
    if diag:
        out['n_with_diagnoses'] = len(diag)
        out['median_diag_size'] = statistics.median([s.diag_size for s in diag])
        out['diag_exact_rate'] = sum(1 for s in diag if s.diag_exact) / len(diag)
        out['median_diag_rank'] = statistics.median([s.diag_rank for s in diag])
    return out


def by_pattern(scores: Iterable[CaseScore]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[CaseScore]] = {}
    for s in scores:
        groups.setdefault(s.pattern or '?', []).append(s)
    return {p: summarize(v) for p, v in sorted(groups.items(),
                                               key=lambda kv: _pattern_sort(kv[0]))}


def _pattern_sort(p: str) -> tuple[int, str]:
    try:
        return (int(p.split('-')[1]), p)
    except (IndexError, ValueError):
        return (999, p)


def paired_deltas(a: list[CaseScore], b: list[CaseScore]) -> dict[str, Any]:
    """Case-by-case comparison of two runs (algorithms or variants) over the same cases.

    Paired because the cases are identical: the interesting quantity is how
    many cells each algorithm wins, not just the aggregate difference, and a
    sign test on the wins is the honest significance statement at n in the
    low hundreds.
    """
    ia = {s.case_id: s for s in a}
    ib = {s.case_id: s for s in b}
    common = sorted(set(ia) & set(ib))
    wins_a = [c for c in common if ia[c].rank < ib[c].rank]
    wins_b = [c for c in common if ib[c].rank < ia[c].rank]
    ties = [c for c in common if ia[c].rank == ib[c].rank]
    return {
        'n_common': len(common),
        'a': f'{a[0].algorithm}:{a[0].variant}' if a else '',
        'b': f'{b[0].algorithm}:{b[0].variant}' if b else '',
        'wins_a': len(wins_a), 'wins_b': len(wins_b), 'ties': len(ties),
        'sign_test_p': _sign_test(len(wins_a), len(wins_b)),
        'example_wins_a': wins_a[:8],
        'example_wins_b': wins_b[:8],
    }


def _sign_test(wins_a: int, wins_b: int) -> float:
    """Two-sided exact binomial p-value for wins_a vs wins_b under p=0.5."""
    n = wins_a + wins_b
    if n == 0:
        return 1.0
    k = min(wins_a, wins_b)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, 2 * tail)


def dump_scores(scores: list[CaseScore], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for s in scores:
        d = dict(s.__dict__)
        d['hits_at'] = {str(k): v for k, v in s.hits_at.items()}
        rows.append(d)
    path.write_text(json.dumps(rows, indent=1), encoding='utf-8')
    return path


def load_scores(path: str | Path) -> list[CaseScore]:
    rows = json.loads(Path(path).read_text(encoding='utf-8'))
    fields = {f.name for f in CaseScore.__dataclass_fields__.values()}
    out = []
    for d in rows:
        d = {k: v for k, v in d.items() if k in fields}
        d['hits_at'] = {int(k): v for k, v in (d.get('hits_at') or {}).items()}
        out.append(CaseScore(**d))
    return out
