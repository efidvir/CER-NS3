#!/usr/bin/env python3
"""Magneton simulator dashboard: a web layer over the repository's own runner scripts (DESIGN.md).

    python3 server.py [--host 0.0.0.0] [--port 8080]

The HTTP layer is mwdash/http.py; each module below registers its own addresses.  Every experiment is a normal
runner work folder under $MWU_DATA/experiments/<name>, so anything the dashboard does
can also be done by hand in the same folder.  The dashboard never edits simulator output.
"""
from __future__ import annotations

import argparse
import importlib
import sys
import threading
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mwdash import config, http  # noqa: E402

#: a module that fails to import is reported at start and in /api/health; the rest keeps working
MODULES = ("catalog", "topo", "experiments", "preflight", "live", "analysis", "algorithms", "files", "trash")
FAILED: dict[str, str] = {}


@http.route("GET", "health")
def health(rq):
    return {"ok": not FAILED, "failed": FAILED, "modules": [m for m in MODULES if m not in FAILED]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    for d in (config.EXP, config.ALGOS, config.CACHE):
        d.mkdir(parents=True, exist_ok=True)
    for m in MODULES:
        try:
            importlib.import_module("mwdash." + m)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            FAILED[m] = f"{type(e).__name__}: {e}"
    if "experiments" not in FAILED:
        from mwdash import experiments
        threading.Thread(target=experiments.tidy_all, daemon=True, name="tidy").start()
    print(f"[dashboard] listening on port {a.port} inside the container; on this PC the address is http://127.0.0.1:8090, "
          f"unless the port was mapped differently  code {config.CODE}  data {config.DATA}  binary {config.BINARY}"
          + (f"  FAILED modules: {', '.join(FAILED)}" if FAILED else ""), flush=True)
    http.Server((a.host, a.port), http.Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
