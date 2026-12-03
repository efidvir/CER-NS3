#!/usr/bin/env python3
"""Re-key a calibration file's alarm keys from ALARM_ID strings to alarm-catalog keys.

Why this exists (interface mismatch between component E and components A/B):

* ``calib_*.json`` -> ``alarms.rate_per_ne_day_by_key`` / ``duration_s_by_key`` /
  ``scheduled_ops[].alarm_key`` are keyed by the real ``ALARM_ID`` string ("2007", "606",
  "40000", or ``noid:<DESCRIPTION>``) -- see ``alarms.key_convention`` in the file.
* The simulator copies those strings verbatim into ``events.csv`` and only de-duplicates the
  state-driven keys when they are spelled as catalog keys (``radio_lof``, ``rsl_out_of_range``,
  ...), so with ID keys it ALSO emits ~830 extra radio down/up events per 68-site day on top
  of the ones its RF model raises.
* ``writer/insight_writer.py`` refuses any key that is not a key of ``alarm_catalog.json``
  ("events.csv: alarm_key '2007' is not in alarm_catalog.json") and stops.

The runner does not edit either component.  It writes a derived copy of the calibration
with the alarm keys mapped to catalog keys:

  1. a key that already is a catalog key is kept;
  2. otherwise the catalog types with the same ALARM_ID (or, for ``noid:<d>``, no ALARM_ID and
     DESCRIPTION ``d``) are candidates; preference: ``writer_usable`` true, DESCRIPTION equal
     to the calibration's ``key_description``, then the largest real count for this population
     (``count_by_operator``), then the largest total count;
  3. keys with no candidate are dropped (listed in ``_runner_rekey.dropped``);
  4. rates of ID keys that land on the same catalog key are summed; the duration
     quantiles of the highest-rate source key are used.

Everything else in the file is unchanged.  The mapping is recorded in
``_runner_rekey`` inside the derived file.

    python calib_keys.py --calib calib_net_a.json --catalog alarm_catalog.json --out calib_net_a.runner.json
"""
from __future__ import annotations

import argparse
import copy
import json
from collections import defaultdict
from pathlib import Path


def build_index(catalog: dict) -> tuple[dict, dict]:
    by_id, by_desc = defaultdict(list), defaultdict(list)
    for key, t in catalog["types"].items():
        aid = t.get("ALARM_ID")
        if aid is None or str(aid) in ("", "None", "null"):
            by_desc[str(t.get("DESCRIPTION") or "")].append(key)
        else:
            by_id[str(aid)].append(key)
    return by_id, by_desc


def pick(key: str, desc: str | None, pop: str, catalog: dict, by_id: dict, by_desc: dict) -> str | None:
    types = catalog["types"]
    if key in types:
        return key
    if key.startswith("noid:"):
        cands = list(by_desc.get(key[5:], []))
    else:
        cands = list(by_id.get(key, []))
    if not cands:
        return None

    def score(k):
        t = types[k]
        return (bool(t.get("writer_usable", True)),
                bool(desc) and str(t.get("DESCRIPTION") or "").strip().lower() == str(desc).strip().lower(),
                (t.get("count_by_operator") or {}).get(pop, 0),
                t.get("count") or 0)

    best = max(cands, key=score)
    return best if types[best].get("writer_usable", True) else None


def rekey(calib: dict, catalog: dict) -> dict:
    pop = str(calib.get("population") or "")
    by_id, by_desc = build_index(catalog)
    out = copy.deepcopy(calib)
    al = out.get("alarms") or {}
    desc = al.get("key_description") or {}
    mapping, dropped = {}, []
    rates = al.get("rate_per_ne_day_by_key") or {}
    durs = al.get("duration_s_by_key") or {}
    new_rate, new_dur, src_rate = {}, {}, {}
    for k, r in rates.items():
        ck = pick(k, desc.get(k), pop, catalog, by_id, by_desc)
        if ck is None:
            dropped.append(k)
            continue
        mapping[k] = ck
        new_rate[ck] = new_rate.get(ck, 0.0) + float(r or 0.0)
        if k in durs and float(r or 0.0) >= src_rate.get(ck, -1.0):
            new_dur[ck] = durs[k]
            src_rate[ck] = float(r or 0.0)
    if rates:
        al["rate_per_ne_day_by_key"] = new_rate
        al["duration_s_by_key"] = new_dur
    ops = []
    for op in out.get("scheduled_ops") or []:
        k = str(op.get("alarm_key"))
        ck = pick(k, op.get("description"), pop, catalog, by_id, by_desc)
        if ck is None:
            dropped.append(f"scheduled_ops:{k}")
            continue
        mapping[k] = ck
        ops.append(dict(op, alarm_key=ck))
    if "scheduled_ops" in out:
        out["scheduled_ops"] = ops
    out["_runner_rekey"] = {
        "why": "calibration alarm keys are ALARM_ID strings; simulator de-dup and writer need catalog keys",
        "mapping": mapping, "dropped": sorted(set(dropped)),
    }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--calib", required=True)
    ap.add_argument("--catalog", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    calib = json.loads(Path(a.calib).read_text(encoding="utf-8"))
    catalog = json.loads(Path(a.catalog).read_text(encoding="utf-8"))
    out = rekey(calib, catalog)
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    rk = out["_runner_rekey"]
    print(f"[calib_keys] {a.calib}: {len(rk['mapping'])} keys mapped, {len(rk['dropped'])} dropped -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
