#!/usr/bin/env python3
"""Aggregate a unified-simulator batch into one results table.

    python unified_sim/report/collect.py --src <results dir> --out <report dir>

``--src`` is a work folder of the runner or a copy of it (cases.csv or
*_cases.csv, cases/<set>/<topo>/<fid>/<scen>/{status,score,truth,manifest}.json, ne_map.csv,
nodes.csv, results/*.json, topos/..., progress.jsonl); it works while the batch runs.

Outputs in ``--out``:
  results.csv / results.parquet   one row per (case, arm); every case of cases.csv appears,
                                  including unfinished and unscored ones (column ``scored``)
  cases_table.csv                 one row per case (metadata, stage seconds, sizes, window counts)
  collect_meta.json               source, counts, checks (score.json vs recomputed rank)

Scoring is NOT re-defined here: the rank is recomputed with ``runner/score.py:score_result``
from the case's ``score.json`` label and the arm's result file, and compared with the rank
stored in ``score.json`` (mismatches are counted in collect_meta.json).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

sys.dont_write_bytecode = True  # never write __pycache__ into runner/
sys.path.insert(0, str(C.UNIFIED / "runner"))
import score as rscore  # noqa: E402  (runner/score.py, stdlib only)

STAGES = ("sim", "writer", "translator", "archive", "magneton", "magneton_insight")


def case_order_key(r: dict):
    return (C.SETS.index(r["set"]) if r["set"] in C.SETS else 9, r["topo"],
            0 if r["fidelity"] == "low" else 1, C.scen_sort_key(C.scen_id(r["scenario"])))


def node_maps(case_dir: Path):
    """name.lower() -> (node_id, display), id -> (name, display)."""
    by_name, by_id = {}, {}
    p = case_dir / "nodes.csv"
    if p.is_file():
        for r in C.read_csv(p):
            nid = int(r["id"])
            disp = C.display_name(nid, r.get("name"))
            by_name[(r.get("name") or "").lower()] = (nid, disp)
            by_id[nid] = (r.get("name"), disp)
    return by_name, by_id


def last_progress(src: Path) -> dict:
    out = {}
    p = src / "progress.jsonl"
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
            except Exception:
                continue
            if "case_id" in d:
                out[d["case_id"]] = d
    return out


def collect(src: Path, out: Path) -> dict:
    cases_csv = C.find_cases_csv(src)
    if cases_csv is None:
        raise SystemExit(f"[collect] no cases.csv / *cases.csv in {src}")
    cases = C.read_csv(cases_csv)
    cases.sort(key=case_order_key)
    prog = last_progress(src)
    # BASE alarm counts per (set, topo, fidelity): a P-15 case that raised no alarm (same count
    # as its BASE, which shares the background through common random numbers) goes to the
    # 'silent (KPI-only)' group.
    base_sym = {}
    for cm in cases:
        if cm["scenario"] == "BASE":
            st_b = C.load_json(src / "cases" / cm["case_id"] / "status.json") or {}
            base_sym[tuple(cm["case_id"].split("/")[:3])] = (
                (st_b.get("window_onset") or {}).get("symptoms"), (st_b.get("window") or {}).get("symptoms"))
    protos_batch = ["window"] + [p for p in C.PROTOCOLS if p != "window" and (src / "cases").exists()
                                 and next((src / "cases").glob(f"*/*/*/*/results_{p}"), None) is not None]
    rows, crow = [], []
    checks = defaultdict(int)  # counters (+ one list of examples)
    for seq, cm in enumerate(cases, 1):
        cid = cm["case_id"]
        set_, topo, fid, scen = cid.split("/")
        sid = C.scen_id(scen)
        name, group, _ = C.SCEN.get(sid, (sid, "?", ""))
        cdir = src / "cases" / set_ / topo / fid / scen
        st = C.load_json(cdir / "status.json") or {}
        state = st.get("state", "not_started" if not cdir.exists() else "unknown")
        n_sites = int(cm.get("n_sites") or 0)
        sc = C.load_json(cdir / "score.json") if state == "done" else None
        truth = C.load_json(cdir / "truth.json") or []
        faults = [t for t in truth if t.get("id") != "BG"]
        n_bg = sum(1 for t in truth if t.get("id") == "BG")
        by_name, by_id = node_maps(cdir)
        root_nodes = sorted({int(x) for t in faults for x in (t.get("root_ne_ids") or [])} |
                            {int(y) for t in faults for lid in (t.get("root_link_ids") or [])
                             for y in str(lid).split("-")})
        affected = sorted({int(x) for t in faults for x in (t.get("affected_ne_ids") or [])})
        cman = C.load_json(cdir / "manifest.json") if state == "done" else None
        if cman is not None and (cman.get("faults") or "") != (cm.get("faults") or ""):
            checks["faults_differ_from_cases_csv"] += 1
            checks.setdefault("faults_differ_examples", [])
            if len(checks["faults_differ_examples"]) < 10:
                checks["faults_differ_examples"].append(cid)
        win = st.get("window") or {}
        won = st.get("window_onset") or {}
        if sid in C.SILENT_IF_QUIET and state == "done":
            b_on, b_win = base_sym.get((set_, topo, fid), (None, None))
            if won.get("symptoms") is not None and b_on is not None:
                quiet = won["symptoms"] <= b_on
            else:
                quiet = b_win is not None and win.get("symptoms") is not None and win["symptoms"] <= b_win
            if quiet:
                group = C.SILENT
        stg = st.get("stages_s") or {}
        pr = prog.get(cid, {})
        base = {
            "seq": seq, "case_id": cid, "set": set_, "topo": topo, "fidelity": fid,
            "scenario": scen, "scen_id": sid, "scen_name": name, "group": group,
            "n_sites": n_sites, "n_links": int(cm.get("n_links") or 0),
            "size_bucket": C.size_bucket(n_sites), "target": cm.get("target", ""),
            "target_why": cm.get("target_why", ""), "faults": (cman or {}).get("faults", cm.get("faults", "")),
            "calib_pop": cm.get("calib_pop", ""), "seed": cm.get("seed", ""),
            "rate_scale": cm.get("rate_scale", ""), "state": state,
            "root_nodes": json.dumps(root_nodes),
            "root_names": json.dumps([by_id.get(n, (None, C.display_name(n, None)))[1] for n in root_nodes]),
            "root_links": json.dumps(sorted({str(l) for t in faults for l in (t.get("root_link_ids") or [])})),
            "n_affected_ne": len(affected), "affected_nodes": json.dumps(affected), "n_bg_episodes": n_bg,
            "win_nodes": win.get("nodes"), "win_nes": win.get("nes"),
            "win_symptoms": win.get("symptoms"), "win_pm_records": win.get("pm_records"),
            "onset_symptoms": won.get("symptoms"),
            "sim_events": (st.get("sim_rows") or {}).get("events"),
            "wall_s": pr.get("wall_s"),
            **{f"t_{k}_s": stg.get(k) for k in STAGES},
            "case_dir_bytes": (st.get("sizes_bytes") or {}).get("case_dir"),
        }
        label = (sc or {}).get("label") or {}
        scoreable = bool(label.get("scoreable"))
        if state != "done":
            scored_state = "not_finished"
        elif sid in ("BASE", "N-6"):
            scored_state = "unscored"
        elif sc is None:
            scored_state = "score_pending"
        elif not scoreable:
            scored_state = "no_root"
        else:
            scored_state = "scored"
        base["score_state"] = scored_state
        base["n_label_sites"] = len(label.get("sites") or [])
        base["label_unmapped"] = len(label.get("unmapped") or [])
        crow.append(dict(base))
        # comp id -> anonymised display, from every arm's ranking (rankings carry the site name)
        # one result per (arm, protocol); the onset protocol exists only for batches run after
        # 2026-10-25 (results_onset/), earlier batches give window rows only
        protos = protos_batch
        results = {}
        for p in protos:
            rdir = cdir / ("results" if p == "window" else f"results_{p}")
            for arm in C.ARMS:
                results[C.ser_key(arm, p)] = C.load_json(rdir / f"{arm}.json") if state == "done" else None
        comp_disp = {}
        for res_ in results.values():
            for c in (res_ or {}).get("ranking") or []:
                nid, disp = by_name.get((c.get("name") or "").lower(), (None, None))
                if disp:
                    comp_disp[int(c["id"])] = disp
        checks[f"cases_{scored_state}"] += 1
        for skey in C.order_keys(results):
            arm, proto = C.ser_split(skey)
            res = results[skey]
            r = dict(base)
            r["arm"] = arm
            r["protocol"] = proto
            r["series"] = skey
            r["status"] = (res or {}).get("status", "missing" if state == "done" else state)
            r["answered"] = int(r["status"] == "ok")
            ranking = (res or {}).get("ranking") or []
            r["n_ranked"] = len(ranking)
            r["universe"] = max(int((res or {}).get("universe_size") or 0), len(ranking), 1) if res else None
            r["runtime_s"] = (res or {}).get("runtime_s")
            r["notes"] = ((res or {}).get("notes") or "")[:300]
            lab_sites = set(int(x) for x in label.get("sites") or [])
            top = []
            for i, c in enumerate(ranking[:10]):
                nid, disp = by_name.get((c.get("name") or "").lower(), (None, f"site#{c.get('id')}"))
                top.append([i + 1, int(c["id"]), nid, disp, c.get("score"), int(int(c["id"]) in lab_sites)])
            r["top10_list"] = json.dumps(top)
            r["top1_name"] = top[0][3] if top else ""
            if scored_state == "scored":
                s = rscore.score_result(res, label)
                r.update({"rank": s["rank"], "top1": s["top1"], "top3": s["top3"], "top10": s["top10"],
                          "rr": s["rr"], "scored": 1})
                if s["universe"]:
                    r["universe"] = s["universe"]
                stored = ((sc or {}).get("arms" if proto == "window" else f"arms_{proto}") or {}).get(arm)
                if stored is not None:
                    checks["rank_checked"] += 1
                    if int(stored.get("rank")) != int(s["rank"]):
                        checks["rank_mismatch_vs_score_json"] += 1
                pos = {}
                for i, c in enumerate(ranking):
                    pos.setdefault(int(c["id"]), i + 1)
                per_root = {}
                for site in sorted(lab_sites):
                    disp = comp_disp.get(site, f"site#{site}")
                    per_root[disp] = pos.get(site) if r["status"] == "ok" else None
                r["rank_per_root"] = json.dumps(per_root)
            else:
                r.update({"rank": None, "top1": None, "top3": None, "top10": None, "rr": None,
                          "scored": 0, "rank_per_root": "{}"})
            rows.append(r)
    out.mkdir(parents=True, exist_ok=True)
    cols = list(rows[0].keys()) if rows else []
    with open(out / "results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    with open(out / "cases_table.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(crow[0].keys()))
        w.writeheader()
        w.writerows(crow)
    try:
        import pandas as pd
        df = pd.DataFrame(rows)
        df.to_parquet(out / "results.parquet", index=False)
    except Exception as e:  # parquet is optional
        checks["parquet_error"] = str(e)[:200]
    meta = {"src": str(src), "cases_csv": cases_csv.name,
            "manifest": (C.find_manifest(src).name if C.find_manifest(src) else None),
            "collected": time.strftime("%Y-%m-%d %H:%M:%S"),
            "n_cases": len(crow), "n_rows": len(rows), "protocols": protos_batch,
            "progress_final": (C.load_json(src / "progress.json") or {}).get("final"),
            "checks": dict(checks)}
    (out / "collect_meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True, help="results dir (work folder of the runner)")
    ap.add_argument("--out", required=True, help="report output dir")
    a = ap.parse_args()
    src, out = Path(a.src), Path(a.out)
    meta = collect(src, out)
    print(json.dumps(meta, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
