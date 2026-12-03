#!/usr/bin/env python3
"""Aggregate an experiment into one dataset: tables, algorithm inputs, labels, PM, live traces and Insight files.

    python3 build_dataset.py --work <experiment>

1. unified_sim/report/collect.py -> <work>/dataset/ (results.csv, results.parquet, cases_table.csv)
2. <work>/dataset/index.csv: one row per finished case with its true root sites and file names
3. <work>/exports/<experiment>_dataset.tar.gz: dataset/, the files index.csv names, and the tables of every Magneton run
Nothing is generated here: every row and file comes from the simulated cases.  Cases of the first dashboard have no PM files
and no live trace; index.csv names what each case has.  The files of every second (1s_*.csv.gz, option emit1s) stay in the
experiment, because they take about 11 MB for each simulated hour; LEFT_OUT.txt in the dataset names them.
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

CODE = Path(os.environ.get("MWU_CODE", "/opt/mwu/code"))
sys.path.insert(0, str(CODE / "unified_sim/runner"))
import score as S  # noqa: E402

FILES = ("algorithm_input.json.gz", "algorithm_input.json", "onset/algorithm_input.json.gz",
         "onset/algorithm_input.json", "insight.tgz", "truth.json", "score.json", "manifest.json",
         "provenance.json", "nodes.csv", "links.csv", "ne_map.csv", "events.csv.gz", "alarms_orig.csv",
         "orig/algorithm_input.json.gz", "orig_onset/algorithm_input.json.gz",
         # saved by sim_wrap.py
         "pm_radio.csv.gz", "pm_eth.csv.gz", "vpn_paths.csv.gz", "vpns.csv.gz", "live.jsonl.gz", "sim_build.json")
#: per Magneton run of the dashboard; the ranking files of every case stay in the experiment
RUN_TABLES = ("scores.csv", "summary.json")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    work = Path(ap.parse_args().work)
    with open(work / "cases.csv", newline="", encoding="utf-8") as f:
        cases = {r["case_id"]: r for r in csv.DictReader(f)}
    rows, members, seconds = [], [], []
    for cid, c in cases.items():
        d = work / "cases" / cid
        try:
            if json.loads((d / "status.json").read_text())["state"] != "done":
                continue
        except (OSError, ValueError, KeyError):
            continue
        lab = S.label_for(d)
        have = [f for f in FILES if (d / f).is_file()]
        have += [p.relative_to(d).as_posix() for sub in ("results", "results_onset", "results_orig", "results_orig_onset")
                 for p in sorted((d / sub).glob("magneton*.json"))]
        members += [(d / f, f"cases/{cid}/{f}") for f in have]
        seconds += sorted(d.glob("1s_*.csv.gz"))
        rows.append({"case_id": cid, "scenario": c["scenario"], "target": c["target"], "faults": c["faults"],
                     "fidelity": c["fidelity"], "seed": c["seed"], "calib_pop": c["calib_pop"],
                     "n_sites": c["n_sites"], "scoreable": int(lab["scoreable"]),
                     "true_root_sites": " ".join(map(str, lab["sites"])), "files": " ".join(have)})
    if not rows:
        print("no finished case yet")
        return 1
    out = work / "dataset"
    out.mkdir(exist_ok=True)
    rc = subprocess.call([sys.executable, str(CODE / "unified_sim/report/collect.py"), "--src", str(work),
                          "--out", str(out)])
    if rc:
        return rc
    with open(out / "index.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (out / "LEFT_OUT.txt").unlink(missing_ok=True)
    if seconds:
        mb = sum(p.stat().st_size for p in seconds) / 1e6
        text = (f"{len(seconds)} files with values of every second ({mb:.0f} MB) stay in the experiment; "
                "the download of all folders has them")
        names = [p.relative_to(work).as_posix() for p in seconds]
        (out / "LEFT_OUT.txt").write_text("\n".join([text + ":", *names, ""]), encoding="utf-8")
        print(text)
    (work / "exports").mkdir(exist_ok=True)
    dst = work / "exports" / f"{work.name}_dataset.tar.gz"
    tmp = work / "exports" / f".{work.name}.part"
    with tarfile.open(tmp, "w:gz", compresslevel=4) as tf:
        tf.add(out, arcname=f"{work.name}/dataset")
        for n in ("cases.csv", "cases_manifest.json", "experiment.json", "scores.csv", "scores_summary.json"):
            if (work / n).is_file():
                tf.add(work / n, arcname=f"{work.name}/{n}")
        for p in sorted(p for t in RUN_TABLES for p in (work / "magneton_runs").glob(f"*/{t}")):
            tf.add(p, arcname=f"{work.name}/{p.relative_to(work).as_posix()}")
        for src, arc in members:
            tf.add(src, arcname=f"{work.name}/{arc}")
    tmp.replace(dst)
    print(f"{len(rows)} cases -> {dst} ({dst.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
