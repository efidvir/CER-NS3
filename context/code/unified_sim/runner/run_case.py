#!/usr/bin/env python3
"""Run ONE case of cases.csv end to end. Called by launch.py.

    python3 run_case.py --work <work> --case-id generator_real/real_s001_n70/low/P-01 [--cases cases.csv]
        [--keep-bundle] [--force]

Stages (seconds of each go to ``status.json``):

  sim         mw-unified (low|high) -> canonical bundle in <tmp>/bundle
  writer      writer/insight_writer.py -> Insight files in <tmp>/insight/MWU   (+ ne_map.csv, wired_links.csv)
  validate    writer/validate_insight.py check on the Insight files against real_profile_nmdb.json:
              any FAIL fails the case (exit 1); WARN lines are logged in status.json["validate"].
              ``--validate warn`` (or env MWU_VALIDATE=warn) only logs the FAILs, ``off`` skips the stage
  orig_alarms writer/orig_alarms.py, only with the original-code layer (below)
  translator  translate/insight_to_algorithm_input.py, site mode, window = cases.csv win_* columns
  magneton    stock magneton_runner ``magneton`` (repaired, conflict_gate=threshold, tau=0.5)
  magneton_insight  unified_sim/translate/magneton_insight.py:MagnetonInsight (same options)
  archive     gzip tar of the Insight files, only when cases.csv keep_insight=1

Kept in ``<work>/cases/<case_id>/``: ``manifest.json`` (simulator), ``truth.json``,
``ne_map.csv``, ``wired_links.csv``, ``site_map.csv``, ``nodes.csv``, ``links.csv``, ``reach.csv``, ``events.csv.gz`` (for
``gates.py regression``), ``provenance.json``, ``validate.json``, ``algorithm_input.json``,
``results/<arm>.json``, ``status.json``, logs, and ``insight.tgz`` for sampled cases.  The bundle
and the Insight files are deleted (``--keep-bundle`` keeps the bundle as ``<case>/bundle``).
The algorithms get only ``algorithm_input.json`` (``root_causes`` empty); truth is read only by score.py.

``provenance.json`` (the simulator's manifest is not edited): the case row, the
simulator command, and the md5 of the binary, of its ns-3 scratch source (``scratch/<name>.cc`` for
``build/scratch/ns3.*-<name>-optimized``) and of ``unified_sim/cc/mw-unified.cc`` when present, of
the calibration, topology, alarm catalog and original-code rules, and of every writer, translator
and runner file (with one digest per group).

Scoring and compression are not done here: launch.py runs run_topo.py, the per-topology
scoring and compression step, once every case of a topology is done.

Original-code layer (opt-in): cases.csv ``orig_layer=1``
(make_cases.py --orig-layer) or ``--orig-layer`` adds ``--emitOrigState=1`` to the simulator, runs
orig_alarms.py after the writer (``alarms_orig.csv`` and its inputs, ``orig_state.tgz``, are kept), translates a second time with
``--sources nm-db,sim-orig`` into ``orig/`` and ``orig_onset/``, and runs the arms on those too
(``results_orig/``, ``results_orig_onset/``; score.py protocols ``window_orig`` and ``onset_orig``).
The default ``algorithm_input.json`` and ``results/`` are unchanged.  ``MWU_BINARY`` overrides the
simulator binary; the layer needs ``--emitOrigState``.

Realism switch: env ``MWU_REALISM_SKIP=2.4,6.3`` (the batch; launch.py
passes its environment on) and/or a cases.csv column ``realism_skip`` (the case) add ``--realismSkip=...`` to the
simulator; the manifest then lists only the steps that are on, and the writer-side steps follow it.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent.parent
NS3 = os.environ.get("MWU_NS3_DIR", "/opt/mwu/ns3")
BINARY = os.environ.get("MWU_BINARY") or os.path.join(NS3, "build", "scratch", "ns3.45-mw-unified-optimized")
PY = sys.executable or "python3"

MAGNETON_OPTS = {"conflict_gate": "threshold", "tau": 0.5}
ARMS_CASE = ("magneton", "magneton_insight")
#: Evaluation protocols.  "window": the whole 6-h analysis window
#: (<case>/algorithm_input.json, results/<arm>.json).  "onset": the same contract with only the
#: alarms of the 15 min after the injected fault start, with the KPIs of the whole window.
#: It uses the known fault time, so it is an upper-bound protocol.  Input <case>/onset/algorithm_input.json,
#: results in results_onset/<arm>.json.
PROTOCOLS = {"window": ("", "results"), "onset": ("onset", "results_onset"),
             # the same two contracts with the original codes added (--sources nm-db,sim-orig)
             "window_orig": ("orig", "results_orig"), "onset_orig": ("orig_onset", "results_orig_onset")}
ONSET_MIN = 15.0
#: onset of BASE / N-6 (no root): the fault start every other case of the batch uses
DEFAULT_ONSET_S = 50400


def load_case(cases_csv: Path, case_id: str) -> dict:
    with open(cases_csv, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["case_id"] == case_id:
                return r
    raise SystemExit(f"case {case_id} not in {cases_csv}")


def du_bytes(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def run(cmd: list[str], log: Path, cwd: Path | None = None, env: dict | None = None,
        timeout: float | None = None) -> int:
    with open(log, "w", encoding="utf-8") as f:
        p = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=cwd, env=env, timeout=timeout)
    return p.returncode


def tail(p: Path, n: int = 6) -> str:
    try:
        return "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


# ----------------------------------------------------------------------------- provenance (10.3)

def md5_file(p: Path) -> str | None:
    h = hashlib.md5()
    try:
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def file_rec(p) -> dict:
    p = Path(p)
    if not p.is_file():
        return {"path": str(p), "md5": None, "missing": True}
    s = p.stat()
    return {"path": str(p), "md5": md5_file(p), "bytes": s.st_size,
            "mtime_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s.st_mtime))}


def code_group(d: Path, patterns=("*.py", "*.json")) -> dict:
    """md5 of every matching file of one code folder (not recursive) plus one digest over them."""
    files = {}
    for pat in patterns:
        for f in sorted(d.glob(pat)):
            if f.is_file():
                files[f.name] = md5_file(f)
    digest = hashlib.md5("".join(f"{k}:{v}\n" for k, v in sorted(files.items())).encode()).hexdigest()
    return {"dir": str(d), "digest": digest, "files": files}


def scratch_source(binary: str) -> Path | None:
    """The ns-3 scratch source a binary was built from: <ns3>/build/scratch/ns3.45-<stem>-optimized ->
    <ns3>/scratch/<stem>.cc (None when the name does not follow the ns-3 pattern or the file is gone)."""
    b = Path(binary)
    m = re.match(r"^ns3[.\d]*-(.+)-(optimized|default|debug|release)$", b.name)
    if not m or len(b.parents) < 3:
        return None
    src = b.parents[2] / "scratch" / f"{m.group(1)}.cc"
    return src if src.is_file() else None


def provenance(c: dict, sim_cmd: list[str]) -> dict:
    """Checksums of everything that decides this case's output (written to <case>/provenance.json)."""
    srec = file_rec(BINARY)
    scr = scratch_source(BINARY)
    repo_src = CODE / "unified_sim" / "cc" / "mw-unified.cc"
    src = {"scratch": file_rec(scr) if scr else None,
           "repo": file_rec(repo_src) if repo_src.is_file() else None}
    if src["scratch"] and src["repo"]:
        src["scratch_equals_repo"] = src["scratch"]["md5"] == src["repo"]["md5"]
    if scr and Path(BINARY).is_file():
        # a scratch source edited after the build means the binary may not match it
        src["scratch_newer_than_binary"] = scr.stat().st_mtime > Path(BINARY).stat().st_mtime
    return {
        "provenance_version": 1,
        "case_id": c["case_id"], "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": os.uname().nodename, "python": sys.version.split()[0],
        "case": c, "sim_cmd": sim_cmd,
        "binary": srec, "sim_source": src,
        "inputs": {
            "calib": file_rec(c["calib_file"]),
            "topology": file_rec(CODE / c["topo_file"]),
            "alarm_catalog": file_rec(CODE / "unified_sim/writer/alarm_catalog.json"),
            "orig_rules": file_rec(CODE / "unified_sim/writer/orig_alarm_rules.json"),
        },
        "code": {
            "writer": code_group(CODE / "unified_sim/writer"),
            "translator": code_group(CODE / "unified_sim/translate"),
            "runner": code_group(HERE),
        },
    }


