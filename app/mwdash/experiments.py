"""Experiments: settings, case list and background stages (DESIGN.md section 4.3).

An experiment is a runner work folder.  A stage is a background process in its own process group with its log in
logs/stage_<stage>.log.  stages.json keeps what ran and what is queued behind the running stage; a watcher thread writes
the result and starts the next one.  Folders of version 1 (no "version" in experiment.json) are read as they are.

Other modules use: start, running, stages, cases_of, case_state, stage_env, registry, sim_options, check_flag, clean_config.
"""
from __future__ import annotations

import calendar
import csv
import functools
import importlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import config
from .config import (APP, BINARY, BINARY_DEBUG, CODE, EXP, FAULT_TIME, LABELS, NAME, NEW_IDS, NS3, PY, RUNNER, SETS, TOKEN,
                     TRASH, Bad, exp_dir, load_json, md5_file, need, read_csv, write_json)
from .http import Req, route

STAGES = ("cases", "check", "run", "magneton", "dataset", "report")
EDITABLE = ("case_id", "faults", "fidelity", "rate_scale", "sim_hours", "seed", "background", "start_epoch", "calib_pop",
            "win_start_utc", "win_hours", "win_baseline_hours", "keep_insight", "realism_skip")
#: simulator options that the runner fills in itself; the others can be set per experiment (sim_flags)
RUNNER_FLAGS = {"topo", "calib", "faults", "fidelity", "simHours", "startEpoch", "seed", "background", "outDir",
                "emitOrigState", "rateScale", "alarmCatalog", "legacy", "realismSkip"}
#: arguments that become columns of cases.csv: key -> (type, smallest, largest, value of runner/make_cases.py)
CASE_ARGS = {"sim_hours": (float, 0.25, 744, 24.0), "start_epoch": (int, 0, 4102444800, 1893888000),
             "background": (int, 0, 1, 1), "seed": (int, 0, 2**53, None), "fault_t0": (float, 0, 744 * 3600, 50400),
             "fault_t1": (float, 0, 744 * 3600, 61200), "win_hours": (float, 0.25, 744, 6.0),
             "win_baseline_hours": (float, 0, 744, 12.0), "rate_scale": (float, 0.001, 1e9, 1000.0)}
CHOICES = {"model": ("realism", "batch2"), "fidelity": ("low", "high", "both"), "validate": ("fail", "warn", "off"),
           "p14_kind": ("rain", "temp", "storm", "mains")}
#: shape of one fault in a fault string; the simulator decides what it means
ONE_FAULT = re.compile(r"[PN]-\d+:[^@,]+@\d+(\.\d+)?(:\d+(\.\d+)?)?")
#: tags that make_cases.py and prepare_cases.py give
RESERVED = re.compile(r"(BASE|[PN]-\d+)(_s\d+)?")
ARMS = ("magneton", "magneton_insight")
#: Magneton runs that follow a simulation by themselves are called auto_<version>[_n]; the simulation stage has its own answer
AUTO, BUILTIN_RUN = "auto_", "built-in"
#: order of the runner's stages inside a case (run_case.py), for "what is this case doing now"
CASE_STAGES = ("sim", "writer", "validate", "orig_alarms", "translator", "translator_orig", "archive", "magneton")

LOCK = threading.RLock()
PROCS: dict[tuple[str, str], subprocess.Popen] = {}
STOPPED: set[tuple[str, str]] = set()
#: experiments whose processes are being ended, once for each request
STOPPING: list[str] = []
#: programs that write results into an experiment; they can be started by hand in the same folder
WRITERS = ("launch.py", "run_case.py")
WATCHER: list[threading.Thread] = []


# ---------------------------------------------------------------------------- what the simulator and the catalogue know

@functools.lru_cache(1)
def sim_source() -> str:
    return (CODE / "unified_sim/cc/mw-unified.cc").read_text(encoding="utf-8", errors="replace")


@functools.lru_cache(1)
def registry() -> dict[str, dict]:
    """Scenario id -> {text, targets, params: {name: (default, choices)}}, read from Registry() of the shipped source."""
    body = sim_source()
    body = body[body.index("ScenarioDef>& Registry()"):]
    body = body[:body.index("return reg;")]
    return {m.group(1): {"text": m.group(4), "targets": [t.strip()[3:].lower() for t in m.group(2).split("|")],
                         "params": {a: (b, c.split("|") if "|" in c else [])
                                    for a, b, c in re.findall(r'\{"(\w+)",\s*"([^"]*)",\s*"([^"]*)"\}', m.group(3))}}
            for m in re.finditer(r'\{"([PN]-\d+)",\s*([A-Z_ |]+?),\s*(\{.*?\}),\s*"([^"]*)"\}', body, re.S)}


@functools.lru_cache(1)
def sim_options() -> set[str]:
    return set(re.findall(r'cmd\.AddValue\("(\w+)"', sim_source())) - RUNNER_FLAGS


def arguments() -> dict[str, dict]:
    """key -> Arg of catalog/arguments.json with its group's id and title; {} while the file is missing."""
    a = cached(APP / "catalog/arguments.json", load_json) or {}
    groups = a if isinstance(a, list) else a.get("arguments") or a.get("groups") or []
    return {x["key"]: dict(x, group=g.get("id"), group_title=g.get("title")) for g in groups for x in g.get("args") or []}


# ---------------------------------------------------------------------------- files, remembered until they change

_CACHE: dict[tuple, tuple] = {}


def cached(p: Path | str, fn):
    """fn(p), computed again only when the file changed; None when it is missing.  A file that is being written (the
    runner does not write atomically) keeps its last good value.  Lists of thousands of cases pass texts: building Path
    objects would take most of the time."""
    key = (fn.__name__, str(p))
    try:
        st = os.stat(p)
    except OSError:
        _CACHE.pop(key, None)
        return None
    sig, old = (st.st_mtime_ns, st.st_size), _CACHE.get(key)
    if old and old[0] == sig:
        return old[1]
    try:
        val = fn(p)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error):
        return old[1] if old else None
    if len(_CACHE) > 50_000:
        _CACHE.clear()
    _CACHE[key] = (sig, val)
    return val


def _json(p: Path) -> dict:
    x = json.loads(Path(p).read_text(encoding="utf-8"))
    if not isinstance(x, dict):
        raise ValueError(f"{p} is no JSON object")
    return x


def cases_of(d: Path) -> list[dict]:
    """The rows of cases.csv (own copies), [] while there is no list."""
    return [dict(r) for r in cached(d / "cases.csv", read_csv) or []]


def _brief(p: Path) -> dict:
    """What the pages need of a case's status.json."""
    st = _json(p)
    return {"state": st.get("state") or "", "failed_stage": st.get("failed_stage"),
            "error": f"{st.get('failed_stage') or ''}: {str(st['error'])[-300:]}" if st.get("error") else "",
            "stages_s": st.get("stages_s") or {}, "started": st.get("started"), "finished": st.get("finished"),
            "case_bytes": (st.get("sizes_bytes") or {}).get("case_dir"),
            "ranks": {p: {a: (st.get(k) or {}).get(a, {}).get("rank") for a in ARMS if a in (st.get(k) or {})}
                      for p, k in (("window", "score"), ("onset", "score_onset"))},
            "universe": max([x.get("universe") or 0 for k in ("score", "score_onset")
                             for x in (st.get(k) or {}).values()], default=0) or None}


