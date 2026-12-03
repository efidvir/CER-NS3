#!/usr/bin/env python3
"""Start the simulator for one experiment; every sim.sh calls this file (DESIGN.md section 5).

    exec <python> /opt/mwu/app/sim_wrap.py <work folder> "$@"

It adds what the runner does not pass, read from <work>/experiment.json (version 1 and 2): ``sim_flags``, ``--legacy=1``
for the model batch2, and ``ns3_log``.  The runner's own arguments come last and win.

* A case run (``--outDir=<work>/tmp/<case id with / as __>/bundle``) gets the live trace tmp/<..>/live.jsonl, and this
  file stays until it ends, because run_case.py deletes tmp/<..> soon after.  The files of SAVE, the per-second files of
  the option emit1s (as 1s_<name>.csv.gz) and the trace are saved as .gz in cases/<case id>/, with sim_build.json (what
  really ran).
* With ns3_log the debug build runs, and its messages are kept for a period of the simulated time (class NsLog).
* Every other run (probe, fault check) is started directly: release build, no trace, no NS_LOG.

SIGTERM, SIGINT and SIGHUP go to the simulator.  Its exit code, or the signal that ended it, is also the result of this
file, so the runner sees the same as without it.
"""
from __future__ import annotations

import ctypes
import fcntl
import gzip
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from mwdash import config

SAVE = ("pm_radio.csv", "pm_eth.csv", "vpn_paths.csv", "vpns.csv")
FLAG = re.compile(r"[A-Za-z][A-Za-z0-9]*")
#: NS_LOG value: Component=level|prefix:Component2=..., with * as wildcard
NS_LOG = re.compile(r"[A-Za-z0-9_*=|:.-]+")
#: size of the ns-3 log in all, and its first part, which is kept whatever the simulated time is
LOG_MAX, LOG_HEAD = 64 << 20, 2 << 20
#: the most that the time before the fault may fill, so that a verbose log still holds the fault itself
LOG_EARLY = 16 << 20
#: a log above this size is stored as sim.log.gz
LOG_PACK = 2 << 20
#: the period of the log when the experiment names none, seconds around the start of the fault
LOG_BEFORE, LOG_AFTER = 60, 300
#: real seconds between two messages while ns-3 lines are left out
SAY_S = 5.0
#: the simulator's own messages, such as "[MWU] simulated 3 h" and "[mw-unified] ERROR: ..", are always kept
OWN_LINE = re.compile(rb"^\[[A-Za-z0-9_-]+\] .*\n", re.M)
#: heads the last lines of a failed run, when they were left out of the log
LAST = b"[sim_wrap] last lines:\n"
#: simulated time at the beginning of an ns-3 line with prefix_time
LINE_TIME = re.compile(rb"^\+(\d+)\.\d+s ", re.M)


def stop(msg: str) -> None:
    raise SystemExit(f"[sim_wrap] ERROR: {msg}")


def settings(work: Path) -> dict:
    """experiment.json, {} when there is none.  A damaged file stops the run: its options would be lost without a word."""
    p = work / "experiment.json"
    if not p.exists():
        return {}
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        stop(f"{p} cannot be read ({e}); correct the file or create the experiment again")
    return cfg if isinstance(cfg, dict) else stop(f"{p} is not a JSON object; create the experiment again")


def release_binary(cfg: dict) -> str:
    """The release simulator.  Under run_case.py MWU_BINARY is this experiment's sim.sh, so a script is passed over;
    version 1 of the dashboard wrote the real path into experiment.json."""
    for b in (os.environ.get("MWU_BINARY"), cfg.get("binary"), str(config.APP.parent / "bin/mw-unified")):
        p = Path(str(b or "-")).resolve()
        if p.is_file() and os.access(p, os.X_OK) and p.suffix != ".sh" and config.DATA not in p.parents:
            return str(b)
    stop("the simulator is missing; build the image again (README.md section 8) or set MWU_BINARY")


def options(cfg: dict) -> list[str]:
    """The experiment's extra simulator options; the names and values are checked again here."""
    out = []
    for k, v in (cfg.get("sim_flags") or {}).items():
        v = "1" if v is True else "0" if v is False else str(v).strip()
        if not v:
            continue
        if not FLAG.fullmatch(str(k)) or not config.TOKEN.fullmatch(v):
            stop(f"simulator option {k}={v!r} in experiment.json is not allowed; correct it in the experiment's settings")
        out.append(f"--{k}={v}")
    return out + (["--legacy=1"] if cfg.get("model") == "batch2" else [])


