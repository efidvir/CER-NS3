#!/usr/bin/env python3
"""Run a version of Magneton on an experiment's finished cases, or test a version (DESIGN.md section 4.9).

    python3 magneton_rerun.py --work <experiment> --run tau04 [--version builtin] [--variant repaired]
        [--options-json '{"tau": 0.4}'] [--cases-json '["<case id>", ..]'] [--protocols window,onset] [--jobs 2]
    python3 magneton_rerun.py --test <result.json> --version <name>

A run:
1. copies the version's files to magneton_runs/<run>/code, puts that folder first on sys.path and stops when a module of
   the algorithm comes from another place.  Later edits of the version change neither the run nor the record of its code.
2. runs both arms on each case's algorithm_input.json[.gz].  The options are the ones the simulation stage uses
   (run_case.py MAGNETON_OPTS) plus --options-json.  Every case has its own process: a crash, an endless loop or too much
   memory ends this case, is recorded as a miss, and the run goes on.
3. scores with runner/score.py of the image, loaded before the version's code.
Output: magneton_runs/<run>/<case id>/<protocol>/<arm>.json, scores.csv, summary.json; output.log next to the protocol
folders when the algorithm printed something.  The results of the simulation stage stay as they are.  Cases without a fault
(BASE) get result files and no score.  --cases-json also reads @file.

--tag (= --run), --tau, --conflict-gate, --interaction, --hitting-sets and --max-cardinality of the first dashboard work too.
"""
from __future__ import annotations

import os

for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[_k] = "1"      # as run_case.py; must be set before numpy is loaded

import argparse  # noqa: E402
import csv  # noqa: E402
import gzip  # noqa: E402
import importlib.machinery  # noqa: E402
import inspect  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import resource  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mwdash import algorithms as A, config as C  # noqa: E402

S = A.score_module()
ARMS = ("magneton", "magneton_insight")
#: top names of the modules that must come from the version
MODULES = {"magneton_runner", "alg_sfl_based", "vendor", "real_data_adapters", "magneton_insight"}
#: packages that some tests need and an image may lack; such a test is reported as skipped
OPTIONAL = {"sympy", "sklearn", "tqdm", "pytest"}
#: filled by SIGTERM or Ctrl-C.  An exception from the signal handler would be lost when the signal arrives during a fork
STOP: list[int] = []


class TimeLimit(BaseException):
    """A result took too long.  Not an Exception, so that the adapter's own `except Exception` lets it pass."""


class Missing(Exception):
    """A test used a package that the image lacks."""


def say(*a) -> None:
    print(*a, flush=True)


def cause(e: BaseException, root: Path) -> str:
    """One line for an exception: type, text, and the last line of the version's code it passed through."""
    at = [f for f in traceback.extract_tb(e.__traceback__) if str(root) in f.filename]
    where = f" ({Path(at[-1].filename).relative_to(root).as_posix()} line {at[-1].lineno}: {at[-1].line})" if at else ""
    return (f"{type(e).__name__}: {e}".rstrip(": ") + where).replace(f"{root}/", "")[:600]


# ---------------------------------------------------------------------------- the version's code

def protect(jobs: int) -> None:
    """Limits for this process and its children: ``jobs`` of them together leave memory for the dashboard, and one file that
    they write, the log included, ends at 256 MB."""
    mem = max(2 << 30, os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (jobs + 1))
    resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    resource.setrlimit(resource.RLIMIT_FSIZE, (256 << 20, 256 << 20))
    os.nice(5)


def foreign(root: Path) -> list[str]:
    """Modules of the algorithm, or of the built-in tree, that did not come from ``root``."""
    out = []
    for name, m in list(sys.modules.items()):
        for f in [m.__file__] if getattr(m, "__file__", None) else list(getattr(m, "__path__", [])):
            p = Path(f).resolve()
            if root not in p.parents and (name.split(".")[0] in MODULES or C.CODE in p.parents):
                out.append(f"{name} from {f}")
    return out


def load(root: Path) -> tuple[type, dict[str, type]]:
    """(Case, {arm: class}) of the code in ``root``."""
    sys.path[:] = [str(root), str(root / "unified_sim/translate")] + \
        [p for p in sys.path if p and C.CODE not in (Path(p).resolve(), *Path(p).resolve().parents)]
    importlib.invalidate_caches()
    from magneton_insight import MagnetonInsight
    from magneton_runner.adapters.magneton import Magneton
    from magneton_runner.base import Case
    if foreign(root):
        raise ImportError("these modules did not come from the version: " + "; ".join(foreign(root)[:5]))
    return Case, dict(zip(ARMS, (Magneton, MagnetonInsight)))


