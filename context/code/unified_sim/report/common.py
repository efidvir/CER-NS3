"""Shared definitions for the reporting layer (unified_sim/report/).

Scenario catalogue (names, category group, purpose), arm names, size buckets, display names
and small IO helpers.  No numbers about results live here: every number in a report comes
from the results table written by ``collect.py``.
"""
from __future__ import annotations

import csv
import gzip
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
UNIFIED = HERE.parent                      # unified_sim/
REPO = UNIFIED.parent                      # repository root (NS3/)

ARMS = ("magneton", "magneton_insight")
ARM_LABEL = {"magneton": "Magneton",
             "magneton_insight": "Magneton-insight (variant)"}
ARM_SHORT = {"magneton": "Magneton",
             "magneton_insight": "Mag-insight"}
# reference categorical palette, slots 2-3 (validated all-pairs, light mode)
ARM_COLOR = {"magneton": "#eb6834", "magneton_insight": "#1baf7a"}
SETS = ("real_anon", "generator_orig", "generator_real")

# Evaluation protocols (runner/run_case.py PROTOCOLS).  "window": every alarm of
# the 6-h analysis window (blind).  "onset": only the alarms of the 15 min after the injected
# fault start, KPIs of the window; it uses the known fault time, so it is an UPPER-BOUND
# protocol.
PROTOCOLS = ("window", "onset")
PROTO_LABEL = {"window": "6-h window", "onset": "15-min onset (upper bound)"}
PROTO_SHORT = {"window": "win", "onset": "onset"}
# A "series" is one arm under one protocol, key "<arm>|<protocol>"; reports show the two
# protocols of an arm side by side.
SERIES = tuple(f"{a}|{p}" for a in ARMS for p in PROTOCOLS)
_ONSET_TINT = {"magneton": "#f5ac88", "magneton_insight": "#7fd5b3"}


def ser_key(arm: str, protocol: str = "window") -> str:
    return f"{arm}|{protocol}"


def ser_split(k: str) -> tuple[str, str]:
    a, _, p = str(k).partition("|")
    return a, (p or "window")


def label_of(k: str) -> str:
    a, p = ser_split(k)
    return ARM_LABEL.get(a, a) + ("" if "|" not in str(k) else f" - {PROTO_LABEL[p]}")


def short_of(k: str) -> str:
    a, p = ser_split(k)
    return ARM_SHORT.get(a, a) + ("" if "|" not in str(k) else f" ({PROTO_SHORT[p]})")


def color_of(k: str) -> str:
    a, p = ser_split(k)
    return _ONSET_TINT.get(a, "#999999") if p == "onset" else ARM_COLOR.get(a, "#666666")


def order_keys(keys) -> list:
    """Series / arm keys in report order (arm, then window before onset)."""
    ks = list(keys)
    ref = list(SERIES) + list(ARMS)
    return sorted(ks, key=lambda k: ref.index(k) if k in ref else 99)
KS = (1, 3, 10)

# Category groups (report convention):
#   one-element      : one hop, one radio unit, one port or one NE function is the root
#   traffic/control  : data-plane / control-plane / management-plane fault, RF stays clean
#   site             : a whole site (and for P-7 its direct children) goes dark
#   network-wide     : one root with many dependents tied by a field, a tree or a group
#   silent (KPI-only): the fault raises no alarm at all (as such faults do in the real data);
#                      only PM/KPIs carry it.  P-15 joins it per case when it raised no alarm.
GROUPS = ("one-element", "traffic/control", "site", "network-wide", "silent (KPI-only)", "no-fault")
SILENT = "silent (KPI-only)"
#: scenarios that never raise an alarm in the simulator (always in the silent group)
SILENT_SCEN = ("P-3", "P-4", "P-5", "P-9", "P-10", "P-11", "N-2", "P-27", "P-29")
#: scenario that is silent on some topologies (no alarm raised in the case) -> per case
#: (realism v2: P-26 is silent on a hop with nothing managed below it)
SILENT_IF_QUIET = ("P-15", "P-26")

