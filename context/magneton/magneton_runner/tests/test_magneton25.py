#!/usr/bin/env python3
"""Contract tests for magneton-25: strict labels, the code fold, the split.

Run with ``python -m magneton_runner.tests.test_magneton25``.
"""
from __future__ import annotations

from pathlib import Path

from ..base import Case
from ..code_fold import adapt_contract, fold_alarm_type
from ..labels import Label, strict_fields
from ..metrics import score_case
from ..schema import AlgorithmResult, Candidate, Diagnosis
from ..split import topology_split


def test_strict_fields_link_node_and_group():
    exact, ok = strict_fields('P-5', 'P-5:318-546:1Mbps|60@60', {318, 546})
    assert ok and exact == frozenset({318, 546})
    exact, ok = strict_fields('P-2', 'P-2:14:60@60', {14})
    assert ok and exact == frozenset({14})
    exact, ok = strict_fields('P-14', 'P-14:power:1-14:60@60', {1, 14})
    assert not ok and exact == frozenset({1, 14})


def test_strict_rank_is_the_set_endpoint_rank_is_either_end():
    result = AlgorithmResult(
        algorithm='t', variant='blind', case_id='s/P-05',
        candidate_universe='device', status='ok', universe_size=100,
        ranking=[Candidate(id=10, score=0.6), Candidate(id=1, score=0.3),
                 Candidate(id=95, score=0.1)],
        diagnoses=[
            Diagnosis(components=[10, 1], probability=0.6),
            Diagnosis(components=[10, 95], probability=0.4),
        ])
    label = Label(case_id='s/P-05', nodes={10, 95}, pattern='P-5',
                  spec='P-5:10-95:x', exact=frozenset({10, 95}),
                  strict_applicable=True)
    scored = score_case(result, label)
    assert scored.rank == 1          # endpoint 10 is first
    assert scored.strict_rank == 2   # the exact edge is the second diagnosis

    node_only = AlgorithmResult(
        algorithm='t', variant='blind', case_id='s/P-05',
        candidate_universe='device', status='ok', universe_size=100,
        ranking=[Candidate(id=10, score=1.0), Candidate(id=95, score=0.2)])
    scored = score_case(node_only, label)
    assert scored.rank == 1
    assert scored.strict_rank == 101  # a node list cannot name an edge


def test_group_fault_is_not_strict_scored():
    label = Label(case_id='s/P-14', nodes={1, 14}, pattern='P-14',
                  spec='P-14:power:1-14:60@60', exact=frozenset({1, 14}),
                  strict_applicable=False)
    result = AlgorithmResult(
        algorithm='t', variant='blind', case_id='s/P-14',
        candidate_universe='device', status='ok', universe_size=10,
        ranking=[Candidate(id=1, score=1.0)])
    scored = score_case(result, label)
    assert scored.rank == 1
    assert not scored.strict_scored


def test_fold_leaves_known_codes_and_maps_real_only():
    assert fold_alarm_type('link_down') == ('link_down', 'pass')
    assert fold_alarm_type('link_up') == ('link_up', 'pass')
    assert fold_alarm_type('los') == ('link_down', 'folded')
    assert fold_alarm_type('port_down') == ('eth_disc', 'folded')
    mapped, how = fold_alarm_type('not_a_real_code')
    assert how == 'unmapped' and mapped == 'not_a_real_code'


def test_adapt_contract_synthesizes_paths_without_mutating():
    data = {'SD': {'vpns': {'vpn_0': {'devices': [1, 2, 3]}}},
            'OBS': [{'symptoms': [{'type': 'los', 'parameters': {'device': 1}}]}]}
    out, stats = adapt_contract(data, fold=True)
    assert out['SD']['vpns']['vpn_0']['path_history'][0]['path'] == [1, 2, 3]
    assert stats['paths_synthesized'] == 1
    assert stats['folded'] == 1
    assert 'path_history' not in data['SD']['vpns']['vpn_0']
    assert data['OBS'][0]['symptoms'][0]['type'] == 'los'


def test_topology_split_is_disjoint():
    cases = [Case(case_id=f't{i}/P-02', input_path=Path('unused'), domain='sim')
             for i in range(5)]
    train, test = topology_split(cases, ratio=0.8, seed=1)
    train_ids = {c.case_id.split('/')[0] for c in train}
    test_ids = {c.case_id.split('/')[0] for c in test}
    assert train_ids and test_ids
    assert not (train_ids & test_ids)
    assert train_ids | test_ids == {f't{i}' for i in range(5)}


def _run() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    failed = 0
    for test in tests:
        try:
            test()
            print(f'  ok  {test.__name__}')
        except Exception as exc:
            failed += 1
            print(f'  FAIL {test.__name__}: {type(exc).__name__}: {exc}')
    if failed:
        raise SystemExit(f'{failed} test(s) failed')
    print(f'{len(tests)} tests passed')


if __name__ == '__main__':
    _run()
