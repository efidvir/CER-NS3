#!/usr/bin/env python3
"""Project real alarm codes onto the vocabulary magneton-25 actually learns.

The learner keys distributions on the alarm-type string. A code that never
occurred in simulation returns an empty distribution and is dropped, so a
simulation-trained model scores a real incident as if those alarms had not
been raised.

``fold_sim_code`` is the wrong tool here: it collapses ``link_up`` into
``link_down``, and magneton-25 models those as two alarm types. This map
only rewrites codes that are absent from the vendored tier vocabulary.
Codes the vocabulary already contains pass through, clears included.

Where ``real_data_adapter.mapping.ALARM_MAPPING`` names a simulator
counterpart, that counterpart is used (``port_down`` -> ``eth_disc``).
Real-only codes take the nearest condition the simulator does emit:

* loss-of-signal / unavailable / protection  -> ``link_down``
* modem, XPIC, RDI, PM threshold             -> ``rf_marginal``
* hardware fault                             -> ``interface_errors``
* NE unreachable                             -> ``power_fail``
* BGP / LDP adjacency                        -> ``ospf_neighbor_down``
  (``bgp_peer_down`` is not in their vocabulary)
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from vendor.magneton25.fault_localization.ScenarioDataClasses import ALARM_TYPE_TO_TIER

#: Real or canonical code -> simulator code present in the vendored vocabulary.
REAL_TO_SIM = {
    'port_down': 'eth_disc',
    'temperature_alarm': 'temperature_high',
    'power_fault': 'power_fail',
    'bgp_neighbor_down': 'ospf_neighbor_down',
    'mpls_ldp_down': 'ospf_neighbor_down',
    'los': 'link_down',
    'lof': 'link_down',
    'radio_uas': 'link_down',
    'ais': 'link_down',
    'protection_fail': 'link_down',
    'trail_alarm': 'link_down',
    'modem_unlock': 'rf_marginal',
    'rdi': 'rf_marginal',
    'xpic_invalid': 'rf_marginal',
    'pm_threshold': 'rf_marginal',
    'hw_fault': 'interface_errors',
    'ne_unreachable': 'power_fail',
    'tx_power_anomaly': 'low_rssi',
    'atpc_anomaly': 'low_rssi',
}


def fold_alarm_type(code: str) -> tuple[str, str]:
    """Return ``(code, how)`` with ``how`` in pass / folded / unmapped."""
    raw = str(code or '').strip().lower()
    if raw in ALARM_TYPE_TO_TIER:
        return raw, 'pass'
    mapped = REAL_TO_SIM.get(raw)
    if mapped and mapped in ALARM_TYPE_TO_TIER:
        return mapped, 'folded'
    return raw, 'unmapped'


def adapt_contract(data: dict, fold: bool) -> tuple[dict, dict]:
    """Copy a contract into the shape ``Scenario`` parses.

    Synthesizes ``path_history`` from ``devices`` when the real-data builder
    omitted it, and optionally rewrites alarm types. The caller's object is
    not modified.
    """
    out = copy.deepcopy(data)
    stats = {'folded': 0, 'unmapped': 0, 'paths_synthesized': 0, 'passed': 0,
             'device_filled': 0}
    vpns = (out.get('SD') or {}).get('vpns') or {}
    for vpn in vpns.values():
        if vpn.get('path_history'):
            continue
        devs = [d for d in (vpn.get('devices') or [])]
        if len(devs) >= 2:
            vpn['path_history'] = [{'timestamp': 0.0, 'path': list(devs), 'active': True}]
            stats['paths_synthesized'] += 1
    for obs in out.get('OBS') or []:
        for sym in obs.get('symptoms') or []:
            params = sym.setdefault('parameters', {})
            if 'device' not in params and sym.get('location') is not None:
                params['device'] = sym['location']
                stats['device_filled'] += 1
            if not fold:
                continue
            mapped, how = fold_alarm_type(sym.get('type') or '')
            if how == 'folded':
                sym['type'] = mapped
                stats['folded'] += 1
            elif how == 'unmapped':
                stats['unmapped'] += 1
            else:
                stats['passed'] += 1
    return out, stats
