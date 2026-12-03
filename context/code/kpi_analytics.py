#!/usr/bin/env python3
"""KPI analytics for simulator device telemetry.

Computes derived signals from device_kpis_15min.csv and device_kpis_1s.csv:
  * per-node deviation scores (baseline vs recent windows)
  * pairwise device KPI correlation matrix
  * top-K correlated neighbours per device
  * timestamped temporal events (when a KPI crossed N-sigma vs baseline)

The module is used by:
  - unified_sim/translate/insight_to_algorithm_input.py - to compute the
    same signals for the unified simulator's algorithm input
"""
from __future__ import annotations
import math
from collections import defaultdict
from typing import Dict, List, Tuple, Optional

# KPI columns we treat as continuous and use for deviation/correlation math.
# Discrete/state-style columns (links_*, ospf_*, gps_lost_secs) are tracked
# separately via temporal events.
CONTINUOUS_KPIS = [
    'rssi_mean', 'rssi_min',
    'queue_depth_mean', 'queue_depth_max', 'queue_drops',
    'tx_pkts', 'rx_pkts', 'loss_ratio',
    'latency_mean_ms', 'latency_max_ms',
    'jitter_mean_ms', 'jitter_max_ms',
    'cpu_mean', 'cpu_max', 'temp_mean', 'temp_max',
    'congestion_secs', 'backpressure_secs',
    # Real-world radio KPIs (emitted by the extended
    # simulator — names converge with the real-data schema)
    'tx_power_max_dbm', 'mse_max_db', 'xpi_min_db', 'eth_capacity_min_mbps',
]

DISCRETE_KPIS = [
    'links_down_mean', 'ospf_down_mean', 'gps_lost_secs',
]

ALL_KPIS = CONTINUOUS_KPIS + DISCRETE_KPIS

# Per-KPI z-score thresholds for "anomaly event" detection (recent vs baseline)
EVENT_THRESHOLDS = {
    'rssi_mean': 3.0,        'rssi_min': 3.0,
    'queue_depth_mean': 3.0, 'queue_depth_max': 3.0, 'queue_drops': 3.0,
    'loss_ratio': 3.0,
    'latency_mean_ms': 3.0,  'latency_max_ms': 3.0,
    'jitter_mean_ms': 3.0,   'jitter_max_ms': 3.0,
    'cpu_mean': 2.5,         'cpu_max': 2.5,
    'temp_mean': 2.5,        'temp_max': 2.5,
    'congestion_secs': 2.5,  'backpressure_secs': 2.5,
    'tx_power_max_dbm': 3.0, 'mse_max_db': 3.0,
    'xpi_min_db': 3.0,       'eth_capacity_min_mbps': 2.5,
    # Discrete state KPIs: emit an event whenever they're nonzero, not just
    # when they deviate from baseline.
    'links_down_mean': 1.0,
    'ospf_down_mean':  1.0,
    'gps_lost_secs':   1.0,
}

# KPIs to scan for temporal events.  Includes both continuous and discrete
# (state) signals.
EVENT_KPIS = list(EVENT_THRESHOLDS.keys())


# Mapping from 1s CSV columns -> aggregation function used when bucketing
# them into the 15-min schema.
_BUCKET_AGG = {
    'rssi_dbm':         ('mean', 'rssi_mean'),
    'rssi_dbm_min':     ('min',  'rssi_min'),
    'queue_depth_pkts': ('mean', 'queue_depth_mean'),
    'queue_drops':      ('sum',  'queue_drops'),
    'tx_pkts':          ('sum',  'tx_pkts'),
    'rx_pkts':          ('sum',  'rx_pkts'),
    'loss_ratio':       ('mean', 'loss_ratio'),
    'latency_ms':       ('mean', 'latency_mean_ms'),
    'jitter_ms':        ('mean', 'jitter_mean_ms'),
    'links_up':         ('mean', 'links_up_mean'),
    'links_down':       ('mean', 'links_down_mean'),
    'ospf_full':        ('mean', 'ospf_full_mean'),
    'ospf_down':        ('mean', 'ospf_down_mean'),
    'cpu_pct':          ('mean', 'cpu_mean'),
    'temp_c':           ('mean', 'temp_mean'),
    'congestion':       ('sum',  'congestion_secs'),
    'backpressure':     ('sum',  'backpressure_secs'),
    'gps_lost':         ('sum',  'gps_lost_secs'),
}


