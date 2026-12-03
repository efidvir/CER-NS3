#!/usr/bin/env python3
"""Validate an Insight nm-db export directory (simulated or real) against the real format.

    # 1. build a reference profile from real exports (sampled)
    python3 validate_insight.py profile --real <export folder> [--real <another> ...] --out real_profile_nmdb.json [--max-files 4 --max-lines 20000]

    # 2. check a directory against the profile (or directly against real dirs)
    python3 validate_insight.py check --dir <insight_dir> --profile real_profile_nmdb.json
    python3 validate_insight.py check --dir <insight_dir> --real <real_dir> [--real ...]
    #    + per-operator alarm vocabulary (the writer's --style):  ... check ... --style net_a

Record kinds: alarm, link_1p0, link_group, link_nested, ls_phy, ls_grp, ls_1p0.
Checks: file naming and week bucketing, JSON layout, key sets per kind, value types per key,
enumerations, timestamp / id formats, internal consistency (DURATION, STATE, COMPLETE_LINK_ID,
AVAILABILITY), Java HashMap key order, and the joins alarm -> cm_link -> cm_linkstatus.
With --style (realism Phase 0, B5 / AL-14) also the (DESCRIPTION, ALARM_ID, SEVERITY) triples of
cm_alarm against that operator's own values in alarm_catalog.json.  A wrong id/severity is a FAIL only
for a writer output that carries the writer's realism marker writer_meta.json (written for bundles with
manifest["realism"], which also supplies the style when --style is absent); for legacy writer output it is
a WARN (vocabulary kept by design).  Without --style and without the marker the output is unchanged.
Prints one line per check ([PASS]/[WARN]/[FAIL]) and exits 1 if any check FAILs.

The profile holds key names, type names and enumerations only (IPs masked); no identities.
"""
import argparse
import collections
import glob
import ipaddress
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
# IPv6 candidates (hex groups joined by colons); only those ipaddress accepts are masked, so
# clock times such as 12:30:45 stay as they are
IP6_RE = re.compile(r"(?<![0-9A-Za-z:.])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![0-9A-Za-z:])")
TS_RE = re.compile(r"^\d{8}T\d{6}Z$")
WEEK_FILE_RE = re.compile(r"^cm_(alarm|linkstatus)_(\d{4})_w(\d{2})__nm-db\.jsonl$")
STYLES = ("net_a", "net_b", "net_c", "net_d")     # operators of alarm_catalog.json (writer --style)
WRITER_META = "writer_meta.json"     # marker sidecar of insight_writer.py for bundles with manifest["realism"]
ENUM_FIELDS = ("STATE", "SEVERITY", "PROBABLE_CAUSE", "X733_EVENTY_TYPE", "LAYER", "DEVICE_TYPE",
               "LINK_SOURCE", "NMS_PRESENCE_DURING_IMPORT", "NMS_PRESENCE_AT_LAST_IMPORT",
               "A_NEI_FUNCTIONAL_TYPE", "A_NEI_GROUP_DESCRIPTION", "A_NEI_GROUP_TYPE",
               "A_NEI_DEVICE_TYPE_FOR_DISPLAY", "A_NEI_PRODUCT_TYPE", "A_NEI_DEVICE_MODEL_FOR_DISPLAY",
               "A_MRMC_SCRIPT_OPERATION_MODE", "A_ATPC_ENABLED", "LINK_CONFIGURATION_STATUS_MISMATCH")
