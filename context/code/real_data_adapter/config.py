"""KPI schema of the algorithm input: names, thresholds and gap filling.  The translator reads it."""
import os

# ---------------------------------------------------------------------------
# Real KPI schema (per site per 15-min window, aggregated across radio
# links / IDUs at the site — worst-link semantics for fault detection).
#
# This REPLACES the simulator schema: most sim KPIs (queue depth, latency,
# jitter, CPU, temperature, GPS) do not exist in this data, and the best
# real KPIs (MSE, XPI, ACM capacity) never existed in the sim.
# ---------------------------------------------------------------------------
REAL_CONTINUOUS_KPIS = [
    'rsl_min_dbm',            # min over links of Min Received Signal Level
    'rsl_max_dbm',            # max over links of Max Received Signal Level
    'mse_max_db',             # max over links of Max MSE (worst modem SNR)
    'xpi_min_db',             # min over links of Min XPI (worst cross-pol)
    'tx_power_max_dbm',       # max over links of Max Tx Power (ATPC push)
    'bbe',                    # sum of Background Block Errors
    'es_s',                   # sum of Errored Seconds
    'ses_s',                  # sum of Severely Errored Seconds
    'eth_capacity_min_mbps',  # min over AIR ports of Mean Eth Tx Capacity
    'eth_util_max_pct',       # max Ethernet utilization
    'eth_tput_mean_mbps',     # mean Ethernet throughput
]

# Derived features from previously-unused PM columns.  ALL are computed by
# the translator and exported in DEVICE_KPIS; only the
# ACTIVE subset is also part of REAL_ALL_KPIS (deviation/correlation input).
# The ACTIVE subset is the radio pair plus path_loss_max_db: the Eth-side
# and flap features flood per-site deviations with chronic noise, and
# efs_min_ratio is redundant with es/ses/uas.
DERIVED_KPIS = [
    'atpc_swing_db',          # max Tx power - min Tx power (ATPC hunting = fading)
    'mse_spread_db',          # max MSE - min MSE (modem instability)
    'eth_rx_tput_mean_mbps',  # mean Rx throughput (direction previously unused)
    'eth_asym_pct',           # 100*|Tx-Rx|/(Tx+Rx) throughput asymmetry (P-4/P-5 proxy)
    'eth_saturation_pct',     # 100*tput/ACM-capacity (queueing/congestion proxy, P-3)
    'alarm_flap_rate',        # alarms raised per 15-min window (chronic flapping)
    'path_loss_max_db',       # max over links of (far-end max Tx - local max RSL):
                              #   rising = genuine path fade; RSL drop at flat path
                              #   loss = far-end equipment (RSL/Tx decoupling)
    'efs_min_ratio',          # min over links of EFS/900 (availability trend)
]
ACTIVE_DERIVED_KPIS = ['atpc_swing_db', 'mse_spread_db',
                       'path_loss_max_db']

# Catalog Tier-1 KPIs: new
# OBSERVABLES, exported always in DEVICE_KPIS and eligible for temporal
# events, but kept OUT of REAL_ALL_KPIS by default; activation into the
# deviation/correlation input is a separate decision (flip via
# ACTIVE_CATALOG_KPIS).
#   pm_silence_ratio      (1.1) fraction of the site's normal PM reporting
#                         missing this window; ffill/bfill hid this from
#                         every site channel — verified defect
#   n_links_degraded      (1.2) links with UAS>0 or RSL < clear-air median
#                         − 6 dB; breaks worst-link blindness
#   fade_depth_max_db     (3.1) deepest per-link fade below clear-air median
#   rsl_second_worst_dbm  (1.2) second-worst link RSL (multi-link failure)
#   alarm_active_at_start (3.2) alarms raised-but-not-cleared at window start
CATALOG_KPIS = [
    'pm_silence_ratio', 'n_links_degraded', 'fade_depth_max_db',
    'rsl_second_worst_dbm', 'alarm_active_at_start',
]
ACTIVE_CATALOG_KPIS: list = [       # empty until validated on both sets
    s for s in os.environ.get('MWU_ACTIVE_CATALOG', '').split(',')
    if s.strip()
]

# Gap-fill semantics for build_device_kpis: these KPIs must NOT be
# forward-filled across missing windows (that would fabricate exactly the
# signal they carry).  Value = what an entirely-absent window means;
# None = leave NaN for the ordinary ffill/bfill (a level, not an event).
GAP_FILL_KPIS = {
    'pm_silence_ratio': 1.0,        # absent window = fully silent
    'n_links_degraded': 0.0,
    'fade_depth_max_db': 0.0,
    'rsl_second_worst_dbm': None,
    'alarm_active_at_start': 0.0,
}

REAL_CONTINUOUS_KPIS = (REAL_CONTINUOUS_KPIS + ACTIVE_DERIVED_KPIS
                        + ACTIVE_CATALOG_KPIS)
REAL_DISCRETE_KPIS = [
    'uas_s',                  # sum of Unavailable Seconds (state-style)
]
REAL_ALL_KPIS = REAL_CONTINUOUS_KPIS + REAL_DISCRETE_KPIS

# Per-KPI z thresholds for temporal event emission.
REAL_EVENT_THRESHOLDS = {
    'rsl_min_dbm': 3.0, 'rsl_max_dbm': 3.5,
    'mse_max_db': 3.0, 'xpi_min_db': 3.0,
    'tx_power_max_dbm': 3.0,
    'bbe': 3.0, 'es_s': 3.0, 'ses_s': 3.0,
    'eth_capacity_min_mbps': 2.5,   # ACM downshift — very diagnostic
    'eth_util_max_pct': 3.5, 'eth_tput_mean_mbps': 3.5,
    'atpc_swing_db': 3.0, 'mse_spread_db': 3.0,
    'eth_rx_tput_mean_mbps': 3.5, 'eth_asym_pct': 3.0,
    'eth_saturation_pct': 3.0,
    'alarm_flap_rate': 2.5,         # bursts of alarm churn
    'path_loss_max_db': 3.0, 'efs_min_ratio': 2.0,
    'uas_s': 1.0,                   # any unavailability is an event
    # catalog Tier-1 observables (baselines are near-constant, so any real
    # movement hits the flat-baseline forced z of ±5 and fires)
    'pm_silence_ratio': 2.5,
    'n_links_degraded': 2.5,
    'fade_depth_max_db': 3.0,
    'rsl_second_worst_dbm': 3.0,
    'alarm_active_at_start': 3.0,
}