def bucket_1s_to_windows(rows_1s, window_sec=60):
    """Re-bucket a list of 1-second KPI rows into wider windows.

    Each row in ``rows_1s`` must have ``time``, ``device_id`` plus the
    raw KPI columns produced by SnapDeviceKpis() in the C++ simulator.

    Returns dict ``device_id -> [window_dict, ...]`` using the same column
    names as ``device_kpis_15min.csv`` so downstream analytics can treat
    both inputs uniformly.
    """
    by_dev = defaultdict(list)
    for r in rows_1s:
        try:
            d = int(r['device_id'])
            t = float(r['time'])
        except (KeyError, ValueError, TypeError):
            continue
        by_dev[d].append((t, r))

    out: Dict[int, List[dict]] = {}
    for dev_id, samples in by_dev.items():
        samples.sort(key=lambda kv: kv[0])
        buckets: Dict[int, List[dict]] = defaultdict(list)
        for t, r in samples:
            buckets[int(t // window_sec)].append(r)

        windows = []
        for bk_idx in sorted(buckets.keys()):
            bucket = buckets[bk_idx]
            entry = {'window_start': float(bk_idx * window_sec)}
            for src_col, (op, dst_col) in _BUCKET_AGG.items():
                vals = []
                for r in bucket:
                    if src_col in r:
                        try:
                            vals.append(float(r[src_col]))
                        except (ValueError, TypeError):
                            pass
                if not vals:
                    entry[dst_col] = 0.0
                elif op == 'mean':
                    entry[dst_col] = sum(vals) / len(vals)
                elif op == 'sum':
                    entry[dst_col] = sum(vals)
                elif op == 'min':
                    entry[dst_col] = min(vals)
                elif op == 'max':
                    entry[dst_col] = max(vals)
            # Synthesise *_max columns from the corresponding mean (best
            # effort - per-second peak isn't tracked individually).
            for src_col in ('rssi_dbm', 'queue_depth_pkts', 'latency_ms',
                            'jitter_ms', 'cpu_pct', 'temp_c'):
                vals = []
                for r in bucket:
                    if src_col in r:
                        try:
                            vals.append(float(r[src_col]))
                        except (ValueError, TypeError):
                            pass
                if not vals:
                    continue
                key_map = {
                    'rssi_dbm': 'rssi_max',
                    'queue_depth_pkts': 'queue_depth_max',
                    'latency_ms': 'latency_max_ms',
                    'jitter_ms': 'jitter_max_ms',
                    'cpu_pct':  'cpu_max',
                    'temp_c':   'temp_max',
                }
                entry[key_map[src_col]] = max(vals)
            windows.append(entry)
        out[dev_id] = windows
    return out


def _safe_float(x, default=0.0):
    try:
        if x is None or x == '':
            return default
        return float(x)
    except (ValueError, TypeError):
        return default


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else 0.0


def _std(xs, mean=None):
    xs = [x for x in xs if x is not None]
    if len(xs) < 2:
        return 0.0
    m = mean if mean is not None else _mean(xs)
    var = sum((x - m) ** 2 for x in xs) / (len(xs) - 1)
    return math.sqrt(var)


def _pearson(xs, ys):
    if len(xs) != len(ys) or len(xs) < 2:
        return 0.0
    mx = _mean(xs); my = _mean(ys)
    sx = _std(xs, mx); sy = _std(ys, my)
    if sx == 0 or sy == 0:
        return 0.0
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (len(xs) - 1)
    return cov / (sx * sy)


# ---------------------------------------------------------------------------
# 1.  Per-node deviation scores
# ---------------------------------------------------------------------------

def compute_per_node_deviations(
    device_kpis: Dict[int, List[dict]],
    baseline_windows: int = 3,
    recent_windows: int = 3,
    kpis: Optional[List[str]] = None,
) -> Dict[int, dict]:
    """For each device compute a per-KPI deviation (recent vs baseline) and an
    aggregate score in [0, 1].

    Args:
        device_kpis: dict device_id -> list of 15-min window dicts
                     (each dict has 'window_start' + KPI columns)
        baseline_windows: number of leading windows defining the baseline
        recent_windows:   number of trailing windows defining the recent state

    Returns:
        dict device_id -> {
            'aggregate_score': float in [0, 1],   # overall deviation
            'per_kpi': dict KPI -> {
                'baseline_mean': float,
                'recent_mean':   float,
                'z_score':       float,           # (recent_mean - baseline_mean) / baseline_std
                'delta_pct':     float,           # percentage change
            },
            'top_kpis': list of (kpi_name, z_score) sorted by |z| desc
        }
    """
    results: Dict[int, dict] = {}
    for dev_id, windows in device_kpis.items():
        if not windows:
            results[dev_id] = {'aggregate_score': 0.0, 'per_kpi': {}, 'top_kpis': []}
            continue
        windows = sorted(windows, key=lambda w: _safe_float(w.get('window_start')))
        if len(windows) < baseline_windows + recent_windows:
            half = max(1, len(windows) // 2)
            base = windows[:half]
            recent = windows[-half:]
        else:
            base = windows[:baseline_windows]
            recent = windows[-recent_windows:]

        per_kpi: Dict[str, dict] = {}
        z_scores = []
        for col in (kpis if kpis is not None else ALL_KPIS):
            base_vals = [_safe_float(w.get(col)) for w in base]
            recent_vals = [_safe_float(w.get(col)) for w in recent]
            b_mean = _mean(base_vals); b_std = _std(base_vals, b_mean)
            r_mean = _mean(recent_vals)
            if b_std > 1e-9:
                z = (r_mean - b_mean) / b_std
            elif abs(r_mean - b_mean) > 1e-9:
                # baseline was perfectly flat but value moved -> strong signal
                z = 5.0 if r_mean > b_mean else -5.0
            else:
                z = 0.0
            delta_pct = ((r_mean - b_mean) / b_mean * 100.0) if abs(b_mean) > 1e-9 else 0.0
            per_kpi[col] = {
                'baseline_mean': round(b_mean, 4),
                'recent_mean': round(r_mean, 4),
                'z_score': round(z, 3),
                'delta_pct': round(delta_pct, 2),
            }
            z_scores.append(abs(z))

        # Aggregate score = mean of the K largest |z| (capped at 5),
        # normalised to [0, 1].  Top-K rewards focused anomalies where
        # only a handful of KPIs spike (typical of single-fault scenarios)
        # instead of diluting them across the full ~24-KPI vector.
        if z_scores:
            top_k = sorted(z_scores, reverse=True)[:5]
            agg_raw = sum(min(z, 5.0) for z in top_k) / len(top_k)
            agg = agg_raw / 5.0
        else:
            agg = 0.0

        top_kpis = sorted(
            ((k, v['z_score']) for k, v in per_kpi.items()),
            key=lambda kv: abs(kv[1]),
            reverse=True,
        )[:5]

        results[dev_id] = {
            'aggregate_score': round(agg, 4),
            'per_kpi': per_kpi,
            'top_kpis': [(k, round(z, 3)) for k, z in top_kpis],
        }
    return results


def compute_per_node_deviations_vs_baseline(
    baseline_device_kpis: Dict[int, List[dict]],
    scenario_device_kpis: Dict[int, List[dict]],
    kpis: Optional[List[str]] = None,
) -> Dict[int, dict]:
    """Cross-sim per-node KPI deviation.

    For every device and every KPI, the BASELINE sim defines what 'normal'
    looks like for that specific device (mean and std across all baseline
    windows).  Each KPI value in the scenario sim is then z-scored against
    that node-specific baseline.  Aggregated per device by the top-K largest
    |z|.

    This is the right baseline for fault localisation:
      - the BASELINE sim is the network-wide normal
      - per-node KPI deviation is measured against that same baseline
    so the scenario isn't being judged against its own (possibly already-
    faulted) early window.

    Returns same shape as compute_per_node_deviations().
    """
    results: Dict[int, dict] = {}
    all_devs = set(baseline_device_kpis.keys()) | set(scenario_device_kpis.keys())
    for dev_id in all_devs:
        b_windows = sorted(baseline_device_kpis.get(dev_id, []),
                           key=lambda w: _safe_float(w.get('window_start')))
        s_windows = sorted(scenario_device_kpis.get(dev_id, []),
                           key=lambda w: _safe_float(w.get('window_start')))
        if not b_windows or not s_windows:
            results[dev_id] = {'aggregate_score': 0.0, 'per_kpi': {}, 'top_kpis': []}
            continue
        per_kpi: Dict[str, dict] = {}
        z_scores = []
        for col in (kpis if kpis is not None else ALL_KPIS):
            b_vals = [_safe_float(w.get(col)) for w in b_windows]
            s_vals = [_safe_float(w.get(col)) for w in s_windows]
            b_mean = _mean(b_vals); b_std = _std(b_vals, b_mean)
            s_mean = _mean(s_vals)
            if b_std > 1e-9:
                z = (s_mean - b_mean) / b_std
            elif abs(s_mean - b_mean) > 1e-9:
                z = 5.0 if s_mean > b_mean else -5.0
            else:
                z = 0.0
            delta_pct = ((s_mean - b_mean) / b_mean * 100.0) if abs(b_mean) > 1e-9 else 0.0
            per_kpi[col] = {
                'baseline_mean': round(b_mean, 4),
                'scenario_mean': round(s_mean, 4),
                'z_score': round(z, 3),
                'delta_pct': round(delta_pct, 2),
            }
            z_scores.append(abs(z))

        if z_scores:
            top_k = sorted(z_scores, reverse=True)[:5]
            agg_raw = sum(min(z, 5.0) for z in top_k) / len(top_k)
            agg = agg_raw / 5.0
        else:
            agg = 0.0
        top_kpis = sorted(
            ((k, v['z_score']) for k, v in per_kpi.items()),
            key=lambda kv: abs(kv[1]),
            reverse=True,
        )[:5]
        results[dev_id] = {
            'aggregate_score': round(agg, 4),
            'per_kpi': per_kpi,
            'top_kpis': [(k, round(z, 3)) for k, z in top_kpis],
        }
    return results


# ---------------------------------------------------------------------------
# 2.  Pairwise device KPI correlation matrix
# ---------------------------------------------------------------------------

def compute_kpi_correlation_matrix(
    device_kpis: Dict[int, List[dict]],
    node_ids: Optional[List[int]] = None,
    continuous: Optional[List[str]] = None,
    discrete: Optional[List[str]] = None,
) -> Tuple[List[int], List[List[float]]]:
    """Compute |Pearson correlation| of each device pair across continuous KPI
    time-series, averaged over KPIs.

    Returns:
        (node_ids_sorted, matrix as nested list)
    """
    if node_ids is None:
        node_ids = sorted(device_kpis.keys())
    if continuous is None:
        continuous = CONTINUOUS_KPIS
    if discrete is None:
        discrete = DISCRETE_KPIS
    n = len(node_ids)
    matrix = [[0.0] * n for _ in range(n)]
    counts = [[0] * n for _ in range(n)]

    series_per_dev: Dict[int, Dict[str, list]] = {nid: {} for nid in node_ids}
    for nid in node_ids:
        windows = sorted(device_kpis.get(nid, []),
                         key=lambda w: _safe_float(w.get('window_start')))
        # Continuous KPIs plus discrete-state series (links_down, ospf_down,
        # gps_lost) - the latter are informative even though binary/discrete.
        for col in list(continuous) + list(discrete):
            series_per_dev[nid][col] = [_safe_float(w.get(col)) for w in windows]

    correlation_cols = list(continuous) + list(discrete)

    for col in correlation_cols:
        for i, na in enumerate(node_ids):
            xs = series_per_dev[na].get(col, [])
            if len(xs) < 2 or _std(xs) == 0:
                continue
            for j in range(i + 1, n):
                nb = node_ids[j]
                ys = series_per_dev[nb].get(col, [])
                if len(ys) < 2 or _std(ys) == 0:
                    continue
                k = min(len(xs), len(ys))
                if k < 2:
                    continue
                r = _pearson(xs[:k], ys[:k])
                if not math.isnan(r):
                    matrix[i][j] += abs(r)
                    matrix[j][i] += abs(r)
                    counts[i][j] += 1
                    counts[j][i] += 1

    # Average and normalise
    mx = 0.0
    for i in range(n):
        for j in range(n):
            if counts[i][j] > 0:
                matrix[i][j] /= counts[i][j]
                if matrix[i][j] > mx:
                    mx = matrix[i][j]
    if mx > 0:
        for i in range(n):
            for j in range(n):
                matrix[i][j] /= mx
    return node_ids, matrix


# ---------------------------------------------------------------------------
# 3.  Correlated-neighbour detection
# ---------------------------------------------------------------------------

def detect_correlated_neighbours(
    node_ids: List[int],
    corr_matrix: List[List[float]],
    deviations: Dict[int, dict],
    deviation_floor: Optional[float] = None,
    correlation_floor: float = 0.30,
    top_k: int = 5,
    deviation_percentile: float = 80.0,
    min_deviation_floor: float = 0.05,
) -> Dict[int, List[dict]]:
    """For each device with non-trivial deviation, list the top-K other
    devices whose KPI time-series most strongly co-vary with it.

    The deviation threshold is *adaptive*: by default we keep only the
    top-percentile-most-deviated devices (default 80th percentile of
    aggregate scores), with a hard floor of ``min_deviation_floor`` to
    avoid surfacing pure noise from completely quiet runs.  Pass an
    explicit ``deviation_floor`` to override the adaptive logic.

    Returns:
        dict device_id -> list of {'neighbour': int, 'correlation': float,
                                    'neighbour_deviation': float}
    """
    scores = [deviations.get(nid, {}).get('aggregate_score', 0.0) for nid in node_ids]

    if deviation_floor is None:
        if scores:
            sorted_scores = sorted(scores)
            idx_p = int(len(sorted_scores) * deviation_percentile / 100.0)
            idx_p = min(max(idx_p, 0), len(sorted_scores) - 1)
            adaptive = sorted_scores[idx_p]
            deviation_floor = max(adaptive, min_deviation_floor)
        else:
            deviation_floor = min_deviation_floor

    out: Dict[int, List[dict]] = {}
    idx = {nid: i for i, nid in enumerate(node_ids)}
    for nid in node_ids:
        dev = deviations.get(nid, {}).get('aggregate_score', 0.0)
        if dev < deviation_floor:
            continue
        i = idx[nid]
        candidates = []
        for j, other in enumerate(node_ids):
            if other == nid:
                continue
            r = corr_matrix[i][j]
            if r < correlation_floor:
                continue
            other_dev = deviations.get(other, {}).get('aggregate_score', 0.0)
            candidates.append({
                'neighbour': other,
                'correlation': round(r, 4),
                'neighbour_deviation': round(other_dev, 4),
            })
        candidates.sort(key=lambda c: c['correlation'], reverse=True)
        out[nid] = candidates[:top_k]
    return out


# ---------------------------------------------------------------------------
# 4.  Temporal anomaly events (timestamped explanations)
# ---------------------------------------------------------------------------

def extract_temporal_events(
    device_kpis: Dict[int, List[dict]],
    baseline_windows: int = 3,
    thresholds: Optional[Dict[str, float]] = None,
    discrete: Optional[List[str]] = None,
) -> List[dict]:
    """Walk each device's KPI windows and emit an event whenever a KPI value
    in a given window deviates by more than the per-KPI z-threshold from the
    device's own baseline.

    Each event records (device_id, window_start, kpi, value, baseline_mean,
    z_score, severity).  Useful for both downstream RCA and for
    operator-facing "what happened when" timelines.

    Returns:
        list of events sorted by window_start.
    """
    events = []
    if thresholds is None:
        thresholds = EVENT_THRESHOLDS
    if discrete is None:
        discrete = {'links_down_mean', 'ospf_down_mean', 'gps_lost_secs'}
    discrete = set(discrete)
    event_kpis = list(thresholds.keys())
    for dev_id, windows in device_kpis.items():
        windows = sorted(windows, key=lambda w: _safe_float(w.get('window_start')))
        if len(windows) < baseline_windows + 1:
            continue
        base = windows[:baseline_windows]
        for col in event_kpis:
            base_vals = [_safe_float(w.get(col)) for w in base]
            b_mean = _mean(base_vals); b_std = _std(base_vals, b_mean)
            threshold = thresholds.get(col, 3.0)
            for w in windows[baseline_windows:]:
                v = _safe_float(w.get(col))
                if col in discrete:
                    # Discrete-state KPI: any nonzero value above its
                    # baseline (typically 0) is a real event.
                    if v > b_mean + 1e-6:
                        # Severity scales with the absolute value.
                        if v >= 2.0:
                            sev = 'critical'
                        elif v >= 1.0:
                            sev = 'major'
                        else:
                            sev = 'minor'
                        events.append({
                            'device_id': dev_id,
                            'window_start': _safe_float(w.get('window_start')),
                            'kpi': col,
                            'value': round(v, 4),
                            'baseline_mean': round(b_mean, 4),
                            'z_score': round(float(v - b_mean), 3),
                            'severity': sev,
                        })
                    continue
                # Continuous KPI: z-score based.
                if b_std > 1e-9:
                    z = (v - b_mean) / b_std
                elif abs(v - b_mean) > 1e-9:
                    z = 5.0 if v > b_mean else -5.0
                else:
                    z = 0.0
                if abs(z) >= threshold:
                    if abs(z) >= threshold * 2:
                        sev = 'critical'
                    elif abs(z) >= threshold * 1.3:
                        sev = 'major'
                    else:
                        sev = 'minor'
                    events.append({
                        'device_id': dev_id,
                        'window_start': _safe_float(w.get('window_start')),
                        'kpi': col,
                        'value': round(v, 4),
                        'baseline_mean': round(b_mean, 4),
                        'z_score': round(z, 3),
                        'severity': sev,
                    })
    events.sort(key=lambda e: (e['window_start'], e['device_id'], e['kpi']))
    return events
