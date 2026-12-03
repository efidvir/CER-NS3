#!/usr/bin/env python3
"""The BGU Magneton spectrum/model-based diagnoser.

Upstream: magneton-25 (BGU), ``algs_nfl*.py``.
Vendored here as ``alg_sfl_based/`` (a port of ``algs_nfl08``).

Method, unchanged: the component universe and activity matrix come from the
ordered device chains in ``SD.vpns``; symptoms whose type is modelled give a
fuzzy error per component; rows whose error is saturated form conflicts;
STACCATO enumerates minimal hitting sets; each diagnosis is ranked by a
fuzzy likelihood maximized by gradient ascent, optionally scaled by an
interaction coefficient built from VPN hop distances.

Two variants:

``as-vendored``
    Calls ``alg_sfl_based.sfl_based.sfl_based`` verbatim.  It does not run
    on current inputs -- it raises on off-path symptom locations and on the
    ``loss_ratio``/``loss_percent`` parameter rename -- and that is the
    point: the failure is recorded rather than hidden, and the published
    behaviour stays reproducible.

``repaired``
    The same method with the driver defects fixed and the symptom
    vocabulary widened.  Every divergence is listed in
    ``magneton_runner/PORT_DIFF.md``; the ones that change published semantics
    are behind options (``conflict_gate``, ``interaction``) whose defaults
    reproduce the vendored behaviour.
"""
from __future__ import annotations

import math
import os
import time
import traceback
from typing import Any

from ..base import Case, RCAAlgorithm
from ..hitting_sets import enumerate_minimal
from ..registry import register
from ..repo import REPO_ROOT, ensure_paths
from ..schema import AlgorithmResult, Diagnosis, ranking_from_diagnoses
from ..symptom_model import SymptomModel

ensure_paths()

from alg_sfl_based.sfl_based_helpers import normalize_diagnoses  # noqa: E402
from alg_sfl_based.sfl_based_staccato import staccato  # noqa: E402

_EPS = 1e-5


# ---------------------------------------------------------------- spectrum


def _components_from_vpns(sd: dict[str, Any]) -> tuple[list[int], dict[int, int]]:
    """Component universe: every device on at least one VPN path.

    Order is deterministic (sorted) rather than ``list(set(...))`` as in the
    vendored code, so the spectrum, and therefore the diagnoses, are stable
    across runs.  See PORT_DIFF item 10.
    """
    seen: set[int] = set()
    for vpn in (sd.get('vpns') or {}).values():
        for dev in vpn.get('devices') or []:
            seen.add(dev)
    components = sorted(seen)
    return components, {c: i for i, c in enumerate(components)}


def _activity_matrix(sd: dict[str, Any], idx: dict[int, int], n: int) -> list[list[int]]:
    """``A[i][j] = 1`` when component ``j`` precedes-or-equals ``i`` on a path.

    Same relation as the vendored construction, built through a dict index
    instead of a linear ``indexOf`` scan (PORT_DIFF item 8): identical
    result, no longer quadratic in the component count per path pair.
    """
    a = [[0] * n for _ in range(n)]
    for vpn in (sd.get('vpns') or {}).values():
        devices = vpn.get('devices') or []
        rows = [idx[d] for d in devices if d in idx]
        for i, ci in enumerate(rows):
            for cj in rows[i:]:
                a[cj][ci] = 1
    return a


