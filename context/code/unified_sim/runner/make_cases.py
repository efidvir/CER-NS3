#!/usr/bin/env python3
"""Build the case list (cases.csv) for the unified-simulator batch.

    python3 make_cases.py --work <work> [--sets generator_orig,generator_real]
        [--topos real_s001_n70,real_s002_n72] [--high generator_real:10] [--high-scenarios all]
        [--out cases.csv]

Name the sets with ``--sets`` (folders of ``unified_sim/topology/sets``): its default also names real_anon, a set of
attached networks that this package does not hold.

Per topology:

1. **Calibration.**  Population per topology (see ``CALIB_RULES``); the calibration file is
   re-keyed to alarm-catalog keys by ``calib_keys.py`` (interface mismatch, see there) into
   ``<work>/calib/calib_<pop>.runner.json``.
2. **Probe.**  A 15-minute no-fault, no-background run of the simulator with the case seed and
   calibration writes ``nodes.csv`` / ``links.csv``: the management tree (``father_id``), roles,
   power/management groups and the filled link fields (type, carriers, protection) exactly as
   the simulator will use them.  Cached in ``<work>/probe/<set>/<topo>/``.
3. **Targets.**  One target per scenario id (P-1..P-19 without P-8, N-1, N-2,
   N-4, N-5, N-6) plus a no-fault baseline ``BASE``, chosen from the probe tree with a seeded
   RNG (rules in ``pick_targets``).  A scenario is skipped only when the topology has no valid
   target; the reason goes to the manifest.
4. **Validation.**  All picked faults are run together in one 15-minute probe; when the
   simulator rejects one (strict parser: e.g. "P-6 needs an alternative path"), that candidate
   is removed and the next one is tried.

Every case: 24 h simulated, background on, fault active in hours 14-17
(``@50400:61200``), translator window = 12 h baseline (00-12 h) + 6 h analysis (12-18 h).
Seeds: one seed per topology (stable hash of ``<set>/<topo>``), shared by all its cases so a
fault case and its baseline differ only by the fault (common random numbers).

With ``--realism`` (the dashboard's normal setting; the steps are in docs/REALISM.md):

* 0.2: R-1 (code P-1) gets ``depth_db`` = the larger of 40 dB and the target link's LOF margin + 5 dB, from
  ``designed_rsl_dbm - rx_threshold_dbm`` of that link in the probe's ``links.csv``.
* 0.1: each link end has its own threshold for RFU RX level out of range (``rsl_oor_dbm_a`` / ``rsl_oor_dbm_z``).
  For R-16, R-12, the backup hop of R-6 and R-14 rain the target is drawn first among the candidates whose
  fault crosses a threshold (designed_rsl - depth < threshold - 1 dB); when none crosses, the old target is
  kept and the manifest records ``pm_only``.  The probe has no background.  R-6's backup hop is chosen by the
  simulator and read back from the validation run's truth.json.
* Hard placement rules (``realism_require``), tried before that preference; a scenario with no candidate passing
  its rule is SKIPPED with the reason in the manifest:
  4.6: R-17 only where the failed unit is a split-mount NE (IP-20N, IP-20G, IP-20A, IP-10); R-14 temperature
  centred on an IP-20G / IP-20GX / IP-20N site.  6.2: R-1, R-17, N-1 and N-5 targets are bridge hops, so that
  the LOST CONTACT below the hop is real.
* 8.2: R-14 rain depth_db sized per case (max(25, min over the centre hops of (margin + 5) x 18 / f), <= 100 dB).
* Soft rules (``realism_v2_soft``): R-12 and R-15 on Adaptive carriers first (3.1), R-12 and R-16 on carriers
  without ATPC first (3.2).  A probe whose realism steps differ from the current binary's is run again.
* 5.2 / 2.9 (``realism_v2_require``): never a chronic NE or link, nor a link with persistent one-sided
  degradation, as a target; they are read from a second 15-minute probe with background
  (``<work>/probe_bg/<set>/<topo>/``, run every time).
* C1-C4 (``--no-new-cases`` leaves them out): P-26 (radio DCN-tree bridge hop with a subtree first, then a tree hop
  with a subtree, then a hop with an alternative path), P-27 (non-core site of radio degree >= 3 on the most VPN
  paths, >= 2), P-28 (radio link with both ends IP-20N / IP-20G, failing end drawn by seed; skipped when the
  calibration's network writes no TDM alarms), P-29 (Adaptive radio hop).  A simulator that rejects one of these ids
  gets the scenario skipped with the reason.

Outputs ``<work>/<out>`` (cases.csv) and ``<work>/<out stem>_manifest.json``.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent.parent  # <work>/code (repo layout)
sys.path.insert(0, str(HERE))
from calib_keys import rekey  # noqa: E402

NS3 = os.environ.get("MWU_NS3_DIR", "/opt/mwu/ns3")
BINARY = os.environ.get("MWU_BINARY") or os.path.join(NS3, "build", "scratch", "ns3.45-mw-unified-optimized")
SETS = ("real_anon", "generator_orig", "generator_real")
SAMPLE_INSIGHT = "real_anon:*,generator_orig:3,generator_real:3"   # --sample-insight default (sets that are not installed are skipped)
SAMPLE_INSIGHT_RZ = "real_anon_rz:*"     # added to the default with --realism: every case of that set keeps
                                         # its Insight files
SCENARIOS = ["P-1", "P-2", "P-3", "P-4", "P-5", "P-6", "P-7", "P-9", "P-10", "P-11", "P-12", "P-13",
             "P-14", "P-15", "P-16", "P-17", "P-18", "P-19", "N-1", "N-2", "N-4", "N-5", "N-6"]
#: [TW] realism v2: new L2/L3 categories (docs/SCENARIOS.md), only with --realism; realism step of each
NEW_SCENARIOS = ["P-26", "P-27", "P-28", "P-29"]
NEW_STEP = {"P-26": "C1", "P-27": "C2", "P-28": "C3", "P-29": "C4"}
SIM_HOURS = 24.0
START_EPOCH = 1893888000          # 2030-01-06 00:00 UTC (Sunday)
FAULT_T0, FAULT_T1 = 14 * 3600, 17 * 3600
WIN_START_UTC = "2030-01-06 12:00"
WIN_HOURS, WIN_BASELINE_HOURS = 6.0, 12.0

#: (set, name regex) -> calibration population, first match wins.
CALIB_RULES = [
    ("real_anon", r"^net_a", "net_a", "Network A Insight component: its own population"),
    ("real_anon", r"^net_b", "net_b", "Network B Insight component: its own population"),
    ("real_anon", r"^net_e", "net_a",
     "Network E without its own calibration: Network A is the largest multi-hop network"),
    # attached copies with the realism attributes, same populations
    ("real_anon_rz", r"^net_a", "net_a", "Network A Insight component: its own population"),
    ("real_anon_rz", r"^net_b", "net_b", "Network B Insight component: its own population"),
    ("real_anon_rz", r"^net_e", "net_a",
     "Network E without its own calibration: Network A is the largest multi-hop network"),
    ("generator_orig_rf", r".*", "net_a",
     "generator_orig graph re-attributed from Network A statistics (step 8.2)"),
    ("generator_orig", r".*", "net_a",
     "synthetic topology: Network A is the largest multi-hop network of the calibrations"),
    ("generator_real", r".*", "net_a",
     "synthetic topology: Network A is the largest multi-hop network of the calibrations"),
    # sets that are not in this repository
    ("generator_tails", r".*", "net_a",
     "fibre-fed tails calibrated on Network A (8.3/8.4)"),
    ("generator_real_v2", r".*", "net_a",
     "generator_real with non-BFS DCN fathers (8.5): Network A is the largest multi-hop network of the calibrations"),
]
WRITER_STYLE = {"net_a": "net_a", "net_b": "net_b", "net_d": "net_d", "net_c": "net_c"}
# 10.10: with --realism and unified_sim/calib/calib_net_e.json in the code tree, the Network E
# networks of real_anon / real_anon_rz use their own calibration (ACM and threshold counters fall back to Network A
# inside the file, labelled); written in Network A style.  MWU_NO_NET_E_CALIB=1
# keeps Network A.
WRITER_STYLE["net_e"] = "net_a"
NET_E_WHY = ("Network E calibration (10.10): RSL/MSE/XPI/G.826/Ethernet/alarm rates per device and NMS timing; "
             "ACM and threshold counters fall back to Network A (labelled)")


def net_e_calib_on(realism: bool, code: Path) -> bool:
    """10.10: the Network E calibration is used only with --realism and when calib_net_e.json is in the code tree."""
    return bool(realism and os.environ.get("MWU_NO_NET_E_CALIB", "") != "1"
                and (code / "unified_sim/calib/calib_net_e.json").is_file())


def calib_for(set_name: str, topo: str, net_e: bool = False) -> tuple[str, str]:
    if net_e and set_name in ("real_anon", "real_anon_rz") and re.search(r"^net_e", topo):
        return "net_e", NET_E_WHY   # 10.10
    for s, rx, pop, why in CALIB_RULES:
        if s == set_name and re.search(rx, topo):
            return pop, why
    return "net_a", "default"


def topo_seed(set_name: str, topo: str) -> int:
    return int(hashlib.sha1(f"{set_name}/{topo}".encode()).hexdigest()[:8], 16) % 1_000_000 + 1


def scen_tag(sid: str) -> str:
    k, n = sid.split("-")
    return f"{k}-{int(n):02d}"


# ----------------------------------------------------------------------------- probe

def read_csv(p: Path) -> list[dict]:
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def run_sim(topo_file: Path, calib: Path, seed: int, out: Path, faults: str = "", hours: float = 0.25,
            background: int = 0) -> tuple[int, str]:
    if out.exists():
        shutil.rmtree(out)
    cmd = [BINARY, f"--topo={topo_file}", f"--calib={calib}", f"--simHours={hours}", f"--seed={seed}",
           f"--background={background}", f"--startEpoch={START_EPOCH}", f"--outDir={out}"]
    if faults:
        cmd.append("--faults=" + faults)
    skip = os.environ.get("MWU_REALISM_SKIP", "").strip()   # [TW] the batch's --realismSkip (run_case.py uses it too)
    if skip:
        cmd.append("--realismSkip=" + skip)
    env = dict(os.environ, LD_LIBRARY_PATH=os.path.join(NS3, "build", "lib"))
    p = subprocess.run(["nice", "-n", "10"] + cmd, capture_output=True, text=True, env=env, timeout=1800)
    return p.returncode, (p.stdout + p.stderr)


class Tree:
    def __init__(self, nodes: list[dict], links: list[dict]):
        self.nodes = {int(n["id"]): n for n in nodes}
        self.father = {i: (int(n["father_id"]) if n["father_id"] not in ("", None) else None)
                       for i, n in self.nodes.items()}
        self.children = defaultdict(list)
        for i, f in self.father.items():
            if f is not None:
                self.children[f].append(i)
        self.links = links
        self.lk = {}
        for l in links:
            a, b = int(l["a"]), int(l["b"])
            self.lk[frozenset((a, b))] = l
        self.cores = sorted(i for i, f in self.father.items() if f is None)
        self.sub = {}
        for i in self.nodes:
            self._size(i)
        self.depth = {i: self._depth(i) for i in self.nodes}
        self.deg = defaultdict(int)
        for l in links:
            self.deg[int(l["a"])] += 1
            self.deg[int(l["b"])] += 1
        self.bridges = self._bridges()

    def _size(self, i):
        if i in self.sub:
            return self.sub[i]
        st, order = [i], []
        while st:
            x = st.pop()
            order.append(x)
            st.extend(self.children.get(x, []))
        for x in reversed(order):
            self.sub[x] = 1 + sum(self.sub[c] for c in self.children.get(x, []))
        return self.sub[i]

    def _depth(self, i):
        d, x = 0, i
        while self.father.get(x) is not None and d <= len(self.nodes):
            x = self.father[x]
            d += 1
        return d

    def _bridges(self):
        import networkx as nx
        g = nx.Graph()
        for l in self.links:
            a, b = int(l["a"]), int(l["b"])
            if g.has_edge(a, b):
                g[a][b]["multi"] = True
            g.add_edge(a, b)
        return {frozenset(e) for e in nx.bridges(g)}

    def tree_link(self, child):
        f = self.father.get(child)
        return None if f is None else self.lk.get(frozenset((child, f)))


def pick_targets(tr: Tree, rng_seed: str, excluded: dict[str, set], prefer: dict | None = None,
                 oor_status: dict | None = None, require: dict | None = None,
                 p14_kind: str = "rain", new: dict | None = None, soft: dict | None = None,
                 soft_status: dict | None = None) -> tuple[dict, dict]:
    """scenario id -> (fault spec target+params, description); plus skip reasons.

    prefer (realism step 0.1): scenario id -> predicate on a candidate (link row, tree edge tuple or node id);
    the candidates passing it are tried first over all pools, then the old rule applies unchanged.
    oor_status receives 'crosses' or 'pm_only' per preferred scenario.
    require (Phase 1, 4.6 / 6.2): scenario id -> (predicate, reason); every pool is filtered by it before
    anything else, and a scenario left without candidates is skipped with the reason.
    new ([TW] realism v2, --realism only): context of the C1-C4 picks (vpn_hubs, tdm_ok, tdm_why); None = none.
    soft ([TW] realism v2): scenario id -> (predicate, reason, tag): candidates passing it first; none -> the target
    is chosen as before and soft_status receives the tag."""
    prefer = prefer or {}
    require = require or {}
    soft = soft or {}
    soft_status = soft_status if soft_status is not None else {}

    def req(sid, pools, why):
        if sid in require:
            pred, reason = require[sid]
            had = any(pool for pool, _ in pools)   # [TW] an empty pool keeps its own reason (e.g. tree topology)
            pools = [([c for c in pool if pred(c)], note + f" ({reason})") for pool, note in pools]
            why = f"no candidate passes the realism rule: {reason}" if had else why
        if sid in soft:                            # [TW] realism v2 soft rule
            sp, sr, tag = soft[sid]
            sp_pools = [([c for c in pool if sp(c)], note + f" ({sr})") for pool, note in pools]
            if any(pool for pool, _ in sp_pools):
                pools = sp_pools
                soft_status.pop(sid, None)
            elif any(pool for pool, _ in pools):
                soft_status[sid] = tag
        return pools, why
    oor_status = oor_status if oor_status is not None else {}
    n = len(tr.nodes)
    big = max(3, n // 4)
    radio = [l for l in tr.links if l["type"] == "radio"]
    wired = [l for l in tr.links if l["type"] != "radio"]
    noncore = [i for i in tr.nodes if tr.father[i] is not None]
    transit = [i for i in noncore if tr.children.get(i)]
    tree_edges = []  # (child, father, link)
    for c in noncore:
        l = tr.tree_link(c)
        if l is not None:
            tree_edges.append((c, tr.father[c], l))
    radio_tree = [e for e in tree_edges if e[2]["type"] == "radio"]
    radio_tree_transit = [e for e in radio_tree if 2 <= tr.sub[e[0]] <= big] or \
                         [e for e in radio_tree if tr.sub[e[0]] >= 2]
    nonbridge_radio = [l for l in radio if frozenset((int(l["a"]), int(l["b"]))) not in tr.bridges]
    prot11 = [l for l in radio if str(l.get("protection")) == "1+1"]
    multicar = [l for l in radio if int(float(l.get("n_carriers") or 1)) >= 2]

    out, skip = {}, {}

    def choose(sid, cands, key):
        cands = [c for c in cands if key(c) not in excluded.get(sid, set())]
        if not cands:
            return None
        r = random.Random(f"{rng_seed}/{sid}")
        return r.choice(sorted(cands, key=key))

    def edge_key(e):
        return f"{e[1]}-{e[0]}"

    def link_key(l):
        return f"{l['a']}-{l['b']}"

    def node_key(i):
        return str(i)

    def set_link(sid, pools, params="", fwd=True, why=""):
        pools, why = req(sid, pools, why)
        if sid in prefer:
            pref = [([c for c in pool if prefer[sid](c)], note + "; its fault crosses a 1727 threshold")
                    for pool, note in pools]
            pref = [(pl, n) for pl, n in pref if pl]
            if pref:
                prefer_sid = prefer.pop(sid)
                set_link(sid, pref, params, fwd, why)
                prefer[sid] = prefer_sid
                skip.pop(sid, None)
                if sid in out:
                    oor_status[sid] = "crosses"
                    return
            oor_status[sid] = "pm_only"
        for pool, note in pools:
            if pool and isinstance(pool[0], tuple):
                e = choose(sid, pool, edge_key)
                if e is not None:
                    tgt = f"{e[1]}-{e[0]}" if fwd else f"{e[0]}-{e[1]}"  # father-child by default
                    out[sid] = (tgt + (":" + params if params else ""), note)
                    return
            elif pool:
                l = choose(sid, pool, link_key)
                if l is not None:
                    out[sid] = (link_key(l) + (":" + params if params else ""), note)
                    return
        skip[sid] = why or "no valid link target"

    def set_node(sid, pools, params="", why=""):
        pools, why = req(sid, pools, why)
        if sid in prefer:
            pref = [([c for c in pool if prefer[sid](c)], note + "; its fault crosses a 1727 threshold")
                    for pool, note in pools]
            pref = [(pl, n) for pl, n in pref if pl]
            if pref:
                prefer_sid = prefer.pop(sid)
                set_node(sid, pref, params, why)
                prefer[sid] = prefer_sid
                skip.pop(sid, None)
                if sid in out:
                    oor_status[sid] = "crosses"
                    return
            oor_status[sid] = "pm_only"
        for pool, note in pools:
            i = choose(sid, pool, node_key)
            if i is not None:
                out[sid] = (str(i) + (":" + params if params else ""), note)
                return
        skip[sid] = why or "no valid node target"

    set_link("P-1", [(radio_tree_transit, "radio tree hop with a subtree"), (radio_tree, "radio tree hop"),
                     (radio, "radio hop")], "depth_db=40")
    set_node("P-2", [(transit, "transit site (has DCN children)"), (noncore, "non-core site")])
    deep = [i for i in noncore if tr.depth[i] >= 2] or noncore
    set_node("P-3", [(deep, "non-core site >= 2 hops from the core")], "rate_mbps=500")
    set_link("P-4", [(radio_tree_transit, "radio tree hop, father->child direction limited"),
                     (radio_tree, "radio tree hop, father->child direction limited")], "rate_mbps=1")
    set_link("P-5", [(radio_tree, "radio tree hop (errors received at the child)"), (radio, "radio hop")],
             "es_share=0.3")
    set_link("P-6", [(prot11, "1+1 protected radio link"),
                     (nonbridge_radio, "radio link on a cycle (alternative path exists)")], "",
             why="no 1+1 link and no radio link on a cycle (tree topology): no backup to degrade")
    set_node("P-7", [(transit, "mast with DCN children")], why="no non-core site with children")
    set_node("P-9", [(transit, "transit site")], "loss=0.05", why="no transit site")
    set_node("P-10", [(transit, "transit site")], why="no transit site")
    set_link("P-11", [(radio_tree_transit, "tree hop with a subtree"),
                      ([e for e in tree_edges if tr.sub[e[0]] >= 2], "tree hop with a subtree")])
    set_link("P-12", [(nonbridge_radio, "radio link on a cycle (parallel path exists)"),
                      (multicar, "multi-carrier radio link (parallel carriers)")], "extra_db=12",
             why="no radio link on a cycle and no multi-carrier link")
    set_node("P-13", [(transit, "transit site"), (noncore, "non-core site")], "holdover_s=600")
    hubs = sorted(noncore, key=lambda i: -tr.deg[i])[:max(3, len(noncore) // 10)]
    if p14_kind == "rain":
        set_node("P-14", [(hubs, "high-degree non-core site (rain-cell centre)")], "kind=rain")
    else:   # Phase 1 (--p14-kind): temp / storm / mains fields centred on a hub
        set_node("P-14", [(hubs, "high-degree non-core site (field centre)"),
                          (noncore, "non-core site (field centre)")], f"kind={p14_kind}")
    set_link("P-15", [(radio_tree, "radio tree hop"), (radio, "radio hop")], "mode=cochannel")
    set_link("P-16", [(radio_tree, "radio tree hop"), (radio, "radio hop")], "extra_db=10.8")
    set_link("P-17", [(radio_tree_transit, "radio tree hop with a subtree"), (radio_tree, "radio tree hop")],
             "mode=dead", fwd=False)
    set_node("P-18", [(noncore, "non-core site")], "scope=ne")
    if wired:
        set_link("P-19", [(wired, "wired/leased link (cable cut)")], "kind=optical")
    else:
        set_node("P-19", [(noncore, "site port (no wired link in topology)")], "kind=optical")
    set_link("N-1", [(radio_tree_transit, "radio DCN-tree hop with a subtree"), (radio_tree, "radio DCN-tree hop")])
    set_link("N-2", [([e for e in tree_edges if 2 <= tr.sub[e[0]] <= big] or
                      [e for e in tree_edges if tr.sub[e[0]] >= 2], "DCN-tree edge with a subtree"),
                     (tree_edges, "DCN-tree edge")])
    groups = defaultdict(list)
    for i, nd in tr.nodes.items():
        groups[nd["power_group"]].append(i)
    pg = [g for g, m in groups.items() if 2 <= len(m) <= big and all(tr.father[i] is not None for i in m)]
    g = choose("N-4", pg, str)
    if g is not None:
        out["N-4"] = (f"g:{g}", f"power father group with {len(groups[g])} sites")
    else:
        skip["N-4"] = "no power group with 2..N/4 non-core members"
    set_link("N-5", [([e for e in radio_tree if tr.sub[e[0]] >= 3] or radio_tree_transit,
                      "radio DCN-tree hop with a deep subtree"), (radio_tree, "radio DCN-tree hop")])
    out["N-6"] = ("g:all:share=0.1", "scheduled-operation storm over all NEs (no root cause)")
    if new is not None:   # [TW] realism v2: C1-C4 (each pick from its own seeded stream)
        bridge_tt = [e for e in radio_tree_transit if frozenset((int(e[2]["a"]), int(e[2]["b"]))) in tr.bridges]
        tree_pairs = {frozenset((int(e[0]), int(e[1]))) for e in tree_edges}
        mesh_nontree = [l for l in nonbridge_radio if frozenset((int(l["a"]), int(l["b"]))) not in tree_pairs]
        # no non-bridge tree hop (the fixed management tree would lose the subtree's
        # management while the data reroutes); the mesh pool holds no DCN-tree edge
        set_link("P-26", [(bridge_tt, "radio DCN-tree bridge hop with a subtree (LOST CONTACT below it)"),
                          (mesh_nontree, "radio hop on a cycle, not a DCN-tree edge (traffic reroutes, silent)")],
                 why="no radio DCN-tree bridge hop with a subtree and no radio hop on a cycle off the DCN tree")
        set_node("P-27", [(list(new.get("vpn_hubs") or []), "non-core site of radio degree >= 3 on the most VPN "
                                                             "paths (>= 2) of the probe")],
                 why="no VPN hub: no non-core site of radio degree >= 3 on >= 2 VPN paths (probe vpn_paths.csv)")
        if new.get("tdm_ok", True):
            set_link("P-28", [(radio, "radio link with both ends IP-20N / IP-20G (TDM circuit)")],
                     why="no radio link with both ends IP-20N / IP-20G (no TDM circuit)")
            if "P-28" in out:   # the failing attachment circuit is at the spec's first NE: end drawn by seed
                tgt, note = out["P-28"]
                lk, _, prm = tgt.partition(":")
                a, b = lk.split("-")
                if random.Random(f"{rng_seed}/P-28/end").random() < 0.5:
                    a, b = b, a
                # measured mix of the kinds: 4.3 % LOS at the E1 port, else AIS (default)
                if random.Random(f"{rng_seed}/P-28/kind").random() < 0.043:
                    prm = ";".join([p for p in prm.split(";") if p] + ["kind=los"])
                out["P-28"] = (f"{a}-{b}" + (":" + prm if prm else ""), note + f"; failing end {a} (seeded)")
        else:
            skip["P-28"] = new.get("tdm_why") or "the calibration operator writes no TDM keys"
        # the far end storms too in 36 % of the measured storm runs -> dir=both, seeded
        set_link("P-29", [(radio_tree, "radio tree hop"), (radio, "radio hop")],
                 "dir=both" if random.Random(f"{rng_seed}/P-29/dir").random() < 0.36 else "",
                 why="no Adaptive radio hop (ACM switching storm needs an adapting carrier)")
    return out, skip


#: Phase 1 4.6: split-mount NEs (the only ones raising RFU communication failure 1703) and the devices with a
#: temperature alarm (1756 on IP20G / GX / N; IP-10 has 713) -- alarm_catalog.json device_types
SPLIT_MOUNT = {"IP-20N", "IP-20G", "IP-20A", "IP-10"}
TEMP_DEVICES = {"IP-20G", "IP-20GX", "IP-20N"}


def norm_dev(s) -> str:
    t = (s or "").upper().replace("-", "").replace(" ", "")
    return "IP-" + t[2:] if t.startswith("IP") else (s or "")


def probe_steps(pdir: Path) -> list | None:
    """[TW] realism steps of a bundle's manifest (None when unreadable or legacy)."""
    try:
        man = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return sorted((man.get("realism") or {}).get("steps") or []) or None


