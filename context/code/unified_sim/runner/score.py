#!/usr/bin/env python3
"""Scoring for the unified-simulator batch (scorer only: algorithms never see truth).

    python3 score.py --work <work> [--out scores.csv]       # (re)score every finished case, aggregate

Label (per case):
  * the injected faults are the ``truth.json`` entries whose ``id`` is not ``BG``;
  * true root NEs = ``root_ne_ids`` union both endpoints of every ``root_link_ids`` entry
    (simulator node ids);
  * node ids -> Insight NE IPs through ``ne_map.csv`` (writer sidecar) -> translator sites
    through ``COMPS[].ne_ips`` of ``algorithm_input.json``.  The label is that set of site ids.
  * A case with no root (``BASE``, ``N-6``) is not scored.  A root node that has no NE in the
    Insight inventory (before the WIRED fix: a site whose only links are leased lines, which cm_link does not
    carry) cannot be named by any algorithm; it is listed in ``label_unmapped`` and counts as a
    miss when no other root maps.

Metrics (same conventions as ``magneton_runner/metrics.py``):
  * ``rank`` = best (lowest) 1-based rank of any true root site in the algorithm's ranking;
  * a non-answer (status degenerate / crashed / timeout / missing) or a root that is not ranked
    -> rank = universe + 1, where universe = max(result universe_size, len(ranking), 1);
  * ``top1/top3/top10`` = rank <= k; ``rr`` = 1/rank if rank <= universe else 0.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import statistics
from collections import defaultdict
from pathlib import Path

ARMS = ("magneton", "magneton_insight")
KS = (1, 3, 10)
#: The environmental-field fault (P-14) lists in ``root_link_ids``
#: every radio link that sees >= depth/2 dB of the moving cell.  On the generator sets
#: (compact coordinates, 10 km cell) that is 8..85 sites per case (mean 30), so "any root
#: site in the top k" was nearly free (P-14 top-1 far above every other scenario).  The label is the cell
#: centre (``root_ne_ids``) for P-14; the wide set is kept as ``label['sites_wide']``.
FIELD_FAULT = "P-14"
#: protocol -> result directory (run_case.PROTOCOLS).  "onset" uses the known fault start, so it
#: is an upper-bound protocol.  "window_orig" and
#: "onset_orig" are the same contracts with the original codes added (sim-orig layer); only cases
#: run with orig_layer=1 have them, the others are skipped for those two.
PROTOCOL_RESULTS = {"window": "results", "onset": "results_onset",
                    "window_orig": "results_orig", "onset_orig": "results_orig_onset"}


def load_json(p: Path):
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    gz = p.with_name(p.name + ".gz")
    if gz.is_file():
        with gzip.open(gz, "rt", encoding="utf-8") as f:
            return json.load(f)
    return None


def label_for(case_dir: Path, comps: list[dict] | None = None) -> dict:
    """{'sites': [comp ids], 'root_nodes': [...], 'unmapped': [...], 'scoreable': bool, 'faults': [...]}"""
    truth = load_json(case_dir / "truth.json") or []
    faults = [t for t in truth if t.get("id") != "BG"]
    roots, wide = set(), set()
    for t in faults:
        roots.update(int(x) for x in t.get("root_ne_ids") or [])
        for lid in t.get("root_link_ids") or []:
            a, _, b = str(lid).partition("-")
            wide.update((int(a), int(b)))
            if t.get("id") == FIELD_FAULT:
                continue
            roots.update((int(a), int(b)))
    wide |= roots
    ips_of = defaultdict(set)
    with open(case_dir / "ne_map.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            ips_of[int(r["node_id"])].add(r["ne_ip"])
    if comps is None:
        ai = load_json(case_dir / "algorithm_input.json") or {}
        comps = ai.get("COMPS") or []
    site_of_ip = {}
    for c in comps:
        for ip in c.get("ne_ips") or []:
            site_of_ip[ip] = int(c["id"])
    sites, unmapped = set(), []
    for n in sorted(roots):
        s = {site_of_ip[ip] for ip in ips_of.get(n, ()) if ip in site_of_ip}
        if s:
            sites |= s
        else:
            unmapped.append(n)
    sites_wide = {site_of_ip[ip] for n in wide for ip in ips_of.get(n, ()) if ip in site_of_ip}
    return {"sites": sorted(sites), "sites_wide": sorted(sites_wide),
            "root_nodes": sorted(roots), "unmapped": unmapped,
            "scoreable": bool(roots), "faults": [t.get("spec") for t in faults],
            "universe": len(comps)}


def score_result(res: dict | None, label: dict) -> dict:
    universe = label.get("universe") or 1
    if res is None:
        return {"status": "missing", "rank": universe + 1, "universe": universe,
                **{f"top{k}": 0 for k in KS}, "rr": 0.0}
    ranking = [int(c["id"]) for c in res.get("ranking") or []]
    universe = max(int(res.get("universe_size") or 0), len(ranking), 1)
    miss = universe + 1
    rank = miss
    if res.get("status") == "ok" and label["sites"]:
        pos = {}
        for i, cid in enumerate(ranking):
            pos.setdefault(cid, i + 1)
        rank = min((pos.get(s, miss) for s in label["sites"]), default=miss)
    return {"status": res.get("status"), "rank": rank, "universe": universe,
            **{f"top{k}": int(rank <= k) for k in KS},
            "rr": (1.0 / rank) if rank <= universe else 0.0,
            "runtime_s": res.get("runtime_s"), "notes": (res.get("notes") or "")[:200]}


def score_case(case_dir: Path) -> dict | None:
    ai = load_json(case_dir / "algorithm_input.json")
    if ai is None:
        return None
    label = label_for(case_dir, ai.get("COMPS") or [])
    out = {"label": label, "arms": {}, "arms_onset": {}}   # "arms" = window protocol (unchanged key)
    if label["scoreable"]:
        for proto, rdir in PROTOCOL_RESULTS.items():
            key = "arms" if proto == "window" else f"arms_{proto}"
            if proto != "window" and not (case_dir / rdir).is_dir():
                continue   # case run before the onset protocol existed
            for arm in ARMS:
                out.setdefault(key, {})[arm] = score_result(load_json(case_dir / rdir / f"{arm}.json"), label)
    (case_dir / "score.json").write_text(json.dumps(out, indent=1))
    return out


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    ranks = [r["rank"] for r in rows]
    return {"n": n, "answered": sum(1 for r in rows if r["status"] == "ok"),
            **{f"top{k}": round(sum(r[f"top{k}"] for r in rows) / n, 3) for k in KS},
            "mrr": round(sum(r["rr"] for r in rows) / n, 3), "median_rank": statistics.median(ranks)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", default="scores.csv")
    ap.add_argument("--rescore", action="store_true", help="recompute score.json even if present")
    args = ap.parse_args()
    work = Path(args.work)
    flat = []
    for st in sorted((work / "cases").rglob("status.json")):
        case_dir = st.parent
        s = json.loads(st.read_text())
        if s.get("state") != "done":
            continue
        sc = None if args.rescore else load_json(case_dir / "score.json")
        if sc is None:
            sc = score_case(case_dir)
        if not sc or not sc["label"]["scoreable"]:
            continue
        cid = s["case_id"]
        set_, topo, fid, scen = cid.split("/")
        for proto in PROTOCOL_RESULTS:
            key = "arms" if proto == "window" else f"arms_{proto}"
            for arm, r in (sc.get(key) or {}).items():
                if arm not in ARMS:
                    continue   # an arm this scorer no longer reports (older score.json)
                flat.append({"case_id": cid, "set": set_, "topo": topo, "fidelity": fid, "scenario": scen,
                             "protocol": proto, "arm": arm, "n_label_sites": len(sc["label"]["sites"]),
                             "label_unmapped": len(sc["label"]["unmapped"]), **r})
    if flat:
        with open(work / args.out, "w", newline="", encoding="utf-8") as f:
            cols = ["case_id", "set", "topo", "fidelity", "scenario", "protocol", "arm", "status", "rank", "universe",
                    "top1", "top3", "top10", "rr", "n_label_sites", "label_unmapped", "runtime_s", "notes"]
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(flat)
    # keys: "<protocol>/all", "<protocol>/<set>/<fid>", "<protocol>/scenario/<scen>"; the
    # un-prefixed keys of earlier batches are the window protocol and are kept for it.
    summ = defaultdict(dict)
    for proto in PROTOCOL_RESULTS:
        pre = "" if proto == "window" else f"{proto}/"
        for arm in ARMS:
            rows = [r for r in flat if r["arm"] == arm and r["protocol"] == proto]
            if not rows:
                continue
            for p2 in ({pre, f"{proto}/"} if proto == "window" else {pre}):
                summ[f"{p2}all"][arm] = summarize(rows)
                for key in sorted({(r["set"], r["fidelity"]) for r in rows}):
                    summ[f"{p2}{key[0]}/{key[1]}"][arm] = summarize(
                        [r for r in rows if (r["set"], r["fidelity"]) == key])
                for scen in sorted({r["scenario"] for r in rows}):
                    summ[f"{p2}scenario/{scen}"][arm] = summarize([r for r in rows if r["scenario"] == scen])
    (work / "scores_summary.json").write_text(json.dumps(summ, indent=1))
    print(json.dumps({k: v for k, v in summ.items() if k in ("window/all", "onset/all")}, indent=1))
    print(f"[score] {len(flat)} rows -> {work / args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
