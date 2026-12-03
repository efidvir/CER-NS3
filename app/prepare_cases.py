#!/usr/bin/env python3
"""Stage "cases": build an experiment's case list and its planned truth (DESIGN.md sections 4.3 and 4.4).

    python3 prepare_cases.py --work <experiment>

1. runner/make_cases.py picks the targets of the automatic scenarios, BASE alone when there is none.  It runs once for each
   topology and seed (a part), up to 8 of them at a time, each in a process with the experiment's seed, calibration and times
   in its constants, so that targets, R-1 depth and placement rules belong to that seed.  A finished part stays in tmp/parts/
   until the list is complete: a stage that was cut off goes on from there.  Every further seed has its probes in
   seeds/s<k>/: a fault keeps its place of the first seed where the placement rules allow it with the new seed's equipment
   and background, and moves otherwise.  The cases are called P-01_s2 and so on and have their own BASE_s2.
2. The experiment's own cases become clones of the BASE row of their topology.
3. preview(): the simulator checks every fault in runs of 15 simulated minutes and says which elements are hit.
   A refused fault of an own case stops the stage; a refused automatic one is left out, with the reason in
   cases_manifest.json.  Result: preview/<set>__<topo>.json.

cases.csv appears at the end, so an experiment without it has no list yet.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from types import SimpleNamespace

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
from mwdash import experiments as X  # noqa: E402
from mwdash.config import CODE, FAULT_TIME, LABELS, NS3, RUNNER, load_json, md5_file, read_csv, write_json  # noqa: E402

#: start and end of every fault in a 15-minute run
T0, T1 = 100, 800
#: start of the 15 minutes that run_case.py gives the onset input when a case has no fault_t0
ONSET = 50400
#: make_cases.py's own functions, kept because every part exchanges them, and the simulator's last error
ORIG: dict[str, object] = {}
#: scenarios whose affected elements are drawn from a random stream that depends on the fault's place in the string
DRAWN = ("P-14", "P-28", "P-29", "N-6")
NOTES = {"P-14": "The weather cell moves: this is the area it reaches in 12 minutes, the run follows it to the end of the "
                 "fault. The score counts its centre as the root cause.",
         "N-6": "The sites that take part are drawn again for every period of the run.",
         "P-28": "Number, length and lag of the hits, and the further circuits they reach, are drawn in the run.",
         "P-29": "The switching pattern is drawn in the run."}


class Stop(Exception):
    """Ends the stage with a sentence for the user."""


def say(*a) -> None:
    print(*a, flush=True)


def whole_lines() -> None:
    """Several processes write into one log: every line goes out in one piece."""
    sys.stdout.reconfigure(line_buffering=True, write_through=False)


# ---------------------------------------------------------------------------- make_cases.py with this experiment's values

class SamePlace(random.Random):
    """make_cases.py draws every target with random.Random("<seed>/<scenario>").choice(candidates).  This source returns
    the wanted target when it is among the candidates, so the rules still decide what is allowed."""

    def __init__(self, key, want: dict[str, str]):
        super().__init__(key)
        self.want = want.get(str(key).partition("/")[2])

    def choice(self, seq):
        for c in seq:
            ends = (c["a"], c["b"]) if isinstance(c, dict) else c[:2] if isinstance(c, tuple) else (c,)
            if self.want in ("-".join(map(str, ends)), "-".join(map(str, ends[::-1])), f"g:{c}"):
                return c
        return super().choice(seq)


def make(cfg: dict, work: Path, sub: Path, k: int, key: str, here: dict[str, str]) -> tuple[list[dict], dict]:
    """(rows, manifest) of make_cases.py for the topology ``key`` and the k-th seed (0 = first), in the work folder ``sub``.
    here: scenario -> target of the first seed.  No rows and a manifest with the error when the simulator refuses the topology."""
    mc = X.runner_module("make_cases")
    ORIG["error"] = None
    a, seeds = cfg.get("args") or {}, (cfg.get("args") or {}).get("seeds")
    rule, sim = ORIG.setdefault("topo_seed", mc.topo_seed), ORIG.setdefault("run_sim", mc.run_sim)

    def seed(s, t):     # called once, before the targets are drawn
        mc.random = SimpleNamespace(Random=lambda key: SamePlace(key, here)) if here else random
        return seeds[k] if isinstance(seeds, list) else (rule(s, t) if a.get("seed") is None else a["seed"]) + k

    def run_sim(topo, calib, sd, out, faults="", hours=0.25, background=0):
        t = time.time()
        rc, txt = sim(topo, shared(Path(calib), work), sd, out, faults, hours, background)
        say(f"  simulator: {topo.stem}, {hours * 60:g} min, seed {sd}, background {background}"
            + (f", {faults.count('@')} faults" if faults else "") + f" -> exit code {rc} after {time.time() - t:.1f} s")
        # make_cases.py gives its probes no alarm catalogue; the case runs get one, so that warning says nothing here
        for line in [x for x in txt.splitlines() if "ERROR" in x or "WARN" in x and "no --alarmCatalog" not in x][:5]:
            say("    " + line)
        if rc:
            ORIG["error"] = (re.findall(r"ERROR: (.+)", txt) or [f"exit code {rc}"])[0]
        return rc, txt
    vals = {x: a.get(x.lower(), getattr(mc, x)) for x in ("SIM_HOURS", "START_EPOCH", "FAULT_T0", "FAULT_T1", "WIN_HOURS",
                                                          "WIN_BASELINE_HOURS")}
    vals.update(FAULT_T0=as_int(vals["FAULT_T0"]), FAULT_T1=as_int(vals["FAULT_T1"]), WIN_START_UTC=window_start(cfg))
    for name, v in {**vals, "topo_seed": seed, "run_sim": run_sim, "read_csv": read_csv}.items():
        setattr(mc, name, v)
    if a.get("calib"):
        mc.calib_for = lambda s, t, net_e=False: (a["calib"], "chosen for this experiment")
    argv = ["--work", str(sub), "--sets", key.split("/")[0], "--topos", key, "--scenarios",
            ",".join(cfg["scenarios"]) or "BASE", "--p14-kind", cfg["p14_kind"],
            "--rate-scale", str(a.get("rate_scale", 1000.0)), "--out", "cases_auto.csv"]
    argv += ["--realism"] if cfg["model"] == "realism" else []
    argv += ["--keep-insight-all"] if cfg["keep_insight"] else ["--sample-insight", ""]
    argv += ["--orig-layer"] if cfg["orig_layer"] else []
    if cfg["fidelity"] in ("high", "both"):
        argv += ["--high", key.replace("/", ":")]
    say(f"$ make_cases.py {' '.join(argv)}")
    old, sys.argv = sys.argv, ["make_cases.py", *argv]
    try:
        rc = mc.main()
    except SystemExit as e:
        raise Stop(str(e.code)) from None
    except IndexError as e:     # make_cases.py stops when it has no row to write; what it noted about the topology is still there
        tb = e.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        seen = tb.tb_frame.f_locals
        if not (seen.get("manifest_topos") or {}).get(key):
            raise
        return [], {"topologies": seen["manifest_topos"], "calibration_rekey": {p: v[1] for p, v in seen["rekeyed"].items()},
                    "error": ORIG.get("error")}
    finally:
        sys.argv = old
    if rc:
        raise Stop(f"make_cases.py ended with exit code {rc}")
    rows, man = read_csv(sub / "cases_auto.csv"), load_json(sub / "cases_auto_manifest.json")
    for r in rows:      # another make_cases.py may have other names for its constants: never run with a wrong value
        odd = [x.lower() for x, v in vals.items() if (r["faults"] or not x.startswith("FAULT")) and r[x.lower()] != str(v)]
        odd += ["calib"] if a.get("calib") and r["calib_pop"] != a["calib"] else []
        if odd:
            raise Stop(f"make_cases.py of this image does not take the setting {', '.join(odd)} (case {r['case_id']}); leave it "
                       "at its default")
    return rows, man


def shared(calib: Path, work: Path) -> Path:
    """The experiment's copy of a calibration file that make_cases.py wrote into the folder of a part; all copies are equal."""
    dst = work / "calib" / calib.name
    if not dst.is_file():
        dst.parent.mkdir(exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.{os.getpid()}")
        shutil.copyfile(calib, tmp)
        tmp.replace(dst)
    return dst


def part(cfg: dict, work: Path, k: int, key: str, here: dict[str, str], image: str) -> tuple[list[dict], dict]:
    """make() in the part's folder tmp/parts/<seed>__<topology>/, or the stored result of an earlier attempt with the same
    settings, image and wanted places.  The probes go to probe/ and probe_bg/ of the experiment (seeds/s<k>/ for a further seed)."""
    sub, base = work / "tmp/parts" / f"s{k + 1}__{key.replace('/', '__')}", work / "seeds" / f"s{k + 1}" if k else work
    of = hashlib.md5(json.dumps([{x: v for x, v in cfg.items() if x not in ("topos", "custom_cases", "jobs", "timeout_min")}, image,
                                 here], sort_keys=True).encode()).hexdigest()
    old = load_json(sub / "done.json")
    if old.get("of") == of and (not old["rows"] or (base / "probe" / key / "nodes.csv").is_file()):
        n = (old["manifest"]["topologies"].get(key) or {}).get("n_sites", "?")
        say(f"[make_cases] {key}: n={n} seed {k + 1} is ready from the earlier attempt")
        return old["rows"], old["manifest"]
    shutil.rmtree(sub, ignore_errors=True)
    sub.mkdir(parents=True)
    (sub / "code").symlink_to(CODE, target_is_directory=True)
    for x in ("probe", "probe_bg"):
        (base / x).mkdir(parents=True, exist_ok=True)
        shutil.rmtree(base / x / key, ignore_errors=True)       # half a probe of an attempt that was cut off
        (sub / x).symlink_to(base / x, target_is_directory=True)
    rows, man = make(cfg, work, sub, k, key, here)
    write_json(sub / "done.json", {"of": of, "rows": rows, "manifest": man})
    return rows, man


def as_int(x) -> int | float:
    """50400.0 or "50400" -> 50400, as make_cases.py writes it; a fraction stays."""
    return int(float(x)) if float(x).is_integer() else float(x)


def window_start(cfg: dict) -> str:
    """Start of the analysis window; without a choice it keeps its place in the simulated time (12 h after the start)."""
    a = cfg.get("args") or {}
    return a.get("win_start_utc") or X.utc_text(a.get("start_epoch", 1893888000) + 43200)


def parts(cfg: dict, work: Path, todo: list[tuple[int, str, dict]], files: dict[str, Path]) -> list[tuple[list[dict], dict]]:
    """part() of every (seed, topology, wanted places), in this order; the largest topologies start first."""
    order = sorted(range(len(todo)), key=lambda i: -files[todo[i][1]].stat().st_size)
    t0 = time.time()
    image, n = f"{md5_file(cfg['binary'])} {md5_file(RUNNER / 'make_cases.py')}", min(8, int(cfg.get("jobs") or 2), len(todo))
    say(f"[make_cases] {len(todo)} networks to load, {n} at a time")
    with ProcessPoolExecutor(n, multiprocessing.get_context("fork"), whole_lines) as pool:
        jobs = {i: pool.submit(part, cfg, work, *todo[i], image) for i in order}
        try:
            out = [jobs[i].result() for i in range(len(todo))]
        except BrokenProcessPool:
            raise Stop("a process of this stage was killed, often because the memory was full. Build the list again with fewer "
                       "parallel cases; the finished networks are used again") from None
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    say(f"[make_cases] {len(todo)} networks were loaded in {time.time() - t0:.0f} s")
    return out


def joined(got: list[tuple[list[dict], dict]]) -> tuple[list[dict], dict]:
    """(rows, manifest) of the parts of one seed, as one run of make_cases.py over all their topologies gives them."""
    full = [m for rows, m in got if rows]
    if not full:
        raise Stop(f"no chosen topology could be simulated: {got[-1][1].get('error') or 'the messages above say why'}")
    man = dict(full[0], topologies={}, calibration_rekey={}, high_fidelity=sorted(x for m in full for x in m["high_fidelity"]))
    for _, m in got:
        man["topologies"].update(m["topologies"])
        man["calibration_rekey"].update(m["calibration_rekey"])
    return [r for rows, _ in got for r in rows], man


def onset_start(cfg: dict, key: str) -> int | float:
    """Where the onset input of the BASE cases starts: at the fault start of the other cases of this topology, at the start of
    the analysis window when that lies after the end of the simulation."""
    a, own = cfg.get("args") or {}, [f["t0"] for c in cfg["custom_cases"] if c["topo"] == key for f in c["faults"]]
    t = min(own) if own and not cfg["scenarios"] else a.get("fault_t0", ONSET)
    if t >= a.get("sim_hours", 24.0) * 3600:
        t = max(0, X.epoch(window_start(cfg)) - a.get("start_epoch", 1893888000))
    return as_int(t)


def automatic(cfg: dict, work: Path) -> tuple[list[dict], dict]:
    """The rows of every seed, with the settings make_cases.py has no constant for, and one manifest."""
    a = cfg.get("args") or {}
    seeds = len(a["seeds"]) if isinstance(a.get("seeds"), list) else a.get("seeds") or 1
    sets = list(dict.fromkeys(t.split("/")[0] for t in cfg["topos"]))
    mc = X.runner_module("make_cases")
    mc.read_csv = read_csv
    files = {f"{s}/{n}": p for s, n, p in mc.topo_files(CODE, sets, set(cfg["topos"]))}
    got = {0: parts(cfg, work, [(0, t, {}) for t in files], files)}

    def picked(man: dict) -> dict[str, dict[str, str]]:
        return {t: {s: re.match(r"g:[^:]+|[^:]+", p["target"])[0] for s, p in (v.get("picked") or {}).items()}
                for t, v in (man.get("topologies") or {}).items()}
    want = picked(joined(got[0])[1])
    if seeds > 1:
        say(f"== seeds 2 to {seeds}")
        more = [(k, t, want.get(t) or {}) for k in range(1, seeds) for t in files]
        for (k, *_), x in zip(more, parts(cfg, work, more, files)):
            got.setdefault(k, []).append(x)
    rows, man = [], {}
    for k in range(seeds):
        new, m = joined(got[k])
        if k:
            say(f"== seed {k + 1}")
            here = picked(m)
            for t in want:
                moves = [f"{LABELS.get(s, s)} {x} -> {b}" for s, x in want[t].items()
                         if (b := here.get(t, {}).get(s)) and x.split("-")[::-1] != b.split("-") and x != b]
                say(f"  {t}: {'other places than with the first seed: ' + ', '.join(moves) if moves else 'same places'}")
        for key, t in m["topologies"].items():
            if t.get("error"):
                say(f"! {key} is left out: {t['error']}")
            for s, why in (t.get("skipped") or {}).items():
                say(f"! {key}: {LABELS.get(s, s)} is left out: {why}")
        for r in new:
            r.update(background=a.get("background", 1), calib_file=str(work / "calib" / Path(r["calib_file"]).name))
            if not r["faults"] and (t0 := onset_start(cfg, f"{r['set']}/{r['topo']}")) != ONSET:
                r["fault_t0"] = t0
            if k:
                r["case_id"] += f"_s{k + 1}"
        rows += new
        if k:
            man.setdefault("seeds", {})[f"s{k + 1}"] = {"topologies": m["topologies"]}
        else:
            man = m
    if cfg["fidelity"] == "high":       # make_cases.py always adds the low cases
        rows = [r for r in rows if r["fidelity"] == "high"]
    return rows, man


def own_cases(cfg: dict, rows: list[dict]) -> list[dict]:
    """The custom cases as clones of the BASE rows (one per seed) of their topology; a BASE of another fidelity is cloned
    first when the case needs one."""
    out = []
    for c in cfg["custom_cases"]:
        base = [r for r in rows + out if f"{r['set']}/{r['topo']}" == c["topo"] and not r["faults"]]
        if not base:
            raise Stop(f"own case {c['tag']}: the topology {c['topo']} could not be simulated; the messages above say why")
        seeds = list(dict.fromkeys(r["seed"] for r in base))
        faults = ",".join(X.fault_string(f) for f in c["faults"])
        t0, t1 = X.fault_times(faults)
        for sd in seeds:
            b = next((r for r in base if r["seed"] == sd and r["fidelity"] == c["fidelity"]), None)
            if b is None:
                o = next(r for r in base if r["seed"] == sd)
                b = dict(o, fidelity=c["fidelity"], case_id=o["case_id"].replace(f"/{o['fidelity']}/", f"/{c['fidelity']}/"),
                         rate_scale=(cfg.get("args") or {}).get("rate_scale", 1000.0) if c["fidelity"] == "high" else "")
                out.append(b)
            head, tag = b["case_id"].rsplit("/", 1)
            first = faults.split("@")[0].split(":")
            out.append(dict(b, case_id=f"{head}/{c['tag']}{tag[4:]}", faults=faults, fault_t0=t0, fault_t1=t1,
                            scenario=first[0], target=":".join(first[1:]), target_why="placed in the dashboard"))
    return out


# ---------------------------------------------------------------------------- the simulator's word on every fault

def moved(faults: str) -> str:
    """The same faults at 100..800 s, so that 15 simulated minutes are enough."""
    return re.sub(FAULT_TIME, f"@{T0}:{T1}", faults)


def simulate(work: Path, row: dict, faults: str, timeout: int = 900) -> tuple[int, str, list]:
    """(exit code, message, injected faults of truth.json) of a 15-minute run with the row's seed and calibration."""
    (work / "tmp").mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=work / "tmp", prefix="preview_"))
    cmd = ["nice", "-n", "5", str(work / "sim.sh"), f"--topo={CODE / row['topo_file']}", f"--calib={row['calib_file']}",
           f"--alarmCatalog={CODE / 'unified_sim/writer/alarm_catalog.json'}", f"--seed={row['seed']}", "--simHours=0.25",
           f"--startEpoch={row['start_epoch']}", "--faults=" + faults, f"--outDir={tmp / 'out'}"]
    env = dict(os.environ, LD_LIBRARY_PATH=f"{NS3}/build/lib", MWU_BINARY=str(work / "sim.sh"))
    skip = sorted({x.strip() for x in (load_json(work / "experiment.json").get("realism_skip", "") + ","
                                       + str(row.get("realism_skip") or "")).split(",") if x.strip()})
    cmd += ["--realismSkip=" + ",".join(skip)] if skip else []
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL)
        text = p.stderr + p.stdout
        err = re.search(r"ERROR: (.+)", text)
        truth = [e for e in load_json(tmp / "out/truth.json", []) if e.get("id") != "BG"] if p.returncode == 0 else []
        return p.returncode, err[1].strip() if err else text.strip()[-400:] or f"exit code {p.returncode}", truth
    except subprocess.TimeoutExpired:
        return 124, f"the 15-minute run took longer than {timeout} s", []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def truth_of(spec: str, row: dict, e: dict | None, error: str = "") -> dict:
    """Truth (DESIGN.md 4.2) of one fault, at its planned time.  Without ``e`` (refused) the elements are unknown: null.
    Parameters the simulator draws by itself are null, because the run draws them again."""
    f = X.parse_fault(spec)
    fid, given = f["id"], f["params"]
    reg = (X.registry().get(fid) or {}).get("params") or {}
    par = {k: v for k, v in ((e or {}).get("params") or given).items()}
    par.update({k: None for k, (d, _) in reg.items() if d in ("-1", "auto") and k in par and k not in given})
    end, kind = float(row["sim_hours"]) * 3600, par.get("kind")
    # 900 is the end of the short run: the fault holds to the end of the simulation (R-16 drift=ramp)
    last = end if e and e.get("t1") == 900 else f["t1"] or end
    notes = list((e or {}).get("notes") or []) + ([NOTES[fid]] if e and fid in NOTES and kind not in ("temp", "mains") else [])
    return {"id": fid, "label": LABELS.get(fid, fid), "spec": spec, "target": f["target"], "params": par,
            "t0": as_int(f["t0"]), "t1": as_int(last),
            **{k: (e.get(s) or []) if e else None for k, s in (("root_nodes", "root_ne_ids"), ("root_links", "root_link_ids"),
                                                               ("affected_nodes", "affected_ne_ids"),
                                                               ("affected_links", "affected_link_ids"))},
            "notes": notes, "seed": str(row["seed"]), "calib": row["calib_pop"], **({"error": error} if error else {})}


