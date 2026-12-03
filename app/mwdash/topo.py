"""Topologies: sets, graphs, probes, fault targets and the fault check (DESIGN.md section 4.2).

A graph comes from the topology file.  What the file leaves open (management tree, device types, levels) comes from a
probe: the run of 15 simulated minutes without a fault that make_cases.py does, with the same seed, calibration and
options.  Placement rules are make_cases.py's own functions; the module is loaded from the runner folder, not copied.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from .config import (BINARY, CACHE, CODE, EXTRA, FAULT_TIME, LABELS, NS3, RUNNER, SETS, Bad, inside, load_json,
                     md5_file, read_csv, write_json)
from .http import Req, route

#: names of sets and topologies: they become parts of case ids and folders
SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}")
#: everything a fault string can hold; it travels as one argument, never through a shell
FAULTS = re.compile(r"[A-Za-z0-9_.:;,=#@+*/ -]{1,20000}")
CATALOG = CODE / "unified_sim/writer/alarm_catalog.json"
#: start and end of every fault in a 15-minute check
CHECK = (100, 800)
#: files of a probe that are used afterwards; the PM files are dropped
KEEP = ("nodes.csv", "links.csv", "vpn_paths.csv", "manifest.json", "truth.json")
#: so many probes stay in cache/probe, the newest ones
PROBES = 200
#: nominal bands in MHz
BANDS = (6000, 7000, 8000, 10000, 11000, 13000, 15000, 18000, 23000, 26000, 28000, 32000, 38000, 42000, 60000, 70000,
         80000)
#: set id -> title and note
SET_TEXT = {
    "generator_real": ("Generated, real connectivity",
                       "Ring core, trees and leased lines with the connectivity of real networks. Sites sit on "
                       "settlements; link attributes follow anonymised statistics of links of similar length."),
    "generator_real_v2": ("Generated, real connectivity, second management tree",
                          "generator_real with 3 to 8 % of the sites managed through a neighbour off the shortest path."),
    "generator_orig": ("Original generator",
                       "Graphs of the first topology generator: positions, lengths and bands. The simulator fills in the "
                       "radio attributes. A synthetic stress set."),
    "generator_orig_rf": ("Original generator, real radio mix",
                          "The same graphs with frequencies, bandwidths, carriers and device types from anonymised statistics."),
    "generator_tails": ("Generated, fibre-fed tails",
                        "Small radio trees behind fibre uplinks, with the shapes of real components. Site positions are drawn "
                        "at random."),
    "real_anon": ("Attached networks", "Networks that are not part of this package. The positions are shifted."),
    "real_anon_rz": ("Attached networks, realism attributes",
                     "Networks that are not part of this package, with device types and management gateways for the realism "
                     "model. The positions are shifted."),
}
COORD_TEXT = {
    "real_rotated_translated_jittered": "The layout is shifted: distances are right, the place is not.",
    "synthetic_layout_no_real_coordinates": "The source has no positions. This layout is synthetic.",
}


def _runner():
    """A private copy of make_cases.py: targets() exchanges its random source, which must not reach other users."""
    spec = importlib.util.spec_from_file_location("mwdash_make_cases", RUNNER / "make_cases.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


MC = _runner()
#: at most three simulator runs started here at the same time
RUNS = threading.BoundedSemaphore(3)
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_guard, _pick, _index = threading.Lock(), threading.Lock(), threading.Lock()


def lock(key: str) -> threading.Lock:
    with _guard:
        return _locks[key]


def num(v):
    """The number in a JSON or CSV field, or None when the field is empty."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if not math.isfinite(f) else int(f) if f.is_integer() else f


@lru_cache(maxsize=256)
def _md5(path: str, mtime: int, size: int) -> str | None:
    return md5_file(Path(path))


def md5(p) -> str | None:
    """Checksum of a file, computed once per version of the file."""
    try:
        s = os.stat(p)
    except OSError:
        return None
    return _md5(str(p), s.st_mtime_ns, s.st_size)


# ---------------------------------------------------------------------------- sets

_unlinked: set[str] = set()


def link_extra_sets() -> list[str]:
    """Link every set folder of MWU_EXTRA_SETS that has an index.csv into the sets folder, where the runner finds it."""
    out = []
    try:
        dirs = sorted(d for d in EXTRA.iterdir() if SAFE.fullmatch(d.name) and (d / "index.csv").is_file())
    except OSError:
        dirs = []
    try:
        old = [x for x in SETS.iterdir() if x.is_symlink() and not x.exists()]       # the folder behind the link is gone
        if (dirs or old) and not os.access(SETS, os.W_OK):
            SETS.chmod(0o755)                # the image copies it without a write bit; the dashboard user owns it
        for x in old:
            x.unlink()
    except OSError:
        pass                                 # the links below report it
    for d in dirs:
        dst = SETS / d.name
        try:
            if not dst.exists():
                dst.symlink_to(d, target_is_directory=True)
        except OSError as e:
            if d.name not in _unlinked:
                _unlinked.add(d.name)
                print(f"[dashboard] topology set {d.name} is not linked: {e}", flush=True)
            continue
        out.append(d.name)
    return out


LATLON = re.compile(rb'"lat"\s*:\s*(-?[\d.]+(?:[eE][-+]?\d+)?)\s*,\s*"lon"\s*:\s*(-?[\d.]+(?:[eE][-+]?\d+)?)')
SHIFTED = re.compile(rb'"anonymised"\s*:\s*true|"coordinates"\s*:\s*"(?!real")')


