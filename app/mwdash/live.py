"""Live view: what the runner and the simulator do right now, as server-sent events (DESIGN.md section 4.6).

Everything comes from files that the runner writes while it works: stages.json, progress.json, cases/<id>/status.json, the
logs in cases/<id>/ and logs/, and the simulator's trace tmp/<id>/live.jsonl (section 5), which sim_wrap.py saves as
cases/<id>/live.jsonl.gz.  Read positions are kept, so a long run is not read again and again.  The command lines in /proc
show whether a case that calls itself running has a process.  A case without a trace (version 1, LIVE_TRACE=0) gets ticks
from the "[MWU] simulated N h" lines of sim.log.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import select
import shutil
import socket
import time
import zlib
from collections import Counter
from pathlib import Path

from . import config
from .config import DATA, Bad, case_dir, need, read_csv
from .http import Req, Stream, route

#: stages of run_case.py in their order; the first ones have a log of their own
LOGS = {"sim": "sim.log", "writer": "writer.log", "validate": "validate.log", "orig_alarms": "orig_alarms.log",
        "translator": "translator.log", "translator_orig": "translator_orig.log"}
CASE_STAGES = (*LOGS, "archive", "magneton")
#: a stage that began before this server has ended with the earlier container, whatever stages.json says
START = time.time()
RECORDS, LINES = 2000, 500      # per event
HISTORY = 64 << 10              # bytes of a log that are sent on connect, and the largest backlog
POLL_S, SNAPSHOT_S, SYS_S, ALIVE_S = 0.5, 1.0, 3.0, 5.0
SIMULATED = re.compile(r"\[MWU\] simulated (\d+) h, wall ([\d.]+) s")
SUMMARY = re.compile(r"\[MWU\] fidelity=.* events=(\d+) wall_s=([\d.]+)")
LEFT_OUT = "[... {} bytes left out here; the whole file is under Files]"


# ---------------------------------------------------------------------------- growing files

class Tail:
    """New complete lines of a growing text file; a replaced or shortened file starts again.  ``back`` is the most that
    one call reads: the older part of a long log is left out, with a line that says so.

    sim_wrap.py replaces a long sim.log by a short one when the simulator has ended and keeps the whole as sim.log.gz: the
    reader gets the rest of the whole log and goes on behind the short one, so nothing begins again."""

    def __init__(self, path: Path, back: int = 0):
        self.path, self.back, self.ino, self.pos, self.rest = Path(path), back, None, 0, b""

    def read(self) -> tuple[bool, list[str]]:
        """(the file is new, its lines since the last call)"""
        head = []
        try:
            with open(self.path, "rb") as f:
                st = os.fstat(f.fileno())
                new = self.ino != st.st_ino or st.st_size < self.pos
                if new and self.ino and (whole := self.packed()) is not None:
                    self.ino, self.pos, (*lines, self.rest) = st.st_ino, st.st_size, whole.split(b"\n")
                    return False, texts(lines)
                if new:
                    self.ino, self.pos, self.rest = st.st_ino, 0, b""
                skip = st.st_size - self.pos - self.back
                if self.back and skip > 0:
                    f.seek(self.pos + skip)
                    f.readline()                        # the end of a cut line
                    head = [LEFT_OUT.format(skip)]
                    self.pos, self.rest = f.tell(), b""
                f.seek(self.pos)
                data = f.read(1 << 20)
        except OSError:
            self.ino = None
            return False, []
        self.pos += len(data)
        *lines, self.rest = (self.rest + data).split(b"\n")
        return new, head + texts(lines)

    def packed(self) -> bytes | None:
        """What <file>.gz has behind our place, None when there is no such file or it is shorter."""
        try:
            with gzip.open(f"{self.path}.gz") as f:
                if f.seek(self.pos) < self.pos:
                    return None
                data, skip = b"", 0
                while b := f.read(1 << 20):
                    data += b
                    if self.back and len(data) > self.back:
                        cut = data.find(b"\n", len(data) - self.back - 1) + 1 or len(data) - self.back
                        data, skip = data[cut:], skip + cut
                return self.rest + data if not skip else LEFT_OUT.format(skip).encode() + b"\n" + data
        except (OSError, EOFError, zlib.error):
            return None


def texts(lines: list[bytes]) -> list[str]:
    return [x.decode("utf-8", "replace").rstrip("\r")[:4000] for x in lines]


def last_lines(p: Path, n: int) -> list[str]:
    """The complete lines in the last n bytes of a file, [] when it is missing."""
    try:
        with open(p, "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - n))
            return f.read().decode("utf-8", "replace").split("\n")[:-1]
    except OSError:
        return []


def records(lines: list[str]) -> list[dict]:
    """JSON lines; a line that a killed simulator left unfinished is dropped."""
    out = []
    for x in lines:
        try:
            out.append(json.loads(x))
        except ValueError:
            pass
    return out


class Trace:
    """The records of one case in order: from tmp/<case>/live.jsonl while it runs, the rest from the saved live.jsonl.gz."""

    def __init__(self, d: Path, row: dict):
        self.dir, self.row = case_dir(d, row["case_id"]), row
        self.live = Tail(d / "tmp" / row["case_id"].replace("/", "__") / "live.jsonl")
        self.log = Tail(self.dir / "sim.log")
        self.sent, self.saved = 0, None     # lines sent so far; time stamp of the live.jsonl.gz that was read
        self.fresh = False                  # sim.log began (again) and no tick of it is sent yet

    def read(self) -> tuple[bool, list[dict]]:
        """(start again, new records)"""
        new, lines = self.live.read()
        if new or lines:
            self.sent = len(lines) + (0 if new else self.sent)
            return new, records(lines)
        if self.live.ino:
            return False, []
        gz = self.dir / "live.jsonl.gz"
        try:
            stamp = gz.stat().st_mtime_ns
            if stamp == self.saved:
                return False, []
            with gzip.open(gz, "rt", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except (OSError, EOFError, zlib.error, UnicodeDecodeError):     # missing or damaged
            return self.from_log()
        done = self.sent if self.sent <= len(lines) else 0
        self.saved, self.sent = stamp, len(lines)
        return not done, records(lines[done:])

    def from_log(self) -> tuple[bool, list[dict]]:
        """No trace: simulated hours and wall time from sim.log, marked "src":"sim.log"; nothing else is known.  A traced
        run writes live.jsonl before its first such line, so it never comes here with one."""
        new, lines = self.log.read()
        self.fresh |= new
        src, r, out = {"src": "sim.log"}, self.row, []
        for x in lines:
            if m := SIMULATED.match(x):
                out.append({"k": "tick", "t": int(m[1]) * 3600, "w": float(m[2]), **src})
            elif m := SUMMARY.match(x):
                out.append({"k": "end", "t": sim_seconds(r), "w": float(m[2]), "ev": int(m[1]), **src})
        if not out or not self.fresh:
            return False, out
        self.fresh = False
        return True, [{"k": "init", "v": 0, "sim_s": sim_seconds(r), "start_epoch": number(r.get("start_epoch")),
                       "fidelity": r["fidelity"], "seed": number(r.get("seed")), "nes": number(r.get("n_sites")),
                       "links": number(r.get("n_links")), **src}, *out]


def number(x) -> int | None:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def sim_seconds(row: dict) -> int:
    return round(float(row.get("sim_hours") or 0) * 3600)


# ---------------------------------------------------------------------------- state of the experiment

def workers(d: Path) -> tuple[bool, set[str]]:
    """(a program works on this folder, ids of the cases that run now), from the command lines of all processes."""
    folder, busy, ids = str(d), False, set()
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            a = p.read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:                 # ended in the meantime
            continue
        if any(x == folder or x.startswith(folder + "/") for x in a):
            busy = True
            if "--case-id" in a[:-1]:
                ids.add(a[a.index("--case-id") + 1])
    return busy, ids


class Machine:
    """Load of the computer; the processor share is the mean since the last call."""

    def __init__(self):
        self.last = self.times()

    @staticmethod
    def times() -> tuple[int, int]:
        try:
            v = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
            return sum(v) - v[3] - v[4], sum(v)
        except (OSError, ValueError, IndexError):
            return 0, 0

    def read(self) -> dict:
        """cpu and mem are shares (0..1) in use, sizes are bytes, load is the one-minute load average."""
        (b0, t0), (b1, t1) = self.last, self.times()
        self.last = (b1, t1)
        (total, free), disk = config.memory(), shutil.disk_usage(DATA)
        return {"cpu": round((b1 - b0) / (t1 - t0), 3) if t1 > t0 else None, "cpus": config.cpus(),
                "mem": round(1 - free / total, 3) if total and free is not None else None, "mem_total": total,
                "mem_available": free, "disk_free": disk.free, "disk_total": disk.total, "load": round(os.getloadavg()[0], 2)}


def simulated(d: Path, row: dict) -> dict | None:
    """Where the simulator is: the last ticks of the trace, else the last "[MWU] simulated" lines."""
    cid = row["case_id"]
    trace = last_lines(d / "tmp" / cid.replace("/", "__") / "live.jsonl", 64 << 10)
    t = [(r["t"], r["w"]) for r in records([x for x in trace if x.startswith('{"k":"tick"')])]
    if not t:
        log = last_lines(d / "cases" / cid / "sim.log", 16 << 10)
        t = [(int(m[1]) * 3600, float(m[2])) for m in map(SIMULATED.match, log) if m]
    if not t:
        return None
    (t0, w0), (t1, w1) = t[0], t[-1]
    rate = (t1 - t0) / (w1 - w0) if w1 > w0 else t1 / w1 if w1 else None
    return {"t": t1, "sim_s": sim_seconds(row), "wall_s": w1, "rate": rate and round(rate, 1)}


class Board:
    """stages, progress and cases of an experiment; a file is read again only when it changed."""

    def __init__(self, d: Path):
        self.d, self.memo, self.machine, self.busy, self.run_t0 = d, {}, Machine(), False, 0

    def file(self, p: Path, fn=lambda p: json.loads(p.read_text(encoding="utf-8"))):
        """(content, time of the last change), (None, None) when missing.  The runner does not write atomically: while a
        file is half written its last good content stays."""
        try:
            st = p.stat()
        except OSError:
            self.memo.pop(p, None)
            return None, None
        key, old = (st.st_mtime_ns, st.st_size), self.memo.get(p)
        if not old or old[0] != key:
            try:
                old = self.memo[p] = (key, fn(p), st.st_mtime)
            except (OSError, ValueError, KeyError):
                pass
        return (old[1], old[2]) if old else (None, None)

    def stages(self) -> dict:
        st, _ = self.file(self.d / "stages.json")
        st = {k: v for k, v in st.items() if isinstance(v, dict)} if isinstance(st, dict) else {}
        self.run_t0 = st.get("run", {}).get("t0", 0)        # only there while the stage runs
        # running or queued in the file, but started before this server and without a process: cut off by a restart
        cut = not self.busy and not any(v.get("state") == "running" and v.get("t0", 0) > START for v in st.values())
        return {k: {x: y for x, y in v.items() if x not in ("cmd", "env", "cwd", "t0")}
                | ({"state": "interrupted"} if cut and v.get("state") in ("running", "queued") else {})
                for k, v in st.items()}

    def case(self, row: dict, ids: set[str], validate: bool, now: float) -> dict:
        cid, done = row["case_id"], {}
        out = {"case_id": cid, "state": "waiting", "stage": None, "stage_since": None, "stages_s": done, "sim": None,
               "error": None}
        st, changed = self.file(self.d / "cases" / cid / "status.json")
        if not isinstance(st, dict):
            return out
        done = st.get("stages_s") or {}
        out.update(state=st.get("state") or "waiting", stages_s=done, stage=st.get("failed_stage"))
        if st.get("error"):
            out["error"] = f"{st.get('failed_stage') or ''}: {str(st['error'])[-300:]}"
        if out["state"] == "running":
            skip = {"validate": not validate, "archive": str(row.get("keep_insight")) != "1"}
            skip["orig_alarms"] = skip["translator_orig"] = str(row.get("orig_layer") or "0") != "1"
            # run_case.py saves status.json when a stage ends, so the next one began at that time
            out["stage"] = next((s for s in CASE_STAGES if s not in done and not skip.get(s)), "magneton")
            out["stage_since"] = round(changed, 1)
            if cid not in ids and now - changed > 3:
                out["state"] = "interrupted"
        if "sim" in done:
            s, w = sim_seconds(row), done["sim"]
            out["sim"] = {"t": s, "sim_s": s, "wall_s": w, "rate": round(s / w, 1) if w else None}
        elif out["state"] != "waiting":
            out["sim"] = simulated(self.d, row)
        return out

    def snapshot(self) -> dict:
        now, (self.busy, ids) = time.time(), workers(self.d)
        stages, rows = self.stages(), self.file(self.d / "cases.csv", read_csv)[0] or []
        cfg = self.file(self.d / "experiment.json")[0] or {}
        cases = [self.case(r, ids, cfg.get("validate", "fail") != "off", now) for r in rows]
        n = Counter(c["state"] for c in cases)
        p, changed = self.file(self.d / "progress.json")
        if not p or changed < self.run_t0:          # left by an earlier run
            p = {}
        progress = {k: p.get(k) for k in ("cases_finished", "cases_queued", "eta_s", "final", "elapsed_s", "jobs",
                                          "updated", "topo_jobs")}
        progress.update(running=(p.get("running") or {}) if self.busy else {}, total=len(rows), n_running=n["running"],
                        **{k: n[k] for k in ("done", "failed", "waiting", "interrupted")})
        return {"t_wall": round(now, 1), "stages": stages, "progress": progress, "sys": self.machine.read(), "cases": cases}


# ---------------------------------------------------------------------------- the stream

def left(conn: socket.socket) -> bool:
    """The browser closed the connection.  Without this look only a failed write would tell, and the port forwarding of
    Docker Desktop takes writes for half a minute after that."""
    try:
        return bool(select.select([conn], [], [], 0)[0]) and not conn.recv(1, socket.MSG_PEEK)
    except (OSError, ValueError):
        return True


def changes(snap: dict, old: list[dict] | None) -> dict:
    """The snapshot with the changed cases only; complete for the first one (old is None) and for another case list."""
    if old is None or [c["case_id"] for c in old] != [c["case_id"] for c in snap["cases"]]:
        return snap
    return {**snap, "partial": True, "n_cases": len(old), "cases": [c for c, o in zip(snap["cases"], old) if c != o]}


def follow(d: Path, row: dict | None, conn: socket.socket):
    """(event, data) pairs until the browser leaves or the experiment is gone; None is a keep-alive."""
    cid = row and row["case_id"]
    board, trace, tails, starts = Board(d), row and Trace(d, row), {}, {}
    if row:
        tails = {s: Tail(case_dir(d, cid) / f, HISTORY) for s, f in LOGS.items()}
        tails["case"] = Tail(d / "logs" / (cid.replace("/", "__") + ".log"), HISTORY)
        yield "trace", {"case_id": cid, "reset": True, "recs": []}
    shown, t_snap, t_shown, t_sent, t_open = None, 0.0, 0.0, 0.0, time.time()
    while (d / "experiment.json").is_file() and not left(conn):
        now, more = time.time(), False
        if now - t_snap >= SNAPSHOT_S:
            t_snap, snap = now, board.snapshot()
            key = [snap["stages"], snap["progress"], snap["cases"]]
            if key != shown or board.busy and now - t_shown >= SYS_S:
                yield "snapshot", changes(snap, shown and shown[2])
                shown, t_shown, t_sent = key, now, now
            for p in (d / "logs").glob("stage_*.log"):
                # a stage that runs again writes the same first lines into the same file: its start time tells
                src, began = "stage:" + p.stem[6:], snap["stages"].get(p.stem[6:], {}).get("started")
                if src not in tails or starts[src] != began:
                    starts[src], tails[src] = began, Tail(p, HISTORY)
        if trace:
            new, recs = trace.read()
            more = len(recs) > RECORDS
            for i in range(0, len(recs) or new, RECORDS):
                yield "trace", {"case_id": cid, "reset": new and not i, "recs": recs[i:i + RECORDS]}
                t_sent = now
        for src, t in tails.items():
            new, lines = t.read()
            old = new and now - t_open < 1                      # written before the browser came: the time of a line is unknown
            for i in range(0, len(lines) or new, LINES):        # a log that begins again is reported even while it is empty
                yield "log", {"src": src, "case_id": None if src.startswith("stage:") else cid, "reset": new and not i,
                              "old": old, "lines": lines[i:i + LINES]}
                t_sent = now
        if more:
            continue
        if now - t_sent >= ALIVE_S:
            t_sent = now
            yield None
        time.sleep(POLL_S)


@route("GET", "exp/{name}/stream")
def stream(rq: Req) -> Stream:
    d, cid, row = need(rq.p["name"]), rq.q.get("case"), None
    if cid:
        case_dir(d, cid)        # checks the form of the id
        rows = read_csv(d / "cases.csv") if (d / "cases.csv").is_file() else []
        row = next((r for r in rows if r["case_id"] == cid), None)
        if row is None:
            raise Bad(f"experiment '{d.name}' has no case {cid!r}; choose a case of its list")
    return Stream(follow(d, row, rq.handler.connection))