# Keys that are present in real data but that the simulator bundle cannot provide.  They are
# known gaps, reported as WARN, not FAIL.
KNOWN_GAPS = {
    "ls_1p0": {"{X}__PM__RADIO__RSL_T2", "{X}__PM__ETHERNET__OTC", "{X}__PM__ETHERNET__OTT",
               "LINK_STATUS_CALCULATION__{X}_MRMC_TOTAL_PM_COUNT", "LINK_STATUS_CALCULATION__{X}_THROUGHPUT_TOTAL_PM_COUNT"},
    "ls_phy": {"{X}__PM__RADIO__RSL_T2", "LINK_STATUS_CALCULATION__{X}_MRMC_TOTAL_PM_COUNT"},
    "ls_grp": {"{X}__PM__ETHERNET__OTC", "{X}__PM__ETHERNET__OTT",
               "LINK_STATUS_CALCULATION__{X}_MRMC_TOTAL_PM_COUNT", "LINK_STATUS_CALCULATION__{X}_THROUGHPUT_TOTAL_PM_COUNT"},
    "link_1p0": {"{X}_MRMC_SCRIPT_NAME", "NON_NMS_INFO__{X}_PLANNED_MIN_PROFILE", "NON_NMS_INFO__{X}_PLANNED_MAX_PROFILE",
                 "NON_NMS_INFO__{X}_PLANNED_AVERAGE_TRAFFIC_THROUGHPUT", "NON_NMS_INFO__{X}_PLANNED_PEAK_TRAFFIC_THROUGHPUT"},
    "link_nested": {"{X}_MRMC_SCRIPT_NAME", "NON_NMS_INFO__{X}_PLANNED_MIN_PROFILE", "NON_NMS_INFO__{X}_PLANNED_MAX_PROFILE",
                    "NON_NMS_INFO__{X}_PLANNED_AVERAGE_TRAFFIC_THROUGHPUT",
                    "NON_NMS_INFO__{X}_PLANNED_PEAK_TRAFFIC_THROUGHPUT"},
    "link_group": {"NON_NMS_INFO__{X}_PLANNED_MIN_PROFILE", "NON_NMS_INFO__{X}_PLANNED_MAX_PROFILE",
                   "NON_NMS_INFO__{X}_PLANNED_AVERAGE_TRAFFIC_THROUGHPUT",
                   "NON_NMS_INFO__{X}_PLANNED_PEAK_TRAFFIC_THROUGHPUT"},
    "alarm": set(),
}


def known_gap(kind, key):
    for g in KNOWN_GAPS.get(kind.split(".")[0], ()):
        if key in (g.replace("{X}", "A"), g.replace("{X}", "Z"), g.replace("{X}", "X")):
            return True
    return False


# ----------------------------------------------------------------------------------------
# shared format helpers (duplicated from insight_writer so the validator stays independent)


def jhash(s):
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return h


def java_order(keys):
    keys = list(keys)
    cap = 16
    while len(keys) > 0.75 * cap:
        cap *= 2
    return sorted(keys, key=lambda k: ((jhash(k) ^ (jhash(k) >> 16)) & (cap - 1)))


def insight_week(ts):
    d = datetime.strptime(ts[:8], "%Y%m%d").date()
    jan1 = date(d.year, 1, 1)
    start = jan1 - timedelta(days=(jan1.weekday() + 1) % 7)
    w = (d - start).days // 7 + 1
    nj = date(d.year + 1, 1, 1)
    if d >= nj - timedelta(days=(nj.weekday() + 1) % 7):
        w = 1
    return f"{d.year}_w{w:02d}"


