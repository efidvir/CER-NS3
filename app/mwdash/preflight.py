"""Check before the run (DESIGN.md section 4.5): is it valid, which settings apply, which files are read.

    python -m mwdash.preflight --work <experiment>        stage "check", started in the app folder

Every check says what was looked at, what was found (evidence) and, when something is wrong, what to do.  The page reads
preflight.json, the log shows the same while it happens.  Rules and cost model are the runner's own functions
(make_cases.py, launch.py, report/common.py); they are imported, not copied.
"""
from __future__ import annotations

import argparse
import heapq
import importlib.metadata
import itertools
import json
import math
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

from . import experiments as X
from .config import (ALGOS, APP, BINARY, BINARY_DEBUG, CACHE, CODE, EXP, LABELS, NS3, NS3_DEBUG, PY, RUNNER, Bad,
                     cpus, has_magneton, load_json, md5_file, memory, need, read_csv, write_json)
from .http import Req, route

IMAGE_INFO = APP.parent / "image_info.json"
CATALOG = CODE / "unified_sim/writer/alarm_catalog.json"
BIN = 900       # seconds of one PM interval
#: columns of cases.csv that a case and its no-fault twin share (as in analysis.py)
TWIN = ("topo_file", "seed", "sim_hours", "start_epoch", "background", "calib_file", "realism_skip")
#: measured on 2 Dec 2026 in the container with low-fidelity cases of 70 and 284 sites and 24 h.  Bytes per site and simulated
#: day: kept without and with insight.tgz (used until this machine has finished cases of its own), temporary files of a running
#: case (bundle, Insight files, algorithm input).  Memory of its largest step, the format check: 196 and 735 MB
KEPT_PER_SITE, INSIGHT_PER_SITE, TEMP_PER_SITE = 18_000, 15_500, 730_000
MEM_MB, MEM_PER_SITE = 60, 2.6
#: option emit1s, bytes per site and simulated hour: kept (gzip) and while the case runs.  ns-3 log of one case: limit of
#: sim_wrap.py, and the same 64 MB after gzip
KEPT_1S, TEMP_1S = 160_000, 1_000_000
LOG_MAX, LOG_KEPT = 64 << 20, 6_500_000
#: seconds of one run of 15 simulated minutes, per site and per site squared, where this machine has not measured the network yet
#: (2 Dec 2026, busy PC: 70 sites 0.4 s, 190 sites 2.2 s, 987 sites 24 s).  The long chains of the original generator take
#: 1 + sites / CHAINS times as long (190 sites 1.2 times, 939 sites 3.6 times)
RUN_15, CHAINS = (0.006, 1.9e-5), 360
#: networks whose Insight files are written and checked before the run
FORMATS = 12
#: share of the traffic that a network delivers without any fault: below the first the check warns, below the second it notes it
CARRIED = (0.8, 0.95)
#: the runner's time limit of a case: the larger of the smallest limit and this many times launch.py's estimate (experiments.run)
TIMEOUT_FACTOR = 6
#: what a case reads: (role, title, patterns below the code folder, program that reads it, only with this setting); the
#: files of Magneton are algorithms.ABOUT.  tests/test_preflight.py compares the list with the files a real case opens
CODE_FILES = (
    ("alarm catalogue", "Alarm types with their real fields and counts", ["unified_sim/writer/alarm_catalog.json"],
     "simulator, writer, format check", ""),
    ("writer data", "Devices, alarm names, delays and clear times of the operators",
     ["unified_sim/writer/device_conventions.json", "unified_sim/writer/device_alarm_names.json",
      "unified_sim/writer/ems_delay.json", "unified_sim/writer/clear_mask.json"], "writer", ""),
    ("format check data", "Profile of real Insight exports", ["unified_sim/writer/real_profile_nmdb.json"], "format check",
     "validate"),
    ("original codes", "Rules of the original simulator's alarm codes",
     ["unified_sim/writer/orig_alarm_rules.json", "unified_sim/writer/orig_alarms.py"], "original codes", "orig_layer"),
    ("translator data", "Insight alarm type to symptom", ["unified_sim/translate/alarm_type_map.json"], "translator", ""),
    ("program", "Insight writer and format check",
     ["unified_sim/writer/insight_writer.py", "unified_sim/writer/validate_insight.py"], "writer, format check", ""),
    ("program", "Translator to the algorithm input",
     ["unified_sim/translate/insight_to_algorithm_input.py", "kpi_analytics.py", "real_data_adapter/__init__.py",
      "real_data_adapter/config.py"], "translator", ""),
    ("program", "Runner", ["unified_sim/runner/launch.py", "unified_sim/runner/run_case.py", "unified_sim/runner/run_topo.py",
                           "unified_sim/runner/score.py"], "runner", ""),
    ("simulator source", "Source of the simulator in this image", ["unified_sim/cc/mw-unified.cc"], "provenance.json", ""))


def runner(name: str):
    """A module of unified_sim/runner (or unified_sim/report for common)."""
    for p in (RUNNER, CODE / "unified_sim/report"):
        if str(p) not in sys.path:
            sys.path.append(str(p))
    return __import__(name)