def probe_has_devices(pdir: Path) -> bool:
    try:
        with open(pdir / "links.csv", newline="", encoding="utf-8") as f:
            return "device_type_a" in next(csv.reader(f), [])
    except OSError:
        return False


def realism_require(tr: "Tree", p14_kind: str = "rain") -> dict:
    """Phase 1 hard placement rules (4.6, 6.2): scenario id -> (predicate, reason)."""
    def row_of(c):
        return c[2] if isinstance(c, tuple) else c

    def is_bridge(c):
        r = row_of(c)
        return frozenset((int(r["a"]), int(r["b"]))) in tr.bridges

    def end_dev(r, ne):
        side = "a" if int(r["a"]) == ne else "z"
        d = r.get(f"device_type_{side}") or tr.nodes[ne].get("device_type")
        return norm_dev(d)

    def r17_ok(c):
        # the failed unit is the target's first id = the child of a tree edge (fwd=False), the 'a' of a link row
        r = row_of(c)
        unit = c[0] if isinstance(c, tuple) else int(r["a"])
        return is_bridge(c) and end_dev(r, unit) in SPLIT_MOUNT

    bridge = "bridge hop (no alternative radio path): LOST CONTACT below it is real (6.2)"
    out = {"P-1": (is_bridge, bridge), "N-1": (is_bridge, bridge), "N-5": (is_bridge, bridge),
           "P-17": (r17_ok, "bridge hop whose failed unit is split-mount IP-20N/G/A or IP-10 (4.6, 6.2)")}
    if p14_kind == "temp":
        out["P-14"] = (lambda i: norm_dev(tr.nodes[i].get("device_type")) in TEMP_DEVICES,
                       "temperature field centred on an IP-20G / IP-20GX / IP-20N site (4.6)")
    return out


