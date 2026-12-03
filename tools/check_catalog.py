#!/usr/bin/env python3
"""Compare app/catalog/arguments.json with the sources that the image ships, and print the differences.

    python tools/check_catalog.py [--code <folder>] [--all]

It looks for missing and unknown simulator, runner, writer, translator and Magneton options, scenarios, parameters,
choices, ranges, alarms, defaults, realism steps and calibrations (mwdash/catalog.py, differences()).  On the PC the
sources are context/code, inside the container the code folder of the image.
--all also lists the accepted differences with their reasons.  Exit code 1 when a difference has no reason.

Run it after a change of arguments.json and after building the image from another simulator source.
"""
import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
CONTEXT = HERE / "context/code"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code", type=Path, default=os.environ.get("MWU_CODE") or (CONTEXT if CONTEXT.is_dir() else "/opt/mwu/code"),
                    help="folder with unified_sim/, magneton_runner/ and docs/")
    ap.add_argument("--all", action="store_true", help="also list the accepted differences")
    a = ap.parse_args()
    if not (Path(a.code) / "unified_sim/cc/mw-unified.cc").is_file():
        print(f"{a.code} holds no simulator source; give --code", file=sys.stderr)
        return 2
    os.environ["MWU_CODE"] = str(a.code)        # read by mwdash.config at import
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(HERE / "app"))
    from mwdash import catalog
    sim, f = catalog.simulator(), catalog.texts()
    bad, ok = catalog.differences()
    print(f"sources: {a.code}")
    print(f"simulator: {len(sim['options'])} options, {len(sim['scenarios'])} scenarios with "
          f"{sum(len(s['params']) for s in sim['scenarios'])} parameters, {len(sim['steps'])} realism steps "
          f"({len(sim['fixed'])} without a switch, off by default: {sim['default_skip'] or 'none'})")
    print(f"arguments.json: {sum(len(g['args']) for g in f['groups'])} arguments in {len(f['groups'])} groups, "
          f"{len(f['scenarios'])} scenarios, {len(f['realism_steps'])} realism steps, {len(f['calibrations'])} calibrations")
    if a.all:
        print("\n".join(f"  accepted: {x}" for x in ok))
    print("\n".join(f"  DIFFERENCE: {x}" for x in bad) + ("\n" if bad else "") + f"{len(bad)} differences, {len(ok)} accepted with a reason")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