def case_state(d: Path, row: dict, active: bool) -> dict:
    """{state, stage, error, stages_s, ranks, ...} of one case.  States: waiting, running, done, failed, and interrupted
    for a case whose run was stopped or whose container ended.  active = the stage "run" is running."""
    b = cached(f"{d}/cases/{row['case_id']}/status.json", _brief)
    if b is None:
        return {"state": "waiting", "stage": None, "error": "", "stages_s": {}, "ranks": {"window": {}, "onset": {}},
                "universe": None, "started": None, "finished": None, "case_bytes": None}
    out = dict(b)
    out["stage"] = out.pop("failed_stage")
    if b["state"] == "running":
        out["stage"] = next((s for s in CASE_STAGES if s not in b["stages_s"] and applies(d, row, s)), "magneton")
        out["state"] = "running" if active else "interrupted"
    return out


def applies(d: Path, row: dict, stage: str) -> bool:
    if stage in ("orig_alarms", "translator_orig"):
        return str(row.get("orig_layer") or "0") == "1"
    if stage == "validate":
        return (cached(d / "experiment.json", _json) or {}).get("validate", "fail") != "off"
    return stage != "archive" or str(row.get("keep_insight")) == "1"


# ---------------------------------------------------------------------------- stages

def stage_env(d: Path) -> dict:
    """Environment of every stage: the experiment's simulator script, format check and realism steps."""
    cfg = load_json(d / "experiment.json")
    env = dict(os.environ, MWU_BINARY=str(d / "sim.sh"), MWU_NS3_DIR=NS3, MPLBACKEND="Agg", PYTHONUNBUFFERED="1",
               MWU_VALIDATE=cfg.get("validate", "fail"))
    env.pop("MWU_REALISM_SKIP", None)
    if cfg.get("realism_skip"):
        env["MWU_REALISM_SKIP"] = cfg["realism_skip"]
    return env


def running(d: Path) -> str | None:
    """The stage that is running for this experiment.  An ended one is recorded first, which starts the queued stage: without
    that an experiment would look idle between two stages until the watcher comes by."""
    with LOCK:
        if any(n == d.name and p.poll() is not None for (n, _), p in PROCS.items()):
            _reap(d)
        return next((s for (n, s), p in PROCS.items() if n == d.name and p.poll() is None), None)


def start(d: Path, stage: str, cmd: list[str], env_extra: dict | None = None, cwd: Path | None = None, then=()) -> None:
    """Start a stage now.  ``then`` is a list of (stage, cmd, env_extra, cwd) that follow when it ends well."""
    with LOCK:
        if running(d):
            raise Bad(f"stage '{running(d)}' is still running for this experiment; wait for it or stop it")
        free(d, WRITERS)
        tidy(d)
        st = {k: dict(v, state="interrupted") if v.get("state") == "running" else v
              for k, v in _stored(d).items() if v.get("state") != "queued"}
        for s, c, e, w in [(stage, cmd, env_extra, cwd), *then]:
            st.pop(s, None)
            st[s] = {"state": "queued", "cmd": [str(x) for x in c], "env": e or {}, "cwd": str(w or RUNNER)}
        _launch(d, st, stage)


def tidy(d: Path) -> None:
    """Remove what a cut-off stage left in <experiment>/tmp: scratch folders, and the bundles of unfinished cases.  A folder that
    a living process names stays, and so does live.jsonl, the replay of an interrupted case.  Half a dataset archive goes, too."""
    if not pids_of(d, ("build_dataset.py",)):
        for x in (d / "exports").glob(".*.part"):
            x.unlink(missing_ok=True)
    for x in (d / "tmp").glob("*/"):
        old = [x] if x.name.startswith(("magneton_", "preview_")) else [y for y in (x / "bundle", x / "insight") if y.is_dir()]
        if old and not pids_of(x):
            for y in old:
                shutil.rmtree(y, ignore_errors=True)


def tidy_all() -> None:
    """The same for every experiment, when the server starts."""
    for d in EXP.glob("*/"):
        with LOCK:
            if not running(d):
                tidy(d)


def _launch(d: Path, st: dict, stage: str) -> None:
    rec = st[stage]
    for x in ("logs", "tmp"):
        (d / x).mkdir(exist_ok=True)
    # written first: on a full disk no program starts
    st[stage] = {"state": "running", "started": time.strftime("%Y-%m-%d %H:%M:%S"), "t0": time.time()}
    write_json(d / "stages.json", st)
    with open(d / "logs" / f"stage_{stage}.log", "w", encoding="utf-8") as log:
        log.write("$ " + " ".join(rec["cmd"]) + "\n")
        log.flush()
        PROCS[(d.name, stage)] = subprocess.Popen(
            rec["cmd"], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=rec["cwd"],
            env=dict(stage_env(d), **rec["env"]), start_new_session=True)
    if not any(t.is_alive() for t in WATCHER):
        WATCHER[:] = [threading.Thread(target=_watch, daemon=True, name="stage watcher")]
        WATCHER[0].start()


def _watch() -> None:
    while True:
        time.sleep(0.5)
        with LOCK:
            try:
                for (name, _), p in list(PROCS.items()):
                    if p.poll() is not None:
                        _reap(EXP / name)
            except Exception:  # noqa: BLE001  (a full disk for example; the next round tries again)
                traceback.print_exc()
            if not PROCS:
                WATCHER.clear()
                return


def _stored(d: Path) -> dict:
    st = load_json(d / "stages.json")
    return {k: v for k, v in st.items() if isinstance(v, dict)} if isinstance(st, dict) else {}


def _reap(d: Path) -> dict:
    """stages.json after the result of every ended process is written into it; starts the queued stage.  Needs LOCK."""
    st = _stored(d)
    for (name, stage), p in list(PROCS.items()):
        if name != d.name or p.poll() is None:
            continue
        del PROCS[(name, stage)]
        rec = st.setdefault(stage, {})
        stopped = (name, stage) in STOPPED
        STOPPED.discard((name, stage))
        rec.update(state="stopped" if stopped else "done" if p.returncode == 0 else "failed", rc=p.returncode,
                   finished=time.strftime("%Y-%m-%d %H:%M:%S"), seconds=round(time.time() - rec.pop("t0", time.time()), 1))
        if rec["state"] == "failed":
            rec["error"] = _last_line(d / "logs" / f"stage_{stage}.log")
            if p.returncode < 0:
                _kill(pids_of(d), signal.SIGTERM)       # its cases would go on without the program that counts them
                rec["error"] = (f"the program was ended by signal {-p.returncode} ({signal.strsignal(-p.returncode)})"
                                + ("; often the memory was full: use fewer parallel cases" if p.returncode == -9 else "")
                                + f". Its last line: {rec['error'] or 'none'}")
        nxt = next((s for s, r in st.items() if r.get("state") == "queued"), None)
        if nxt and rec["state"] == "done":
            try:
                _launch(d, st, nxt)
                continue
            except OSError as e:
                st[nxt] = {"state": "failed", "error": f"{type(e).__name__}: {e}"}
        st = {k: v for k, v in st.items() if v.get("state") != "queued"}
        write_json(d / "stages.json", st)
    return st


def _last_line(p: Path) -> str:
    """The end of a failed stage's log: our programs and Python put the reason there."""
    try:
        with open(p, "rb") as f:
            f.seek(max(0, p.stat().st_size - 8000))
            lines = [x.strip() for x in f.read().decode("utf-8", "replace").splitlines() if x.strip()]
    except OSError:
        return ""
    return lines[-1][:700] if lines else ""


def stages(d: Path) -> dict:
    """Stage -> {state, started, finished, seconds, rc, error}.  A stage that the file calls running or queued without a
    process of this server was cut off by a restart of the container: interrupted."""
    with LOCK:
        st = _reap(d)
        live = {s for (n, s) in PROCS if n == d.name}
    return {s: {k: v for k, v in r.items() if k not in ("cmd", "env", "cwd", "t0")}
            | ({"state": "interrupted"} if r.get("state") == "running" and s not in live
               or r.get("state") == "queued" and not live else {}) for s, r in st.items()}