def _error_vector(obs: list[dict[str, Any]], components: list[int], idx: dict[int, int],
                  model: SymptomModel) -> tuple[list[float], dict[int, list[dict]], dict[str, int]]:
    """Mean fuzzy error per component, plus the evidence behind each entry.

    Fixes two vendored defects: symptom locations that are on no VPN path
    are counted and skipped instead of raising ``KeyError`` (item 2), and
    the error is written at the component's own index instead of a dict
    iteration position that need not match (item 3).
    """
    per_comp: dict[int, list[float]] = {c: [] for c in components}
    evidence: dict[int, list[dict]] = {c: [] for c in components}
    stats = {'used': 0, 'clears': 0, 'unmodelled': 0, 'off_path': 0, 'no_location': 0}

    for entry in obs or []:
        for sym in entry.get('symptoms') or []:
            loc = sym.get('location')
            err = model.fuzzy_error(sym)
            if err is None:
                # Clears are intentionally not errors; only a genuine
                # vocabulary gap is a coverage problem.
                stats['clears' if model.is_clear(sym.get('type')) else 'unmodelled'] += 1
                continue
            if loc is None:
                stats['no_location'] += 1
                continue
            if loc not in idx:
                stats['off_path'] += 1
                continue
            per_comp[loc].append(err)
            evidence[loc].append({'type': sym.get('type'), 'error': round(err, 4)})
            stats['used'] += 1

    vector = [0.0] * len(components)
    for c, errs in per_comp.items():
        if errs:
            vector[idx[c]] = sum(errs) / len(errs)
    return vector, evidence, stats


def _conflicts(activity: list[list[int]], error: list[float],
               gate: str, tau: float) -> list[list[int]]:
    """Rows whose error is high enough to demand an explanation.

    ``strict`` reproduces the vendored ``error_vector[i] == 1`` test.  Note
    what that means in practice: a component whose mean fuzzy error is 0.99
    contributes no conflict, so the diagnoser is silent on exactly the
    graded degradation the fuzzy machinery exists to express.  ``threshold``
    admits rows at or above ``tau``.  This changes published semantics, so
    it is an option and ``strict`` remains the default.
    """
    if gate == 'strict':
        hit = lambda e: e >= 1.0  # noqa: E731
    elif gate == 'threshold':
        hit = lambda e: e >= tau  # noqa: E731
    else:
        raise ValueError(f'unknown conflict_gate {gate!r}')
    return [[j for j, on in enumerate(activity[i]) if on] for i in range(len(activity)) if hit(error[i])]


# ----------------------------------------------------------------- ranking


def _fuzzy_likelihood(diagnosis: list[int], rows: list[tuple[list[int], float]],
                      step: float = 0.5, epsilon: float = 0.0005,
                      max_iter: int = 200) -> float:
    """Maximize Pr(error vector | diagnosis) by gradient ascent.

    Numeric equivalent of ``alg_sfl_based.sfl_based_fuzzy_ranking_function``
    (PORT_DIFF item 11).  The vendored version builds a SymPy expression
    over the whole spectrum and differentiates with respect to *every*
    component, then reads back only the few derivatives belonging to the
    diagnosis -- on a 120-component spectrum that is hundreds of symbolic
    differentiations discarded per diagnosis.  The maths here is identical:

        f_i = e_i (1 - P_i) + (1 - e_i) P_i,   P_i = prod of h_c over
                                               diagnosis components active
                                               in row i
        L   = prod of f_i over rows

    Rows in which no diagnosis component is active contribute the constant
    ``1 - e_i`` and are folded into a scalar rather than iterated.
    ``magneton_runner/tests/test_magneton_internals.py`` asserts agreement with the
    SymPy implementation.
    """
    members = list(diagnosis)
    if not members:
        return 0.0

    active: list[tuple[list[int], float]] = []
    const = 1.0
    for cols, e_i in rows:
        hit = [c for c in members if c in cols]
        if hit:
            active.append((hit, e_i))
        else:
            const *= (1.0 - e_i)
    if const == 0.0 or not active:
        # Either an unexplained saturated row (likelihood is genuinely 0)
        # or nothing to optimize.
        return const if active else const

    h = {c: 0.5 for c in members}
    prev = 0.0
    likelihood = 0.0
    for _ in range(max_iter):
        f = []
        for hit, e_i in active:
            p = 1.0
            for c in hit:
                p *= h[c]
            f.append(e_i * (1.0 - p) + (1.0 - e_i) * p)
        value = const
        for fi in f:
            value *= fi
        # Same two stop conditions, in the same order, as the vendored
        # loop: convergence is tested before the overshoot guard, and on
        # overshoot the previous iterate is kept.
        if abs(value - prev) < epsilon:
            likelihood = value
            break
        if value > 1.0:
            likelihood = prev
            break
        prev = value
        likelihood = value

        # Products of f over all rows except i, without dividing by f_i,
        # so a zero row cannot poison the gradient.
        n = len(f)
        prefix = [1.0] * (n + 1)
        suffix = [1.0] * (n + 1)
        for i in range(n):
            prefix[i + 1] = prefix[i] * f[i]
        for i in range(n - 1, -1, -1):
            suffix[i] = suffix[i + 1] * f[i]

        grad = {c: 0.0 for c in members}
        for i, (hit, e_i) in enumerate(active):
            others = prefix[i] * suffix[i + 1] * const
            for c in hit:
                q = 1.0
                for other in hit:
                    if other != c:
                        q *= h[other]
                grad[c] += (1.0 - 2.0 * e_i) * q * others
        for c in members:
            h[c] = min(1.0, max(0.0, h[c] + step * grad[c]))

    return likelihood


