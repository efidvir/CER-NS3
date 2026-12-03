#!/usr/bin/env python3
"""Per-topology finishing stage: scoring and compression.

    python3 run_topo.py --work <work> --topo generator_real/real_s001_n70 [--no-gzip]

* Runs once every case of the topology has finished (launch.py queues it); no training.
* Inputs gzipped by an earlier run are restored first, so a re-run scores every case again.
* Scoring: score.py ``score_case`` per finished case -> ``score.json``, and the score fields
  (``score``, ``score_onset``, ``score_window_orig``, ``score_onset_orig``) in its ``status.json``.
* Unless ``--no-gzip``: every ``algorithm_input.json`` (window, onset, orig, orig_onset) is gzipped
  afterwards (score.py reads either).

Output: ``<work>/topos/<set>/<topo>/topo.json`` (topo, started, finished, n_cases, per-case status).
"""
from __future__ import annotations

import argparse
import gzip
import json
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent.parent
sys.path.insert(0, str(CODE))
sys.path.insert(0, str(HERE))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    ap.add_argument("--topo", required=True, help="<set>/<topo>")
    ap.add_argument("--no-gzip", action="store_true")
    args = ap.parse_args()
    work = Path(args.work)
    tdir = work / "cases" / args.topo
    out_dir = work / "topos" / args.topo
    out_dir.mkdir(parents=True, exist_ok=True)
    rec = {"topo": args.topo, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "cases": {}}

    import score as scorer  # noqa: E402

    done = []
    for st in sorted(tdir.glob("*/*/status.json")):
        s = json.loads(st.read_text())
        plain, gz = st.parent / "algorithm_input.json", st.parent / "algorithm_input.json.gz"
        for sub in ("onset", "orig", "orig_onset"):   # restore inputs gzipped by an earlier run
            on_plain, on_gz = st.parent / sub / "algorithm_input.json", st.parent / sub / "algorithm_input.json.gz"
            if s.get("state") == "done" and not on_plain.is_file() and on_gz.is_file():
                with gzip.open(on_gz, "rb") as fi, open(on_plain, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
                on_gz.unlink()
        if s.get("state") == "done" and not plain.is_file() and gz.is_file():
            # A case gzipped by an earlier run_topo is restored to the plain file so that a
            # second run_topo on the same topology still finds every finished case; it is
            # gzipped again below.
            with gzip.open(gz, "rb") as fi, open(plain, "wb") as fo:
                shutil.copyfileobj(fi, fo)
            gz.unlink()
        if s.get("state") == "done" and plain.is_file():
            done.append(st.parent)

    for cdir in done:
        cid = "/".join(cdir.relative_to(work / "cases").parts)
        stp = cdir / "status.json"
        s = json.loads(stp.read_text())
        sc = scorer.score_case(cdir)
        if sc and sc["label"]["scoreable"]:
            s["score"] = {a: {"rank": r["rank"], "universe": r["universe"], "status": r["status"]}
                          for a, r in sc["arms"].items()}
            s["score_onset"] = {a: {"rank": r["rank"], "universe": r["universe"], "status": r["status"]}
                                for a, r in (sc.get("arms_onset") or {}).items()}
            for proto in ("window_orig", "onset_orig"):
                if sc.get(f"arms_{proto}"):
                    s[f"score_{proto}"] = {a: {"rank": r["rank"], "universe": r["universe"], "status": r["status"]}
                                           for a, r in sc[f"arms_{proto}"].items()}
        rec["cases"][cid] = "scored" if sc and sc["label"]["scoreable"] else "not_scoreable"
        if not args.no_gzip:
            for src in (cdir / "algorithm_input.json", cdir / "onset" / "algorithm_input.json",
                        cdir / "orig" / "algorithm_input.json", cdir / "orig_onset" / "algorithm_input.json"):
                if not src.is_file():
                    continue
                with open(src, "rb") as fi, gzip.open(str(src) + ".gz", "wb", compresslevel=6) as fo:
                    shutil.copyfileobj(fi, fo)
                src.unlink()
            s["sizes_bytes"]["algorithm_input_gz"] = (cdir / "algorithm_input.json.gz").stat().st_size
        s["sizes_bytes"]["case_dir"] = sum(f.stat().st_size for f in cdir.rglob("*") if f.is_file())
        stp.write_text(json.dumps(s, indent=1))

    rec["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    rec["n_cases"] = len(done)
    (out_dir / "topo.json").write_text(json.dumps(rec, indent=1))
    print(f"[run_topo] {args.topo}: {len(done)} cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