# ---------------------------------------------------------------------------- one case

def unpack(src: Path, tmp: Path) -> Path | None:
    """The input as a plain file: itself, its unpacked .gz, or None when the case has neither."""
    if src.is_file() or not Path(f"{src}.gz").is_file():
        return src if src.is_file() else None
    tmp.mkdir(parents=True)
    with gzip.open(f"{src}.gz", "rb") as fi, open(tmp / src.name, "wb") as fo:
        shutil.copyfileobj(fi, fo)
    return tmp / src.name


def run_case(job: dict, root: Path, Case: type, arms: dict[str, type], variant: str, opts: dict, limit_s: float) -> None:
    """Both arms on every protocol of one case; runs in the case's own process and leaves a note per result."""
    def on_alarm(*_):
        raise TimeLimit(f"no result after {limit_s:g} s")
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGALRM, on_alarm)
    job["tmp"].mkdir(parents=True, exist_ok=True)
    job["out"].mkdir(parents=True, exist_ok=True)
    fd = os.open(job["out"] / "output.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    with open(job["tmp"] / "notes.jsonl", "w", encoding="utf-8") as notes:
        for proto, sub in job["protocols"].items():
            inp = unpack(job["case"] / sub / "algorithm_input.json", job["tmp"] / proto)
            for arm, cls in arms.items() if inp else ():
                dst, t0, note = job["out"] / proto / f"{arm}.json", time.perf_counter(), {"protocol": proto, "arm": arm}
                print(json.dumps(note), file=notes, flush=True)      # names the result if the process dies now
                try:
                    signal.setitimer(signal.ITIMER_REAL, limit_s, 5)      # again after 5 s if the first one gets lost
                    res = cls(variant, **opts).run(Case(case_id=job["id"], input_path=inp, domain="sim"))
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    # paths inside the code folder are written relative to it, so equal code gives equal files
                    res.options = {k: v.replace(f"{root}/", "") if isinstance(v, str) else v for k, v in res.options.items()}
                    res.write(dst)
                    note["status"] = "written"
                except BaseException as e:  # noqa: BLE001  (SystemExit too: this result is a miss, the next one runs)
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    traceback.print_exc()
                    note.update(status="timeout" if isinstance(e, TimeLimit) else "crashed", error=cause(e, root))
                note["s"] = round(time.perf_counter() - t0, 3)
                print(json.dumps(note), file=notes, flush=True)
        if foreign(root):
            print(json.dumps({"foreign": foreign(root)}), file=notes, flush=True)


def processes(jobs: list[dict], n: int, limit_s: float, work, done) -> None:
    """A forked process per job, ``n`` at a time, until all are done or STOP is set.  done(job, seconds, why): why says how a
    process ended early, or is None.  After it the job's temporary folder with the unpacked inputs goes."""
    todo, live, late = jobs[::-1], {}, set()
    try:
        while (todo or live) and not STOP:
            while todo and len(live) < n:
                job = todo.pop()
                sys.stdout.flush()
                pid = os.fork()
                if pid == 0:
                    rc = 1
                    try:
                        work(job)
                        rc = 0
                    except BaseException:  # noqa: BLE001
                        traceback.print_exc()
                    finally:
                        try:
                            sys.stdout.flush()
                            sys.stderr.flush()
                        finally:
                            os._exit(rc)
                live[pid] = (job, time.monotonic())
            pid, st = os.waitpid(-1, os.WNOHANG)
            if not pid:
                for p, (_, t0) in live.items():
                    if time.monotonic() - t0 > limit_s and p not in late:
                        late.add(p)
                        os.kill(p, signal.SIGKILL)
                time.sleep(0.02)
            elif pid in live:
                job, t0 = live.pop(pid)
                rc = os.waitstatus_to_exitcode(st)
                why = None if rc == 0 else f"the process ended with code {rc}" if rc > 0 else \
                    f"the process ended with signal {signal.Signals(-rc).name}"
                try:
                    done(job, round(time.monotonic() - t0, 2), f"no answer after {limit_s:g} s" if pid in late else why)
                finally:
                    shutil.rmtree(job["tmp"], ignore_errors=True)
    finally:
        for p in live:
            try:
                os.kill(p, signal.SIGKILL)
                os.waitpid(p, 0)
            except (ProcessLookupError, ChildProcessError):
                pass


def collect(job: dict, why: str | None, variant: str, opts: dict) -> tuple[list[dict], list[str]]:
    """(results with score and log line, foreign modules) of a case whose process has ended.  A result that is missing, or that
    cannot be scored, becomes a result file with the status crashed or timeout, which score.py counts as a miss."""
    label = S.label_for(job["case"])
    notes, alien, results, late = {}, [], [], "no answer" in (why or "")
    if (job["tmp"] / "notes.jsonl").is_file():
        for ln in (job["tmp"] / "notes.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                x = json.loads(ln)
            except ValueError:      # cut off when the process died
                continue
            alien += x.get("foreign") or []
            if "arm" in x:
                notes[x["protocol"], x["arm"]] = x
    for proto, sub in job["protocols"].items():
        src = job["case"] / sub / "algorithm_input.json"
        for arm in ARMS if src.is_file() or Path(f"{src}.gz").is_file() else ():
            dst, x = job["out"] / proto / f"{arm}.json", notes.get((proto, arm)) or {}

            def entry(res) -> dict:
                sc = S.score_result(res, label) if label["scoreable"] else None
                r = {"protocol": proto, "arm": arm, "res": res, "score": sc}
                return {**r, "line": line(job["id"], r)}
            try:
                if x.get("status") != "written":
                    raise ValueError(x.get("error") or (why or "no result") + ("" if x else "; this result was not started"))
                results.append(entry(json.loads(dst.read_text(encoding="utf-8"))))
            except Exception as e:  # noqa: BLE001  (a changed algorithm can write anything)
                why_not = f"the result file has a wrong form: {type(e).__name__}: {e}" if x.get("status") == "written" else str(e)
                res = {"algorithm": arm, "variant": variant, "case_id": job["id"], "candidate_universe": "device",
                       "status": "timeout" if x.get("status") == "timeout" or (late and "status" not in x) else "crashed",
                       "ranking": [], "diagnoses": [], "runtime_s": x.get("s"), "train_runtime_s": 0.0,
                       "universe_size": label["universe"], "scorable_size": 0, "options": opts, "schema_version": 1,
                       "notes": why_not}
                C.write_json(dst, res)
                results.append(entry(res))
    out = job["out"] / "output.log"
    if out.is_file() and not out.stat().st_size:
        out.unlink()
    return results, alien


def rank(sc: dict | None) -> str:
    """Rank of the true root in words; score.py gives a root that the answer does not name the rank universe + 1."""
    if sc is None:
        return "no fault in this case"
    r, n = sc["rank"], sc["universe"]
    return f"root rank {r}/{n}" if r <= n else f"root not named ({r}/{n})"


def notes_of(res: dict) -> str:
    """The result's notes.  The adapter catches its own errors and keeps the traceback in the options: the place is added."""
    at = re.findall(r'File "([^"/][^"]*)", line (\d+)', str((res.get("options") or {}).get("traceback") or ""))
    return str(res.get("notes") or "") + (f" ({at[-1][0]} line {at[-1][1]})" if at else "")


def line(cid: str, r: dict) -> str:
    """One readable line per result."""
    res = r["res"]
    first = (res["ranking"] or [None])[0] if res["status"] == "ok" else None
    return (f"{cid} {r['protocol']} {r['arm']}: {res['status']}, {rank(r['score'])}, "
            + (f"first {first['name']} (score {first['score']:.3f})" if first else notes_of(res)[:300])
            + f", {res.get('runtime_s') or 0:.2f} s")


# ---------------------------------------------------------------------------- a run

def case_ids(work: Path, wanted: list[str] | None) -> list[str]:
    """Finished cases in the order of cases.csv (of the folders when that file is missing)."""
    if (work / "cases.csv").is_file():
        ids = A.finished(work)
    else:
        ids = [p.parent.relative_to(work / "cases").as_posix() for p in sorted((work / "cases").rglob("status.json"))
               if C.load_json(p).get("state") == "done"]
    if wanted is None:
        return ids
    if set(wanted) - set(ids):
        raise C.Bad(f"not finished or not in this experiment: {sorted(set(wanted) - set(ids))[:3]}")
    return [i for i in ids if i in set(wanted)]


def rerun(a) -> int:
    work, version = Path(a.work).resolve(), A.resolve(a.version)
    out = A.run_dir(work, a.run)
    old = {k: getattr(a, k) for k in ("variant", "conflict_gate", "tau", "interaction", "hitting_sets", "max_cardinality")}
    given = A.clean_options(version, {**old, **json.loads(a.options_json)})
    opts = A.run_options(version, given)
    variant = opts.pop("variant")
    table = A.protocol_table()
    protocols = {p: table[p][0] for p in a.protocols.split(",") if p in table}
    if not protocols or len(protocols) != len(a.protocols.split(",")):
        raise C.Bad(f"--protocols: choose from {','.join(table)}")
    text = Path(a.cases_json[1:]).read_text(encoding="utf-8") if a.cases_json.startswith("@") else a.cases_json
    ids = case_ids(work, json.loads(text) if text else None)
    if not ids:
        say("no finished case yet")
        return 1

    started, t0 = time.strftime("%Y-%m-%d %H:%M:%S"), time.monotonic()
    shutil.rmtree(out, ignore_errors=True)      # left over from a run that ended without a summary
    root = (out / "code").resolve()
    md5 = A.digest(A.copy_files(A.files_of(version), root))
    say(f"Magneton version {version}, md5 {md5}, loaded from {root}")
    protect(max(1, a.jobs))
    try:
        Case, arms = load(root)
        eff = [dict(cls(variant, **opts).options) for cls in arms.values()][0]      # the class itself checks the values
    except BaseException as e:  # noqa: BLE001
        traceback.print_exc()
        say(f"this version cannot run: {cause(e, root)}")
        shutil.rmtree(out, ignore_errors=True)
        return 2
    say(f"variant {variant}, options " + ", ".join(f"{k}={v}" for k, v in eff.items()))
    say(f"finished cases: {len(ids)}, protocols: {', '.join(protocols)}, parallel processes: {max(1, a.jobs)}")

    limit = a.limit_s or 2 * float(eff.get("budget_s") or 600) + 60
    (work / "tmp").mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=work / "tmp", prefix="magneton_"))
    jobs = [{"id": c, "case": work / "cases" / c, "out": out / c, "tmp": tmp / str(i), "protocols": protocols}
            for i, c in enumerate(ids)]
    rows, seconds, crashes, alien, total = [], {}, [], set(), 0

    def done(job, s, why):
        nonlocal total
        seconds[job["id"]] = s
        n = f"[{len(seconds)}/{len(ids)}]"
        try:
            results, mods = collect(job, why, variant, eff)
        except Exception as e:  # noqa: BLE001  (a case without its truth or map files: the others still count)
            crashes.append({"case_id": job["id"], "status": "not scored", "error": f"{type(e).__name__}: {e}"})
            return say(f"{n} {job['id']}: not scored: {type(e).__name__}: {e}")
        alien.update(mods)
        for r in results:
            total += 1
            if r["score"]:
                rows.append({"case_id": job["id"], "protocol": r["protocol"], "arm": r["arm"], **r["score"]})
            if r["res"]["status"] in ("crashed", "timeout"):
                crashes.append({"case_id": job["id"], "protocol": r["protocol"], "arm": r["arm"], "status": r["res"]["status"],
                                "error": notes_of(r["res"])})
            say(f"{n} {r['line']}")

    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: STOP.append(1))
    processes(jobs, max(1, a.jobs), limit * len(protocols) * len(ARMS) + 60,
              lambda j: run_case(j, root, Case, arms, variant, opts, limit), done)
    shutil.rmtree(tmp, ignore_errors=True)
    state = "done" if len(seconds) == len(ids) else "stopped"
    if state == "stopped":
        say(f"stopped after {len(seconds)} of {len(ids)} cases")
        if not seconds:
            shutil.rmtree(out, ignore_errors=True)
            return 143

    pos, protos = {c: i for i, c in enumerate(ids)}, list(protocols)
    rows.sort(key=lambda r: (pos[r["case_id"]], protos.index(r["protocol"]), ARMS.index(r["arm"])))
    crashes.sort(key=lambda c: pos[c["case_id"]])
    if rows:
        with open(out / "scores.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in rows for k in r)), restval="")
            w.writeheader()
            w.writerows(rows)
    results = {f"{p}/{arm}": S.summarize([r for r in rows if r["protocol"] == p and r["arm"] == arm])
               for p in protos for arm in ARMS}
    broken = [c for c in crashes if "protocol" in c]
    C.write_json(out / "summary.json", {
        "run": a.run, "state": state, "version": version, "variant": variant, "options": eff, "options_set": given,
        "protocols": protos, "arms": list(ARMS), "code_md5": md5, "foreign_modules": sorted(alien), "started": started,
        "finished": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round(time.monotonic() - t0, 1), "n_cases": len(seconds),
        "n_scored": len({r["case_id"] for r in rows}), "n_crashes": len(crashes), "crashes": crashes[:200],
        "case_seconds": {c: seconds[c] for c in ids if c in seconds}, "results": results})
    for key, r in results.items():
        if r["n"]:
            say(f"{key}: scored cases {r['n']}, with an answer {r['answered']}, true root first {r['top1']:.1%}, in the first 3 "
                f"{r['top3']:.1%}, in the first 10 {r['top10']:.1%}, median rank {r['median_rank']:g}")
    if alien:
        say("WARNING: modules from outside the version were used: " + "; ".join(sorted(alien)[:5]))
    if broken:
        say(f"{len(broken)} of {total} results are crashes or timeouts, the first: {broken[0]['error']}")
    # a version that only crashes fails the stage
    return 143 if state == "stopped" else 1 if total and len(broken) == total else 0


# ---------------------------------------------------------------------------- the test button

class Stub(types.ModuleType):
    """Stands in for a package the image lacks: it can be imported, and a test that uses it is skipped."""
    __path__: list = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        package = self.__name__.split(".")[0]

        def init(*a, **k):
            raise Missing(package)
        return type(name, (), {"__init__": init})


class StubFinder:
    """Last entry of sys.meta_path, so a package that exists is used."""

    def find_spec(self, name, path=None, target=None):
        return importlib.machinery.ModuleSpec(name, self, is_package=True) if name.split(".")[0] in OPTIONAL else None

    def create_module(self, spec):
        return Stub(spec.name)

    def exec_module(self, module):
        pass


def smoke_case() -> tuple[Path, str] | None:
    """(experiment folder, case id): a finished case with a fault on the smallest network; of its cases, the one that the
    simulation stage ranked best, so that a spoilt version shows."""
    best = None
    for d in sorted(C.EXP.glob("*")):
        for r in C.read_csv(d / "cases.csv") if (d / "cases.csv").is_file() else ():
            size = (int(float(r.get("n_sites") or 0)), d.name, r["case_id"].rsplit("/", 1)[0])
            case = d / "cases" / r["case_id"]
            if r.get("faults") and (best is None or size <= best[0]) \
                    and C.load_json(case / "status.json").get("state") == "done":
                was = C.load_json(case / "score.json").get("arms", {}).get("magneton", {}).get("rank") or 1 << 30
                best = min(best or (size, was, r["case_id"]), (size, was, r["case_id"]))
    return best and (C.EXP / best[0][1], best[2])


def self_test(version: str, dst: Path) -> int:
    """Import, magneton_runner/tests, smoke run on one real case.  The result file grows with every check."""
    checks = []
    protect(1)

    def put(name, state, detail="", s=0.0):
        checks.append({"name": name, "state": state, "detail": detail[:1000], "s": round(s, 2)})
        C.write_json(dst, {"state": "running", "checks": checks})
        say(f"{state:8}{name}" + (f": {detail}" if detail else ""))

    with tempfile.TemporaryDirectory(prefix="magneton_test_") as td:
        root, t = Path(td).resolve() / "code", time.monotonic()
        say(f"version {version}, md5 {A.digest(A.copy_files(A.files_of(version), root))}")
        arms, opts = None, A.run_options(version, {})
        variant = opts.pop("variant")
        try:
            Case, arms = load(root)
            for cls in arms.values():
                cls(variant, **opts)
            n = len([m for m in sys.modules if m.split(".")[0] in MODULES])
            put("import", "passed", f"{n} modules, all from this version", time.monotonic() - t)
        except BaseException as e:  # noqa: BLE001
            traceback.print_exc()
            put("import", "failed", cause(e, root), time.monotonic() - t)
            arms = None
        if arms:
            unit_tests(root, put)
            smoke(Path(td), root, Case, arms, variant, opts, put)
            if foreign(root):
                put("modules", "failed", "from outside the version: " + "; ".join(foreign(root)[:5]))
    count = {s: sum(c["state"] == s for c in checks) for s in ("passed", "failed", "skipped")}
    bad = next((c for c in checks if c["state"] == "failed"), None)
    run = next((c["detail"] for c in checks if c["name"] == "smoke run" and c["state"] == "passed"), "")
    text = f"{bad['name']} failed: {bad['detail']}" if bad else f"{count['passed']} checks passed" + \
        (f", {count['skipped']} skipped" if count["skipped"] else "") + (f". Smoke run on {run}" if run else "")
    C.write_json(dst, {"state": "failed" if bad else "passed", "summary": text[:600], "counts": count, "checks": checks})
    say(f"{'FAILED' if bad else 'PASSED'}: {text}")
    return 1 if bad else 0


def unit_tests(root: Path, put) -> None:
    """The plain test functions of magneton_runner/tests; the image has no pytest."""
    sys.meta_path.append(StubFinder())
    for f in sorted((root / "magneton_runner/tests").glob("test_*.py")):
        try:
            mod = importlib.import_module(f"magneton_runner.tests.{f.stem}")
        except BaseException as e:  # noqa: BLE001
            put(f.stem, "failed", cause(e, root))
            continue
        for name, fn in sorted(vars(mod).items()):
            if not name.startswith("test_") or not inspect.isfunction(fn) or fn.__module__ != mod.__name__:
                continue
            t = time.monotonic()
            try:
                if any(p.default is p.empty for p in inspect.signature(fn).parameters.values()):
                    raise Missing("pytest")
                fn()
                put(f"{f.stem}.{name}", "passed", "", time.monotonic() - t)
            except Missing as e:
                put(f"{f.stem}.{name}", "skipped", f"it needs the Python package {e}, which the image does not have")
            except BaseException as e:  # noqa: BLE001
                put(f"{f.stem}.{name}", "failed", cause(e, root), time.monotonic() - t)
    sys.meta_path.pop()


def smoke(tmp: Path, root: Path, Case: type, arms: dict, variant: str, opts: dict, put) -> None:
    """Both arms on window and onset of the smallest finished case; the simulation stage's rank stands next to each."""
    found = smoke_case()
    if not found:
        return put("smoke run", "skipped", "no experiment has a finished case with a fault yet")
    d, cid = found
    job = {"id": cid, "case": d / "cases" / cid, "out": tmp / "out", "tmp": tmp / "job",
           "protocols": {p: x[0] for p, x in A.protocol_table().items() if p in ("window", "onset")}}
    told = C.load_json(job["case"] / "score.json")

    def done(job, s, why):
        results, alien = collect(job, why, variant, opts)
        if (job["out"] / "output.log").is_file():
            say((job["out"] / "output.log").read_text(encoding="utf-8", errors="replace")[-4000:])
        bad = next((notes_of(r["res"]) for r in results if r["res"]["status"] in ("crashed", "timeout")), "") or \
            "; ".join(alien[:3]) or ("" if results else "the case has no algorithm_input.json")
        ranks = []
        for r in results if not bad else ():
            was = (told.get("arms" if r["protocol"] == "window" else "arms_onset") or {}).get(r["arm"])
            ranks.append(f"{r['protocol']} {r['arm']}: {rank(r['score'])}"
                         + (f", in the simulation stage {rank(was)}" if was else ""))
        put("smoke run", "failed" if bad else "passed", f"{d.name}, {cid}. " + (bad or "; ".join(ranks)), s)
    processes([job], 1, 200, lambda j: run_case(j, root, Case, arms, variant, opts, 45), done)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work")
    ap.add_argument("--run", "--tag", dest="run")
    ap.add_argument("--version", default="active", help="builtin, the name of a version, or active")
    ap.add_argument("--options-json", default="{}")
    ap.add_argument("--cases-json", default="")
    ap.add_argument("--protocols", default="window,onset")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--limit-s", type=float, help="time limit per result (default: twice budget_s plus 60 s)")
    ap.add_argument("--test", metavar="RESULT_JSON", help="test a version instead of running it")
    for name in ("variant", "conflict-gate", "tau", "interaction", "hitting-sets", "max-cardinality"):
        ap.add_argument(f"--{name}", help="same as in --options-json")
    a = ap.parse_args()
    if a.test:
        return self_test(A.resolve(a.version), Path(a.test))
    if not a.work or not a.run:
        ap.error("--work and --run are needed")
    return rerun(a)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except C.Bad as e:
        raise SystemExit(str(e))