# ----------------------------------------------------------------------------- [TW] realism v2
#: devices that carry TDM circuits (C3: tdm_ais / tdm_lof are raised by IP20N and IP20G only, alarm_catalog.json)
TDM_DEVICES = {"IP-20N", "IP-20G"}
#: ATPC range when the calibration has no model.atpc.range_db
ATPC_RANGE_DB = 15.0
#: truth.json BG kinds that label a standing class that is never a scenario target (substring match on the kind):
#: 5.2 chronic emitters / chronic attenuation ("chronic_attenuation"), 2.9 persistent one-sided degradation
#: ("one_sided_degradation").  Not the 7.6 artefact classes: those
#: keep off the fault path themselves, excluding them here would empty the target pools.
STANDING_KINDS = ("chronic", "one_sided", "one-sided", "onesided")
#: scenarios whose target must not carry a standing label (N-4 groups and N-6 g:all have no single target)
STANDING_FREE = ("P-1", "P-2", "P-3", "P-4", "P-5", "P-6", "P-7", "P-9", "P-10", "P-11", "P-12", "P-13", "P-14",
                 "P-15", "P-16", "P-17", "P-18", "P-19", "N-1", "N-2", "N-5", "P-26", "P-27", "P-28", "P-29")


def carrier_vals(row: dict | None, col: str) -> list[str] | None:
    """A links.csv config value per carrier (one value per link, or per carrier joined by '|' / ';');
    None when the column is absent (older probe)."""
    if not row or col not in row or row.get(col) is None:
        return None
    return [x.strip() for x in re.split(r"[|;/]", str(row[col])) if x.strip()]