def preview(work: Path, rows: list[dict], jobs: int = 2) -> dict[str, str]:
    """Write preview/<set>__<topo>.json for these fault cases (other cases of the files stay); returns the refusals,
    {case id: the simulator's message}."""
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        if r["faults"]:
            groups.setdefault((r["set"], r["topo"], r["seed"], r["calib_file"], r.get("realism_skip")), []).append(r)
    bad: dict[str, str] = {}

    def one(rs: list[dict]) -> dict[str, list]:
        t, out, runs = time.time(), {}, 0
        texts = list(dict.fromkeys(r["faults"] for r in rs))
        alone = [f for f in texts if any(x.split(":")[0] in DRAWN or "mode=mix" in x for x in f.split(","))]
        combined = [f for f in texts if f not in alone]
        res: dict[str, tuple] = {}
        if len(combined) > 1:
            rc, msg, truth = simulate(work, rs[0], moved(",".join(combined)))
            runs += 1
            if rc == 0 and len(truth) == sum(f.count("@") for f in combined):
                for f in combined:
                    res[f] = (0, "", truth[:f.count("@")])
                    truth = truth[f.count("@"):]
        for f in texts:
            if f not in res:
                res[f] = simulate(work, rs[0], moved(f))
                runs += 1
        for r in rs:
            rc, msg, truth = res[r["faults"]]
            specs = [x.strip() for x in r["faults"].split(",") if x.strip()]
            if rc or len(truth) != len(specs):
                msg = msg or "truth.json does not list the fault"
                hit = next((s for s in specs if f"fault '{moved(s)}'" in msg), None)
                if hit:
                    msg = msg.replace(f"fault '{moved(hit)}': ", "")
                fid = (hit or r["faults"]).split(":")[0]
                bad[r["case_id"]] = f"{LABELS.get(fid, fid)} ({hit or r['faults']}): {msg}"
                truth = [None] * len(specs)
            out[r["case_id"]] = [truth_of(s, r, e, bad.get(r["case_id"], "")) for s, e in zip(specs, truth)]
        say(f"[preview] {rs[0]['set']}/{rs[0]['topo']} seed {rs[0]['seed']}: {len(texts)} fault strings, {runs} runs of "
            f"15 min in {time.time() - t:.1f} s, {sum(r['case_id'] in bad for r in rs)} refused")
        return out
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        done = list(pool.map(one, groups.values()))
    files: dict[str, dict] = {}
    for (s, t, *_), part in zip(groups, done):
        name = f"{s}__{t}.json"
        files.setdefault(name, load_json(work / "preview" / name)).update(part)
    for name, obj in files.items():
        write_json(work / "preview" / name, obj)
    return bad