def _centre(p: Path) -> list:
    """[mean latitude, mean longitude, positions shifted]; a text search is seven times faster than parsing all files."""
    b = p.read_bytes()
    xy = [(float(a), float(o)) for a, o in LATLON.findall(b)]
    n = len(xy)
    return [round(sum(a for a, _ in xy) / n, 4) if n else None, round(sum(o for _, o in xy) / n, 4) if n else None,
            bool(SHIFTED.search(b))]


def _place(r: dict, lat, lon, shifted: bool) -> str:
    if r.get("location") or r.get("population"):
        return r.get("location") or r["population"]
    if lat is None or shifted:
        return "position shifted" if shifted else ""
    return f"{abs(lat):.2f} {'N' if lat >= 0 else 'S'}, {abs(lon):.2f} {'E' if lon >= 0 else 'W'}"


_sets: dict = {"key": None, "value": [], "at": 0.0}


def catalogue() -> list[dict]:
    """All sets with their topologies; map positions are kept in cache/topologies.json.  The folders are looked at again
    after 5 s at the earliest, because an attached folder of a Windows host answers slowly."""
    if _sets["key"] and time.monotonic() - _sets["at"] < 5:
        return _sets["value"]
    link_extra_sets()
    idx = sorted(p for p in SETS.glob("*/index.csv") if SAFE.fullmatch(p.parent.name))
    key = [(str(p), p.stat().st_mtime_ns) for p in idx]
    with _index:
        if _sets["key"] == key:
            _sets["at"] = time.monotonic()
            return _sets["value"]
        f = CACHE / "topologies.json"
        old, new, out = load_json(f), {}, []
        for p in idx:
            s, items, moved = p.parent.name, [], False
            title, note = SET_TEXT.get(s, (s, "An attached set without a description."))
            try:
                rows = read_csv(p)
            except (OSError, ValueError, csv.Error) as e:
                print(f"[dashboard] {p} cannot be read: {e}", flush=True)
                out.append({"id": s, "title": title, "coords": "real", "extra": p.parent.is_symlink(), "n": 0, "items": [],
                            "note": f"index.csv of this set cannot be read ({e}). Save it again as CSV UTF-8."})
                continue
            for r in rows:
                t = p.parent / Path(r.get("file") or "").name
                if t.suffix != ".json" or not SAFE.fullmatch(t.stem) or not t.is_file():
                    continue
                st, k = t.stat(), f"{s}/{t.stem}"
                try:
                    new[k] = old[k] if old.get(k, [])[:2] == [st.st_mtime_ns, st.st_size] else \
                        [st.st_mtime_ns, st.st_size, *_centre(t)]
                except (OSError, ValueError) as e:
                    print(f"[dashboard] the topology {k} is left out: {e}", flush=True)
                    continue
                lat, lon, sh = new[k][2:]
                moved |= sh
                items.append({"name": t.stem, "sites": num(r.get("n_sites")), "links": num(r.get("n_links")),
                              "where": _place(r, lat, lon, sh), "lat": lat, "lon": lon})
            n = [i["sites"] for i in items if i["sites"]]
            span = f"{min(n)} to {max(n)}" if n and min(n) < max(n) else f"{n[0]}" if n else ""
            size = f" {len(items)} network{'s' if len(items) > 1 else ''} of {span} sites." if n else ""
            out.append({"id": s, "title": title, "note": note + size, "coords": "shifted" if moved else "real",
                        "extra": p.parent.is_symlink(), "n": len(items), "items": items})
        if new != old:
            try:
                write_json(f, new)
            except OSError as e:
                print(f"[dashboard] {f} is not writable: {e}", flush=True)
        _sets.update(key=key, value=out, at=time.monotonic())
        return out


@route("GET", "topologies")
def topologies(rq: Req):
    return {"sets": catalogue()}


# ---------------------------------------------------------------------------- graph

def topo_path(set_: str, name: str) -> Path:
    if not SAFE.fullmatch(set_ or "") or not SAFE.fullmatch(name or ""):
        raise Bad("choose a topology as set=<set> and name=<name>")
    if not (SETS / set_).is_dir():
        raise Bad(f"there is no topology set '{set_}'")
    p = inside(SETS / set_, name + ".json")
    if not p.is_file():
        raise Bad(f"there is no topology '{name}' in the set '{set_}'")
    return p


def _raw_links(t: dict) -> list[tuple]:
    """(end, end, attributes) as the simulator loads them: links[] with from/to or a/b, then linked_ids."""
    ids, seen, out = {d["id"] for d in t["devices"]}, set(), []
    cand = [(x.get("from", x.get("a")), x.get("to", x.get("b")), x) for x in t.get("links") or []]
    cand += [(d["id"], o, {}) for d in t["devices"] for o in d.get("linked_ids") or []]
    for a, b, x in cand:
        k = frozenset((a, b))
        if a in ids and b in ids and a != b and k not in seen:
            seen.add(k)
            out.append((a, b, x) if a < b else (b, a, {**x, "device_type_from": x.get("device_type_to"),
                                                       "device_type_to": x.get("device_type_from")}))
    return out