def is_adaptive(row: dict | None) -> bool:
    """3.1: every carrier of the link adapts (acm_mode Adaptive); no column = the pre-3.1 model (all adapt)."""
    v = carrier_vals(row, "acm_mode")
    return True if v is None else bool(v) and all(x.lower() == "adaptive" for x in v)


def is_atpc(row: dict | None) -> bool:
    """3.2: ATPC enabled on any carrier of the link (atpc 1)."""
    v = carrier_vals(row, "atpc")
    return bool(v) and any(x.lower() in ("1", "true", "enabled", "yes") for x in v)


def eff_depth(row: dict | None, depth: float, atpc_rng: float | None) -> float:
    """RSL below the designed level under a fault of `depth` dB.  An ATPC carrier (3.2) holds its RSL at
    the set-point designed - range and compensates attenuation up to the range: designed - max(range, depth)."""
    if atpc_rng is None or not is_atpc(row):
        return depth
    return max(atpc_rng, depth)


def calib_get(obj: dict, dotted: str, default=None):
    """A calibration key, flat ('model.atpc.range_db') or nested."""
    if not isinstance(obj, dict):
        return default
    if dotted in obj:
        return obj[dotted]
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def atpc_range_of(calib: dict) -> tuple[float, str]:
    v = calib_get(calib, "model.atpc.range_db")
    try:
        return float(v), "calib model.atpc.range_db"
    except (TypeError, ValueError):
        return ATPC_RANGE_DB, "default 15 dB (calib has no model.atpc.range_db)"


