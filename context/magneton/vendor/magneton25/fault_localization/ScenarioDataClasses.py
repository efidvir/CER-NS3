"""Data objects and filename metadata used by Scenario."""

import re
from pathlib import Path


ALARM_TIERS_BY_LEVEL = {
    1: [
        "rf_marginal", "low_rssi", "rf_tx_not_allowed", "interface_errors",
        "eth_disc", "rf_tx_allowed", "interface_errors_clear",
        "rf_marginal_clear", "low_rssi_clear", "power_fail",
        "dc_undervolt_alarm", "power_fail_clear", "dc_undervolt_alarm_clear",
        "low_snr", "low_snr_clear", "time_reference_lost",
        "time_reference_restored", "power_sag_detected", "temperature_high",
        "device_reboot", "power_sag_clear", "temperature_normal", "device_online",
    ],
    1.5: ["link_down", "link_up", "gps_lost", "gps_restored"],
    2: [
        "eth_queue_drop", "eth_queue_clear", "eth_cong_up", "queue_occupancy",
        "eth_bkp_up", "pause_frames_rx", "eth_cong_clear",
        "queue_occupancy_clear", "eth_bkp_clear", "pause_frames_clear",
        "mtu_exceeded", "mtu_exceeded_clear", "eth_queue_drop_clear",
        "pause_frames_rx_clear", "eth_cong_up_clear", "pause_frames_tx",
        "pause_frames_tx_clear", "cpu_high", "cpu_high_clear",
        "session_table_full", "session_table_full_clear", "acl_drops",
        "ttl_expired_tx", "acl_drops_clear", "ttl_expired_tx_clear",
        "ospf_cost_misconfig", "ospf_cost_misconfig_clear",
    ],
    2.5: [
        "ospf_neighbor_down", "ospf_neighbor_up", "tcp_resets_sent",
        "tcp_resets_sent_clear",
    ],
    3: [
        "packet_loss", "high_latency", "high_jitter", "latency_clear",
        "vpn_timeout", "jitter_clear", "vpn_timeout_clear", "tcp_retransmits",
        "high_rtt", "tcp_retransmits_clear", "high_rtt_clear", "ping_failure",
        "high_latency_clear", "high_jitter_clear", "ping_failure_clear",
        "vpn_unstable", "packet_loss_clear", "vpn_unstable_clear",
        "tcp_rst_received", "tcp_rst_received_clear", "ospf_neighbor_state",
        "ping_loss", "ttl_expired_rx", "ospf_neighbor_state_clear",
        "no_data_traffic_clear", "ping_loss_clear", "ttl_expired_rx_clear",
        "out_of_order_packets_clear", "out_of_order_packets",
    ],
    4: [
        "download_freeze", "download_freeze_clear", "download_reset",
        "download_reset_clear", "no_data_traffic", "application_timeout",
        "no_client_traffic", "application_timeout_clear",
        "no_client_traffic_clear", "low_mos_score_clear", "video_stutter_clear",
        "low_mos_score", "video_stutter", "voice_gap", "mos_drop",
        "voice_gap_clear", "mos_drop_clear",
    ],
}

ALARM_TYPE_TO_TIER = {}
for tier in ALARM_TIERS_BY_LEVEL:
    for alarm_type in ALARM_TIERS_BY_LEVEL[tier]:
        ALARM_TYPE_TO_TIER[alarm_type] = tier


FAULT_TYPE_BY_NAME = {
    "rf_fade": 1,
    "hub_outage": 2,
    "queue_congestion": 3,
    "backpressure": 4,
    "asymmetric_routing": 5,
    "backup_degradation": 6,
    "silent_backup": 6,
    "power_failure": 7,
    "overlay_degradation": 8,
    "middlebox_error": 9,
    "acl_blocking": 10,
    "routing_loop": 11,
    "ecmp_degradation": 12,
    "ecmp_imbalance": 12,
    "gps_loss": 13,
    "environmental_failure": 14,
}