def _link(a: int, b: int, x: dict) -> dict:
    """One link from a topology file entry or, with the names of links.csv, from a probe."""
    radio = str(x.get("type") or "radio") not in ("leased", "wired")
    n = {k: num(x.get(c)) for k, c in (("freq_mhz", "freq_mhz"), ("bw_mhz", "bandwidth_mhz"), ("carriers", "n_carriers"),
                                       ("rsl_dbm", "designed_rsl_dbm"), ("tx_dbm", "tx_power_dbm"),
                                       ("rx_th_dbm", "rx_threshold_dbm"))}
    if n["freq_mhz"] is None and num(x.get("band_freq_ghz")):
        n["freq_mhz"] = num(x["band_freq_ghz"] * 1000)
    xp, atpc = str(x.get("xpic")).lower(), x.get("atpc")
    out = {"id": f"{a}-{b}", "a": a, "b": b, "type": "radio" if radio else "leased", "km": num(x.get("distance_km")), **n,
           "xpic": {"true": True, "false": False}.get(xp), "protection": x.get("protection") or None,
           "margin_db": None, "cap_mbps": num(x.get("capacity_mbps")), "acm": x.get("acm_mode") or None,
           "atpc": None if atpc in (None, "") else str(atpc) == "1", "tree": None, "bridge": None,
           "device_a": x.get("device_type_a") or x.get("device_type_from") or None,
           "device_b": x.get("device_type_z") or x.get("device_type_to") or None}
    if not radio:       # the simulator writes placeholders into the radio columns of a wired line
        out.update(dict.fromkeys((*n, "xpic", "protection", "acm", "atpc", "device_a", "device_b")))
    elif n["rsl_dbm"] is not None and n["rx_th_dbm"] is not None:
        out["margin_db"] = round(n["rsl_dbm"] - n["rx_th_dbm"], 1)
    return out


def _fathers(nodes: dict) -> None:
    """Clear the fathers the simulator replaces: those of a core, of an unknown site, and of a chain that never ends
    (attached networks can have one).  Without this, make_cases.Tree would not return."""
    far = {i: n["father"] if n["father"] in nodes and not n["core"] else None for i, n in nodes.items()}
    for i, n in nodes.items():
        x, steps = i, 0
        while far[x] is not None and steps <= len(far):
            x, steps = far[x], steps + 1
        n["father"] = far[i] if steps <= len(far) else None


def _build(set_: str, name: str, path: Path, pdir: Path | None, legacy: bool) -> dict:
    t = load_json(path)
    if not isinstance(t.get("devices"), list) or not t["devices"]:
        raise Bad(f"{name}.json is not a topology file: it has no devices")
    meta = t.get("meta") or {}
    prow = {int(r["id"]): r for r in read_csv(pdir / "nodes.csv")} if pdir else {}
    lrow = {r["link_id"]: r for r in read_csv(pdir / "links.csv")} if pdir else {}
    cores = (load_json(pdir / "manifest.json").get("topology") or {}).get("cores") if pdir else meta.get("core_ids")
    nodes, oob = {}, set()
    for d in t["devices"]:
        r, i = prow.get(d["id"], d), d["id"]
        nodes[i] = {"id": i, "name": d.get("name") or f"S{i:04d}", "lat": num(d.get("lat")), "lon": num(d.get("lon")),
                    "role": r.get("role") or None, "core": i in cores if cores else None, "father": num(r.get("father_id")),
                    "depth": None, "mgmt_group": r.get("mgmt_group") or None, "power_group": r.get("power_group") or None,
                    "device_type": r.get("device_type") or None, "degree": 0}
        if d.get("dcn_oob_father") and d.get("father_id") is not None and not legacy:
            oob.add(i)      # managed over the out-of-band network: no link carries its management
    _fathers(nodes)
    links = [_link(a, b, lrow.get(f"{a}-{b}", x)) for a, b, x in _raw_links(t)]
    tr = MC.Tree([{"id": n["id"], "father_id": "" if n["father"] is None else n["father"]} for n in nodes.values()],
                 [{"a": x["a"], "b": x["b"]} for x in links])
    known = any(n["father"] is not None for n in nodes.values())
    for i, n in nodes.items():
        n["degree"] = tr.deg[i]
        if n["father"] is not None or n["core"]:
            n["depth"] = tr.depth[i]
    for x in links:
        a, b = x["a"], x["b"]
        x["bridge"] = frozenset((a, b)) in tr.bridges
        if known:
            x["tree"] = (tr.father[a] == b and a not in oob) or (tr.father[b] == a and b not in oob)
    groups = {"mgmt": defaultdict(list), "power": defaultdict(list)}
    for n in nodes.values():
        for k in groups:
            if n[f"{k}_group"]:
                groups[k][n[f"{k}_group"]].append(n["id"])
    xy = [(n["lon"], n["lat"]) for n in nodes.values() if n["lat"] is not None and n["lon"] is not None]
    radio = [x for x in links if x["type"] == "radio"]
    bands = Counter(min(BANDS, key=lambda f: abs(math.log(x["freq_mhz"] / f))) for x in radio if x["freq_mhz"])
    dev = Counter(n["device_type"] for n in nodes.values() if n["device_type"])
    depth = [n["depth"] for n in nodes.values() if n["depth"] is not None]
    import networkx as nx
    g = nx.Graph()
    g.add_nodes_from(nodes)
    g.add_edges_from((x["a"], x["b"]) for x in links)
    shifted = bool(meta.get("anonymised")) or meta.get("coordinates") not in (None, "", "real")
    item = next((i for s in catalogue() if s["id"] == set_ for i in s["items"] if i["name"] == name), {})
    pop, why = MC.calib_for(set_, name, MC.net_e_calib_on(not legacy, CODE))
    return {
        "set": set_, "name": name, "coords": "shifted" if shifted else "real", "where": item.get("where", ""),
        "coords_note": COORD_TEXT.get(meta.get("coordinates")) or str(meta.get("coordinates") or meta.get("placement") or ""),
        "bbox": [min(p[0] for p in xy), min(p[1] for p in xy), max(p[0] for p in xy), max(p[1] for p in xy)] if xy else None,
        "nodes": list(nodes.values()), "links": links, "groups": groups,
        "stats": {"sites": len(nodes), "links": len(links), "radio": len(radio), "leased": len(links) - len(radio),
                  "cores": len(cores) if cores else None, "trees_depth": max(depth) if known and depth else None,
                  "km_total": round(sum(x["km"] for x in links if x["km"] is not None), 1),
                  "bands": [{"label": f"{f // 1000} GHz", "n": n} for f, n in sorted(bands.items())],
                  "devices": [{"label": d, "n": n} for d, n in dev.most_common()],
                  "bridges": len(tr.bridges), "cycles": len(links) - len(nodes) + nx.number_connected_components(g)},
        "file": {"root": "code", "path": f"unified_sim/topology/sets/{set_}/{name}.json"},
        "defaults": {"seed": MC.topo_seed(set_, name), "calib": pop, "calib_why": why}, "probe": None}