def free(d: Path, programs=WRITERS) -> None:
    """Refuse while the experiment is being stopped, or while one of these programs works in its folder without a stage."""
    if d.name in STOPPING:
        raise Bad("this experiment is being stopped; try again in a moment")
    if pids_of(d, programs):
        raise Bad("the runner works in this folder without the dashboard, for example started by hand; wait for it or press Stop")


def pids_of(d: Path, programs=()) -> list[int]:
    """Processes that name the experiment's folder on their command line: the runner starts every case in a process group
    of its own (``timeout``), so the stage's group alone would leave them running.  With ``programs`` only these Python files."""
    rx, out = re.compile(re.escape(str(d)) + r"(/|\s|$)"), []
    for p in Path("/proc").glob("[0-9]*"):
        try:
            args = (p / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        mine = int(p.name) != os.getpid() and any(rx.search(a) for a in args)
        if mine and (not programs or any(Path(a).name in programs for a in args)):
            out.append(int(p.name))
    return out


def _kill(pids, sig, group: bool = False) -> None:
    for pid in pids:
        try:
            (os.killpg if group else os.kill)(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def end_all(d: Path, procs=()) -> None:
    """End every process of an experiment, the process groups of the stages ``procs`` first; returns when they are gone."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        _kill([p.pid for p in procs if p.poll() is None], sig, group=True)
        _kill(pids_of(d), sig)
        end = time.time() + 10
        while any(p.poll() is None for p in procs) or pids_of(d):
            if time.time() > end:
                break
            time.sleep(0.1)
        else:
            return


# ---------------------------------------------------------------------------- settings

def number(v, key: str, kind=float, lo=None, hi=None):
    """v as a number of this kind between lo and hi; the error names the setting."""
    try:
        x = float("x" if isinstance(v, bool) else v)
        if not math.isfinite(x) or kind is int and x != int(x):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise Bad(f"{key}: {str(v)[:60]!r} is not a {'whole ' if kind is int else ''}number") from None
    if lo is not None and x < lo or hi is not None and x > hi:
        raise Bad(f"{key}: choose " + (f"{lo:.15g} or more" if hi is None else f"a value from {lo:.15g} to {hi:.15g}"))
    return kind(x)


def utc_text(v, key: str = "win_start_utc") -> str:
    """"2030-01-06 12:00" from that, from a browser's "2030-01-06T12:00" or from Unix seconds."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return time.strftime("%Y-%m-%d %H:%M", time.gmtime(number(v, key, float, 0, 253402300799)))      # to the year 9999
    s = str(v).strip().replace("T", " ")[:16]
    try:
        time.strptime(s, "%Y-%m-%d %H:%M")
    except ValueError:
        raise Bad(f"{key}: {v!r} is not a time; write it as 2030-01-06 12:00") from None
    return s


def epoch(v) -> int:
    """Unix seconds from a number or from a UTC text."""
    return int(v) if re.fullmatch(r"\d+(\.0*)?", str(v).strip()) else \
        calendar.timegm(time.strptime(utc_text(v, "start_epoch"), "%Y-%m-%d %H:%M"))


def runner_module(name: str):
    """A program of the runner as a module."""
    if str(RUNNER) not in sys.path:
        sys.path.append(str(RUNNER))
    return importlib.import_module(name)


def writer_styles() -> dict[str, str]:
    """Calibration population -> operator style of the Insight writer (runner/make_cases.py)."""
    return runner_module("make_cases").WRITER_STYLE


def yes(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def names(v, what: str) -> list[str]:
    v = v.split(",") if isinstance(v, str) else v or []
    if not isinstance(v, list):
        raise Bad(f"{what}: send a list")
    out = list(dict.fromkeys(str(x).strip() for x in v if str(x).strip()))
    for x in out:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", x) or ".." in x:
            raise Bad(f"{what}: bad value {x!r}")
    return out


def _index(p: Path) -> set[str]:
    return {Path(r["file"]).stem for r in read_csv(p)}


def known_topo(key: str) -> bool:
    """<set>/<name> is in the set's index.csv; a set of the attached folder is linked into the code tree first."""
    s, _, n = key.partition("/")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,120}", s):
        return False
    if not (SETS / s).exists() and (config.EXTRA / s / "index.csv").is_file():
        try:
            (SETS / s).symlink_to(config.EXTRA / s, target_is_directory=True)
        except OSError as e:
            if not (SETS / s).exists():         # else topo.py was faster
                raise Bad(f"the attached set '{s}' cannot be linked into {SETS} ({e.strerror}); the user of the container needs "
                          "write access there") from None
    return n in (cached(SETS / s / "index.csv", _index) or ())


def fault_string(f: dict) -> str:
    """The simulator's text of one fault {id, target, params, t0, t1}; names and values are checked, the meaning is the
    simulator's business (prepare_cases.py asks it)."""
    fid, target = str(f.get("id") or ""), str(f.get("target") or "").strip()
    reg = registry().get(fid)
    if reg is None:
        raise Bad(f"fault {fid!r}: choose a scenario of the list, for example P-1")
    if not re.fullmatch(r"\d+|\d+-\d+(#\d+)?|g:[A-Za-z0-9_.-]+", target):
        raise Bad(f"{LABELS.get(fid, fid)}: choose a target: a site number, a link such as 4-18 (or 4-18#1 for one "
                  f"carrier) or a group such as g:all; {target!r} is none of them")
    kv = []
    if not isinstance(f.get("params") or {}, dict):
        raise Bad(f"{LABELS.get(fid, fid)}: send the parameters as an object such as {{\"depth_db\": 40}}")
    for k, v in (f.get("params") or {}).items():
        v = ("true" if v else "false") if isinstance(v, bool) else "" if v is None else str(v).strip()
        if not v:
            continue
        if k not in reg["params"]:
            raise Bad(f"{LABELS.get(fid, fid)} has no parameter {k!r}; it has: {', '.join(reg['params']) or 'none'}")
        if not TOKEN.fullmatch(v):
            raise Bad(f"{LABELS.get(fid, fid)} {k}: bad value {v!r}")
        kv.append(f"{k}={v}")
    t0 = number(f.get("t0"), f"{LABELS.get(fid, fid)} start (seconds)", float, 0)
    t1 = None if f.get("t1") in (None, "") else number(f["t1"], f"{LABELS.get(fid, fid)} end (seconds)", float, 0)
    if t1 is not None and t1 <= t0:
        raise Bad(f"{LABELS.get(fid, fid)}: the end ({t1:g} s) must be after the start ({t0:g} s)")
    return f"{fid}:{target}" + (":" + ";".join(kv) if kv else "") + f"@{t0:.15g}" + (f":{t1:.15g}" if t1 is not None else "")


def fault_times(faults: str) -> tuple[str, str]:
    """(first start, last end) of a fault string as texts, '' where there is none."""
    t = re.findall(FAULT_TIME, faults)
    return min((a for a, _ in t), key=float, default=""), max((b for _, b in t if b), key=float, default="")


def parse_fault(spec: str) -> dict:
    """{id, target, params, t0, t1} of one fault text, the inverse of fault_string(); t1 is None without an end."""
    head, _, times = spec.strip().rpartition("@")
    parts, (t0, _, t1) = head.split(":"), times.partition(":")
    k = 3 if parts[1:2] == ["g"] else 2
    return {"id": parts[0], "target": ":".join(parts[1:k]), "t0": float(t0), "t1": float(t1) if t1 else None,
            "params": dict(x.split("=", 1) for x in ":".join(parts[k:]).split(";") if "=" in x)}


def check_flag(name: str, value) -> str:
    """The text of one simulator option for the command line, '' when it is left out.  The name, the characters and the range
    or the choices of arguments.json are checked."""
    v = str(int(value)) if isinstance(value, bool) else "" if value is None else str(value).strip()
    if not v:
        return ""
    if name not in sim_options() or not TOKEN.fullmatch(v):
        raise Bad(f"simulator option {name}={v[:60]!r} is not allowed")
    a = arguments().get(name) or {}
    label, ok = a.get("label") or name, [str(c["value"]) for c in a.get("choices") or []]
    if a.get("type") in ("number", "int"):
        x = number(v, label, int if a["type"] == "int" else float, a.get("min"), a.get("max"))
        return str(x) if a["type"] == "int" else v
    if a.get("type") == "bool":
        v, ok = {"true": "1", "false": "0"}.get(v.lower(), v), ["0", "1"]
    if ok and v not in ok:
        raise Bad(f"{label}: choose {' or '.join(ok)}")
    return v


def skip_ids(v) -> str:
    """The realism steps to switch off as the simulator's text "2.4,6.3"; "none" alone switches every step on."""
    from . import catalog
    ids = names(v, "realism steps to switch off")
    if ids == ["none"]:
        return "none"
    if "none" in ids:
        raise Bad("realism steps to switch off: 'none' means that every step is on, so it stands alone")
    known = {s["id"]: s["switchable"] for s in catalog.steps()}
    for x in ids:
        if not known.get(x):
            raise Bad(f"realism step {x} " + ("is always on and cannot be switched off" if x in known else
                                              "does not exist in this simulator"))
    return ",".join(ids)


def time_limit(v) -> int:
    """Smallest time limit of a case in seconds, in the range that the form shows."""
    a = arguments().get("timeout_min") or {}
    return number(v, "time limit per case (seconds)", int, a.get("min", 60), a.get("max", 30 * 86400))


def objects(v, what: str) -> list[dict]:
    if not isinstance(v or [], list) or any(not isinstance(x, dict) for x in v or []):
        raise Bad(f"{what}: send a list of objects")
    return v or []


def placed(q: dict) -> dict:
    """The config with every value of ``args`` at the place that arguments.json names (``path``), so {"args": {"vpnShare":
    0.2}} means the same as {"sim_flags": {"vpnShare": 0.2}}."""
    q = {k: dict(v) if isinstance(v, dict) else v for k, v in q.items()}
    for k in ("args", "sim_flags", "ns3_log", "algorithm"):
        if not isinstance(q.setdefault(k, {}) or {}, dict):
            raise Bad(f"{k}: send an object")
        q[k] = q[k] or {}
    for k in (*CASE_ARGS, "seeds", "calib", "win_start_utc"):       # version 1 sent rate_scale next to the name
        if k in q:
            q["args"].setdefault(k, q.pop(k))
    known = arguments()
    for k, v in list(q["args"].items()):
        path = (known.get(k) or {}).get("path") or ("sim_flags." if k in sim_options() else "" if k in CHOICES else "args.") + k
        if not path.startswith("args."):
            o, (*head, last) = q, path.split(".")
            for x in head:
                o[x] = o = dict(o.get(x) or {})
            if o.get(last) is None:
                o[last] = v
            del q["args"][k]
    return q


def clean_args(raw: dict) -> dict:
    """The values of cases.csv that differ from make_cases.py; empty ones keep the runner's value."""
    known, out = arguments(), {}
    for k, v in raw.items():
        if v is None or v == "":
            continue
        label = (known.get(k) or {}).get("label") or k
        if k == "start_epoch":
            out[k] = number(epoch(v), label, int, CASE_ARGS[k][1], CASE_ARGS[k][2])
        elif k == "win_start_utc":
            out[k] = utc_text(v)
        elif k == "calib":
            v = str(v)
            if v not in writer_styles() or not (CODE / f"unified_sim/calib/calib_{v}.json").is_file():
                raise Bad(f"calibration {v!r} is not in this image")
            out[k] = v
        elif k == "seeds" and (isinstance(v, list) or "," in str(v)):       # these seeds, for every topology
            out[k] = [number(x, "seeds", int, 0, 2**53) for x in (v if isinstance(v, list) else v.split(","))]
            if not 0 < len(out[k]) <= 50 or len(set(out[k])) < len(out[k]):
                raise Bad("seeds: 1 to 50 different numbers")
        elif k == "seeds":
            out[k] = number(v, "seeds", int, 1, 50)
        elif k in CASE_ARGS:
            kind, lo, hi, _ = CASE_ARGS[k]
            out[k] = number(int(v) if isinstance(v, bool) else v, label, kind, lo, hi)
        else:
            raise Bad(f"unknown argument {k!r}")
    return out


def clean_config(q: dict) -> dict:
    """The checked settings of a new experiment (DESIGN.md 4.3), raising Bad with what to correct.  Nothing is written."""
    q = placed(q)
    args = clean_args(q["args"])

    def top(k, default):
        return default if q.get(k) is None else q[k]
    cfg = {"version": 2, "name": exp_dir(str(q.get("name") or "")).name, "notes": str(q.get("notes") or "")[:2000],
           "created": time.strftime("%Y-%m-%d %H:%M:%S"), "topos": names(q.get("topos"), "topologies"),
           "scenarios": [s for s in names(q.get("scenarios"), "scenarios") if s != "BASE"], "custom_cases": [],
           "model": str(top("model", "realism")), "fidelity": str(top("fidelity", "low")),
           "p14_kind": str(top("p14_kind", "rain")), "orig_layer": yes(top("orig_layer", False)),
           "keep_insight": yes(top("keep_insight", True)), "validate": str(top("validate", "fail")),
           "realism_skip": skip_ids(top("realism_skip", "")),
           "args": args, "sim_flags": {k: t for k, v in q["sim_flags"].items() if (t := check_flag(k, v))}, "binary": BINARY}
    for k, ok in CHOICES.items():
        if cfg[k] not in ok:
            raise Bad(f"{k}: choose {' or '.join(ok)}")
    if not cfg["topos"]:
        raise Bad("choose at least one topology")
    bad = [t for t in cfg["topos"] if not known_topo(t)]
    if bad:
        raise Bad(f"unknown topology: {', '.join(bad[:3])}")
    if set(cfg["scenarios"]) - set(registry()):
        raise Bad(f"unknown scenarios: {', '.join(sorted(set(cfg['scenarios']) - set(registry())))}")

    sim_s = args.get("sim_hours", 24.0) * 3600
    if cfg["scenarios"]:
        t0, t1 = (args.get(k, CASE_ARGS[k][3]) for k in ("fault_t0", "fault_t1"))
        if t1 <= t0:
            raise Bad(f"the fault must end ({t1:g} s) after it starts ({t0:g} s)")
        if t0 >= sim_s:
            raise Bad(f"the fault starts at {t0:g} s, but the simulation ends at {sim_s:g} s: choose another fault time "
                      "or simulate more hours")
    seen = set()
    for c in objects(q.get("custom_cases"), "custom_cases"):
        c = {"tag": str(c.get("tag") or "").strip(), "topo": str(c.get("topo") or ""),
             "fidelity": str(c.get("fidelity") or ("high" if cfg["fidelity"] == "high" else "low")),
             "faults": objects(c.get("faults"), "faults")}
        what = f"own case {c['tag'] or '(without a name)'}"
        if not NAME.fullmatch(c["tag"]) or RESERVED.fullmatch(c["tag"]):
            raise Bad(f"{what}: give it a name of letters, digits, _ and -, different from BASE and P-01")
        if c["topo"] not in cfg["topos"]:
            raise Bad(f"{what}: its topology {c['topo']!r} is not among the chosen ones")
        if c["fidelity"] not in ("low", "high"):
            raise Bad(f"{what}: fidelity is low or high")
        if (c["topo"], c["fidelity"], c["tag"]) in seen:
            raise Bad(f"{what}: the name is used twice")
        if not c["faults"]:
            raise Bad(f"{what}: place at least one fault")
        seen.add((c["topo"], c["fidelity"], c["tag"]))
        for f in c["faults"]:
            try:
                fault_string(f)
            except Bad as e:
                raise Bad(f"{what}: {e}") from None
            if float(f["t0"]) >= sim_s:
                raise Bad(f"{what}: the fault starts at {float(f['t0']):g} s, but the simulation ends at {sim_s:g} s")
        c["faults"] = [{"id": f["id"], "target": str(f["target"]).strip(), "params": f.get("params") or {},
                        "t0": float(f["t0"]), "t1": None if f.get("t1") in (None, "") else float(f["t1"])} for f in c["faults"]]
        cfg["custom_cases"].append(c)
    used = set(cfg["scenarios"]) | {f["id"] for c in cfg["custom_cases"] for f in c["faults"]}
    if not used and "BASE" not in names(q.get("scenarios"), "scenarios"):
        raise Bad("choose at least one scenario, place a fault of your own, or choose BASE for a run without a fault")
    cfg["scenarios"] = cfg["scenarios"] if used else ["BASE"]       # every list has its BASE cases; alone it is named
    if cfg["model"] == "batch2":
        if used & set(NEW_IDS):
            raise Bad("R-26 to R-29 exist only in the realism model")
        cfg["realism_skip"] = ""

    log, a = q["ns3_log"], q["algorithm"]
    t0, t1 = (None if log.get(k) in (None, "") else number(log[k], f"ns-3 log: its {w} (seconds)", int, 0, sim_s)
              for k, w in (("from_s", "start"), ("to_s", "end")))
    if (sim_s if t1 is None else t1) <= (t0 or 0):
        raise Bad(f"ns-3 log: its end ({sim_s if t1 is None else t1:g} s) must be after its start ({t0 or 0} s)")
    cfg["ns3_log"] = {"on": yes(log.get("on", False)), "components": str(log.get("components") or "").strip(),
                      "from_s": t0, "to_s": t1}
    if cfg["ns3_log"]["on"]:
        if not re.fullmatch(r"[A-Za-z0-9_*=|:.-]{1,500}", cfg["ns3_log"]["components"]):
            raise Bad("ns-3 log: name the components, for example TcpSocketBase=level_info:Ipv4GlobalRouting=level_debug")
        if not os.access(BINARY_DEBUG, os.X_OK):
            raise Bad("this image has no ns-3 debug build; switch the ns-3 log off")
    cfg["algorithm"] = {"version": "builtin", "options": {}, "auto": yes(a.get("auto", True))}
    if not isinstance(a.get("options") or {}, dict):
        raise Bad("options of Magneton: send an object such as {\"tau\": 0.4}")
    if a.get("version") not in (None, "", "builtin") or a.get("options"):
        from . import algorithms
        cfg["algorithm"]["version"] = v = algorithms.resolve(a.get("version") or "builtin")
        cfg["algorithm"]["options"] = algorithms.clean_options(v, a.get("options") or {})
    cpus = config.cpus()
    cfg["jobs"] = min(number(top("jobs", max(1, cpus // 2)), "parallel cases", int, 1), cpus)
    cfg["timeout_min"] = time_limit(top("timeout_min", 7200))
    if not Path(BINARY).is_file():
        raise Bad(f"the simulator {BINARY} is missing; build the image again")
    return cfg


# ---------------------------------------------------------------------------- addresses

def posted(rq: Req) -> Path:
    """The experiment of a POST.  Reading the body refuses a request without JSON, the only kind that another web page can
    send from the user's browser (http.py)."""
    rq.body  # noqa: B018
    return need(rq.p["name"])


def prepare_stage(d: Path) -> tuple:
    return "cases", [PY, str(APP / "prepare_cases.py"), "--work", str(d)], None, APP


def check_stage(d: Path) -> tuple:
    """The check looks at the simulator program itself, so MWU_BINARY is not the experiment's sim.sh here."""
    return "check", [PY, "-m", "mwdash.preflight", "--work", str(d)], {"MWU_BINARY": BINARY}, APP


def _scores(p: Path) -> dict:
    """What a scores.csv says: {scores: {"window/all": {arm: shares}, "onset/all": ..}, ranks: {case: {protocol: {arm: rank}}},
    universe: {case: number of sites}}.  The shares are those of runner/score.py."""
    out, by = {"scores": {}, "ranks": {}, "universe": {}}, {}
    for r in read_csv(p):
        if r["protocol"] in ("window", "onset") and r["arm"] in ARMS:
            r = {**r, **{k: int(r[k]) for k in ("rank", "universe", "top1", "top3", "top10")}, "rr": float(r["rr"])}
            by.setdefault(f"{r['protocol']}/all", {}).setdefault(r["arm"], []).append(r)
            out["ranks"].setdefault(r["case_id"], {"window": {}, "onset": {}})[r["protocol"]][r["arm"]] = r["rank"]
            out["universe"][r["case_id"]] = max(r["universe"], out["universe"].get(r["case_id"], 0))
    out["scores"] = {k: {a: runner_module("score").summarize(x) for a, x in arms.items()} for k, arms in by.items()}
    return out


def answer_of(d: Path, done: dict[str, str]) -> tuple[dict, dict]:
    """(answer, content of its scores.csv): the Magneton answer that stands for the experiment.  It is the newest run auto_* that
    covers every finished case, else the one of the simulation stage.  done: finished case -> when its simulation ended; a run
    that began earlier answered an earlier simulation of the case."""
    runs = [(p, s) for p in (d / "magneton_runs").glob(AUTO + "*/summary.json") if (s := cached(p, _json))]
    for p, s in sorted(runs, key=lambda x: str(x[1].get("finished") or ""), reverse=True):
        has = s.get("case_seconds") or {}
        fresh = all(c in has and (t or "") <= (s.get("started") or "") for c, t in done.items())
        if s.get("state") != "done" or not done or not fresh:
            continue
        from . import algorithms
        own, v = algorithms.defaults("builtin"), s.get("version") or "builtin"
        opts = {k: x for k, x in (s.get("options_set") or {}).items() if x != own.get(k)}
        text = [f"{k.replace('_', ' ')} {x}" for k, x in opts.items()]
        label = ["built-in" if v == "builtin" else v, *text[:2], *([f"{len(text) - 2} more"] if len(text) > 2 else [])]
        return ({"run": p.parent.name, "version": v, "options": opts, "label": ", ".join(label)},
                cached(p.with_name("scores.csv"), _scores) or {})
    return ({"run": BUILTIN_RUN, "version": "builtin", "options": {}, "label": "built-in, during the run"},
            cached(d / "scores.csv", _scores) or {})


def _verdict(p: Path) -> dict:
    c = _json(p)
    return {"verdict": c["verdict"], "counts": c["counts"], "created": c.get("created")}


@route("GET", "experiments")
def listing(rq: Req) -> list[dict]:
    out = []
    ds = sorted((d for d in EXP.iterdir() if NAME.fullmatch(d.name) and (d / "experiment.json").is_file()),
                key=lambda d: -d.stat().st_mtime) if EXP.is_dir() else []
    for d in ds:
        cfg, st, rows = cached(d / "experiment.json", _json) or {}, stages(d), cached(d / "cases.csv", read_csv) or []
        active = (st.get("run") or {}).get("state") == "running"
        own = cfg.get("custom_cases") or []
        n, done = {"done": 0, "failed": 0, "running": 0}, {}
        for r in rows:
            c = case_state(d, r, active)
            n[c["state"]] = n.get(c["state"], 0) + 1
            if c["state"] == "done":
                done[r["case_id"]] = c["finished"]
        answer, scored = answer_of(d, done)
        out.append({"name": d.name, "notes": cfg.get("notes") or "", "created": cfg.get("created"), "stages": st,
                    "n_cases": len(rows), "done": n["done"], "failed": n["failed"], "running": n["running"],
                    "topos": cfg.get("topos") or [], "custom_cases": len(own), "version": cfg.get("version", 1),
                    "scenarios": list(dict.fromkeys([*(cfg.get("scenarios") or []), *(f["id"] for c in own for f in c["faults"])])),
                    "verdict": (cached(d / "preflight.json", _verdict) or {}).get("verdict"), "answer": answer,
                    "scores": scored.get("scores") or {}})
    return out


@route("POST", "experiments")
def create(rq: Req) -> dict:
    cfg = clean_config(rq.body)
    d = exp_dir(cfg["name"])
    with LOCK:
        if (d / "cases.csv").is_file() or running(d):
            raise Bad(f"experiment '{d.name}' exists already; choose another name")
        new = EXP / f".{d.name}.part"           # it gets its name when it is complete
        shutil.rmtree(new, ignore_errors=True)
        try:
            new.mkdir(parents=True)
            (new / "code").symlink_to(CODE, target_is_directory=True)
            write_json(new / "experiment.json", cfg)
            (new / "sim.sh").write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(str(x)) for x in (PY, APP / "sim_wrap.py", d))
                                        + ' "$@"\n', encoding="utf-8")
            (new / "sim.sh").chmod(0o755)
            if d.exists():
                to_trash(d)     # its case list was never made: the corrected settings take its place
            new = new.rename(d)
            s, cmd, env, cwd = prepare_stage(d)
            start(d, s, cmd, env, cwd, then=[check_stage(d)])
        except OSError as e:
            shutil.rmtree(new, ignore_errors=True)
            raise Bad(f"the experiment could not be written ({e.strerror or e}) and nothing of it is left; free some disk space "
                      "and create it again") from None
    return {"ok": True, "name": d.name}


@route("POST", "exp/{name}/prepare")
def prepare(rq: Req) -> dict:
    """Build the case list again after an interrupted, stopped or failed stage; prepare_cases.py uses its finished parts."""
    d = posted(rq)
    with LOCK:
        if (d / "cases.csv").is_file():
            raise Bad("this experiment has its case list; change it on the Check page")
        if load_json(d / "experiment.json").get("version") != 2:
            raise Bad("this experiment belongs to the first dashboard; create it again in New run")
        s, cmd, env, cwd = prepare_stage(d)
        start(d, s, cmd, env, cwd, then=[check_stage(d)])
    return {"ok": True}


@route("GET", "exp/{name}")
def detail(rq: Req) -> dict:
    d = need(rq.p["name"])
    st, rows = stages(d), cases_of(d)
    active = (st.get("run") or {}).get("state") == "running"
    n: dict[str, int] = {}
    for r in rows:
        r.update(case_state(d, r, active))
        r["preview"] = planned(d, r)
        n[r["state"]] = n.get(r["state"], 0) + 1
    answer, scored = answer_of(d, {r["case_id"]: r["finished"] for r in rows if r["state"] == "done"})
    if answer["run"] != BUILTIN_RUN:        # status.json has the ranks of the simulation stage
        for r in rows:
            r["ranks"] = scored.get("ranks", {}).get(r["case_id"]) or {"window": {}, "onset": {}}
            r["universe"] = scored.get("universe", {}).get(r["case_id"])
    prog = cached(d / "progress.json", _json) or {}
    if prog and active and (d / "progress.json").stat().st_mtime < (_stored(d).get("run") or {}).get("t0", 0):
        prog = {}       # of the launch before; the new one writes its first file after 30 s
    man = cached(d / "cases_manifest.json", _json) or {}
    topos = {k: {**{x: v.get(x) for x in ("n_sites", "n_links", "n_radio", "n_cores", "calib_population", "seed", "error")},
                 "skipped": dict(v.get("skipped") or {})} for k, v in (man.get("topologies") or {}).items()}
    for s, m in (man.get("seeds") or {}).items():
        for k, v in (m.get("topologies") or {}).items():
            if k in topos:
                topos[k]["skipped"].update({f"{x} ({s})": why for x, why in (v.get("skipped") or {}).items()})
    return {"config": load_json(d / "experiment.json"), "stages": st, "cases": rows,
            "progress": {**{k: prog.get(k) for k in ("cases_finished", "cases_queued", "eta_s", "final", "elapsed_s")},
                         "running": (prog.get("running") if active else None) or {}, "total": len(rows), "done": n.get("done", 0),
                         "failed": n.get("failed", 0), "n_running": n.get("running", 0), "waiting": n.get("waiting", 0),
                         "interrupted": n.get("interrupted", 0)},
            "topologies": topos, "answer": answer, "scores": scored.get("scores") or {},
            "cases_md5": cached(d / "cases.csv", md5_file),
            "magneton_runs": [dict(cached(p, _json) or {}, run=p.parent.name, tag=p.parent.name)
                              for p in sorted((d / "magneton_runs").glob("*/summary.json"))],
            "reports": [p.relative_to(d).as_posix() for p in sorted((d / "reports").glob("*.*"))],
            "exports": [p.name for p in sorted((d / "exports").glob("[!.]*"))],
            "preflight": cached(d / "preflight.json", _verdict)}


def planned(d: Path, row: dict) -> list[dict]:
    """Planned truth of a case (prepare_cases.py); [] for BASE, for version 1 and after an edit until the next check."""
    p = (cached(f"{d}/preview/{row['set']}__{row['topo']}.json", _json) or {}).get(row["case_id"]) or []
    return p if ",".join(t["spec"] for t in p) == row["faults"] else []


def _calibration(d: Path, pop: str) -> Path:
    """The re-keyed copy of a calibration inside the experiment, made when it is missing (runner/calib_keys.py)."""
    src, dst = CODE / f"unified_sim/calib/calib_{pop}.json", d / "calib" / f"calib_{pop}.runner.json"
    if pop not in writer_styles() or not src.is_file():
        raise Bad(f"calibration {pop!r} is not in this image")
    if not dst.is_file():
        dst.parent.mkdir(exist_ok=True)
        subprocess.run([PY, str(RUNNER / "calib_keys.py"), "--calib", str(src), "--catalog",
                        str(CODE / "unified_sim/writer/alarm_catalog.json"), "--out", str(dst)], check=True)
    return dst


def _rows_beside(p: Path, rows: list[dict], columns=()) -> Path:
    """The rows in a hidden file next to p, ready to take its place.  A write that fails leaves nothing behind."""
    tmp = p.with_name(f".{p.name}.tmp")
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=columns or list(dict.fromkeys(k for r in rows for k in r)), restval="")
            w.writeheader()
            w.writerows(rows)
    except OSError:
        if tmp.is_file():
            tmp.unlink()
        raise
    return tmp


def write_rows(p: Path, rows: list[dict]) -> None:
    """cases.csv, atomic, with the columns of all rows."""
    _rows_beside(p, rows).replace(p)


def replace_list(d: Path, rows: list[dict], gone: list[str]) -> None:
    """Write the new cases.csv.  The results of the cases ``gone`` (changed or removed) belong to the old list: their folders move
    to replaced/<case>__<time>/ together with their answers in magneton_runs/, and their rows leave every scores.csv.  All files
    are written before anything moves, and moves are taken back when one fails, so an error leaves the experiment as it was."""
    runs, ready, moved = list((d / "magneton_runs").glob("*/")), [], []
    try:
        ready.append((_rows_beside(d / "cases.csv", rows), d / "cases.csv"))
        for p in (x / "scores.csv" for x in (d, *runs)):
            old = read_csv(p) if gone and p.is_file() else []
            keep = [r for r in old if r["case_id"] not in gone]
            if len(keep) < len(old):
                ready.append((_rows_beside(p, keep, list(old[0])), p))
        for cid in gone:
            key = cid.replace("/", "__")
            dst = d / "replaced" / f"{key}__{time.strftime('%Y%m%d_%H%M%S')}"
            while dst.exists():
                dst = dst.with_name(dst.name + "x")
            for src, to in ((d / "cases" / cid, dst), (d / "tmp" / key, dst / "unfinished"),
                            (d / "logs" / f"{key}.log", dst / "run_case.log"),
                            *((x / cid, dst / "magneton_runs" / x.name) for x in runs)):
                if src.exists():
                    to.parent.mkdir(parents=True, exist_ok=True)
                    src.rename(to)
                    moved.append((src, to))
    except BaseException:
        for src, to in reversed(moved):
            to.rename(src)
        for tmp, _ in ready:
            tmp.unlink(missing_ok=True)
        raise
    for tmp, p in ready:
        tmp.replace(p)
    if gone:
        (d / "scores_summary.json").unlink(missing_ok=True)     # score.py writes it after the next run


def edited_row(d: Path, base: dict, e: dict) -> dict:
    """One row of the editor: the template row with the editable columns replaced and checked."""
    r = dict(base, **{k: "" if e[k] is None else str(int(e[k]) if isinstance(e[k], bool) else e[k]).strip()
                      for k in EDITABLE if k in e})
    parts = r["case_id"].split("/")
    if len(parts) != 4 or parts[:3] != [base["set"], base["topo"], r["fidelity"]] \
            or r["fidelity"] not in ("low", "high") or not NAME.fullmatch(parts[3]):
        raise Bad(f"case id {r['case_id']!r}: use {base['set']}/{base['topo']}/<low|high>/<NAME>, "
                  "with the same fidelity as the fidelity column")
    for k in ("sim_hours", "seed", "background", "win_hours", "win_baseline_hours", "rate_scale"):
        if r.get(k) != base.get(k) and not (k == "rate_scale" and not r[k]):
            kind, lo, hi, _ = CASE_ARGS[k]
            number(r[k], f"{r['case_id']} {k}", kind, lo, hi)
    if r["start_epoch"] != base["start_epoch"]:
        r["start_epoch"] = str(number(epoch(r["start_epoch"]), f"{r['case_id']} start_epoch", *CASE_ARGS["start_epoch"][:3]))
    if r.get("keep_insight") not in (base.get("keep_insight"), "", "0", "1"):
        raise Bad(f"{r['case_id']} keep_insight: choose 0 or 1")
    if r.get("realism_skip"):
        cfg = load_json(d / "experiment.json")
        if cfg.get("model") == "batch2":
            raise Bad(f"{r['case_id']}: the earlier model has no realism steps")
        r["realism_skip"] = skip_ids(r["realism_skip"])
        skip_ids(",".join(x for x in (cfg.get("realism_skip"), r["realism_skip"]) if x))    # the simulator gets both lists
    r["win_start_utc"] = r["win_start_utc"] if r["win_start_utc"] == base["win_start_utc"] else utc_text(r["win_start_utc"])
    if r["fidelity"] == "high" and not r.get("rate_scale"):
        r["rate_scale"] = "1000"
    if r["faults"] != base["faults"]:
        if not re.fullmatch(r"[A-Za-z0-9_.:;=@,#+*-]*", r["faults"]):
            raise Bad(f"fault string {r['faults']!r}: only letters, digits and _ . : ; = @ , # + * -")
        bad = [x for x in r["faults"].split(",") if x and not ONE_FAULT.fullmatch(x)]
        if bad:
            raise Bad(f"fault {bad[0]!r}: write it as P-1:11-12:depth_db=40@50400:61200 (id, target, parameters, start and end "
                      "in seconds)")
        first = r["faults"].split("@")[0].split(":") if r["faults"] else ["BASE"]
        t0, t1 = fault_times(r["faults"])
        r.update(fault_t0=t0, fault_t1=t1, scenario=first[0], target=":".join(first[1:]),
                 target_why="edited in the dashboard")
    if r["calib_pop"] != base["calib_pop"]:
        r.update(calib_file=str(_calibration(d, r["calib_pop"])), writer_style=writer_styles()[r["calib_pop"]])
    return r


@route("POST", "exp/{name}/cases")
def save_cases(rq: Req) -> dict:
    """Replace the editable columns, delete or clone rows; each row names its template in ``from``, and ``md5`` is that of the
    list the page has loaded.  The check follows."""
    d = posted(rq)
    with LOCK:
        if running(d):
            raise Bad("wait for the running stage to finish, or stop it")
        free(d)
        if rq.body.get("md5") and rq.body["md5"] != md5_file(d / "cases.csv"):
            raise Bad("the case list was changed in another window; load the page again and repeat your change")
        old, out, seen = {r["case_id"]: r for r in cases_of(d)}, [], set()
        for e in objects(rq.body.get("rows"), "rows"):
            base = old.get(str(e.get("from")))
            if base is None:
                raise Bad(f"unknown case {str(e.get('from'))[:100]!r}")
            r = edited_row(d, base, e)
            if r["case_id"] in seen:
                raise Bad(f"case id {r['case_id']} is used twice")
            seen.add(r["case_id"])
            out.append(r)
        if not out:
            raise Bad("the case list is empty")
        if not (d / "cases.orig.csv").is_file():
            tmp = d / ".cases.orig.tmp"
            try:
                shutil.copy2(d / "cases.csv", tmp)
                tmp.replace(d / "cases.orig.csv")
            finally:
                tmp.unlink(missing_ok=True)

        def filled(r: dict) -> dict:
            return {k: v for k, v in r.items() if v}
        replace_list(d, out, [r["case_id"] for r in out if filled(r) != filled(old.get(r["case_id"]) or {})]
                     + [c for c in old if c not in seen])
        s, cmd, env, cwd = check_stage(d)
        start(d, s, cmd, env, cwd)
    return {"ok": True, "n": len(out)}


def rerun_wanted(d: Path, cfg: dict) -> tuple[list[tuple], str | None]:
    """(stages, note): the Magneton run that follows the simulation when the experiment uses another version or other options
    than run_case.py; no stage when its own results are already what the user wants.  The simulation itself needs no version
    of the user: when that is gone, the note says that the run after it is left out."""
    a = cfg.get("algorithm") or {}
    if not a.get("auto") or (a.get("version") or "builtin") == "builtin" and not a.get("options"):
        return [], None
    from . import algorithms
    try:
        v = algorithms.resolve(a.get("version") or "builtin")
        opts, own = algorithms.clean_options(v, a.get("options") or {}), algorithms.defaults("builtin")
    except Bad as e:
        return [], (f"Only the built-in Magneton answers: the run after the simulation is left out ({e}). When the simulation is "
                    "finished, run another version on the Analyse page.")
    if v == "builtin" and all(x == own.get(k) for k, x in opts.items()):
        return [], None
    run, n = f"{AUTO}{v}"[:45], 2
    while (d / "magneton_runs" / run).exists():
        run, n = f"{AUTO}{v}"[:45] + f"_{n}", n + 1
    return [("magneton", algorithms.command(d, run, v, opts), None, None)], None


@route("POST", "exp/{name}/run")
def run(rq: Req) -> dict:
    d, q = posted(rq), rq.body
    if not cases_of(d):
        raise Bad("the case list is not ready; the log of the stage 'cases' says why")
    with LOCK:
        if running(d):
            raise Bad(f"stage '{running(d)}' is still running for this experiment; wait for it or stop it")
        free(d, ("launch.py",))
        end_all(d)      # cases of a launch.py that was killed would write into the same folders
        (d / "launch.pid").unlink(missing_ok=True)      # left by an earlier container: can belong to another process now
        cfg = load_json(d / "experiment.json")
        cpus = config.cpus()
        jobs = min(number(q.get("jobs") or cfg.get("jobs") or 2, "parallel cases", int, 1), cpus)
        tmin = time_limit(q.get("timeout_min") or cfg.get("timeout_min") or 7200)
        if cfg.get("version") == 2 and (cfg.get("jobs"), cfg.get("timeout_min")) != (jobs, tmin):
            write_json(d / "experiment.json", dict(cfg, jobs=jobs, timeout_min=tmin))
        then, note = rerun_wanted(d, cfg)
        start(d, "run", [PY, str(RUNNER / "launch.py"), "--work", str(d), "--jobs", str(jobs), "--nice", "5"],
              {"MWU_TIMEOUT_MIN": str(tmin), "MWU_TIMEOUT_FACTOR": "6", "MWU_MAX_JOBS": str(cpus)}, then=then)
    return {"ok": True, "jobs": jobs, "timeout_min": tmin, "note": note}


@route("POST", "exp/{name}/stop")
def stop(rq: Req) -> dict:
    """End the running stage, the cases it started and what is queued; answers when they are gone."""
    d = posted(rq)
    with LOCK:
        mine = {k: p for k, p in PROCS.items() if k[0] == d.name and p.poll() is None}
        STOPPED.update(mine)
        if mine:
            write_json(d / "stages.json", {k: v for k, v in _stored(d).items() if v.get("state") != "queued"})
        STOPPING.append(d.name)         # what starts now would be ended, too
    try:
        end_all(d, mine.values())
        (d / "launch.pid").unlink(missing_ok=True)
        tidy(d)
        if (d.name, "run") in mine:         # launch.py scores at its end only: the finished cases get their ranks now
            score_finished(d)
    finally:
        STOPPING.remove(d.name)
    return {"ok": True, "stopped": len(mine), "stages": stages(d)}


def score_finished(d: Path) -> None:
    """Run score.py as launch.py does at the end of a run; a failure leaves the ranks empty until the next run."""
    try:
        with open(d / "score.log", "w", encoding="utf-8") as log:
            subprocess.run([PY, str(CODE / "unified_sim/runner/score.py"), "--work", str(d)], stdout=log,
                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"[dashboard] {d.name}: the finished cases were not scored after the stop: {e}", file=sys.stderr)


@route("GET", "exp/{name}/log")
def stage_log(rq: Req) -> dict:
    """The end of a stage's log; the pages use the event stream and the file viewer."""
    d, (stage,) = need(rq.p["name"]), rq.need("stage")
    if stage not in STAGES:
        raise Bad(f"stage: {', '.join(STAGES)}")
    p = d / "logs" / f"stage_{stage}.log"
    return {"text": p.read_text(encoding="utf-8", errors="replace")[-20000:] if p.is_file() else ""}


@route("POST", "exp/{name}/report")
def report(rq: Req) -> dict:
    d = posted(rq)
    start(d, "report", [PY, str(CODE / "unified_sim/report/make_all.py"), "--src", str(d), "--out", str(d / "reports"),
                        "--jobs", str(max(1, config.cpus() // 2))]
          + (["--skip-case-docs"] if rq.body.get("skip_case_docs") else []))
    return {"ok": True}


@route("POST", "exp/{name}/dataset")
def dataset(rq: Req) -> dict:
    d = posted(rq)
    start(d, "dataset", [PY, str(APP / "build_dataset.py"), "--work", str(d)])
    return {"ok": True}


@route("POST", "exp/{name}/duplicate")
def duplicate(rq: Req) -> dict:
    """The settings of an experiment as a config for the form of a new one; nothing is created.  Cases whose fault was
    edited in the list come along as own cases; ``lost`` names the other changes of the list, which the settings cannot hold."""
    d = posted(rq)
    cfg, new = load_json(d / "experiment.json"), str(rq.body.get("name") or "").strip()
    if not new and not (d / "cases.csv").is_file() and not running(d):
        new = d.name            # create() replaces an experiment that never got a case list
    elif not new:
        base = re.sub(r"_\d+$", "", d.name)[:46]
        new = next(f"{base}_{i}" for i in range(2, 10_000) if not (EXP / f"{base}_{i}").exists())
    elif exp_dir(new).exists():
        raise Bad(f"experiment '{new}' exists already; choose another name")
    own = list(cfg.get("custom_cases") or [])
    for r in cases_of(d):
        set_, topo, fid, tag = r["case_id"].split("/")
        if r.get("target_why") == "edited in the dashboard" and r["faults"]:
            own = [c for c in own if (c["topo"], c["fidelity"], c["tag"]) != (f"{set_}/{topo}", fid, tag)]
            own.append({"tag": f"{tag[:43]}_edited" if RESERVED.fullmatch(tag) else tag, "topo": f"{set_}/{topo}",
                        "fidelity": fid, "faults": [parse_fault(f) for f in r["faults"].split(",") if f]})
    args = cfg.get("args") if cfg.get("version") == 2 else {"rate_scale": cfg.get("rate_scale", 1000.0)}
    return {**{k: v for k, v in cfg.items() if k not in ("created", "binary", "rate_scale")}, "version": 2, "name": new,
            "args": args or {}, "custom_cases": own, "sim_flags": cfg.get("sim_flags") or {},
            "ns3_log": cfg.get("ns3_log") or {"on": False, "components": ""},
            "algorithm": cfg.get("algorithm") or {"version": "builtin", "options": {}, "auto": True}, "lost": lost_edits(d)}


def lost_edits(d: Path) -> list[str]:
    """Changes of the case list that a copy of the settings does not have: one text for each case."""
    old, out = {r["case_id"]: r for r in (cached(d / "cases.orig.csv", read_csv) or [])}, []
    rows = cases_of(d) if old else []
    for r in rows:
        name = f"{r['case_id'].rsplit('/', 1)[1]} of {r['topo']}"
        was = old.get(r["case_id"])
        if was is None and r.get("target_why") != "edited in the dashboard":
            out.append(f"{name}: the added case")
            continue
        was = was or next((x for x in old.values() if x["topo_file"] == r["topo_file"]), {})
        cols = [k for k in EDITABLE if k not in ("case_id", "faults", "fidelity") and (r.get(k) or "") != (was.get(k) or "")]
        out += [f"{name}: {', '.join(cols)}"] if cols else []
    gone = old.keys() - {r["case_id"] for r in rows}
    return out + [f"{c.rsplit('/', 1)[1]} of {old[c]['topo']}: it was removed and comes back" for c in old if c in gone]


def to_trash(d: Path) -> Path:
    TRASH.mkdir(parents=True, exist_ok=True)
    dst = TRASH / f"{d.name}__{time.strftime('%Y%m%d_%H%M%S')}"
    while dst.exists():
        dst = dst.with_name(dst.name + "x")
    d.rename(dst)
    return dst


@route("POST", "exp/{name}/trash")
def trash(rq: Req) -> dict:
    d = posted(rq)
    with LOCK:
        if running(d):
            raise Bad(f"stage '{running(d)}' is running; stop it first")
        free(d)
        dst = to_trash(d)
        return {"ok": True, "moved_to": str(dst), "id": dst.name}
