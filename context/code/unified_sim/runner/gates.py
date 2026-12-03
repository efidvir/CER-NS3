#!/usr/bin/env python3
"""Comparison of simulator runs: earlier model, fidelities, alarms of a fault.
Standard library only.

    python3 gates.py legacy A B            [--ignore-key KEY ...] [--exclude GLOB ...] [--json OUT]
    python3 gates.py fidelity LOW HIGH     [--ignore-key KEY ...] [--exclude GLOB ...] [--json OUT]
    python3 gates.py regression CASE TWIN  [--expect expected_popups.json] [--ref REF REF_TWIN]
                                           [--strict] [--json OUT]

legacy      A and B are simulator bundles (--outDir), e.g. the new build with --legacy=1 against the
            reference build with --legacy=1.  Every file must be byte-identical; in
            manifest.json only ``binary``, ``wall_time_s`` and ``wall_per_sim_hour_s`` may differ (add
            more with --ignore-key, dotted, fnmatch patterns).  One SAME/DIFF line per file.
fidelity    LOW and HIGH are the bundles of one case at the two fidelities.  Both must write the same
            files and the same columns, and every file (orig_state/* included) must be byte-identical,
            except the Ethernet counters of pm_eth.csv (tput_peak_mbps, tput_avg_mbps, util_peak_pct,
            util_avg_pct, util_exceed_s, tput_exceed_s, cap_exceed_s) and the run-time and packet keys
            of manifest.json (fidelity, wall_*, traffic.packets_*, traffic.tcp_*, traffic.ns3_*,
            traffic.error_model_*, traffic.delivered_mbit, traffic.vpn_delivered_mbit).  Reports per
            file and, for a CSV that differs, per column (rows matched on the file's key columns).
regression  CASE is a fault case, TWIN its same-seed no-fault twin (the BASE case: common random
            numbers, so the background rows coincide).  Rows present in the case and absent in the twin
            (multiset on alarm_key, ne_id, link_id, raised) are the fault-caused pop-ups.  They are
            compared with expected_popups.json (docs/SCENARIOS.md §2.2 in simulator alarm keys, every
            key checked against unified_sim/writer/alarm_catalog.json): presence and place (truth.json
            footprint, both ends, far end, ...), the NE-time order of first raises, and that each first
            raise lies inside the fault window of truth.json.  --ref REF REF_TWIN also lists every first
            raise that moved by more than 60 s against a reference pair (e.g. the --legacy=1
            twins).  Pop-ups pending a decision are reported, not failed, unless --strict.
            RFU RX level out of range (1727) follows step 0.1: pop-ups marked "oor" are
            checked per receiving link end with the condition oor_reachable (end RSL under the fault below
            that end's threshold, links.csv rsl_oor_dbm_a / rsl_oor_dbm_z of realism step 0.1): present
            where reachable, ABSENT (PM-only) where not, reported only within oor_margin_db of the threshold.
            'absent' (alias 'forbidden') entries list keys that must NOT be
            fault-caused at a place (C1: no radio or port alarm at the hop's ends); 'exclusive': true fails on any
            fault-caused key outside the expected list (C3); 'orig_popups' check original-simulator codes in the
            alarms_orig.csv of orig_alarms.py (case minus twin; SKIP when the orig layer did not run; C1
            ospf_neighbor_down at both ends); condition step:<id> holds when the bundle's
            manifest realism.steps lists the step (companions of steps 5.5, 5.6, 6.5, 6.6, 6.7); an end of an
            ATPC hop (links.csv atpc 1, step 3.2) sees max(0, depth - ATPC range) (calib model.atpc.range_db,
            default 15 dB).
            CASE and TWIN may be bundles or run_case.py case folders (events.csv.gz, links.csv,
            nodes.csv, truth.json are kept there; <case>/bundle with --keep-bundle).

Exit code: 0 PASS, 1 FAIL, 2 bad input.  --json writes the full report.
"""
from __future__ import annotations

import argparse
import csv
import filecmp
import fnmatch
import gzip
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent.parent
DEFAULT_EXPECT = HERE / "expected_popups.json"
DEFAULT_CATALOG = CODE / "unified_sim" / "writer" / "alarm_catalog.json"
DEFAULT_ORIG_RULES = CODE / "unified_sim" / "writer" / "orig_alarm_rules.json"   # [TW] orig_popups codes

LEGACY_IGNORE = ("binary", "wall_time_s", "wall_per_sim_hour_s")
FIDELITY_IGNORE = ("fidelity", "wall_time_s", "wall_per_sim_hour_s", "traffic.packets_*", "traffic.tcp_*",
                   "traffic.split_*",
                   "traffic.ns3_*", "traffic.error_model_*", "traffic.delivered_mbit", "traffic.vpn_delivered_mbit")
ETH_COUNTERS = ("tput_peak_mbps", "tput_avg_mbps", "util_peak_pct", "util_avg_pct", "util_exceed_s",
                "tput_exceed_s", "cap_exceed_s")
#: key columns per bundle CSV (rows of two files are matched on them for the per-column report)
KEY_COLS = {
    "pm_radio.csv": ("link_id", "carrier", "side", "t_end"),
    "pm_eth.csv": ("link_id", "side", "t_end"),
    "events.csv": ("ne_id", "link_id", "carrier", "alarm_key", "raised"),
    "reach.csv": ("ne_id", "t_from"),
    "nodes.csv": ("id",),
    "links.csv": ("link_id",),
    "orig_state/cd_10s.csv": ("t_end", "link_id", "carrier", "rx_side"),
    "orig_state/flow_10s.csv": ("t_end", "site_id", "dir", "core_id"),
    "orig_state/ld_10s.csv": ("t_end", "link_id", "dir"),
    "orig_state/link.csv": ("t", "link_id"),
    "orig_state/ne.csv": ("t", "ne_id"),
}
GENERIC_KEYS = ("t", "t_end", "t_from", "id", "vpn_id", "link_id", "ne_id", "site_id", "carrier", "side", "dir")
MAX_PARSE_BYTES = 400_000_000   # larger CSVs that differ get the first differing line only


class InputError(Exception):
    pass


# ----------------------------------------------------------------------------- file helpers