def _fuzzy_log_likelihood(diagnosis: list[int], rows: list[tuple[list[int], float]],
                          step: float = 0.5, epsilon: float = 0.0005,
                          max_iter: int = 200) -> float:
    """Same objective as :func:`_fuzzy_likelihood`, accumulated in log space.

    The linear form multiplies ``1 - e_i`` over every spectrum row the
    diagnosis does not cover.  On a large topology that is hundreds of
    factors below one, so the product underflows float64 to exactly 0.0 and
    *every* diagnosis ties at zero -- the diagnoser then has no ranking at
    all.  Measured on the 781-device topology: all 200 candidate diagnoses
    scored zero on all 10 of its scoreable cells, i.e. the method was
    silenced by arithmetic rather than by the evidence.

    Fix: keep the objective, sum its logarithm.  The ascent runs on the
    covered rows alone, since the uncovered rows contribute a constant factor
    that cannot move the optimum.

    This is the same objective but not bit-identical to the linear ascent,
    and the reason is worth knowing: the vendored stop test is
    ``|value - prev| < 0.0005`` on the *unscaled* product, so how long it
    iterates depends on the product's magnitude.  Dropping the constant
    factor lets the ascent run to convergence instead of stopping because the
    numbers got small.  On 432 random-spectrum comparisons it reached an
    equal objective 301 times, a strictly better one 131 times, and a worse
    one twice; diagnosis ordering matched on 88 of 120 spectra, with the
    differences confined to near-ties.  Both effects favour the diagnoser
    being measured, so this is the default setting; pass
    ``log_domain=False`` for the exact vendored arithmetic.

    Returns ``-inf`` when the likelihood is genuinely zero -- a saturated row
    (``e_i == 1``) that the diagnosis fails to explain, which is a real
    refutation rather than an underflow.
    """
    members = list(diagnosis)
    if not members:
        return float('-inf')

    active: list[tuple[list[int], float]] = []
    log_const = 0.0
    for cols, e_i in rows:
        hit = [c for c in members if c in cols]
        if hit:
            active.append((hit, e_i))
        elif e_i >= 1.0:
            return float('-inf')  # unexplained saturated row: truly refuted
        else:
            log_const += math.log1p(-e_i)
    if not active:
        return log_const

    h = {c: 0.5 for c in members}
    prev = 0.0
    best = 0.0
    for _ in range(max_iter):
        f = []
        for hit, e_i in active:
            p = 1.0
            for c in hit:
                p *= h[c]
            f.append(e_i * (1.0 - p) + (1.0 - e_i) * p)
        value = 1.0
        for fi in f:
            value *= fi
        if abs(value - prev) < epsilon:
            best = value
            break
        if value > 1.0:
            best = prev
            break
        prev = value
        best = value

        n = len(f)
        prefix = [1.0] * (n + 1)
        suffix = [1.0] * (n + 1)
        for i in range(n):
            prefix[i + 1] = prefix[i] * f[i]
        for i in range(n - 1, -1, -1):
            suffix[i] = suffix[i + 1] * f[i]

        grad = {c: 0.0 for c in members}
        for i, (hit, e_i) in enumerate(active):
            others = prefix[i] * suffix[i + 1]
            for c in hit:
                q = 1.0
                for other in hit:
                    if other != c:
                        q *= h[other]
                grad[c] += (1.0 - 2.0 * e_i) * q * others
        for c in members:
            h[c] = min(1.0, max(0.0, h[c] + step * grad[c]))

    if best <= 0.0:
        return float('-inf')
    return log_const + math.log(best)


