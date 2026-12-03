#!/usr/bin/env python3
"""The modelled-symptom set the Magneton diagnoser scores against.

Why this exists
---------------
``alg_sfl_based/modelled_symptoms.json`` models exactly one symptom type
(``packet_loss``, bounded on a ``loss_percent`` parameter).  Every other
alarm the programme emits is discarded before the error vector is built, so
the diagnoser is inert on most simulated patterns.

The model is Magneton's own and is not tuned on accuracy.  It is built from:

* ``real_data_adapters.alarm_vocabulary.ALL_CODES`` -- the union of every
  code the simulator emits and every canonical target of the
  vendor mappings.
* the causal/symptom classes and their weights (causal 2.5, symptom 0.5,
  default 1.0) defined in this file.

Fuzzy error assignment
----------------------
Spectrum-based diagnosis wants a graded error in [0, 1] per component.
Three cases, in priority order:

1. **Graded** -- the symptom carries a numeric parameter, so a real fuzzy
   ramp between published bounds is used.  This is the faithful path and
   the only one the vendored code implemented.
2. **Ordinal** -- no numeric magnitude but a severity or a duration, which
   is the situation for every real alarm (parameters are ``idu``,
   ``port``, ``duration_s``, ``severity``).
3. **Categorical** -- a binary condition (a radio link is either broken or
   not).  Error is the code's class weight, normalized so a causal code
   saturates at 1.0.

The result is written as a data file, so it is auditable and hand-editable
without touching code.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .repo import ensure_paths

ensure_paths()

from real_data_adapters.alarm_vocabulary import ALL_CODES, fold_sim_code  # noqa: E402

_CAUSAL_W = 2.5
_SYMPTOM_W = 0.5
_DEFAULT_W = 1.0
_CAUSAL_CODES = {
    'link_down', 'link_up', 'ospf_neighbor_down', 'ospf_adj_lost',
    'bgp_peer_down', 'interface_errors', 'interface_down', 'port_down',
    'power_fail', 'dc_undervolt_alarm', 'psu_fail', 'poe_fail',
    'rf_marginal', 'low_rssi', 'rf_tx_not_allowed', 'rf_fade', 'modem_lock_lost',
    'time_reference_lost', 'gps_lost', 'sync_lost', 'pll_unlock',
    'laser_fail', 'sfp_fail', 'los',
    'acl_drops', 'acl_block', 'dscp_drop', 'cpu_high', 'mem_high',
    'route_flap', 'bgp_flap', 'mac_flap', 'storm_control', 'rate_limit',
    'session_table_full', 'tcp_rst_storm',
    'modem_unlock', 'rdi', 'xpic_invalid', 'mpls_ldp_down', 'radio_uas',
    'lof', 'ne_unreachable', 'tx_power_anomaly', 'atpc_anomaly',
    'temperature_alarm', 'power_fault', 'hw_fault', 'bgp_neighbor_down',
    'protection_fail',
}
_SYMPTOM_CODES = {
    'high_jitter', 'high_jitter_clear', 'mos_drop', 'mos_drop_clear',
    'voice_gap', 'voice_gap_clear', 'high_rtt', 'high_rtt_clear',
    'high_latency', 'ping_loss', 'ping_failure', 'packet_loss',
    'ttl_expired_tx', 'ttl_expired_rx', 'ttl_expired_tx_clear',
    'ttl_expired_rx_clear', 'tcp_retransmits', 'out_of_order_packets',
    'queue_drop', 'buffer_overflow', 'rebuffering',
    'no_data_traffic', 'no_data_traffic_clear', 'vpn_unstable',
    'vpn_timeout', 'download_freeze',
    'ais', 'trail_alarm', 'pm_threshold',
}

DEFAULT_PATH = Path(__file__).resolve().parent / 'symptom_model.json'

#: Graded parameters, in the order they are tried.  ``bounds`` are
#: (lower, upper) on the parameter's own scale; ``invert`` marks parameters
#: where *smaller* is worse (a received level falling below a threshold).
#:
#: ``loss_percent`` bounds are the vendored values from
#: ``alg_sfl_based/modelled_symptoms.json`` -- unchanged, so simulated
#: packet-loss symptoms score exactly as before.  ``loss_ratio`` is the same
#: quantity under the name the current exporter actually writes.
GRADED_PARAMS: list[dict[str, Any]] = [
    {'param': 'loss_percent', 'bounds': (0.5, 30.0)},
    {'param': 'loss_ratio', 'bounds': (0.5, 30.0)},
    {'param': 'drops', 'bounds': (1.0, 1000.0)},
    {'param': 'dropped_packets', 'bounds': (1.0, 1000.0)},
    # RF margin: rssi below threshold.  Scored on the shortfall in dB.
    {'param': 'rssi', 'reference': 'threshold', 'bounds': (0.0, 10.0), 'invert': True},
    {'param': 'rssi_dbm', 'reference': 'threshold_dbm', 'bounds': (0.0, 10.0), 'invert': True},
]

#: Ordinal fallbacks for alarms that carry no magnitude.  Duration bounds
#: come from the real-data alarm-hygiene statistics:
#: 60 s is the debounce floor below which events are flapping rather
#: than incident signal, and 900 s is one PM window, by which point the
#: condition is sustained.
DURATION_BOUNDS = (60.0, 900.0)
SEVERITY_SCALE = {'critical': 1.0, 'major': 0.75, 'minor': 0.4,
                  'warning': 0.25, 'indeterminate': 0.5, 'cleared': 0.0}


def _class_weight(code: str) -> tuple[str, float]:
    """Classify a code as causal, causal_clear, symptom or default, with its weight."""
    c = str(code).strip().lower()
    if c in _CAUSAL_CODES:
        return 'causal', _CAUSAL_W
    if c in _SYMPTOM_CODES:
        return 'symptom', _SYMPTOM_W
    base, _ = fold_sim_code(c)
    if base in _CAUSAL_CODES:
        return 'causal_clear', _CAUSAL_W * 0.8
    if base in _SYMPTOM_CODES:
        return 'symptom', _SYMPTOM_W
    return 'default', _DEFAULT_W


def build_model(codes: list[str] | None = None) -> dict[str, Any]:
    """Derive the modelled-symptom set from the shared vocabulary."""
    codes = sorted(set(codes or ALL_CODES))
    entries = []
    for code in codes:
        cls, weight = _class_weight(code)
        entries.append({
            'type': code,
            'class': cls,
            # Normalized so a causal code saturates the error vector and a
            # pure downstream indication contributes a fraction of it.
            'categorical_error': round(min(weight / _CAUSAL_W, 1.0), 4),
        })
    return {
        'provenance': {
            'codes_from': 'real_data_adapters.alarm_vocabulary.ALL_CODES',
            'classes_from': 'magneton_runner/symptom_model.py (causal/symptom split, weights 2.5/0.5/1.0)',
            'class_weights': {'causal': _CAUSAL_W, 'symptom': _SYMPTOM_W,
                              'default': _DEFAULT_W},
            'note': 'Generated by magneton_runner/symptom_model.py. Regenerate rather '
                    'than hand-editing when the vocabulary changes.',
        },
        'graded_params': GRADED_PARAMS,
        'duration_bounds': list(DURATION_BOUNDS),
        'severity_scale': SEVERITY_SCALE,
        'modelled_symptoms': entries,
    }


def load_model(path: str | Path | None = None) -> dict[str, Any]:
    """Load the model, generating it on first use."""
    path = Path(path) if path else DEFAULT_PATH
    if not path.is_file():
        model = build_model()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(model, indent=1), encoding='utf-8')
        return model
    return json.loads(path.read_text(encoding='utf-8'))


def _ramp(value: float, lo: float, hi: float) -> float:
    """The vendored fuzzy ramp: 0 below ``lo``, 1 above ``hi``, linear between."""
    if hi <= lo:
        return 1.0 if value >= hi else 0.0
    if value < lo:
        return 0.0
    if value > hi:
        return 1.0
    return (value - lo) / (hi - lo)


class SymptomModel:
    """Maps a symptom instance to a fuzzy error in [0, 1]."""

    def __init__(self, model: dict[str, Any] | None = None) -> None:
        self.model = model or load_model()
        self.entries = {e['type']: e for e in self.model['modelled_symptoms']}
        self.graded = self.model.get('graded_params', GRADED_PARAMS)
        self.duration_bounds = tuple(self.model.get('duration_bounds', DURATION_BOUNDS))
        self.severity = {k.lower(): v for k, v in
                         self.model.get('severity_scale', SEVERITY_SCALE).items()}
        #: Per-run tally of how each symptom was scored, so a result can
        #: state on what evidence its error vector was built.
        self.counters: dict[str, int] = {}

    def _bump(self, key: str) -> None:
        self.counters[key] = self.counters.get(key, 0) + 1

    def is_modelled(self, code: Any) -> bool:
        return str(code).strip().lower() in self.entries

    def is_clear(self, code: Any) -> bool:
        """True for recovery events (``*_clear``, ``link_up``, ...).

        Clears are deliberately unmodelled: a fault signature is the raising
        of a condition, and scoring its clearance as error would credit the
        component for recovering.  Separated from genuine vocabulary gaps so
        the two are not confused in the diagnostics -- roughly half of the
        simulated alarm stream is clears.
        """
        c = str(code).strip().lower()
        return fold_sim_code(c)[1]

    def fuzzy_error(self, symptom: dict[str, Any]) -> float | None:
        """Fuzzy error for one symptom, or ``None`` if the code is unmodelled."""
        code = str(symptom.get('type') or '').strip().lower()
        entry = self.entries.get(code)
        if entry is None:
            self._bump('unmodelled')
            return None
        params = symptom.get('parameters') or {}

        # 1. graded -- a real magnitude is available
        for spec in self.graded:
            if spec['param'] not in params:
                continue
            try:
                value = float(params[spec['param']])
            except (TypeError, ValueError):
                continue
            lo, hi = spec['bounds']
            ref = spec.get('reference')
            if spec.get('invert'):
                # Shortfall below a threshold, in the parameter's own units.
                if ref is None or ref not in params:
                    continue
                try:
                    value = float(params[ref]) - value
                except (TypeError, ValueError):
                    continue
            self._bump(f'graded:{spec["param"]}')
            return _ramp(value, lo, hi)

        # 2. ordinal -- duration, then severity
        if 'duration_s' in params:
            try:
                self._bump('ordinal:duration_s')
                return _ramp(float(params['duration_s']), *self.duration_bounds)
            except (TypeError, ValueError):
                pass
        sev = str(params.get('severity') or '').strip().lower()
        if sev in self.severity:
            self._bump('ordinal:severity')
            return self.severity[sev] * entry['categorical_error']

        # 3. categorical -- the condition is binary; use its class weight
        self._bump(f'categorical:{entry["class"]}')
        return float(entry['categorical_error'])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', default=str(DEFAULT_PATH), help='where to write the model')
    ap.add_argument('--force', action='store_true', help='overwrite an existing model')
    args = ap.parse_args()

    out = Path(args.out)
    if out.is_file() and not args.force:
        print(f'{out} exists; pass --force to regenerate')
        return 1
    model = build_model()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, indent=1), encoding='utf-8')
    by_class: dict[str, int] = {}
    for e in model['modelled_symptoms']:
        by_class[e['class']] = by_class.get(e['class'], 0) + 1
    print(f'wrote {out} with {len(model["modelled_symptoms"])} modelled symptom types')
    print('by class:', dict(sorted(by_class.items())))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