def open_text(p: Path):
    return gzip.open(p, "rt", encoding="utf-8", newline="") if p.suffix == ".gz" else \
        open(p, encoding="utf-8", newline="")


def list_files(d: Path, exclude: list[str]) -> dict[str, Path]:
    if not d.is_dir():
        raise InputError(f"not a directory: {d}")
    out = {}
    for p in sorted(d.rglob("*")):
        if p.is_file():
            rel = p.relative_to(d).as_posix()
            if not any(fnmatch.fnmatch(rel, g) for g in exclude):
                out[rel] = p
    return out


def same_content(a: Path, b: Path) -> bool:
    if a.suffix == ".gz" and b.suffix == ".gz":   # the gzip header holds a time stamp: compare the content
        with gzip.open(a, "rb") as fa, gzip.open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 20), fb.read(1 << 20)
                if x != y:
                    return False
                if not x:
                    return True
    return filecmp.cmp(a, b, shallow=False)


def first_diff_line(a: Path, b: Path) -> dict:
    n = 0
    with open_text(a) as fa, open_text(b) as fb:
        for la, lb in zip(fa, fb):
            n += 1
            if la != lb:
                return {"first_diff_line": n, "a": la.rstrip("\r\n")[:200], "b": lb.rstrip("\r\n")[:200]}
        ra, rb = sum(1 for _ in fa), sum(1 for _ in fb)
    return {"first_diff_line": n + 1, "a_extra_lines": ra, "b_extra_lines": rb}


def read_csv(p: Path) -> tuple[list[str], list[list[str]]]:
    with open_text(p) as f:
        r = csv.reader(f)
        header = next(r, [])
        return header, list(r)


def csv_diff(a: Path, b: Path, rel: str) -> dict:
    """Header, row and per-column differences of two CSVs (rows matched on the file's key columns)."""
    if max(a.stat().st_size, b.stat().st_size) > MAX_PARSE_BYTES:
        return {"too_large": True, **first_diff_line(a, b)}
    ha, ra = read_csv(a)
    hb, rb = read_csv(b)
    out = {"rows": [len(ra), len(rb)]}
    if ha != hb:
        out["header"] = {"only_a": [c for c in ha if c not in hb], "only_b": [c for c in hb if c not in ha],
                         "same_set_other_order": set(ha) == set(hb)}
        return out
    kc = KEY_COLS.get(rel) or KEY_COLS.get(rel.split("/")[-1]) or tuple(c for c in GENERIC_KEYS if c in ha)
    kc = tuple(c for c in kc if c in ha)
    idx = [ha.index(c) for c in kc] if kc else list(range(len(ha)))
    ga, gb = defaultdict(list), defaultdict(list)
    for r in ra:
        ga[tuple(r[i] if i < len(r) else "" for i in idx)].append(r)
    for r in rb:
        gb[tuple(r[i] if i < len(r) else "" for i in idx)].append(r)
    only_a = only_b = matched = 0
    cols = Counter()
    for k in set(ga) | set(gb):
        la, lb = ga.get(k, []), gb.get(k, [])
        n = min(len(la), len(lb))
        for x, y in zip(la[:n], lb[:n]):   # duplicates paired in file order
            matched += 1
            if x != y:
                if len(x) != len(y):
                    cols["<row length>"] += 1
                for ci, (u, v) in enumerate(zip(x, y)):
                    if u != v:
                        cols[ha[ci]] += 1
        only_a += len(la) - n
        only_b += len(lb) - n
    out.update(key=list(kc) or ["<whole row>"], matched=matched, only_a=only_a, only_b=only_b, cols=dict(cols))
    if not cols and not only_a and not only_b:
        out["order_only"] = True
    return out


def flatten(o, pre: str = "") -> dict:
    if isinstance(o, dict) and o:
        out = {}
        for k, v in o.items():
            out.update(flatten(v, f"{pre}.{k}" if pre else str(k)))
        return out
    return {pre: o}


def manifest_diff(a: Path, b: Path, ignore: list[str]) -> dict:
    try:
        fa = flatten(json.loads(a.read_text(encoding="utf-8")))
        fb = flatten(json.loads(b.read_text(encoding="utf-8")))
    except ValueError as exc:
        return {"differ": [{"key": "<json>", "a": str(exc)[:100], "b": ""}], "ignored": []}
    differ, ignored = [], []
    for k in sorted(set(fa) | set(fb)):
        va, vb = fa.get(k, "<absent>"), fb.get(k, "<absent>")
        if va == vb:
            continue
        if any(fnmatch.fnmatch(k, pat) for pat in ignore):
            ignored.append(k)
        else:
            differ.append({"key": k, "a": str(va)[:120], "b": str(vb)[:120]})
    return {"differ": differ, "ignored": ignored}


# ----------------------------------------------------------------------------- legacy / fidelity

def compare_dirs(a: Path, b: Path, mode: str, ignore: list[str], exclude: list[str],
                 only_common: bool = False) -> dict:
    fa, fb = list_files(a, exclude), list_files(b, exclude)
    files = []
    for rel in sorted(set(fa) | set(fb)):
        rec = {"file": rel}
        if rel not in fb or rel not in fa:
            rec["status"] = "ONLY_A" if rel not in fb else "ONLY_B"
            files.append(rec)
            continue
        pa, pb = fa[rel], fb[rel]
        name = rel.split("/")[-1]
        if name == "manifest.json":
            d = manifest_diff(pa, pb, ignore)
            rec["status"] = "DIFF" if d["differ"] else "SAME"
            rec["manifest"] = d
        elif same_content(pa, pb):
            rec["status"] = "SAME"
        else:
            rec["status"] = "DIFF"
            if name.endswith(".csv") or name.endswith(".csv.gz"):
                rec["csv"] = csv_diff(pa, pb, rel[:-3] if rel.endswith(".gz") else rel)
                if mode == "fidelity" and rel == "pm_eth.csv":
                    d = rec["csv"]
                    if ("header" not in d and not d.get("too_large") and d.get("only_a") == 0 and d.get("only_b") == 0
                            and set(d.get("cols", {})) <= set(ETH_COUNTERS)):
                        rec["status"] = "ALLOWED"
            else:
                rec.update(first_diff_line(pa, pb))
        files.append(rec)
    okst = ("SAME", "ALLOWED") + (("ONLY_A", "ONLY_B") if only_common else ())
    ok = all(r["status"] in okst for r in files) and any(r["status"] in ("SAME", "ALLOWED") for r in files)
    return {"gate": mode, "a": str(a), "b": str(b), "result": "PASS" if ok else "FAIL",
            "ignored_manifest_keys": ignore, "files": files}