def count(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def clock(t) -> str:
    """Seconds from the start as +1d 14:00:00."""
    d, r = divmod(int(float(t)), 86400)
    return (f"+{d}d " if d else "") + time.strftime("%H:%M:%S" if r % 60 else "%H:%M", time.gmtime(r))


def dur(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.0f} min" if s < 5400 else f"{s / 3600:.1f} h"


class Report:
    """The list of checks; each one is printed to the stage's log when it is known."""
    MARK = {"pass": "[ ok ]", "info": "[info]", "warn": "[WARN]", "fail": "[FAIL]"}
    LINES = 200         # of evidence per check

    def __init__(self):
        self.checks: list[dict] = []
        self.group = ""

    def section(self, title: str) -> None:
        self.group = title
        print(f"\n== {title}", flush=True)

    def add(self, cid: str, title: str, status: str, detail: str = "", evidence="", fix: str = "") -> None:
        if not isinstance(evidence, str):
            more = len(evidence) - self.LINES
            evidence = "\n".join([*map(str, evidence[:self.LINES]), *([f"... and {more} more"] if more > 0 else [])])
        self.checks.append({"group": self.group, "id": cid, "title": title, "status": status, "detail": detail,
                            "evidence": evidence, "fix": fix if status in ("warn", "fail") else ""})
        print(f"{self.MARK[status]} {title}" + (f": {detail}" if detail else ""), flush=True)
        for line in evidence.splitlines()[:60]:
            print("         " + line[:400], flush=True)
        if self.checks[-1]["fix"]:
            print("       > " + fix, flush=True)


class Exp:
    """The experiment under check: settings, rows, and what the runner already finished."""

    def __init__(self, work: Path):
        self.work, self.cfg, self.rows = work, load_json(work / "experiment.json"), X.cases_of(work)
        self.states = {r["case_id"]: X.case_state(work, r, False) for r in self.rows}
        self.todo = [r for r in self.rows if self.states[r["case_id"]]["state"] != "done"]
        self.faulty = [r for r in self.rows if r["faults"]]
        self.nets: dict[tuple, SimpleNamespace] = {}

    @property
    def jobs(self) -> int:
        return int(self.cfg.get("jobs") or max(1, cpus() // 2))

    def truth(self, r: dict) -> list[dict]:
        return X.planned(self.work, r)

    def probe(self, r: dict, kind: str) -> Path | None:
        """The 15-minute run without a fault that make_cases.py left in the experiment for the row's seed and calibration.
        kind: probe (no everyday events) or probe_bg (with them; the realism model only)"""
        sub = f"{kind}/{r['set']}/{r['topo']}"
        for p in (self.work / sub, *sorted((self.work / "seeds").glob("*/" + sub))):
            m = load_json(p / "manifest.json")
            if str(m.get("seed")) == r["seed"] and (m.get("calib") or {}).get("file") and \
                    Path(m["calib"]["file"]).name == Path(r["calib_file"]).name and (p / "links.csv").is_file():
                return p
        return None

    def net(self, r: dict) -> SimpleNamespace:
        """The run of probe(), else one of topo.py.
        {tree: make_cases.Tree, dir, atpc: ATPC range in dB, None without realism step 3.2}"""
        key = (r["topo_file"], r["seed"], r["calib_pop"])
        if key not in self.nets:
            mc, p = runner("make_cases"), self.probe(r, "probe")
            if p is None:
                from . import topo
                p = topo.probe(r["set"], r["topo"], self.cfg.get("model", "realism"), r["calib_pop"], int(r["seed"]),
                               self.cfg.get("realism_skip", ""))["dir"]
            rng = mc.atpc_range_of(load_json(Path(r["calib_file"])))[0] if "3.2" in (mc.probe_steps(p) or []) else None
            tree = mc.Tree(read_csv(p / "nodes.csv"), read_csv(p / "links.csv"))
            self.nets[key] = SimpleNamespace(tree=tree, dir=p, atpc=rng)
        return self.nets[key]


def execute(cmd: list[str], timeout: int = 60, **env) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, env=dict(os.environ, **env), capture_output=True, text=True, errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, cwd="/")
        return p.returncode, p.stdout + p.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------------------- the simulator

def options_of(text: str) -> dict[str, str]:
    """Option -> default value of the simulator's own help text."""
    body = text.split("Program Options:")[-1].split("General Arguments:")[0]
    return {m[1]: (re.findall(r"\[([^\[\]]*)\]\s*$", m[2]) or [""])[0] for m in re.finditer(r"--(\w+):\s*(.*)", body)}


def check_simulator(r: Report, e: Exp) -> None:
    r.section("Simulator")
    if not Path(BINARY).is_file():
        return r.add("sim.start.release", "The simulator starts", "fail", f"{BINARY} is missing", "", "Build the image again "
                     "(README.md section 8).")
    debug = debug_run(e.cfg)
    for title, cid, binary, ns3 in (("release build", "release", BINARY, NS3),
                                    *([("ns-3 debug build", "debug", BINARY_DEBUG, NS3_DEBUG)] if debug else [])):
        lib = {"LD_LIBRARY_PATH": f"{ns3}/build/lib"}
        rc, text = execute([binary, "--PrintHelp"], **lib)
        opts = options_of(text) if rc == 0 else {}
        need_opts = X.RUNNER_FLAGS | set(e.cfg.get("sim_flags") or {})
        miss = sorted(need_opts - set(opts))
        ok = rc == 0 and not miss
        r.add(f"sim.start.{cid}", f"The simulator starts ({title})", "pass" if ok else "fail",
              f"it lists {len(opts)} options" if ok else f"exit code {rc}" if rc else f"it does not know: {', '.join(miss)}",
              [binary, "options: " + ", ".join(f"{k}={v}" if v else k for k, v in opts.items())] if opts else text[-600:],
              "Build the image again (README.md section 8)." if rc else "Remove these options from the experiment.")
        rc, text = execute(["ldd", binary], **lib)
        libs = [x.strip() for x in text.splitlines() if "libns3" in x or "not found" in x]
        bad = [x for x in libs if "not found" in x]
        r.add(f"sim.libs.{cid}", f"Its libraries are found ({title})", "fail" if rc or bad else "pass",
              f"{len(libs)} ns-3 libraries" if not bad else count(len(bad), "library", "libraries") + " missing",
              libs or text[-400:],
              f"The folder {ns3}/build/lib is incomplete; build the image again.")
    info = load_json(CODE / "BUILD_INFO.json")
    src, want, real = md5_file(CODE / "unified_sim/cc/mw-unified.cc"), info.get("source_md5"), md5_file(BINARY)
    r.add("sim.source", "The shipped source is the one the image was built from", "pass" if src == want else "fail",
          info.get("simulator", "BUILD_INFO.json is missing"),
          [f"mw-unified.cc    md5 {src}", f"BUILD_INFO.json  md5 {want}", f"edition          {info.get('simulator')}"],
          "The image is inconsistent; put the md5 into context/code/BUILD_INFO.json and build it again.")
    said = load_json(IMAGE_INFO).get("binary_md5")
    r.add("sim.binary", "Checksum of the simulator program", "info" if not said else "pass" if real == said else "fail",
          "as recorded when the image was built" if real == said else "different from the one the image was built with" if said
          else "this image records none for the program, so this one is only for your notes",
          [f"{BINARY}  md5 {real}", *([f"image_info.json  md5 {said}"] if said else [])],
          "The program was replaced after the build; build the image again or note the difference with your results.")
    sh, wrap = e.work / "sim.sh", (e.work / "sim.sh").read_text(encoding="utf-8") if (e.work / "sim.sh").is_file() else ""
    ok = os.access(sh, os.X_OK) and (str(e.work) in wrap if e.cfg.get("version") == 2 else BINARY in wrap)
    r.add("sim.script", "The experiment's simulator script", "pass" if ok else "fail",
          "sim.sh starts sim_wrap.py, which adds the experiment's options" if "sim_wrap" in wrap else
          "sim.sh starts the simulator directly (made by the first dashboard): no live trace and no PM files per case",
          wrap.strip(), "sim.sh is missing or points elsewhere; create the experiment again.")
    trace = b"MWU_LIVE_TRACE" in Path(BINARY).read_bytes() and "sim_wrap" in wrap
    r.add("sim.trace", "Live trace of the simulator", "pass" if trace else "info",
          "this build writes alarms, link states and traffic while it runs; the trace only reads" if trace else
          "this run has no live trace; the live page shows the progress lines of the simulator's log",
          [f"compiled with {p}  md5 {md5_file(p)}" for p in sorted((APP.parent / "patches").glob("live_trace.patch"))] if trace else "")
    names = load_json(IMAGE_INFO).get("log_components") or []
    if debug and names:
        text = str(e.cfg["ns3_log"].get("components") or "")
        bad = sorted({x.split("=")[0] for x in text.split(":")} - {"*", ""} - set(names))
        r.add("sim.log", "The ns-3 log components exist in the debug build", "fail" if bad else "pass", text,
              f"unknown: {', '.join(bad)}" if bad else "", "Choose components of the list in the form.")


def flat(o, pre: str = ""):
    for k, v in (o.items() if isinstance(o, dict) else ()):
        yield from flat(v, f"{pre}{k}.") if isinstance(v, dict) else [(f"{pre}{k}", v)]


# ---------------------------------------------------------------------------- networks and calibrations

def km(a: dict, b: dict) -> float:
    la, lb = math.radians(a["lat"]), math.radians(b["lat"])
    h = math.sin((lb - la) / 2) ** 2 + math.cos(la) * math.cos(lb) * math.sin(math.radians(b["lon"] - a["lon"]) / 2) ** 2
    return 12742 * math.asin(min(1, math.sqrt(h)))


def look_at(p: Path) -> dict:
    """What is in a topology file: a list of problems for each of file, ids, links, coords and parts, and in ``seen`` what
    was found for each of them."""
    out: dict = {k: [] for k in ("file", "ids", "links", "coords", "parts")}
    try:
        t = json.loads(p.read_text(encoding="utf-8"))
        devs = t["devices"]
        ids = [d["id"] for d in devs]
    except (OSError, ValueError, KeyError, TypeError) as x:
        return dict(out, file=[f"{type(x).__name__}: {x}"], seen={}, cores=[])
    twice = [i for i, n in Counter(ids).items() if n > 1] + [i for i in ids if not isinstance(i, int)]
    out["ids"] = [f"ids used twice or not numbers: {twice[:8]}"] if twice else []
    by, seen, adj, gaps = {d["id"]: d for d in devs}, set(), defaultdict(set), []
    cand = [(x.get("from", x.get("a")), x.get("to", x.get("b")), x) for x in t.get("links") or []]
    cand += [(d["id"], o, {}) for d in devs for o in d.get("linked_ids") or []]
    far, kinds = [], Counter()
    for a, b, x in cand:
        if a not in by or b not in by or a == b:
            out["links"].append(f"{a}-{b} names a site that does not exist" if a != b else f"{a}-{b} joins a site to itself")
            continue
        adj[a].add(b)
        adj[b].add(a)
        if frozenset((a, b)) in seen:
            continue
        seen.add(frozenset((a, b)))
        kinds["leased" if x.get("type") in ("leased", "wired") else "radio"] += 1
        if x.get("distance_km") and all(isinstance(by[i].get(c), (int, float)) for i in (a, b) for c in ("lat", "lon")):
            d = km(by[a], by[b])
            gaps.append(abs(d - x["distance_km"]))
            if abs(d - x["distance_km"]) > max(2, 0.5 * x["distance_km"]):
                far.append(f"{a}-{b}: {x['distance_km']:.1f} km in the file, {d:.1f} km between the positions")
    if not seen:
        out["links"].append("no usable link")
    xy = [(d["lat"], d["lon"]) for d in devs if all(isinstance(d.get(c), (int, float)) for c in ("lat", "lon"))]
    if len(xy) < len(devs):
        out["coords"].append(f"{len(devs) - len(xy)} sites have no position")
    if any(abs(a) > 90 or abs(o) > 180 or (a, o) == (0, 0) for a, o in xy):
        out["coords"].append("a position is outside the earth or 0/0")
    if len(xy) > 1 and len(set(xy)) == 1:
        out["coords"].append("all sites are at the same position")
    if far and len(far) > 0.02 * len(seen):
        out["coords"].append(f"{len(far)} links have another length than their positions, for example {far[0]}")
    left, parts = set(by), []
    while left:
        part, stack = set(), [next(iter(left))]
        while stack:
            i = stack.pop()
            if i not in part:
                part.add(i)
                stack += adj[i] - part
        parts.append(part)
        left -= part
    parts.sort(key=len, reverse=True)
    out["parts"] = [f"{count(len(q), 'site is', 'sites are')} cut off: {', '.join(sorted(map(str, q))[:8])}"
                    + ("..." if len(q) > 8 else "") for q in parts[1:]]
    box = [f"{min(v):.2f} to {max(v):.2f} {n}" for n, v in (("N", [a for a, _ in xy]), ("E", [o for _, o in xy])) if v]
    box += [f"link lengths differ by up to {max(gaps):.1f} km from the positions"] if gaps else []
    ends = [i for i in ids if isinstance(i, int)]
    found = {"file": f"{len(devs)} sites, {len(seen)} links ({kinds['radio']} radio, {kinds['leased']} leased)",
             "ids": f"{len(set(ids))} ids from {min(ends, default='-')} to {max(ends, default='-')}",
             "links": f"both ends of {len(seen)} links exist",
             "coords": ", ".join(box) or "no positions",
             "parts": f"one part with {len(parts[0]) if parts else 0} sites"}
    return dict(out, seen=found, cores=[i for i in (t.get("meta") or {}).get("core_ids") or [] if i in by])


def check_networks(r: Report, e: Exp) -> None:
    r.section("Networks")
    first = {}
    for x in e.rows:
        first.setdefault((x["set"], x["topo"]), x)
    look = {f"{s}/{t}": look_at(CODE / x["topo_file"]) for (s, t), x in first.items()}
    for cid, key, title, fix in (
            ("net.file", "file", "Every topology file can be read", "Replace the file or choose another network."),
            ("net.ids", "ids", "Site ids are unique numbers", "Correct the ids in the topology file."),
            ("net.links", "links", "Links join existing sites", "Correct the links; the simulator skips them with a warning."),
            ("net.coords", "coords", "Positions are plausible", "Correct lat and lon; R-14 needs the position of its centre."),
            ("net.parts", "parts", "The network is connected",
             "Sites without a path to the core cannot be managed and carry no traffic. Connect them or choose another network.")):
        bad = {k: v[key] for k, v in look.items() if v[key]}
        status = "pass" if not bad else "fail" if key in ("file", "ids") else "warn"
        ev = [f"{k}: {x}" for k, v in bad.items() for x in v[:5]] or [f"{k}: {v['seen'][key]}" for k, v in look.items()]
        r.add(cid, title, status, f"{count(len(look), 'file')} looked at" + (f", {len(bad)} with a problem" if bad else ""), ev, fix)
    ev, bad = [], []
    for k, x in zip(look, first.values()):
        try:
            cores = e.net(x).tree.cores
        except (Bad, OSError, KeyError, ValueError) as err:
            cores = look[k]["cores"]
            ev.append(f"{k}: no probe ({err}); core ids of the file")
        bad += [] if cores else [k]
        ev.append(f"{k}: " + (f"{count(len(cores), 'core')}: site {', '.join(map(str, cores[:8]))}" if cores else "no core"))
    r.add("net.core", "A management core exists", "fail" if bad else "pass",
          "the sites at the top of the management tree; the network management reaches all others through them", ev,
          "Give the file meta.core_ids, or a father_id to every site except the core.")


def check_calibration(r: Report, e: Exp) -> None:
    r.section("Calibration")
    ck = runner("calib_keys")
    catalog = load_json(CATALOG)
    types = catalog.get("types") or {}
    r.add("cal.catalog", "The alarm catalogue can be read", "pass" if types else "fail", f"{len(types)} alarm types",
          f"{CATALOG}  md5 {md5_file(CATALOG)}", "The image is damaged; build it again.")
    for pop, style, path in sorted({(x["calib_pop"], x["writer_style"], x["calib_file"]) for x in e.rows}):
        c, src = load_json(Path(path)), CODE / f"unified_sim/calib/calib_{pop}.json"
        al, rk, bad, n = c.get("alarms") or {}, c.get("_runner_rekey") or {}, [], sum(x["calib_file"] == path for x in e.rows)
        if not c:
            bad.append("the file cannot be read")
        if c and str(c.get("population")) != pop:
            bad.append(f"the file belongs to {c.get('population')!r}, the cases say {pop!r}")
        if X.writer_styles().get(pop) != style:
            bad.append(f"the Insight writer uses the style {style!r}; {pop} has {X.writer_styles().get(pop)!r}")
        unknown = sorted(set(al.get("rate_per_ne_day_by_key") or {}) - set(types))
        if unknown:
            bad.append(f"alarm keys without a type in the catalogue (the writer stops at them): {', '.join(unknown[:5])}")
        if c and src.is_file() and ck.rekey(load_json(src), catalog) != c:
            bad.append("it differs from what calib_keys.py makes of the shipped calibration today")
        real = sum(1 for t in types.values() if (t.get("count_by_operator") or {}).get(style))
        r.add(f"cal.{pop}", f"Calibration {pop} with the writer style {style}", "fail" if bad else "pass",
              "; ".join(bad) or f"used by {count(n, 'case')}",
              [f"{path}  md5 {md5_file(Path(path))}", f"made from {src.name}  md5 {md5_file(src)}",
               f"{len(rk.get('mapping') or {})} alarm ids mapped to the catalogue, {len(rk.get('dropped') or [])} rare ones have "
               "no type and are left out", f"{real} alarm types occur in the real exports of {style}"],
              "Delete the folder calib/ of the experiment and create the experiment again.")
    check_load(r, e)
    check_format(r, e)


def check_load(r: Report, e: Exp) -> None:
    """Does the network carry its everyday traffic?  The share of a 15-minute run is close to that of a day (tried on
    2 Dec 2026: 48 and 46 %, 99 and 98 %)."""
    first = {}
    for x in e.rows:
        first.setdefault((x["topo_file"], x["calib_pop"]), x)
    pops = defaultdict(list)
    for (_, pop), x in first.items():
        try:
            t = load_json(e.net(x).dir / "manifest.json").get("traffic") or {}
        except (Bad, OSError, KeyError, ValueError) as err:
            print(f"       the traffic of {x['topo']} is not known: {err}", flush=True)
            continue
        if num(t.get("offered_mbit")) > 0 and t.get("delivered_mbit") is not None:
            share = num(t["delivered_mbit"]) / num(t["offered_mbit"])
            pops[pop].append((share, f"{x['set']}/{x['topo']}: {share:.1%} of {num(t['offered_mbit']) / BIN:,.0f} Mbit/s delivered"))
    for pop, l in sorted(pops.items()):
        low, some_low = ([s for share, s in sorted(l) if share < limit] for limit in CARRIED)
        n = len(low or some_low)
        r.add(f"cal.load.{pop}", f"The networks carry the everyday traffic of calibration {pop}",
              "warn" if low else "info" if some_low else "pass",
              f"{n} of {count(len(l), 'network')} congested without any fault, so R-3, R-4 and all throughput figures say little"
              if low else f"{n} of {count(len(l), 'network')} with full links and a small loss of traffic without any fault"
              if some_low else "in 15 simulated minutes without a fault",
              some_low or [s for _, s in sorted(l)],
              "Choose another calibration or network for traffic scenarios; radio and alarms are not affected.")


NO_ALARM = ("without everyday events there is no alarm at all, and the format check wants some; this concerns the no-fault case "
            "and faults without alarms")


def plain_fail(line: str) -> str:
    """A FAIL line of the format check, whose title says what should be true, as a sentence that says what is wrong."""
    return re.sub(r"^enum\[(.+?)\]: values seen in real data: ", r"\1 has values that the real exports do not have: ", line)


def insight_format(e: Exp, x: dict, tmp: Path) -> tuple[list[str], str]:
    """(FAIL lines, result) of the format check for a 15-minute run without a fault of the row's network, written and checked
    with the commands of run_case.py."""
    rc, bundle = runner("run_case"), e.probe(x, "probe" if str(x["background"]) == "0" else "probe_bg")
    if bundle is None or not (bundle / "pm_radio.csv").is_file():
        from . import topo
        bundle = tmp / "bundle"
        code, text, _ = topo.simulate(CODE / x["topo_file"], Path(x["calib_file"]), int(x["seed"]), bundle,
                                      background=int(x["background"]), model=e.cfg.get("model", "realism"),
                                      skip=e.cfg.get("realism_skip", ""), catalog=True)
        if code:
            return [], f"not looked at: {topo.sim_error(text)}"
    out, style = tmp / "insight", x["writer_style"]
    code, text = execute([PY, str(CODE / "unified_sim/writer/insight_writer.py"), "--bundle", str(bundle), "--out", str(out),
                          "--style", style], 600, **({"MWU_EMS_STYLE": "net_e"} if x["calib_pop"] == "net_e" else {}))
    if code:
        return [f"the Insight writer stops: {(text.strip().splitlines() or ['no message'])[-1][:300]}"], "the writer stops"
    code, text = execute(rc.validator_cmd(out, tmp / "validate.json", style), 600)
    lines = text.splitlines()
    fails = [plain_fail(s[7:307]) for s in lines if s.startswith("[FAIL] ")]
    end = next((s[2:] for s in reversed(lines) if s.startswith("# RESULT")), "")
    if not end:
        return [f"the format check stops: {(lines or ['no message'])[-1][:300]}"], "the check stops"
    quiet = [s for s in fails if s.startswith("files: at least one cm_alarm")]
    if quiet:       # with everyday events a longer run has alarms; without them nothing changes after 15 minutes
        fails = [s for s in fails if s not in quiet]
        fails += [NO_ALARM] if str(x["background"]) == "0" else []
    n = re.search(r"(\d+) pass", end)
    return fails, f"{n[1] if n else 'no'} tests passed"


def check_format(r: Report, e: Exp) -> None:
    """Write and check the Insight files of every network and calibration before the run: what fails here fails in every case."""
    mode, first = e.cfg.get("validate", "fail"), {}
    if mode == "off":
        return
    for x in e.rows:
        first.setdefault((x["calib_pop"], x["writer_style"], x["topo_file"], str(x["background"])), x)
    queue = defaultdict(list)
    for (pop, *_), x in first.items():
        queue[pop].append(x)
    todo = [x for group in itertools.zip_longest(*queue.values()) for x in group if x][:FORMATS]        # every calibration first
    ok, bad = [], defaultdict(list)
    for x in todo:
        with tempfile.TemporaryDirectory(prefix="mwdash_format_") as tmp:
            fails, said = insight_format(e, x, Path(tmp))
        who = f"{x['set']}/{x['topo']}: calibration {x['calib_pop']}"
        if fails:
            bad[x["calib_pop"]] += [f"{who}: {s}" for s in fails]
        else:
            ok.append(f"{who}: {said}")
    left = len(first) - len(todo)
    seen = f"{count(len(todo), 'network')} looked at, each with the Insight files of 15 simulated minutes" + (
        f"; {left} more share a calibration with them" if left else "")
    quiet = any(NO_ALARM in s for l in bad.values() for s in l)
    r.add("cal.format", "The Insight files pass the format check", "pass" if not bad else "fail" if mode == "fail" else "warn",
          seen if not bad else f"calibration {', '.join(bad)}: the files differ from real exports, "
          + ("so these cases stop before Magneton runs" if mode == "fail" else "which the cases only log") + f" ({seen})",
          [s for l in bad.values() for s in l] or ok,
          "Set \"Insight format check\" to \"Write to the log only\" in a new run with these settings, or choose another "
          "calibration." + (" With \"Everyday events\" on, every case has alarms." if quiet else "")
          if mode == "fail" else "Choose another calibration when the files must look like real exports in every field.")


# ---------------------------------------------------------------------------- cases and faults

def check_cases(r: Report, e: Exp) -> None:
    r.section("Cases and faults")
    n = Counter(s["state"] for s in e.states.values())
    r.add("case.list", "The case list", "pass", f"{count(len(e.rows), 'case')}: {len(e.faulty)} with a fault, "
          f"{len(e.rows) - len(e.faulty)} without; the run starts {len(e.todo)} of them",
          [f"{k}: {v}" for k, v in n.items()])
    man, left = load_json(e.work / "cases_manifest.json"), []
    for seed, m in {"": man, **{f" ({s})": m for s, m in (man.get("seeds") or {}).items()}}.items():
        for k, v in (m.get("topologies") or {}).items():
            left += [f"{k}{seed}: {v['error']}"] if v.get("error") else []
            left += [f"{k}{seed}: {LABELS.get(s, s)}: {why}" for s, why in (v.get("skipped") or {}).items()]
    if left:
        r.add("case.left", "Scenarios and networks that were left out", "warn", count(len(left), "entry", "entries"), left,
              "Choose other networks for these scenarios, or leave them out on purpose.")

    stale = [x for x in e.faulty if any(t.get("error") or t.get("seed") != x["seed"] or t.get("calib") != x["calib_pop"]
                                        for t in e.truth(x)) or not e.truth(x)]
    if stale:
        import prepare_cases
        print(f"       the simulator looks at {count(len(stale), 'case')} again", flush=True)
        prepare_cases.preview(e.work, stale, min(8, e.jobs))
    silent = [{"error": "the simulator gave no answer"}]
    ref = [f"{x['case_id']}: {t['error']}" for x in e.faulty for t in e.truth(x)[:1] or silent if t.get("error")]
    r.add("fault.accepted", "The simulator accepts every fault", "fail" if ref else "pass",
          f"{len(ref)} of {len(e.faulty)} cases refused" if ref else
          f"{count(len(e.faulty), 'case')} in runs of 15 simulated minutes; these runs also gave the planned root causes",
          ref or [f"{x['case_id']}: {x['faults']}" for x in e.faulty],
          "Edit the fault or its target in the case list, or remove the case.")

    late, part, short, fits = [], [], [], Counter()
    for x in e.faulty:
        end, start = float(x["sim_hours"]) * 3600, float(x["start_epoch"])
        w0 = X.epoch(x["win_start_utc"]) - start
        w1 = w0 + float(x["win_hours"]) * 3600
        for t in e.truth(x):
            who = f"{x['case_id']}: {t['label']} {clock(t['t0'])} to {clock(t['t1'])}"
            fits[tuple(f"{clock(max(0, a))} to {clock(b)}" for a, b in ((t["t0"], t["t1"]), (0, end), (w0, w1)))] += 1
            if t["t0"] >= end or t["t1"] > end:
                late.append(("fail" if t["t0"] >= end else "warn", f"{who}; the simulation ends at {clock(end)}"))
            if t["t1"] <= w0 or t["t0"] >= w1:
                part.append(("fail", f"{who} is outside the analysis window {clock(w0)} to {clock(w1)}"))
            elif t["t0"] < w0 or t["t1"] > w1:
                part.append(("warn", f"{who} reaches beyond the analysis window {clock(w0)} to {clock(w1)}"
                             + (" and begins in the baseline, which then holds the fault too" if t["t0"] < w0 else "")))
            if t["t1"] - t["t0"] < BIN:
                short.append(who)
    r.add("fault.time", "Every fault lies inside the simulated time", worst_of(late),
          count(len(e.faulty), "case") + " looked at", [x for _, x in late] or
          [f"{count(n, 'fault')} from {f}, simulation {s}" for (f, s, _), n in fits.items()],
          "Move the fault or simulate more hours.")
    r.add("fault.window", "Every fault lies inside the analysis window", worst_of(part),
          "Magneton sees what happens in this window" if not part else count(len(part), "fault") + " outside or partly outside",
          [x for _, x in part] or [f"{count(n, 'fault')} from {f}, window {w}" for (f, _, w), n in fits.items()],
          "Move the analysis window or the fault.")
    if short:
        r.add("fault.short", "Faults shorter than one PM interval", "info",
              "a fault under 15 minutes is only a part of one PM row, and LOST CONTACT is raised after a detection delay of "
              "minutes (Network A median about 4 min)", short)

    base = defaultdict(list)
    for x in e.rows:
        if not x["faults"]:
            base[twin_key(x)].append(x["case_id"])
    lone = [x["case_id"] for x in e.faulty if twin_key(x) not in base]
    pairs = Counter(base[twin_key(x)][0] for x in e.faulty if twin_key(x) in base)
    r.add("case.twin", "Every fault case has its no-fault twin", "warn" if lone else "pass",
          f"{count(len(lone), 'case')} without a BASE case of the same seed, calibration and times" if lone else
          "BASE cases share seed, calibration and times, so the difference between the two is what the fault caused",
          lone or [f"{b}: twin of {count(n, 'fault case')}" for b, n in pairs.items()],
          "Clone the BASE row and give the copy the same seed, calibration, times and realism steps.")
    check_strength(r, e)


def twin_key(x: dict) -> tuple:
    return tuple(str(x.get(k) or "") for k in TWIN)


def radio_row(tr, target: str) -> dict | None:
    m = re.match(r"(\d+)-(\d+)", target)
    return tr.lk.get(frozenset((int(m[1]), int(m[2])))) if m else None


#: what ATPC does with an attenuation inside its range
ATPC_HOLDS = ("the transmitter makes up for the first {:g} dB or less, so the receive level stays, the transmit level rises "
              "and at most the MSE moves")


def num(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def margin_of(row: dict | None) -> float | None:
    """Designed level minus receiver threshold of a row of links.csv; None for a wired line."""
    return num(row["designed_rsl_dbm"]) - num(row["rx_threshold_dbm"]) if row and row.get("rx_threshold_dbm") else None


def strength(e: Exp, x: dict, t: dict, mc, com) -> tuple[str, str] | None:
    """(kind, sentence) for a fault, judged with the rules of make_cases.py.  Kinds: warn = too weak to show, strong = more happens
    than the scenario describes, info = few or no alarms by its nature, pass = it shows."""
    fid, par, net = t["id"], t["params"], e.net(x)
    tr, rng, row = net.tree, net.atpc, radio_row(net.tree, t["target"])
    margin, atpc = margin_of(row), rng is not None and mc.is_atpc(row)
    if fid == "P-1" and margin is not None:
        d, rule = num(par.get("depth_db"), 40), f"the rule max(40, margin + 5) gives {max(40, margin + 5):.1f} dB"
        if atpc and d <= rng:
            return "warn", f"{d:g} dB on a link with ATPC: {ATPC_HOLDS.format(rng)}; {rule}"
        if d <= margin:
            return "warn", (f"{d:g} dB do not exceed the link's margin of {margin:.1f} dB: the hop keeps its frame, so at most "
                            f"Radio signal degrade appears; {rule}")
        if d < margin + mc.R1_MARGIN_PLUS_DB - 0.05:        # make_cases.py writes the depth with one decimal
            return "warn", (f"{d:g} dB are less than 5 dB above the link's margin of {margin:.1f} dB: loss of frame can flap "
                            f"or show at one end only; {rule}")
        return "pass", f"{d:g} dB against a margin of {margin:.1f} dB: the hop loses frame"
    if fid in ("P-12", "P-16") and row:
        d = num(par.get("extra_db"), mc.OOR_DEPTH[fid])
        if margin is not None and d >= margin:
            return "strong", f"{d:g} dB reach the margin of {margin:.1f} dB: the hop goes down instead of staying up degraded"
        if atpc and d <= rng:
            return "info", f"{d:g} dB on a link with ATPC: {ATPC_HOLDS.format(rng)}"
        if e.cfg.get("model") == "realism" and not mc.oor_crosses(row, d):
            return "info", f"{d:g} dB reach no RX level threshold of this link: it shows in the PM only, not as an alarm"
        return None
    if fid == "P-6" and row:
        ends = {frozenset(map(int, re.match(r"(\d+)-(\d+)", l).groups())) for l in t.get("root_links") or []}
        spare = next((tr.lk[l] for l in ends if tr.lk.get(l) not in (None, row)), row)
        more = rng if rng is not None and mc.is_atpc(spare) else 0
        d, m = num(par.get("backup_extra_db"), mc.OOR_DEPTH[fid]) + more, margin_of(spare)
        who = "the standby carrier" if spare is row else f"the backup {spare['link_id']}"
        what = f"{d:g} dB" + (f" (up to {more:g} dB of ATPC range included)" if more else "")
        if m is not None and d >= m:
            return "strong", (f"{who} gets {what} against its margin of {m:.1f} dB and loses frame when the fault starts; when the "
                              "primary is cut in the middle, both are down")
        return ("pass", f"{who} gets {what} against its margin of {m:.1f} dB: it stays up, degraded") if m is not None else None
    if fid == "P-29" and row and num(row.get("planned_max_profile"), 99) < 1:
        return "warn", ("the highest ACM profile of this link is 0, so there is nothing to switch: the fault leaves no trace in "
                        "alarms or PM")
    if fid == "P-14" and par.get("kind") in ("rain", "storm") and t["target"].isdigit():
        hops = []
        for l in tr.links:
            if l.get("type") == "radio" and int(t["target"]) in (int(l["a"]), int(l["b"])) and l.get("rx_threshold_dbm"):
                d = mc.eff_depth(l, mc.rain_depth(l, num(par.get("depth_db"), 25)), rng)
                m = num(l["designed_rsl_dbm"]) - num(l["rx_threshold_dbm"])
                hops.append((d >= m or mc.oor_crosses(l, d), f"{l['a']}-{l['b']} {d:.0f} dB of {m:.0f} dB"))
        if hops and not any(ok for ok, _ in hops):
            return "warn", "no hop at the centre reaches its margin or RX level threshold: " + ", ".join(s for _, s in hops[:5])
        return None
    if fid in com.SILENT_SCEN:
        return "info", "silent by design: no alarm, only PM and KPIs carry it"
    if fid in com.SILENT_IF_QUIET:
        return "info", "often silent: it raises alarms on some links only"
    if fid == "N-6":
        return "info", "no root cause: the case is not scored"
    return None


def check_strength(r: Report, e: Exp) -> None:
    """Can the fault be seen at all?  Silent scenarios are announced, weak faults are warnings."""
    mc, com, said = runner("make_cases"), runner("common"), defaultdict(list)
    for x in e.faulty:
        for t in e.truth(x):
            if t.get("error"):
                continue
            try:
                s = strength(e, x, t, mc, com)
            except (Bad, OSError, KeyError, ValueError, TypeError) as err:
                s = ("info", f"not judged: {err}")
            if s:
                said[s[0]].append(f"{x['case_id']}: {t['label']} {t['target']}: {s[1]}")
    r.add("fault.strength", "The faults are strong enough to show", "warn" if said["warn"] else "pass",
          "depth against the margin of the target (designed level minus receiver threshold)", said["warn"] + said["pass"],
          "Give a weak fade more depth, choose another link where the fault changes nothing, or keep it on purpose.")
    if said["strong"]:
        r.add("fault.strong", "Faults that do more than the scenario describes", "warn", count(len(said["strong"]), "fault"),
              said["strong"], "Lower the attenuation, choose another link, or keep the outage on purpose.")
    if said["info"]:
        r.add("fault.silent", "Faults that raise no alarm, or not everywhere", "info",
              "Magneton reads alarms, so these cases stay hard for it", said["info"])

    odd = defaultdict(list)
    mine = [x for x in e.faulty if x.get("target_why", "").startswith(("placed in", "edited in"))]
    ask: dict[tuple, dict] = {}
    for x in mine:
        for t in e.truth(x):
            key = (x["set"], x["topo"], x["seed"], x["calib_pop"], t["id"])
            try:
                if key not in ask:
                    from . import topo
                    ask[key] = topo.targets(x["set"], x["topo"], t["id"], p14_kind=(t["params"] or {}).get("kind") or "rain"
                                            if t["id"] == "P-14" else "rain", model=e.cfg.get("model", "realism"),
                                            seed=int(x["seed"]), calib=x["calib_pop"], skip=e.cfg.get("realism_skip", ""))
                s = placement(ask[key], t)
            except (Bad, OSError, KeyError, ValueError, TypeError) as err:
                s = ("info", f"the placement rules were not looked at: {err}")
            if s:
                odd[s[0]].append(f"{x['case_id']}: {t['label']} {t['target']}: {s[1]}")
    if mine:
        r.add("fault.place", "Places you chose, against the rules of the automatic placement", "warn" if odd["warn"] else
              "info" if odd["info"] else "pass", f"{count(len(mine), 'case')} looked at", odd["warn"] + odd["info"],
              "Choose a target that the map offers for this scenario.")


def placement(ans: dict, t: dict) -> tuple[str, str] | None:
    """Compare a target with topo.targets(): outside what may be picked = warn, outside the preferred ones = info."""
    tgt = t["target"].split("#")[0]
    kind = "groups" if tgt.startswith("g:") else "links" if "-" in tgt else "nodes"
    me = tgt[2:] if kind == "groups" else int(tgt) if kind == "nodes" else "-".join(map(str, sorted(map(int, tgt.split("-")))))
    notes = ans.get("notes") or []
    if me not in (ans.get(kind) or []):
        return "warn", "this target is not offered for the scenario. " + " ".join(x for x in notes if "left out" in x)
    if me in ((ans.get("preferred") or {}).get(kind) or []):
        return None
    return "info", "valid, but the automatic placement would not take it. " + " ".join(
        x for x in notes if x.startswith("Automatic placement"))


# ---------------------------------------------------------------------------- times, machine, programs

def check_times(r: Report, e: Exp) -> None:
    """The translator takes what exists in window and baseline (tried on 2 Dec 2026: a window after the end of the simulation
    gives 0 symptoms, a missing baseline makes 16 times more KPI deviations), so the check says what is missing."""
    r.section("Times")
    win, base, grid, note, text = [], [], [], [], []
    keys = ("sim_hours", "start_epoch", "win_start_utc", "win_hours", "win_baseline_hours")
    for (hours, start, ws, wh, bh), n in Counter(tuple(x[k] for k in keys) for x in e.rows).items():
        end, start = float(hours) * 3600, float(start)
        w0, wh, bh, who = X.epoch(ws) - start, float(wh), float(bh), f"{count(n, 'case')}: "
        w1, left = w0 + wh * 3600, min(w0, bh * 3600)
        text.append(f"{who}{float(hours):g} h from {X.utc_text(start)} UTC, window from {ws} UTC for {wh:g} h, baseline {bh:g} h "
                    "before it")
        if w1 <= 0 or w0 >= end:
            win.append(("fail", f"{who}the window from {ws} UTC for {wh:g} h does not touch the simulated time"))
        elif w0 < 0 or w1 > end:
            win.append(("warn", f"{who}only {(min(end, w1) - max(0, w0)) / 3600:g} of {wh:g} h of the window are simulated"))
        if left < BIN:
            base.append(("warn", f"{who}there is no simulated time before the window, so every KPI looks unusual"))
        elif left < max(bh * 3600, 3600):
            base.append(("warn", f"{who}{left / 3600:g} h of baseline" + (f" instead of {bh:g} h" if left < bh * 3600 else "")
                         + (": under one hour nearly every site looks unusual" if left < 3600 else "")))
        if start % BIN:
            grid.append(f"{who}the start {X.utc_text(start)} UTC is not on a quarter of an hour")
        if end % BIN:
            note.append(f"{who}the last {end % BIN:g} s are no full interval and stay out of the PM files")
        if w0 % BIN:
            note.append(f"{who}the translator moves the window start down to a quarter of an hour")
    r.add("time.window", "The analysis window lies inside the simulated time", worst_of(win),
          "Magneton gets the alarms of this window", [x for _, x in win] or text,
          "Set the window start and length inside the simulated time.")
    r.add("time.baseline", "The baseline is long enough and inside the simulated time", worst_of(base),
          "the KPIs of the window are compared with it; the built-in Magneton reads alarms only and does not need it",
          [x for _, x in base] or text,
          "Simulate at least 2 h for useful KPI deviations; the alarms are not affected." if all(
              float(x["sim_hours"]) < 2 for x in e.rows) else
          "Start the window later, so that at least one hour is simulated before it, or shorten the baseline.")
    mode = e.cfg.get("validate", "fail")
    r.add("time.grid", "The simulation starts on a quarter of an hour",
          "pass" if not grid else "fail" if mode == "fail" else "warn",
          "PM intervals begin at :00, :15, :30 and :45, and the format check refuses others", grid or
          sorted({f"start {X.utc_text(float(x['start_epoch']))} UTC" for x in e.rows}),
          "Start at :00, :15, :30 or :45 (start_epoch is a multiple of 900).")
    if note:
        r.add("time.note", "Notes on the times", "info", "", note)
    if mode != "fail":
        r.add("time.validate", "The Insight format check is " + {"warn": "only logged", "off": "off"}.get(mode, mode), "info",
              "a case with a format error is kept")


def worst_of(found: list[tuple[str, str]]) -> str:
    """fail, warn or pass of a list of (status, sentence)."""
    return next((s for s in ("fail", "warn") if any(x == s for x, _ in found)), "pass")


def day_sites(x: dict) -> float:
    return float(x["n_sites"]) * float(x["sim_hours"]) / 24


def check_machine(r: Report, e: Exp, est: dict) -> None:
    r.section("This machine")
    free, gb = shutil.disk_usage(e.work).free, 1e9
    big = sorted((day_sites(x) for x in e.todo), reverse=True)[:e.jobs]
    kept, temp = est["disk_mb"] * 1e6, sum(big) * (TEMP_PER_SITE + emit1s(e.cfg) * TEMP_1S * 24)
    temp += big_log(e.cfg) * LOG_MAX * len(big)
    r.add("host.disk", "Free disk", "fail" if kept + temp > free else "warn" if (kept + temp) * 1.5 > free else "pass",
          f"{free / gb:.1f} GB free in Docker's disk, the run needs about {(kept + temp) / gb:.2f} GB",
          f"kept results {kept / 1e6:.0f} MB, temporary files of {count(len(big), 'parallel case')} {temp / 1e6:.0f} MB",
          "Move old experiments to the trash and empty /data/trash, or run fewer cases.")
    cores, load = min(cpus(), len(os.sched_getaffinity(0))), os.getloadavg()[0]
    r.add("host.cpu", "Processor cores", "warn" if e.jobs > cores else "pass",
          f"{count(e.jobs, 'parallel case')} on {count(cores, 'core')}; the load is {load:.1f} now", "",
          "Run at most as many cases in parallel as there are cores; each case keeps one core busy.")
    total, avail = (x or 0 for x in memory())
    need_m = sum(MEM_MB + MEM_PER_SITE * s for s in big) * 1e6
    r.add("host.memory", "Memory", "fail" if need_m > total else "warn" if need_m > 0.9 * avail else "pass",
          f"{avail / gb:.1f} of {total / gb:.1f} GB available; {count(len(big), 'parallel case')} need up to "
          f"about {need_m / gb:.1f} GB", "", "Run fewer cases in parallel.")


def check_high(r: Report, e: Exp, sec: dict[str, float]) -> None:
    high, log = [x for x in e.todo if x["fidelity"] == "high"], debug_run(e.cfg)
    if not high and not log:
        return
    r.section("High fidelity")
    if log:
        c, low = e.cfg["ns3_log"], all(x["fidelity"] == "low" for x in e.rows)
        import sim_wrap
        span = Counter(sim_wrap.log_period(e.cfg, e.work, x["case_id"])[:2] for x in e.rows)
        parts = [x.partition("=") for x in str(c.get("components") or "").split(":")]
        mute = [n for n, _, lv in parts if n in set(load_json(IMAGE_INFO).get("log_all_only") or []) and "**" not in lv
                and "all" not in lv.split("|")]
        late = min(a for a, _ in span) >= max(float(x["sim_hours"]) for x in e.rows) * 3600
        fix = ["The log period starts after the end of the simulation; choose an earlier one."] if late else []
        fix += [f"Write {' and '.join(f'{n}=**' for n in mute)}: this component knows only everything or nothing."] if mute else []
        fix += [] if not low or any(lv for n, _, lv in parts if n == "DefaultSimulatorImpl" and "**" in lv) else [
            "At low fidelity choose DefaultSimulatorImpl=** to see the events of the simulator, or run the case at high fidelity."]
        r.add("high.log", "The ns-3 log is on", "warn", "the debug build is several times slower"
              + ("; low fidelity sends no packets, so most components stay quiet" if low else ""),
              [f"components: {c.get('components')}", "the first 2 MB come whatever the time, and one case keeps at most 64 MB",
               *[f"simulated time {clock(a)} to {clock(b)}: {count(n, 'case')}" for (a, b), n in span.items()],
               *[f"{n} prints nothing with a level name, only with {n}=**" for n in mute]],
              " ".join(fix) or "Switch the ns-3 log off for long runs.")
    if not high:
        return
    worst = max(sec[x["case_id"]] for x in high)
    big = sorted(high, key=lambda x: -sec[x["case_id"]])[:20]
    r.add("high.time", "Run time of the packet simulation", "warn" if worst > 4 * 3600 else "info",
          f"{count(len(high), 'case')}, the longest about {dur(worst)}; the time grows faster than the network",
          [f"{x['case_id']}: {x['n_sites']} sites, rate scale {x['rate_scale']}, about {dur(sec[x['case_id']])}" for x in big],
          "Use smaller networks, fewer simulated hours or a larger rate_scale (1000 sends one packet for every 1000).")


#: both run in a Python process of their own, as the programs of a case do
IMPORTS = """
import importlib, json, sys
out = {}
for m in json.loads(sys.argv[1]):
    try:
        importlib.import_module(m)
        out[m] = "ok"
    except Exception as e:
        out[m] = f"{type(e).__name__}: {e}"
print(json.dumps(out))
"""
MAGNETON = """
import json, sys
sys.path[:0] = json.loads(sys.argv[1])
from magneton_runner.adapters.magneton import Magneton
from magneton_insight import MagnetonInsight
o = json.loads(sys.argv[2])
v = o.pop("variant", "repaired")
Magneton(v, **o), MagnetonInsight(v, **o)
print(sys.modules["magneton_runner"].__file__)
"""


def check_programs(r: Report, e: Exp) -> None:
    r.section("Programs around the simulator")
    mods = {"numpy": "numpy", "pandas": "pandas", "pyarrow": "pyarrow", "networkx": "networkx", "matplotlib": "matplotlib",
            "python-docx": "docx", "sympy": "sympy"}
    rc, text = execute([PY, "-c", IMPORTS, json.dumps(list(mods.values()))], 180)
    got = json.loads(text.strip().splitlines()[-1]) if rc == 0 and text.strip() else {}
    ev, bad = [f"Python {sys.version.split()[0]}"], []
    for pkg, m in mods.items():
        try:
            v = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            v = "not installed"
        ev.append(f"{pkg} {v}: {got.get(m, text[-200:])}")
        bad += [pkg] if got.get(m) != "ok" else []
    r.add("py.packages", "Python packages import", "fail" if bad else "pass",
          "used by the translator, Magneton, the dataset and the reports" if not bad else "missing: " + ", ".join(bad), ev,
          "Build the image again; requirements.txt lists the versions.")
    a, names = e.cfg.get("algorithm") or {}, X.arguments()
    v, mine = a.get("version") or "builtin", a.get("options") or {}
    runs = [("builtin", "built-in", CODE, dict(runner("run_case").MAGNETON_OPTS),
             "simulation stage, with the runner's own options")]
    if v != "builtin" or mine:
        runs.append((v if v != "builtin" else "after", f"version {v}" if v != "builtin" else "built-in, with your options",
                     CODE if v == "builtin" else ALGOS / v / "code", mine,
                     ("run after the simulation" if a.get("auto", True) else "for a run that you start yourself")
                     + (", with your options" if mine else ", with the defaults of the version")))
    for key, title, root, opts, when in runs:
        if root == CODE and not has_magneton():
            r.add(f"py.magneton.{key}", f"Magneton loads ({title})", "warn",
                  "this image holds no Magneton: the cases are simulated and exported, and every answer counts as a miss", "",
                  "README.md section 6 says how to add it.")
            continue
        path = json.dumps([str(root), str(root / "unified_sim/translate")])
        rc, text = execute([PY, "-c", MAGNETON, path, json.dumps(opts)], 180)
        words = ", ".join(f"{((names.get(k) or {}).get('label') or k).lower()} {o}" for k, o in opts.items())
        r.add(f"py.magneton.{key}", f"Magneton loads ({title})", "pass" if rc == 0 else "fail",
              when + (f": {words}" if words else "") if rc == 0 else "it stops while loading",
              text.strip()[-600:], "Correct the version under Magneton, or choose the built-in one.")


# ---------------------------------------------------------------------------- estimate

def debug_run(cfg: dict) -> bool:
    return bool((cfg.get("ns3_log") or {}).get("on"))


def emit1s(cfg: dict) -> bool:
    return str((cfg.get("sim_flags") or {}).get("emit1s") or "0") not in ("0", "False", "false")


def big_log(cfg: dict) -> bool:
    """Can the ns-3 log of a case reach its limit?  Level names print little without packets."""
    return debug_run(cfg) and (cfg.get("fidelity") != "low" or "**" in str(cfg["ns3_log"].get("components"))
                               or any(c.get("fidelity") == "high" for c in cfg.get("custom_cases") or []))


def measured(debug: bool = False) -> list[tuple[dict, float, int]]:
    """(row, ratio of real to estimated seconds, kept bytes) of every finished case of this machine with the release build, or
    with the ns-3 debug build.  Where a case keeps fewer or more files than usual (the first dashboard, the ns-3 log, per-second
    files) its size does not count (0)."""
    est, out = runner("launch").est_seconds, []
    for d in EXP.iterdir() if EXP.is_dir() else ():
        cfg = load_json(d / "experiment.json")
        if debug_run(cfg) != debug:
            continue
        usual = cfg.get("version") == 2 and not debug and not emit1s(cfg)
        for x in X.cases_of(d):
            st = X.cached(d / "cases" / x["case_id"] / "status.json", X._brief)
            if st and st["state"] == "done" and st["stages_s"].get("sim"):
                real = sum(v for v in st["stages_s"].values() if isinstance(v, (int, float)))
                out.append((x, real / max(1e-6, est(x)), (st.get("case_bytes") or 0) if usual else 0))
    return out


def estimate(e: Exp) -> tuple[dict, dict[str, float]]:
    return cost(e.cfg, e.todo, e.jobs)


def cost(cfg: dict, todo: list[dict], jobs: int) -> tuple[dict, dict[str, float]]:
    """({cases, seconds_serial, seconds_wall, jobs, basis, disk_mb}, seconds per case).  launch.py's model is corrected with
    finished cases: of the same network and a similar simulated time first, then of the same network, set and fidelity."""
    plain, note = measured(), ""
    model, seen = runner("launch").est_seconds, measured(True) if debug_run(cfg) else plain
    if debug_run(cfg) and not seen:
        seen, note = plain, " (times of the release build; the debug build with its log takes several times longer)"
    sec, used, ratios = {}, Counter(), defaultdict(list)

    def kinds(x):       # most similar first
        return [("the same network and a similar simulated time", x["topo_file"], x["fidelity"],
                 round(math.log2(float(x["sim_hours"])))), ("the same network", x["topo_file"], x["fidelity"]),
                ("the same set", x["set"], x["fidelity"]),
                ("the same fidelity", "", x["fidelity"])]
    for x, ratio, _ in seen:
        for k in kinds(x):
            ratios[k].append(ratio)
    for x in todo:
        k = next((k for k in kinds(x) if k in ratios), None)
        f = statistics.median(ratios[k]) if k else 1.0
        why = f"{x['fidelity']} fidelity, " + (
            f"launch.py's model times {f:.2f}: the median of {count(len(ratios[k]), 'finished case')} of {k[0]} here" if k else
            "no finished case of this kind here: launch.py's model, measured on another machine")
        sec[x["case_id"]] = model(x) * f
        used[why] += 1
    keep = str(todo[0].get("keep_insight")) if todo else ""
    kept = [b / day_sites(x) for x, _, b in plain if b and str(x.get("keep_insight")) == keep]
    per = statistics.median(kept) if len(kept) >= 3 else KEPT_PER_SITE + INSIGHT_PER_SITE * (keep == "1")
    per += KEPT_1S * 24 * emit1s(cfg)
    logs = LOG_KEPT * len(todo) * big_log(cfg)
    return {"cases": len(todo), "seconds_serial": round(sum(sec.values())), "seconds_wall": round(busy(sec.values(), jobs)),
            "jobs": jobs,
            "basis": "; ".join(f"{count(n, 'case')}: {w}" for w, n in used.most_common()) + note if used else "nothing to run",
            "disk_mb": round((sum(day_sites(x) * per for x in todo) + logs) / 1e6, 1)}, sec


def time_limit(cfg: dict, x: dict) -> float:
    """Seconds after which the runner stops a case (launch.timeout_for with the environment of experiments.run)."""
    return max(float(cfg.get("timeout_min") or 7200), TIMEOUT_FACTOR * runner("launch").est_seconds(x))


def check_estimate(r: Report, e: Exp, est: dict, sec: dict[str, float]) -> None:
    r.section("Estimate")
    r.add("run.time", "Run time", "info", f"{count(est['cases'], 'case')}: about {dur(est['seconds_wall'])} with "
          f"{count(est['jobs'], 'parallel case')}, {dur(est['seconds_serial'])} of work, {est['disk_mb']:.0f} MB kept", est["basis"])
    both = [(x["case_id"], sec[x["case_id"]], time_limit(e.cfg, x)) for x in e.todo]
    tight = sorted(((s / lim, f"{c}: about {dur(s)}, stopped after {dur(lim)}") for c, s, lim in both if s > 0.7 * lim),
                   reverse=True)
    limits = sorted({lim for _, _, lim in both})
    r.add("run.limit", "Every case fits into its time limit", "warn" if tight else "pass",
          f"{count(len(tight), 'case')} may be stopped before the end and would lose all results" if tight else
          "nothing to run" if not limits else f"a case is stopped after {dur(limits[0])}"
          + (f" to {dur(limits[-1])}" if limits[-1] > limits[0] else ""), [s for _, s in tight],
          "Raise \"Smallest time limit per case\" beside the Run button.")


# ---------------------------------------------------------------------------- estimate of settings that are no experiment yet

def rows_of(cfg: dict) -> list[dict]:
    """The case rows that the stage "cases" would make of a config, as far as the cost model needs them.  Automatic scenarios
    that find no target later are in the list."""
    from . import topo
    a, sites = cfg["args"], {f"{s['id']}/{i['name']}": i["sites"] for s in topo.catalogue() for i in s["items"]}
    seeds, out = a.get("seeds") or 1, {}
    for t in cfg["topos"]:
        path = f"unified_sim/topology/sets/{t}.json"
        n = sites.get(t) or len(load_json(CODE / path).get("devices") or [])
        for k in range(len(seeds) if isinstance(seeds, list) else seeds):
            def add(fid: str, tag: str):
                cid = f"{t}/{fid}/{tag}" + (f"_s{k + 1}" if k else "")
                out[cid] = {"case_id": cid, "set": t.split("/")[0], "topo": t.split("/")[1], "topo_file": path, "n_sites": n,
                            "fidelity": fid, "sim_hours": a.get("sim_hours", 24.0), "orig_layer": int(cfg["orig_layer"]),
                            "rate_scale": a.get("rate_scale", 1000.0) if fid == "high" else "",
                            "keep_insight": int(cfg["keep_insight"]), "seed": k}
            for fid in ("low", "high") if cfg["fidelity"] == "both" else (cfg["fidelity"],):
                for tag in ("BASE", *cfg["scenarios"]):
                    add(fid, tag)
            for c in cfg["custom_cases"]:
                if c["topo"] == t:
                    add(c["fidelity"], "BASE")      # its no-fault twin; the same id as above is the same case
                    add(c["fidelity"], c["tag"])
    return list(out.values())


def busy(times, jobs: int) -> float:
    """Seconds until all are done when "jobs" run at a time and the longest start first, as launch.py does it."""
    slots = [0.0] * max(1, jobs)
    for s in sorted(times, reverse=True):
        heapq.heappush(slots, heapq.heappop(slots) + s)
    return max(slots)


def prepare_seconds(cfg: dict, rows: list[dict]) -> float:
    """Rough time of the stages cases and check: for every network and seed four runs of 15 simulated minutes and one for each
    scenario whose values are drawn, with the times of this machine's probes where there are some."""
    import prepare_cases
    known = {}
    for p in (CACHE / "probe").glob("[!.]*/probe.json"):
        x = X.cached(p, X._json) or {}
        known.setdefault((x.get("set"), x.get("name")), x.get("seconds"))
    nets = {(x["set"], x["topo"], x["seed"]): float(x["n_sites"]) for x in rows}
    drawn = [f["id"] for c in cfg["custom_cases"] for f in c["faults"]] + cfg["scenarios"]
    runs = 4 + sum(x in prepare_cases.DRAWN for x in drawn)
    one = []
    for (s, t, _), n in nets.items():
        guess = (RUN_15[0] * n + RUN_15[1] * n * n) * (1 + n / CHAINS * s.startswith("generator_orig"))
        one.append(4 + runs * (known.get((s, t)) or guess))
    return 8 + busy(one, min(8, int(cfg["jobs"]))) + 0.01 * sum({(s, t): n for (s, t, _), n in nets.items()}.values())


@route("POST", "experiments/estimate")
def post_estimate(rq: Req) -> dict:
    """Cost of an experiment before it exists: the body of POST experiments, checked in the same way.  Nothing is written."""
    cfg = X.clean_config({**rq.body, "name": rq.body.get("name") or "estimate"})
    rows = rows_of(cfg)
    est, sec = cost(cfg, rows, int(cfg["jobs"]))
    notes = ["Automatic scenarios without a fitting target on a network are left out later, so the list can be shorter."] \
        if cfg["scenarios"] else []
    slow = max(rows, key=lambda x: sec[x["case_id"]])
    if sec[slow["case_id"]] > 0.7 * time_limit(cfg, slow):
        notes.append(f"The longest case needs about {dur(sec[slow['case_id']])} and is stopped after "
                     f"{dur(time_limit(cfg, slow))}: raise \"Smallest time limit per case\".")
    if debug_run(cfg):
        notes.append("The ns-3 debug build is several times slower"
                     + (f"; each case keeps up to {LOG_KEPT / 1e6:.1f} MB of log." if big_log(cfg) else "."))
    if emit1s(cfg):
        notes.append("Per-second files are the largest part of the kept data.")
    a = cfg["algorithm"]
    if a["auto"] and (a["version"] != "builtin" or a["options"]):
        notes.append("The Magneton run after the simulation is not included.")
    return {"cases": est["cases"], "networks": len(cfg["topos"]), "prepare_s": round(prepare_seconds(cfg, rows)),
            "work_s": est["seconds_serial"], "wall_s": est["seconds_wall"], "jobs": est["jobs"], "disk_mb": est["disk_mb"],
            "basis": est["basis"], "notes": notes}


# ---------------------------------------------------------------------------- settings, inputs, commands

def dig(o, path: str):
    for k in path.split("."):
        o = o.get(k) if isinstance(o, dict) else None
    return o


def same(a, b) -> bool:
    def norm(v):
        v = {True: 1, False: 0}.get(v, v) if isinstance(v, bool) else "" if v is None else v
        try:
            return float(v)
        except (TypeError, ValueError):
            return str(v)
    return norm(a) == norm(b)


#: start of an argument's ``source`` in arguments.json (where its default is defined) -> what the page calls it
SOURCES = (("make_cases.py", "runner rule"), ("run_case.py", "runner rule"), ("launch.py", "runner rule"),
           ("mw-unified.cc", "simulator default"), ("magneton.py", "Magneton default"))


def some(values) -> str:
    """Different values as one text, the first six of them."""
    got = list(dict.fromkeys(str(v) for v in values if v not in (None, "")))
    return ", ".join(got[:6]) + (f" and {len(got) - 6} more" if len(got) > 6 else "")


def effective(e: Exp) -> dict[str, tuple]:
    """key -> (value, default, changed) of the settings whose default is a rule of the runner or the build."""
    from . import catalog
    mc, cfg, out = runner("make_cases"), e.cfg, {}
    real = cfg.get("model", "realism") == "realism"
    n = (cfg.get("args") or {}).get("seeds") or 1
    n = len(n) if isinstance(n, list) else int(n)
    nets = list(dict.fromkeys((x["set"], x["topo"]) for x in e.rows))
    seeds = {k: [str(mc.topo_seed(*k) + i) for i in range(n)] for k in nets}
    odd = any(x["seed"] not in seeds[x["set"], x["topo"]] for x in e.rows)
    by_rule = "one per network, made from its name" + (f", and the next {n - 1}" if n > 1 else "")
    out["seed"] = (by_rule if len(nets) > 1 and not odd else some(x["seed"] for x in e.rows),
                   by_rule if len(nets) > 1 else some(seeds[nets[0]]) if nets else None, odd)
    pops = {k: mc.calib_for(*k, mc.net_e_calib_on(real, CODE))[0] for k in nets}
    out["calib"] = (some(x["calib_pop"] for x in e.rows), some(pops.values()),
                    any(x["calib_pop"] != pops[x["set"], x["topo"]] for x in e.rows))
    build = catalog.simulator()["default_skip"]
    own = str(cfg.get("realism_skip") or "")
    off, usual = ({i for i in text.split(",") if i and i != "none"} for text in (own or build, build))
    on = [i for i in build.split(",") if i in usual - off]
    text = ", ".join(i for i in (own or build).split(",") if i) or "none"
    out["realism_skip"] = (text + (f" ({' and '.join(on)} {'is' if len(on) == 1 else 'are'} on)" if on else ""),
                           f"{build.replace(',', ', ') or 'none'} (list of this build)", off != usual)
    starts = {x["start_epoch"]: X.utc_text(float(x["start_epoch"]) + 43200) for x in e.rows}
    out["win_start_utc"] = (some(x["win_start_utc"] for x in e.rows), some(starts.values()),
                            any(x["win_start_utc"] != starts[x["start_epoch"]] for x in e.rows))
    log = cfg.get("ns3_log") or {}
    for k, at, rule in (("ns3_log_from", "from_s", "60 s before the first fault"),
                        ("ns3_log_to", "to_s", "300 s after the start of the first fault")):
        out[k] = (rule if log.get(at) is None else clock(log[at]), rule, log.get(at) is not None)
    return out


def settings(e: Exp) -> list[dict]:
    """Every argument that applies, with its value, its default and where the value comes from."""
    args, out, cfg, ruled = X.arguments(), [], e.cfg, effective(e)
    column = ("sim_hours", "start_epoch", "background", "fault_t0", "fault_t1", "win_hours", "win_baseline_hours", "rate_scale",
              "keep_insight", "fidelity")         # columns of cases.csv with the name of their argument

    def value(k: str):
        a = args.get(k) or {}
        if k in column:
            got = some(x.get(k) for x in e.rows)
            return "both" if k == "fidelity" and "," in got else got or None
        if k == "seeds":
            return max(Counter((x["set"], x["topo"], x["fidelity"]) for x in e.rows if not x["faults"]).values(), default=1)
        v = dig(cfg, a.get("path") or k)
        return a.get("default") if v is None and k not in cfg else cfg.get(k) if v is None else v

    for k, a in args.items():
        if any(not any(same(value(c), x) for x in ok) for c, ok in (a.get("only_if") or {}).items()):
            continue
        v, d, src = value(k), a.get("default"), str(a.get("source") or "")
        given = dig(cfg, a.get("path") or k)
        d = max(1, cpus() // 2) if k == "jobs" else d
        v = d if v is None else v
        changed = not same(v, d) if d is not None else given is not None
        if k in ruled:
            v, d, changed = ruled[k]
        if changed:
            source = "form" if given is not None else "case list"
        else:
            source = next((name for start, name in SOURCES if src.startswith(start)), "dashboard default")
            source += f" ({src})" if source != "dashboard default" else ""
        out.append({"group": a.get("group_title") or a.get("group") or "", "key": k, "label": a.get("label") or k, "value": v,
                    "default": d, "changed": changed, "unit": a.get("unit") or "", "source": source, "help": a.get("help") or ""})
    if not args:        # the catalogue file is missing: at least what the case list says
        out += [{"group": "Case list", "key": k, "label": k, "value": value(k), "default": X.CASE_ARGS.get(k, [None] * 4)[3],
                 "changed": False, "unit": "", "source": "case list", "help": ""} for k in column]
    out += fault_settings(e) + model_settings(e)
    fixed = load_json(APP / "catalog/arguments.json").get("fixed") or {}
    out += [{"group": "Set by the runner and the dashboard", "key": f"{prog} {k}", "label": f"{prog}: {k}", "value": None,
             "default": None, "changed": False, "unit": "", "source": "fixed", "help": text}
            for prog, m in fixed.items() if isinstance(m, dict) for k, text in m.items()]
    return out


def fault_settings(e: Exp) -> list[dict]:
    """The parameters of the planned faults, one line per scenario and parameter."""
    vals: dict[tuple, Counter] = defaultdict(Counter)
    for x in e.faulty:
        auto = not x.get("target_why", "").startswith(("placed in", "edited in"))
        for t in e.truth(x):
            for k, v in (t["params"] or {}).items():
                vals[(t["id"], k)][(str(v) if v is not None else None, auto)] += 1
    texts, out = load_json(APP / "catalog/arguments.json").get("scenarios") or {}, []
    for (fid, k), c in sorted(vals.items()):
        d = ((X.registry().get(fid) or {}).get("params") or {}).get(k, (None, []))[0]
        text = ((texts.get(fid) or {}).get("params") or {}).get(k) or {}
        shown = list(dict.fromkeys(v for v, _ in c))
        changed = any(v is not None and not same(v, d) for v in shown)
        out.append({"group": "Fault parameters", "key": f"{fid}.{k}", "label": f"{LABELS.get(fid, fid)} {k}",
                    "value": ", ".join(v if v is not None else "drawn by the simulator" for v in shown[:8]), "default": d,
                    "changed": changed, "unit": text.get("unit") or "",
                    "source": "calibration (drawn in the run)" if shown == [None] else "simulator default" if not changed else
                    "runner rule (make_cases.py)" if all(auto for _, auto in c) else "form", "help": text.get("help") or ""})
    return out


def model_settings(e: Exp) -> list[dict]:
    """Constants of the radio and traffic model for which the calibration has no value (the simulator's manifest says so)."""
    out, seen = [], set()
    for x in e.rows:
        if x["calib_pop"] in seen:
            continue
        seen.add(x["calib_pop"])
        try:
            c = load_json(e.net(x).dir / "manifest.json").get("calib") or {}
        except (Bad, OSError, KeyError, ValueError):
            continue
        group, keys = f"Model constants, calibration {x['calib_pop']}", c.get("from_calib") or []
        out.append({"group": group, "key": "from_calib", "label": "Keys taken from the calibration", "value": len(keys),
                    "default": None, "changed": False, "unit": "keys", "source": "calibration", "help": ", ".join(keys)})
        out += [{"group": group, "key": f["key"], "label": f["key"], "value": f.get("value"), "default": f.get("value"),
                 "changed": False, "unit": "", "source": "simulator default", "help": f.get("source") or ""}
                for f in c.get("used_fallbacks") or [] if isinstance(f, dict) and f.get("key")]
    return out


def inputs(e: Exp) -> list[dict]:
    """Every file the run reads, with the root and path that open it in the viewer (DESIGN.md 4.8)."""
    from .files import IMAGE
    out, seen = [], set()

    def add(p: Path, role: str, title: str, used: str) -> None:
        p = Path(p)
        if p in seen or not p.is_file():
            return
        seen.add(p)
        root, path = next(((n, p.relative_to(d).as_posix()) for n, d in (
            (f"exp:{e.work.name}", e.work), ("code", CODE), *((f"algo:{v.name}", v) for v in ALGOS.glob("*/")),
            *IMAGE.items())
            if d in p.parents), (None, str(p)))
        st = p.stat()
        out.append({"role": role, "title": title, "root": root, "path": path, "size": st.st_size, "md5": md5_file(p),
                    "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(st.st_mtime)), "used_by": used})
    add(e.work / "experiment.json", "settings", "Settings of the experiment", "simulator script, runner")
    add(e.work / "cases.csv", "case list", "One row per case", "runner")
    add(e.work / "sim.sh", "program", "Starts the simulator for this experiment", "runner")
    for x in e.rows:
        add(CODE / x["topo_file"], "network", f"{x['set']}/{x['topo']}", "simulator")
    for x in e.rows:
        add(Path(x["calib_file"]), "calibration", f"{x['calib_pop']}, alarm keys as in the catalogue", "simulator")
        add(CODE / f"unified_sim/calib/calib_{x['calib_pop']}.json", "calibration",
            f"{x['calib_pop']}, as measured (the file above is made from it)", "calib_keys.py")
    orig = any(str(x.get("orig_layer")) == "1" for x in e.rows)
    for role, title, pats, used, only in CODE_FILES:
        if only == "orig_layer" and not orig or only == "validate" and e.cfg.get("validate") == "off":
            continue
        for pat in pats:
            for p in sorted(CODE.glob(pat)):
                add(p, role, title, used)
    from .algorithms import ABOUT
    for rel, title in ABOUT.items():
        add(CODE / rel, "Magneton data" if rel.endswith(".json") else "program", title, "Magneton")
    v = (e.cfg.get("algorithm") or {}).get("version") or "builtin"
    if v != "builtin":
        for p in sorted((ALGOS / v / "code").rglob("*")):
            if p.suffix in (".py", ".json") and "/tests/" not in p.as_posix():
                add(p, "Magneton version", v, "Magneton after the run")
    log = debug_run(e.cfg)
    add(Path(BINARY_DEBUG if log else BINARY), "simulator", "The simulator program", "runner")
    add(APP / "sim_wrap.py", "program", "Adds the experiment's options, the live trace and the PM files", "simulator script")
    for p in sorted(Path(f"{NS3_DEBUG if log else NS3}/build/lib").glob("libns3*.so")):
        add(p, "library", "ns-3 library", "simulator")
    return out


def shown_script(e: Exp) -> str:
    """The simulator commands as a shell script for the unpacked archive of input files."""
    import sim_wrap
    lines = ["#!/bin/sh", f"# Simulator commands of the experiment {e.work.name}, one per case, for the files of this archive "
             "(x86-64 Linux).", "# Results come into out/<case>.",
             'cd "$(dirname "$0")" || exit 1', "chmod +x bin/*",
             f"export LD_LIBRARY_PATH=$PWD/{'ns3-debug' if debug_run(e.cfg) else 'ns3'}/build/lib"]
    lines += [f"export NS_LOG={shlex.quote(sim_wrap.ns_log(e.cfg))}"] if debug_run(e.cfg) else []
    for c in commands(e):
        out = f"out/{c['case_id'].replace('/', '__')}"
        args = [f"--outDir={out}" if a.startswith("--outDir=") else a for a in c["args"]]
        lines += ["", f"# {c['case_id']}", f"mkdir -p {out}", " ".join(shlex.quote(a) for a in [c["program"], *args])]
    text = "\n".join(lines) + "\n"
    for old, new in ((f"{e.work}/", "experiment/"), (f"{CODE}/", "code/"), (f"{Path(BINARY).parent}/", "bin/")):
        text = text.replace(old, new)
    return text


@route("GET", "exp/{name}/inputs")
def get_inputs(rq: Req):
    """Every input file of the run as they are now, MD5SUMS.txt and commands.sh, in one archive."""
    from .files import root_dir
    from .http import TarFiles
    d = need(rq.p["name"])
    e = Exp(d)
    if not e.rows:
        raise Bad("the case list is not ready; the log of the stage 'cases' says why")
    members, sums = [], []
    for i in inputs(e):
        if i["root"]:
            name = f"{'experiment' if i['root'].startswith('exp:') else i['root'].replace(':', '_')}/{i['path']}"
            members.append((root_dir(i["root"]) / i["path"], name))
            sums.append(f"{i['md5']}  {name}")
    return TarFiles(f"{d.name}_inputs", members, [("MD5SUMS.txt", "\n".join(sums) + "\n"), ("commands.sh", shown_script(e))])


def commands(e: Exp) -> list[dict]:
    """The simulator command of every case: the options sim_wrap.py adds, then those of run_case.py in its order."""
    try:
        sys.path.append(str(APP)) if str(APP) not in sys.path else None
        import sim_wrap
        extra = sim_wrap.options(e.cfg)
    except (ImportError, SystemExit) as err:
        print(f"       the options of sim_wrap.py are not known: {err}", flush=True)
        extra = []
    prog = BINARY_DEBUG if debug_run(e.cfg) else BINARY
    skip = e.cfg.get("realism_skip") or ""
    return [{"case_id": x["case_id"], "program": prog, "args": [*extra, *runner_args(e.work, x, skip)]} for x in e.rows]


def runner_args(work: Path, c: dict, batch_skip: str = "") -> list[str]:
    """The simulator arguments of run_case.py for one row of cases.csv."""
    out = [f"--topo={CODE / c['topo_file']}", f"--calib={c['calib_file']}", f"--alarmCatalog={CATALOG}",
           f"--fidelity={c['fidelity']}", f"--simHours={c['sim_hours']}", f"--seed={c['seed']}",
           f"--background={c['background']}", f"--startEpoch={c['start_epoch']}",
           f"--outDir={work / 'tmp' / c['case_id'].replace('/', '__') / 'bundle'}"]
    if c["fidelity"] == "high" and c.get("rate_scale"):
        out.append(f"--rateScale={c['rate_scale']}")
    if c["faults"]:
        out.append("--faults=" + c["faults"])
    if str(c.get("orig_layer") or "0") == "1":
        out.append("--emitOrigState=1")
    skip = sorted({x.strip() for x in (batch_skip + "," + str(c.get("realism_skip") or "")).split(",") if x.strip()})
    return out + (["--realismSkip=" + ",".join(skip)] if skip else [])


# ---------------------------------------------------------------------------- the stage

def guarded(r: Report, what: str, fn, *args):
    """fn(*args).  One broken part must not hide the others, so an error becomes a warning of the check."""
    try:
        return fn(*args)
    except Exception as x:  # noqa: BLE001
        traceback.print_exc()
        r.add(f"error.{fn.__name__}", f"This part of the check stopped: {what}", "warn", f"{type(x).__name__}: {x}", "",
              "The other checks are valid. The log of the stage 'check' names the place in the program.")
        return []


def check(work: Path) -> dict:
    t0, r, e = time.time(), Report(), Exp(work)
    print(f"Check of {work.name}: {count(len(e.rows), 'case')}, {count(len(e.todo), 'case')} to run, "
          f"{count(e.jobs, 'parallel case')}, {time.strftime('%Y-%m-%d %H:%M:%S')} UTC", flush=True)
    out = {"created": None, "verdict": "blocked", "counts": {}, "checks": r.checks, "settings": [],
           "inputs": [], "commands": [], "estimate": None, "cases_md5": md5_file(work / "cases.csv")}
    if not e.rows:
        r.section("Cases and faults")
        r.add("case.list", "The case list", "fail", "there is none", X._last_line(work / "logs/stage_cases.log"),
              "Read the log of the stage 'cases', correct the settings and create the experiment again.")
    else:
        est, sec = estimate(e)
        for what, fn, *extra in (("simulator", check_simulator), ("networks", check_networks), ("calibration", check_calibration),
                                 ("cases and faults", check_cases), ("times", check_times), ("this machine", check_machine, est),
                                 ("high fidelity", check_high, sec), ("programs", check_programs),
                                 ("estimate", check_estimate, est, sec)):
            guarded(r, what, fn, r, e, *extra)
        out.update(estimate=est, settings=guarded(r, "list of settings", settings, e),
                   inputs=guarded(r, "list of input files", inputs, e), commands=guarded(r, "list of commands", commands, e))
        print(f"\n{len(out['settings'])} settings ({sum(s['changed'] for s in out['settings'])} changed), {len(out['inputs'])} "
              f"input files, {len(out['commands'])} simulator commands; the first one:", flush=True)
        for c in out["commands"][:1]:
            print("$ " + " ".join([c["program"], *c["args"]]), flush=True)
    n = Counter(c["status"] for c in r.checks)
    out["counts"] = {k: n[k] for k in ("pass", "warn", "fail", "info")}
    out["verdict"] = "blocked" if n["fail"] else "warnings" if n["warn"] else "ready"
    out["created"] = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"\nResult: {out['verdict']} ({n['pass']} passed, {n['warn']} warnings, {n['fail']} failed, {n['info']} notes) after "
          f"{time.time() - t0:.0f} s", flush=True)
    return out


@route("POST", "exp/{name}/try-fault")
def try_fault(rq: Req) -> dict:
    """15-minute run with other faults for the case ``from``, with this experiment's simulator options, seed and calibration
    (POST topology/try-fault is the same without an experiment)."""
    d, b = X.posted(rq), rq.body
    row = next((x for x in X.cases_of(d) if x["case_id"] == b.get("from")), None)
    faults = str(b.get("faults") or "").strip()
    if row is None:
        raise Bad(f"unknown case {b.get('from')!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.:;=@,#+*-]+", faults):
        raise Bad("give a fault string such as P-1:11-12:depth_db=40@50400:61200")
    import prepare_cases as P
    t = time.time()
    rc, msg, truth = P.simulate(d, row, P.moved(faults))
    specs = [x for x in faults.split(",") if x]
    for s in specs:
        msg = msg.replace(f"'{P.moved(s)}'", f"'{s}'")
    what = "the fault" if len(specs) == 1 else f"all {len(specs)} faults"
    return {"ok": rc == 0, "rc": rc, "message": msg if rc else f"The simulator accepts {what}.", "text": msg,
            "seconds": round(time.time() - t, 1),
            "truth": [P.truth_of(s, row, e) for s, e in zip(specs, truth)] if rc == 0 else []}


@route("POST", "exp/{name}/check")
def start_check(rq: Req) -> dict:
    d = X.posted(rq)
    if rq.body.get("faults"):       # what this address meant in version 1
        return try_fault(rq)
    s, cmd, env, cwd = X.check_stage(d)
    X.start(d, s, cmd, env, cwd)
    return {"ok": True}


@route("GET", "exp/{name}/check")
def get_check(rq: Req) -> dict:
    """preflight.json; ``stale`` when the case list changed since.  Without a check all fields are empty."""
    d = need(rq.p["name"])
    c = X.cached(d / "preflight.json", X._json)
    if c is None:
        return {"created": None, "verdict": None, "counts": None, "checks": [], "settings": [], "inputs": [], "commands": [],
                "estimate": None, "stale": False}
    return {**c, "stale": c.get("cases_md5") != X.cached(d / "cases.csv", md5_file)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True)
    work = Path(ap.parse_args().work).resolve()
    write_json(work / "preflight.json", check(work))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