# ---------------------------------------------------------------------------- the stage

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    work = Path(ap.parse_args().work).resolve()
    whole_lines()
    cfg = load_json(work / "experiment.json")
    say(f"[cases] {cfg['name']}: topologies {len(cfg['topos'])}, automatic scenarios "
        f"{', '.join(LABELS.get(s, s) for s in cfg['scenarios']) or 'none'}, own cases {len(cfg['custom_cases'])}, "
        f"model {cfg['model']}, fidelity {cfg['fidelity']}")
    shutil.rmtree(work / "preview", ignore_errors=True)
    rows, man = automatic(cfg, work)
    own = own_cases(cfg, rows)
    rows += own
    say(f"[preview] the simulator checks the faults of {sum(1 for r in rows if r['faults'])} cases")
    bad = preview(work, rows, min(8, int(cfg.get("jobs") or 2)))
    mine = {r["case_id"] for r in own}
    for cid, msg in bad.items():
        if cid in mine:
            raise Stop(f"own case {cid.rsplit('/', 1)[1]} on {cid.split('/')[1]}: the simulator refuses {msg}. "
                       "Change the fault or its target and create the experiment again.")
        key, tag = "/".join(cid.split("/")[:2]), cid.rsplit("/", 1)[1]
        man["topologies"][key].setdefault("skipped", {})[tag] = f"the simulator refuses it: {msg}"
        say(f"! {cid} is left out: the simulator refuses {msg}")
    rows = [r for r in rows if r["case_id"] not in bad]
    if not rows:
        raise Stop("no case is left; the messages above say why")
    order = {t: i for i, t in enumerate(cfg["topos"])}
    rows.sort(key=lambda r: (order[f"{r['set']}/{r['topo']}"], r["fidelity"] != "low"))
    man.update(cases_csv=str(work / "cases.csv"), n_cases=len(rows), background=(cfg.get("args") or {}).get("background", 1),
               dashboard={"args": cfg.get("args"), "custom_cases": sorted(mine), "refused": bad})
    write_json(work / "cases_manifest.json", man)
    X.write_rows(work / "cases.csv", rows)
    shutil.rmtree(work / "tmp/parts", ignore_errors=True)
    say(f"[cases] {len(rows)} cases in cases.csv ({sum(1 for r in own if r['faults'])} of them own cases), planned truth in "
        "preview/")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Stop as e:
        say(f"STOP: {e}")
        raise SystemExit(1) from None
    except json.JSONDecodeError as e:
        say(f"STOP: a file of the experiment is damaged: {e}")
        raise SystemExit(1) from None