def epoch(ts):
    return datetime.strptime(ts, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()


def tname(v):
    return type(v).__name__


def ls_kind(r):
    g = r.get("GROUPED_PHYSICAL_LINK_ID", "")
    return "ls_grp" if g == "TOP_LEVEL_GROUP_LINK" else ("ls_1p0" if g.startswith("TOP_LEVEL_ONE") else "ls_phy")


def link_id_of(d):
    ipk = "A_NEI_IP_V4" if "A_NEI_IP_V4" in d else "A_NEI_IP"
    zpk = ipk.replace("A_", "Z_", 1)
    g = d.get("A_NEI_GROUP_DESCRIPTION") or "1+0"
    return f'{d[ipk]}_{d["A_NEI_IF_INDEX"]}__{d[zpk]}_{d["Z_NEI_IF_INDEX"]}__{g}__nm-db'


def end_norm(k, X):
    if k.startswith(f"LINK_STATUS_CALCULATION__{X}_"):
        return "LINK_STATUS_CALCULATION__X_" + k[len(f"LINK_STATUS_CALCULATION__{X}_"):]
    return "X" + k[1:]


def _mask6(m):
    try:
        ipaddress.IPv6Address(m.group(0))
    except ValueError:
        return m.group(0)
    return "<IP>"


def mask(v):
    return IP6_RE.sub(_mask6, IP_RE.sub("<IP>", v)) if isinstance(v, str) else v


# ----------------------------------------------------------------------------------------
# reading


def iter_lines(path, max_lines):
    with open(path, encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            if max_lines and i >= max_lines:
                break
            yield line.rstrip("\n")


def family_files(d):
    al = sorted(f for f in glob.glob(os.path.join(d, "cm_alarm_*__nm-db.jsonl")))
    ls = sorted(f for f in glob.glob(os.path.join(d, "cm_linkstatus_*__nm-db.jsonl")))
    lk = os.path.join(d, "cm_link__nm-db.jsonl")
    al = [f for f in al if os.path.basename(f).split("_")[2] not in ("1999", "2000")]
    return al, ls, (lk if os.path.exists(lk) else None)


def pick_files(files, n):
    """The n largest files (sampling real exports); all files when n is 0."""
    if not n or len(files) <= n:
        return files
    return sorted(sorted(files, key=os.path.getsize, reverse=True)[:n])


class Profile:
    """Key presence, types and enumerations per record kind."""

    def __init__(self):
        self.n = collections.Counter()
        self.keys = collections.defaultdict(collections.Counter)
        self.types = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
        self.enums = collections.defaultdict(collections.Counter)
        self.alarm_types = collections.Counter()

    def add(self, kind, rec):
        self.n[kind] += 1
        for k, v in rec.items():
            self.keys[kind][k] += 1
            self.types[kind][k][tname(v)] += 1
            if k in ENUM_FIELDS and isinstance(v, str):
                self.enums[f"{kind}.{k}"][mask(v)] += 1
        if kind.startswith("ls_") and not kind.endswith(".end"):
            # per-end view: keys of each end that reported anything, normalised to X
            for X in "AZ":
                pre = (f"{X}__", f"{X}_PM_", f"LINK_STATUS_CALCULATION__{X}_")
                ek = {k: v for k, v in rec.items() if k.startswith(pre)}
                if ek:
                    self.add(kind + ".end", {end_norm(k, X): v for k, v in ek.items()})
        if kind == "alarm":
            self.alarm_types[f'{rec.get("ALARM_ID", "")}|{mask(rec.get("DESCRIPTION"))}'] += 1

    def to_json(self):
        return {"n": dict(self.n),
                "keys": {k: {kk: round(c / self.n[k], 5) for kk, c in v.items()} for k, v in self.keys.items()},
                "types": {k: {kk: dict(c) for kk, c in v.items()} for k, v in self.types.items()},
                "enums": {k: dict(v.most_common(200)) for k, v in self.enums.items()},
                "alarm_types": dict(self.alarm_types.most_common(2000))}


def read_dir(d, prof, max_files=0, max_lines=0, collect=None):
    """Feed every record of an export dir into a Profile; optionally collect records."""
    al, ls, lk = family_files(d)
    if lk:
        for line in iter_lines(lk, 0):
            r = json.loads(line)
            kind = "link_group" if r.get("PHYSICAL_LINKS") else "link_1p0"
            prof.add(kind, r)
            for p in r.get("PHYSICAL_LINKS") or []:
                prof.add("link_nested", p)
            if collect is not None:
                collect["link"].append((r, line))
    for f in pick_files(al, max_files):
        for line in iter_lines(f, max_lines):
            r = json.loads(line)
            prof.add("alarm", r)
            if collect is not None:
                collect["alarm"].append((r, line, os.path.basename(f)))
    for f in pick_files(ls, max_files):
        for line in iter_lines(f, max_lines):
            r = json.loads(line)
            prof.add(ls_kind(r), r)
            if collect is not None:
                collect["ls"].append((r, line, os.path.basename(f)))


def build_ref(dirs, max_files, max_lines):
    """Pooled profile (key/type/enum unions) + per-dir key presence (for the required-key core)."""
    pooled = Profile()
    per = {}
    for d in dirs:
        p = Profile()
        read_dir(d, p, max_files, max_lines)
        for kind in p.n:
            pooled.n[kind] += p.n[kind]
            pooled.keys[kind].update(p.keys[kind])
            for k, c in p.types[kind].items():
                pooled.types[kind][k].update(c)
        for k, c in p.enums.items():
            pooled.enums[k].update(c)
        pooled.alarm_types.update(p.alarm_types)
        name = "/".join(os.path.normpath(d).split(os.sep)[-2:])
        per[name] = {"n": dict(p.n), "keys": {k: {kk: round(c / p.n[k], 5) for kk, c in v.items()}
                                               for k, v in p.keys.items()}}
    out = pooled.to_json()
    out["per_dir"] = per
    return out


def required_keys(ref, kind, min_n=20):
    """Keys present in >=99% of the records of this kind in EVERY reference dir that has the kind."""
    sets = []
    for name, pd in ref.get("per_dir", {}).items():
        if pd["n"].get(kind, 0) >= min_n:
            sets.append({k for k, p in pd["keys"][kind].items() if p >= 0.99})
    if not sets:
        return {k for k, p in ref["keys"][kind].items() if p >= 0.99}
    return set.intersection(*sets)


# ----------------------------------------------------------------------------------------
# checks


class Report:
    def __init__(self):
        self.lines = []
        self.fail = self.warn = self.ok = 0

    def add(self, status, name, detail=""):
        self.lines.append(f"[{status}] {name}" + (f": {detail}" if detail else ""))
        if status == "FAIL":
            self.fail += 1
        elif status == "WARN":
            self.warn += 1
        else:
            self.ok += 1

    def check(self, cond, name, detail="", warn_only=False):
        self.add("PASS" if cond else ("WARN" if warn_only else "FAIL"), name, detail)


def short(xs, n=6):
    xs = sorted(xs)
    return ", ".join(map(str, xs[:n])) + (f" ... (+{len(xs) - n})" if len(xs) > n else "")


def style_vocabulary(types, style):
    """One operator's real alarm vocabulary from alarm_catalog.json: DESCRIPTION (every real variant) -> Counter{(ALARM_ID or "", SEVERITY):
    rows}, where SEVERITY is the operator's own severity of that catalog type (severity_by_operator)."""
    voc = collections.defaultdict(collections.Counter)
    for t in types.values():
        n = (t.get("count_by_operator") or {}).get(style, 0)
        if n <= 0:
            continue
        sev = (t.get("severity_by_operator") or {}).get(style) or t.get("SEVERITY")
        for desc in t.get("description_variants") or {t.get("DESCRIPTION"): n}:
            voc[desc][(str(t.get("ALARM_ID") or ""), sev)] += n
    return voc


def writer_meta(d):
    """The writer's realism marker of an output dir ({} when absent: legacy writer output or real export)."""
    p = os.path.join(d, WRITER_META)
    try:
        with open(p, encoding="utf-8") as fh:
            m = json.load(fh)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def check_style(alarms, rep, style, sim=True, strict=True):
    """Realism Phase 0, B5 (AL-14): the (DESCRIPTION, ALARM_ID, SEVERITY) triples of cm_alarm against the
    style's operator in alarm_catalog.json.
      * FAIL: the operator raises this DESCRIPTION but never with this (ALARM_ID, SEVERITY), e.g. Network A
        LOST CONTACT with 40000 (real Network A rows carry no ALARM_ID) or Network B power-up 1769 (Network B: 32004).
        WARN only: a real but minority id of the operator (Network A Under voltage 32000).
      * WARN: triples absent from the operator's catalog vocabulary, including DESCRIPTIONs the operator
        never raises (a scenario pop-up such as R-13 holdover 5012 on Network B, or background drawn from another
        population): reported, not failed, because every scenario keeps its pop-ups.
    In --as-real mode (sim False) both lines are WARN at most; strict False (writer output without the
    realism marker: a legacy bundle, whose vocabulary is kept by design) also turns FAIL into WARN."""
    types = json.load(open(os.path.join(HERE, "alarm_catalog.json"), encoding="utf-8"))["types"]
    voc = style_vocabulary(types, style)
    seen = collections.Counter((r.get("DESCRIPTION"), str(r.get("ALARM_ID") or ""), r.get("SEVERITY"))
                               for r in alarms)
    wrong, minority, absent = {}, {}, {}
    for tri, n in seen.items():
        real = voc.get(tri[0])
        if not real or tri[1:] not in real:
            absent[tri] = n
            if real:
                wrong[tri] = n
        elif tri[1:] != real.most_common(1)[0][0]:
            minority[tri] = n

    def fmt(d):
        return short([f"{desc}|{aid or 'no id'}|{sev} x{n}" for (desc, aid, sev), n in d.items()])
    status = "FAIL" if wrong else ("WARN" if minority else "PASS")
    if status == "FAIL" and not (sim and strict):
        status = "WARN"
    detail = (f"never written by {style}: {fmt(wrong)}" if wrong else "") + \
        ("; " if wrong and minority else "") + (f"minority id of {style}: {fmt(minority)}" if minority else "")
    if wrong and sim and not strict:
        detail += f" (no {WRITER_META}: legacy writer output, vocabulary kept by design; WARN only)"
    rep.add(status, f"alarm[{style}]: (DESCRIPTION, ALARM_ID, SEVERITY) are {style}'s real values "
            f"(alarm_catalog.json per operator)", detail or f"{len(seen)} triples, {sum(seen.values())} rows")
    rep.check(not absent, f"alarm[{style}]: every (DESCRIPTION, ALARM_ID, SEVERITY) triple exists in "
              f"alarm_catalog.json for {style}", fmt(absent) if absent else f"{len(seen)} triples", warn_only=True)


def check_dir(d, ref, rep, max_files=0, max_lines=0, sim=True, style=None):
    """style: the writer's --style (B5 per-operator vocabulary).  An output with the writer's realism marker
    (writer_meta.json) is checked with its own style also when style is not given, and strictly (FAIL)."""
    meta = writer_meta(d)
    if style and meta.get("style") and meta["style"] != style:
        rep.add("WARN", f"style: --style {style} but {WRITER_META} says the writer used {meta['style']}")
    style = style or meta.get("style")
    prof = Profile()
    col = collections.defaultdict(list)
    read_dir(d, prof, max_files, max_lines, col)
    al, ls, lk = family_files(d)
    rep.check(lk is not None, "files: cm_link__nm-db.jsonl present")
    rep.check(bool(al), "files: at least one cm_alarm_<yyyy>_w<ww>__nm-db.jsonl", f"{len(al)} files")
    rep.check(bool(ls), "files: at least one cm_linkstatus_<yyyy>_w<ww>__nm-db.jsonl", f"{len(ls)} files")
    bad = [os.path.basename(f) for f in al + ls if not WEEK_FILE_RE.match(os.path.basename(f))]
    rep.check(not bad, "files: weekly file names match cm_<index>_<yyyy>_w<ww>__nm-db.jsonl", short(bad))

    # ---- JSON layout and key order
    lay = order_bad = tot = 0
    for fam in ("link", "alarm"):
        for item in col[fam]:
            r, line = item[0], item[1]
            tot += 1
            if json.dumps(r) != line:
                lay += 1
            if list(r) != java_order(r):
                order_bad += 1
    ls_lay = sum(1 for r, line, _ in col["ls"] if json.dumps(r) != line)
    rep.check(lay + ls_lay <= (0 if sim else 0.01 * max(1, tot + len(col["ls"]))), "layout: each line == json.dumps(obj) (', ' / ': ' separators, non-ASCII escaped as in real files)",
              f"{lay + ls_lay} of {tot + len(col['ls'])} differ")
    rep.check(order_bad == 0, "key order: cm_alarm / cm_link records in Java HashMap order",
              f"{order_bad} of {tot} differ", warn_only=not sim)

    # ---- week bucketing
    wk_bad = collections.Counter()
    for r, _, fn in col["alarm"]:
        m = WEEK_FILE_RE.match(fn)
        if m and insight_week(r["RAISED_TIME_EMS"]) != f"{m.group(2)}_w{m.group(3)}":
            wk_bad["alarm"] += 1
    for r, _, fn in col["ls"]:
        m = WEEK_FILE_RE.match(fn)
        if m and insight_week(r["PM_TIMESTAMP_NE"]) != f"{m.group(2)}_w{m.group(3)}":
            wk_bad["linkstatus"] += 1
    rep.check(not wk_bad, "weeks: alarm by RAISED_TIME_EMS, linkstatus by PM_TIMESTAMP_NE (Java US week, yyyy)",
              str(dict(wk_bad)) if wk_bad else f"{len(col['alarm'])} alarms, {len(col['ls'])} PM rows")

    # ---- key sets and types per kind
    for kind in sorted(set(prof.n) | set(ref["n"])):
        if kind not in prof.n:
            rep.add("WARN", f"keys[{kind}]: no {kind} records in this directory")
            continue
        if kind not in ref["n"]:
            rep.add("FAIL", f"keys[{kind}]: record kind absent from the real reference")
            continue
        real_keys = ref["keys"][kind]
        mine = set(prof.keys[kind])
        extra = mine - set(real_keys)
        rep.check(not extra, f"keys[{kind}]: every key exists in real data", short(extra))
        always = required_keys(ref, kind)
        missing = always - mine
        gaps = {k for k in missing if known_gap(kind, k)}
        hard = missing - gaps
        if sim:
            rep.check(not hard, f"keys[{kind}]: keys present in >=99% of real records (every operator) are written",
                      short(hard) if hard else f"{len(always)} keys")
            if gaps:
                rep.add("WARN", f"keys[{kind}]: known gaps", short(gaps, 10))
        tbad = []
        for k in mine & set(real_keys):
            rt = set(ref["types"][kind].get(k, {}))
            st = set(prof.types[kind][k])
            if not st <= rt:
                tbad.append(f"{k}:{sorted(st - rt)} real {sorted(rt)}")
        rep.check(not tbad, f"types[{kind}]: value types as in real data", short(tbad, 4))
    # ---- enumerations (alarm fields also from the full-population catalog)
    cat_enums = collections.defaultdict(set)
    catp = os.path.join(HERE, "alarm_catalog.json")
    if os.path.exists(catp):
        for t in json.load(open(catp, encoding="utf-8"))["types"].values():
            cat_enums["alarm.DEVICE_TYPE"].update(t.get("device_types", {}))
            cat_enums["alarm.STATE"].update(t.get("state_dist", {}))
            cat_enums["alarm.SEVERITY"].update(t.get("severity_dist", {}))
            cat_enums["alarm.PROBABLE_CAUSE"].update(t.get("probable_cause_dist", {}))
            for f in ("X733_EVENTY_TYPE", "LAYER"):
                if t.get(f):
                    cat_enums[f"alarm.{f}"].add(t[f])
    for ek, c in prof.enums.items():
        real = set(ref["enums"].get(ek, {})) | cat_enums.get(ek, set())
        if not real:
            continue
        bad = set(c) - real
        rep.check(not bad, f"enum[{ek}]: values seen in real data", short(bad), warn_only=not sim)
    if sim and prof.alarm_types:
        allowed = set(ref["alarm_types"])
        cat = os.path.join(HERE, "alarm_catalog.json")
        if os.path.exists(cat):         # vocabulary of the whole catalogue
            for t in json.load(open(cat, encoding="utf-8"))["types"].values():
                for desc in t.get("description_variants", {}):
                    allowed.add(f'{t.get("ALARM_ID") or ""}|{desc}')
        bad = set(prof.alarm_types) - allowed
        rep.check(not bad, "enum[alarm]: every (ALARM_ID, DESCRIPTION) pair exists in real data", short(bad))
    if style in STYLES and col["alarm"]:
        check_style([r for r, _, _ in col["alarm"]], rep, style, sim, strict="realism" in meta)

    # ---- alarm formats and consistency
    errs = collections.Counter()
    dbids = collections.Counter()
    for r, _, _ in col["alarm"]:
        for k in ("RAISED_TIME_NE", "RAISED_TIME_EMS", "CLEARED_TIME_NE", "CLEARED_TIME_EMS"):
            if k in r and not TS_RE.match(r[k]):
                errs["timestamp format"] += 1
        if not re.match(r"^\d+$", str(r.get("DB_ID", ""))):
            errs["DB_ID not digits"] += 1
        dbids[r.get("DB_ID")] += 1
        st = r.get("STATE")
        has_c = "CLEARED_TIME_NE" in r and "CLEARED_TIME_EMS" in r and "DURATION" in r
        if st == "RAISED" and ("CLEARED_TIME_NE" in r or "DURATION" in r):
            errs["RAISED with clear fields"] += 1
        if st in ("CLEARED", "EVENT") and not has_c:
            errs[f"{st} without clear fields"] += 1
        if st == "EVENT" and has_c and (r["DURATION"] != 0 or r["CLEARED_TIME_NE"] != r["RAISED_TIME_NE"]):
            errs["EVENT with non-zero duration"] += 1
        if has_c and r["DURATION"] != int(round((epoch(r["CLEARED_TIME_NE"]) - epoch(r["RAISED_TIME_NE"])) * 1000)):
            errs["DURATION != (CLEARED_TIME_NE - RAISED_TIME_NE) ms"] += 1
        if not str(r.get("LINK_END_KEY", "")).startswith(str(r.get("NEI_IP")) + "."):
            errs["LINK_END_KEY != <NEI_IP>.<oid>"] += 1
        if "INTERFACE_KEY" in r and not r["INTERFACE_KEY"].startswith(r["LINK_END_KEY"] + "_"):
            errs["INTERFACE_KEY != <LINK_END_KEY>_<ifIndex>"] += 1
        dp = r.get("DISPLAY_PATH", "")
        if not dp.startswith(str(r.get("NE_NAME"))):
            errs["DISPLAY_PATH not <NE_NAME>[/...]"] += 1
    dup = sum(1 for v in dbids.values() if v > 1)
    tol = 0 if sim else 0.001 * max(1, len(col["alarm"]))
    rep.check(sum(errs.values()) <= tol, "alarm: formats and STATE/DURATION/key consistency",
              (str(dict(errs)) + f" of {len(col['alarm'])} rows") if errs else f"{len(col['alarm'])} rows",
              warn_only=not sim)
    rep.check(dup == 0, "alarm: DB_ID unique", f"{dup} repeated")

    # ---- linkstatus formats and consistency
    errs = collections.Counter()
    seen = collections.Counter()
    for r, _, _ in col["ls"]:
        ts = r.get("PM_TIMESTAMP_NE", "")
        if not TS_RE.match(ts) or ts[11:13] not in ("00", "15", "30", "45") or ts[13:15] != "00":
            errs["PM_TIMESTAMP_NE not on the 15-min grid"] += 1
        if r.get("COMPLETE_LINK_ID") != f'{r.get("LINK_ID")}____{r.get("GROUPED_PHYSICAL_LINK_ID")}':
            errs["COMPLETE_LINK_ID != LINK_ID____GROUPED_ID"] += 1
        if r.get("IS_TOP_LEVEL_LINK") != str(r.get("GROUPED_PHYSICAL_LINK_ID")).startswith("TOP_LEVEL_"):
            errs["IS_TOP_LEVEL_LINK inconsistent"] += 1
        if not re.match(r"^[\d.]+_\d+__[\d.]+_\d+__.+__nm-db$", str(r.get("LINK_ID"))):
            errs["LINK_ID format"] += 1
        for X in "AZ":
            u = r.get(f"{X}__PM__G826_IPX_RADIO_AGG__UAS")
            s = r.get(f"{X}__AVAILABILITY_SEC")
            if u is not None and s is not None and s != 900 - u:
                errs["AVAILABILITY_SEC != 900-UAS"] += 1
            p = r.get(f"{X}__AVAILABILITY_PCT")
            if s is not None and p is not None and abs(p - s / 900) > 1e-9:
                errs["AVAILABILITY_PCT != SEC/900"] += 1
            for k, v in r.items():
                if k.startswith(f"{X}__PM__") and isinstance(v, (int, float)) and not isinstance(v, bool):
                    if any(k.endswith(x) for x in ("__ES", "__SES", "__UAS", "TH_XPIC", "MSE_TH_EXC", "RSL_T1",
                                                   "RSL_T2", "TSL_T1")) and not 0 <= v <= 900:
                        errs["second counter outside 0..900"] += 1
        seen[(r.get("LINK_ID"), r.get("GROUPED_PHYSICAL_LINK_ID"), ts)] += 1
    dup = sum(1 for v in seen.values() if v > 1)
    tol = 0 if sim else 0.001 * max(1, len(col["ls"]))
    rep.check(sum(errs.values()) <= tol, "linkstatus: formats and internal consistency",
              (str(dict(errs)) + f" of {len(col['ls'])} rows") if errs else f"{len(col['ls'])} rows",
              warn_only=not sim)
    rep.check(dup == 0, "linkstatus: one record per (LINK_ID, GROUPED_PHYSICAL_LINK_ID, PM_TIMESTAMP_NE)",
              f"{dup} repeated", warn_only=not sim)

    # ---- joins
    links = [r for r, _ in col["link"]]
    ends, ifkeys, ips, lids, nested = set(), set(), set(), set(), set()
    for d in links:
        ends.update(d.get("LINK_ENDS_KEYS", []))
        for X in "AZ":
            ifkeys.update(d.get(f"{X}_INTERFACE_ALARM_KEY", []))
            ips.add(d.get(f"{X}_NEI_IP_V4") or d.get(f"{X}_NEI_IP"))
        lids.add(link_id_of(d))
        for p in d.get("PHYSICAL_LINKS") or []:
            nested.add((link_id_of(d), p["NESTED_DOCUMENT_ID"]))
    A = [r for r, _, _ in col["alarm"]]
    if A and links:
        j1 = sum(1 for r in A if r.get("LINK_END_KEY") in ends)
        rep.check(j1 == len(A), "join: alarm.LINK_END_KEY in cm_link.LINK_ENDS_KEYS",
                  f"{j1}/{len(A)} = {100 * j1 / len(A):.1f}%", warn_only=not sim)
        j2 = sum(1 for r in A if r.get("NEI_IP") in ips)
        rep.check(j2 == len(A), "join: alarm.NEI_IP is an A/Z IP of cm_link", f"{j2}/{len(A)} = {100 * j2 / len(A):.1f}%",
                  warn_only=not sim)
        withk = [r for r in A if "INTERFACE_KEY" in r]
        j3 = sum(1 for r in withk if r["INTERFACE_KEY"] in ifkeys)
        rep.add("INFO", "join: alarm.INTERFACE_KEY in cm_link.*_INTERFACE_ALARM_KEY",
                f"{j3}/{len(withk)} = {100 * j3 / max(1, len(withk)):.1f}% (real: 17-91%; Ethernet ports are not link interfaces)")
    L = [r for r, _, _ in col["ls"]]
    if L and links:
        j4 = sum(1 for r in L if r["LINK_ID"] in lids)
        rep.check(j4 == len(L), "join: linkstatus.LINK_ID derived from cm_link", f"{j4}/{len(L)} = {100 * j4 / len(L):.1f}%",
                  warn_only=not sim)
        phy = [r for r in L if not r["IS_TOP_LEVEL_LINK"]]
        j5 = sum(1 for r in phy if (r["LINK_ID"], r["GROUPED_PHYSICAL_LINK_ID"]) in nested)
        rep.check(j5 == len(phy), "join: physical GROUPED_PHYSICAL_LINK_ID == PHYSICAL_LINKS[].NESTED_DOCUMENT_ID",
                  f"{j5}/{len(phy)}", warn_only=not sim)
        if sim:
            covered = {r["LINK_ID"] for r in L}
            rep.check(lids <= covered, "join: every cm_link has linkstatus rows", f"{len(lids & covered)}/{len(lids)}",
                      warn_only=True)
    return prof


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("profile")
    p.add_argument("--real", action="append", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--max-files", type=int, default=4)
    p.add_argument("--max-lines", type=int, default=20000)
    c = sp.add_parser("check")
    c.add_argument("--dir", required=True)
    c.add_argument("--profile", help="reference profile JSON (from the profile command)")
    c.add_argument("--real", action="append", help="real export dir(s) to profile on the fly")
    c.add_argument("--max-files", type=int, default=4)
    c.add_argument("--max-lines", type=int, default=20000)
    c.add_argument("--as-real", action="store_true",
                   help="the checked dir is a real export (sampled): no completeness checks, joins as WARN")
    c.add_argument("--style", choices=STYLES,
                   help="operator style the writer used: also check every (DESCRIPTION, ALARM_ID, SEVERITY) "
                        "of cm_alarm against that operator in alarm_catalog.json (realism Phase 0, B5)")
    c.add_argument("--json-report")
    a = ap.parse_args()
    if a.cmd == "profile":
        out = build_ref(a.real, a.max_files, a.max_lines)
        out["source"] = {"dirs": [os.path.basename(os.path.normpath(d)) for d in a.real],
                         "max_files": a.max_files, "max_lines": a.max_lines}
        json.dump(out, open(a.out, "w"), indent=1, ensure_ascii=False)
        print("profile", a.out, out["n"])
        return
    if a.profile:
        ref = json.load(open(a.profile, encoding="utf-8"))
    elif a.real:
        ref = build_ref(a.real, a.max_files, a.max_lines)
    else:
        raise SystemExit("check needs --profile or --real")
    rep = Report()
    mf, ml = (a.max_files, a.max_lines) if a.as_real else (0, 0)
    check_dir(a.dir, ref, rep, mf, ml, sim=not a.as_real, style=a.style)
    print(f"# validate_insight: {a.dir}")
    print(f"# reference: {ref.get('source', {}).get('dirs', a.real)}")
    for line in rep.lines:
        print(line)
    verdict = "PASS" if rep.fail == 0 else "FAIL"
    print(f"# RESULT {verdict}: {rep.ok} pass, {rep.warn} warn, {rep.fail} fail")
    if a.json_report:
        json.dump({"dir": a.dir, "result": verdict, "lines": rep.lines}, open(a.json_report, "w"), indent=1)
    sys.exit(0 if rep.fail == 0 else 1)


if __name__ == "__main__":
    main()
