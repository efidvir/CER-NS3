"""Answers about the cases of an experiment: alarms, PM, truth, reachability and Magneton ranks (DESIGN.md section 4.7).

Everything is computed from the files of a case folder, which are never changed.  All answers follow these rules:

* Nodes are simulator ids (nodes.csv), links are "a-b" as in links.csv.  Magneton speaks of the sites of
  algorithm_input.json; ``Input`` relates them through COMPS[].ne_ips and ne_map.csv, as runner/score.py does.
* ``t`` is seconds from the start of the simulation.
* null means that the file or the value is missing, [] means that the file has no such row.
* Fault-caused alarms are the rows that the no-fault twin (BASE, same seed) does not have: gates.py ``split_rows``.
* Alarms of events.csv are dated by the equipment.  Magneton's input is dated by the management system, which gets them
  later: ``obs`` reads it from the file that Magneton read.
* A Magneton answer of an earlier simulation of the case is left out and named in ``outdated`` (algorithms.score_rows).
* Ranks are runner/score.py ``score_result``.

Parsed files stay in memory (``Memo``) while their time and size do not change.  The only files written are the
alarm counts behind ``summary``, in /data/cache/analysis.
"""
from __future__ import annotations

import csv
import importlib
import importlib.util
import json
import math
import re
import statistics
import sys
import threading
import time
import traceback
import zlib
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from functools import cached_property, wraps
from pathlib import Path

import numpy as np

from . import algorithms
from .config import CACHE, CODE, LABELS, NAME, RUNNER, Bad, case_dir, load_json, need, read_csv, write_json
from .http import Req, route as http_route

BIN = 900                  # seconds of one PM interval
BUILTIN = "built-in"       # the Magneton run of the case pipeline (results/, results_onset/, ...)
MAX_ROWS = 20_000          # events per answer
MAX_TICKS = 2_000          # ticks of the live trace per replay
MAX_DIAGNOSES = 50
NO_SIGNAL = -99.0          # rsl_min without a signal: far transmitter off, or below the scale (StepRF of mw-unified.cc)
SEVERITIES = ("CRITICAL", "MAJOR", "MINOR", "WARNING", "INDETERMINATE")
#: cases.csv columns that must agree between a case and its no-fault twin
TWIN = ("topo_file", "seed", "sim_hours", "start_epoch", "background", "calib_file", "realism_skip")
#: PM column -> name in the answers
RADIO = {"rsl_min": "rsl_min", "rsl_max": "rsl_max", "tsl_max": "tsl_max", "mse_max": "mse_max", "xpi_min": "xpi_min",
         "acm_min_profile": "prof_min", "acm_max_profile": "prof_max", "es": "es", "ses": "ses", "uas": "uas",
         "bbe": "bbe"}
ETH = {"tput_avg_mbps": "tput_avg", "tput_peak_mbps": "tput_peak", "util_avg_pct": "util_avg",
       "util_peak_pct": "util_peak", "cap_avg_mbps": "cap_avg"}
#: metric -> table, column, how the bins are combined, unit, meaning
METRICS = {
    "uas": ("radio", "uas", "sum", "s", "unavailable seconds"),
    "es": ("radio", "es", "sum", "s", "errored seconds"),
    "mse": ("radio", "mse_max", "max", "dB", "highest MSE (0 = no lock)"),
    "rsl_drop": ("radio", "rsl_min", "drop", "dB", "fall of the received level (mean of the 15-minute minima)"),
    "util": ("eth", "util_avg", "max", "%", "highest 15-minute utilisation"),
    "tput_drop": ("eth", "tput_avg", "drop", "Mbit/s", "traffic lost (mean throughput)")}