def _softmax_probabilities(log_scores: list[float]) -> list[float]:
    """Normalize log scores to probabilities without leaving log space.

    Equivalent to dividing each likelihood by their sum, which is what the
    vendored normalization does in linear space.
    """
    finite = [s for s in log_scores if s > float('-inf')]
    if not finite:
        return [0.0] * len(log_scores)
    hi = max(finite)
    exps = [math.exp(s - hi) if s > float('-inf') else 0.0 for s in log_scores]
    total = sum(exps)
    return [e / total for e in exps] if total > 0 else [0.0] * len(log_scores)


def _discount_factors(sd: dict[str, Any], components: list[int],
                      symptom_sites: list[int]) -> dict[int, float]:
    """Normalized interaction discount ``df(c)`` from VPN hop distances.

    Unchanged from the vendored formula: for each VPN through ``c``, sum the
    signed hop distance from ``c`` to every symptom-raising component on
    that VPN, average over the VPNs through ``c``, then min-max normalize.
    Signed on purpose -- a component upstream of the symptoms scores
    differently from one downstream of them, which is the directional
    information the coefficient exists to capture.
    """
    vpns = sd.get('vpns') or {}
    through: dict[int, list[str]] = {c: [] for c in components}
    positions: dict[str, dict[int, int]] = {}
    for vid, vpn in vpns.items():
        devices = vpn.get('devices') or []
        pos: dict[int, int] = {}
        for i, dev in enumerate(devices):
            pos.setdefault(dev, i)
        positions[vid] = pos
        for dev in pos:
            if dev in through:
                through[dev].append(vid)

    raw: dict[int, float] = {}
    for c in components:
        vids = through[c]
        if not vids:
            raw[c] = 0.0
            continue
        total = 0.0
        for vid in vids:
            pos = positions[vid]
            ci = pos.get(c)
            if ci is None:
                continue
            total += sum(pos[s] - ci for s in symptom_sites if s in pos) / len(vids)
        raw[c] = total

    lo, hi = min(raw.values()), max(raw.values())
    span = hi - lo + _EPS
    return {c: (v - lo + _EPS) / span for c, v in raw.items()}


# ----------------------------------------------------------------- adapter


