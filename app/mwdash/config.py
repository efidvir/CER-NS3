"""Paths, limits and small helpers shared by every backend module (DESIGN.md section 3)."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
#: the repository tree inside the image (read-only for the dashboard, except topology/sets links)
CODE = Path(os.environ.get("MWU_CODE", "/opt/mwu/code")).resolve()
DATA = Path(os.environ.get("MWU_DATA", "/data")).resolve()
#: the release simulator; MWU_BINARY_DEBUG is the ns-3 debug-log build (may be missing)
BINARY = os.environ.get("MWU_BINARY", "/opt/mwu/bin/mw-unified")
BINARY_DEBUG = os.environ.get("MWU_BINARY_DEBUG", "/opt/mwu/bin/mw-unified-debug")
NS3 = os.environ.get("MWU_NS3_DIR", "/opt/mwu/ns3")
NS3_DEBUG = os.environ.get("MWU_NS3_DEBUG_DIR", "/opt/mwu/ns3-debug")
EXTRA = Path(os.environ.get("MWU_EXTRA_SETS", "/topologies"))

EXP = DATA / "experiments"
ALGOS = DATA / "algorithms"
CACHE = DATA / "cache"
TRASH = DATA / "trash"
SETS = CODE / "unified_sim/topology/sets"
RUNNER = CODE / "unified_sim/runner"
PY = sys.executable

#: names the user gives (experiments, algorithm versions, Magneton runs)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,50}")
#: one value that goes on a command line
TOKEN = re.compile(r"[A-Za-z0-9_.:+*-]+")
#: "@start:end" of a fault string, seconds
FAULT_TIME = re.compile(r"@(\d+(?:\.\d+)?)(?::(\d+(?:\.\d+)?))?")
LABELS = {"P-%d" % i: "R-%d" % i for i in [*range(1, 20), 26, 27, 28, 29]}
NEW_IDS = ("P-26", "P-27", "P-28", "P-29")


class Bad(Exception):
    """Input the user can fix; the server answers 400 with this text."""


def _cgroup(name: str) -> str:
    try:
        return Path("/sys/fs/cgroup", name).read_text()
    except OSError:
        return ""


def cpus() -> int:
    """Processors that this container may use: those of the machine, or fewer with MWU_CPUS (docker-compose.yml)."""
    n, part = os.cpu_count() or 1, _cgroup("cpu.max").split()
    return min(n, max(1, math.ceil(int(part[0]) / int(part[1])))) if len(part) == 2 and part[0].isdigit() else n


def memory() -> tuple[int | None, int | None]:
    """(total, available) bytes of the machine, or of the container's limit MWU_MEMORY; None where there is no /proc."""
    try:
        m = {k: int(v.split()[0]) << 10 for k, v in (x.split(":", 1) for x in Path("/proc/meminfo").read_text().splitlines())}
    except (OSError, ValueError):
        return None, None
    total, free, limit = m.get("MemTotal"), m.get("MemAvailable"), _cgroup("memory.max").strip()
    if total and free is not None and limit.isdigit() and int(limit) < total:
        cache = re.search(r"^inactive_file (\d+)", _cgroup("memory.stat"), re.M)     # file cache that gives way
        used = int(_cgroup("memory.current") or 0) - (int(cache[1]) if cache else 0)
        total, free = int(limit), max(0, min(free, int(limit) - used))
    return total, free


def has_magneton() -> bool:
    """Is the algorithm in this image?  It can be built without (README.md section 6)."""
    return (CODE / "magneton_runner/adapters/magneton.py").is_file()


def load_json(p: Path, default=None):
    """The file's content, or ``default`` ({} when not given) when it is missing, unreadable or not of the same kind: an object
    for {}, a list for []."""
    default = {} if default is None else default
    try:
        x = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return x if isinstance(x, type(default)) or not isinstance(default, (dict, list)) else default


def write_json(p: Path, obj) -> None:
    """Atomic: a reader sees the old or the new file, never a part.  A write that fails leaves nothing behind."""
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=1)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_csv(p: Path) -> list[dict]:
    """Rows of a CSV file with a head; the byte order mark that Excel writes is skipped."""
    with open(p, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def md5_file(p: Path) -> str | None:
    h = hashlib.md5()
    try:
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def exp_dir(name: str) -> Path:
    if not NAME.fullmatch(name or ""):
        raise Bad("experiment name: letters, digits, _ and - only, up to 51 characters")
    return EXP / name


def need(name: str) -> Path:
    """The folder of an existing experiment."""
    d = exp_dir(name)
    if not (d / "experiment.json").is_file():
        raise Bad(f"no experiment '{name}'")
    return d


def inside(root: Path, rel: str) -> Path:
    """A path below ``root``; links that leave it and '..' are refused."""
    root = Path(root).resolve()
    p = (root / str(rel).lstrip("/")).resolve()
    if p != root and root not in p.parents:
        raise Bad("path outside the allowed folder")
    return p


def case_dir(d: Path, case_id: str) -> Path:
    """<experiment>/cases/<set>/<topo>/<fidelity>/<tag> of a case id the experiment's cases.csv lists."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(low|high)/[A-Za-z0-9_-]+", case_id or ""):
        raise Bad(f"bad case id {case_id!r}")
    return inside(d / "cases", case_id)