class Alarm:
    """An alarm A = (AC, AT)."""

    def __init__(self, AC, AT):
        self.AC = AC
        self.AT = AT

    def get_alarm_tier(self):
        return ALARM_TYPE_TO_TIER[self.AT]

    @staticmethod
    def get_all_alarm_types():
        return list(ALARM_TYPE_TO_TIER.keys())


class Fault:
    """A fault F = (FC, FT)."""

    LINK_FAULT_TYPES = {1, 4, 5, 6, 8, 12, 14}

    def __init__(self, FC, FT, parameters=""):
        self.FC = FC
        self.FT = FT
        self.parameters = parameters

    @staticmethod
    def create_fault(FC, FT, parameters=""):
        if Fault.is_link_fault(FT):
            return FaultyLink(FC, FT, parameters)
        return FaultyRouter(FC, FT, parameters)

    @staticmethod
    def is_link_fault(fault_type):
        return fault_type in Fault.LINK_FAULT_TYPES


class FaultyRouter(Fault):
    pass


class FaultyLink(Fault):
    pass


class FileMetadata:
    """Extract scenario and fault information from a file name."""

    def __init__(self, filename):
        self.filename = str(filename)
        self.name = Path(filename).name
        self.scenario_id = None
        self.faults = []
        self.fault_types = []
        self.fault_components = []
        self.parameters = []

        clean_name = self.name
        for extension in [".gz", ".gzip", ".zip", ".json"]:
            if clean_name.lower().endswith(extension):
                clean_name = clean_name[:-len(extension)]

        scenario_match = re.match(
            r"^scenario_(\d+)_(.*)$",
            clean_name,
            re.IGNORECASE,
        )
        if scenario_match is not None:
            self.scenario_id = int(scenario_match.group(1))
            fault_text = scenario_match.group(2)
        else:
            fault_text = clean_name
            input_match = re.match(
                r"^algorithm_input_P\d+_(\d+)$",
                clean_name,
                re.IGNORECASE,
            )
            if input_match is not None:
                self.scenario_id = int(input_match.group(1))

        markers = list(
            re.finditer(r"(?:^|_)P-(\d+)_", fault_text, re.IGNORECASE)
        )

        for marker_number in range(len(markers)):
            marker = markers[marker_number]
            fault_type = int(marker.group(1))

            if marker_number + 1 < len(markers):
                block_end = markers[marker_number + 1].start()
            else:
                block_end = len(fault_text)

            block = fault_text[marker.end():block_end].strip("_")
            tokens = block.split("_")

            location_index = None
            for token_number in range(len(tokens)):
                if re.fullmatch(r"\d+-\d+", tokens[token_number]):
                    location_index = token_number
                    break

            if location_index is None:
                for token_number in range(len(tokens)):
                    if re.fullmatch(r"\d+", tokens[token_number]):
                        location_index = token_number
                        break

            if location_index is None:
                raise ValueError("fault component is missing from " + self.name)

            location = tokens[location_index]
            if "-" in location:
                endpoints = location.split("-")
                component = [int(endpoints[0]), int(endpoints[1])]
            else:
                component = int(location)

            parameter_parts = []
            for token_number in range(len(tokens)):
                if token_number != location_index:
                    parameter_parts.append(tokens[token_number])
            parameters = "_".join(parameter_parts)

            fault = Fault.create_fault(component, fault_type, parameters)
            self.faults.append(fault)
            self.fault_types.append(fault_type)
            self.fault_components.append(component)
            self.parameters.append(parameters)

        if len(self.fault_types) == 0:
            problem_match = re.search(
                r"(?:^|_)P(\d+)(?:_|$)",
                clean_name,
                re.IGNORECASE,
            )
            if problem_match is not None:
                self.fault_types.append(int(problem_match.group(1)))

    def get_scenario_id(self):
        return self.scenario_id

    def get_p(self):
        if len(self.fault_types) == 0:
            return None
        return self.fault_types[0]

    def get_root_cause(self):
        if len(self.fault_components) == 0:
            return None
        return self.fault_components[0]

    def get_parameters(self):
        return list(self.parameters)

    def get_faults(self):
        return list(self.faults)

    def get_fault_types(self):
        return list(self.fault_types)

    def get_fault_components(self):
        return list(self.fault_components)