@lru_cache(maxsize=128)       # 1.6 kB per site
def _graph(set_: str, name: str, path: str, mtime: int, pdir: str | None, legacy: bool) -> dict:
    return _build(set_, name, Path(path), Path(pdir) if pdir else None, legacy)


def graph(set_: str, name: str, p: dict | None = None) -> dict:
    """The Graph of DESIGN.md 4.2, with the answer of probe() ``p`` filled in.  Shared between requests: do not change it."""
    path = topo_path(set_, name)
    g = _graph(set_, name, str(path), path.stat().st_mtime_ns, str(p["dir"]) if p else None,
               bool(p) and p["model"] == "batch2")
    return g if p is None else {**g, "probe": {k: p[k] for k in ("seed", "calib", "model", "skip", "seconds", "cached")}}


# ---------------------------------------------------------------------------- simulator runs of 15 minutes

def calibration(set_: str, name: str, model: str, pop: str | None = None) -> tuple[str, Path]:
    """(population, file for the simulator): the rule of make_cases.py or the user's choice, re-keyed by calib_keys.py."""
    pop = pop or MC.calib_for(set_, name, MC.net_e_calib_on(model == "realism", CODE))[0]
    src = CODE / "unified_sim/calib" / f"calib_{pop}.json"
    if pop not in MC.WRITER_STYLE or not src.is_file():
        raise Bad(f"calibration {pop!r} is not available; choose one of "
                  + ", ".join(p for p in MC.WRITER_STYLE if (CODE / f"unified_sim/calib/calib_{p}.json").is_file()))
    dst = CACHE / "calib" / f"calib_{pop}.{md5(src)[:8]}{md5(CATALOG)[:8]}.runner.json"
    if not dst.is_file():
        write_json(dst, MC.rekey(*(json.loads(f.read_text(encoding="utf-8")) for f in (src, CATALOG))))
    return pop, dst