def standing_labels(bg_dir: Path) -> dict:
    """5.2 / 2.9: standing classes of the background probe (truth.json BG entries whose kind names one)."""
    out = {"links": set(), "nes": set(), "kinds": {}}
    try:
        truth = json.loads((bg_dir / "truth.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        out["error"] = "background probe has no readable truth.json"
        return out
    for e in truth:
        kind = str(e.get("kind") or "").lower()
        if e.get("id") != "BG" or not any(s in kind for s in STANDING_KINDS):
            continue
        out["kinds"][kind] = out["kinds"].get(kind, 0) + 1
        tgt = str(e.get("target") or "")
        for x in list(e.get("root_link_ids") or []) + ([tgt] if re.match(r"^\d+-\d+", tgt) else []):
            m = re.match(r"^(\d+)-(\d+)", str(x))
            if m:
                out["links"].add(frozenset(m.groups()))
        out["nes"] |= {str(x) for x in e.get("root_ne_ids") or []}
        if re.match(r"^\d+$", tgt) and not e.get("root_link_ids"):
            out["nes"].add(tgt)
    return out


def vpn_hubs(pdir: Path, tr: "Tree") -> tuple[list[int], dict]:
    """C2: non-core sites of radio degree >= 3 on the most VPN paths (>= 2) at the probe's first routing
    (vpn_paths.csv: t, vpn_id, path 'n1;n2;...'), counted over the whole path as the simulator selects them."""
    p = pdir / "vpn_paths.csv"
    if not p.is_file():
        return [], {"note": "probe has no vpn_paths.csv"}
    rows = read_csv(p)
    if not rows:
        return [], {"vpns": 0, "note": "no VPN in the probe"}
    t0 = min(int(r["t"]) for r in rows)
    first = {r["vpn_id"]: r["path"] for r in rows if int(r["t"]) == t0}
    cnt: dict[int, int] = defaultdict(int)
    for path in first.values():
        for x in {int(y) for y in str(path).split(";") if y.strip().isdigit()}:
            cnt[x] += 1
    rdeg: dict[int, int] = defaultdict(int)
    for l in tr.links:
        if l.get("type") == "radio":
            rdeg[int(l["a"])] += 1
            rdeg[int(l["b"])] += 1
    elig = {i: n for i, n in cnt.items() if tr.father.get(i) is not None and rdeg[i] >= 3 and n >= 2}
    if not elig:
        return [], {"vpns": len(first), "note": "no non-core site of radio degree >= 3 on >= 2 VPN paths"}
    top = max(elig.values())
    hubs = sorted(i for i, n in elig.items() if n == top)
    return hubs, {"vpns": len(first), "max_paths": top, "hubs": hubs}


def tdm_ok_for(catalog: dict, operator: str) -> tuple[bool, str]:
    """C3 is skipped when the calibration operator writes no TDM keys (e.g. Network B)."""
    types = catalog.get("types", {})
    n = sum(int((types.get(k, {}).get("count_by_operator") or {}).get(operator, 0) or 0) for k in ("tdm_ais", "tdm_lof"))
    return (n > 0), (f"{operator} writes tdm_ais / tdm_lof" if n else
                     f"the calibration operator ({operator}) writes no TDM keys (tdm_ais / tdm_lof)")


def realism_v2_require(tr: "Tree", standing: dict) -> dict:
    """[TW] realism v2 hard placement rules: scenario id -> (predicate, reason)."""
    sl, sn = standing.get("links", set()), standing.get("nes", set())

    def row_of(c):
        return c[2] if isinstance(c, tuple) else c

    def free(c):
        if isinstance(c, int):
            return str(c) not in sn
        r = row_of(c)
        a, b = str(r["a"]), str(r["b"])
        return frozenset((a, b)) not in sl and a not in sn and b not in sn

    def tdm_ends(r):
        da = norm_dev(r.get("device_type_a") or tr.nodes[int(r["a"])].get("device_type"))
        db = norm_dev(r.get("device_type_z") or tr.nodes[int(r["b"])].get("device_type"))
        return r.get("type", "radio") == "radio" and da in TDM_DEVICES and db in TDM_DEVICES

    nst = "not a chronic NE / link or a one-sided-degradation link (5.2, 2.9)"
    out = {sid: (free, nst) for sid in STANDING_FREE}
    out["P-28"] = (lambda c: free(c) and tdm_ends(row_of(c)), "both ends IP-20N / IP-20G (C3 TDM circuit); " + nst)
    out["P-29"] = (lambda c: free(c) and is_adaptive(row_of(c)), "Adaptive carriers (C4 ACM switching); " + nst)
    return out


def realism_v2_soft() -> dict:
    """[TW] realism v2 soft placement rules: scenario id -> (predicate, reason,
    manifest tag).  Candidates passing the rule are tried first; when none does, the target is chosen as before
    and the case manifest records the tag (the pop-ups are unchanged; only the ACM step / the RSL step is missing)."""
    def row_of(c):
        return c[2] if isinstance(c, tuple) else c
    return {
        "P-12": (lambda c: is_adaptive(row_of(c)) and not is_atpc(row_of(c)), "Adaptive, non-ATPC carriers (3.1, 3.2)",
                 "acm_fixed_or_atpc_target"),
        "P-15": (lambda c: is_adaptive(row_of(c)), "Adaptive carriers (3.1)", "acm_fixed_target"),
        "P-16": (lambda c: not is_atpc(row_of(c)), "non-ATPC carriers (3.2)", "atpc_target"),
    }


def merge_require(a: dict | None, b: dict) -> dict:
    """AND of two rule sets (Phase 1 realism_require and realism_v2_require)."""
    out = dict(a or {})
    for k, (p, r) in b.items():
        if k in out:
            p1, r1 = out[k]
            out[k] = ((lambda c, p1=p1, p=p: p1(c) and p(c)), f"{r1}; {r}")
        else:
            out[k] = (p, r)
    return out


def r6_backup_atpc(picks: dict, tr: "Tree", vdir: Path) -> dict | None:
    """3.2: R-6's backup hop (validation truth.json, as in oor_record; 1+1 = the target hop's standby carrier) and
    whether it runs ATPC.  Record only: the simulator adds the backup carrier's usable ATPC range to
    backup_extra_db itself, so the backup RSL step stays 20 dB below its ATPC set-point."""
    if "P-6" not in picks:
        return None
    tgt, why = picks["P-6"]
    link, params = split_target(tgt)
    if "-" not in link:
        return None
    a, b = (int(x) for x in link.split("#")[0].split("-"))
    bk = None
    try:
        for e in json.loads((vdir / "truth.json").read_text(encoding="utf-8")):
            if e.get("id") == "P-6":
                for x in e.get("root_link_ids") or []:
                    m = re.match(r"^(\d+)-(\d+)", x)
                    if m and {int(m.group(1)), int(m.group(2))} != {a, b}:
                        bk = frozenset((int(m.group(1)), int(m.group(2))))
    except (OSError, ValueError):
        return {"target": link, "note": "validation truth.json not readable: backup hop unknown"}
    if bk is None and str((tr.lk.get(frozenset((a, b))) or {}).get("protection")) == "1+1":
        bk = frozenset((a, b))
    if bk is None:
        return {"target": link, "note": "no backup hop in the validation truth.json"}
    row = tr.lk.get(bk)
    return {"target": link, "backup": "-".join(str(x) for x in sorted(bk)), "backup_atpc": is_atpc(row),
            "rule": "an ATPC backup gets its usable ATPC range on top of backup_extra_db in the simulator (3.2, TC)"}


#: Phase 1 8.2: corpus labels printed in the manifest (reports read them)
CORPUS_LABEL = {"generator_orig": "synthetic stress", "generator_orig_rf": "synthetic graph, link attributes from measured statistics",
                "generator_real": "synthetic (real-calibrated)", "real_anon": "attached networks",
                "real_anon_rz": "attached networks (realism attributes)",
                "generator_tails": "synthetic (fibre-fed tails)",
                "generator_real_v2": "synthetic (real-calibrated, real-like DCN father tree)"}
#: Phase 1 8.2: R-14 rain depth (depth_db, defined at 18 GHz) sized per case so that at least one hop at the
#: cell centre loses frame: depth = max(25, min over centre hops of (margin + 5) x 18 / f), capped at 100 dB
R14_MIN_DEPTH_DB, R14_MAX_DEPTH_DB = 25.0, 100.0


def size_r14_depth(picks: dict, tr: "Tree", atpc_rng: float | None = None) -> dict | None:
    """atpc_rng ([TW] realism v2, 3.2): recorded only; an ATPC centre hop needs no extra depth (eff_depth)."""
    if "P-14" not in picks:
        return None
    tgt, why = picks["P-14"]
    node, params = split_target(tgt)
    if "kind=rain" not in params:
        return None
    i = int(node)
    need = []
    for l in tr.links:
        if l.get("type", "radio") != "radio" or i not in (int(l["a"]), int(l["b"])):
            continue
        try:
            margin = float(l["designed_rsl_dbm"]) - float(l["rx_threshold_dbm"])
            f = float(l["freq_mhz"]) / 1000.0
        except (TypeError, KeyError, ValueError):
            continue
        # no ATPC extra: the simulator's ATPC returns to full TX power under a fade
        # (RSL = designed - max(range, D), eff_depth), so margin + 5 dB already crosses on an ATPC hop; adding the
        # range made rain cells on ATPC centre hops up to 15 dB x 18/f deeper than intended (more outage)
        extra = 0.0
        need.append(((margin + R1_MARGIN_PLUS_DB + extra) * RAIN_REF_GHZ / max(1.0, f), f"{l['a']}-{l['b']}",
                     round(margin, 1), f))
    rec = {"target": node, "rule": "depth_db = max(25, min over centre hops of (margin + 5) x 18 / f_GHz), <= 100"
                                   + ("; no ATPC extra (3.2: RSL = designed - max(range, D))" if atpc_rng is not None else "")}
    if not need:
        rec.update(depth_db=R14_MIN_DEPTH_DB, note="no centre radio hop with levels in the probe")
        return rec
    req, hop, margin, f = min(need)
    depth = min(R14_MAX_DEPTH_DB, max(R14_MIN_DEPTH_DB, math.ceil(req * 10 - 1e-6) / 10))
    kv = [p for p in params.split(";") if p and not p.startswith("depth_db=")]
    picks["P-14"] = (f"{node}:" + ";".join(kv + [f"depth_db={depth:g}"]), why)
    rec.update(depth_db=depth, hop=hop, margin_db=margin, freq_ghz=f)
    return rec


#: realism v1 (0.2): R-1 depth = max(R1_MIN_DEPTH_DB, target link margin + R1_MARGIN_PLUS_DB)
R1_MIN_DEPTH_DB, R1_MARGIN_PLUS_DB = 40.0, 5.0


def probe_is_p1(pdir: Path) -> bool:
    """True when the cached probe was written by a build with the per-link LOF margin
    (not --legacy=1); such manifests carry ``traffic.model``."""
    try:
        man = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool((man.get("traffic") or {}).get("model"))


def size_r1_depth(picks: dict, tr: Tree) -> dict | None:
    """Realism v1 (0.2): rewrite the R-1 pick's ``depth_db`` to max(40, margin + 5) in place.

    margin = designed_rsl_dbm - rx_threshold_dbm of the target link in the probe's links.csv
    (the simulator keeps one link per NE pair, so 'a-b' names exactly one row).  Returns the
    record written to the manifest, or None when there is no R-1 pick."""
    if "P-1" not in picks:
        return None
    tgt, why = picks["P-1"]
    link, params = split_target(tgt)
    a, b = (int(x) for x in link.split("#")[0].split("-"))
    row = tr.lk.get(frozenset((a, b)))
    rec = {"target": link, "rule": f"depth_db = max({R1_MIN_DEPTH_DB:g}, margin + {R1_MARGIN_PLUS_DB:g}), "
                                    "margin = designed_rsl_dbm - rx_threshold_dbm (probe links.csv)"}
    try:
        margin = float(row["designed_rsl_dbm"]) - float(row["rx_threshold_dbm"])
    except (TypeError, KeyError, ValueError):
        rec.update(margin_db=None, depth_db=R1_MIN_DEPTH_DB, note="target link or its levels missing in the probe")
        return rec
    depth = max(R1_MIN_DEPTH_DB, math.ceil((margin + R1_MARGIN_PLUS_DB) * 10 - 1e-6) / 10)
    kv = [p for p in params.split(";") if p and not p.startswith("depth_db=")] if params else []
    new_params = ";".join([f"depth_db={depth:g}"] + kv)
    picks["P-1"] = (f"{link}:{new_params}", why)
    rec.update(margin_db=round(margin, 2), depth_db=depth)
    return rec


# ----------------------------------------------------------------------------- realism step 0.1 (D1)

#: depth of each D1 scenario at its default parameters (registry of mw-unified.cc) and the slack of the D1
#: placement rule (a fault of depth D crosses when threshold >= designed - D + 1 dB)
OOR_DEPTH = {"P-16": 10.8, "P-12": 12.0, "P-6": 20.0, "P-14": 25.0}
OOR_SLACK_DB, RAIN_REF_GHZ = 1.0, 18.0


def probe_has_oor(pdir: Path) -> bool:
    """True when the cached probe's links.csv carries the drawn 1727 thresholds (realism step 0.1)."""
    try:
        with open(pdir / "links.csv", newline="", encoding="utf-8") as f:
            return "rsl_oor_dbm_a" in next(csv.reader(f), [])
    except OSError:
        return False


def oor_ends(row: dict, depth: float) -> list[dict]:
    """Per receiving end of a probe links.csv row: does a fault of `depth` dB cross its 1727 threshold."""
    out = []
    try:
        des = float(row["designed_rsl_dbm"])
    except (TypeError, KeyError, ValueError):
        return out
    for side, ne in (("a", row.get("a")), ("z", row.get("b"))):
        v = row.get(f"rsl_oor_dbm_{side}")
        if v in (None, ""):
            continue
        thr = float(v)
        out.append({"ne": ne, "thr": thr, "rsl": round(des - depth, 1), "crosses": des - depth < thr - OOR_SLACK_DB})
    return out


def oor_crosses(row: dict | None, depth: float) -> bool:
    return bool(row) and row.get("type", "radio") == "radio" and any(e["crosses"] for e in oor_ends(row, depth))


def rain_depth(row: dict, depth: float = OOR_DEPTH["P-14"]) -> float:
    try:
        f = float(row.get("freq_mhz") or 0) / 1000.0
    except ValueError:
        f = 0.0
    return depth * max(1.0, f) / RAIN_REF_GHZ


def oor_prefer(tr: "Tree", atpc_rng: float | None = None) -> dict:
    """Predicates of pick_targets for the D1 scenarios (probe thresholds).  atpc_rng ([TW] realism v2, 3.2): an
    ATPC centre hop of R-14 rain sees the cell depth minus its ATPC range."""
    def row_of(c):
        if isinstance(c, tuple):        # tree edge (child, father, link row)
            return c[2]
        return c

    def adj_backup_crosses(c):
        r = row_of(c)
        a, b = int(r["a"]), int(r["b"])
        if str(r.get("protection")) == "1+1":
            return oor_crosses(r, OOR_DEPTH["P-6"])
        # the simulator's backup hop (AltFirstLink) starts at one end of the target: any other radio hop
        # at either end that crosses makes the candidate worth trying (checked after validation)
        for l in tr.links:
            x, y = int(l["a"]), int(l["b"])
            if {x, y} != {a, b} and ({x, y} & {a, b}) and oor_crosses(l, OOR_DEPTH["P-6"]):
                return True
        return False

    def rain_crosses(i):
        for l in tr.links:
            if l.get("type", "radio") == "radio" and i in (int(l["a"]), int(l["b"])) and \
                    oor_crosses(l, eff_depth(l, rain_depth(l), atpc_rng)):
                return True
        return False

    return {"P-16": lambda c: oor_crosses(row_of(c), OOR_DEPTH["P-16"]),
            "P-12": lambda c: oor_crosses(row_of(c), OOR_DEPTH["P-12"]),
            "P-6": adj_backup_crosses,
            "P-14": rain_crosses}


def oor_record(sid: str, tgt: str, status: str, tr: "Tree", vdir: Path, atpc_rng: float | None = None) -> dict:
    """Manifest record of one D1 scenario: target, status (crosses | pm_only) and the ends it was judged on."""
    link, _ = split_target(tgt)
    rec = {"target": tgt, "status": status, "depth_db": OOR_DEPTH[sid], "rule": "designed - depth < threshold - 1"}
    if sid in ("P-16", "P-12") and "-" in link:
        a, b = (int(x) for x in link.split("#")[0].split("-"))
        rec["ends"] = oor_ends(tr.lk.get(frozenset((a, b))) or {}, OOR_DEPTH[sid])
    elif sid == "P-6" and "-" in link:
        a, b = (int(x) for x in link.split("#")[0].split("-"))
        bk = None
        try:
            truth = json.loads((vdir / "truth.json").read_text(encoding="utf-8"))
            for e in truth:
                if e.get("id") == "P-6":
                    for x in e.get("root_link_ids") or []:
                        m = re.match(r"^(\d+)-(\d+)", x)
                        if m and {int(m.group(1)), int(m.group(2))} != {a, b}:
                            bk = frozenset((int(m.group(1)), int(m.group(2))))
        except (OSError, ValueError):
            rec["note"] = "validation truth.json not readable: backup hop unknown"
        if bk is None and str((tr.lk.get(frozenset((a, b))) or {}).get("protection")) == "1+1":
            bk = frozenset((a, b))
        if bk is not None:
            rec["backup"] = "-".join(str(x) for x in sorted(bk))
            rec["ends"] = oor_ends(tr.lk.get(bk) or {}, OOR_DEPTH["P-6"])
            rec["status"] = "crosses" if any(e["crosses"] for e in rec["ends"]) else "pm_only"
    elif sid == "P-14":
        i = int(link)
        hops = {}
        for l in tr.links:
            if l.get("type", "radio") == "radio" and i in (int(l["a"]), int(l["b"])):
                d = eff_depth(l, rain_depth(l), atpc_rng)
                hops[f"{l['a']}-{l['b']}"] = {"depth_db": round(d, 1), "ends": oor_ends(l, d)}
        rec["centre_hops"] = hops
        rec["depth_db"] = "25 x f/18 GHz at the centre"
    return rec


def fault_spec(sid: str, tgt: str, t0: int, t1: int) -> str:
    return f"{sid}:{tgt}@{t0}:{t1}"


def split_target(tgt: str) -> tuple[str, str]:
    """'1-2:depth_db=40' -> ('1-2', 'depth_db=40'); 'g:all:share=0.1' -> ('g:all', 'share=0.1')."""
    if tgt.startswith("g:"):
        parts = tgt.split(":")
        return ":".join(parts[:2]), ":".join(parts[2:])
    t, _, p = tgt.partition(":")
    return t, p


# ----------------------------------------------------------------------------- main

def topo_files(work_code: Path, sets: list[str], only: set[str],
               skip_missing: bool = False) -> list[tuple[str, str, Path]]:
    out = []
    for s in sets:
        d = work_code / "unified_sim" / "topology" / "sets" / s
        if not (d / "index.csv").is_file():
            # [INT] a set without index.csv (for example real_anon, which is not in this repository): skipped where
            # only the --sample-insight spec is resolved, a clear stop where the set was asked for with --sets
            if skip_missing:
                continue
            raise SystemExit(f"[make_cases] topology set '{s}': {d / 'index.csv'} not found")
        idx = read_csv(d / "index.csv")
        for r in idx:
            name = Path(r["file"]).stem
            if only and name not in only and f"{s}/{name}" not in only:
                continue
            out.append((s, name, d / r["file"]))
    return out


def parse_high(spec: str, topos: list[tuple[str, str, Path]]) -> set[str]:
    """'generator_orig:3,generator_real:10' -> set of 'set/topo' keys.

    ``<set>:*`` all; ``<set>:N`` N spread over the size range; ``<set>:smallN`` the N smallest;
    ``<set>:a+b`` named topologies."""
    chosen = set()
    if not spec:
        return chosen
    for item in spec.split(","):
        s, _, what = item.partition(":")
        cands = [(n, p) for ss, n, p in topos if ss == s]
        if what in ("*", "all", ""):
            chosen.update(f"{s}/{n}" for n, _ in cands)
        elif what.startswith("small") and what[5:].isdigit():
            k = int(what[5:])
            sized = sorted(cands, key=lambda np_: len(json.loads(np_[1].read_text())["devices"]))
            chosen.update(f"{s}/{n}" for n, _ in sized[:k])
        elif what.isdigit():
            k = int(what)
            # spread over sizes: every (len/k)-th topology in size order
            sized = sorted(cands, key=lambda np_: len(json.loads(np_[1].read_text())["devices"]))
            if sized:
                step = max(1, len(sized) // k)
                chosen.update(f"{s}/{n}" for n, _ in sized[::step][:k])
        else:
            chosen.update(f"{s}/{x}" for x in what.split("+"))
    return chosen


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    ap.add_argument("--sets", default=",".join(SETS))
    ap.add_argument("--topos", default="", help="comma list of topology names (or set/name) to include")
    ap.add_argument("--scenarios", default="all", help="comma list of scenario ids (default all)")
    ap.add_argument("--high", default="", help="high-fidelity selection, e.g. 'generator_real:10' "
                                              "or 'generator_real:real_s001_n70'")
    ap.add_argument("--high-scenarios", default="all", help="scenario ids for high fidelity (BASE included)")
    ap.add_argument("--rate-scale", type=float, default=1000.0)
    ap.add_argument("--sample-insight", default=None,
                    help="topologies whose cases keep a gzip of the Insight files (resolved against the sets on "
                         f"disk; default '{SAMPLE_INSIGHT}', with --realism also '{SAMPLE_INSIGHT_RZ}')")
    ap.add_argument("--keep-insight-all", action="store_true",
                    help="every case keeps insight.tgz (keep_insight=1 on every row; overrides --sample-insight)")
    ap.add_argument("--orig-layer", action="store_true",
                    help="every case also emits and scores the original codes (column orig_layer=1)")
    ap.add_argument("--realism", action="store_true",
                    help="realism model, for example R-1 depth_db = max(40, target link margin + 5) from the "
                         "probe's links.csv; default off, so older case lists stay reproducible")
    ap.add_argument("--p14-kind", default="rain", choices=("rain", "temp", "storm", "mains"),
                    help="R-14 field kind of the case list (default rain)")
    ap.add_argument("--no-new-cases", action="store_true",
                    help="with --realism: leave the new categories C1-C4 (P-26..P-29) out of the default list")
    ap.add_argument("--out", default="cases.csv")
    args = ap.parse_args()

    work = Path(args.work)
    code = work / "code"
    sets = [s for s in args.sets.split(",") if s]
    only = {t for t in args.topos.split(",") if t}
    scen = SCENARIOS if args.scenarios == "all" else [s for s in args.scenarios.split(",") if s != "BASE"]
    if args.realism and args.scenarios == "all" and not args.no_new_cases:
        scen = SCENARIOS + NEW_SCENARIOS          # [TW] realism v2: C1-C4
    if not args.realism and any(s in NEW_SCENARIOS for s in scen):
        raise SystemExit(f"[make_cases] {', '.join(s for s in scen if s in NEW_SCENARIOS)}: the new categories "
                         "C1-C4 need --realism")
    hscen = None if args.high_scenarios == "all" else set(args.high_scenarios.split(","))
    topos = topo_files(code, sets, only)
    high = parse_high(args.high, topos)
    # [INT] the sample is resolved against the sets on disk (SETS + --sets + every set the spec names; a set
    # without index.csv is skipped), so 'real_anon_rz:*' selects real_anon_rz and a clean clone (no real_anon)
    # runs; default unchanged without --realism (older case lists stay reproducible)
    sample_spec = args.sample_insight
    if sample_spec is None:
        sample_spec = SAMPLE_INSIGHT + ("," + SAMPLE_INSIGHT_RZ if args.realism else "")
    sample_sets = list(dict.fromkeys(list(SETS) + sets + [it.partition(":")[0] for it in sample_spec.split(",") if it]))
    sample = parse_high(sample_spec, topo_files(code, sample_sets, set(), skip_missing=True))

    calib_dir = work / "calib"
    calib_dir.mkdir(parents=True, exist_ok=True)
    catalog = json.loads((code / "unified_sim/writer/alarm_catalog.json").read_text(encoding="utf-8"))
    rekeyed = {}
    atpc_rngs: dict[str, tuple[float, str]] = {}   # [TW] realism v2 (3.2): ATPC range per calibration population

    rows, manifest_topos = [], {}
    for s, name, path in topos:
        key = f"{s}/{name}"
        pop, why = calib_for(s, name, net_e_calib_on(args.realism, code))
        if pop not in rekeyed:
            src = code / "unified_sim/calib" / f"calib_{pop}.json"
            dst = calib_dir / f"calib_{pop}.runner.json"
            out = rekey(json.loads(src.read_text(encoding="utf-8")), catalog)
            dst.write_text(json.dumps(out, indent=1), encoding="utf-8")
            rekeyed[pop] = (dst, out["_runner_rekey"])
            atpc_rngs[pop] = atpc_range_of(out)
        calib = rekeyed[pop][0]
        seed = topo_seed(s, name)
        pdir = work / "probe" / s / name
        rc, txt = 0, ""
        probe_rerun = ""
        if args.realism:   # [TW] realism v2: background probe (standing labels), fresh from the current binary
            bgdir = work / "probe_bg" / s / name
            brc, btxt = run_sim(path, calib, seed, bgdir, background=1)
            bsteps = probe_steps(bgdir) if brc == 0 else None
            if (pdir / "nodes.csv").is_file() and bsteps is not None and probe_steps(pdir) != bsteps:
                probe_rerun = "cached probe written by a build with other realism steps (e.g. no 3.1 / 3.2 columns)"
                print(f"[make_cases] {key}: re-running the probe ({probe_rerun})")
                (pdir / "nodes.csv").unlink()
        if args.realism and (pdir / "nodes.csv").is_file() and probe_is_p1(pdir) and not probe_has_oor(pdir):
            probe_rerun = "cached probe has no 1727 threshold columns (realism step 0.1)"
            print(f"[make_cases] {key}: re-running the probe ({probe_rerun})")
            (pdir / "nodes.csv").unlink()
        if args.realism and (pdir / "nodes.csv").is_file() and probe_is_p1(pdir) and not probe_has_devices(pdir):
            probe_rerun = "cached probe has no device_type columns (Phase 1, 4.3)"
            print(f"[make_cases] {key}: re-running the probe ({probe_rerun})")
            (pdir / "nodes.csv").unlink()
        if args.realism and (pdir / "nodes.csv").is_file() and not probe_is_p1(pdir):
            # the cached probe has no per-link margin (legacy or older build): 0.2 needs a new one
            probe_rerun = "cached probe written by a legacy or older build (no per-link LOF margin)"
            print(f"[make_cases] {key}: re-running the probe ({probe_rerun})")
            (pdir / "nodes.csv").unlink()   # run_sim replaces the whole probe directory
        if not (pdir / "nodes.csv").is_file():
            rc, txt = run_sim(path, calib, seed, pdir)
        if rc != 0 or not (pdir / "nodes.csv").is_file():
            manifest_topos[key] = {"error": f"probe failed rc={rc}: {txt[-400:]}"}
            print(f"[make_cases] {key}: PROBE FAILED rc={rc}")
            continue
        if args.realism and not probe_is_p1(pdir):
            raise SystemExit(f"[make_cases] --realism: the probe of {key} has no per-link LOF margin; {BINARY} is a "
                             "legacy or older build (set MWU_BINARY to the realism build)")
        tr = Tree(read_csv(pdir / "nodes.csv"), read_csv(pdir / "links.csv"))
        excluded: dict[str, set] = defaultdict(set)
        rejected = []
        r1_depth = None
        r14_depth = None
        oor = {}
        v2 = None              # [TW] realism v2 context and manifest record (--realism only)
        dropped: dict[str, str] = {}   # [TW] scenarios the simulator rejects as an id (unknown / step off)
        if args.realism:
            arng, arng_src = atpc_rngs.get(pop, (ATPC_RANGE_DB, "default"))
            if "3.2" not in (probe_steps(pdir) or []):   # [TW review] as gates.py: no ATPC model without step 3.2
                arng, arng_src = None, "step 3.2 not in the probe build's realism.steps (no ATPC model)"
            standing = standing_labels(bgdir) if brc == 0 else {"links": set(), "nes": set(), "kinds": {},
                                                                 "error": f"background probe rc={brc}: {btxt[-200:]}"}
            hubs, vinfo = vpn_hubs(pdir, tr)
            tdm_ok, tdm_why = tdm_ok_for(catalog, WRITER_STYLE.get(pop, pop))
            radio_rows = [l for l in tr.links if l.get("type") == "radio"]
            v2 = {"atpc_range_db": arng, "atpc_range_src": arng_src,
                  "standing": {"kinds": standing.get("kinds", {}), "links": len(standing["links"]),
                               "nes": len(standing["nes"]), **({"error": standing["error"]} if "error" in standing
                                                               else {})},
                  "radio_links": len(radio_rows),
                  "adaptive_links": sum(is_adaptive(l) for l in radio_rows),
                  "atpc_links": sum(is_atpc(l) for l in radio_rows),
                  "config_columns": [c for c in ("acm_mode", "atpc") if radio_rows and c in radio_rows[0]],
                  "vpn": vinfo, "tdm": tdm_why}
            new_ctx = {"vpn_hubs": hubs, "tdm_ok": tdm_ok, "tdm_why": tdm_why}
        for attempt in range(12):
            oor_status: dict = {}
            soft_status: dict = {}
            prefer = {k: v for k, v in oor_prefer(tr, v2 and v2["atpc_range_db"]).items() if k in scen} \
                if args.realism else None
            require = {k: v for k, v in realism_require(tr, args.p14_kind).items() if k in scen} \
                if args.realism else None
            if args.realism:   # [TW] realism v2 rules AND Phase 1 rules
                require = merge_require(require, {k: v for k, v in realism_v2_require(tr, standing).items()
                                                  if k in scen})
            picks, skips = pick_targets(tr, f"{seed}", excluded, prefer, oor_status, require, args.p14_kind,
                                        new_ctx if args.realism and any(x in scen for x in NEW_SCENARIOS) else None,
                                        {k: v for k, v in realism_v2_soft().items() if k in scen}
                                        if args.realism else None, soft_status)
            picks = {k: v for k, v in picks.items() if k in scen}
            for sid, why_d in dropped.items():
                picks.pop(sid, None)
                skips[sid] = why_d
            if args.realism:   # 0.2: size the R-1 depth before validation, so the validated spec is the final one
                r1_depth = size_r1_depth(picks, tr)
                r14_depth = size_r14_depth(picks, tr, v2["atpc_range_db"])   # Phase 1 8.2 (+ [TW] 3.2 ATPC range)
            spec = ",".join(fault_spec(sid, picks[sid][0], 100, 800) for sid in scen if sid in picks)
            rc, txt = run_sim(path, calib, seed, work / "probe" / s / name / "_validate", spec)
            if rc == 0:
                if args.realism:   # step 0.1: what the D1 scenarios cross (P-6: backup hop from the validation)
                    v2["r6_backup"] = r6_backup_atpc(picks, tr, work / "probe" / s / name / "_validate")
                    v2["soft_rule_not_met"] = {k: v for k, v in soft_status.items() if k in picks}
                    oor = {sid: oor_record(sid, picks[sid][0], st, tr, work / "probe" / s / name / "_validate",
                                           v2["atpc_range_db"])
                           for sid, st in sorted(oor_status.items()) if sid in picks}
                break
            m = re.search(r"fault '([^']+)'", txt)
            if not m:
                manifest_topos[key] = {"error": f"validation failed: {txt[-400:]}"}
                break
            bad = m.group(1)
            sid = bad.split(":")[0]
            line = next((x for x in txt.splitlines() if f"fault '{bad}'" in x), "")
            if args.realism and sid in NEW_SCENARIOS and re.search(r"unknown scenario id|realism step", line):
                dropped[sid] = f"simulator rejects {sid} ({NEW_STEP[sid]}): {line.strip()[:160]}"
                rejected.append({"spec": bad, "error": line.strip()[:200]})
                continue
            tgt = split_target(bad.split(":", 1)[1].split("@")[0])[0]
            excluded[sid].add(tgt)
            if sid == "P-28" and tgt.count("-") == 1:   # [TW review] the seeded end swap writes b-a for candidate a-b
                excluded[sid].add("-".join(tgt.split("-")[::-1]))
            rejected.append({"spec": bad, "error": txt.strip().splitlines()[-1][:200]})
        if args.realism and rc != 0 and key not in manifest_topos:   # [TW] 12 rejected attempts: never unvalidated
            manifest_topos[key] = {"error": f"validation still failing after 12 attempts: {txt[-300:]}"}
        shutil.rmtree(work / "probe" / s / name / "_validate", ignore_errors=True)
        if "error" in manifest_topos.get(key, {}):
            print(f"[make_cases] {key}: {manifest_topos[key]['error'][:200]}")
            continue
        n_sites, n_links = len(tr.nodes), len(tr.links)
        cores = [tr.nodes[c]["ip"] for c in tr.cores]
        manifest_topos[key] = {
            "file": str(path.relative_to(code)), "n_sites": n_sites, "n_links": n_links,
            "n_radio": sum(1 for l in tr.links if l["type"] == "radio"), "n_cores": len(tr.cores),
            "calib_population": pop, "calib_reason": why, "seed": seed,
            "picked": {k: {"target": v[0], "why": v[1]} for k, v in picks.items()},
            "skipped": {k: v for k, v in skips.items() if k in scen},
            "rejected_by_simulator": rejected,
        }
        if args.realism:   # only with --realism, so the default manifest is unchanged
            manifest_topos[key]["realism"] = {"r1_depth": r1_depth, "probe_rerun": probe_rerun or None,
                                              "oor_targets": oor, "r14_depth": r14_depth,
                                              "corpus_label": CORPUS_LABEL.get(s, s), "v2": v2}
        fids = ["low"] + (["high"] if key in high else [])
        for fid in fids:
            for sid in ["BASE"] + scen:
                if fid == "high" and hscen is not None and sid not in hscen:
                    continue
                if sid != "BASE" and sid not in picks:
                    continue
                tgt, why_t = picks[sid] if sid != "BASE" else ("", "no-fault baseline")
                faults = fault_spec(sid, tgt, FAULT_T0, FAULT_T1) if sid != "BASE" else ""
                tag = "BASE" if sid == "BASE" else scen_tag(sid)
                rows.append({
                    "case_id": f"{s}/{name}/{fid}/{tag}", "set": s, "topo": name,
                    "topo_file": str(path.relative_to(code)).replace("\\", "/"),
                    "n_sites": n_sites, "n_links": n_links, "scenario": sid, "target": tgt,
                    "target_why": why_t, "faults": faults, "fidelity": fid,
                    "rate_scale": args.rate_scale if fid == "high" else "",
                    "sim_hours": SIM_HOURS, "start_epoch": START_EPOCH, "seed": seed, "background": 1,
                    "calib_pop": pop, "calib_file": str(calib), "writer_style": WRITER_STYLE.get(pop, "net_a"),
                    "fault_t0": FAULT_T0 if faults else "", "fault_t1": FAULT_T1 if faults else "",
                    "win_start_utc": WIN_START_UTC, "win_hours": WIN_HOURS, "win_baseline_hours": WIN_BASELINE_HOURS,
                    "cores": ",".join(cores), "keep_insight": int(args.keep_insight_all or key in sample),
                    **({"orig_layer": 1} if args.orig_layer else {}),   # without the option: cases.csv as before
                })
        print(f"[make_cases] {key}: n={n_sites} picked={len(picks)} skipped={list(skips)} "
              f"rejected={len(rejected)} fid={fids}")

    out = work / args.out
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    man = {
        "cases_csv": str(out), "n_cases": len(rows),
        "scenarios": scen, "sim_hours": SIM_HOURS, "start_epoch": START_EPOCH,
        "fault_window_s": [FAULT_T0, FAULT_T1], "background": 1,
        "translator_window": {"start_utc": WIN_START_UTC, "hours": WIN_HOURS, "baseline_hours": WIN_BASELINE_HOURS},
        "calibration_rules": [{"set": s, "name_regex": rx, "population": p, "reason": w} for s, rx, p, w in CALIB_RULES],
        "calibration_rekey": {p: v[1] for p, v in rekeyed.items()},
        "seed_rule": "sha1('<set>/<topo>') -> one seed per topology, shared by all its cases",
        "high_fidelity": sorted(high), "rate_scale": args.rate_scale,
        "insight_sample": sorted(sample),
        "topologies": manifest_topos,
    }
    if args.realism:
        man["realism"] = {"version": 1, "steps": ["0.1", "0.2", "4.6", "6.2", "8.2",
                                                  "2.9", "3.1", "3.2", "5.2", "C1", "C2", "C3", "C4"],
                          "placement_rules": {"P-1": "bridge hop (6.2)", "N-1": "bridge hop (6.2)",
                                              "N-5": "bridge hop (6.2)",
                                              "P-17": "bridge hop, failed unit split-mount IP-20N/G/A or IP-10 "
                                                      "(4.6, 6.2)",
                                              "P-14": "temp field centred on IP-20G/GX/N (4.6; --p14-kind temp)",
                                              "P-12": "Adaptive, non-ATPC carriers first (3.1, 3.2; else the "
                                                      "old target, tag acm_fixed_or_atpc_target)",
                                              "P-15": "Adaptive carriers first (3.1; else tag acm_fixed_target)",
                                              "P-16": "non-ATPC carriers first (3.2; else tag atpc_target)",
                                              "P-6": "ATPC backup: the simulator adds the usable ATPC range (3.2, "
                                                     "TC); recorded as r6_backup",
                                              "P-14 depth": "+ ATPC range on ATPC centre hops (3.2)",
                                              "every single target": "no standing BG label: chronic NE / link, "
                                                                     "one-sided degradation (5.2, 2.9; kinds "
                                                                     + "|".join(STANDING_KINDS) + ")",
                                              "P-26": "C1: radio DCN-tree bridge hop with a subtree > radio hop "
                                                      "on a cycle off the DCN tree",
                                              "P-27": "C2: non-core site, radio degree >= 3, on the most VPN "
                                                      "paths (>= 2)",
                                              "P-28": "C3: radio link with both ends IP-20N/G, failing end by seed, "
                                                      "kind=los on 4.3 % (seeded); skipped when the operator writes "
                                                      "no TDM keys",
                                              "P-29": "C4: Adaptive radio hop, dir=both on 36 % (seeded)"},
                          "new_cases": [s for s in scen if s in NEW_SCENARIOS],
                          "p14_kind": args.p14_kind,
                          "oor_rule": "step 0.1: R-16, R-12, R-6 backup, R-14 rain targets drawn first among "
                                      "candidates whose fault crosses a probe 1727 threshold (designed - depth < "
                                      "threshold - 1 dB); none -> old target, status pm_only",
                          "r1_depth_rule": f"depth_db = max({R1_MIN_DEPTH_DB:g}, margin + {R1_MARGIN_PLUS_DB:g}); "
                                           "margin = designed_rsl_dbm - rx_threshold_dbm of the target link in "
                                           "the probe's links.csv"}
    (work / (Path(args.out).stem + "_manifest.json")).write_text(json.dumps(man, indent=1), encoding="utf-8")
    print(f"[make_cases] wrote {len(rows)} cases to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
