#!/usr/bin/env python3
"""magneton-25 learned alarm-distance isolation.

Vendored from magneton-25 (BGU) under ``vendor/magneton25``. This module does not reimplement
the ranker. It trains the shipped learners on labelled cells and returns
their ranking in the runner's result schema.

Variants
--------
``blind`` (default)
    ``IsolationWithClassificationApproach``. A Bernoulli Naive Bayes model
    predicts the fault type, and that prediction selects both the per-type
    distance distribution and whether candidates are devices or links.
    Nothing about the injected fault is read at scoring time.

``oracle-type``
    ``IsolationGivenFaultTypeApproach`` with the true fault type. The type
    is taken from the case id (``P-02`` -> 2), not from the input file,
    and it is passed into ``diagnose`` rather than
    written into the input file.

``pooled-oracle-type``
    ``IsolationAloneApproach``. Distributions ignore the fault type, but
    candidate *kind* (device vs link) is still chosen from it. Same oracle
    channel as ``oracle-type``.

Both oracle variants are bounds on what the fault label is worth. The
headline arm is ``blind``.

Training reads labels. The benchmark must pass the training split to
``prepare`` and score the held-out split; this class sets
``uses_case_labels`` so that happens. Ground truth is injected only into
the temporary training corpus, never into a file that is scored.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path
from typing import Any

from ..base import Case, RCAAlgorithm
from ..code_fold import adapt_contract
from ..labels import sim_labels
from ..registry import register
from ..repo import COMPARISON_OUT, ensure_paths
from ..schema import Diagnosis, ranking_from_diagnoses

ensure_paths()

from vendor.magneton25.fault_localization.ClassificationApproach import (  # noqa: E402
    ClassificationApproach,
    NaiveBayesLearner,
)
from vendor.magneton25.fault_localization.IsolationApproaches import (  # noqa: E402
    IsolationAloneApproach,
    IsolationGivenFaultTypeApproach,
    IsolationWithClassificationApproach,
)
from vendor.magneton25.fault_localization.IsolationHelpers import (  # noqa: E402
    DistributionLearner,
    PerFaultTypeDistributionLearner,
)
from vendor.magneton25.fault_localization.LocalizationOptions import (  # noqa: E402
    reset_localization_options,
    set_localization_options,
)
from vendor.magneton25.fault_localization.Scenario import Scenario  # noqa: E402
from vendor.magneton25.fault_localization.ScenarioDataClasses import Fault  # noqa: E402

#: Documented defaults. Ablations override them by name; an unpinned run is
#: not comparable to the numbers this adapter reports.
PINNED = {
    'distance_mode': 'vpn_aware',
    'distance_alarm_source': 'raw',
    'conflict_probability_assignment': 'per_component',
    'candidate_scoring': 'endpoint_union',
    'internal_alarm_filter': 'distribution',
}

ROOT_CAUSE_NAME = {
    1: 'rf_fade', 2: 'hub_outage', 3: 'queue_congestion', 4: 'backpressure',
    5: 'asymmetric_routing', 6: 'backup_degradation', 7: 'power_failure',
    8: 'overlay_degradation', 9: 'middlebox_error', 10: 'acl_blocking',
    11: 'routing_loop', 12: 'ecmp_degradation', 13: 'gps_loss',
    14: 'environmental_failure',
}

_MODEL_ROOT = COMPARISON_OUT / 'magneton25_models'
_SCORE_ROOT = COMPARISON_OUT / 'magneton25_score'


def _softmax(log_scores: list[float]) -> list[float]:
    peak = max(log_scores)
    weights = [math.exp(s - peak) for s in log_scores]
    total = sum(weights) or 1.0
    return [w / total for w in weights]


def _fault_type(case: Case) -> int | None:
    tail = case.case_id.rsplit('/', 1)[-1]
    if not tail.startswith('P-'):
        return None
    try:
        return int(tail.split('-')[1])
    except (IndexError, ValueError):
        return None


class _Bundle:
    """One fitted model, shared by every variant in the process."""

    def __init__(self, pooled, per_type, classifier, train_s: float,
                 n_train: int, n_skipped: int) -> None:
        self.pooled = pooled
        self.per_type = per_type
        self.classifier = classifier
        self.train_s = train_s
        self.n_train = n_train
        self.n_skipped = n_skipped


@register('magneton25')
class Magneton25(RCAAlgorithm):
    """Learned alarm-distance isolation (magneton-25)."""

    name = 'magneton25'
    VARIANTS = ('blind', 'oracle-type', 'pooled-oracle-type')
    DEFAULT_VARIANT = 'blind'
    uses_case_labels = True

    _BUNDLES: dict[tuple, _Bundle] = {}

    def __init__(self, variant: str | None = None, **options: Any) -> None:
        super().__init__(variant, **options)
        self.workers = int(options.get('workers', 1))
        self._bundle: _Bundle | None = None
        self._accounted = False
        self._pinned: dict[str, Any] = {}

    def _pin(self) -> dict[str, Any]:
        chosen = dict(PINNED)
        for key in PINNED:
            if key in self.options:
                chosen[key] = self.options[key]
        reset_localization_options()
        set_localization_options(**chosen)
        self._pinned = chosen
        return chosen

    def _cache_key(self, cases: list[Case]) -> str:
        pinned = tuple(sorted(self._pin().items()))
        body = 'rev=3\n' + '\n'.join(sorted(c.case_id for c in cases)) + '\n' + repr(pinned)
        return hashlib.sha1(body.encode()).hexdigest()[:16]

    def _fold(self, case: Case) -> bool:
        mode = str(self.options.get('fold', 'real'))
        if mode == 'off':
            return False
        if mode == 'always':
            return True
        return case.domain == 'real'

    def prepare(self, cases: list[Case]) -> None:
        """Fit the pooled learner, the per-type learner and the classifier.

        Labels are written only into the training corpus. Cases that are not
        a single device or a single link (P-14 groups) are skipped: teaching
        the link model a group location would invent edges.
        """
        key = self._cache_key(cases)
        cached = self._BUNDLES.get(key)
        if cached is None:
            cached = self._load_disk(key)
        if cached is None:
            cached = self._train(cases, key)
        self._BUNDLES[key] = cached
        self._bundle = cached
        self.train_runtime_s = cached.train_s

    def _train(self, cases: list[Case], key: str) -> _Bundle:
        labels = sim_labels()
        dest = _MODEL_ROOT / key / 'corpus'
        dest.mkdir(parents=True, exist_ok=True)
        for old in dest.glob('*.json'):
            try:
                old.unlink()
            except OSError:
                pass

        paths: list[str] = []
        skipped = 0
        self._pin()
        for i, case in enumerate(cases):
            lab = labels.get(case.case_id)
            fault_type = _fault_type(case)
            if (lab is None or not lab.strict_applicable or fault_type is None
                    or fault_type not in ROOT_CAUSE_NAME):
                skipped += 1
                continue
            link = fault_type in Fault.LINK_FAULT_TYPES
            if link and len(lab.exact) != 2:
                skipped += 1
                continue
            if not link and len(lab.exact) != 1:
                skipped += 1
                continue
            data, _stats = adapt_contract(case.load(), fold=False)
            location: Any = sorted(lab.exact) if link else next(iter(lab.exact))
            data['root_causes'] = [{
                'root_cause': ROOT_CAUSE_NAME[fault_type],
                'location': location,
            }]
            path = dest / f'algorithm_input_P{fault_type:02d}_{i:05d}.json'
            path.write_text(json.dumps(data), encoding='utf-8')
            paths.append(str(path))

        if len(paths) < 2:
            raise RuntimeError(
                f'magneton25: only {len(paths)} trainable case(s) '
                f'({skipped} skipped); need at least two')

        t0 = time.perf_counter()
        pooled = DistributionLearner(paths, workers=self.workers)
        per_type = PerFaultTypeDistributionLearner(paths, workers=self.workers)
        classifier = ClassificationApproach.from_learner(
            NaiveBayesLearner().train(paths))
        train_s = time.perf_counter() - t0

        model_dir = _MODEL_ROOT / key
        pooled.export_model(model_dir / 'pooled.pkl')
        per_type.export_model(model_dir / 'per_type.pkl')
        classifier_learner_path = model_dir / 'classifier.pkl'
        # The approach wraps a fitted sklearn model; persist the learner the
        # approach was built from by re-saving its pieces.
        import pickle
        with classifier_learner_path.open('wb') as fh:
            pickle.dump({'model': classifier.model,
                         'alarm_types': list(classifier.alarm_types)},
                        fh, protocol=pickle.HIGHEST_PROTOCOL)
        (model_dir / 'train.json').write_text(json.dumps({
            'train_s': train_s, 'n_train': len(paths), 'n_skipped': skipped,
        }), encoding='utf-8')
        return _Bundle(pooled, per_type, classifier, train_s, len(paths), skipped)

    def _load_disk(self, key: str) -> _Bundle | None:
        model_dir = _MODEL_ROOT / key
        needed = ['pooled.pkl', 'per_type.pkl', 'classifier.pkl', 'train.json']
        if not all((model_dir / name).is_file() for name in needed):
            return None
        import pickle
        meta = json.loads((model_dir / 'train.json').read_text(encoding='utf-8'))
        pooled = DistributionLearner.import_model(model_dir / 'pooled.pkl')
        per_type = PerFaultTypeDistributionLearner.import_model(model_dir / 'per_type.pkl')
        with (model_dir / 'classifier.pkl').open('rb') as fh:
            saved = pickle.load(fh)
        classifier = ClassificationApproach(saved['model'], saved['alarm_types'])
        return _Bundle(pooled, per_type, classifier, float(meta['train_s']),
                       int(meta['n_train']), int(meta['n_skipped']))

    def _score_path(self, case: Case) -> tuple[Path, dict]:
        data, stats = adapt_contract(case.load(), fold=self._fold(case))
        data['root_causes'] = []
        tag = 'fold' if self._fold(case) else 'raw'
        dest = _SCORE_ROOT / tag / case.case_id.replace('/', '__')
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / 'algorithm_input.json'
        path.write_text(json.dumps(data), encoding='utf-8')
        return path, stats

    def _approach(self, fault_type: int | None):
        assert self._bundle is not None
        if self.variant == 'blind':
            return IsolationWithClassificationApproach(
                self._bundle.per_type, self._bundle.classifier), None
        if fault_type is None:
            return None, 'oracle variant needs a P-number in the case id'
        if self.variant == 'oracle-type':
            return IsolationGivenFaultTypeApproach(self._bundle.per_type), fault_type
        return IsolationAloneApproach(self._bundle.pooled), fault_type

    def run(self, case: Case):
        t0 = time.perf_counter()
        if self._bundle is None:
            return self._result(case, status='crashed',
                                runtime_s=time.perf_counter() - t0,
                                notes='prepare() did not fit a model')
        self._pin()
        try:
            path, stats = self._score_path(case)
            scenario = Scenario(str(path))
        except Exception as exc:
            return self._result(case, status='crashed',
                                runtime_s=time.perf_counter() - t0,
                                notes=f'load failed: {type(exc).__name__}: {exc}'[:300])

        names = case.node_names()
        universe = len(names) or len(scenario.get_all_components())
        fault_type = _fault_type(case)
        approach, passed_type = self._approach(fault_type)
        if approach is None:
            return self._result(
                case, status='degenerate', runtime_s=time.perf_counter() - t0,
                universe_size=universe, notes=str(passed_type))

        try:
            if passed_type is None:
                ranked = approach.diagnose(scenario)
            elif self.variant == 'pooled-oracle-type':
                # Public diagnose() reads scenario.FS[0], which is empty
                # because scored files carry no root_causes.
                ranked = approach._diagnose_for_fault_type(scenario, passed_type)
            else:
                ranked = approach.diagnose(scenario, fault_type=passed_type)
        except Exception as exc:
            return self._result(case, status='crashed',
                                runtime_s=time.perf_counter() - t0,
                                universe_size=universe,
                                notes=f'{type(exc).__name__}: {exc}'[:300])

        diag = dict(getattr(approach, 'last_diagnostics', None) or {})
        predicted = diag.get('predicted_fault_type', passed_type)
        kind = 'link' if ranked and len(ranked[0][0]) == 2 else 'node'
        note = (f'predicted_type={predicted} kind={kind} '
                f'alarms={len(scenario.get_alarms())} '
                f'folded={stats["folded"]} unmapped={stats["unmapped"]} '
                f'candidates={len(ranked)} '
                f'train={self._bundle.n_train} skipped_train={self._bundle.n_skipped}')

        paid = 0.0 if self._accounted else self.train_runtime_s
        self._accounted = True

        if not ranked:
            if diag.get('empty_after_distribution_filter'):
                why = 'distribution filter removed every alarm'
            elif diag.get('failure_reason'):
                why = str(diag['failure_reason'])
            else:
                why = 'empty ranking'
            return self._result(
                case, status='degenerate', runtime_s=time.perf_counter() - t0,
                train_runtime_s=paid, universe_size=universe, scorable_size=0,
                notes=f'{why}. {note}')

        probs = _softmax([float(score) for _cand, score in ranked])
        diagnoses = []
        for (components, score), prob in zip(ranked, probs):
            ids = [int(c) for c in components]
            diagnoses.append(Diagnosis(
                components=ids,
                names=[names.get(c, str(c)) for c in ids],
                probability=prob))
        flat = ranking_from_diagnoses(diagnoses, names)
        # Keep the native log score next to the marginal, for the audit.
        log_by_set = {tuple(int(c) for c in comp): float(score)
                      for comp, score in ranked}
        for cand in flat:
            cand.evidence['log_score'] = log_by_set.get((cand.id,), None)

        return self._result(
            case, status='ok', ranking=flat, diagnoses=diagnoses,
            runtime_s=time.perf_counter() - t0, train_runtime_s=paid,
            universe_size=universe, scorable_size=len(ranked), notes=note)

    def describe(self) -> dict[str, Any]:
        out = super().describe()
        out['pinned'] = dict(self._pinned or PINNED)
        if self._bundle is not None:
            out['n_train'] = self._bundle.n_train
            out['n_skipped_train'] = self._bundle.n_skipped
            out['train_s'] = round(self._bundle.train_s, 2)
        return out
