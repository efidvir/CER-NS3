"""The trash folder of the data volume: list, put back, empty (DESIGN.md section 4.10).

experiments.py and algorithms.py move folders here under a name with the time; that name is the item's id.  The content says what
an item is.  An experiment holds its own path in sim.sh and cases.csv, so it can go back to its old name only.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
from functools import lru_cache
from pathlib import Path

from .config import ALGOS, EXP, NAME, TRASH, Bad
from .http import Req, route

#: <experiment>__20261202_190119, with "x" behind it when that name was taken; algorithm_<version>_20261202_190119_123456
IDS = {"experiment": re.compile(r"(.+)__(\d{8})_(\d{6})x*"), "algorithm": re.compile(r"algorithm_(.+)_(\d{8})_(\d{6})(?:_\d+)?")}

#: one change at a time: an item that is being removed cannot be put back
LOCK = threading.Lock()


@lru_cache(maxsize=4096)
def _bytes(path: str, changed: int) -> int:
    """Size of everything below a folder; links are not followed.  Nothing in the trash changes, so it is counted once."""
    return sum(os.lstat(os.path.join(base, f)).st_size for base, _, fs in os.walk(path) for f in fs)


def item(p: Path) -> dict:
    """{id, kind, name, when, bytes} of one entry of the trash; when = "2026-12-02 19:01:19" or null."""
    kind = "experiment" if (p / "experiment.json").is_file() else "algorithm" if (p / "meta.json").is_file() else "other"
    m = IDS[kind].fullmatch(p.name) if kind in IDS else next((m for rx in IDS.values() if (m := rx.fullmatch(p.name))), None)
    if kind != "other" and not (m and NAME.fullmatch(m[1])):
        kind = "other"                    # moved here by hand: the old name is unknown
    st = p.lstat()
    return {"id": p.name, "kind": kind, "name": m[1] if m else p.name,
            "when": re.sub(r"(....)(..)(..) (..)(..)(..)", r"\1-\2-\3 \4:\5:\6", f"{m[2]} {m[3]}") if m else None,
            "bytes": _bytes(str(p), st.st_mtime_ns) if p.is_dir() and not p.is_symlink() else st.st_size}


def entry(i) -> Path:
    """The entry with exactly this id."""
    p = TRASH / i if isinstance(i, str) and re.fullmatch(r"[^/\x00]{1,255}", i) and i not in (".", "..") else None
    if p is None or not os.path.lexists(p):
        raise Bad(f"the trash has no item {str(i)[:100]!r}; load the page again")
    return p


@route("GET", "trash")
def listing(rq: Req) -> dict:
    """Newest first."""
    out = sorted((item(p) for p in TRASH.iterdir()), key=lambda x: x["when"] or "", reverse=True) if TRASH.is_dir() else []
    return {"items": out, "bytes": sum(x["bytes"] for x in out)}


@route("POST", "trash/restore")
def restore(rq: Req) -> dict:
    with LOCK:
        p = entry(rq.body.get("id"))
        x = item(p)
        if x["kind"] == "other":
            raise Bad(f"{p.name} is neither an experiment nor a Magneton version; it can only be removed")
        dst = (EXP if x["kind"] == "experiment" else ALGOS) / x["name"]
        what = "an experiment" if x["kind"] == "experiment" else "a Magneton version"
        used = f"the name '{x['name']}' is in use: there is {what} with it. Move that one to the trash first"
        if dst.exists():
            raise Bad(used)
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            p.rename(dst)
        except OSError as e:            # made at this moment
            raise Bad(used if dst.exists() else f"{p.name} cannot be put back ({e.strerror})") from None
    return {"ok": True, "kind": x["kind"], "name": x["name"]}


@route("POST", "trash/empty")
def empty(rq: Req) -> dict:
    """Remove exactly the named items for good; removed = their number."""
    ids = rq.body.get("ids")
    if not isinstance(ids, list) or not ids:
        raise Bad("ids: send the list of items to remove")
    with LOCK:
        todo = [(p, item(p)["bytes"]) for p in dict.fromkeys(entry(i) for i in ids)]      # all are checked before one goes
        for p, _ in todo:
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    return {"ok": True, "removed": len(todo), "bytes": sum(b for _, b in todo)}