# ----------------------------------------------------------------------------- validator (10.4)

VALIDATOR = CODE / "unified_sim/writer/validate_insight.py"
VALIDATOR_PROFILE = CODE / "unified_sim/writer/real_profile_nmdb.json"


def validator_cmd(insight: Path, report: Path, style: str) -> list[str]:
    cmd = [PY, str(VALIDATOR), "check", "--dir", str(insight), "--profile", str(VALIDATOR_PROFILE),
           "--json-report", str(report)]
    try:   # per-style checks, when this validator version has them (writer workstream B5)
        if '"--style"' in VALIDATOR.read_text(encoding="utf-8"):
            cmd += ["--style", style]
    except OSError:
        pass
    return cmd


def validation_summary(log: Path, rc: int, keep: int = 30) -> dict:
    """Counts and the WARN / FAIL lines of one validate_insight.py run (the full output stays in the log)."""
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    warn = [ln[:300] for ln in lines if ln.startswith("[WARN]")]
    fails = [ln[:300] for ln in lines if ln.startswith("[FAIL]")]
    res = next((ln for ln in reversed(lines) if ln.startswith("# RESULT")), "")
    m = re.search(r"# RESULT (\w+): (\d+) pass, (\d+) warn, (\d+) fail", res)
    out = {"rc": rc, "result": m.group(1) if m else "CRASH"}   # no RESULT line: the validator itself failed
    if m:
        out.update(n_pass=int(m.group(2)), n_warn=int(m.group(3)), n_fail=int(m.group(4)))
    out["warn"] = warn[:keep]
    out["fail"] = fails[:keep]
    return out