def print_compare(rep: dict, names: tuple[str, str]) -> None:
    na, nb = names
    print(f"# gate {rep['gate']}: {na}={rep['a']}  {nb}={rep['b']}")
    for r in rep["files"]:
        det = ""
        if r["status"] in ("ONLY_A", "ONLY_B"):
            det = f"only in {na if r['status'] == 'ONLY_A' else nb}"
        elif "manifest" in r:
            m = r["manifest"]
            if m["differ"]:
                det = "keys differ: " + ", ".join(f"{d['key']} ({d['a']} | {d['b']})" for d in m["differ"][:12])
                det += f" ... (+{len(m['differ']) - 12})" if len(m["differ"]) > 12 else ""
            if m["ignored"]:
                det += ("; " if det else "") + "ignored keys differ: " + ", ".join(m["ignored"])
        elif "csv" in r:
            d = r["csv"]
            if "header" in d:
                det = f"columns differ: only {na} {d['header']['only_a']}, only {nb} {d['header']['only_b']}"
                if d["header"]["same_set_other_order"]:
                    det += " (same set, other order)"
            elif d.get("too_large"):
                det = f"too large to parse; first difference at line {d.get('first_diff_line')}"
            else:
                det = f"rows {d['rows'][0]} vs {d['rows'][1]} (key {'+'.join(d['key'])}: only {na} {d['only_a']}, " \
                      f"only {nb} {d['only_b']}, matched {d['matched']})"
                if d["cols"]:
                    det += "; columns differing on matched rows: " + ", ".join(
                        f"{c}={n}" for c, n in sorted(d["cols"].items(), key=lambda x: -x[1]))
                if d.get("order_only"):
                    det += "; same rows, other order"
        elif "first_diff_line" in r:
            det = f"first difference at line {r['first_diff_line']}"
        print(f"{r['status']:<8} {r['file']}" + (f"  {det}" if det else ""))
    n = Counter(r["status"] for r in rep["files"])
    print(f"# RESULT {rep['result']}: " + ", ".join(f"{v} {k.lower()}" for k, v in sorted(n.items())))


# ----------------------------------------------------------------------------- regression

def find_file(d: Path, name: str) -> Path | None:
    for c in (d / name, d / (name + ".gz"), d / "bundle" / name, d / "bundle" / (name + ".gz")):
        if c.is_file():
            return c
    return None


def read_dicts(p: Path | None) -> list[dict]:
    if p is None:
        return []
    with open_text(p) as f:
        return list(csv.DictReader(f))


def load_bundle(d: Path) -> dict:
    if not d.is_dir():
        raise InputError(f"not a directory: {d}")
    ev = find_file(d, "events.csv")
    tr = find_file(d, "truth.json")
    if ev is None or tr is None:
        raise InputError(f"{d}: needs events.csv(.gz) and truth.json (a bundle or a run_case.py case folder)")
    with open_text(tr) as f:
        truth = json.load(f)
    man = {}
    mp = find_file(d, "manifest.json")
    if mp is not None:
        with open_text(mp) as f:
            man = json.load(f)
    return {"dir": str(d), "events": read_dicts(ev), "truth": truth, "manifest": man,
            "links": read_dicts(find_file(d, "links.csv")), "nodes": read_dicts(find_file(d, "nodes.csv")),
            "orig": read_orig(find_file(d, "alarms_orig.csv"))}


