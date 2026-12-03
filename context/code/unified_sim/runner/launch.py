#!/usr/bin/env python3
"""Parallel, resumable batch driver.

    python3 launch.py --work <work> [--cases cases.csv] [--jobs 24]
        [--only REGEX] [--skip-failed] [--detach] [--dry-run]

* one worker thread per job slot (``--jobs``, default 24);
  each case is ``nice -n 10 timeout <t> python3 run_case.py`` in its own process
  (single-threaded BLAS);
* resumable: a case whose ``cases/<id>/status.json`` says ``done`` is skipped; anything else
  (failed, killed while running, never started) is (re)run, unless ``--skip-failed``;
* per-case timeout from size and fidelity (``timeout_for``);
* when every case of a topology has finished, ``run_topo.py`` (scoring and gzip of the
  inputs) is queued for it; a topology whose ``topos/<set>/<topo>/topo.json`` exists is
  not redone;
* ``progress.json`` (every 30 s and at the end): counts, running cases with elapsed time,
  per-stage seconds (sum / mean / max), throughput, ETA; ``progress.jsonl`` gets one line per
  finished job;
* at the end ``score.py`` writes ``scores.csv`` and ``scores_summary.json``.

``--detach`` re-executes itself under ``nohup setsid`` (log: ``<work>/launch.log``,
pid: ``<work>/launch.pid``) so the SSH session can close.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable or "python3"


#: Simulator wall seconds per simulated hour vs number of sites, measured on a machine with
#: 32 processors (light load), piecewise linear; launch multiplies by LOAD_FACTOR (measured 1.8x
#: inside a 24-job batch).  generator_orig (long chains, deep trees) is ~2.5x slower than the
#: real-like sets at the same size.
SIM_S_PER_H_LOW = {
    "generator_orig": [(100, 1.17), (295, 6.0), (507, 17.6), (781, 26.3), (871, 26.1), (1400, 45.0)],
    "default": [(25, 0.18), (68, 0.55), (129, 1.24), (284, 2.4), (646, 6.5), (987, 10.5), (1400, 16.0)],
}
SIM_S_PER_H_HIGH = [(68, 11.0), (70, 16.5), (129, 45.7), (284, 140.0), (987, 1595.0), (1400, 3200.0)]
LOAD_FACTOR = 1.8


def _interp(tab, n):
    if n <= tab[0][0]:
        return tab[0][1] * n / tab[0][0]
    for (x0, y0), (x1, y1) in zip(tab, tab[1:]):
        if n <= x1:
            return y0 + (y1 - y0) * (n - x0) / (x1 - x0)
    (x0, y0), (x1, y1) = tab[-2], tab[-1]
    return y1 + (y1 - y0) * (n - x1) / (x1 - x0)


def est_seconds(c: dict) -> float:
    """Cost model (seconds, one job, inside a loaded batch) fitted to the timing batch.

    Used to order the queue (most expensive first) and to set timeouts.  A cases.csv column ``est_s`` (proof
    runs: measured wall of the same topology and fidelity x a build factor) overrides the model."""
    if c.get("est_s"):
        try:
            return float(c["est_s"])
        except ValueError:
            pass
    n = float(c["n_sites"])
    h = float(c["sim_hours"])
    if c["fidelity"] == "high":
        rs = float(c.get("rate_scale") or 1000.0)
        sim = _interp(SIM_S_PER_H_HIGH, n) * h * (1000.0 / rs)
    else:
        sim = _interp(SIM_S_PER_H_LOW.get(c["set"], SIM_S_PER_H_LOW["default"]), n) * h
    post = 8.0 + 0.22 * n          # writer + translator + archive + magneton (x2) x 2 protocols
    if str(c.get("orig_layer") or "0") == "1":   # export, orig_alarms.py, a 2nd translation, 2 more protocols
        sim *= 1.1
        post *= 2.2
    return LOAD_FACTOR * sim + post


def timeout_for(c: dict) -> int:
    # MWU_TIMEOUT_MIN raises the floor for re-runs.
    # MWU_TIMEOUT_FACTOR (default 3) scales the estimate, e.g. on a server loaded beyond the timing batch.
    factor = float(os.environ.get("MWU_TIMEOUT_FACTOR", "3.0"))
    return int(max(float(os.environ.get("MWU_TIMEOUT_MIN", "1800")), factor * est_seconds(c)))


class Driver:
    def __init__(self, args):
        self.args = args
        self.work = Path(args.work)
        with open(self.work / args.cases, newline="", encoding="utf-8") as f:
            self.cases = list(csv.DictReader(f))
        if args.only:
            rx = re.compile(args.only)
            self.cases = [c for c in self.cases if rx.search(c["case_id"])]
        self.by_topo = defaultdict(list)
        for c in self.cases:
            self.by_topo[f"{c['set']}/{c['topo']}"].append(c["case_id"])
        self.lock = threading.Lock()
        self.running: dict[str, float] = {}
        self.finished: dict[str, str] = {}
        self.topo_pending = defaultdict(int)
        self.stage = defaultdict(list)
        self.t_start = time.time()
        self.n_jobs_done = 0
        self.topo_jobs = {"queued": 0, "done": 0, "failed": 0}
        self.pool = ThreadPoolExecutor(max_workers=args.jobs)
        self.futures = []
        self.est_left = 0.0
        self.est_done = 0.0

    def status(self, case_id: str) -> dict:
        p = self.work / "cases" / case_id / "status.json"
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}

    # ------------------------------------------------------------------ jobs
    def run_case(self, c: dict) -> None:
        cid = c["case_id"]
        with self.lock:
            self.running[cid] = time.time()
        t = timeout_for(c)
        cmd = ["nice", "-n", str(self.args.nice), "timeout", "--kill-after=60", str(t), PY,
               str(HERE / "run_case.py"), "--work", str(self.work), "--cases", self.args.cases,
               "--case-id", cid, "--force"]
        env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                   TMPDIR=str(self.work / "tmp"))
        t0 = time.time()
        log = self.work / "logs" / (cid.replace("/", "__") + ".log")
        with open(log, "w") as f:
            rc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env).returncode
        wall = time.time() - t0
        st = self.status(cid)
        # 124: ended on TERM; -9: needed the KILL (timeout kills its process group); 137: exited with 128+9
        if rc in (124, 137, -9) and st.get("state") != "done":
            st.update({"case_id": cid, "state": "failed", "failed_stage": "timeout",
                       "error": f"killed after {t} s"})
            p = self.work / "cases" / cid / "status.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(st, indent=1))
            # a killed run_case.py never reaches its finally: drop its multi-GB bundle and Insight files
            shutil.rmtree(self.work / "tmp" / cid.replace("/", "__"), ignore_errors=True)
        state = st.get("state", "failed")
        with self.lock:
            self.running.pop(cid, None)
            self.finished[cid] = state
            self.n_jobs_done += 1
            self.est_done += est_seconds(c)
            for k, v in (st.get("stages_s") or {}).items():
                if isinstance(v, (int, float)):
                    self.stage[(c["set"], c["fidelity"], k)].append(v)
            with open(self.work / "progress.jsonl", "a") as f:
                f.write(json.dumps({"case_id": cid, "state": state, "wall_s": round(wall, 1), "rc": rc,
                                    "n_sites": int(c["n_sites"]), "fidelity": c["fidelity"],
                                    "stages_s": st.get("stages_s"), "sizes_bytes": st.get("sizes_bytes"),
                                    "failed_stage": st.get("failed_stage")}) + "\n")
            key = f"{c['set']}/{c['topo']}"
            self.topo_pending[key] -= 1
            ready = self.topo_pending[key] == 0
        if ready:
            # A case of this topology ran in THIS launch, so it is not scored or gzipped yet
            # -> always run the topology stage, even if topo.json exists from an earlier launch.
            self.submit_topo(key, force=True)

    def submit_topo(self, key: str, force: bool = False) -> None:
        if (not force and (self.work / "topos" / key / "topo.json").is_file()
                and not self.args.redo_topos):
            return
        with self.lock:
            self.topo_jobs["queued"] += 1
        self.futures.append(self.pool.submit(self.run_topo, key))

    def run_topo(self, key: str) -> None:
        n = len(self.by_topo[key])
        # scoring and gzip only (no training): a few seconds per case, with a generous margin
        cmd = ["nice", "-n", str(self.args.nice), "timeout", "--kill-after=60", str(600 + 10 * n), PY,
               str(HERE / "run_topo.py"), "--work", str(self.work), "--topo", key]
        if self.args.no_gzip:
            cmd.append("--no-gzip")
        env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                   TMPDIR=str(self.work / "tmp"))
        with self.lock:
            self.running["topo:" + key] = time.time()
        log = self.work / "logs" / ("topo__" + key.replace("/", "__") + ".log")
        with open(log, "w") as f:
            rc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env).returncode
        with self.lock:
            self.running.pop("topo:" + key, None)
            self.topo_jobs["done" if rc == 0 else "failed"] += 1

    # ------------------------------------------------------------------ progress
    def write_progress(self, final: bool = False) -> None:
        with self.lock:
            now = time.time()
            el = now - self.t_start
            counts = defaultdict(int)
            for s in self.finished.values():
                counts[s] += 1
            stages = {}
            for (set_, fid, k), v in sorted(self.stage.items()):
                stages.setdefault(f"{set_}/{fid}", {})[k] = {
                    "n": len(v), "sum": round(sum(v), 1), "mean": round(sum(v) / len(v), 2),
                    "max": round(max(v), 1)}
            rate = self.est_done / el if el > 0 else 0
            prog = {
                "work": str(self.work), "cases_csv": self.args.cases, "jobs": self.args.jobs,
                "final": final, "elapsed_s": round(el), "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                "cases_total": len(self.cases), "cases_skipped_done": self.n_skipped,
                "cases_queued": self.n_queued, "cases_finished": dict(counts),
                "running": {k: round(now - v) for k, v in sorted(self.running.items())},
                "topo_jobs": dict(self.topo_jobs),
                "eta_s": round((self.est_left - self.est_done) / rate) if rate > 0 else None,
                "stages_s": stages,
                "failed": sorted(k for k, s in self.finished.items() if s != "done")[:200],
            }
        (self.work / "progress.json").write_text(json.dumps(prog, indent=1))

    def go(self) -> int:
        (self.work / "logs").mkdir(exist_ok=True)
        (self.work / "tmp").mkdir(exist_ok=True)
        todo, self.n_skipped = [], 0
        for c in self.cases:
            st = self.status(c["case_id"])
            if st.get("state") == "done" or (self.args.skip_failed and st.get("state") == "failed"):
                self.n_skipped += 1
                continue
            todo.append(c)
        self.n_queued = len(todo)
        for c in todo:
            self.topo_pending[f"{c['set']}/{c['topo']}"] += 1
        # most expensive first (high fidelity, big topologies) so the tail is short
        todo.sort(key=lambda c: -est_seconds(c))
        self.est_left = sum(est_seconds(c) for c in todo)
        print(f"[launch] {len(self.cases)} cases, {self.n_skipped} already done/skipped, {len(todo)} to run, "
              f"jobs={self.args.jobs}, est serial {self.est_left / 3600:.1f} h", flush=True)
        if self.args.dry_run:
            for c in todo[:20]:
                print(f"  {c['case_id']}  est {est_seconds(c):.0f} s  timeout {timeout_for(c)} s")
            return 0
        # topologies with nothing left to run but no topo result yet
        for key in self.by_topo:
            if self.topo_pending[key] == 0:
                self.submit_topo(key)
        for c in todo:
            self.futures.append(self.pool.submit(self.run_case, c))
        stop = threading.Event()

        def ticker():
            while not stop.wait(30):
                self.write_progress()
        th = threading.Thread(target=ticker, daemon=True)
        th.start()
        while True:
            with self.lock:
                pending = [f for f in self.futures if not f.done()]
            if not pending:
                break
            time.sleep(5)
        for f in self.futures:
            if f.exception():
                print(f"[launch] job error: {f.exception()!r}", flush=True)
        stop.set()
        self.pool.shutdown(wait=True)
        self.write_progress(final=True)
        subprocess.run([PY, str(HERE / "score.py"), "--work", str(self.work)],
                       stdout=open(self.work / "score.log", "w"), stderr=subprocess.STDOUT)
        print(f"[launch] finished in {time.time() - self.t_start:.0f} s", flush=True)
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    ap.add_argument("--cases", default="cases.csv")
    ap.add_argument("--jobs", type=int, default=24, help="parallel jobs (cap MWU_MAX_JOBS, default 32)")
    ap.add_argument("--nice", type=int, default=10)
    ap.add_argument("--only", default="", help="regex on case_id")
    ap.add_argument("--skip-failed", action="store_true")
    ap.add_argument("--redo-topos", action="store_true")
    ap.add_argument("--no-gzip", action="store_true", help="keep algorithm_input.json uncompressed")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--detach", action="store_true")
    args = ap.parse_args()
    max_jobs = int(os.environ.get("MWU_MAX_JOBS", "32"))
    if args.jobs > max_jobs:
        print(f"[launch] --jobs capped at {max_jobs} (MWU_MAX_JOBS)")
        args.jobs = max_jobs
    work = Path(args.work)
    pidf = work / "launch.pid"
    if args.detach:
        argv = [a for a in sys.argv[1:] if a != "--detach"]
        log = open(work / "launch.log", "a")
        p = subprocess.Popen(["nohup", "setsid", PY, str(Path(__file__).resolve())] + argv,
                             stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True)
        print(f"[launch] detached pid {p.pid}; log {work / 'launch.log'}; progress {work / 'progress.json'}")
        return 0
    if pidf.is_file():
        try:
            old = int(pidf.read_text().strip())
            os.kill(old, 0)
            if old != os.getpid():
                print(f"[launch] another launcher (pid {old}) is running on {work}; exiting")
                return 2
        except (ValueError, ProcessLookupError, PermissionError):
            pass
    if not args.dry_run:
        pidf.write_text(str(os.getpid()))
    try:
        return Driver(args).go()
    finally:
        if not args.dry_run and pidf.is_file() and pidf.read_text().strip() == str(os.getpid()):
            pidf.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