SCEN = {
    "BASE": ("No fault (baseline)", "no-fault",
             "Background only (fades, chronic hops, PM gaps, nuisance and scheduled alarms). "
             "Not scored; shows what each algorithm reports when nothing is injected."),
    "P-1": ("RF fade on a hop", "one-element",
            "A deep fade (40 dB) takes one radio hop to LOF/UAS; on a tree hop the subtree loses "
            "management. Tests localisation of a hop outage among the alarms it causes downstream."),
    "P-2": ("Site outage (NE dark)", "site",
            "A transit site loses power silently: its PM disappears, neighbours see LOF and the DCN "
            "subtree is lost. Tests naming a site that itself reports nothing."),
    "P-3": ("Aggregation congestion", SILENT,
            "Extra core-to-site demand saturates the path; no RF change and no alarm. Tests "
            "localisation from Ethernet utilisation only."),
    "P-4": ("Back-pressure, one direction", SILENT,
            "Capacity of one direction of a tree hop is limited to 1 Mbit/s; throughput collapses "
            "downstream with no RF or alarm change."),
    "P-5": ("Asymmetric errors, one direction", SILENT,
            "Forced errored seconds on one receiver at nominal RSL/MSE. Tests a quality-only, "
            "one-sided symptom."),
    "P-6": ("Protection/backup degraded, then switch", "one-element",
            "The backup path is degraded first, then the primary is cut and traffic moves onto the "
            "degraded backup. Needs a 1+1 link or a cycle; skipped on trees."),
    "P-7": ("Mast power loss (shared risk)", "site",
            "A mast and its direct tree children go dark together; unit_power_up on return."),
    "P-9": ("Middle-box drop at a node", SILENT,
            "5 % data-plane loss at a transit node; RF clean, no alarms."),
    "P-10": ("Data plane dropped, control up", SILENT,
             "A node drops all data while management stays up; no alarms, reachable."),
    "P-11": ("Routing loop / black-hole", SILENT,
             "A hop black-holes traffic (routes not withdrawn); throughput beyond it is zero, RF clean."),
    "P-12": ("Unequal parallel paths, one degraded", "one-element",
             "Static extra attenuation (12 dB) on a hop that stays up: RSL drop, ACM step-down, "
             "degrade alarms, no UAS."),
    "P-13": ("Clock/GPS loss at one NE", "one-element",
             "Sync lost at one NE; after holdover its transmitters cause errors at the far ends."),
    "P-14": ("Environmental field (rain)", "network-wide",
             "Moving rain cells degrade many hops around a high-degree site at once. Tests a "
             "correlated multi-hop symptom with a field (not an element) as the cause."),
    "P-15": ("Interference (co-channel)", "one-element",
             "MSE rise at nominal RSL on one receiver; radio_signal_degrade; profile down."),
    "P-16": ("Persistent extra attenuation", "one-element",
             "A step of ~10.8 dB extra attenuation on one hop: RSL offset against design, "
             "rsl_out_of_range."),
    "P-17": ("Radio unit failure", "one-element",
             "One radio unit dies (no tx/rx); the site stays reachable and its other radios carry on."),
    "P-18": ("Management-plane loss", "traffic/control",
             "One NE stops answering the NMS (lost_contact) while traffic and PM continue."),
    "P-19": ("Wired port failure", "one-element",
             "A wired/leased link or a site port is cut (eth_loss_of_carrier); routing fails over, "
             "radio PM stays clean."),
    "N-1": ("DCN tree cut", "network-wide",
            "A radio DCN-tree hop is cut; lost_contact cascades down the subtree in polling order."),
    "N-2": ("Overlay/flow cut along a tree edge", SILENT,
            "Flows of the subtree below a tree edge are dropped (pinned overlay); RF and management "
            "clean."),
    "N-4": ("Power father group dark", "network-wide",
            "All sites of one power (father) group go dark; members need not be radio-adjacent."),
    "N-5": ("Timing-tree cascade", "network-wide",
            "A hop cut plus a depth-ordered sync_holdover cascade down the tree."),
    "N-6": ("Scheduled-operation storm", "no-fault",
            "Wall-clock-locked config-backup bursts on 10 % of NEs; there is no root cause. Not "
            "scored; shows false positives under a periodic storm."),
    # realism v2 new categories (docs/SCENARIOS.md)
    "P-26": ("L3 adjacency loss, radio up (C1)", "traffic/control",
             "The routing adjacency of one radio hop goes down (dead interval 40 s) while the radio stays "
             "up: traffic reroutes or is lost, LOST CONTACT below a management-tree hop, no radio alarm."),
    "P-27": ("VPN service loss at an aggregation PE (C2)", SILENT,
             "The VPN service plane (BGP/VRF) of one aggregation site fails: the VPNs through it are "
             "black-holed, then withdrawn; radio, management and other traffic stay clean."),
    "P-28": ("TDM circuit endpoint fault (C3)", "one-element",
             "The attachment circuit at one end of a TDM circuit fails: AIS (or LOS) on its E1 port, "
             "loss of frames at the service end; radio and Ethernet stay clean."),
    "P-29": ("Modulation instability (C4)", SILENT,
             "An ACM switching storm on one receiver without fade or outage: the profile changes about "
             "130 times per 15 min at nominal level; no alarm, PM only."),
}