def with_prefix(components: str) -> str:
    """Every component prints the simulated time and the node in front of its lines, because the log period needs the time.
    "**" and a name without "=" have all prefixes.  The components of image_info.json log_all_only understand stars only."""
    early, out = config.load_json(config.APP.parent / "image_info.json").get("log_all_only") or [], []
    for c in components.split(":"):
        name, _, value = c.partition("=")
        flags = value.split("|")
        if value and "**" not in flags and not {"*", "all", "prefix_all"} & set(flags[1:]):
            c += "|*" if name in early else "".join(
                f"|prefix_{x}" for x in ("time", "node") if x not in flags and f"prefix_{x}" not in flags)
        out.append(c)
    return ":".join(out)


def ns_log(cfg: dict) -> str:
    """The NS_LOG value of the experiment, "" when it is off."""
    c = cfg.get("ns3_log") or {}
    v = str(c.get("components") or "").strip() if isinstance(c, dict) and c.get("on") else ""
    if v and not NS_LOG.fullmatch(v):
        stop(f"ns-3 log components {v!r} are not allowed; use for example TcpSocketBase=level_info")
    if v and not os.access(config.BINARY_DEBUG, os.X_OK):
        stop("this image has no ns-3 debug build; switch the ns-3 log off or build the image with DEBUG_BUILD=1")
    return with_prefix(v)


def first_fault(text: str) -> float | None:
    return min((float(m[1]) for m in config.FAULT_TIME.finditer(text)), default=None)


def log_period(cfg: dict, work: Path, case: str) -> tuple[float, float, float | None]:
    """Simulated seconds (from, to) whose ns-3 lines are kept, and the start of the fault or None.  Without values: around
    the start of the case's first fault; a case without a fault takes the first fault of the experiment on the same network,
    else of the experiment, else 0."""
    given = []
    for k in ("from_s", "to_s"):
        v = cfg["ns3_log"].get(k)
        try:
            given.append(None if v in (None, "") else max(0.0, float(v)))
        except (TypeError, ValueError):
            stop(f"ns3_log.{k} is {v!r} in experiment.json; give seconds from the start of the simulation")
    rows = config.read_csv(work / "cases.csv")
    row = next(r for r in rows if r["case_id"] == case)
    near = [r for r in rows if r.get("topo_file") == row.get("topo_file")]
    t = next((t for t in (first_fault(";".join(r.get("faults") or "" for r in x)) for x in ([row], near, rows))
              if t is not None), None)
    a, b = (0.0, float(LOG_AFTER)) if t is None else (max(0.0, t - LOG_BEFORE), t + LOG_AFTER)
    if given[0] is not None:
        a, b = given[0], max(b, given[0] + LOG_AFTER)
    if given[1] is not None:
        b = given[1]
        if given[0] is None:
            a = min(a, max(0.0, b - LOG_AFTER))
    if b <= a:
        stop(f"the period of the ns-3 log ends at {clock(b)} and begins at {clock(a)}; give an end after the beginning")
    return a, b, t


def clock(t: float) -> str:
    """Simulated time as the pages write it: 00:29:00, +1d 02:00:00."""
    d, s = divmod(int(t), 86400)
    return (f"+{d}d " if d else "") + f"{s // 3600:02}:{s % 3600 // 60:02}:{s % 60:02}"


def case_of(work: Path, args: list[str]) -> str | None:
    """Case id of --outDir=<work>/tmp/<name>/bundle.  Topology names may contain "__", so the ids of cases.csv decide."""
    out = next((a.split("=", 1)[1] for a in reversed(args) if a.startswith("--outDir=")), "")
    p = Path(out).resolve()
    if not out or p.name != "bundle" or p.parent.parent != work / "tmp" or not (work / "cases.csv").is_file():
        return None
    return next((r["case_id"] for r in config.read_csv(work / "cases.csv")
                 if r["case_id"].replace("/", "__") == p.parent.name), None)


def pack(src: Path, dst: Path) -> bool:
    """gzip to a temporary name first: a reader of the case folder never sees half a file.  A file that cannot be saved
    does not fail the case."""
    if not src.is_file():
        return False
    tmp = dst.with_name(f".{dst.name}.tmp")
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo, \
                gzip.GzipFile(filename=src.name, mode="wb", fileobj=fo, compresslevel=5, mtime=0) as gz:
            shutil.copyfileobj(fi, gz, 1 << 20)
        os.replace(tmp, dst)
        return True
    except OSError as e:
        tmp.unlink(missing_ok=True)
        print(f"[sim_wrap] WARN: {dst.name} was not saved: {e}", flush=True)
        return False


