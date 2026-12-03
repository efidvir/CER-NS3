#!/usr/bin/env python3
"""One command: collect -> case maps -> per-case Word docs -> dashboard -> summary doc.

    python unified_sim/report/make_all.py --src <results dir> --out <report dir> [--update-toc]
        [--max-mb 140] [--jobs 8] [--skip-case-docs]

Example (full corpus, while or after the batch runs):
    python unified_sim/report/make_all.py --src <work folder> --out <report folder>

Outputs in --out: data/ (results.csv, results.parquet, cases_table.csv, collect_meta.json),
figures/ (maps/, summary/), case_docs/ (<set>[_volNN].docx, 00_INDEX.docx, index.csv, files.json),
dashboard.html, summary.docx.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(args: list) -> None:
    t = time.time()
    print("[make_all] >", " ".join(str(a) for a in args[1:]), flush=True)
    rc = subprocess.call([str(a) for a in args])
    print(f"[make_all]   rc={rc} ({time.time() - t:.0f} s)", flush=True)
    if rc:
        raise SystemExit(rc)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-mb", type=float, default=140.0)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--update-toc", action="store_true", help="fill Word TOCs via Microsoft Word (Windows)")
    ap.add_argument("--skip-case-docs", action="store_true")
    a = ap.parse_args()
    py = sys.executable
    out = Path(a.out)
    data, figs = out / "data", out / "figures"
    run([py, HERE / "collect.py", "--src", a.src, "--out", data])
    run([py, HERE / "figures.py", "--data", data, "--out", figs, "--jobs", a.jobs])
    run([py, HERE / "make_dashboard.py", "--data", data, "--out", out / "dashboard.html"])
    run([py, HERE / "make_summary_doc.py", "--data", data, "--src", a.src, "--out", out / "summary.docx",
         "--figures", figs / "summary"] + (["--update-toc"] if a.update_toc else []))
    if not a.skip_case_docs:
        run([py, HERE / "make_case_docs.py", "--data", data, "--figures", figs, "--out", out / "case_docs",
             "--src", a.src, "--max-mb", a.max_mb, "--jobs", a.jobs] + (["--update-toc"] if a.update_toc else []))
    print(f"[make_all] done -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