def write_site_map(case_dir: Path) -> int:
    """site_map.csv: simulator node id (truth.json) -> site id of algorithm_input.json (COMPS id).

    The translator numbers the sites 1..N in the order of their names, and truth.json uses the
    simulator's node ids; both are joined through the NE IPs (ne_map.csv, COMPS[].ne_ips), as
    score.py does.  A node without an NE in the input (none since the WIRED fix) gets an empty
    site_id.  Returns the number of rows."""
    ai = json.loads((case_dir / "algorithm_input.json").read_text())
    site_of_ip = {ip: c for c in ai.get("COMPS") or [] for ip in c.get("ne_ips") or []}
    nodes = {}
    with open(case_dir / "ne_map.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            nodes.setdefault(int(r["node_id"]), [r["node_name"], set()])[1].add(r["ne_ip"])
    with open(case_dir / "site_map.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["node_id", "node_name", "site_id", "site_name"])
        for nid in sorted(nodes):
            name, ips = nodes[nid]
            cs = sorted({site_of_ip[ip]["id"] for ip in ips if ip in site_of_ip})
            c = next((x for x in ai["COMPS"] if cs and x["id"] == cs[0]), None)
            w.writerow([nid, name, ";".join(str(x) for x in cs), c["name"] if c else ""])
    return len(nodes)


def run_algorithms(case_dir: Path, case_id: str, arms=ARMS_CASE, protocol: str = "window") -> dict:
    """Run the per-case arms in-process on one protocol's input; returns {arm: {status, ...}}."""
    sub, res_name = PROTOCOLS[protocol]
    in_dir = case_dir / sub if sub else case_dir
    sys.path.insert(0, str(CODE))
    from magneton_runner.base import Case  # noqa: E402

    out = {}
    res_dir = case_dir / res_name
    res_dir.mkdir(exist_ok=True)
    for arm in arms:
        t0 = time.perf_counter()
        try:
            if arm == "magneton":
                from magneton_runner.adapters.magneton import Magneton
                algo = Magneton("repaired", **MAGNETON_OPTS)
            elif arm == "magneton_insight":
                sys.path.insert(0, str(CODE / "unified_sim" / "translate"))
                from magneton_insight import MagnetonInsight
                algo = MagnetonInsight("repaired", **MAGNETON_OPTS)
            else:
                raise ValueError(arm)
            case = Case(case_id=case_id, input_path=in_dir / "algorithm_input.json", domain="sim")
            res = algo.run(case)
            res.write(res_dir / f"{arm}.json")
            out[arm] = {"status": res.status, "s": round(time.perf_counter() - t0, 3),
                        "n_ranked": len(res.ranking), "notes": (res.notes or "")[:300]}
        except Exception as exc:  # recorded, never raised
            out[arm] = {"status": "crashed", "s": round(time.perf_counter() - t0, 3),
                        "notes": f"{type(exc).__name__}: {exc}"[:300],
                        "traceback": traceback.format_exc(limit=4)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    ap.add_argument("--cases", default="cases.csv")
    ap.add_argument("--case-id", required=True)
    ap.add_argument("--keep-bundle", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--orig-layer", action="store_true",
                    help="also emit and score the original codes (as cases.csv orig_layer=1)")
    ap.add_argument("--validate", choices=("fail", "warn", "off"), default=os.environ.get("MWU_VALIDATE", "fail"),
                    help="validator stage: fail = a FAIL fails the case (default), warn = FAILs are only logged, "
                         "off = no validation (default from env MWU_VALIDATE, which launch.py passes on)")
    args = ap.parse_args()

    work = Path(args.work)
    c = load_case(work / args.cases, args.case_id)
    orig = args.orig_layer or str(c.get("orig_layer") or "0") == "1"
    case_dir = work / "cases" / c["case_id"]
    st_path = case_dir / "status.json"
    if st_path.is_file() and not args.force:
        st = json.loads(st_path.read_text())
        if st.get("state") == "done":
            print(f"[run_case] {c['case_id']} already done")
            return 0
    if case_dir.exists():
        shutil.rmtree(case_dir)
    case_dir.mkdir(parents=True)
    tmp = work / "tmp" / c["case_id"].replace("/", "__")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    env = dict(os.environ, TMPDIR=str(work / "tmp"), OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
               OPENBLAS_NUM_THREADS="1")
    st = {"case_id": c["case_id"], "state": "running", "host": os.uname().nodename,
          "started": time.strftime("%Y-%m-%d %H:%M:%S"), "stages_s": {}, "sizes_bytes": {}}
    if orig:
        st["orig_layer"] = True

    def save():
        st_path.write_text(json.dumps(st, indent=1))

    def fail(stage: str, msg: str) -> int:
        st["state"] = "failed"
        st["failed_stage"] = stage
        st["error"] = msg[-2000:]
        save()
        print(f"[run_case] {c['case_id']} FAILED in {stage}: {msg[-300:]}")
        return 1

    save()
    bundle, insight = tmp / "bundle", tmp / "insight" / "MWU"
    try:
        # ---------------------------------------------------------------- sim
        flags = [f"--topo={CODE / c['topo_file']}", f"--calib={c['calib_file']}",
                 f"--alarmCatalog={CODE / 'unified_sim/writer/alarm_catalog.json'}",
                 f"--fidelity={c['fidelity']}", f"--simHours={c['sim_hours']}", f"--seed={c['seed']}",
                 f"--background={c['background']}", f"--startEpoch={c['start_epoch']}", f"--outDir={bundle}"]
        if c["fidelity"] == "high" and c.get("rate_scale"):
            flags.append(f"--rateScale={c['rate_scale']}")
        if c["faults"]:
            flags.append("--faults=" + c["faults"])
        if orig:
            flags.append("--emitOrigState=1")
        # [TW] realism v2 switch: steps turned off for the batch (env MWU_REALISM_SKIP, passed on by
        # launch.py) or for this case (cases.csv column realism_skip); the simulator drops them from manifest
        # realism.steps (realism.skipped), so the writer-side steps follow too.  Nothing set: command unchanged.
        skip = sorted({x.strip() for x in (os.environ.get("MWU_REALISM_SKIP", "") + "," +
                                           str(c.get("realism_skip") or "")).split(",") if x.strip()})
        if skip:
            flags.append("--realismSkip=" + ",".join(skip))
            st["realism_skip"] = skip
        senv = dict(env, LD_LIBRARY_PATH=os.path.join(NS3, "build", "lib"))
        # provenance (10.3) before the run, so a failed case has it too; the simulator's manifest is not edited
        (case_dir / "provenance.json").write_text(json.dumps(provenance(c, [BINARY] + flags), indent=1))
        t0 = time.time()
        rc = run([BINARY] + flags, case_dir / "sim.log", env=senv)
        st["stages_s"]["sim"] = round(time.time() - t0, 2)
        if rc != 0 or not (bundle / "truth.json").is_file():
            return fail("sim", f"rc={rc}\n" + tail(case_dir / "sim.log"))
        st["sizes_bytes"]["bundle"] = du_bytes(bundle)
        for f in ("manifest.json", "truth.json", "nodes.csv", "links.csv", "reach.csv"):
            if (bundle / f).is_file():
                shutil.copy2(bundle / f, case_dir / f)
        # events for gates.py regression (case vs its same-seed BASE twin); mtime 0 keeps the gzip reproducible
        with open(bundle / "events.csv", "rb") as fi, open(case_dir / "events.csv.gz", "wb") as fo, \
                gzip.GzipFile(filename="events.csv", mode="wb", fileobj=fo, compresslevel=6, mtime=0) as gz:
            shutil.copyfileobj(fi, gz)
        try:
            man = json.loads((bundle / "manifest.json").read_text())
            st["sim_rows"] = man.get("rows")
            st["sim_wall_per_sim_hour_s"] = man.get("wall_per_sim_hour_s")
        except Exception:
            pass
        save()

        # ---------------------------------------------------------------- writer
        t0 = time.time()
        rc = run([PY, str(CODE / "unified_sim/writer/insight_writer.py"), "--bundle", str(bundle),
                  "--out", str(insight), "--style", c["writer_style"]], case_dir / "writer.log",
                 env=dict(env, MWU_EMS_STYLE="net_e") if c.get("calib_pop") == "net_e" else env)   # 10.10
        st["stages_s"]["writer"] = round(time.time() - t0, 2)
        if rc != 0:
            return fail("writer", f"rc={rc}\n" + tail(case_dir / "writer.log"))
        st["sizes_bytes"]["insight"] = du_bytes(insight)
        shutil.copy2(insight / "ne_map.csv", case_dir / "ne_map.csv")
        if (insight / "wired_links.csv").is_file():   # WIRED fix: the wired / leased links (sidecar)
            shutil.copy2(insight / "wired_links.csv", case_dir / "wired_links.csv")
        save()

        # ---------------------------------------------------------------- validator (10.4)
        # right after the writer, before orig_alarms adds its __sim-orig files to the same folder
        if args.validate == "off":
            st["validate"] = {"result": "SKIPPED", "mode": "off"}
        else:
            t0 = time.time()
            rc = run(validator_cmd(insight, case_dir / "validate.json", c["writer_style"]),
                     case_dir / "validate.log", env=env)
            st["stages_s"]["validate"] = round(time.time() - t0, 2)
            st["validate"] = validation_summary(case_dir / "validate.log", rc)
            v = st["validate"]
            v["mode"] = args.validate
            save()
            print(f"[run_case] {c['case_id']} validate: {v['result']} ({v.get('n_pass', '?')} pass, "
                  f"{v.get('n_warn', '?')} warn, {v.get('n_fail', '?')} fail; mode {args.validate})")
            if args.validate == "fail" and (rc != 0 or v["result"] != "PASS"):
                return fail("validate", f"rc={rc} {v['result']}\n" +
                            "\n".join(v["fail"][:10] or [tail(case_dir / "validate.log")]))

        # ---------------------------------------------------------------- original codes (opt-in)
        if orig:   # after the writer, which deletes every cm_alarm_*.jsonl in its output folder
            t0 = time.time()
            rc = run([PY, str(CODE / "unified_sim/writer/orig_alarms.py"), "--bundle", str(bundle),
                      "--out", str(case_dir / "alarms_orig.csv"), "--insight-out", str(insight)],
                     case_dir / "orig_alarms.log", env=env)
            st["stages_s"]["orig_alarms"] = round(time.time() - t0, 2)
            if rc != 0 or not (case_dir / "alarms_orig.csv").is_file():
                return fail("orig_alarms", f"rc={rc}\n" + tail(case_dir / "orig_alarms.log"))
            # keep orig_alarms.py's inputs, so a rules change can be re-applied without a new simulation:
            # tar xzf orig_state.tgz -C <dir>; orig_alarms.py --bundle <dir>
            with tarfile.open(case_dir / "orig_state.tgz", "w:gz", compresslevel=6) as tf:
                for name in ("manifest.json", "nodes.csv", "links.csv", "orig_state"):
                    tf.add(bundle / name, arcname=name)
            st["sizes_bytes"]["orig_state_tgz"] = du_bytes(case_dir / "orig_state.tgz")
        if not args.keep_bundle:
            shutil.rmtree(bundle, ignore_errors=True)
        save()

        # ---------------------------------------------------------------- translator
        onset_s = float(c.get("fault_t0") or DEFAULT_ONSET_S)
        onset_utc = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(c["start_epoch"]) + onset_s))

        def translator_cmd(out_dir: Path, onset_dir: Path) -> list[str]:
            cmd = [PY, str(CODE / "unified_sim/translate/insight_to_algorithm_input.py"),
                   "--insight-dir", str(insight), "--out", str(out_dir / "algorithm_input.json"),
                   "--start", c["win_start_utc"], "--hours", str(c["win_hours"]),
                   "--baseline-hours", str(c["win_baseline_hours"]),
                   "--node", "site", "--site-key", "name", "--site-name-regex", r"^(.+)-\d+$"]
            if c.get("cores"):
                cmd += ["--core", c["cores"]]
            return cmd + ["--onset-utc", onset_utc, "--onset-minutes", str(ONSET_MIN),
                          "--onset-out", str(onset_dir / "algorithm_input.json")]

        t0 = time.time()
        rc = run(translator_cmd(case_dir, case_dir / "onset"), case_dir / "translator.log", env=env)
        st["stages_s"]["translator"] = round(time.time() - t0, 2)
        if rc != 0 or not (case_dir / "algorithm_input.json").is_file():
            return fail("translator", f"rc={rc}\n" + tail(case_dir / "translator.log"))
        st["sizes_bytes"]["algorithm_input"] = du_bytes(case_dir / "algorithm_input.json")
        st["site_map_rows"] = write_site_map(case_dir)
        try:
            w = json.loads((case_dir / "algorithm_input.json").read_text())["WINDOW"]
            st["window"] = {k: w.get(k) for k in ("nodes", "nes", "links_radio", "links_wired", "symptoms",
                                                  "symptoms_skipped_offtopology", "pm_records",
                                                  "kpi_nodes", "cores")}
            wo = json.loads((case_dir / "onset" / "algorithm_input.json").read_text())["WINDOW"]
            st["window_onset"] = {k: wo.get(k) for k in ("onset_utc", "slice_start_utc", "slice_end_utc",
                                                         "symptoms")}
        except Exception:
            pass
        save()
        if orig:   # the same input with the original codes added, in orig/ and orig_onset/
            t0 = time.time()
            rc = run(translator_cmd(case_dir / "orig", case_dir / "orig_onset") + ["--sources", "nm-db,sim-orig"],
                     case_dir / "translator_orig.log", env=env)
            st["stages_s"]["translator_orig"] = round(time.time() - t0, 2)
            if rc != 0 or not (case_dir / "orig" / "algorithm_input.json").is_file():
                return fail("translator_orig", f"rc={rc}\n" + tail(case_dir / "translator_orig.log"))
            try:
                w = json.loads((case_dir / "orig" / "algorithm_input.json").read_text())["WINDOW"]
                st["window_orig"] = {k: w.get(k) for k in ("symptoms", "symptoms_sim_orig", "orig_clear_symptoms")}
            except Exception:
                pass
            save()

        # ---------------------------------------------------------------- archive (sample only)
        if str(c.get("keep_insight")) == "1":
            t0 = time.time()
            with tarfile.open(case_dir / "insight.tgz", "w:gz", compresslevel=6) as tf:
                tf.add(insight, arcname="MWU")
            st["stages_s"]["archive"] = round(time.time() - t0, 2)
            st["sizes_bytes"]["insight_tgz"] = du_bytes(case_dir / "insight.tgz")
        if args.keep_bundle and bundle.is_dir():   # tmp is removed next; keep the bundle with the case
            shutil.move(str(bundle), str(case_dir / "bundle"))
        shutil.rmtree(tmp, ignore_errors=True)
        save()

        # ---------------------------------------------------------------- per-case algorithms
        algo = run_algorithms(case_dir, c["case_id"])
        st["algorithms"] = algo
        for arm, r in algo.items():
            st["stages_s"][arm] = r["s"]
        algo_on = run_algorithms(case_dir, c["case_id"], protocol="onset")
        st["algorithms_onset"] = algo_on
        for arm, r in algo_on.items():
            st["stages_s"][f"{arm}_onset"] = r["s"]
        if orig:
            for proto in ("window_orig", "onset_orig"):
                res = run_algorithms(case_dir, c["case_id"], protocol=proto)
                st[f"algorithms_{proto}"] = res
                for arm, r in res.items():
                    st["stages_s"][f"{arm}_{proto}"] = r["s"]
        st["state"] = "done"
        st["sizes_bytes"]["case_dir"] = du_bytes(case_dir)
        st["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save()
        print(f"[run_case] {c['case_id']} done {st['stages_s']}")
        return 0
    except subprocess.TimeoutExpired as exc:
        return fail("timeout", str(exc))
    except Exception:
        return fail("runner", traceback.format_exc())
    finally:
        if not args.keep_bundle:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
