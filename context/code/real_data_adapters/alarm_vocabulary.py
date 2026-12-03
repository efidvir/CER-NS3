#!/usr/bin/env python3
"""
Canonical alarm vocabulary — the UNION of every alarm code the project has
ever emitted or ingested, so real and simulated datasets share one one-hot
feature space.

Three sources, merged:
  SIM     : every base code raised by ``LogAlarm(...)`` in the first simulator
            (``*_clear`` / ``*_up`` / ``*_restored`` twins are the clear
            events of the same condition and are NOT separate features —
            they are folded into their base code, see CLEAR_SUFFIXES)
  VENDOR2 : canonical codes for the alarms of another vendor's management system
  CERAGON : canonical codes for the Ceragon NMS native_probable_cause
            strings (CERAGON_ALARM_MAP below)

If the simulator gains a new LogAlarm code, add it
to SIM_CODES; if a new vendor mapping is added, add its targets here.
"""
from __future__ import annotations
import re

# --- simulator base codes (first simulator, clears folded)
SIM_CODES = sorted({
    'acl_drops', 'application_timeout', 'cpu_high', 'dc_undervolt_alarm',
    'device_reboot', 'download_freeze', 'download_reset', 'eth_bkp',
    'eth_cong', 'eth_disc', 'eth_queue_drop', 'gps_lost', 'high_jitter',
    'high_latency', 'high_rtt', 'interface_errors', 'link_down',
    'low_mos_score', 'low_rssi', 'low_snr', 'modem_unlock', 'mos_drop',
    'mtu_exceeded', 'no_client_traffic', 'no_data_traffic',
    'ospf_cost_misconfig', 'ospf_neighbor_down', 'ospf_neighbor_state',
    'out_of_order_packets', 'packet_loss', 'pause_frames_rx',
    'pause_frames_tx', 'ping_failure', 'ping_loss', 'power_fail',
    'power_sag_detected', 'queue_build_up', 'queue_occupancy', 'radio_uas',
    'rf_marginal', 'rf_tx_not_allowed', 'session_table_full',
    'tcp_resets_sent', 'tcp_retransmits', 'tcp_rst_received',
    'temperature_high', 'time_reference_lost', 'ttl_expired_rx',
    'ttl_expired_tx', 'video_stutter', 'voice_gap', 'vpn_timeout',
    'vpn_unstable', 'xpic_invalid',
})

# --- another vendor: canonical codes + 'other'
VENDOR2_CODES = sorted({
    'ais', 'atpc_anomaly', 'bgp_neighbor_down', 'hw_fault', 'link_down',
    'lof', 'los', 'low_rssi', 'modem_unlock', 'mpls_ldp_down',
    'ne_unreachable', 'ospf_neighbor_down', 'pm_threshold', 'port_down',
    'power_fault', 'protection_fail', 'radio_uas', 'rdi', 'rf_marginal',
    'temperature_alarm', 'trail_alarm', 'tx_power_anomaly', 'xpic_invalid',
    'other',
})

# --- Ceragon NMS native_probable_cause -> canonical (lowercase substring,
#     first match wins).  Extend as new causes appear.
CERAGON_ALARM_MAP = [
    ('radio interface is down',        'link_down'),
    ('radio interface is up',          'link_down'),      # clear event, same condition
    ('radio loss of frame',            'lof'),
    ('loss of frame',                  'lof'),
    ('los',                            'los'),
    ('rfu rx level out of range',      'low_rssi'),
    ('radio signal degrade',           'rf_marginal'),
    ('ber_sd',                         'rf_marginal'),
    ('ber_sf',                         'link_down'),
    ('lost contact',                   'ne_unreachable'),
    ('remote communication failure',   'ne_unreachable'),
    ('radio protection switchover',    'protection_switch'),
    ('remote switchover request',      'protection_switch'),
    ('protection',                     'protection_fail'),
    ('ntp locked',                     'time_reference_lost'),  # informational; sync domain
    ('ais',                            'ais'),
    ('rdi',                            'rdi'),
    ('xpic',                           'xpic_invalid'),
    ('mse',                            'low_snr'),
    ('temperature',                    'temperature_alarm'),
    ('power',                          'power_fault'),
    ('license',                        'other'),
]
CERAGON_CODES = sorted({c for _, c in CERAGON_ALARM_MAP})

# --- the shared feature space ------------------------------------------
ALL_CODES = sorted(set(SIM_CODES) | set(VENDOR2_CODES) | set(CERAGON_CODES))

CLEAR_SUFFIXES = ('_clear', '_restored', '_normal')
CLEAR_PAIRS = {            # sim codes whose "clear" is a differently-named event
    'link_up': 'link_down', 'device_online': 'device_reboot',
    'gps_restored': 'gps_lost', 'time_reference_restored': 'time_reference_lost',
    'temperature_normal': 'temperature_high', 'rf_tx_allowed': 'rf_tx_not_allowed',
    'ospf_neighbor_up': 'ospf_neighbor_down',
    'eth_cong_up_clear': 'eth_cong', 'eth_queue_clear': 'eth_queue_drop',
    'jitter_clear': 'high_jitter', 'latency_clear': 'high_latency',
    'pause_frames_clear': 'pause_frames_rx', 'power_sag_clear': 'power_sag_detected',
}
# Raises spelled differently from their vocabulary code.  eth_cong_up and eth_bkp_up are RAISES in the first
# simulator, cleared by eth_cong_clear, eth_bkp_clear and eth_cong_up_clear.
RAISE_ALIASES = {'eth_cong_up': 'eth_cong', 'eth_bkp_up': 'eth_bkp'}


def fold_sim_code(code: str) -> tuple[str, bool]:
    """Map a raw simulator alarm code to (base_code, is_clear)."""
    if code in CLEAR_PAIRS:
        return CLEAR_PAIRS[code], True
    if code in RAISE_ALIASES:
        return RAISE_ALIASES[code], False
    for s in CLEAR_SUFFIXES:
        if code.endswith(s):
            return code[: -len(s)], True
    return code, False


def ceragon_code(native_cause: str) -> str:
    low = str(native_cause).lower()
    for needle, canon in CERAGON_ALARM_MAP:
        if needle in low:
            return canon
    return 'other'


def onehot_columns(prefix: str = 'alarm_code_') -> list[str]:
    return [f'{prefix}{c}' for c in ALL_CODES]


if __name__ == '__main__':
    print(f'SIM {len(SIM_CODES)}  VENDOR2 {len(VENDOR2_CODES)}  CERAGON {len(CERAGON_CODES)}  '
          f'UNION {len(ALL_CODES)}')
    print('shared (in >=2 sources):',
          sorted((set(SIM_CODES) & set(VENDOR2_CODES)) | (set(SIM_CODES) & set(CERAGON_CODES))
                 | (set(VENDOR2_CODES) & set(CERAGON_CODES))))