class NsLog:
    """Copies the output of the NS_LOG build to our own: the first LOG_HEAD bytes, then the lines of the period (t0, t1) of
    the simulated time, up to LOG_MAX bytes in all and up to LOG_EARLY bytes before the start of a fault in the period.  The
    simulator's own lines always go on.  Every change is announced by one line "[sim_wrap] ...", and while lines are left
    out such a line comes every SAY_S real seconds."""

    def __init__(self, t0: float, t1: float, fault: float | None = None, out=None):
        self.t0, self.t1, self.out = t0, t1, out or sys.stdout.buffer
        self.fault = fault if fault is not None and t0 < fault < t1 else None       # None again once it is reached
        self.state, self.t, self.written, self.left_out, self.said = "head", 0, 0, 0, time.time()
        self.tail = b""                         # the last lines that were left out

    def say(self, msg: str) -> None:
        self.said = time.time()
        self.out.write(f"[sim_wrap] simulated time {clock(self.t)}: {msg}\n".encode())

    def to(self, state: str) -> None:
        """Enter a state and say so."""
        was, self.state = self.state, state
        if state == "wait" and was == "period":
            self.say(f"the time before the fault has filled {LOG_EARLY >> 20} MB; its further lines are left out until "
                     f"{clock(self.t0)}, when the experiment's fault starts")
        elif state == "wait":
            self.say(f"the first {self.written / 1e6:.0f} MB of the ns-3 log are kept; from here its lines are left out until "
                     f"{clock(self.t0)}")
        elif state == "full":
            self.say(f"the ns-3 log has reached its limit of {LOG_MAX >> 20} MB; its further lines are left out. Choose fewer "
                     "components, a level with less detail or a later start to see more")
        elif state == "after":
            self.say(f"the period of the ns-3 log ended at {clock(self.t1)}; its further lines are left out")
        elif was == "wait":
            self.say(f"the period of the ns-3 log begins, until {clock(self.t1)}")

    def cut(self, b: bytes, t: float) -> int:
        """Place of the first line at or after time t in a block of complete lines, its length when there is none."""
        tail = LINE_TIME.findall(b, max(0, b.rfind(b"\n+", 0, -1)))
        if not tail or int(tail[-1]) < t:
            return len(b)
        return next(m.start() for m in LINE_TIME.finditer(b) if int(m[1]) >= t)

    def keep(self, b: bytes) -> None:
        self.out.write(b)
        self.written += len(b)

    def drop(self, b: bytes) -> None:
        self.left_out += len(b)
        self.tail = (self.tail + b)[-(1 << 14):]
        if b[:1] == b"[" or b"\n[" in b:
            self.out.writelines(OWN_LINE.findall(b))
        if b and time.time() - self.said >= SAY_S:
            self.say(f"{self.left_out / 1e6:,.0f} MB of the ns-3 log left out so far" +
                     (f"; it goes on at {clock(self.t0)}" if self.state == "wait" else ""))

    def feed(self, b: bytes) -> None:
        """A block of complete lines."""
        while b:
            k = len(b)
            if self.state == "head" and k > LOG_HEAD - self.written:
                k = b.find(b"\n", max(0, LOG_HEAD - self.written - 1)) + 1
            elif self.state == "wait":
                k = self.cut(b, self.t0)
            elif self.state == "period":
                end, most = (self.t1, LOG_MAX) if self.fault is None else (self.fault, LOG_EARLY)
                k = self.cut(b, end)
                if k > most - self.written:
                    k = b.rfind(b"\n", 0, max(0, most - self.written)) + 1
            part, b = b[:k], b[k:]
            # time of the last line of this part: the last match after the last "\n+"
            last = LINE_TIME.findall(part, max(0, part.rfind(b"\n+", 0, -1)))
            self.t = int(last[-1]) if last else self.t
            if self.state in ("head", "period"):
                self.keep(part)
            else:
                self.drop(part)
            if self.state == "head" and self.written >= LOG_HEAD:
                self.to("wait" if self.t < self.t0 else "period" if self.t < self.t1 else "after")
            elif b:
                first = LINE_TIME.match(b)
                self.t = int(first[1]) if first else self.t
                if self.state == "wait":
                    self.to("period")
                elif self.fault is None:
                    self.to("after" if first and self.t >= self.t1 else "full")
                else:
                    fault, self.fault = self.fault, None
                    if self.t < fault:
                        self.t0 = fault
                        self.to("wait")
        self.out.flush()

    def copy(self, fd: int) -> list[bytes]:
        """Until the simulator closes the pipe.  ns-3 writes each piece of a line by itself, so the reader waits a moment
        and takes many at once.  Returns the last lines when they were left out, so that a crash message is not lost."""
        try:
            fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, 1 << 20)
        except OSError:                         # the system's limit for this user: the usual size works, only slower
            pass
        rest = b""
        while chunk := os.read(fd, 1 << 20):
            block, nl, rest = (rest + chunk).rpartition(b"\n")
            self.feed(block + nl)
            if len(chunk) < 1 << 19:
                time.sleep(0.02)
        if rest:
            self.feed(rest + b"\n")
        return self.tail.split(b"\n")[-41:] if self.state not in ("head", "period") else []