def runner_module(name: str):
    """unified_sim/runner/<name>.py, loaded by path: its rules are used here, not copied."""
    spec = importlib.util.spec_from_file_location(f"mwu_runner_{name}", RUNNER / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


#: pandas reads the PM files.  Its import takes 1 to 10 s, so the server does not wait for it
threading.Thread(target=importlib.import_module, args=("pandas",), daemon=True).start()
G, S = runner_module("gates"), runner_module("score")
CATALOG = load_json(CODE / "unified_sim/writer/alarm_catalog.json").get("types") or {}


def route(pattern: str):
    """GET address.  A running case writes files while they are read: the user then gets a sentence, not a traceback."""
    def deco(fn):
        @wraps(fn)
        def answer(rq: Req):
            try:
                return fn(rq)
            except (OSError, EOFError, zlib.error, json.JSONDecodeError) as e:
                raise Bad(f"a file of this experiment cannot be read now ({type(e).__name__}: {e}); if it is running, "
                          "try again in a few seconds") from e
            except (LookupError, TypeError, ValueError, AttributeError, csv.Error) as e:
                traceback.print_exc()          # for the log of the container: it can also be a mistake in this module
                raise Bad(f"a file of this experiment is damaged or has an unknown form ({type(e).__name__}: {e}); run the "
                          "case again") from e
        http_route("GET", pattern)(answer)
        return answer
    return deco


# ---------------------------------------------------------------------------- memory

def stamp(p: Path | None) -> list[int] | None:
    """Modification time and size of a file, None when there is none."""
    try:
        s = Path(p).stat()
    except (OSError, TypeError):
        return None
    return [s.st_mtime_ns, s.st_size]


class Memo:
    """Values made from files, valid while the stamps of the files stay the same.

    At most ``keep`` values and ``mb`` megabytes stay, the least recently used go first.  Parallel requests for one value
    make it once; a value that is already there is returned without waiting."""

    lock = threading.RLock()

    def __init__(self, keep: int, mb: int = 1 << 20):
        self.keep, self.mb, self.d = keep, mb, {}

    def get(self, key, files: list, make):
        sig = [stamp(f) for f in files]
        hit = self.d.get(key)
        if hit is None or hit[0] != sig:
            with Memo.lock:
                hit = self.d.get(key)
                if hit is None or hit[0] != sig:
                    value = make()
                    hit = self.d[key] = [sig, value, time.monotonic()]
                    while len(self.d) > 1 and (len(self.d) > self.keep or sum(
                            getattr(v[1], "bytes", 0) for v in self.d.values()) > self.mb << 20):
                        del self.d[min(self.d, key=lambda k: self.d[k][2])]
        hit[2] = time.monotonic()
        return hit[1]


ROWS, NETS, INPUTS, EVENTS, OBS, LIVES, VPNS = Memo(40), Memo(24), Memo(12), Memo(24), Memo(8), Memo(12), Memo(12)
PMS = Memo(24, 400)


# ---------------------------------------------------------------------------- files of a case

class Net:
    """nodes.csv and links.csv of a case."""

    def __init__(self, d: Path):
        self.names = {int(r["id"]): r["name"] for r in read_csv(d / "nodes.csv")}
        self.links = {r["link_id"]: r for r in read_csv(d / "links.csv")}
        self.ids = list(self.links)
        self.index = {x: i for i, x in enumerate(self.ids)}

    def hops(self, roots) -> dict[int, int | None]:
        """Hops over the links from the nearest root; None for a site without a path to a root, {} without roots."""
        near = defaultdict(set)
        for r in self.links.values():
            near[int(r["a"])].add(int(r["b"]))
            near[int(r["b"])].add(int(r["a"]))
        dist = {n: 0 for n in roots if n in self.names}
        queue = deque(dist)
        while queue:
            n = queue.popleft()
            for m in near[n] - dist.keys():
                dist[m] = dist[n] + 1
                queue.append(m)
        return {n: dist.get(n) for n in self.names} if dist else {}


class Input:
    """What the answers need of algorithm_input.json: the window, the sites and their deviation scores."""

    def __init__(self, p: Path, ne_map: Path):
        with G.open_text(p) as f:
            text = f.read()
        part = sections(text, WINDOW=dict, COMPS=list, DEVICE_DEVIATIONS=dict)
        self.window = part["WINDOW"]
        self.comps = [{k: c.get(k) for k in ("id", "name", "ne_ips")} for c in part["COMPS"]]
        #: site id -> (score, its three strongest KPIs)
        self.deviation = {}
        for site, d in part["DEVICE_DEVIATIONS"].items():
            top = [(kpi, z, d["per_kpi"][kpi]) for kpi, z in (d.get("top_kpis") or [])[:3] if kpi in d["per_kpi"]]
            self.deviation[int(site)] = d.get("aggregate_score"), [
                {"kpi": kpi, "z": z, "before": k["baseline_mean"], "window": k["recent_mean"]} for kpi, z, k in top]
        #: site id of COMPS -> simulator node id
        self.node = nodes_of(self.comps, ne_map)


def nodes_of(comps: list[dict], ne_map: Path) -> dict[int, int | None]:
    """Site id of COMPS -> simulator node id.  A site is the NEs of one node; with several the most NEs decide."""
    node_of_ip, out = {r["ne_ip"]: int(r["node_id"]) for r in read_csv(ne_map)}, {}
    for c in comps:
        n = Counter(node_of_ip[ip] for ip in c.get("ne_ips") or [] if ip in node_of_ip)
        out[int(c["id"])] = min(n, key=lambda k: (-n[k], k)) if n else None
    return out


class Obs:
    """The alarms that Magneton read in one protocol: OBS of that protocol's algorithm_input.json."""

    def __init__(self, p: Path, ne_map: Path, start: int):
        with G.open_text(p) as f:
            part = sections(f.read(), WINDOW=dict, COMPS=list, OBS=list)
        w, node = part["WINDOW"], nodes_of(part["COMPS"], ne_map)
        t0 = seconds(w["start_utc"], start)
        sliced = w.get("slice_start_utc")
        self.span = [seconds(sliced, start), seconds(w["slice_end_utc"], start)] if sliced else \
            [t0, seconds(w["end_utc"], start)]
        #: alarms of equipment that is no site of the input.  The translator counts them for the whole window, so a slice of
        #: it knows the number only when that is 0
        n = w.get("symptoms_skipped_offtopology")
        self.skipped = n if not sliced or n == 0 else None
        rows, self.n_orig = [], 0
        for s in (x for o in part["OBS"] for x in o.get("symptoms") or []):
            sev, t = str(s.get("category") or "").upper(), t0 + s["rel_time"]
            rows.append([int(t) if t == int(t) else t, node.get(int(s["location"])), node.get(int(s.get("peer") or 0)),
                         *(sys.intern(str(s.get(k) or "")) for k in ("type", "name")), sev if sev in SEVERITIES else None])
            self.n_orig += (s.get("parameters") or {}).get("origin") == "sim-orig"
        self.rows = sorted(rows, key=lambda r: r[0])


def sections(text: str, **want) -> dict:
    """Top-level sections of an algorithm_input.json text by name and type.  Decoding only these takes a tenth of the time
    and memory of the whole file (10 MB at 190 sites)."""
    out, dec = {}, json.JSONDecoder()
    for name, kind in want.items():
        i = text.find(f'"{name}": ')
        try:
            out[name] = dec.raw_decode(text, i + len(name) + 4)[0] if i >= 0 else None
        except ValueError:
            out[name] = None
        if not isinstance(out[name], kind):          # written with other separators: read everything
            full = json.loads(text)
            return {n: full.get(n) or k() for n, k in want.items()}
    return out


def event_list(c: "Case") -> list[dict]:
    """The rows of a case's events.csv; the error of a damaged file names the case and the file."""
    p = G.find_file(c.dir, "events.csv")
    try:
        return G.read_dicts(p)
    except (OSError, EOFError, zlib.error, ValueError, csv.Error) as e:
        raise Damaged(f"{p.name} of {c.id} cannot be read ({type(e).__name__}: {e})") from e


class Damaged(Bad):
    """A file of the simulator that cannot be read."""


class Events:
    """events.csv as arrays, one row per alarm: t, end (-1 = open until the end, = t for an instant event), node, link
    (index in links.csv, -1 = none), carrier (0 = none), key and state (index), fault (1, 0, -1 = no twin)."""

    STATES = ("EVENT", "CLEARED", "RAISED")

    def __init__(self, c: "Case", twin: "Case | None"):
        ev = event_list(c)
        #: rows of the twin that the case does not have: background alarms the fault has suppressed
        new, self.suppressed = set(), 0 if twin else None
        if twin and twin.id != c.id:
            added, gone = G.split_rows(ev, event_list(twin))
            new, self.suppressed = {id(r) for r in added}, len(gone)
        self.keys = sorted({r["alarm_key"] for r in ev})
        key, link, n = {k: i for i, k in enumerate(self.keys)}, c.net.index, len(ev)

        def col(fn, kind=np.int32):
            return np.fromiter((fn(r) for r in ev), kind, n)
        self.t = col(lambda r: int(r["raised"]) - c.start)
        self.state = col(lambda r: self.STATES.index(r["state"]), np.int8)
        self.end = col(lambda r: int(r["cleared"] or 0) - c.start if r["cleared"] else -1)
        self.end = np.where(self.state == 0, self.t, self.end)
        self.node = col(lambda r: int(r["ne_id"]))
        self.link = col(lambda r: link.get(r["link_id"], -1))
        self.carrier = col(lambda r: int(r["carrier"] or 0), np.int16)
        self.key = col(lambda r: key[r["alarm_key"]], np.int16)
        self.fault = col(lambda r: id(r) in new, np.int8) if twin else np.full(n, -1, np.int8)


class Table:
    """pm_radio.csv or pm_eth.csv as one matrix [row, bin] per column; a row is (link index, carrier, side), the Ethernet
    table has carrier 0, a missing bin is NaN."""

    def __init__(self, p: Path, cols: dict, c: "Case"):
        import pandas as pd
        df = pd.read_csv(p, usecols=lambda x: x in cols or x in ("link_id", "carrier", "side", "t_end"),
                         dtype={**dict.fromkeys(cols, np.float32), "link_id": "category", "side": "category"})
        self.bins = c.sim_s // BIN
        df["bin"] = (df["t_end"] - c.start) // BIN - 1
        links = np.array([c.net.index.get(x, -1) for x in df["link_id"].cat.categories], int)
        df["link"] = links[df["link_id"].cat.codes]
        df = df[(df["link"] >= 0) & (df["bin"] >= 0) & (df["bin"] < self.bins)]
        code = df["link"].to_numpy() * 128 + (df["side"] == "Z").to_numpy()
        if "carrier" in df:
            code = code + df["carrier"].to_numpy() * 2
        used = np.zeros(len(c.net.ids) * 128, bool)
        used[code] = True
        self.rows = [(u // 128, u % 128 // 2, "AZ"[u % 2]) for u in np.flatnonzero(used).tolist()]
        self.index = {r: i for i, r in enumerate(self.rows)}
        cell = (np.cumsum(used) - 1)[code] * self.bins + df["bin"].to_numpy()
        self.v = {}
        for x, name in cols.items():
            m = np.full(len(self.rows) * self.bins, np.nan, np.float32)
            if x in df:
                m[cell] = df[x].to_numpy()
            self.v[name] = m.reshape(len(self.rows), self.bins)
        self.bytes = sum(m.nbytes for m in self.v.values())


class Live:
    """The records of live.jsonl.gz that the replay shows (DESIGN.md section 5); alarms come from events.csv."""

    def __init__(self, p: Path, net: Net):
        self.links, self.power, ticks = [], [], []
        with G.open_text(p) as f:
            for line in f:
                if '"k":"al"' in line or '"k":"cl"' in line or '"k":"rf"' in line:      # most lines, not needed here
                    continue
                try:
                    r = json.loads(line)
                    k = r.get("k")
                    if k == "ln":
                        self.links.append([r["t"], net.index[r["l"]], r["up"]])
                    elif k == "pw":
                        self.power.append([r["t"], r["ne"], r["on"]])
                    elif k == "tick":
                        ticks.append({x: v for x, v in r.items() if x not in ("k", "w")})
                except (ValueError, KeyError, AttributeError):     # the last line of a killed run can be cut
                    continue
        self.step = math.ceil(len(ticks) / MAX_TICKS) or 1
        self.ticks = ticks[::self.step]


def vpn_table(c: "Case") -> dict[int, dict]:
    """{vpn id: {src, dst, .. of vpns.csv, "paths": [(t, [node ids])]}} from vpn_paths.csv, which has a row for each change of a
    path ("none" = no path), and vpns.csv, which older runs do not have: then the first path names the two ends."""
    paths, inv = (G.find_file(c.dir, f"{x}.csv") for x in ("vpn_paths", "vpns"))
    if paths is None:
        raise Bad("the VPN paths of this case were not kept: experiments of the first dashboard have none, and neither has a "
                  "run without VPN traffic")

    def make():
        out = {int(r["vpn_id"]): {"src": int(r["src"]), "dst": int(r["dst"]), "kind": r.get("kind"),
                                  "share": float(r["share"]) if r.get("share") else None, "paths": []}
               for r in (G.read_dicts(inv) if inv else ())}
        for r in G.read_dicts(paths):
            p = [] if r["path"] == "none" else [int(x) for x in r["path"].split(";")]
            v = out.setdefault(int(r["vpn_id"]), {"src": None, "dst": None, "kind": None, "share": None, "paths": []})
            v["paths"].append((int(r["t"]) - c.start, p))
            if p and v["src"] is None:
                v["src"], v["dst"] = p[0], p[-1]
        return out
    return VPNS.get(c.dir, [paths, inv], make)


def twin_key(row: dict) -> tuple:
    """The values of TWIN, numbers as numbers: "24" and "24.0" are the same."""
    def value(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return x or ""
    return tuple(value(row.get(k)) for k in TWIN)


def case_rows(exp: Path) -> tuple[dict, dict]:
    """({case id: row of cases.csv}, {twin_key: [rows without a fault]})."""
    f = exp / "cases.csv"

    def make():
        rows, bases = {r["case_id"]: r for r in read_csv(f)} if f.is_file() else {}, defaultdict(list)
        for r in rows.values():
            if not r["faults"]:
                bases[twin_key(r)].append(r)
        return rows, dict(bases)
    return ROWS.get(f, [f], make)


def record(p: Path) -> dict:
    """A JSON object; {} when the file is missing, damaged or something else."""
    x = load_json(p)
    return x if isinstance(x, dict) else {}


class Case:
    """One case: its row of cases.csv and its folder, whatever is in it so far.  ``known`` = cases that are there already, so
    that a request about all of them opens each twin once."""

    def __init__(self, name: str, cid: str, known: "dict[str, Case] | None" = None):
        self.exp, self.id, self.known = need(name), cid, known or {}
        self.dir = case_dir(self.exp, cid)
        rows, self.bases = case_rows(self.exp)
        self.row = rows.get(cid) or load_json(self.dir / "provenance.json").get("case")
        if not self.row:
            raise Bad(f"experiment '{name}' has no case {cid!r}; choose a case of its list")

    @cached_property
    def status(self) -> dict:
        return record(self.dir / "status.json")

    @cached_property
    def state(self) -> str | None:
        """State of status.json, None before the run; "interrupted" when it says running and the run stage has ended."""
        s = self.status.get("state")
        if s == "running":
            from .experiments import running
            return s if running(self.exp) == "run" else "interrupted"
        return s

    @cached_property
    def manifest(self) -> dict:
        return record(self.dir / "manifest.json")

    @cached_property
    def start(self) -> int:
        return int(self.manifest.get("start_epoch") or float(self.row["start_epoch"]))

    @cached_property
    def sim_s(self) -> int:
        return int(self.manifest.get("sim_seconds") or float(self.row["sim_hours"]) * 3600)

    @cached_property
    def net(self) -> Net:
        files = [self.dir / "nodes.csv", self.dir / "links.csv"]
        if not all(f.is_file() for f in files):
            raise Bad("this case has no network files yet; run it first")
        return NETS.get(self.dir, files, lambda: Net(self.dir))

    @cached_property
    def simulated(self) -> bool:
        """run_case.py writes sim_rows after events.csv.gz is complete."""
        return bool(self.status.get("sim_rows") or self.status.get("state") == "done") \
            and G.find_file(self.dir, "events.csv") is not None

    @cached_property
    def twin(self) -> "Case | None":
        """The simulated no-fault case with the same seed and settings; a no-fault case is its own twin.

        The other fidelity serves when there is no twin of the same one: alarms and radio PM are the same at both
        (measured: gates.py fidelity), the Ethernet counters are not."""
        if not self.row.get("faults"):
            return self if self.simulated else None
        for r in sorted(self.bases.get(twin_key(self.row), ()), key=lambda r: r["fidelity"] != self.row["fidelity"]):
            t = self.known.get(r["case_id"]) or Case(self.exp.name, r["case_id"])
            if t.simulated:
                return t
        return None

    @cached_property
    def faults(self) -> list[dict] | None:
        """Truth records of truth.json; before the run the planned ones of preview/ (4.4), None when there is no plan."""
        if self.truth is not None:
            return [{"id": t["id"], "label": LABELS.get(t["id"], t["id"]), "spec": t.get("spec"), "target": t.get("target"),
                     "params": t.get("params") or {}, "t0": t.get("t0"), "t1": t.get("t1"),
                     "root_nodes": t.get("root_ne_ids") or [], "root_links": t.get("root_link_ids") or [],
                     "affected_nodes": t.get("affected_ne_ids") or [], "affected_links": t.get("affected_link_ids") or [],
                     "notes": t.get("notes") or [], "component": t.get("component"), "vpn_ids": t.get("vpn_ids") or [],
                     **({"detail": t["label"]} if t.get("label") else {})}
                    for t in self.truth if t.get("id") != "BG"]
        if not self.row.get("faults"):
            return []
        plan = record(self.exp / "preview" / f"{self.row['set']}__{self.row['topo']}.json").get(self.id)
        return plan and [{"component": None, "vpn_ids": [], **t, "notes": t.get("notes") or []} for t in plan]

    @cached_property
    def truth(self) -> list | None:
        t = load_json(self.dir / "truth.json", 0)
        return t if isinstance(t, list) else None

    @cached_property
    def roots(self) -> list[int]:
        """Simulator ids of the true root elements, counted as in score.py: a root link stands for both ends, except for the
        moving field (P-14), whose root is the centre alone."""
        out = set()
        for t in self.faults or []:                  # the elements of a planned fault can be unknown (null)
            out.update(t["root_nodes"] or [])
            if t["id"] != S.FIELD_FAULT:
                out.update(int(x) for link in t["root_links"] or [] for x in str(link).split("-"))
        return sorted(out)

    @cached_property
    def span(self) -> tuple[int, int] | None:
        """First start and last end of the faults."""
        f = self.faults or []
        return (min(t["t0"] for t in f), max(t["t1"] for t in f)) if f else None

    @cached_property
    def input(self) -> Input | None:
        """None until the translator is done: run_case.py writes ``window`` into status.json after it."""
        p, m = G.find_file(self.dir, "algorithm_input.json"), self.dir / "ne_map.csv"
        ready = p and m.is_file() and (self.status.get("window") or self.status.get("state") == "done")
        return INPUTS.get(self.dir, [p, m], lambda: Input(p, m)) if ready else None

    def obs(self, proto: str) -> Obs | None:
        """What Magneton read in this protocol; None when the case does not have that input."""
        p, m = G.find_file(self.dir / algorithms.protocol_table()[proto][0], "algorithm_input.json"), self.dir / "ne_map.csv"
        return OBS.get((self.dir, proto), [p, m], lambda: Obs(p, m, self.start)) if p and m.is_file() else None

    @cached_property
    def events(self) -> Events:
        if not self.simulated:
            raise Bad("this case has no alarms yet; run it first")
        tw = self.twin
        files = [G.find_file(x.dir, "events.csv") if x else None for x in (self, tw)]
        return EVENTS.get(self.dir, files, lambda: Events(self, tw))

    def pm(self, kind: str) -> Table | None:
        """The "radio" or "eth" PM; None when the case has no such file (experiments of the first version)."""
        p = G.find_file(self.dir, f"pm_{kind}.csv") if self.simulated else None
        return PMS.get((self.dir, kind), [p], lambda: Table(p, RADIO if kind == "radio" else ETH, self)) if p else None

    @cached_property
    def live(self) -> Live | None:
        p = self.dir / "live.jsonl.gz"
        return LIVES.get(self.dir, [p], lambda: Live(p, self.net)) if self.simulated and p.is_file() else None


# ---------------------------------------------------------------------------- query values

def case_of(rq: Req) -> Case:
    return Case(rq.p["name"], rq.need("case")[0])


def number(rq: Req, key: str, default=None):
    v = rq.q.get(key)
    if v in (None, ""):
        return default
    try:
        x = float(v)
    except ValueError:
        x = math.nan
    if not math.isfinite(x):
        raise Bad(f"{key}={v!r}: give a number")
    return x


def span_of(rq: Req, c: Case) -> tuple[float, float]:
    """from and to in seconds; by default the fault window, for a case without a fault its analysis window, and the whole run
    when that window lies outside."""
    a, b = c.span or times(c)["win"]
    if a >= c.sim_s or b <= 0:
        a, b = 0, c.sim_s
    a, b = number(rq, "from", a), number(rq, "to", b)
    a, b = max(0, a), min(b, c.sim_s)
    if a >= b:
        raise Bad(f"from={a:g} to={b:g}: choose a time range inside 0..{c.sim_s} s, with from before to")
    return a, b


def pick(rq: Req, key: str, choices, default: str) -> str:
    """A query value that must be one of the choices; without it the default, or the first choice when that is missing."""
    choices = list(choices) or [default]
    v = rq.q.get(key) or (default if default in choices else choices[0])
    if v not in choices:
        raise Bad(f"{key}={v!r} is not available; choose one of: {', '.join(choices)}")
    return v


def link_of(rq: Req, c: Case) -> int:
    v = rq.need("link")[0]
    if v not in c.net.index:
        raise Bad(f"link {v!r} is not in this topology; links are written a-b as in links.csv")
    return c.net.index[v]


def nums(a, digits: int = 3) -> list:
    """An array as JSON values: NaN becomes null, whole numbers become integers."""
    return [None if x != x else int(x) if x == int(x) else round(x, digits) for x in np.asarray(a, np.float64).tolist()]


# ---------------------------------------------------------------------------- one case

def alarm(key: str, style: str = "") -> dict:
    """Title and severity of an alarm key, as the Insight writer takes them from alarm_catalog.json."""
    e = CATALOG.get(key) or {}
    return {"title": e.get("DESCRIPTION") or key,
            "severity": (e.get("severity_by_operator") or {}).get(style) or e.get("SEVERITY")}


def seconds(utc: str | None, start: int) -> int | None:
    """'2030-01-06 14:00:00' (UTC) -> seconds from the start."""
    try:
        return int(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).timestamp()) - start
    except (TypeError, ValueError):
        return None


def times(c: Case) -> dict:
    """The windows Magneton reads.  The translator's own values count; before it ran, cases.csv does (its start rounded
    down to 15 minutes, as the translator does).  ``onset`` is null when that slice begins after the simulation, as it can in a
    case without a fault."""
    r, w = c.row, c.input.window if c.input else {}
    t0 = seconds(w.get("start_utc") or r.get("win_start_utc"), c.start)
    t0 = 0 if t0 is None else t0 // BIN * BIN
    t1 = seconds(w.get("end_utc"), c.start) or t0 + int(float(r.get("win_hours") or 0) * 3600)
    b0 = seconds(w.get("baseline_start_utc"), c.start)
    b0 = t0 - int(float(r.get("win_baseline_hours") or 0) * 3600) if b0 is None else b0
    on = c.status.get("window_onset") or {}
    o0 = seconds(on.get("slice_start_utc"), c.start)
    o0 = int(float(r.get("fault_t0") or 50400)) if o0 is None else o0       # run_case.py DEFAULT_ONSET_S
    return {"start_epoch": c.start, "sim_s": c.sim_s, "win": [t0, t1], "baseline": [b0, t0],
            "onset": [o0, seconds(on.get("slice_end_utc"), c.start) or o0 + BIN] if o0 < c.sim_s else None,
            "fault": c.span and list(c.span)}


def label_of(c: Case) -> dict | None:
    """score.py's label, None until the translator has written algorithm_input.json."""
    return S.label_for(c.dir, c.input.comps) if c.truth is not None and c.input else None


def run_names(exp: Path) -> list[str]:
    return sorted(p.name for p in (exp / "magneton_runs").glob("*") if p.is_dir() and NAME.fullmatch(p.name)
                  and p.name != BUILTIN)


def outdated(c: Case) -> list[str]:
    """The Magneton runs that answered this case before it was simulated again (or edited): their answers belong to an
    earlier simulation."""
    end = c.status.get("finished") or "0"
    return [r for r in run_names(c.exp) if (c.exp / "magneton_runs" / r / c.id).is_dir()
            and (c.status.get("state") != "done" or end > algorithms.run_start(c.exp, r))]


def results(c: Case):
    """(run, protocol, arm, result file, what was recorded about the arm) of every Magneton answer for this simulation of the
    case.  A crashed arm has a record and no file."""
    for proto, folder in S.PROTOCOL_RESULTS.items():
        seen = c.status.get("algorithms" if proto == "window" else f"algorithms_{proto}") or {}
        for arm in sorted({*seen, *(p.stem for p in (c.dir / folder).glob("*.json"))}):
            yield BUILTIN, proto, arm, c.dir / folder / f"{arm}.json", seen.get(arm) or {}
    old = outdated(c)
    for run in (r for r in run_names(c.exp) if r not in old):
        base = c.exp / "magneton_runs" / run / c.id
        seen = {(r["protocol"], r["arm"]): r for r in algorithms.run_scores(c.exp, run) if r["case_id"] == c.id}
        order = list(S.PROTOCOL_RESULTS)
        for proto, arm in sorted({*seen, *((p.parent.name, p.stem) for p in base.glob("*/*.json"))},
                                 key=lambda x: (order.index(x[0]) if x[0] in order else 9, x)):
            yield run, proto, arm, base / proto / f"{arm}.json", seen.get((proto, arm)) or {}


def finite(x):
    """JSON from a Magneton version can hold NaN or Infinity, which no browser reads: they become null."""
    if isinstance(x, dict):
        return {k: finite(v) for k, v in x.items()}
    if isinstance(x, list):
        return [finite(v) for v in x]
    return None if isinstance(x, float) and not math.isfinite(x) else x


def answers(c: Case, label: dict | None) -> list[dict]:
    """Every Magneton answer with its rank and its candidates as simulator nodes.  A candidate that belongs to no node has
    id and node null and Magneton's own name.  A result file that cannot be used gives the status "unreadable"."""
    out, summaries = [], {BUILTIN: {}}
    for run, proto, arm, path, seen in results(c) if c.input else ():
        if run not in summaries:
            summaries[run] = load_json(c.exp / "magneton_runs" / run / "summary.json")
        info, one = summaries[run], {"run": run, "protocol": proto, "arm": arm}
        one["version"] = info.get("version") or "builtin"
        try:
            one.update(answer(c, label, finite(load_json(path)), info, seen))
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            one.update({"options": {}, "status": "unreadable", "rank": None, "universe": None, "runtime_s": None,
                        "notes": f"the result file {proto}/{arm}.json does not have the form of magneton_runner/schema.py "
                                 f"({type(e).__name__}: {e})", "ranking": [], "diagnoses": [], "n_diagnoses": 0})
        out.append(one)
    return out


def answer(c: Case, label: dict | None, res: dict, info: dict, seen: dict) -> dict:
    """One result file; ``res`` is {} for an arm that left none."""
    sc = S.score_result(res or None, label) if label and label["scoreable"] else {}

    def place(site, name) -> tuple:
        n = c.input.node.get(int(site))
        return n, c.net.names.get(n) if n is not None else name or str(site)
    ranking, groups = [], []
    for i, x in enumerate(res.get("ranking") or [], 1):
        n, name = place(x["id"], x.get("name"))
        ranking.append({"id": n, "node": n, "site": x["id"], "name": name, "rank": i, "score": x.get("score"),
                        "evidence": x.get("evidence") or {}})
    for g in (res.get("diagnoses") or [])[:MAX_DIAGNOSES]:
        own = dict(zip(g["components"], g.get("names") or []))
        p = [place(s, own.get(s)) for s in g["components"]]
        groups.append({"components": [x[0] for x in p], "names": [x[1] for x in p], "probability": g.get("probability")})
    return {"options": {"variant": res.get("variant") or info.get("variant"),
                        **(res.get("options") or info.get("options") or {})},
            "status": res.get("status") or seen.get("status") or "missing", "rank": sc.get("rank"),
            "universe": sc.get("universe") or res.get("universe_size"), "runtime_s": res.get("runtime_s"),
            "notes": res.get("notes") or seen.get("notes") or "", "ranking": ranking, "diagnoses": groups,
            "n_diagnoses": len(res.get("diagnoses") or [])}


def alarms(c: Case) -> dict:
    """Counts per alarm key, site and time."""
    e, known = c.events, c.twin is not None
    mine = e.fault == 1
    keys, nodes = Counter(e.key.tolist()), Counter(e.node.tolist())
    fkeys, fnodes, first = Counter(e.key[mine].tolist()), Counter(e.node[mine].tolist()), {}
    for n, t in zip(e.node[mine].tolist(), e.t[mine].tolist()):
        first[n] = min(t, first.get(n, t))
    bin_s = next((b for b in (60, 300, 900, 3600, 21600) if c.sim_s / b <= 300), 86400)
    size = math.ceil(c.sim_s / bin_s)
    slot = np.clip(e.t // bin_s, 0, size - 1)
    style = c.row.get("writer_style") or ""
    return {"total": len(e.t), "fault_caused": int(mine.sum()) if known else None, "suppressed": e.suppressed,
            "by_key": [{"key": e.keys[k], **alarm(e.keys[k], style), "n": n, "fault": fkeys[k] if known else None}
                       for k, n in sorted(keys.items(), key=lambda x: (-x[1], x[0]))],
            "by_node": [{"id": k, "n": n, "fault": fnodes[k] if known else None, "first_fault_t": first.get(k)}
                        for k, n in sorted(nodes.items(), key=lambda x: (-fnodes[x[0]], -x[1], x[0]))],
            "timeline": {"bin_s": bin_s, "all": np.bincount(slot, minlength=size).tolist(),
                         "fault": np.bincount(slot[mine], minlength=size).tolist() if known else None}}


@route("exp/{name}/case")
def case_answer(rq: Req):
    """Everything about one case, also while it waits or runs: what is missing is null.  An events file that cannot be read
    leaves the alarms out (have.events_error says why); truth, map and Magneton's answers stay."""
    c = case_of(rq)
    label, on_map, al, broken = label_of(c), (c.dir / "links.csv").is_file(), None, None
    if c.simulated:
        try:
            al = alarms(c)
        except (Bad, LookupError, TypeError, ValueError) as e:
            broken = str(e) if isinstance(e, Bad) else f"events.csv of {c.id} has a damaged row ({type(e).__name__}: {e})"
    have = {"events": al is not None, "events_error": broken, "base_twin": c.twin is not None,
            "live": (c.dir / "live.jsonl.gz").is_file(), "insight": (c.dir / "insight.tgz").is_file(),
            "deviation": c.input is not None, "vpns": G.find_file(c.dir, "vpn_paths.csv") is not None}
    for k, x in (("pm", c), ("twin_pm", c.twin)):
        have[k] = bool(x and x.simulated and (G.find_file(x.dir, "pm_radio.csv") or G.find_file(x.dir, "pm_eth.csv")))
    return {"case": c.row, "status": {**c.status, "state": c.state}, "times": times(c), "twin": c.twin and c.twin.id,
            "truth": c.faults, "truth_from": "run" if c.truth is not None else "preview" if c.faults is not None else None,
            "background": None if c.truth is None else
            [{k: t.get(k) for k in ("kind", "target", "t0", "t1", "params")} for t in c.truth if t.get("id") == "BG"],
            "label": {"scoreable": bool(c.roots), "root_nodes": c.roots,
                      "sites": label and sorted({c.input.node[s] for s in label["sites"]}),
                      "unmapped": label and label["unmapped"], "site_ids": label and label["sites"]},
            "hops": c.net.hops(c.roots) if on_map else {}, "alarms": al, "have": have,
            "orig_symptoms": orig_symptoms(c), "magneton": answers(c, label) if on_map else [], "outdated": outdated(c)}


def orig_symptoms(c: Case) -> dict | None:
    """{protocol: number of alarms with original codes in Magneton's input}; they are not in events.csv.  None without the
    original codes layer."""
    if c.input is None or not c.status.get("window_orig"):
        return None
    got = {p: c.obs(p) for p in algorithms.protocol_table() if p.endswith("_orig")}
    return {p: o.n_orig for p, o in got.items() if o}


@route("exp/{name}/obs")
def obs_rows(rq: Req):
    """The alarms that Magneton read: [t, node, peer, type, name, severity].  t is the time of the management system, which
    can be minutes after the equipment time of ``events``."""
    c = case_of(rq)
    proto = pick(rq, "proto", algorithms.protocol_table(), "window")
    o = c.obs(proto)
    if o is None:
        raise Bad(f"this case has no input of Magneton for '{proto}'"
                  + ("; only experiments with the original codes layer have it" if proto.endswith("_orig") else "; run it first"))
    return {"proto": proto, "from": o.span[0], "to": o.span[1], "n": len(o.rows), "skipped": o.skipped, "n_orig": o.n_orig,
            "rows": o.rows}


@route("exp/{name}/vpns")
def vpn_rows(rq: Req):
    """The path of every VPN at the time t (default: the start of the simulation): the last change up to t.  share is the part of
    the source site's traffic that the VPN carries; its Mbit/s are in no file of the simulator, so mbps is null."""
    c = case_of(rq)
    t, out = number(rq, "t", 0), []
    for i, v in sorted(vpn_table(c).items()):
        at, path = next((x for x in reversed(v["paths"]) if x[0] <= t), (None, []))
        out.append({"id": i, "path": path, "changed_at": at, "src": v["src"], "dst": v["dst"], "mbps": None,
                    "kind": v["kind"], "share": v["share"]})
    return {"t": t, "vpns": out}


@route("exp/{name}/events")
def event_rows(rq: Req):
    """Alarm rows in time order.  fault=1 or 0, node, link and key (comma lists), raised from <= t < to, offset, limit."""
    c = case_of(rq)
    e, net, q = c.events, c.net, rq.q
    hit = (e.t >= number(rq, "from", -math.inf)) & (e.t < number(rq, "to", math.inf))
    if q.get("fault"):
        if c.twin is None:
            raise Bad("fault-caused alarms need the finished no-fault case (BASE) with the same seed; run it first")
        hit &= e.fault == int(pick(rq, "fault", ("0", "1"), "1"))
    for name, col, of in (("node", e.node, {str(n): n for n in net.names}), ("link", e.link, net.index),
                          ("key", e.key, {k: i for i, k in enumerate(e.keys)})):
        if q.get(name):
            want = q[name].split(",")
            if name != "key" and set(want) - of.keys():
                raise Bad(f"{name} {sorted(set(want) - of.keys())[0]!r} is not in this topology")
            hit &= np.isin(col, [of[w] for w in want if w in of])
    rows = np.flatnonzero(hit)
    a, n = max(0, int(number(rq, "offset", 0))), int(min(max(1, number(rq, "limit", 500)), MAX_ROWS))
    info = {i: alarm(k, c.row.get("writer_style") or "") for i, k in enumerate(e.keys)}
    out = []
    for i in rows[a:a + n].tolist():
        k, link, f, end = int(e.key[i]), int(e.link[i]), int(e.fault[i]), int(e.end[i])
        out.append({"t": int(e.t[i]), "t_end": end if e.state[i] == 1 else None, "node": int(e.node[i]),
                    "link": net.ids[link] if link >= 0 else None, "carrier": int(e.carrier[i]) or None,
                    "key": e.keys[k], **info[k], "state": e.STATES[e.state[i]], "fault": None if f < 0 else bool(f)})
    return {"total": len(rows), "offset": a, "rows": out}


@route("exp/{name}/replay")
def replay(rq: Req):
    """Arrays for the time slider.  link_state, power and ticks come from the live trace and are null without it."""
    c = case_of(rq)
    e, net, live = c.events, c.net, c.live
    al = np.stack([e.t, e.end, e.node, e.link, e.key, e.fault], 1).tolist()
    if c.twin is None:
        al = [[*r[:5], None] for r in al]
    reach = c.dir / "reach.csv"
    return {"sim_s": c.sim_s, "keys": e.keys, "key_info": [alarm(k, c.row.get("writer_style") or "") for k in e.keys],
            "links": net.ids, "alarms": al,
            "reach": [[int(r["ne_id"]), int(r["t_from"]) - c.start, int(r["t_to"]) - c.start] for r in read_csv(reach)]
            if reach.is_file() else None,
            "link_state": live and live.links, "power": live and live.power, "ticks": live and live.ticks,
            "tick_step": live and live.step}


# ---------------------------------------------------------------------------- PM and KPIs

@route("exp/{name}/pm")
def pm_of_link(rq: Req):
    """15-minute PM of one link.  ``t`` is the start of each bin (the files name the end); side A is the equipment at the
    link's first site, Z at its second one."""
    c = case_of(rq)
    i = link_of(rq, c)
    link, radio, eth = c.net.links[c.net.ids[i]], c.pm("radio"), c.pm("eth")
    ends = {"A": int(link["a"]), "Z": int(link["b"])}

    def series(tab: Table | None, carrier: bool) -> list | None:
        if tab is None:
            return None
        return [{**({"carrier": r[1]} if carrier else {}), "side": r[2], "node": ends[r[2]],
                 **{k: nums(m[j]) for k, m in tab.v.items()}} for j, r in enumerate(tab.rows) if r[0] == i]
    design = {}
    for k in ("designed_rsl_dbm", "rx_threshold_dbm", "rsl_oor_dbm_a", "rsl_oor_dbm_z", "capacity_mbps", "distance_km",
              "freq_mhz", "bandwidth_mhz", "n_carriers", "tx_power_dbm"):
        design[k] = float(link[k]) if link.get(k) else None
    for k in ("atpc", "planned_max_profile"):
        design[k] = int(link[k]) if link.get(k) and link["type"] == "radio" else None
    design["acm_mode"] = link.get("acm_mode") or None
    return {"bin_s": BIN, "link": c.net.ids[i], "type": link["type"], "design": design,
            "t": list(range(0, (radio or eth).bins * BIN, BIN)) if radio or eth else [],
            "radio": series(radio, True), "eth": series(eth, False)}


def reduce(a: np.ndarray, how: str) -> np.ndarray:
    """Sum, max or mean over the bins of each row; NaN where a row has no value at all."""
    ok = ~np.isnan(a)
    n = ok.sum(1)
    r = np.where(ok, a, -np.inf).max(1, initial=-np.inf) if how == "max" else np.where(ok, a, 0).sum(1, dtype=np.float64)
    return np.where(n > 0, r / np.maximum(n, 1) if how == "mean" else r, np.nan)


@route("exp/{name}/linkkpi")
def link_kpi(rq: Req):
    """One number per link: its worst carrier and direction over the bins that touch from..to.

    rsl_drop and tput_drop compare with the no-fault twin in the same bins (basis "twin") when it has PM files, else with
    the same length of time directly before the fault (basis "before").  rsl_drop has two more fields for each link: dark_bins
    = intervals with -99 dBm, the end of the scale (the far transmitter was off, or the fade was that deep), signal = false when
    there is one, because the fall is then no measured one."""
    c = case_of(rq)
    metric = pick(rq, "metric", METRICS, "uas")
    kind, col, how, unit, title = METRICS[metric]
    t0, t1 = span_of(rq, c)
    a, b = int(t0 // BIN), math.ceil(t1 / BIN)
    ids, tab = c.net.ids, c.pm(kind)
    out = {"metric": metric, "title": title, "unit": unit, "better": "low", "from": a * BIN, "to": b * BIN, "basis": None,
           "ref": None, "values": {x: None for x in ids}, "worst": {}}
    if tab is None:
        return out
    now, ref = tab.v[col][:, a:b], None
    dark = (now <= NO_SIGNAL).sum(1)
    if how == "drop":
        tw = c.twin
        o = tw.pm(kind) if tw and tw.id != c.id and (kind == "radio" or tw.row["fidelity"] == c.row["fidelity"]) else None
        if o and o.rows:
            j = np.array([o.index.get(r, -1) for r in tab.rows], int)
            ref = np.where((j >= 0)[:, None], o.v[col][j, a:b], np.nan)
            gap = np.isnan(now) | np.isnan(ref)                          # only bins that both have
            now, ref = np.where(gap, np.nan, now), np.where(gap, np.nan, ref)
            out.update(basis="twin", ref={"case_id": tw.id, "from": a * BIN, "to": b * BIN})
        else:
            rb = min(a, int(c.span[0] // BIN)) if c.span else a
            ra = max(0, rb - (b - a))
            if ra == rb:
                return out                                                # nothing before the fault to compare with
            ref = tab.v[col][:, ra:rb]
            out.update(basis="before", ref={"case_id": c.id, "from": ra * BIN, "to": rb * BIN})
        now, ref = reduce(now, "mean"), reduce(ref, "mean")
        val = ref - now
    else:
        val = now = reduce(now, how)
    best: dict[int, int] = {}
    for j, (i, _, _) in enumerate(tab.rows):
        if val[j] == val[j] and (i not in best or val[j] > val[best[i]]):
            best[i] = j
    for i, j in best.items():
        _, carrier, side = tab.rows[j]
        ends = [int(c.net.links[ids[i]][x]) for x in ("ab" if (side == "Z") == (kind == "radio") else "ba")]
        out["values"][ids[i]] = nums(val[j:j + 1], 2)[0]
        out["worst"][ids[i]] = {"side": side, "carrier": carrier or None, "dir": ends, "now": nums(now[j:j + 1], 2)[0],
                                "ref": None if ref is None else nums(ref[j:j + 1], 2)[0]}
        if metric == "rsl_drop":
            out["worst"][ids[i]].update(signal=not dark[j], dark_bins=int(dark[j]))
    return out


@route("exp/{name}/nodekpi")
def node_kpi(rq: Req):
    """Deviation score per site from algorithm_input.json: its KPIs in the analysis window against its own baseline."""
    c = case_of(rq)
    inp = c.input
    if inp is None:
        raise Bad("this case has no algorithm input yet; run it first")
    values, top = {}, {}
    for site, (score, kpis) in inp.deviation.items():
        n = inp.node.get(site)
        if n is not None:
            values[n], top[n] = score, kpis
    return {"metric": "deviation", "title": "KPI deviation from the site's own baseline", "unit": "0..1", "better": "low",
            "values": values, "top": top, "window": times(c)["win"], "baseline": times(c)["baseline"]}


# ---------------------------------------------------------------------------- the experiment

def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """95 % interval of a share k of n (Wilson), which also holds for small n and for 0 or n hits."""
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4)


def shares(rows: list[dict]) -> dict:
    """Top-k shares with the counts behind them; a case without an answer counts as a miss (score.py)."""
    n = len(rows)
    out = {"n": n, "answered": sum(r["status"] == "ok" for r in rows)}
    for k in S.KS:
        hits = sum(r["rank"] <= k for r in rows)
        lo, hi = wilson(hits, n) if n else (None, None)
        out[f"top{k}"] = {"k": hits, "n": n, "share": round(hits / n, 4) if n else None, "lo": lo, "hi": hi}
    out["mrr"] = round(sum(r["rr"] for r in rows) / n, 4) if n else None
    out["median_rank"] = statistics.median(r["rank"] for r in rows) if n else None
    return out


def scenario_of(row: dict, tag: str) -> str:
    """Scenario id "P-1" of a case: cases.csv, else from its tag ("P-01").  A case with several faults is a group of its own,
    "P-1 + P-2": its score counts the best of them."""
    ids = re.findall(r"(?:^|,)\s*([PN]-\d+)[:@]", row.get("faults") or "")
    if len(ids) > 1:
        return " + ".join(ids)
    m = re.match(r"([PN])-0*(\d+)", tag)
    return row.get("scenario") or (f"{m[1]}-{m[2]}" if m else tag)


def scenario_label(s: str) -> str:
    """'P-1 + P-2' -> 'R-1 + R-2'."""
    return " + ".join(LABELS.get(x, x) for x in s.split(" + "))


@route("exp/{name}/matrix")
def matrix(rq: Req):
    """Rank of the true root per topology and scenario for one run, protocol and arm, with top-k shares.  ``outdated``: the
    cases that this run answered before they were simulated again; they are left out."""
    exp = need(rq.p["name"])
    done = algorithms.finish_times(exp)
    scores = {r: algorithms.score_rows(exp, r, done) for r in (BUILTIN, *run_names(exp))}
    runs = [r for r, x in scores.items() if any(x)]
    run = pick(rq, "run", runs, BUILTIN)
    rows, old = scores[run]
    protocols = [p for p in S.PROTOCOL_RESULTS if any(r["protocol"] == p for r in rows)]
    arms = sorted({r["arm"] for r in rows})
    proto, arm = pick(rq, "protocol", protocols, "window"), pick(rq, "arm", arms, "magneton")
    cases, got, cells = case_rows(exp)[0], [], defaultdict(list)
    for r in rows:
        if r["protocol"] == proto and r["arm"] == arm:
            set_, topo, fid, tag = r["case_id"].split("/")
            c = cases.get(r["case_id"]) or {}
            x = {"case_id": r["case_id"], "status": r["status"], "rank": r["rank"], "universe": r["universe"],
                 "rr": r["rr"], "topo": f"{set_}/{topo}/{fid}", "scenario": scenario_of(c, tag),
                 "sites": int(float(c["n_sites"])) if c.get("n_sites") else None}
            got.append(x)
            cells[x["topo"], x["scenario"]].append(x)
    topos = {x["topo"]: x["sites"] for x in got}
    scen = sorted({x["scenario"] for x in got},                     # P-2 before P-10
                  key=lambda s: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s)])
    return {"run": run, "protocol": proto, "arm": arm, "runs": runs, "protocols": protocols, "arms": arms,
            "n_cases": len(cases), "outdated": old, "overall": shares(got),
            "topos": [{"id": t, "sites": topos[t], **shares([x for x in got if x["topo"] == t])} for t in sorted(topos)],
            "scenarios": [{"id": s, "label": scenario_label(s), **shares([x for x in got if x["scenario"] == s])}
                          for s in scen],
            "cells": [{"topo": t, "scenario": s, "n": len(v), "rank": statistics.median(x["rank"] for x in v),
                       "universe": max(x["universe"] for x in v), "found": sum(x["rank"] <= x["universe"] for x in v),
                       "cases": [{k: x[k] for k in ("case_id", "status", "rank", "universe")} for x in v]}
                      for (t, s), v in sorted(cells.items())]}


class Counts:
    """Fault-caused alarms of every case of an experiment.  Large experiments take minutes to read, so a thread does it and
    keeps the numbers in /data/cache/analysis/<experiment>.json with the stamps of the files they come from."""

    FORM = 2                       # goes up when an entry gets other fields, so that a stored file is counted again
    jobs: dict[str, "Counts"] = {}
    lock = threading.Lock()
    #: the thread waits while ``summary`` works on an answer: two busy threads make each file access of the answer wait
    free = threading.Event()
    free.set()

    def __init__(self, exp: Path):
        self.exp, self.file, self.thread = exp, CACHE / "analysis" / f"{exp.name}.json", None
        self.done = load_json(self.file)

    @classmethod
    def sig(cls, c: Case) -> list:
        return [cls.FORM, *(stamp(G.find_file(x.dir, "events.csv")) if x else None for x in (c, c.twin))]

    @classmethod
    def get(cls, exp: Path, cases: list[Case], wait: float) -> dict:
        """{case id: counts} of the simulated cases that are ready after at most ``wait`` seconds."""
        sigs = {c.id: cls.sig(c) for c in cases}
        with cls.lock:
            if exp.name not in cls.jobs:
                cls.jobs[exp.name] = cls(exp)
            job = cls.jobs[exp.name]
            todo = [i for i, s in sigs.items() if (job.done.get(i) or {}).get("sig") != s]
            if todo and not (job.thread and job.thread.is_alive()):
                job.thread = threading.Thread(target=job.work, args=(todo,), daemon=True)
                job.thread.start()
        if todo:
            cls.free.set()
            job.thread.join(wait)
            cls.free.clear()
        return {i: job.done[i] for i, s in sigs.items() if (job.done.get(i) or {}).get("sig") == s}

    def work(self, todo: list[str]) -> None:
        saved = time.monotonic()
        for i in todo:
            self.free.wait(5)
            time.sleep(0.005)              # lets a request of the page go first
            self.done = {**self.done, i: self.count(i)}
            if time.monotonic() - saved > 10:
                write_json(self.file, self.done)
                saved = time.monotonic()
        write_json(self.file, self.done)

    def count(self, cid: str) -> dict:
        """The counts of one case.  The Case ends here, and its alarms with it when EVENTS lets them go."""
        one: dict = {}
        try:
            c = Case(self.exp.name, cid)
            one = {"sig": self.sig(c), "twin": c.twin and c.twin.id}
            e, known = c.events, c.twin is not None
            mine = e.fault == 1
            one.update(alarms=len(e.t), fault_caused=int(mine.sum()) if known else None, suppressed=e.suppressed,
                       fault_nodes=len(set(e.node[mine].tolist())) if known else None)
        except Exception as x:  # noqa: BLE001  (a damaged case must not stop the others: its counts stay null)
            one["error"] = f"{type(x).__name__}: {x}"
            print(f"[analysis] {cid}: {one['error']}", flush=True)
        return one


def files_in(d: Path) -> list[dict]:
    return [{"path": p.relative_to(d.parent).as_posix(), "bytes": p.stat().st_size} for p in sorted(d.rglob("*"))
            if p.is_file() and not p.is_symlink() and not p.name.startswith(".")]


@route("exp/{name}/summary")
def summary(rq: Req):
    """Numbers per case for the overview charts.  ``pending`` cases are still being read: ask again for their counts."""
    Counts.free.clear()
    try:
        return summary_of(need(rq.p["name"]))
    finally:
        Counts.free.set()


def summary_of(exp: Path) -> dict:
    all_: dict[str, Case] = {}
    for i in case_rows(exp)[0]:
        all_[i] = Case(exp.name, i, all_)
    cases = list(all_.values())
    ready = [c for c in cases if c.simulated]
    counts = Counts.get(exp, ready, 1.0)
    out, stages, rows, states, checks = [], defaultdict(list), Counter(), Counter(), Counter()
    for c in cases:
        st, n = c.status, counts.get(c.id) or {}
        v = st.get("validate") or {}
        set_, topo, fid, tag = c.id.split("/")
        s = scenario_of(c.row, tag)
        out.append({"case_id": c.id, "topo": f"{set_}/{topo}", "fidelity": fid, "tag": tag, "scenario": s,
                    "label": scenario_label(s), "sites": int(float(c.row["n_sites"])) if c.row.get("n_sites") else None,
                    "state": c.state, "alarms": (st.get("sim_rows") or {}).get("events", n.get("alarms")),
                    "fault_caused": n.get("fault_caused"), "fault_nodes": n.get("fault_nodes"),
                    "suppressed": n.get("suppressed"), "twin": n.get("twin"),
                    "validate": {k: v.get(k) for k in ("result", "n_pass", "n_warn", "n_fail", "mode")} if v else None,
                    "stages_s": st.get("stages_s") or {}, "rows": st.get("sim_rows"), "bytes": st.get("sizes_bytes") or {},
                    "sim_s_per_hour": st.get("sim_wall_per_sim_hour_s")})
        states[c.state or "waiting"] += 1
        if v:
            checks[v.get("result") or "?"] += 1
        rows.update({k: x for k, x in (st.get("sim_rows") or {}).items() if isinstance(x, int)})
        for k, x in (st.get("stages_s") or {}).items():
            stages[k].append(x)
    meta, data = load_json(exp / "dataset/collect_meta.json"), None
    if (exp / "dataset").is_dir():
        data = {"files": files_in(exp / "dataset"), **{k: meta.get(k) for k in ("collected", "n_cases", "n_rows")}}
    return {"cases": out, "pending": len(ready) - len(counts), "states": states, "validate": checks, "rows": rows,
            "stages_s": {k: {"n": len(v), "sum": round(sum(v), 2), "mean": round(sum(v) / len(v), 2), "max": max(v)}
                         for k, v in stages.items()},
            "dataset": data, "exports": files_in(exp / "exports") if (exp / "exports").is_dir() else None}