def simulate(topo: Path, calib: Path, seed: int, out: Path, faults: str = "", background: int = 0,
             model: str = "realism", skip: str = "", catalog: bool = False, timeout: int = 1800,
             flags: tuple[str, ...] = ()) -> tuple[int, str, float]:
    """One run as make_cases.run_sim() starts it; the earlier model adds --legacy=1.  flags: further simulator options.
    -> exit code, output, seconds."""
    if not Path(BINARY).is_file():
        raise Bad(f"the simulator program {BINARY} is missing; build the image again")
    cmd = ["nice", "-n", "10", BINARY, f"--topo={topo}", f"--calib={calib}", "--simHours=0.25", f"--seed={seed}",
           f"--background={background}", f"--startEpoch={MC.START_EPOCH}", f"--outDir={out}"]
    cmd += [f"--faults={faults}"] if faults else []
    cmd += [f"--realismSkip={skip}"] if skip else []
    cmd += ["--legacy=1"] if model == "batch2" else []
    cmd += [f"--alarmCatalog={CATALOG}"] if catalog else []
    cmd += flags
    env = dict(os.environ, LD_LIBRARY_PATH=f"{NS3}/build/lib")
    env.pop("MWU_LIVE_TRACE", None)
    with RUNS:
        t = time.monotonic()
        try:
            p = subprocess.run(cmd, env=env, capture_output=True, text=True, errors="replace", timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise Bad(f"the simulator needed more than {timeout // 60} minutes; try again when fewer cases run") from None
        return p.returncode, p.stdout + p.stderr, round(time.monotonic() - t, 2)


def sim_error(text: str) -> str:
    """The simulator's own error line, else the end of its output."""
    m = re.search(r"ERROR: (.+)", text)
    return m[1].strip() if m else text.strip()[-400:] or "the simulator stopped without a message"


def options(q: dict) -> dict:
    """model, seed, calib and realism_skip of a request, checked; empty values mean the defaults of the topology."""
    model, seed, skip = (str(q.get(k) if q.get(k) is not None else "").strip() for k in ("model", "seed", "realism_skip"))
    if (model or "realism") not in ("realism", "batch2"):
        raise Bad("model: realism or batch2")
    if seed and not re.fullmatch(r"\d{1,18}", seed):
        raise Bad("seed: a whole number of up to 18 digits")
    if skip and not re.fullmatch(r"[A-Za-z0-9.]+(,[A-Za-z0-9.]+)*", skip):
        raise Bad("realism_skip: step ids joined by commas, for example 7.4,7.6")
    return {"model": model or "realism", "seed": int(seed) if seed else None, "calib": str(q.get("calib") or "") or None,
            "skip": "" if model == "batch2" else ",".join(sorted(set(skip.split(","))))}


def probe(set_: str, name: str, model: str = "realism", calib: str | None = None, seed: int | None = None,
          skip: str = "", background: int = 0) -> dict:
    """15 simulated minutes without a fault -> {dir, seed, calib, model, skip, seconds, cached}; dir holds KEEP.

    Kept in cache/probe/<key>.  The key covers everything that changes the result, so a new simulator build, topology
    file or calibration makes a new probe.  Two requests at the same time share one run; a second process that
    finishes the same probe first wins.
    """
    topo = topo_path(set_, name)
    pop, cfile = calibration(set_, name, model, calib)
    seed = MC.topo_seed(set_, name) if seed is None else seed
    skip = "" if model == "batch2" else ",".join(sorted({x for x in skip.split(",") if x}))
    what = {"set": set_, "name": name, "seed": seed, "calib": pop, "model": model, "skip": skip, "background": background,
            "md5": [md5(BINARY), md5(topo), md5(cfile)]}
    d = CACHE / "probe" / hashlib.sha1(json.dumps(what, sort_keys=True).encode()).hexdigest()[:16]
    with lock(d.name):
        info, cached = load_json(d / "probe.json"), True
        if not info:
            d.parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(tempfile.mkdtemp(dir=d.parent, prefix=".run_"))
            try:
                rc, text, s = simulate(topo, cfile, seed, tmp / "b", background=background, model=model, skip=skip)
                if rc or not (tmp / "b/nodes.csv").is_file():
                    raise Bad(f"the simulator does not load {set_}/{name}: {sim_error(text)}")
                for f in (tmp / "b").iterdir():
                    if f.name not in KEEP:
                        shutil.rmtree(f) if f.is_dir() else f.unlink()
                info, cached = {**what, "seconds": s}, False
                write_json(tmp / "b/probe.json", info)
                try:
                    os.rename(tmp / "b", d)
                except OSError:                                  # the folder exists: another process was faster, or a
                    if not (d / "probe.json").is_file():         # container stopped in the middle of a copy
                        shutil.rmtree(d, ignore_errors=True)
                        os.rename(tmp / "b", d)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    if not cached:
        _tidy(d)
    return {**info, "dir": d, "cached": cached}


def _tidy(new: Path) -> None:
    """Remove the oldest probes beyond PROBES; one of the last hour stays, because a request can still read it."""
    try:
        old = sorted(((p.stat().st_mtime, p) for p in new.parent.glob("[!.]*") if p != new), reverse=True)[PROBES - 1:]
    except FileNotFoundError:       # another process tidies up at the same moment
        return
    for t, p in old:
        if time.time() - t > 3600:
            shutil.rmtree(p, ignore_errors=True)


@route("GET", "topology")
def topology(rq: Req):
    set_, name = rq.need("set", "name")
    return graph(set_, name, probe(set_, name, **options(rq.q)) if rq.q.get("probe") in ("1", "true") else None)


# ---------------------------------------------------------------------------- targets

@lru_cache(maxsize=2)
def registry() -> dict[str, list[str]]:
    """Scenario id -> target kinds (node, link, carrier, group) from Registry() of the shipped simulator source."""
    src = (CODE / "unified_sim/cc/mw-unified.cc").read_text(encoding="utf-8", errors="replace")
    body = src[src.index("ScenarioDef>& Registry()"):]
    body = body[:body.index("return reg;")]
    return {m[1]: [k.strip()[3:].lower() for k in m[2].split("|")]
            for m in re.finditer(r'\{"([PN]-\d+)",\s*(TK_[A-Z_ |]+?),', body)}


#: scenarios that act on radio carriers; on a wired line the simulator takes the fault and nothing in its output changes
#: (checked with 15-minute runs against the run without a fault, tests/test_topo.py)
ON_CARRIERS = ("P-1", "P-5", "P-12", "P-15", "P-16", "P-17")
#: what the order of the two sites in a link target means, and other things to know when a target is written by hand
HINT = {
    "P-1": "In the realism model, automatic placement sets depth_db to the fade margin of the link plus 5 dB, at least 40 dB, so "
           "that the link loses frame. With a smaller depth the fault can stay a level drop in the PM.",
    "P-4": "The direction from the first to the second site of the target is limited. Automatic placement writes the father "
           "first.",
    "P-5": "The errors appear at the receiver of the second site of the target.",
    "P-6": "The link is the primary. Without a 1+1 standby carrier, the first hop of the other path from the first site is the "
           "backup.",
    "P-14": "The site is the centre of the field. For rain in the realism model, automatic placement sets depth_db so that at "
            "least one hop at the centre loses frame (25 to 100 dB).",
    "P-15": "dir=ab puts the interference at the receiver of the second site of the target.",
    "P-17": "The failed radio unit is at the first site of the target. Automatic placement writes the child first.",
    "P-18": "A group target needs scope=subnet.",
    "P-19": "On a wired line the cable is cut. On a radio link the Ethernet port of the first site goes down. On a site its own "
            "port goes down.",
    "P-28": "The failing E1 circuit is at the first site of the target.",
    "P-29": "dir=ab puts the switching at the receiver of the second site of the target.",
    "N-4": "A site stands for its whole power group.",
    "N-6": "Nothing fails here: the case has no root cause and is not scored.",
}


def _exclusions(sid: str, rows: dict, on_vpn: set) -> dict[str, list[tuple]]:
    """Tests an element must pass, with the reason why it is left out; rows = links.csv of the probe by link id."""
    wired = (lambda x: x["type"] == "radio",
             "a wired line has no radio carrier, so this fault would change nothing there" if sid in ON_CARRIERS else
             "the simulator takes radio links only")
    tree = (lambda x: x["tree"], "the link is not a hop of the management tree, which this fault needs")
    two = (lambda x: not x["bridge"] or (x["protection"] == "1+1" and (x["carriers"] or 0) >= 2),
           "the link has no other path and no 1+1 standby carrier, so there is no backup to degrade")
    tdm = (lambda x: {MC.norm_dev(x["device_a"]), MC.norm_dev(x["device_b"])} <= MC.TDM_DEVICES,
           "a TDM circuit needs an IP-20N or IP-20G at both ends")
    acm = (lambda x: MC.is_adaptive(rows[x["id"]]), "the modulation is fixed; only Adaptive carriers switch")
    links = {**dict.fromkeys(ON_CARRIERS, [wired]), **dict.fromkeys(("N-1", "N-2", "N-5"), [tree]), "P-26": [wired],
             "P-6": [two], "P-28": [wired, tdm], "P-29": [wired, acm]}
    nodes = {"P-3": [(lambda n: n["father"] is not None, "the extra traffic comes from the core, so it loads no path at the "
                                                         "core itself or at a site without a path to it")],
             "P-14": [(lambda n: n["lat"] is not None and n["lon"] is not None, "the site has no coordinates")],
             "P-27": [(lambda n: n["id"] in on_vpn, "no VPN path of the probe runs through the site, so there is no service "
                                                    "to lose")]}
    return {"nodes": nodes.get(sid, []), "links": links.get(sid, [])}


def _candidates(tr, sid: str, seed: int, **rules) -> tuple[list, str, str]:
    """(candidates, why, skip reason) of make_cases.pick_targets() for one scenario.

    pick_targets() returns one drawn target.  Its pools are what the map needs, so the draw is replaced by a source
    that notes the list it is asked to choose from.
    """
    seen: dict[str, list] = {}

    def source(key):
        return SimpleNamespace(choice=lambda c: seen.setdefault(str(key).split("/")[1], list(c))[0], random=lambda: 1.0)
    with _pick:
        MC.random = SimpleNamespace(Random=source)
        try:
            picks, skips = MC.pick_targets(tr, str(seed), defaultdict(set), **rules)
        finally:
            MC.random = random
    return seen.get(sid, []) if sid in picks else [], picks.get(sid, ("", ""))[1], skips.get(sid, "")


def targets(set_: str, name: str, sid: str, p14_kind: str = "rain", **opt) -> dict:
    """What may be picked for a scenario, what make_cases.py would choose from, and why the rest is left out."""
    kinds = registry().get(sid)
    if not kinds:
        raise Bad(f"there is no scenario {sid!r}; use a code id such as P-1 or N-4")
    label, step, notes = LABELS.get(sid, sid), MC.NEW_STEP.get(sid), []
    out = {"scenario": sid, "nodes": [], "links": [], "groups": [], "preferred": {"nodes": [], "links": [], "groups": []},
           "write_as": {}, "notes": notes}
    if step and (opt["model"] == "batch2" or step in opt["skip"].split(",")):
        notes.append(f"{label} needs the realism step {step}. " + ("The batch2 model does not have it."
                     if opt["model"] == "batch2" else "It is in the list of steps that are switched off."))
        return out
    if opt["model"] == "realism":                # make_cases.py reads the standing alarms from a run with background
        bg = threading.Thread(target=_quiet, args=(probe, set_, name), kwargs={**opt, "background": 1}, daemon=True)
        bg.start()
    p = probe(set_, name, **opt)
    g = graph(set_, name, p)
    far = {str(n["id"]): "" if n["father"] is None else str(n["father"]) for n in g["nodes"]}       # checked for circles
    tr = MC.Tree([{**r, "father_id": far[r["id"]]} for r in read_csv(p["dir"] / "nodes.csv")], read_csv(p["dir"] / "links.csv"))
    paths = read_csv(p["dir"] / "vpn_paths.csv") if (p["dir"] / "vpn_paths.csv").is_file() else []
    on_vpn = {int(i) for r in paths if r["t"] == paths[0]["t"] for i in r["path"].split(";") if i.strip().isdigit()}
    tests = _exclusions(sid, {r["link_id"]: r for r in tr.links}, on_vpn)
    for kind, word in (("nodes", "site"), ("links", "link")):
        if not {"nodes": {"node"}, "links": {"link", "carrier"}}[kind] & set(kinds):
            continue
        why = Counter()
        for x in g[kind]:
            bad = next((r for ok, r in tests[kind] if not ok(x)), None)
            if bad:
                why[bad] += 1
            else:
                out[kind].append(x["id"])
        notes += [f"{n} of {len(g[kind])} {word}s {'is' if n == 1 else 'are'} left out: {r}." for r, n in why.items()]
    notes += [HINT[sid]] if sid in HINT else []
    if "group" in kinds:
        m, w = list(g["groups"]["mgmt"]), list(g["groups"]["power"])
        out["groups"] = {"P-18": m, "N-4": w}.get(sid) or ["all", *m, *w]
    rules, standing = {"p14_kind": p14_kind}, {}
    if opt["model"] == "realism":
        bg.join()
        b = probe(set_, name, background=1, **opt)
        standing = MC.standing_labels(b["dir"])
        rng = MC.atpc_range_of(load_json(calibration(set_, name, opt["model"], opt["calib"])[1]))[0]
        rng = rng if "3.2" in (MC.probe_steps(p["dir"]) or []) else None
        ok, why = MC.tdm_ok_for(load_json(CATALOG), MC.WRITER_STYLE.get(p["calib"], p["calib"]))
        need = MC.merge_require(MC.realism_require(tr, p14_kind), MC.realism_v2_require(tr, standing))
        one = {"prefer": MC.oor_prefer(tr, rng), "require": need, "soft": MC.realism_v2_soft()}
        rules.update({k: {s: f for s, f in v.items() if s == sid} for k, v in one.items()})
        rules["new"] = {"vpn_hubs": MC.vpn_hubs(p["dir"], tr)[0], "tdm_ok": ok, "tdm_why": why}
    cand, why, skipped = _candidates(tr, sid, p["seed"], **rules)
    flat = {r["link_id"] for r in tr.links if sid == "P-29" and num(r.get("planned_max_profile")) == 0}
    for c in cand:
        if isinstance(c, tuple):                 # a tree edge (child, father, row of links.csv)
            out["preferred"]["links"].append(f"{min(c[:2])}-{max(c[:2])}")
        elif isinstance(c, dict):
            out["preferred"]["links"].append(f"{c['a']}-{c['b']}")
        else:
            out["preferred"]["nodes" if isinstance(c, int) else "groups"].append(c)
    if sid == "N-6":
        out["preferred"]["groups"] = ["all"]
    if flat & set(out["links"]):
        notes.append(f"{len(flat & set(out['links']))} of these links have 0 as their highest ACM profile: there is nothing to "
                     "switch, so the fault leaves no trace. They can be chosen and are not recommended.")
    for k, v in out["preferred"].items():
        v = set(v) - flat
        out["preferred"][k] = [x for x in out[k] if x in v]
    n = sum(map(len, out["preferred"].values()))
    if skipped:
        notes.append(f"Automatic placement skips {label} on this topology: {_plain(skipped)}.")
    elif n:
        notes.append(f"Automatic placement chooses from {n}: {_plain(why)}.")
    if standing.get("nes") or standing.get("links"):
        notes.append(f"{len(standing['nes'])} sites and {len(standing['links'])} links carry a standing alarm or a chronic "
                     "degradation in the background. " + ("Automatic placement keeps away from them; by hand they can be "
                     "chosen." if sid in MC.STANDING_FREE else "They are part of every run with background."))
    if sid in ("P-4", "P-5", "P-15", "P-17", "P-29"):         # the order of the two sites matters
        ok = set(out["links"])
        for x in g["links"]:
            if x["tree"] and x["id"] in ok:
                c, f = (x["a"], x["b"]) if tr.father[x["a"]] == x["b"] else (x["b"], x["a"])
                w = f"{c}-{f}" if sid == "P-17" else f"{f}-{c}"
                if w != x["id"]:
                    out["write_as"][x["id"]] = w
    return out


def _plain(text: str) -> str:
    """A reason of make_cases.py without the item numbers of the realism plan and without what a separate note says."""
    text = re.sub(r"\s*\((?:\d+\.\d+|C\d|,|\s)+\)", "", text)
    free = "not a chronic NE / link or a one-sided-degradation link"
    text = text.replace(f"; {free}", "").replace(f" ({free})", "")
    text = text.replace("crosses a 1727 threshold", "crosses the threshold of the alarm RFU RX level out of range (1727)")
    text = re.sub(r" with \d+ sites$", " (2 sites to a quarter of the network, no core)", text)
    return re.sub(r"; failing end \d+ \(seeded\)", "; the failing end is drawn by seed", text)


def _quiet(fn, *a, **k) -> None:
    """The thread only warms the cache; the caller repeats the call and sees the error itself."""
    try:
        fn(*a, **k)
    except Exception:  # noqa: BLE001
        pass


@route("GET", "topology/targets")
def get_targets(rq: Req):
    set_, name, sid = rq.need("set", "name", "scenario")
    kind = rq.q.get("p14_kind") or "rain"
    if kind not in ("rain", "temp", "storm", "mains"):
        raise Bad("p14_kind: rain, temp, storm or mains")
    return targets(set_, name, sid, p14_kind=kind, **options(rq.q))


# ---------------------------------------------------------------------------- fault check

def truth_rows(file: Path) -> list[dict]:
    """The faults of a truth.json as Truth of DESIGN.md 4.2; background entries are left out."""
    return [{"id": e["id"], "label": LABELS.get(e["id"], e["id"]), "spec": e.get("spec"), "target": e.get("target"),
             "params": e.get("params") or {}, "t0": e.get("t0"), "t1": e.get("t1"), "root_nodes": e.get("root_ne_ids") or [],
             "root_links": e.get("root_link_ids") or [], "affected_nodes": e.get("affected_ne_ids") or [],
             "affected_links": e.get("affected_link_ids") or [], "notes": e.get("notes") or []}
            for e in load_json(file, []) if e.get("id") != "BG"]


def fault_string(v) -> str:
    """The fault string of a request: text, or the fault list of a custom case (DESIGN.md 4.3)."""
    if isinstance(v, list):
        out = []
        for f in v:
            if not isinstance(f, dict) or not f.get("id") or not f.get("target") or f.get("t0") in (None, ""):
                raise Bad("every fault needs id, target and t0")
            if not isinstance(f.get("params") or {}, dict):
                raise Bad("send the parameters of a fault as an object such as {\"depth_db\": 40}")
            par = ";".join(f"{k}={str(x).lower() if isinstance(x, bool) else x}" for k, x in (f.get("params") or {}).items()
                           if x not in (None, ""))
            out.append(f"{f['id']}:{f['target']}" + (f":{par}" if par else "") + f"@{f['t0']}"
                       + (f":{f['t1']}" if f.get("t1") not in (None, "") else ""))
        v = ",".join(out)
    v = str(v or "").strip()
    if not FAULTS.fullmatch(v):
        raise Bad("give a fault string such as P-1:11-12:depth_db=40@50400:61200 (letters, digits and : ; , = # @ - . only)")
    return v


def try_fault(set_: str, name: str, faults, timeout: int = 600, flags: tuple[str, ...] = (), **opt) -> dict:
    """Ask the simulator's own parser: a 15-minute run with every fault moved to CHECK."""
    topo = topo_path(set_, name)
    items = [x.strip() for x in fault_string(faults).split(",") if x.strip()]
    moved, times = [], []
    for x in items:
        i = x.rfind("@")
        m = FAULT_TIME.fullmatch(x[i:]) if i >= 0 else None
        moved.append(f"{x[:i]}@{CHECK[0]}:{CHECK[1]}" if m else x)   # no valid time: the parser says so
        times.append((num(m[1]), num(m[2])) if m else (None, None))
        if m and m[2] and float(m[2]) <= float(m[1]):                # hidden by the moved times
            return {"ok": False, "rc": 2, "message": f"fault '{x}': t1 must be > t0", "seconds": 0, "truth": []}
    cfile = calibration(set_, name, opt["model"], opt["calib"])[1]
    seed = MC.topo_seed(set_, name) if opt["seed"] is None else opt["seed"]
    (CACHE / "probe").mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=CACHE / "probe", prefix=".run_"))
    try:
        rc, text, s = simulate(topo, cfile, seed, tmp / "b", faults=",".join(moved), model=opt["model"], skip=opt["skip"],
                               catalog=True, timeout=timeout, flags=flags)
        truth = truth_rows(tmp / "b/truth.json") if rc == 0 else []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    def own(msg: str) -> str:          # the message names the user's fault, not the moved one
        for a, b in zip(moved, items):
            msg = msg.replace(a, b)
        return msg
    if rc:
        return {"ok": False, "rc": rc, "message": own(sim_error(text)), "seconds": s, "truth": []}
    msg = ["The simulator accepts " + ({1: "the fault.", 2: "both faults."}.get(len(items)) or f"all {len(items)} faults.")]
    msg += [own(w.strip()) for w in re.findall(r"WARN: (.*fault.*)", text)]
    for e, x, (t0, t1) in zip(truth, items, times):
        if e["id"] == "P-14" and e["params"].get("kind") in ("rain", "storm") and (t1 is None or t1 - t0 > 700):
            msg.append("The weather cell moves: the check follows it for 700 s, the full run reaches more links.")
        # a t1 at the end of the check means that the fault lasts to the end of the run (P-16 drift=ramp)
        e.update(spec=x, t0=t0, t1=t1 if e["t1"] == CHECK[1] else None)
    return {"ok": True, "rc": 0, "message": " ".join(dict.fromkeys(msg)), "seconds": s, "truth": truth}


def sim_flags(v) -> tuple[str, ...]:
    """Simulator options of a request ({name: value}, as in an experiment): those that change whether a fault is accepted."""
    from .experiments import check_flag
    return tuple(f"--{k}={t}" for k, x in (v if isinstance(v, dict) else {}).items() if (t := check_flag(k, x)))


@route("POST", "topology/try-fault")
def post_try_fault(rq: Req):
    b = rq.body
    return try_fault(str(b.get("set") or ""), str(b.get("name") or ""), b.get("faults"), flags=sim_flags(b.get("sim_flags")),
                     **options(b))


def _warm() -> None:
    """Map positions and networkx before the first page asks for them; the folder of a run that a stopped container left
    behind goes."""
    for d in (CACHE / "probe").glob(".run_*"):
        if time.time() - d.stat().st_mtime > 7200:
            shutil.rmtree(d, ignore_errors=True)
    _quiet(catalogue)
    _quiet(__import__, "networkx")


link_extra_sets()
threading.Thread(target=_quiet, args=(_warm,), daemon=True).start()