def pack_log(cdir: Path) -> None:
    """A long sim.log becomes sim.log.gz; sim.log keeps the simulator's own lines, the "[sim_wrap]" lines and the last lines
    of a failed run, because run_case.py, live.py and the people who look for an error read it."""
    log, own, size = cdir / "sim.log", b"", 0
    if not log.is_file() or log.stat().st_size <= LOG_PACK:
        return
    size = log.stat().st_size
    if not pack(log, cdir / "sim.log.gz"):
        return
    with open(log, "rb") as f:
        while b := f.read(1 << 22):
            b += f.readline()
            own += b"".join(OWN_LINE.findall(b))
        f.seek(max(0, size - (1 << 16)))
        last = f.read().partition(LAST)
    tmp = log.with_name(".sim.log.tmp")
    tmp.write_bytes(f"[sim_wrap] the whole log with the lines of ns-3 ({size / 1e6:.0f} MB) is sim.log.gz; these are the "
                    "simulator's own lines\n".encode() + (own.replace(LAST, b"") + LAST + last[2] if last[1] else own))
    os.replace(tmp, log)


def run(cmd: list[str], env: dict, log: NsLog | None) -> tuple[int, bool]:
    """(the simulator's return code, negative for a signal; somebody stopped this run)"""
    libc, got = ctypes.CDLL(None), []
    pipe = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT} if log else {}
    # prctl(PR_SET_PDEATHSIG): the simulator ends with this process, also when this one is killed with SIGKILL
    p = subprocess.Popen(cmd, env=env, preexec_fn=lambda: libc.prctl(1, signal.SIGTERM), **pipe)
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, lambda n, _: (got.append(n), p.send_signal(n)))
    tail = log.copy(p.stdout.fileno()) if log else []
    rc = p.wait()
    if rc and tail:
        sys.stdout.buffer.write(LAST + b"\n".join(tail) + b"\n")
    return rc, bool(got)


def main() -> int:
    if len(sys.argv) < 2:
        stop("usage: sim_wrap.py <work folder> <simulator arguments>")
    work, args = Path(sys.argv[1]).resolve(), sys.argv[2:]
    cfg = settings(work)
    binary, ns3, extra, case = release_binary(cfg), config.NS3, options(cfg), case_of(work, args)
    env = {k: v for k, v in os.environ.items() if k not in ("MWU_LIVE_TRACE", "NS_LOG")}
    env["LD_LIBRARY_PATH"] = f"{ns3}/build/lib"
    if case is None:                        # a probe or a check of faults: nobody reads its per-second files
        os.execve(binary, [binary, *(x for x in extra if not x.startswith("--emit1s=")), *args], env)

    names, log, period = ns_log(cfg), None, None
    if names:
        period = log_period(cfg, work, case)
        log = NsLog(*period)
        period = period[:2]
        print(f"[sim_wrap] ns-3 log {names}: the first {LOG_HEAD >> 20} MB, then the lines from {clock(period[0])} to "
              f"{clock(period[1])} of the simulated time, up to {LOG_MAX >> 20} MB in all", flush=True)
        binary, env["NS_LOG"] = config.BINARY_DEBUG, names
        env["LD_LIBRARY_PATH"] = f"{config.NS3_DEBUG}/build/lib"
    tmp, cdir = work / "tmp" / case.replace("/", "__"), config.inside(work / "cases", case)
    live = tmp / "live.jsonl"
    env["MWU_LIVE_TRACE"] = str(live)
    cmd = [binary, *extra, *args]
    info = {"binary": binary, "md5": config.md5_file(binary), "debug": bool(log), "options": extra, "cmd": cmd,
            "ns_log": names or None, "ns_log_period": period and [round(x) for x in period], "trace": None, "rc": None, "seconds": None}
    config.write_json(cdir / "sim_build.json", info)
    t0 = time.time()
    rc, stopped = run(cmd, env, log)
    sys.stdout.flush()
    if not stopped:     # after a stop the runner is gone and its folders may be, too: end at once
        info.update(rc=rc, seconds=round(time.time() - t0, 2), trace=live.is_file() and live.stat().st_size > 0)
        for src in ([tmp / "bundle" / f for f in SAVE] if rc == 0 else []) + [live]:
            pack(src, cdir / (src.name + ".gz"))
        if rc == 0:
            for src in sorted((tmp / "bundle/debug_1s").glob("*.csv")):
                pack(src, cdir / f"1s_{src.name}.gz")
        config.write_json(cdir / "sim_build.json", info)
        if log:
            pack_log(cdir)
    if rc < 0:          # end by the same signal as the simulator
        if -rc != signal.SIGKILL:
            signal.signal(-rc, signal.SIG_DFL)
        os.kill(os.getpid(), -rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