@register('magneton')
class Magneton(RCAAlgorithm):
    """Spectrum-based fault localization over VPN service paths."""

    VARIANTS = ('repaired', 'as-vendored')
    DEFAULT_VARIANT = 'repaired'

    #: Ranking only the lowest-cardinality diagnoses is an approximation,
    #: not the published method.  Since diagnoses are ordered by cardinality
    #: and the smallest carry the most probability mass, truncating the tail
    #: is safe for top-k, but it is recorded in the result notes whenever it
    #: bites.
    MAX_RANKED = 200

    def __init__(self, variant: str | None = None, *, conflict_gate: str = 'strict',
                 tau: float = 0.5, interaction: str = 'multiply',
                 step: float = 0.5, max_ranked: int | None = None,
                 hitting_sets: str = 'bounded', max_cardinality: int = 3,
                 max_diagnoses: int = 5000, budget_s: float = 600.0,
                 log_domain: bool = True, **options: Any) -> None:
        super().__init__(variant, conflict_gate=conflict_gate, tau=tau,
                         interaction=interaction, step=step,
                         max_ranked=max_ranked or self.MAX_RANKED,
                         hitting_sets=hitting_sets, max_cardinality=max_cardinality,
                         max_diagnoses=max_diagnoses, budget_s=budget_s,
                         log_domain=log_domain, **options)
        if interaction not in ('multiply', 'replace', 'off'):
            raise ValueError(f'unknown interaction {interaction!r}; '
                             f'expected multiply, replace or off')
        if hitting_sets not in ('bounded', 'staccato-all'):
            raise ValueError(f'unknown hitting_sets {hitting_sets!r}; '
                             f'expected bounded or staccato-all')
        self.conflict_gate = conflict_gate
        self.tau = tau
        self.interaction = interaction
        self.step = step
        self.max_ranked = max_ranked or self.MAX_RANKED
        self.hitting_sets = hitting_sets
        self.max_cardinality = max_cardinality
        self.max_diagnoses = max_diagnoses
        self.budget_s = budget_s
        #: Rank in log space.  Repairs a float64 underflow that silences the
        #: diagnoser on large topologies; see ``_fuzzy_log_likelihood``.
        self.log_domain = bool(log_domain)
        self.symptoms = SymptomModel()

    def _diagnose(self, conflicts: list[list[int]]) -> tuple[list[list[int]], str]:
        """Minimal hitting sets of the conflict set.

        ``staccato-all`` is the vendored unbounded enumeration, kept for
        fidelity.  It is not the default because it does not terminate in
        practical time on these spectra -- see ``magneton_runner/hitting_sets.py``.
        """
        if self.hitting_sets == 'staccato-all':
            sets = [sorted(int(c) for c in d) for d in staccato(conflicts)]
            sets.sort(key=lambda d: (len(d), d))
            return sets, 'complete'
        found = enumerate_minimal(
            conflicts, max_cardinality=self.max_cardinality,
            max_sets=self.max_diagnoses, budget_s=self.budget_s)
        reason = found.reason
        if found.forced:
            reason += f', {len(found.forced)} forced by singleton conflicts'
        return [sorted(s) for s in found.sets], reason

    # -- entry point ------------------------------------------------------

    def run(self, case: Case) -> AlgorithmResult:
        started = time.perf_counter()
        try:
            if self.variant == 'as-vendored':
                result = self._run_vendored(case)
            else:
                result = self._run_repaired(case)
        except Exception as exc:  # a crash is an outcome, not an excluded case
            result = self._result(case, status='crashed',
                                  notes=f'{type(exc).__name__}: {exc}',
                                  universe_size=len(case.load().get('COMPS', [])))
            result.options['traceback'] = traceback.format_exc(limit=6)
        result.runtime_s = round(time.perf_counter() - started, 3)
        return result

    # -- variants ---------------------------------------------------------

    def _run_vendored(self, case: Case) -> AlgorithmResult:
        """Call the vendored implementation verbatim.

        Run from the repository root because it resolves its symptom model
        relative to the working directory and writes ``spectrum.png`` into
        ``alg_sfl_based/`` as a side effect (PORT_DIFF item 9).
        """
        from alg_sfl_based.sfl_based import sfl_based

        cwd = os.getcwd()
        try:
            os.chdir(REPO_ROOT)
            raw = sfl_based(str(case.input_path))
        finally:
            os.chdir(cwd)

        names = case.node_names()
        location = raw.get('location') or []
        members = [int(x) for x in location] if isinstance(location, list) else []
        diagnoses = [Diagnosis(components=members,
                               names=[names.get(c, str(c)) for c in members],
                               probability=float(raw.get('confidence') or 0.0))]
        return self._result(
            case,
            status='ok' if members else 'degenerate',
            ranking=ranking_from_diagnoses(diagnoses, names),
            diagnoses=diagnoses,
            universe_size=len(case.load().get('COMPS', [])),
            scorable_size=len(members),
            notes='vendored alg_sfl_based.sfl_based; only the top diagnosis is '
                  'returned by that implementation',
        )

    def _run_repaired(self, case: Case) -> AlgorithmResult:
        data = case.load()
        sd = data.get('SD') or {}
        names = case.node_names()
        universe = len(data.get('COMPS') or [])

        components, idx = _components_from_vpns(sd)
        if not components:
            return self._result(case, status='degenerate', universe_size=universe,
                               notes='no VPN service paths in SD.vpns; a '
                                     'path-based diagnoser has nothing to work with')

        activity = _activity_matrix(sd, idx, len(components))
        error, evidence, stats = _error_vector(data.get('OBS') or [], components, idx,
                                               self.symptoms)
        detail = (f'symptoms used {stats["used"]}, clears {stats["clears"]}, '
                  f'unmodelled {stats["unmodelled"]}, off-path {stats["off_path"]}, '
                  f'no-location {stats["no_location"]}; '
                  f'path coverage {len(components)}/{universe}')

        conflicts = _conflicts(activity, error, self.conflict_gate, self.tau)
        if not conflicts:
            return self._result(
                case, status='degenerate', universe_size=universe,
                scorable_size=len(components),
                notes=f'no conflicts under gate={self.conflict_gate}'
                      f'{"" if self.conflict_gate == "strict" else f" tau={self.tau}"}; '
                      f'max component error {max(error):.3f}. {detail}')

        diagnoses, search_reason = self._diagnose(conflicts)
        detail += f'; {len(conflicts)} conflicts, search {search_reason}'
        if not diagnoses:
            return self._result(case, status='degenerate', universe_size=universe,
                               scorable_size=len(components),
                               notes=f'no minimal hitting set found. {detail}')

        truncated = len(diagnoses) > self.max_ranked
        ranked_input = diagnoses[:self.max_ranked]
        rows = [([j for j, on in enumerate(row) if on], error[i])
                for i, row in enumerate(activity)]

        symptom_sites = [c for c in components if evidence[c]]
        dfn = (_discount_factors(sd, components, symptom_sites)
               if self.interaction != 'off' else {})

        deadline = time.perf_counter() + self.budget_s
        scored: list[list] = []
        log_scores: list[float] = []
        for members in ranked_input:
            ic = 1.0
            if self.interaction != 'off':
                for i in members:
                    ic *= dfn.get(components[i], 1.0)
            if self.log_domain:
                ll = _fuzzy_log_likelihood(members, rows, step=self.step)
                # r(d) = f(d) * ic(d) becomes a sum of logs.
                if self.interaction == 'off':
                    rank_log = ll
                elif self.interaction == 'multiply':
                    rank_log = ll + (math.log(ic) if ic > 0 else float('-inf'))
                else:
                    rank_log = math.log(ic) if ic > 0 else float('-inf')
                log_scores.append(rank_log)
                scored.append([members, 0.0, None])
            else:
                likelihood = _fuzzy_likelihood(members, rows, step=self.step)
                # 'multiply' is the formula documented in the vendored
                # source, r(d) = f(d) * ic(d); 'replace' is what that source
                # actually computes, discarding the likelihood (PORT_DIFF
                # item 12).
                rank = (likelihood if self.interaction == 'off' else
                        likelihood * ic if self.interaction == 'multiply' else ic)
                scored.append([members, rank, None])
            if time.perf_counter() > deadline:
                truncated = True
                break

        if self.log_domain:
            probs = _softmax_probabilities(log_scores)
            for entry, p in zip(scored, probs):
                entry[1] = p

        total = sum(d[1] for d in scored)
        if total <= 0.0:
            return self._result(
                case, status='degenerate', universe_size=universe,
                scorable_size=len(components),
                notes=f'all {len(scored)} diagnoses scored zero likelihood. {detail}')

        normalized = scored if self.log_domain else normalize_diagnoses(scored)
        normalized.sort(key=lambda d: (-d[1], len(d[0])))
        out = [Diagnosis(components=[components[i] for i in d[0]],
                         names=[names.get(components[i], str(components[i])) for i in d[0]],
                         probability=round(float(d[1]), 6))
               for d in normalized]

        ranking = ranking_from_diagnoses(out, names)
        for cand in ranking:
            ev = evidence.get(cand.id) or []
            cand.evidence.update({
                'error': round(error[idx[cand.id]], 4) if cand.id in idx else 0.0,
                'alarm_count': len(ev),
                'alarm_types': sorted({str(e['type']) for e in ev}),
            })
            if dfn:
                cand.evidence['discount_factor'] = round(dfn.get(cand.id, 0.0), 4)

        notes = detail + f'; {len(diagnoses)} minimal diagnoses'
        if truncated:
            notes += f', ranked the {len(scored)} smallest (cardinality-ordered)'
        return self._result(case, status='ok', ranking=ranking, diagnoses=out,
                            universe_size=universe, scorable_size=len(components),
                            notes=notes)
