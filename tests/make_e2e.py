#!/usr/bin/env python3
"""Make the experiment "e2e" that several tests read: ten cases on two networks, a second Magneton run, dataset, reports.

    python tests/make_e2e.py [--url http://127.0.0.1:8091] [--jobs 4]

It uses the dashboard like a user, so it is also a test of the whole chain.  About 10 minutes with 4 parallel cases.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

NAME = "e2e"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8091")
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()

    def call(path: str, body=None):
        rq = urllib.request.Request(f"{a.url}/api/{path}", None if body is None else json.dumps(body).encode(),
                                    {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(rq, timeout=120) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            sys.exit(f"{path}: {e.code} {e.read().decode()[:400]}")

    def wait(*stages: str) -> dict:
        while True:
            e = call(f"exp/{NAME}")
            st = {k: (e["stages"].get(k) or {}).get("state") for k in stages}
            if all(s not in (None, "running", "waiting", "queued") for s in st.values()):
                print(time.strftime("%H:%M:%S"), st, flush=True)
                if bad := {k: s for k, s in st.items() if s != "done"}:
                    sys.exit(f"stopped: {bad}; see the experiment on {a.url}/#/exp/{NAME}/check")
                return e
            time.sleep(5)

    call("experiments", {"name": NAME, "topos": ["generator_real/real_s001_n70", "generator_orig_rf/resilient__s002_n190"],
                         "scenarios": ["P-1", "P-17", "N-1", "P-29"]})
    wait("cases", "check")
    call(f"exp/{NAME}/run", {"jobs": a.jobs})
    e = wait("run")
    call(f"exp/{NAME}/magneton", {"run": "tau04", "version": "builtin", "options": {"tau": 0.4}, "cases": None})
    wait("magneton")
    for stage in ("dataset", "report"):
        call(f"exp/{NAME}/{stage}", {})
        wait(stage)
    states = [c["state"] for c in e["cases"]]
    print(f"{states.count('done')} of {len(states)} cases done; {a.url}/#/exp/{NAME}/analyse")
    return 0 if states.count("done") == len(states) else 1


if __name__ == "__main__":
    sys.exit(main())