def read_orig(p: Path | None) -> list[dict] | None:
    """[TW] original-code rows of orig_alarms.py (alarms_orig.csv: time,node,peer,code,ctx) as events-like dicts
    {alarm_key: code, ne_id: node, link_id: '', raised: epoch, peer}; None when the orig layer was not run."""
    if p is None:
        return None
    from datetime import datetime, timezone
    out = []
    for r in read_dicts(p):
        try:
            t = int(datetime.strptime(r["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        except (KeyError, ValueError):
            continue
        out.append({"alarm_key": r.get("code", ""), "ne_id": str(r.get("node", "")), "link_id": "",
                    "raised": str(t), "peer": str(r.get("peer", ""))})
    return out


def ev_key(r: dict) -> tuple:
    return r["alarm_key"], r["ne_id"], r["link_id"], r["raised"]


def split_rows(case_ev: list[dict], twin_ev: list[dict]) -> tuple[list[dict], list[dict]]:
    """(rows in the case and not in the twin, rows in the twin and not in the case), as multisets."""
    tw = Counter(ev_key(r) for r in twin_ev)
    added = []
    for r in case_ev:
        k = ev_key(r)
        if tw[k] > 0:
            tw[k] -= 1
        else:
            added.append(r)
    cs = Counter(ev_key(r) for r in case_ev)
    removed = []
    for r in twin_ev:
        k = ev_key(r)
        if cs[k] > 0:
            cs[k] -= 1
        else:
            removed.append(r)
    return added, removed


def pair(link_id: str) -> frozenset | None:
    m = re.match(r"^(\d+)-(\d+)", str(link_id or ""))
    return frozenset(m.groups()) if m else None


class FaultCtx:
    """What the expectation rules need to know about one fault of truth.json."""

    def __init__(self, e: dict, B: dict):
        self.id = e.get("id", "")
        self.target = str(e.get("target", ""))
        self.params = e.get("params") or {}
        start = (B["manifest"] or {}).get("start_epoch", 0)
        self.t0 = int(e["t0_epoch"]) if "t0_epoch" in e else int(start + float(e.get("t0", 0)))
        if "t1_epoch" in e:
            self.t1 = int(e["t1_epoch"])
        elif e.get("t1") is not None:
            self.t1 = int(start + float(e["t1"]))
        else:
            self.t1 = None
        m = re.match(r"^(\d+)-(\d+)(?:#\d+)?$", self.target)
        self.a, self.b = (m.group(1), m.group(2)) if m else (None, None)
        self.node = self.target if re.match(r"^\d+$", self.target) else None
        links = list(e.get("affected_link_ids") or []) + list(e.get("root_link_ids") or [])
        self.fp_links = {p for p in (pair(x) for x in links) if p}
        self.fp_nes = {str(x) for x in list(e.get("affected_ne_ids") or []) + list(e.get("root_ne_ids") or [])}
        for p in self.fp_links:
            self.fp_nes |= set(p)
        if self.node:
            self.fp_nes.add(self.node)
        if self.a:
            self.fp_nes |= {self.a, self.b}
            self.fp_links.add(frozenset((self.a, self.b)))
        self.link_row = None
        if self.a:
            for r in B["links"]:
                if pair(r.get("link_id")) == frozenset((self.a, self.b)):
                    self.link_row = r
                    break
        # management tree of nodes.csv; a management core (always reachable) is an NE with no father_id.
        # The role column is not used: role=core marks a whole ring in some sets (mw-unified.cc, cores)
        self.father = {r["id"]: (r.get("father_id") or None) for r in B["nodes"]}
        self.notes = []
        # Phase 1 6.2: DCN gateways with an out-of-band father (topology dcn_oob_father, honoured by the non-legacy
        # simulator) are managed over the DCN, not over the radio hop to their father
        self.oob = set()
        man = B["manifest"] or {}
        tf = (man.get("topology") or {}).get("file")
        if man.get("realism") and tf and os.path.isfile(tf):
            try:
                topo = json.load(open(tf, encoding="utf-8"))
                self.oob = {str(d["id"]) for d in topo.get("devices", []) if d.get("dcn_oob_father")}
            except (OSError, ValueError, KeyError):
                self.notes.append("topology file not readable: DCN out-of-band fathers unknown")
        self.root_links = [x for x in (e.get("root_link_ids") or [])]
        self.affected_links = [x for x in (e.get("affected_link_ids") or [])]
        self.peak_att = e.get("peak_att_db") or {}
        self.B = B
        # [TW] realism v2: steps of the build (condition step:<id>) and the ATPC range (3.2)
        rz = man.get("realism") or {}
        # [INT] the steps that are ON: realism.steps (the merged simulator lists only those) minus realism.skipped
        self.steps = {str(x) for x in (rz.get("steps") or [])} - {str(x) for x in (rz.get("skipped") or [])}
        self.atpc_rng = None
        if "3.2" in self.steps:
            self.atpc_rng = 15.0
            cf = (man.get("calib") or {}).get("file")
            try:
                cal = json.load(open(cf, encoding="utf-8")) if cf and os.path.isfile(cf) else {}
                v = cal.get("model.atpc.range_db")
                if v is None:
                    v = ((cal.get("model") or {}).get("atpc") or {}).get("range_db")
                if v is not None:
                    self.atpc_rng = float(v)
            except (OSError, ValueError, TypeError, AttributeError):
                self.notes.append("calib file not readable: ATPC range taken as 15 dB")

    # ---- 0.1: RFU RX level out of range only where the link end's threshold allows
    def oor_ends(self, mode: str, margin: float) -> list[dict]:
        B = self.B
        rows = {pair(r.get("link_id")): r for r in B["links"]}
        chronic = defaultdict(float)
        for t in B["truth"]:
            if t.get("id") == "BG" and t.get("kind") == "chronic_attenuation":
                chronic[pair(t.get("target"))] += float((t.get("params") or {}).get("extra_db", 0) or 0)
        model = str(flatten(B["manifest"] or {}).get("traffic.model") or "")
        hops: list[tuple[frozenset, float | None, str]] = []   # (pair, depth or None, how)
        carrier = None   # 1+1 backup: only the standby carrier (2) is degraded; carrier 1 fails at the switch
        if mode == "target":
            if self.a:
                dk = "depth_db" if "depth_db" in self.params else "extra_db"
                hops.append((frozenset((self.a, self.b)), float(self.params.get(dk, 0) or 0), dk))
        elif mode == "backup":
            tl = frozenset((self.a, self.b)) if self.a else None
            bk = [pair(x) for x in self.root_links if pair(x) and pair(x) != tl]
            if not bk and tl is not None:
                bk = [tl]   # 1+1: the standby carrier of the target hop is the backup
                carrier = "2"
                self.notes.append("oor backup: 1+1 target, standby carrier 2 of the target hop used")
            for p in bk:
                hops.append((p, float(self.params.get("backup_extra_db", 20) or 0), "backup_extra_db"))
        elif mode == "rain":
            peak = {pair(k): float(v) for k, v in self.peak_att.items() if pair(k)}
            for x in self.affected_links:
                p = pair(x)
                if p is None:
                    continue
                if p in peak:
                    hops.append((p, peak[p], "peak_att_db"))
                else:
                    hops.append((p, None, "no peak_att_db"))
        else:
            raise InputError(f"unknown oor mode '{mode}'")
        out = []
        for p, depth, how in hops:
            r = rows.get(p)
            if r is None:
                self.notes.append(f"oor: links.csv row of {sorted(p)} not found")
                continue
            try:
                des = float(r.get("designed_rsl_dbm"))
            except (TypeError, ValueError):
                continue
            for side, ne in (("a", str(r.get("a"))), ("z", str(r.get("b")))):
                col = r.get(f"rsl_oor_dbm_{side}")
                if col not in (None, ""):
                    thr, src = float(col), "links.csv"
                elif col == "" :
                    continue   # wired hop
                elif model.startswith("p1"):
                    thr, src = -85.0, "fixed model -85"
                else:
                    thr, src = des - 10.0, "legacy designed-10"
                end = {"link": "-".join(sorted(p, key=lambda s: int(s) if s.isdigit() else s)), "pair": p,
                       "ne": ne, "thr": thr, "thr_src": src, "how": how}
                if carrier:
                    end["carrier"] = carrier
                if depth is None:
                    end["rsl"] = None
                    end["state"] = "uncertain"
                else:
                    rsl = des - chronic.get(p, 0.0) - depth
                    lo = hi = rsl
                    if self.atpc_rng is not None and any(x.strip().lower() in ("1", "true", "enabled")
                                                         for x in re.split(r"[|;/]", str(r.get("atpc") or ""))):
                        # [TW] 3.2: an ATPC carrier holds its RSL at the set-point designed - r and
                        # compensates up to r (r = usable range, 0..range, not in links.csv): RSL = designed -
                        # max(r, D); an R-6 backup also gets r on top of its attenuation: designed - D - r
                        r_max = self.atpc_rng
                        lo = rsl - r_max if mode == "backup" else des - chronic.get(p, 0.0) - max(r_max, depth)
                        end["atpc_range_db"] = r_max
                    end["rsl"] = round(rsl, 1) if lo == hi else [round(lo, 1), round(hi, 1)]
                    end["state"] = ("reachable" if hi < thr - margin else
                                    "pm_only" if lo > thr + margin else "uncertain")
                out.append(end)
        return out

    def mgmt_below(self) -> set:
        """NEs whose management path crosses the target hop: the child's subtree when the hop is a
        management-tree edge (StepReach: fwd = fwd(father) and routeUp(tree link)), else empty."""
        if not self.a or not self.father:
            return set()
        if self.father.get(self.b) == self.a:
            child = self.b
        elif self.father.get(self.a) == self.b:
            child = self.a
        else:
            return set()
        if child in self.oob:
            return set()          # Phase 1 6.2: the gateway's management does not use this hop
        kids = defaultdict(list)
        for n, f in self.father.items():
            if f:
                kids[f].append(n)
        out, st = set(), [child]
        while st:
            x = st.pop()
            if x not in out:
                out.add(x)
                st.extend(kids.get(x, []))
        return out

    def cond(self, name: str) -> bool:
        if name.startswith("not:"):
            return not self.cond(name[4:])
        if name == "multi_carrier":
            if self.link_row is None:
                self.notes.append("links.csv row of the target not found: multi_carrier taken as false")
                return False
            return int(float(self.link_row.get("n_carriers") or 1)) >= 2
        if name == "prot_1p1":
            return self.link_row is not None and str(self.link_row.get("protection")) == "1+1"
        if name == "link_target":
            return self.a is not None
        if name == "node_target":
            return self.node is not None
        if name == "mgmt_below":
            if not self.father:
                self.notes.append("nodes.csv not found: mgmt_below taken as false")
            return bool(self.mgmt_below())
        if name.startswith("has_param:"):   # [TE] realism 6.4/6.5: optional params are only written when given
            return name[len("has_param:"):] in self.params
        if name.startswith("step:"):   # [TW] realism v2: the build lists the realism step (manifest realism.steps)
            return name[5:] in self.steps
        for pre, want in (("param:", True), ("not_param:", False)):
            if name.startswith(pre):
                k, _, v = name[len(pre):].partition("=")
                have = self.params.get(k)
                hit = have is not None and str(have).lower() == v.lower()
                return hit if want else not hit
        raise InputError(f"unknown condition '{name}' in the expectation file")

    def placed(self, rows: list[dict], at: str) -> list[dict]:
        if at == "any":
            return rows
        if at in ("both_ends", "far_end", "near_end"):
            ends = {"both_ends": {self.a, self.b}, "far_end": {self.b}, "near_end": {self.a}}[at]
            return [r for r in rows if r["ne_id"] in ends]
        if at == "target_ne":
            return [r for r in rows if self.node is not None and r["ne_id"] == self.node]
        if at == "backup":   # a root/affected link other than the target link (R-6's backup hop)
            tl = frozenset((self.a, self.b)) if self.a else None
            return [r for r in rows if pair(r["link_id"]) in self.fp_links and pair(r["link_id"]) != tl]
        if at == "footprint":
            return [r for r in rows if r["ne_id"] in self.fp_nes or pair(r["link_id"]) in self.fp_links]
        raise InputError(f"unknown place '{at}' in the expectation file")


def check_catalog(expect: dict, catalog: Path | None) -> list[str]:
    """Keys of the expectation file missing in alarm_catalog.json (never invent alarm names)."""
    if catalog is None or not catalog.is_file():
        return []
    types = json.loads(catalog.read_text(encoding="utf-8")).get("types", {})
    keys = set()
    for sc in expect["scenarios"].values():
        for p in sc.get("popups", []) + absent_entries(sc):
            keys |= set(p.get("any_of") or [p["key"]])
        for o in sc.get("order", []):
            keys |= set(o)
    return sorted(k for k in keys if k not in types)


def check_orig_codes(expect: dict, rules: Path | None) -> list[str]:
    """[TW] orig_popups codes missing in orig_alarm_rules.json (original-simulator codes only from there)."""
    if rules is None or not rules.is_file():
        return []
    known = {c.get("code") for c in json.loads(rules.read_text(encoding="utf-8")).get("codes", [])}
    codes = {p["code"] for sc in expect["scenarios"].values() for p in sc.get("orig_popups", [])}
    return sorted(c for c in codes if c not in known)


def absent_entries(spec: dict) -> list[dict]:
    """[TW] realism v2: 'absent' (alias 'forbidden') entries as dicts; a bare key = at both_ends."""
    out = []
    for p in list(spec.get("absent") or []) + list(spec.get("forbidden") or []):
        out.append({"key": p, "at": "both_ends"} if isinstance(p, str) else p)
    return out


def evaluate(case: dict, twin: dict, expect: dict, strict: bool) -> dict:
    added, removed = split_rows(case["events"], twin["events"])
    faults = [e for e in case["truth"] if e.get("id") != "BG"]
    grace = float(expect.get("end_grace_s", 900))
    onset = float(expect.get("onset_slice_s", 900))
    rep = {"case": case["dir"], "twin": twin["dir"], "rows_case": len(case["events"]),
           "rows_twin": len(twin["events"]), "rows_added": len(added), "rows_removed": len(removed),
           "added_by_key": dict(Counter(r["alarm_key"] for r in added)),
           "removed_by_key": dict(Counter(r["alarm_key"] for r in removed)), "faults": [], "failures": []}
    if case["manifest"] and twin["manifest"]:
        mc, mt = flatten(case["manifest"]), flatten(twin["manifest"])
        for k in ("seed", "background", "sim_hours", "start_epoch", "fidelity", "rate_scale", "binary",
                  "traffic.model", "calib.file", "topology.file"):
            if mc.get(k) != mt.get(k):
                rep["failures"].append(f"twin differs in manifest {k}: {mc.get(k)} vs {mt.get(k)} "
                                       "(not a same-seed, same-build twin)")
        if twin["manifest"].get("n_faults"):
            rep["failures"].append(f"twin has {twin['manifest'].get('n_faults')} fault(s): not a no-fault twin")
    if not faults:
        rep["note"] = "no scenario in truth.json (BASE): nothing to check"
    for e in faults:
        fx = FaultCtx(e, case)
        spec = expect["scenarios"].get(fx.id)
        fr = {"id": fx.id, "target": fx.target, "params": fx.params, "t0": fx.t0, "t1": fx.t1, "popups": [],
              "order": [], "extra": {}}
        rep["faults"].append(fr)
        if spec is None:
            rep["failures"].append(f"{fx.id}: no expectation in the expectation file")
            continue
        fr["label"], fr["name"] = spec.get("label", fx.id), spec.get("name", "")
        hi_fault = fx.t1 if fx.t1 is not None else math.inf
        first: dict[str, int] = {}
        expected_keys = set()
        if spec.get("silent"):
            mine = fx.placed(added, "any")
            fr["silent_rows"] = dict(Counter(r["alarm_key"] for r in mine))
            if mine:
                rep["failures"].append(f"{fx.id} is silent but adds {len(mine)} rows: {fr['silent_rows']}")
        for p in spec.get("popups", []):
            keys = list(p.get("any_of") or [p["key"]])
            name = "|".join(keys)
            at, win = p.get("at", "footprint"), p.get("window", "fault")
            pr = {"key": name, "at": at, "window": win}
            fr["popups"].append(pr)
            when = p.get("when", [])
            failed = [w for w in when if not fx.cond(w)]
            if failed:
                pr["status"] = "SKIP"
                pr["detail"] = "not expected here: " + ", ".join(failed)
                continue
            expected_keys |= set(keys)
            if p.get("oor"):
                margin = float(expect.get("oor_margin_db", 3.0))
                ends = fx.oor_ends(p["oor"], margin)
                hi = {"fault": hi_fault, "end": hi_fault + grace, "any": math.inf}[win]
                miss, unexp, late, info = [], [], [], []
                firsts = []
                for en in ends:
                    er = [r for r in added if r["alarm_key"] in keys and r["ne_id"] == en["ne"]
                          and pair(r["link_id"]) == en["pair"]
                          and ("carrier" not in en or str(r.get("carrier")) == en["carrier"])]
                    en["rows"] = len(er)
                    tag = f"{en['ne']}@{en['link']} rsl {en['rsl']} thr {en['thr']}"
                    if er:
                        t = min(int(r["raised"]) for r in er)
                        en["offset_s"] = t - fx.t0
                        if en["state"] != "pm_only":
                            firsts.append(t)
                            if not (fx.t0 <= t <= hi):
                                late.append(f"{tag} first {t - fx.t0:+d} s")
                    if en["state"] == "reachable" and not er:
                        miss.append(tag)
                    elif en["state"] == "pm_only" and er:
                        unexp.append(tag + f" ({len(er)} rows)")
                    elif en["state"] == "uncertain":
                        info.append(tag + (" present" if er else " absent"))
                pr["oor_ends"] = [{k: v for k, v in en.items() if k != "pair"} for en in ends]
                pr["rows"] = sum(en["rows"] for en in ends)
                pr["placed"] = pr["rows"]
                n_r = sum(en["state"] == "reachable" for en in ends)
                n_p = sum(en["state"] == "pm_only" for en in ends)
                n_u = len(ends) - n_r - n_p
                pr["detail"] = f"oor ends: {n_r} reachable, {n_p} PM-only, {n_u} uncertain"
                if info:
                    pr["detail"] += "; uncertain: " + ", ".join(info[:6])
                if firsts:
                    t = min(firsts)
                    pr["first"], pr["offset_s"] = t, t - fx.t0
                    pr["in_onset"] = t <= fx.t0 + onset
                    for k in keys:
                        kt = [int(r["raised"]) for r in added if r["alarm_key"] == k and
                              any(r["ne_id"] == en["ne"] and pair(r["link_id"]) == en["pair"]
                                  and ("carrier" not in en or str(r.get("carrier")) == en["carrier"])
                                  for en in ends if en["state"] != "pm_only")]
                        if kt:
                            first[k] = min(first.get(k, min(kt)), min(kt))
                if miss:
                    pr["status"] = "MISSING"
                    pr["detail"] += "; reachable end without a row: " + ", ".join(miss[:6])
                elif unexp:
                    pr["status"] = "UNEXPECTED"
                    pr["detail"] += "; PM-only end with a row: " + ", ".join(unexp[:6])
                elif late:
                    pr["status"] = "LATE"
                    pr["detail"] += "; outside the window: " + ", ".join(late[:6])
                elif n_r:
                    pr["status"] = "OK"
                elif n_p and not n_u:
                    pr["status"] = "PM-ONLY"
                else:
                    pr["status"] = "UNCERTAIN" if ends else "SKIP"
                if pr["status"] not in ("OK", "PM-ONLY", "UNCERTAIN", "SKIP"):
                    rep["failures"].append(f"{fx.id} {name}: {pr['status']} ({pr['detail']})")
                continue
            rows = [r for r in added if r["alarm_key"] in keys]
            pl = fx.placed(rows, at)
            pr["rows"], pr["placed"] = len(rows), len(pl)
            if at == "both_ends":
                ends = {r["ne_id"] for r in pl}
                ok = fx.a in ends and fx.b in ends
                if pl and not ok:
                    pr["detail"] = f"only at NE {sorted(ends)}, not at both {fx.a} and {fx.b}"
            else:
                ok = bool(pl)
            if ok:
                t = min(int(r["raised"]) for r in pl)
                pr["first"], pr["offset_s"] = t, t - fx.t0
                pr["in_onset"] = t <= fx.t0 + onset
                hi = {"fault": hi_fault, "end": hi_fault + grace, "any": math.inf}[win]
                lo = -math.inf if win == "any" else fx.t0
                for k in keys:
                    kt = [int(r["raised"]) for r in pl if r["alarm_key"] == k]
                    if kt:
                        first[k] = min(first.get(k, kt[0]), min(kt))
                if lo <= t <= hi:
                    pr["status"] = "OK"
                else:
                    pr["status"] = "EARLY" if t < lo else "LATE"
                    pr["detail"] = f"first raise {t - fx.t0:+d} s from t0, outside the {win} window"
            else:
                pr["status"] = "MISPLACED" if pl or rows else "MISSING"
                if rows and not pl:
                    pr["detail"] = pr.get("detail") or f"{len(rows)} rows, none at '{at}' " \
                                                       f"(NEs {sorted({r['ne_id'] for r in rows})[:8]})"
                if p.get("optional"):
                    pr["status"] = "ABSENT"
                elif p.get("pending") and not strict:
                    pr["status"] = f"PENDING({p['pending']})"
            if pr["status"] not in ("OK", "SKIP", "ABSENT") and not pr["status"].startswith("PENDING"):
                rep["failures"].append(f"{fx.id} {name}: {pr['status']}" + (f" ({pr['detail']})" if pr.get("detail") else ""))
        for k1, k2 in spec.get("order", []):
            if k1 in first and k2 in first:
                ok = first[k1] <= first[k2]
                fr["order"].append({"before": k1, "after": k2, "ok": ok,
                                    "offsets_s": [first[k1] - fx.t0, first[k2] - fx.t0]})
                if not ok:
                    rep["failures"].append(f"{fx.id} order: {k1} first raised at {first[k1] - fx.t0:+d} s, after "
                                           f"{k2} at {first[k2] - fx.t0:+d} s (NE time)")
        fr["first"] = first
        fr["extra"] = {k: n for k, n in Counter(r["alarm_key"] for r in added).items() if k not in expected_keys}
        # [TW] realism v2: keys that must not be fault-caused at a place (C1, C4), and exclusive key lists (C3)
        for p in absent_entries(spec):
            keys = list(p.get("any_of") or [p["key"]])
            at, win = p.get("at", "footprint"), p.get("window", "any")
            pr = {"key": "|".join(keys), "at": at, "window": win}
            fr.setdefault("absent", []).append(pr)
            failed = [w for w in p.get("when", []) if not fx.cond(w)]
            if failed:
                pr["status"] = "SKIP"
                pr["detail"] = "not checked here: " + ", ".join(failed)
                continue
            hi = {"fault": hi_fault, "end": hi_fault + grace, "any": math.inf}[win]
            lo = -math.inf if win == "any" else fx.t0
            pl = [r for r in fx.placed([r for r in added if r["alarm_key"] in keys], at) if lo <= int(r["raised"]) <= hi]
            pr["rows"] = len(pl)
            pr["status"] = "UNEXPECTED" if pl else "OK"
            if pl:
                pr["detail"] = "fault-caused rows that must not appear: " + \
                    ", ".join(f"{k} x{n}" for k, n in Counter(r["alarm_key"] for r in pl).items())
                rep["failures"].append(f"{fx.id} absent {pr['key']}: UNEXPECTED ({pr['detail']})")
        if spec.get("exclusive") and fr["extra"]:
            rep["failures"].append(f"{fx.id} exclusive: fault-caused keys outside the expected list {fr['extra']}")
        # [TW] original-code pop-ups (orig_popups): rows of alarms_orig.csv (orig_alarms.py) present in the case and
        # absent in the twin, at the place and inside the window; SKIP when either bundle has no alarms_orig.csv
        o_added = None
        if spec.get("orig_popups") and case.get("orig") is not None and twin.get("orig") is not None:
            o_added = split_rows(case["orig"], twin["orig"])[0]
        for p in spec.get("orig_popups", []):
            at, win = p.get("at", "footprint"), p.get("window", "fault")
            pr = {"key": "orig:" + p["code"], "at": at, "window": win}
            fr.setdefault("orig_popups", []).append(pr)
            failed = [w for w in p.get("when", []) if not fx.cond(w)]
            if failed or o_added is None:
                pr["status"] = "SKIP"
                pr["detail"] = ("not expected here: " + ", ".join(failed)) if failed else \
                    "no alarms_orig.csv in the case or the twin (orig layer not run)"
                continue
            rows = [r for r in o_added if r["alarm_key"] == p["code"]]
            pl = fx.placed(rows, at)
            pr["rows"], pr["placed"] = len(rows), len(pl)
            ok = bool(pl) and (at != "both_ends" or {fx.a, fx.b} <= {r["ne_id"] for r in pl})
            hi = {"fault": hi_fault, "end": hi_fault + grace, "any": math.inf}[win]
            if ok:
                t = min(int(r["raised"]) for r in pl)
                pr["first"], pr["offset_s"] = t, t - fx.t0
                pr["status"] = "OK" if fx.t0 <= t <= hi else "LATE"
            else:
                pr["status"] = "ABSENT" if p.get("optional") else ("MISPLACED" if rows else "MISSING")
            if pr["status"] not in ("OK", "ABSENT"):
                rep["failures"].append(f"{fx.id} orig:{p['code']}: {pr['status']}")
        if fx.notes:
            fr["notes"] = sorted(set(fx.notes))
    rep["result"] = "FAIL" if rep["failures"] else "PASS"
    return rep


def compare_ref(rep: dict, ref: dict, limit_s: float = 60.0) -> dict:
    """First raises (offset from each case's own t0) that moved by more than limit_s, and pop-ups lost/gained."""
    out = {"ref": ref["case"], "moved": [], "lost": [], "gained": []}
    for fc, fr in zip(rep["faults"], ref["faults"]):
        a, b = fc.get("first", {}), fr.get("first", {})
        for k in sorted(set(a) | set(b)):
            if k in a and k in b:
                d = (a[k] - fc["t0"]) - (b[k] - fr["t0"])
                if abs(d) > limit_s:
                    out["moved"].append({"fault": fc["id"], "key": k, "case_offset_s": a[k] - fc["t0"],
                                         "ref_offset_s": b[k] - fr["t0"], "moved_s": d})
            elif k in b:
                out["lost"].append({"fault": fc["id"], "key": k})
            else:
                out["gained"].append({"fault": fc["id"], "key": k})
    return out


def print_regression(rep: dict) -> None:
    print(f"# gate regression: CASE={rep['case']}  TWIN={rep['twin']}")
    print(f"# rows: case {rep['rows_case']}, twin {rep['rows_twin']}, fault-caused (case only) {rep['rows_added']}, "
          f"twin only {rep['rows_removed']}")
    if rep.get("note"):
        print(f"# {rep['note']}")
    for f in rep["faults"]:
        print(f"# fault {f['id']} ({f.get('label', '?')} {f.get('name', '')}) target {f['target']} params "
              f"{json.dumps(f['params'], sort_keys=True)} window {f['t0']}..{f['t1']}")
        if "silent_rows" in f:
            print(f"{'SILENT':<12} adds {sum(f['silent_rows'].values())} rows {f['silent_rows']}"
                  if f["silent_rows"] else f"{'SILENT':<12} no fault-caused rows")
        for p in f["popups"]:
            det = f"{p['key']:<22} at {p['at']:<10}"
            if "rows" in p:
                det += f" rows {p['rows']} ({p['placed']} placed)"
            if "offset_s" in p:
                det += f" first {p['offset_s']:+d} s" + (" [onset]" if p.get("in_onset") else "")
            if p.get("detail"):
                det += f"  ({p['detail']})"
            print(f"{p['status']:<12} {det}")
            for en in p.get("oor_ends", []):
                print(f"{'  oor end':<12} NE {en['ne']} on {en['link']}"
                      + (f" carrier {en['carrier']}" if "carrier" in en else "") + f": {en['state']:<10} RSL under fault "
                      f"{en['rsl']} dBm vs threshold {en['thr']} ({en['thr_src']}, depth from {en['how']}), "
                      f"rows {en['rows']}" + (f", first {en['offset_s']:+d} s" if "offset_s" in en else ""))
        for p in f.get("absent", []):   # [TW] realism v2
            print(f"{'no ' + p['status']:<12} {p['key']} at {p['at']}" +
                  (f"  ({p['detail']})" if p.get("detail") else ""))
        for p in f.get("orig_popups", []):   # [TW] original codes (alarms_orig.csv)
            det = f"{p['key']:<22} at {p['at']:<10}"
            if "rows" in p:
                det += f" rows {p['rows']} ({p['placed']} placed)"
            if "offset_s" in p:
                det += f" first {p['offset_s']:+d} s"
            print(f"{p['status']:<12} {det}" + (f"  ({p['detail']})" if p.get("detail") else ""))
        for o in f["order"]:
            print(f"{'order ' + ('OK' if o['ok'] else 'FAIL'):<12} {o['before']} <= {o['after']}  "
                  f"({o['offsets_s'][0]:+d} s, {o['offsets_s'][1]:+d} s)")
        if f.get("extra"):
            print(f"{'extra':<12} not in the expected list: {f['extra']}")
        for n in f.get("notes", []):
            print(f"{'note':<12} {n}")
    if rep.get("removed_by_key"):
        print(f"{'twin only':<12} {rep['removed_by_key']}")
    if rep.get("vs_ref"):
        v = rep["vs_ref"]
        print(f"# vs ref {v['ref']}")
        for m in v["moved"]:
            print(f"{'moved':<12} {m['fault']} {m['key']}: {m['case_offset_s']:+d} s vs {m['ref_offset_s']:+d} s "
                  f"({m['moved_s']:+d} s)")
        for m in v["lost"]:
            print(f"{'lost':<12} {m['fault']} {m['key']} (raised in the ref, not here)")
        for m in v["gained"]:
            print(f"{'gained':<12} {m['fault']} {m['key']} (raised here, not in the ref)")
    for x in rep["failures"]:
        print(f"FAIL         {x}")
    print(f"# RESULT {rep['result']}: {len(rep['failures'])} failure(s)")


# ----------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="gate", required=True)
    for g, (na, nb) in (("legacy", ("A", "B")), ("fidelity", ("LOW", "HIGH"))):
        p = sp.add_parser(g)
        p.add_argument("a", metavar=na)
        p.add_argument("b", metavar=nb)
        p.add_argument("--ignore-key", action="append", default=[],
                       help="extra manifest key (dotted, fnmatch pattern) allowed to differ")
        p.add_argument("--exclude", action="append", default=[], help="glob of relative paths to leave out")
        p.add_argument("--only-common", action="store_true",
                       help="files present on one side only do not fail (case folders)")
        p.add_argument("--json")
    p = sp.add_parser("regression")
    p.add_argument("case", metavar="CASE")
    p.add_argument("twin", metavar="TWIN")
    p.add_argument("--expect", default=str(DEFAULT_EXPECT))
    p.add_argument("--catalog", default=str(DEFAULT_CATALOG), help="alarm_catalog.json (keys must exist there)")
    p.add_argument("--ref", nargs=2, metavar=("REF", "REF_TWIN"),
                   help="reference case and its twin: list first raises moved by more than 60 s")
    p.add_argument("--strict", action="store_true", help="pending pop-ups (D1) fail too")
    p.add_argument("--json")
    args = ap.parse_args()
    try:
        if args.gate in ("legacy", "fidelity"):
            base = LEGACY_IGNORE if args.gate == "legacy" else FIDELITY_IGNORE
            rep = compare_dirs(Path(args.a), Path(args.b), args.gate, list(base) + args.ignore_key, args.exclude,
                               args.only_common)
            print_compare(rep, ("A", "B") if args.gate == "legacy" else ("LOW", "HIGH"))
        else:
            expect = json.loads(Path(args.expect).read_text(encoding="utf-8"))
            bad = check_catalog(expect, Path(args.catalog))
            if bad:
                raise InputError(f"expectation keys missing in {args.catalog}: {bad}")
            bad = check_orig_codes(expect, DEFAULT_ORIG_RULES)   # [TW]
            if bad:
                raise InputError(f"orig_popups codes missing in {DEFAULT_ORIG_RULES}: {bad}")
            rep = evaluate(load_bundle(Path(args.case)), load_bundle(Path(args.twin)), expect, args.strict)
            if args.ref:
                ref = evaluate(load_bundle(Path(args.ref[0])), load_bundle(Path(args.ref[1])), expect, args.strict)
                rep["vs_ref"] = compare_ref(rep, ref)
            print_regression(rep)
    except InputError as exc:
        print(f"[gates] input error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        Path(args.json).write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    return 0 if rep["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