SIZE_BUCKETS = ((0, 50, "<=50"), (51, 150, "51-150"), (151, 400, "151-400"),
                (401, 800, "401-800"), (801, 10 ** 9, ">800"))


def size_bucket(n: int) -> str:
    for lo, hi, lab in SIZE_BUCKETS:
        if lo <= n <= hi:
            return lab
    return "?"


def scen_id(case_scen: str) -> str:
    """'P-01' -> 'P-1', 'N-06' -> 'N-6', 'BASE' -> 'BASE'."""
    m = re.match(r"^([PN])-0*(\d+)$", case_scen)
    return f"{m.group(1)}-{int(m.group(2))}" if m else case_scen


def scen_sort_key(sid: str):
    if sid == "BASE":
        return (0, 0)
    m = re.match(r"^([PN])-(\d+)$", sid)
    return ((1 if m.group(1) == "P" else 2), int(m.group(2))) if m else (9, 0)


_ANON_NAME = re.compile(r"^S\d{3,5}$")


def display_name(node_id: int, name: str | None) -> str:
    """Anonymised display name of a simulator node.  real_anon / generator_real names are
    already S0001-style; generator_orig names are OSM place names, which are replaced by the id."""
    if name and _ANON_NAME.match(name):
        return name
    return f"N{int(node_id):04d}"


def load_json(p: Path):
    p = Path(p)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    gz = p.with_name(p.name + ".gz")
    if gz.is_file():
        with gzip.open(gz, "rt", encoding="utf-8") as f:
            return json.load(f)
    return None


def read_csv(p: Path) -> list[dict]:
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def find_cases_csv(src: Path) -> Path | None:
    """The batch's cases table: cases.csv, else any *cases.csv in the results root."""
    for name in ("cases.csv",):
        if (src / name).is_file():
            return src / name
    c = sorted(src.glob("*cases.csv"))
    return c[0] if c else None


def find_manifest(src: Path) -> Path | None:
    for name in ("cases_manifest.json",):
        if (src / name).is_file():
            return src / name
    c = sorted(src.glob("*cases_manifest.json"))
    return c[0] if c else None


def fmt(x, nd=3):
    if x is None:
        return "-"
    try:
        if x != x:  # NaN
            return "-"
    except Exception:
        pass
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)
