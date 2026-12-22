#!/usr/bin/env python3
"""Canonical simulator bundle -> Ceragon Insight nm-db export files.

Component B of the unified simulator.

    python3 insight_writer.py --bundle <canonical_dir> --out <insight_dir> [--style net_a]

Writes into <insight_dir>:
    cm_link__nm-db.jsonl                       one record per radio link (snapshot)
    cm_linkstatus_<yyyy>_w<ww>__nm-db.jsonl    15-min PM bins, filed by PM_TIMESTAMP_NE week
    cm_alarm_<yyyy>_w<ww>__nm-db.jsonl         one row per alarm occurrence, filed by RAISED_TIME_EMS week
plus the sidecars (not Insight files) ne_map.csv (Insight NE -> simulator node) and wired_links.csv
(the wired / leased links, which cm_link does not carry; WIRED fix).

Rules:
  * every identity (NE name, IP, coordinates) comes from nodes.csv; every radio parameter from
    links.csv; every PM value from pm_radio.csv / pm_eth.csv; every alarm from events.csv
    (+ reach.csv for EMS arrival times and, if the simulator wrote none, LOST CONTACT rows);
  * every alarm text field is copied from alarm_catalog.json (vocabulary of real exports);
  * every hardware convention (sysObjectID, ifIndex, port names, product names) comes from
    device_conventions.json (conventions of real exports);
  * the writer never invents values: a field it cannot derive is omitted (nm-db style) and the
    omission is named below.

Realism model: only when the bundle's manifest.json
carries the key "realism" (the simulator writes it only without --legacy=1) the writer also
  * B1 writes every alarm under the catalog key that the style's operator really uses for it (keys that
    share one DESCRIPTION: LOST CONTACT 40000 / no id, power-up 1769 / 32004, under voltage 32000 / 1762,
    over voltage 32001 / 1761, NE UTC time 40002 / no id), chosen by count_by_operator;
  * B2 takes MRMC_SCRIPT_OPERATION_MODE and ATPC_ENABLED from the links.csv columns acm_mode / atpc
    (operator vocabulary) instead of inferring the mode from PM and writing the real majority ATPC value;
  * writes the sidecar writer_meta.json (style, realism key, alias table): the marker that makes
    validate_insight.py's per-operator vocabulary check (B5) a FAIL-level check for this output;
  * does not write the events of a site without a radio link end (only leased / wired links): cm_link lists
    radio links only, so no NE of cm_link belongs to that site (writer_meta.json).  Such a site's NE is
    named "<site>-1" like the NEs of every other site and is listed, with every wired link, in
    wired_links.csv (WIRED fix), from which the translator restores the simulated graph.
NE-scope events with a radio link_id go to that link end's NE only, with an NE-level interface (B3), and
CLEARED rows with cleared == raised stay CLEARED with CLEARED_TIME_NE = RAISED_TIME_NE (B4): both were
already the behaviour of the code below and are kept for every bundle.  Bundles without "realism"
are written byte for byte as before.
"""
import argparse
import bisect
import collections
import csv
import hashlib
import json
import math
import os
import random
import shutil
import sys
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = "nm-db"
BIN_S = 900
# cm_linkstatustolerances.jsonl (only the Network A style has it)
RSL_TOLERANCE_DB = 3.0
UTIL_AVG_TOL_PCT = 40.0
UTIL_PEAK_TOL_PCT = 84.0
TPUT_OVER_PEAK_PCT = 5.0
TPUT_OVER_AVG_PCT = 0.0
STYLES = ("net_a", "net_b", "net_c", "net_d")
# realism v1 (B2): cm_link *_ATPC_ENABLED words (off, on) per operator, from the real ACTIVE cm_link of each
# operator: Network B writes False/True, Network A / Network C / Network D Disabled/Enabled.  Every word is also a
# value of device_conventions.json config_modes ATPC_ENABLED (checked in Writer.__init__).
ATPC_WORDS = {"net_a": ("Disabled", "Enabled"), "net_b": ("False", "True"),
              "net_c": ("Disabled", "Enabled"), "net_d": ("Disabled", "Enabled")}
WRITER_META = "writer_meta.json"     # realism v1 marker sidecar (Writer.write; read by validate_insight.py)
EMS_DELAY_JSON = os.path.join(HERE, "ems_delay.json")   # realism step 1.2
EMS_CHUNK_S = 21600                  # upload process restarts (stationary) every chunk: bounded cost per query
DEVICE_NAMES_JSON = os.path.join(HERE, "device_alarm_names.json")   # realism step 4.5
CLEAR_MASK_JSON = os.path.join(HERE, "clear_mask.json")   # realism step 1.3
# [TW] realism step 4.7: share of the real 2-carrier hops (no XPIC, no 1+1) that the operator configures as two
# ungrouped 1+0 links on one NE pair instead of an ABC 2+0 group, by the hop's end device types
# [DATA].  Only the Network B style has such hops.
SPLIT_2X1P0_SHARE = {"net_b": {("IP20C", "IP20C"): 1.0, ("IP20G", "IP20G"): 0.5714, ("IP20N", "IP20N"): 1.0,
                             ("IP20G", "IP20N"): 1.0, None: 0.8182}}
# [TW] C3: slots of the E1 (TDM-LIC) card per device [DATA]; further IP20N slots [ASM] when radios use them
TDM_E1_SLOTS = {"IP20N": (10, 7, 6, 11, 9, 8, 5, 4, 3, 2), "IP20G": (1,)}

# ----------------------------------------------------------------------------------------
# Phase 1 item 1.2: NE -> EMS delivery delay per style (realism step "1.2" only)
class EmsDelay:
    """NE -> NMS delivery delay fitted on the real EMS - NE raise delays of the style's operator (writer/ems_delay.json).

    Real Network A delivers in NE order (EMS order inversions between consecutive raises of one NE: 0.02 %), in
    batches (an upload cycle), with a delay density that falls from 0 to ~20 min.  Independent per-alarm draws
    would scramble the NE order, so each Insight NE gets an upload (renewal) process whose residual life is the
    fitted delay: P(G > k) = m_k / m_0 with m = the real delay mass on integer seconds made non-increasing (PAVA).
    An alarm raised at t is delivered at the NE's first upload >= t.  Deterministic from (seed, NE name, hour
    chunk); the process restarts stationary each EMS_CHUNK_S (6 h).  Power-up (unit_power_up*) uses its own fitted
    delay (the NE reports it after the reboot), drawn per event from the power-up quantiles."""

    def __init__(self, style_fit, seed):
        self.seed = int(seed or 0)
        self.fit = style_fit
        m = self.mass(style_fit["raise"]["p"])
        blocks = []                               # PAVA (pool adjacent violators) -> non-increasing mass
        for x in m:
            blocks.append([x, 1])
            while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] < blocks[-1][0] / blocks[-1][1]:
                a = blocks.pop()
                blocks[-1][0] += a[0]
                blocks[-1][1] += a[1]
        mono = []
        for sm, n in blocks:
            mono += [sm / n] * n
        tot = sum(mono)
        self.res = [x / tot for x in mono]        # residual pmf on 0..K (= the stationary first upload)
        self.res_cdf = list(self.cum(self.res))
        surv = [x / self.res[0] for x in self.res] + [0.0]     # P(G > k), k = 0..K+1
        self.gap_cdf = list(self.cum([surv[k - 1] - surv[k] for k in range(1, len(surv))]))  # P(G <= k), k=1..
        pu = style_fit.get("power_up")
        self.pu = pu["p"] if pu else None
        self.cache = {}

    @staticmethod
    def cum(pmf):
        c = 0.0
        for x in pmf:
            c += x
            yield c

    @staticmethod
    def mass(q):
        """Quantile function (p0..p100) -> mass on integer delays 0..ceil(q[100]) (continuity-corrected)."""
        def cdf(x):
            if x < q[0]:
                return 0.0
            if x >= q[100]:
                return 1.0
            i = bisect.bisect_right(q, x) - 1
            while i < 100 and q[i + 1] <= x:
                i += 1
            return (i + (x - q[i]) / (q[i + 1] - q[i])) / 100.0
        K = int(math.ceil(q[100]))
        F = [cdf(k + 0.5) for k in range(K + 1)]
        return [F[0]] + [F[k] - F[k - 1] for k in range(1, K + 1)]

    @staticmethod
    def pick(cdf, u):
        i = bisect.bisect_left(cdf, u)
        return min(i, len(cdf) - 1)

    def rng(self, *parts):
        h = hashlib.md5("|".join(str(p) for p in (self.seed,) + parts).encode()).hexdigest()
        return random.Random(int(h[:16], 16))

    def uploads(self, ne, chunk):
        k = (ne, chunk)
        if k not in self.cache:
            r = self.rng("ems", ne, chunk)
            t0 = chunk * EMS_CHUNK_S
            t = t0 + self.pick(self.res_cdf, r.random())
            ups = [t]
            while t < t0 + EMS_CHUNK_S:
                t += 1 + self.pick(self.gap_cdf, r.random())
                ups.append(t)
            self.cache[k] = ups
        return self.cache[k]

    def upload_after(self, ne, t):
        c = t // EMS_CHUNK_S
        ups = self.uploads(ne, c)
        i = bisect.bisect_left(ups, t)
        if i < len(ups):
            return ups[i]                          # (the last upload of a chunk may lie past its end)
        return self.uploads(ne, c + 1)[0]

    def power_up(self, ne, key, t):
        q = self.pu
        u = self.rng("pu", ne, key, t).random() * 100.0
        i = min(int(u), 99)
        return int(round(q[i] + (q[i + 1] - q[i]) * (u - i)))


# ----------------------------------------------------------------------------------------
# [TW] realism step 1.3: clear masking per style
class ClearMask:
    """Step 1.3.  Real Network A and Network B exports write CLEARED_TIME_NE = RAISED_TIME_NE (DURATION 0) on
    93-99.9 % of the CLEARED rows of every NE-reported alarm type (RF types: Network A RX level 99.4 %, LOF 97.9 %,
    degrade 98.6 %, remote comm 93.2 %; Network B 90-99 %).
    Network A also writes the EMS clear = EMS raise on 95-99 % of those rows, Network B delivers the EMS clear at its own
    time (3-45 %).  Network C and Network D carry NE durations (not masked).  The writer masks a CLEARED row of key k
    when a deterministic draw (seed, NE, key, NE raise, NE clear) falls below the real per-key share
    ne_equal_share (writer/clear_mask.json; keys with fewer than min_n real
    rows take the style's pooled NE-reported share), and then writes the EMS clear = EMS raise when a second draw
    falls below ems_equal_given_ne_equal_share.  NMS-raised types (LOST CONTACT ...) are never masked.
    events.csv (truth) and the NE log numbering keep the real clear second."""

    def __init__(self, fit, style, seed):
        st = fit["styles"][style]
        self.scopes = fit.get("apply_scopes")
        self.keys = {k: v for k, v in st["keys"].items() if v.get("usable") and v.get("ne_equal_share") is not None}
        self.pooled = st.get("pooled_ne_reported") or {}
        self.seed = int(seed or 0)
        self.info = {"source": os.path.basename(CLEAR_MASK_JSON), "split_frozen_utc": fit.get("split_frozen_utc"),
                     "style": style, "keys_fitted": len(self.keys), "pooled_ne_reported": self.pooled,
                     "apply_scopes": self.scopes}

    def shares(self, key, entry):
        """-> (P(NE clear = NE raise), P(EMS clear = EMS raise | masked)) or None (not masked)."""
        if self.scopes is not None and entry.get("scope") not in self.scopes:
            return None
        v = self.keys.get(key) or self.pooled
        p = v.get("ne_equal_share")
        if p is None:
            return None
        q = v.get("ems_equal_given_ne_equal_share")
        return float(p), float(q if q is not None else 0.0)

    def u(self, *parts):
        h = hashlib.md5("|".join(str(p) for p in (self.seed, "1.3") + parts).encode()).hexdigest()
        return int(h[:13], 16) / float(1 << 52)

    def ems_delay(self, key, u):
        """EMS clear - EMS raise (s) of a masked row whose EMS clear differs from its EMS raise: the real quantiles
        ems_delay_given_unequal_s of the key (else pooled), piecewise linear in u, clamped to [p05, p99].  Used only
        for rows without a physical duration in the simulator (zero-duration CLEARED rows: their delivered clear
        coincides with the raise).  None when the fit has no such quantiles (older clear_mask.json)."""
        q = (self.keys.get(key) or {}).get("ems_delay_given_unequal_s") or self.pooled.get("ems_delay_given_unequal_s")
        if not q:
            return None
        pts = sorted((int(k[1:]) / 100.0, float(v)) for k, v in q.items()
                     if len(k) == 3 and k[0] == "p" and k[1:].isdigit())
        if not pts:
            return None
        if u <= pts[0][0]:
            return pts[0][1]
        for (q0, v0), (q1, v1) in zip(pts, pts[1:]):
            if u <= q1:
                return v0 + (v1 - v0) * (u - q0) / (q1 - q0)
        return pts[-1][1]


# ----------------------------------------------------------------------------------------
# format helpers


def realism_steps_on(rz):
    """[INT] realism steps that are ON in a bundle: manifest realism.steps minus realism.skipped.  The merged
    simulator lists only the steps that are on in realism.steps and the --realismSkip ids in realism.skipped (track
    TW, WriteManifest); subtracting realism.skipped as well keeps a writer-side step (1.2, 1.3, 4.3, 4.5, 4.7, 7.1,
    C3) off with a build that lists every step.  Not a dict (no realism key, legacy) -> empty set."""
    if not isinstance(rz, dict):
        return set()
    return {str(x) for x in (rz.get("steps") or [])} - {str(x) for x in (rz.get("skipped") or [])}


def jhash(s):
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return h


def java_order(keys):
    """Java HashMap iteration order (key order of the export)."""
    keys = list(keys)
    cap = 16
    while len(keys) > 0.75 * cap:
        cap *= 2

    def b(k):
        h = jhash(k)
        return (h ^ (h >> 16)) & (cap - 1)
    return sorted(keys, key=b)


def jmap(d):
    return {k: d[k] for k in java_order(d)}


def jmap2(first, second):
    """Two HashMap segments: import keys, then the calculation-phase keys appended."""
    out = {k: first[k] for k in java_order(first)}
    for k in java_order(second):
        out[k] = second[k]
    return out


def tstr(epoch):
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def insight_week(epoch):
    """Java SimpleDateFormat("yyyy_'w'ww", Locale.US): Sunday weeks, week 1 contains Jan 1,
    calendar year (not week-year) in front."""
    d = datetime.fromtimestamp(int(epoch), tz=timezone.utc).date()
    jan1 = date(d.year, 1, 1)
    start = jan1 - timedelta(days=(jan1.weekday() + 1) % 7)
    w = (d - start).days // 7 + 1
    nj = date(d.year + 1, 1, 1)
    nstart = nj - timedelta(days=(nj.weekday() + 1) % 7)
    if d >= nstart:
        w = 1
    return f"{d.year}_w{w:02d}"


def numstr(x):
    """MHz values in cm_link are JSON strings: "15000", "18100.5"."""
    if x is None:
        return None
    x = float(x)
    return str(int(x)) if x.is_integer() else repr(round(x, 4))


def fnum(v):
    if v is None:
        return None
    v = str(v).strip()
    if v == "" or v.lower() in ("nan", "none", "null"):
        return None
    f = float(v)
    return None if math.isnan(f) else f


def inum(v, sentinel=None):
    f = fnum(v)
    if f is None:
        return sentinel
    return int(round(f))


def boolstr(v):
    return str(v).strip().lower() in ("1", "true", "yes", "y")


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


# ----------------------------------------------------------------------------------------
# real conventions


class Conventions:
    def __init__(self, path):
        d = json.load(open(path, encoding="utf-8"))
        self.alarm = d["alarm_derived"]
        self.link = d["link_derived"]
        self.modes = self.link["config_modes"]

    @staticmethod
    def devtype(raw):
        """'IP-20C' / 'IP20C' / 'ip-20 c' -> 'IP20C'."""
        t = (raw or "").upper().replace("-", "").replace(" ", "")
        for suffix in ("1RU", "2RU"):
            if t.endswith(suffix) and t.startswith("IP20N"):
                t = "IP20N"
        return t

    def check(self, dt):
        if dt not in self.alarm["sys_object_id"] or dt not in self.link["device_display"]:
            raise SystemExit(f"device type {dt!r} has no real convention in device_conventions.json "
                             f"(known: {sorted(self.link['device_display'])})")

    def oid(self, dt):
        return self.alarm["sys_object_id"][dt]["mode"]

    def display(self, dt):
        x = self.link["device_display"][dt]
        return x["product_type"], dt, x["model_for_display"]

    def radio_ports(self, dt):
        """Real radio ports of this device type, ordered by (slot, port), one ifIndex each."""
        best = {}
        for p in self.link["radio_ports"].get(dt, []):
            k = p["if_description"]
            if k not in best or p["count"] > best[k]["count"]:
                best[k] = p
        return sorted(best.values(), key=lambda p: (p["slot"], p["port"]))

    def extra_port(self, dt, n_used):
        """Port beyond the real ones of this type (a node with more radios than the hardware has).
        IP-20 ifIndex rule observed in all real data: 268451840 + 64*slot + port."""
        real = self.radio_ports(dt)
        if dt == "IP10":
            k = len(real) + (n_used - len(real)) + 1
            return {"if_description": f"Radio-{k}", "if_index": str(k), "slot": k, "port": 1, "extended": True}
        last = max((p["slot"] for p in real), default=0)
        k = n_used - len(real)
        slot = last + 1 + k // 2
        port = 1 + k % 2
        return {"if_description": f"Radio-{slot}.{port}", "if_index": str(268451840 + 64 * slot + port),
                "slot": slot, "port": port, "extended": True}

    def group_if_index(self, desc_base, k):
        base = int(self.link["group_if_index"][desc_base]["if_index"])
        return str(base + (k - 1))

    def eth_ports(self, dt):
        m = self.alarm["if_index"].get(dt, {})
        ports = [(d, i) for d, i in m.items() if d.startswith("ETY-")]

        def key(p):
            a, b = p[0][4:].split(".")
            return int(a), int(b)
        return sorted(ports, key=key)

    def mode(self, name):
        c = self.modes.get(name, {})
        return max(c, key=c.get) if c else None


# ----------------------------------------------------------------------------------------
# bundle model


class Port:
    __slots__ = ("desc", "ifindex", "slot", "port", "extended")

    def __init__(self, p):
        self.desc, self.ifindex = p["if_description"], str(p["if_index"])
        self.slot, self.port = int(p["slot"]), int(p["port"])
        self.extended = bool(p.get("extended"))


class Node:
    def __init__(self, row, conv):
        self.row = row
        self.site = row["id"].strip()
        self.id = row["id"].strip()
        self.name = row["name"].strip()
        self.ip = row["ip"].strip()
        self.lat, self.lon = fnum(row.get("lat")), fnum(row.get("lon"))
        self.dt = conv.devtype(row.get("device_type"))
        conv.check(self.dt)
        self.oid = conv.oid(self.dt)
        self.lek = f"{self.ip}.{self.oid}"
        self.product, self.display, self.model = conv.display(self.dt)
        self.ports_free = [Port(p) for p in conv.radio_ports(self.dt)]
        self.n_ports_used = 0
        self.groups = collections.Counter()
        self.eth_free = list(conv.eth_ports(self.dt))
        self.extended_ports = 0

    def take_port(self, conv):
        if self.ports_free:
            p = self.ports_free.pop(0)
        else:
            p = Port(conv.extra_port(self.dt, self.n_ports_used))
            self.extended_ports += 1
        self.n_ports_used += 1
        return p

    def take_eth(self):
        return self.eth_free.pop(0) if self.eth_free else None


class End:
    """One end (A or Z) of a radio link."""

    def __init__(self, node):
        self.node = node
        self.carrier_ports = []      # Port per carrier, in carrier order
        self.group_desc = None       # cm_link form, e.g. "MCABC.1 / XPIC.1"
        self.group_alarm_desc = None  # cm_alarm form, e.g. "MC-ABC.1"
        self.group_ifindex = None
        self.xpic_k = None

    @property
    def if_index(self):
        return self.group_ifindex if self.group_ifindex else self.carrier_ports[0].ifindex

    @property
    def if_desc(self):
        return self.carrier_ports[0].desc


class Link:
    def __init__(self, row):
        self.id = row["link_id"].strip()
        self.a, self.b = row["a"].strip(), row["b"].strip()
        self.type = (row.get("type") or "radio").strip()
        self.distance_km = fnum(row.get("distance_km"))
        self.freq = fnum(row.get("freq_mhz"))
        self.bw = fnum(row.get("bandwidth_mhz"))
        self.n = inum(row.get("n_carriers"), 1) or 1
        self.xpic = boolstr(row.get("xpic"))
        self.rsl_plan = fnum(row.get("designed_rsl_dbm"))
        self.tx_plan = fnum(row.get("tx_power_dbm"))
        self.rx_thr = fnum(row.get("rx_threshold_dbm"))
        self.capacity = fnum(row.get("capacity_mbps"))
        self.protection = (row.get("protection") or "").strip()
        # realism v1 configuration columns (appended to links.csv by the simulator only without
        # --legacy=1); read always, used only when the manifest carries "realism" (Writer.configured)
        self.acm_mode = (row.get("acm_mode") or "").strip()
        self.atpc = (row.get("atpc") or "").strip()
        # Phase 1 (4.3): device type of each link end (used only with realism step "4.3")
        self.dev_a = (row.get("device_type_a") or "").strip()
        self.dev_z = (row.get("device_type_z") or "").strip()
        self.carriers = []
        self.kind = None             # "1+0" | "group"
        self.group_desc = None
        self.group_type = None
        self.nested_group_type = None
        self.ends = {}
        self.link_id = None

    @property
    def planned(self):
        return self.rsl_plan is not None and self.tx_plan is not None


# ----------------------------------------------------------------------------------------


class Writer:
    def __init__(self, args):
        self.args = args
        self.bundle = args.bundle
        self.conv = Conventions(args.conventions)
        cat = json.load(open(args.catalog, encoding="utf-8"))
        self.cat = cat["types"]
        self.style = args.style
        self.warn = collections.Counter()
        self.stats = collections.Counter()
        self.manifest = {}
        mp = os.path.join(self.bundle, "manifest.json")
        if os.path.exists(mp):
            self.manifest = json.load(open(mp, encoding="utf-8"))
        # realism: the simulator writes manifest["realism"] only without
        # --legacy=1.  Every Phase-0 writer change is gated by it: without the key nothing below changes
        # and the output is byte-identical to the writer before Phase 0.
        rz = self.manifest.get("realism")
        self.realism = (rz if isinstance(rz, dict) else {}) if rz not in (None, False) else None
        self.alias = {}
        self.cfg_cols = set()
        self.ems = None                  # Phase 1 item 1.2 (realism step "1.2" only)
        self.ems_info = None
        steps = realism_steps_on(self.realism)    # [INT] the steps that are on (realism.steps - realism.skipped)
        self.end_devices = self.realism is not None and "4.3" in steps     # Phase 1 item 4.3
        self.pm71 = self.realism is not None and "7.1" in steps            # Phase 1 item 7.1
        self.dev_alias = {}                                                  # Phase 1 item 4.5
        if self.realism is not None and "4.5" in steps:
            self.dev_alias = self.device_aliases()
        if self.realism is not None and "1.2" in steps:
            # 10.10 (track TM): a run on the Network E calibration keeps the Network A writer style but the NMS timing of Network E
            # (run_case.py sets MWU_EMS_STYLE=net_e for calib_pop net_e); unset = the style's own fit, as before
            ems_style = os.environ.get("MWU_EMS_STYLE") or self.style
            fit = json.load(open(EMS_DELAY_JSON, encoding="utf-8"))["styles"].get(ems_style) or {}
            if fit.get("usable") and fit.get("raise"):
                self.ems = EmsDelay(fit, self.manifest.get("seed"))
                self.ems_info = {"model": "per-NE upload process (1.2)", "source": "ems_delay.json",
                                 "raise_p50_p90_p99": [fit["raise"]["p50"], fit["raise"]["p90"], fit["raise"]["p99"]],
                                 "power_up": bool(fit.get("power_up"))}
            else:
                self.ems_info = {"model": f"constant --ems-delay-s (no usable {self.style} fit: "
                                          f"{fit.get('reason', 'no data')})"}
        self.clear_mask = None           # [TW] realism step 1.3
        self.split47 = None              # [TW] realism step 4.7
        self.dropped47 = collections.Counter()
        if self.realism is not None and "1.3" in steps:
            fit = json.load(open(CLEAR_MASK_JSON, encoding="utf-8"))
            if self.style in (fit.get("apply_styles") or []) and self.style in (fit.get("styles") or {}):
                self.clear_mask = ClearMask(fit, self.style, self.manifest.get("seed"))
        if self.realism is not None and "4.7" in steps and self.style in SPLIT_2X1P0_SHARE:
            self.split47 = SPLIT_2X1P0_SHARE[self.style]
        self.tdm_ports = self.realism is not None and "C3" in steps   # [TW] C3: TDM alarms on their E1 port
        self.tdm_slot, self.tdm_circ = {}, {}
        if self.realism is not None:
            self.alias = self.style_aliases()
            cc = self.realism.get("config_columns")
            self.cfg_cols = set(("acm_mode", "atpc") if cc is None else cc)
            for w in ATPC_WORDS[self.style]:
                if w not in self.conv.modes.get("ATPC_ENABLED", {}):
                    raise SystemExit(f"ATPC word {w!r} of style {self.style} is not a real ATPC_ENABLED value "
                                     f"(device_conventions.json config_modes)")

    def device_aliases(self):
        """Phase 1 item 4.5.  The same physical event has a different catalog name per device and operator
        (power-up 1769 / 32004 / Main Board reset, under-voltage 32000 / 1762, temperature 1756 / 713, IP10
        variants of RX / TX level out of range).  -> {(family member key, device type): written key}: the member
        the style's operator raises most on that device (device_alarm_names.json); if the
        operator never raises the family on that device, the member most raised on that device by any operator
        among the names the operator writes at all; else no entry (B1 per-style alias applies; the writer then
        warns "never raised by").  LOST CONTACT is NMS vocabulary and stays with B1.  Main Board / Chassis reset are power-up names only where they
        were measured to follow a power loss (power_up_name_decision_by_operator)."""
        tab = json.load(open(DEVICE_NAMES_JSON, encoding="utf-8"))
        dec = (tab.get("power_up_name_decision_by_operator") or {}).get(self.style, {})
        out = {}
        devices = set()
        for op in tab["count"].values():
            devices.update(op)
        for fam, members in tab["families"].items():
            if fam == "lost_contact":
                continue                 # NMS vocabulary of the operator, not of the device (B1 alias)
            ms = [m for m in members if m in self.cat and self.cat[m].get("writer_usable", True)]
            if fam == "power_up":
                ms = [m for m in ms if m not in ("main_board_reset", "chassis_reset") or dec.get(m)]
            for dv in sorted(devices):
                own = {m: tab["count"].get(self.style, {}).get(dv, {}).get(m, 0) for m in ms}
                # fallback: another operator's device vocabulary, but only names this operator writes at all
                # (its own ALARM_ID numbering, catalog count_by_operator)
                anyop = {m: sum(op.get(dv, {}).get(m, 0) for op in tab["count"].values())
                         if (self.cat[m].get("count_by_operator") or {}).get(self.style, 0) > 0 else 0 for m in ms}
                best = None
                if max(own.values(), default=0) > 0:
                    best = max(sorted(ms), key=lambda m: own[m])
                elif max(anyop.values(), default=0) > 0:
                    best = max(sorted(ms), key=lambda m: anyop[m])
                if best is None:
                    continue
                for m in members:
                    if m != best and m in self.cat:
                        out[(m, self.conv.devtype(dv))] = best
        return out

    def style_aliases(self):
        """Realism:  Catalog keys that share one DESCRIPTION are the same alarm under the
        ALARM_ID numbering of different operators (LOST CONTACT 40000 / no id, Unit Performed Power up 1769 /
        32004, Under voltage 32000 / 1762, Over voltage 32001 / 1761, NE UTC time ... 40002 / no id).  Every
        key of such a family is written as the family member that the style's operator raises most often in
        the real data (count_by_operator).  A family the operator never raises keeps the event's own key.
        -> {event key: written key}; only existing, writer-usable catalog keys (never invents a name)."""
        fam = collections.defaultdict(list)
        for k, e in self.cat.items():
            fam[e["DESCRIPTION"].strip()].append(k)
        alias = {}
        for ks in fam.values():
            if len(ks) < 2:
                continue
            n = {k: (self.cat[k].get("count_by_operator") or {}).get(self.style, 0) for k in ks}
            best = max(sorted(ks), key=lambda k: n[k])         # first of the sorted keys on a tie
            if n[best] <= 0 or not self.cat[best].get("writer_usable", True):
                continue
            alias.update({k: best for k in ks if k != best})
        return alias

    # ---------------------------------------------------------------- load
    def load(self):
        b = self.bundle
        self.nodes = {}
        for r in read_csv(os.path.join(b, "nodes.csv")):
            n = Node(r, self.conv)
            self.nodes[n.id] = n
        if not self.nodes:
            raise SystemExit("nodes.csv missing or empty")
        self.links = []
        for r in read_csv(os.path.join(b, "links.csv")):
            L = Link(r)
            for x in (L.a, L.b):
                if x not in self.nodes:
                    raise SystemExit(f"link {L.id}: unknown node {x}")
            self.links.append(L)
        self.link_by_id = {L.id: L for L in self.links}
        self.radio = collections.defaultdict(dict)   # link -> (carrier, side, t) -> row
        for r in read_csv(os.path.join(b, "pm_radio.csv")):
            lid = r["link_id"].strip()
            if lid not in self.link_by_id:
                raise SystemExit(f"pm_radio.csv: unknown link {lid}")
            self.radio[lid][(r["carrier"].strip(), r["side"].strip().upper(), int(float(r["t_end"])))] = r
        self.eth = collections.defaultdict(dict)
        for r in read_csv(os.path.join(b, "pm_eth.csv")):
            lid = r["link_id"].strip()
            if lid not in self.link_by_id:
                raise SystemExit(f"pm_eth.csv: unknown link {lid}")
            self.eth[lid][(r["side"].strip().upper(), int(float(r["t_end"])))] = r
        self.events = read_csv(os.path.join(b, "events.csv"))
        self.reach = collections.defaultdict(list)
        for r in read_csv(os.path.join(b, "reach.csv")):
            t1 = fnum(r.get("t_to"))
            self.reach[r["ne_id"].strip()].append((int(float(r["t_from"])), int(t1) if t1 is not None else None))
        for v in self.reach.values():
            v.sort()
        t = [k[2] for d in self.radio.values() for k in d] + [k[1] for d in self.eth.values() for k in d]
        t += [int(float(e["raised"])) for e in self.events]
        start = self.manifest.get("start_epoch")
        hours = self.manifest.get("sim_hours")
        self.t_end = int(start + hours * 3600) if start is not None and hours is not None else (max(t) if t else 0)
        self.build_nes()

    # ---------------------------------------------------------------- sites -> NEs
    @staticmethod
    def next_ip(ip, used):
        """Next free address after `ip` in its /24 (then the following /24s); deterministic."""
        a, b, c, d = (int(x) for x in ip.split("."))
        for cc in range(c, c + 256):
            ca, cb = (b + cc // 256) % 256, cc % 256
            start = d + 1 if cc == c else 1
            for dd in list(range(start, 255)) + (list(range(1, d)) if cc == c else []):
                cand = f"{a}.{ca}.{cb}.{dd}"
                if cand not in used:
                    used.add(cand)
                    return cand
        raise SystemExit(f"no free management address near {ip}")

    def build_nes(self):
        """Real Insight inventories have one NE (own IP and name) per radio-link end; a site with
        k radio links is k co-located NEs.  --ne-mode per-node keeps one NE per simulator node."""
        self.nes_of_site = collections.defaultdict(list)
        self.ne_of_end = {}
        radio = [L for L in self.links if L.type == "radio"]
        used = {n.ip for n in self.nodes.values()}
        if len(used) != len(self.nodes):
            raise SystemExit("nodes.csv: duplicate ip")
        for nid, site in self.nodes.items():
            ends = [(L, "A" if L.a == nid else "Z") for L in radio if nid in (L.a, L.b)]
            if self.args.ne_mode == "per-node" or not ends:
                site.link, site.side = "", ""
                if not ends and self.args.ne_mode != "per-node" and self.realism is not None:
                    # WIRED: a site with wired / leased links only gets the NE name pattern of every
                    # other site ("<site>-1"), so the translator keys it to its site; it is in no
                    # Insight file (cm_link is radio only), only in ne_map.csv and wired_links.csv
                    ne = Node(dict(site.row, id=f"{nid}#1", name=f"{site.name}-1"), self.conv)
                    ne.site, ne.link, ne.side = nid, "", ""
                    self.nes_of_site[nid].append(ne)
                    continue
                self.nes_of_site[nid].append(site)
                for L, _ in ends:
                    self.ne_of_end[(L.id, nid)] = site
                continue
            for k, (L, side) in enumerate(ends, start=1):
                ip = site.ip if k == 1 else self.next_ip(site.ip, used)
                row = dict(site.row, id=f"{nid}#{k}", ip=ip, name=f"{site.name}-{k}")
                dv = (L.dev_a if side == "A" else L.dev_z) if self.end_devices else ""
                if dv:                   # Phase 1 (4.3): the NE of this link end has its own device type
                    row["device_type"] = dv
                    self.stats["ne_device_from_link_end"] += 1
                ne = Node(row, self.conv)
                ne.site, ne.link, ne.side = nid, L.id, side
                self.nes_of_site[nid].append(ne)
                self.ne_of_end[(L.id, nid)] = ne
        self.stats["ne"] = sum(len(v) for v in self.nes_of_site.values())
        # sites with no radio link end (leased lines only) have no NE in cm_link
        self.no_radio_sites = set(self.nodes) - {x for L in radio for x in (L.a, L.b)}

    # ---------------------------------------------------------------- topology -> Insight ids
    def build_links(self):
        for L in self.links:
            if L.type != "radio":
                continue
            cs = sorted({k[0] for k in self.radio.get(L.id, {})}, key=lambda c: (len(c), c))
            if not cs:
                cs = [str(i + 1) for i in range(L.n)]
            if len(cs) != L.n:
                self.warn[f"link {L.id}: n_carriers={L.n} but pm_radio has {len(cs)} carriers; using pm carriers"] += 1
            L.carriers = cs
            n = len(cs)
            if L.protection == "1+1":
                L.kind, base, L.group_type = "group", "RPG", "RPG 1+1"
            elif n >= 2 and self.split_2x1p0(L, n):
                L.kind, base = "split", None      # [TW] 4.7: one ungrouped 1+0 link per carrier, same NE pair
            elif n >= 2:
                L.kind = "group"
                base = "MCABC"
                L.group_type = f"ABC {n}+0 / XPIC 2+0" if L.xpic else f"ABC {n}+0"
                L.nested_group_type = "XPIC" if L.xpic else None
            else:
                L.kind, base = "1+0", None
            for side, nid in (("A", L.a), ("Z", L.b)):
                node = self.ne_of_end[(L.id, nid)]
                e = End(node)
                for _ in cs:
                    e.carrier_ports.append(node.take_port(self.conv))
                if L.kind == "group":
                    node.groups[base] += 1
                    k = node.groups[base]
                    if L.xpic and base == "MCABC":
                        node.groups["XPIC"] += 1
                        e.xpic_k = node.groups["XPIC"]
                        e.group_desc = f"MCABC.{k} / XPIC.{e.xpic_k}"
                    else:
                        e.group_desc = f"{base}.{k}"
                    if k > 1:
                        self.warn[f"NE {node.id}: more than one {base} group (ifIndex of {base}.{k} extrapolated)"] += 1
                    e.group_ifindex = self.conv.group_if_index(f"{base}.1", k)
                    if base == "RPG":
                        ps = e.carrier_ports
                        e.group_alarm_desc = f"Radio-RPG.{k}({ps[0].desc[6:]}-{ps[-1].desc[6:]})"
                    else:
                        e.group_alarm_desc = f"MC-ABC.{k}"
                L.ends[side] = e
            A, Z = L.ends["A"], L.ends["Z"]
            grp = A.group_desc if L.kind == "group" else "1+0"
            L.link_id = f"{A.node.ip}_{A.if_index}__{Z.node.ip}_{Z.if_index}__{grp}__{SRC}"
            L.group_desc = grp
            if L.kind == "split":             # [TW] 4.7: carrier i's own 1+0 LINK_ID (carrier 0 = L.link_id)
                L.split_ids = [f"{self.carrier_id(L, i)}__1+0__{SRC}" for i in range(n)]
                self.stats["4.7 hops written as 2 x 1+0"] += 1
        # Ethernet ports for wired links (used only by eth-scope alarms)
        self.eth_port = {}
        for L in self.links:
            if L.type == "radio":
                continue
            for nid in (L.a, L.b):
                p = self.nes_of_site[nid][0].take_eth()
                if p:
                    self.eth_port[(L.id, nid)] = p
        for n in (ne for v in self.nes_of_site.values() for ne in v):
            if n.extended_ports:
                self.warn[f"NE {n.id} ({n.dt}): {n.extended_ports} radio port(s) beyond the real hardware"] += 1

    def carrier_id(self, L, i):
        A, Z = L.ends["A"], L.ends["Z"]
        return f"{A.node.ip}_{A.carrier_ports[i].ifindex}__{Z.node.ip}_{Z.carrier_ports[i].ifindex}"

    # ---------------------------------------------------------------- [TW] realism step 4.7
    def split_2x1p0(self, L, n):
        """Step 4.7.  A real Network B dual-radio hop is
        two ungrouped 1+0 links on one NE pair (distinct radio ports and frequencies), not an ABC 2+0 group, so it
        has no Multi Carrier ABC LOF.  The simulator keeps the merged 2-carrier link (same NE pair); the writer writes it as two 1+0 links when a deterministic draw per (topology, link)
        falls below the real share of the hop's device pair (SPLIT_2X1P0_SHARE).  Only 2 carriers, no XPIC, not
        1+1 (real Network B has no XPIC or 1+1 among its 2 x 1+0 hops)."""
        if self.split47 is None or n != 2 or L.xpic or L.protection == "1+1":
            return False
        dev = tuple(sorted((self.ne_of_end[(L.id, L.a)].dt, self.ne_of_end[(L.id, L.b)].dt)))
        share = self.split47.get(dev, self.split47[None])
        topo = self.manifest.get("topology") or ""
        topo = topo.get("name", "") if isinstance(topo, dict) else str(topo)
        h = hashlib.md5(f"4.7|{topo}|{L.id}".encode()).hexdigest()
        return int(h[:13], 16) / float(1 << 52) < share

    @staticmethod
    def abc_group_key(entry):
        """A key raised only on the ABC group interface in real data (MC-ABC.N): Multi Carrier ABC LOF, LVDS RX
        errors, ABC channel id mismatch, STM-1 channel removed from ABC group.  4.7 hops have no ABC group."""
        pats = entry.get("if_description_patterns") or {}
        return entry.get("scope") == "radio_group" and bool(pats) and all(p.startswith("MC-ABC") for p in pats)

    def split_link_records(self, L):
        """4.7: one 1+0 cm_link record per carrier (the carrier's radio port at each end of the NE pair)."""
        out = []
        for i in range(len(L.carriers)):
            d = {}
            for X in "AZ":
                e = L.ends[X]
                n, p = e.node, e.carrier_ports[i]
                d[f"{X}_NEI_IP_V4"] = n.ip
                d[f"{X}_NEI_IF_INDEX"] = p.ifindex
                d[f"{X}_NEI_NAME"] = n.name
                d[f"{X}_NEI_IF_DESCRIPTION"] = p.desc
                d[f"{X}_NEI_FUNCTIONAL_TYPE"] = "Radio"
                d[f"{X}_NEI_PRODUCT_TYPE"] = n.product
                d[f"{X}_NEI_DEVICE_TYPE_FOR_DISPLAY"] = n.display
                d[f"{X}_NEI_DEVICE_MODEL_FOR_DISPLAY"] = n.model
                d[f"{X}_INTERFACE_ALARM_KEY"] = [f"{n.lek}_{p.ifindex}"]
                d[f"{X}_LINK_END_KEYS"] = sorted([n.lek, f"{n.ip}_{p.ifindex}"])
                d[f"NON_NMS_INFO__{X}_GEOLOCATION"] = self.geo(n)
            d["LINK_ENDS_KEYS"] = sorted(d["A_LINK_END_KEYS"] + d["Z_LINK_END_KEYS"])
            d["LINK_SOURCE"] = SRC
            d["NMS_PRESENCE_DURING_IMPORT"] = "ACTIVE"
            d["NMS_PRESENCE_AT_LAST_IMPORT"] = "ACTIVE"
            d["NEEDS_LINK_STATUS_CALCULATION"] = False
            d["LINK_CONFIGURATION_STATUS_MISMATCH"] = "Normal"
            d["LINK_MAINTENANCES_COUNT"] = 0
            d["REAL_COORDINATES_A"] = L.ends["A"].node.lat is not None
            d["REAL_COORDINATES_Z"] = L.ends["Z"].node.lat is not None
            d["CALCULATED__NON_NMS_INFO__PATH_LENGTH"] = None
            d["NON_NMS_INFO__PLANNED_LINK_CONFIGURATION"] = "1+0"
            self.radio_cfg(L, i, d)
            out.append(jmap(d))
        return out

    def eth_share(self, e, L, X, t, i):
        """4.7: the hop's Ethernet counters (one pm_eth row per side) on carrier i's 1+0 link [INF]: throughput x the
        carrier's share of the hop's mean ACM bitrate in the bin at that side (equal shares when a carrier has no
        PM row); utilisation is relative to the carrier's own capacity, so it is unchanged; a carrier without
        bitrate carries nothing (0)."""
        R = self.radio.get(L.id, {})
        bts = []
        for c in L.carriers:
            r = R.get((c, X, t))
            vals = [v for v in ((fnum(r.get("bitrate_min_mbps")), fnum(r.get("bitrate_max_mbps"))) if r else ())
                    if v is not None]
            bts.append(max(0.0, sum(vals) / len(vals)) if vals else None)
        w = bts[i] / sum(bts) if None not in bts and sum(bts) > 0 else 1.0 / len(L.carriers)
        out = dict(e)
        for col in ("tput_peak_mbps", "tput_avg_mbps"):
            v = fnum(e.get(col))
            if v is not None:
                out[col] = v * w
        if w <= 0:
            for col in ("util_peak_pct", "util_avg_pct", "util_exceed_s"):
                if fnum(e.get(col)) is not None:
                    out[col] = 0
        return out

    def split_linkstatus_records(self, L):
        """4.7: per bin, one TOP_LEVEL_ONE_PLUS_ZERO_LINK record per carrier link (no group record)."""
        R, E = self.radio.get(L.id, {}), self.eth.get(L.id, {})
        times = sorted({k[2] for k in R} | {k[1] for k in E})
        for t in times:
            for i, c in enumerate(L.carriers):
                rec = {}
                for X in "AZ":
                    r = R.get((c, X, t))
                    if r:
                        rec.update(self.radio_keys(X, r, L.xpic, self.pm71))
                    e = E.get((X, t))
                    if e:
                        rec.update(self.eth_keys(X, self.eth_share(e, L, X, t, i)))
                if not rec:
                    continue
                calc = {}
                self.calc_radio(L, rec, calc)
                self.calc_eth(rec, calc)
                lid, gid = L.split_ids[i], "TOP_LEVEL_ONE_PLUS_ZERO_LINK"
                first = {"LINK_ID": lid, "GROUPED_PHYSICAL_LINK_ID": gid, "COMPLETE_LINK_ID": f"{lid}____{gid}",
                         "IS_TOP_LEVEL_LINK": True, "PM_TIMESTAMP_NE": tstr(t)}
                first.update(rec)
                yield t, jmap2(first, calc)

    # ---------------------------------------------------------------- cm_link
    def radio_cfg(self, L, i, out):
        """Per-carrier radio configuration keys (top level of 1+0, nested for groups)."""
        rows = [r for (c, s, t), r in self.radio.get(L.id, {}).items() if c == L.carriers[i]]
        prs = [inum(r.get(k)) for r in rows for k in ("acm_min_profile", "acm_max_profile")]
        prs = [p for p in prs if p is not None]
        adaptive = any(inum(r.get("acm_min_profile")) != inum(r.get("acm_max_profile")) for r in rows)
        mode = "Adaptive" if adaptive else "Fixed"
        pmin = str(min(prs)) if prs else "N/A"
        pmax = str(max(prs)) if prs else "N/A"
        prof = "N/A" if adaptive or not prs else str(prs[0])
        atpc = self.conv.mode("ATPC_ENABLED") or "Disabled"
        if self.realism is not None:
            mode, prof, atpc = self.configured(L, mode, prof, pmax, atpc)
        for X in "AZ":
            p = L.ends[X].carrier_ports[i]
            out[f"{X}_NEI_PARSED_SLOT"] = p.slot
            out[f"{X}_NEI_PARSED_PORT"] = p.port
            if L.freq is not None:
                out[f"{X}_TX_RADIO_FREQUENCY"] = numstr(L.freq)
                out[f"{X}_RX_RADIO_FREQUENCY"] = numstr(L.freq)
            if L.bw is not None:
                out[f"{X}_RADIO_BANDWIDTH"] = numstr(L.bw)
            out[f"{X}_MRMC_SCRIPT_OPERATION_MODE"] = mode
            out[f"{X}_MRMC_SCRIPT_PROFILE"] = prof
            out[f"{X}_MRMC_SCRIPT_MIN_PROFILE"] = pmin
            out[f"{X}_MRMC_SCRIPT_MAX_PROFILE"] = pmax
            out[f"{X}_ATPC_ENABLED"] = atpc
            out[f"CALCULATED__NON_NMS_INFO__{X}_FREE_SPACE_LOSS"] = None
            if L.planned:
                out[f"NON_NMS_INFO__{X}_PLANNED_RX_SIGNAL"] = float(L.rsl_plan)
                out[f"NON_NMS_INFO__{X}_PLANNED_TX_POWER"] = float(L.tx_plan)
                out[f"NON_NMS_INFO__{X}_PLANNED_TX_RX_POWER_DIFFERENCE"] = float(round(L.tx_plan - L.rsl_plan, 5))
                out[f"NON_NMS_INFO__{X}_PLANNED_TX_RX_POWER_DIFFERENCE_FROM_CALCULATED"] = False
        out["VALIDATED_ATPC_ENABLED"] = atpc
        out["VALIDATED_MRMC_SCRIPT_OPERATION_MODE"] = mode
        out["VALIDATED_MRMC_SCRIPT_PROFILE"] = prof
        out["VALIDATED_MRMC_SCRIPT_MIN_PROFILE"] = pmin
        out["VALIDATED_MRMC_SCRIPT_MAX_PROFILE"] = pmax
        out["NON_NMS_INFO__DATE_OF_LINK_INSTALLATION"] = ""
        out["NON_NMS_INFO__LINK_IDENTITY_NUMBER"] = ""
        out["NON_NMS_INFO__NOTES"] = ""
        out["NON_NMS_INFO__PLANNED_SCRIPT_OPERATIONAL_MODE"] = ""

    def configured(self, L, mode, prof, pmax, atpc):
        """realism: the configured MRMC mode and ATPC of
        the link from the links.csv columns acm_mode / atpc, instead of the mode inferred from the whole
        run's PM and the real majority ATPC value.  Real cm_link: a Fixed carrier shows its profile
        (MRMC_SCRIPT_PROFILE = MAX_PROFILE on every real Fixed carrier-end), Adaptive and Regular "N/A".
        A missing or unknown value keeps the old inference (warning)."""
        if "acm_mode" in self.cfg_cols:
            if L.acm_mode in self.conv.modes.get("MRMC_SCRIPT_OPERATION_MODE", {}):
                mode = L.acm_mode
                prof = pmax if mode == "Fixed" else "N/A"
            else:
                self.warn[f"link {L.id}: acm_mode {L.acm_mode!r} is not a real MRMC_SCRIPT_OPERATION_MODE; "
                          f"mode inferred from PM"] += 1
        if "atpc" in self.cfg_cols:
            v = L.atpc.lower()
            if v in ("0", "1", "false", "true"):
                atpc = ATPC_WORDS[self.style][v in ("1", "true")]
            else:
                self.warn[f"link {L.id}: atpc {L.atpc!r} is not 0/1; ATPC_ENABLED = real majority value"] += 1
        return mode, prof, atpc

    def geo(self, node):
        if node.lat is None or node.lon is None:
            return None
        return {"lon": node.lon, "lat": node.lat}

    def link_record(self, L):
        A, Z = L.ends["A"], L.ends["Z"]
        d = {}
        for X, e in (("A", A), ("Z", Z)):
            n = e.node
            d[f"{X}_NEI_IP_V4"] = n.ip
            d[f"{X}_NEI_IF_INDEX"] = e.if_index
            d[f"{X}_NEI_NAME"] = n.name
            d[f"{X}_NEI_IF_DESCRIPTION"] = e.if_desc
            d[f"{X}_NEI_FUNCTIONAL_TYPE"] = "Radio"
            d[f"{X}_NEI_PRODUCT_TYPE"] = n.product
            d[f"{X}_NEI_DEVICE_TYPE_FOR_DISPLAY"] = n.display
            d[f"{X}_NEI_DEVICE_MODEL_FOR_DISPLAY"] = n.model
            ifs = [p.ifindex for p in e.carrier_ports] + ([e.group_ifindex] if e.group_ifindex else [])
            d[f"{X}_INTERFACE_ALARM_KEY"] = sorted(f"{n.lek}_{i}" for i in ifs)
            d[f"{X}_LINK_END_KEYS"] = sorted([n.lek] + [f"{n.ip}_{i}" for i in ifs])
            d[f"NON_NMS_INFO__{X}_GEOLOCATION"] = self.geo(n)
        d["LINK_ENDS_KEYS"] = sorted(d["A_LINK_END_KEYS"] + d["Z_LINK_END_KEYS"])
        d["LINK_SOURCE"] = SRC
        d["NMS_PRESENCE_DURING_IMPORT"] = "ACTIVE"
        d["NMS_PRESENCE_AT_LAST_IMPORT"] = "ACTIVE"
        d["NEEDS_LINK_STATUS_CALCULATION"] = False
        d["LINK_CONFIGURATION_STATUS_MISMATCH"] = "Normal"
        d["LINK_MAINTENANCES_COUNT"] = 0
        d["REAL_COORDINATES_A"] = A.node.lat is not None
        d["REAL_COORDINATES_Z"] = Z.node.lat is not None
        d["CALCULATED__NON_NMS_INFO__PATH_LENGTH"] = None
        d["NON_NMS_INFO__PLANNED_LINK_CONFIGURATION"] = L.protection or ("1+0" if L.kind == "1+0" else "")
        if L.kind == "1+0":
            self.radio_cfg(L, 0, d)
            return jmap(d)
        for X, e in (("A", A), ("Z", Z)):
            d[f"{X}_NEI_GROUP_DESCRIPTION"] = e.group_desc
            d[f"{X}_NEI_GROUP_TYPE"] = L.group_type
        nested = []
        for i in range(len(L.carriers)):
            p = {}
            for X, e in (("A", A), ("Z", Z)):
                n, port = e.node, e.carrier_ports[i]
                p[f"{X}_NEI_IF_INDEX"] = port.ifindex
                p[f"{X}_NEI_IF_DESCRIPTION"] = port.desc
                p[f"{X}_NEI_FUNCTIONAL_TYPE"] = "Radio"
                p[f"{X}_INTERFACE_ALARM_KEY"] = f"{n.lek}_{port.ifindex}"
                p[f"{X}_LINK_END_KEYS"] = sorted([n.lek, f"{n.ip}_{port.ifindex}"])
                p[f"NON_NMS_INFO__{X}_GEOLOCATION"] = self.geo(n)
                if L.nested_group_type == "XPIC":
                    p[f"{X}_NEI_GROUP_TYPE"] = f"XPIC.{e.xpic_k}"
            p["LINK_ENDS_KEYS"] = sorted(p["A_LINK_END_KEYS"] + p["Z_LINK_END_KEYS"])
            p["NESTED_DOCUMENT_ID"] = self.carrier_id(L, i)
            p["NMS_PRESENCE_DURING_IMPORT"] = "ACTIVE"
            p["NMS_PRESENCE_AT_LAST_IMPORT"] = "ACTIVE"
            p["REAL_COORDINATES_A"] = d["REAL_COORDINATES_A"]
            p["REAL_COORDINATES_Z"] = d["REAL_COORDINATES_Z"]
            self.radio_cfg(L, i, p)
            nested.append(jmap(p))
        d["PHYSICAL_LINKS"] = nested
        return jmap(d)

    # ---------------------------------------------------------------- cm_linkstatus
    @staticmethod
    def radio_keys(X, r, xpic, pm71=False):
        g = r.get
        uas = inum(g("uas"), 0)
        k = {
            f"{X}__PM__ANALOG_IP20__RPL_MIN": inum(g("rsl_min"), -99),
            f"{X}__PM__ANALOG_IP20__RPL_MAX": inum(g("rsl_max"), -99),
            f"{X}__PM__ANALOG_IP20__TPL_MIN": inum(g("tsl_min"), -99),
            f"{X}__PM__ANALOG_IP20__TPL_MAX": inum(g("tsl_max"), -99),
            f"{X}__PM__MSE__MSE_MIN": round(fnum(g("mse_min")), 2) if fnum(g("mse_min")) is not None else 0.0,
            f"{X}__PM__MSE__MSE_MAX": round(fnum(g("mse_max")), 2) if fnum(g("mse_max")) is not None else 0.0,
            f"{X}__PM__RADIO__MIN_PR": inum(g("acm_min_profile"), 0),
            f"{X}__PM__RADIO__MAX_PR": inum(g("acm_max_profile"), 0),
            f"{X}__PM__RADIO__MIN_BT": round(fnum(g("bitrate_min_mbps")) or 0.0, 3),
            f"{X}__PM__RADIO__MAX_BT": round(fnum(g("bitrate_max_mbps")) or 0.0, 3),
            f"{X}__PM__RADIO__MSE_TH_EXC": inum(g("mse_exceed_s"), 0),
            f"{X}__PM__RADIO__RSL_T1": inum(g("rsl_exceed_s"), 0),
            f"{X}__PM__RADIO__TSL_T1": inum(g("tsl_exceed_s"), 0),
            f"{X}__PM__G826_IPX_RADIO_AGG__ES": inum(g("es"), 0),
            f"{X}__PM__G826_IPX_RADIO_AGG__SES": inum(g("ses"), 0),
            f"{X}__PM__G826_IPX_RADIO_AGG__UAS": uas,
            f"{X}__PM__G826_IPX_RADIO_AGG__BBE": inum(g("bbe"), 0),
        }
        xmin, xmax = fnum(g("xpi_min")), fnum(g("xpi_max"))
        if xpic and xmin is not None:
            k[f"{X}__PM__RADIO__MIN_XPIC"] = float(round(xmin, 2))
            k[f"{X}__PM__RADIO__MAX_XPIC"] = float(round(xmax if xmax is not None else xmin, 2))
            k[f"{X}__PM__RADIO__TH_XPIC"] = inum(g("xpi_exceed_s"), 0)
        else:
            # real non-XPIC carriers report XPI 0 with the below-threshold counter at 900 s
            k[f"{X}__PM__RADIO__MIN_XPIC"] = 0.0
            k[f"{X}__PM__RADIO__MAX_XPIC"] = 0.0
            k[f"{X}__PM__RADIO__TH_XPIC"] = BIN_S
        if pm71:
            # Phase 1 7.1: RSL_T2 (present on every real radio row of every operator) = pm_radio rsl2_exceed_s
            k[f"{X}__PM__RADIO__RSL_T2"] = inum(g("rsl2_exceed_s"), 0)
        k[f"{X}__AVAILABILITY_SEC"] = BIN_S - uas
        k[f"{X}__AVAILABILITY_PCT"] = (BIN_S - uas) / BIN_S
        # Phase 1 7.2: NE-persistent flag from the simulator's pm_radio "incomplete" column (absent = 0, as before)
        k[f"{X}_PM_COLLECTION_INCOMPLETE_INTEGRITY"] = inum(g("incomplete"), 0)
        return k

    @staticmethod
    def eth_keys(X, e):
        g = e.get
        k = {}
        # real AC/PC track AT/PT (within 3 Mbit/s in >98 % of real records), they are not the
        # air capacity; utilisation AU/PU is relative to the air capacity (= util_*_pct)
        for key, col, f in (("PC", "tput_peak_mbps", "f"), ("AC", "tput_avg_mbps", "f"),
                            ("PT", "tput_peak_mbps", "f"), ("AT", "tput_avg_mbps", "f"),
                            ("PU", "util_peak_pct", "i"), ("AU", "util_avg_pct", "i"),
                            ("OTU", "util_exceed_s", "i")):
            v = fnum(g(col))
            if v is None:
                continue
            k[f"{X}__PM__ETHERNET__{key}"] = float(round(v)) if f == "f" else int(round(v))
        k[f"{X}_PM_COLLECTION_INCOMPLETE_INTEGRITY"] = inum(g("incomplete"), 0)   # Phase 1 7.2
        return k

    def calc_radio(self, L, rec, calc):
        """LINK_STATUS_CALCULATION keys of a physical / 1+0 record (rules verified on real data,
        see the header)."""
        for X, Y in (("A", "Z"), ("Z", "A")):
            if f"{X}__PM__G826_IPX_RADIO_AGG__UAS" in rec:
                calc[f"LINK_STATUS_CALCULATION__{X}_UAS_TOTAL_PM_COUNT"] = 1
            tpl = rec.get(f"{X}__PM__ANALOG_IP20__TPL_MAX")
            rpl = rec.get(f"{Y}__PM__ANALOG_IP20__RPL_MAX")
            if L.planned and tpl is not None and rpl is not None:
                ad = float(tpl - rpl)
                calc[f"LINK_STATUS_CALCULATION__{X}_ACTUAL_TX_RX_POWER_DIFFERENCE"] = ad
                calc[f"LINK_STATUS_CALCULATION__{X}_POWER_TOTAL_PM_COUNT"] = 1
                if ad - (L.tx_plan - L.rsl_plan) > RSL_TOLERANCE_DB:
                    calc[f"LINK_STATUS_CALCULATION__{X}_POWER_SUSPECT_PM_COUNT"] = 1
            # MRMC_* needs planned min/max profile, THROUGHPUT_* planned throughput: not in the bundle.
            # Phase 1 7.1: the TOTAL (presence) keys are written where the real export has them: planned links, not
            # Network B style (no planning data in real Network B).  SUSPECT counters need the real rule: not written.
            if self.pm71 and L.planned and self.style != "net_b" and f"{X}__PM__G826_IPX_RADIO_AGG__UAS" in rec:
                calc[f"LINK_STATUS_CALCULATION__{X}_MRMC_TOTAL_PM_COUNT"] = 1
                if L.kind in ("1+0", "split"):      # [TW] 4.7: every carrier link of a split hop is a 1+0
                    calc[f"LINK_STATUS_CALCULATION__{X}_THROUGHPUT_TOTAL_PM_COUNT"] = 1

    def calc_eth(self, rec, calc):
        for X in "AZ":
            au = rec.get(f"{X}__PM__ETHERNET__AU")
            if au is None:
                continue
            calc[f"LINK_STATUS_CALCULATION__{X}_UTILIZATION_TOTAL_PM_COUNT"] = 1
            pu = rec.get(f"{X}__PM__ETHERNET__PU", 0)
            if au > UTIL_AVG_TOL_PCT or pu > UTIL_PEAK_TOL_PCT:
                calc[f"LINK_STATUS_CALCULATION__{X}_UTILIZATION_SUSPECT_PM_COUNT"] = 1

    def base(self, L, gid, t):
        return {"LINK_ID": L.link_id, "GROUPED_PHYSICAL_LINK_ID": gid,
                "COMPLETE_LINK_ID": f"{L.link_id}____{gid}", "IS_TOP_LEVEL_LINK": gid.startswith("TOP_LEVEL_"),
                "PM_TIMESTAMP_NE": tstr(t)}

    def linkstatus_records(self, L):
        R, E = self.radio.get(L.id, {}), self.eth.get(L.id, {})
        times = sorted({k[2] for k in R} | {k[1] for k in E})
        for t in times:
            if L.kind == "1+0":
                c = L.carriers[0]
                rec = {}
                for X in "AZ":
                    r = R.get((c, X, t))
                    if r:
                        rec.update(self.radio_keys(X, r, L.xpic, self.pm71))
                    e = E.get((X, t))
                    if e:
                        rec.update(self.eth_keys(X, e))
                if not rec:
                    continue
                calc = {}
                self.calc_radio(L, rec, calc)
                self.calc_eth(rec, calc)
                first = self.base(L, "TOP_LEVEL_ONE_PLUS_ZERO_LINK", t)
                first.update(rec)
                yield t, jmap2(first, calc)
                continue
            nested_calc = []
            uas_by_side = collections.defaultdict(list)
            for i, c in enumerate(L.carriers):
                rec = {}
                for X in "AZ":
                    r = R.get((c, X, t))
                    if r:
                        rec.update(self.radio_keys(X, r, L.xpic, self.pm71))
                        uas_by_side[X].append(rec[f"{X}__PM__G826_IPX_RADIO_AGG__UAS"])
                if not rec:
                    continue
                calc = {}
                self.calc_radio(L, rec, calc)
                nested_calc.append(calc)
                first = self.base(L, self.carrier_id(L, i), t)
                first.update(rec)
                yield t, jmap2(first, calc)
            top = {}
            for X in "AZ":
                e = E.get((X, t))
                if e:
                    top.update(self.eth_keys(X, e))
                if uas_by_side[X]:
                    m = min(uas_by_side[X])
                    top[f"{X}__NESTED_MIN_UAS"] = m
                    top[f"{X}__AVAILABILITY_PCT"] = (BIN_S - m) / BIN_S
            if not top:
                continue
            calc = {}
            for X in "AZ":
                if f"{X}__NESTED_MIN_UAS" in top:
                    calc[f"LINK_STATUS_CALCULATION__{X}_UAS_TOTAL_PM_COUNT"] = 1
                for f in ("POWER_TOTAL", "POWER_SUSPECT", "MRMC_TOTAL", "MRMC_SUSPECT"):
                    k = f"LINK_STATUS_CALCULATION__{X}_{f}_PM_COUNT"
                    if any(k in nc for nc in nested_calc):
                        calc[k] = 1
                if self.pm71 and any(f"LINK_STATUS_CALCULATION__{X}_MRMC_TOTAL_PM_COUNT" in nc for nc in nested_calc):
                    calc[f"LINK_STATUS_CALCULATION__{X}_THROUGHPUT_TOTAL_PM_COUNT"] = 1   # Phase 1 7.1 (group)
            self.calc_eth(top, calc)
            first = self.base(L, "TOP_LEVEL_GROUP_LINK", t)
            first.update(top)
            yield t, jmap2(first, calc)

    # ---------------------------------------------------------------- cm_alarm
    def unreachable_until(self, nid, t):
        for a, b in self.reach.get(nid, []):
            if a <= t and (b is None or t < b):
                return b if b is not None else None, True
        return t, False

    def ems_time(self, nid, t, node=None, key=None):
        """NE event time -> NMS receive time: +ems_delay_s, or the end of a management outage.
        Phase 1 item 1.2 (self.ems): the NE's next upload at or after t (per-NE upload process fitted to the
        style's real EMS - NE delays); an upload that falls into a management outage is replaced by the resync at
        the outage end (+ems_delay_s, the old rule); power-up keys use their own fitted delay."""
        until, blocked = self.unreachable_until(nid, t)
        if blocked:
            if until is None:
                return None            # never reached the NMS before the end of the run
            base = until + self.args.ems_delay_s
            if self.ems is not None and node is not None and key is not None \
                    and key.startswith("unit_power_up") and self.ems.pu:
                return max(base, t + self.ems.power_up(node.name, key, t))
            return base
        if self.ems is None or node is None:
            return t + self.args.ems_delay_s
        if key is not None and key.startswith("unit_power_up") and self.ems.pu:
            u = t + self.ems.power_up(node.name, key, t)
        else:
            u = self.ems.upload_after(node.name, t)
        until, blocked = self.unreachable_until(nid, u)
        if blocked:                    # the upload slot falls into a management outage: resync at its end
            return None if until is None else until + self.args.ems_delay_s
        return u

    def pick(self, entry, field):
        by = entry.get(field.lower() + "_by_operator") or {}
        return by.get(self.style) or entry.get(field.upper())

    def target_nes(self, ev, entry):
        """Simulator node (site) of an event -> the Insight NE(s) that raise it."""
        site = ev["ne_id"].strip()
        lid = (ev.get("link_id") or "").strip()
        L = self.link_by_id.get(lid) if lid else None
        if lid and L is None:
            raise SystemExit(f"events.csv: unknown link {lid}")
        if L is not None and site not in (L.a, L.b):
            raise SystemExit(f"events.csv: NE {site} is not an end of link {lid}")
        if L is not None and L.type == "radio":
            # also NE-scope events with a radio link_id (realism v1 background events carry one link end
            # of the site): only that end's NE raises it; resolve_interface
            # writes it NE-level (B3, unit test test_b3_*)
            return [self.ne_of_end[(L.id, site)]]
        nes = self.nes_of_site[site]
        if L is None and entry.get("scope") in ("radio", "radio_group") and len(nes) > 1:
            # fix B14: background radio-type alarms carry no link; they were
            # written NE-level on EVERY NE of the site (k duplicated symptoms per raise).  A radio
            # alarm belongs to one radio interface: pick one link end of the site,
            # deterministically from the event, and raise it there (resolve_interface uses
            # that NE's link).
            h = int(jhash(f"{site}|{ev.get('alarm_key')}|{ev.get('raised')}")) & 0x7FFFFFFF
            return [nes[h % len(nes)]]
        if L is not None or entry.get("scope") == "eth" or self.args.site_alarms == "first":
            return nes[:1]
        return list(nes)          # NE-level event of a site: every co-located NE raises it

    def resolve_interface(self, ev, entry, node):
        """-> (if_desc, native_desc, if_index or None, add_info)."""
        site = node.site
        scope = entry.get("scope")
        lid = (ev.get("link_id") or "").strip()
        L = self.link_by_id.get(lid) if lid else None
        if L is None and scope in ("radio", "radio_group") and getattr(node, "link", ""):
            L = self.link_by_id.get(node.link)       # fix B14: the NE's own radio link end
        if scope in ("radio", "radio_group") and L is not None and L.type == "radio":
            end = L.ends["A" if site == L.a else "Z"]
            cfg = L.group_type if L.kind == "group" else "1+0"
            if scope == "radio_group":
                if L.kind == "group":
                    return (end.group_alarm_desc, end.group_alarm_desc, end.group_ifindex,
                            f"ifIndex={end.group_ifindex},ifAdminStatus=1")
                self.warn[f"{ev['alarm_key']}: group-scope alarm on 1+0 link {lid}, raised on the radio port"] += 1
            c = (ev.get("carrier") or "").strip()
            i = L.carriers.index(c) if c in L.carriers else 0
            if c and c not in L.carriers:
                self.warn[f"events.csv: carrier {c} not in link {lid}; using first carrier"] += 1
            p = end.carrier_ports[i]
            desc = f"{p.desc}-XPIC.{end.xpic_k}" if end.xpic_k else p.desc
            return desc, p.desc, p.ifindex, f"ifIndex={p.ifindex},ifAdminStatus=1,linkConfiguration={cfg}"
        if scope == "eth":
            port = self.eth_port.get((lid, site)) if L is not None else None
            if port is None:
                ports = self.conv.eth_ports(node.dt)
                port = ports[0] if ports else None
            if port:
                return port[0], port[0], port[1], f"ifIndex={port[1]},ifAdminStatus=1"
        if self.tdm_ports and node.dt in TDM_E1_SLOTS and self.tdm_port_key(entry):
            return self.tdm_e1(ev, node, L)          # [TW] C3: the E1 port of the TDM circuit
        if scope in ("radio", "radio_group"):
            self.warn[f"{ev['alarm_key']}: interface alarm without a radio link, written NE-level"] += 1
        return node.name, node.name, None, None

    # ---------------------------------------------------------------- [TW] C3 writer support
    @staticmethod
    def tdm_port_key(entry):
        """A TDM alarm raised on an E1 port in real data (catalog if_description_patterns dominated by EN-N.N)."""
        pats = entry.get("if_description_patterns") or {}
        return entry.get("scope") == "other" and bool(pats) and max(pats, key=pats.get).startswith("EN-")

    def tdm_e1(self, ev, node, L):
        """C3: a TDM alarm on the E1 port of its circuit, as the real rows carry it: NEI_IF_DESCRIPTION = native = E1-<slot>.<port>, INTERFACE_KEY <lek>_<card ifIndex
        0x1000A000 + slot << 6 + 1>, ADDITIONAL_INFO ifIndex=<card>,ifIndexChannel=<0x1000C000 + slot << 6 + port>,
        ifAdminStatus=1 [DATA].  Slot: IP20N TDM card in slot 10 (97 %), 7, 6 [DATA], the first one
        the NE's radio ports leave free; IP20G E1-1.x [DATA].  Port k: as the simulator's C3 circuit inventory
        (truth.json tdm_circuits): the k-th radio link of the site, in links.csv order, whose both ends are
        IP20N / IP20G; the row's own link, else the NE's own radio link (background rows), else k = 1."""
        slot = self.tdm_slot.get(node.id)
        if slot is None:
            used = set()
            for X in self.links:
                for e in (X.ends.values() if X.type == "radio" and X.ends else ()):
                    if e.node is node:
                        used |= {p.slot for p in e.carrier_ports}
            prefs = TDM_E1_SLOTS[node.dt]
            slot = prefs[0] if node.dt == "IP20G" else next((s for s in prefs if s not in used), prefs[0])
            self.tdm_slot[node.id] = slot
        circ = self.tdm_circ.get(node.site)
        if circ is None:
            circ = [X.id for X in self.links if X.type == "radio" and X.ends and node.site in (X.a, X.b)
                    and all(e.node.dt in TDM_E1_SLOTS for e in X.ends.values())]
            self.tdm_circ[node.site] = circ
        lid = L.id if L is not None else getattr(node, "link", "")
        port = circ.index(lid) + 1 if lid in circ else 1
        card = 0x1000A000 + (slot << 6) + 1
        chan = 0x1000C000 + (slot << 6) + port
        desc = f"E1-{slot}.{port}"
        self.stats["C3 TDM rows on an E1 port"] += 1
        return desc, desc, str(card), f"ifIndex={card},ifIndexChannel={chan},ifAdminStatus=1"

    def alarm_rows(self):
        evs = list(self.events)
        has_lc = any(e["alarm_key"].strip().startswith("lost_contact") for e in evs)
        if not has_lc and self.reach and not self.args.no_lost_contact_from_reach:
            for nid, iv in self.reach.items():
                for a, b in iv:
                    closed = b is not None and b <= self.t_end
                    evs.append({"ne_id": nid, "link_id": "", "carrier": "", "alarm_key": "lost_contact",
                                "raised": str(a), "cleared": str(b) if closed else "",
                                "state": "CLEARED" if closed else "RAISED", "_synth": True})
                    self.stats["lost_contact_from_reach"] += 1
        rows = []
        for ev in evs:
            key = ev["alarm_key"].strip()
            if key in self.alias:       # realism v1, B1: the catalog key the style's operator writes
                self.stats[f"alias {key} -> {self.alias[key]}"] += 1
                key = self.alias[key]
            entry = self.cat.get(key)
            if entry is None:
                raise SystemExit(f"events.csv: alarm_key {key!r} is not in alarm_catalog.json")
            if not entry.get("writer_usable", True):
                raise SystemExit(f"alarm_key {key!r}: its real description carries a masked identity; not writable")
            nid = ev["ne_id"].strip()
            if nid not in self.nodes:
                raise SystemExit(f"events.csv: unknown NE {nid}")
            if self.realism is not None and nid in self.no_radio_sites:
                # a site without a radio link end has no NE in cm_link (radio links only); its row would
                # fail the alarm -> cm_link join (validate_insight.py) and the translator drops it (off-topology)
                self.stats["event_on_site_without_radio_link_not_written"] += 1
                continue
            for node in self.target_nes(ev, entry):
                k2 = self.dev_alias.get((key, node.dt), key)
                if k2 != key:            # Phase 1 (4.5): the name this device raises for the same event
                    self.stats[f"device alias {key} -> {k2} on {node.dt}"] += 1
                    self.alarm_row(ev, k2, self.cat[k2], nid, node, rows)
                    continue
                self.alarm_row(ev, key, entry, nid, node, rows)
        self.number_rows(rows)
        return self.alarm_records(rows)

    def alarm_row(self, ev, key, entry, nid, node, rows):
        if self.split47 is not None and self.abc_group_key(entry):
            L = self.link_by_id.get((ev.get("link_id") or "").strip() or getattr(node, "link", ""))
            if L is not None and L.kind == "split":   # [TW] 4.7: no ABC group on a 2 x 1+0 hop (counted, meta)
                self.dropped47[key] += 1
                self.stats[f"4.7 dropped {key} (2 x 1+0 hop has no ABC group)"] += 1
                return
        if node.dt not in entry.get("device_types", {}):
            self.warn[f"{key}: never raised by {node.dt} in the real data"] += 1
        state = (ev.get("state") or entry["STATE"]).strip().upper()
        t_r = int(float(ev["raised"]))
        t_c = fnum(ev.get("cleared"))
        t_c = int(t_c) if t_c is not None else None
        # a CLEARED row with cleared == raised (zero duration: realism v1 nuisance STATE
        # interface 4) stays CLEARED with CLEARED_TIME_NE = RAISED_TIME_NE and its own clear log id, like
        # nearly all real Network A CLEARED rows
        if state == "EVENT":
            t_c = t_r
        elif state == "CLEARED" and t_c is None:
            raise SystemExit(f"events.csv: CLEARED {key} on {nid} at {t_r} has no cleared time")
        elif state == "RAISED":
            t_c = None
        ems_raised_by_nms = entry.get("raised_ne_equals_ems_share", 0) >= 0.99 and \
            entry.get("raised_native_log_id_share", 1) < 0.01
        if ems_raised_by_nms:
            e_r, e_c = t_r, t_c
        else:
            e_r = self.ems_time(nid, t_r, node, key)
            e_c = self.ems_time(nid, t_c, node) if t_c is not None else None
            if self.ems is not None and e_c is not None and e_r is not None and e_c < e_r:
                e_c = e_r                     # 1.2: a clear never reaches the NMS before its raise
            if e_r is None:
                self.stats["alarm_never_reached_nms"] += 1
                return
            if state == "EVENT":
                e_c = e_r
            if t_c is not None and e_c is None:
                state, t_c = "RAISED", None     # clear not delivered before the end of the run
        ifd, native, ifx, addinfo = self.resolve_interface(ev, entry, node)
        rows.append({"ev": ev, "key": key, "entry": entry, "node": node, "state": state,
                     "t_r": t_r, "t_c": t_c, "e_r": e_r, "e_c": e_c, "ifd": ifd, "native": native,
                     "ifx": ifx, "addinfo": addinfo, "nms": ems_raised_by_nms})
        if self.clear_mask is not None and state == "CLEARED" and not ems_raised_by_nms:
            sh = self.clear_mask.shares(key, entry)     # [TW] 1.3: the exported clear of the style's operator
            if sh is not None and self.clear_mask.u("ne", node.name, key, t_r, t_c) < sh[0]:
                rows[-1]["xt_c"] = t_r                   # CLEARED_TIME_NE = RAISED_TIME_NE, DURATION 0
                xe = e_r if self.clear_mask.u("ems", node.name, key, t_r, t_c) < sh[1] else e_c
                if xe is not None and xe <= e_r and self.clear_mask.u("ems", node.name, key, t_r, t_c) >= sh[1]:
                    # no physical duration in the simulator: the EMS clear at the real delay of such rows
                    d = self.clear_mask.ems_delay(key, self.clear_mask.u("emsd", node.name, key, t_r))
                    if d is not None and e_r + int(round(d)) <= self.t_end:
                        xe = e_r + int(round(d))
                        self.stats["1.3 EMS clear delayed (zero-duration row)"] += 1
                rows[-1]["xe_c"] = xe
                self.stats["1.3 clear masked"] += 1
                self.stats["1.3 clear masked, EMS clear = EMS raise"] += int(rows[-1]["xe_c"] == e_r)
            else:
                self.stats["1.3 clear kept"] += 1

    def number_rows(self, rows):
        # NE alarm-log sequence numbers (per NE, chronological over raises and NE-sent clears)
        rows.sort(key=lambda r: (r["e_r"], r["t_r"], r["node"].id, r["key"]))
        log = collections.defaultdict(list)
        for i, r in enumerate(rows):
            e = r["entry"]
            if r["nms"] or e.get("raised_native_log_id_share", 0) < 0.5:
                continue
            log[r["node"].id].append((r["t_r"], 0, i, "r"))
            if r["state"] == "CLEARED" and (e.get("cleared_native_log_id_share_by_state") or {}).get("CLEARED", 0) >= 0.5:
                log[r["node"].id].append((r["t_c"], 1, i, "c"))
        for nid, items in log.items():
            items.sort()
            for seq, (_, _, i, kind) in enumerate(items, start=1):
                rows[i]["rlog" if kind == "r" else "clog"] = seq

    def alarm_records(self, rows):
        out = []
        for seq, r in enumerate(rows, start=1):
            e, n = r["entry"], r["node"]
            d = {"DB_ID": str(self.args.db_id_base + seq), "STATE": r["state"],
                 "SEVERITY": self.pick(e, "severity"),
                 "DESCRIPTION": e["DESCRIPTION"],
                 "PROBABLE_CAUSE_QUALIFIER": e["PROBABLE_CAUSE_QUALIFIER"],
                 "PROBABLE_CAUSE": self.pick(e, "probable_cause"),
                 "X733_EVENTY_TYPE": e["X733_EVENTY_TYPE"], "LAYER": e["LAYER"],
                 "ADDITIONAL_TEXT": self.pick(e, "additional_text") or "N/A",
                 "ADDITIONAL_INFO": r["addinfo"],
                 "RAISED_TIME_NE": tstr(r["t_r"]), "RAISED_TIME_EMS": tstr(r["e_r"]),
                 "NEI_IP": n.ip, "NE_NAME": n.name, "DEVICE_TYPE": n.dt, "LINK_END_KEY": n.lek,
                 "NEI_IF_DESCRIPTION": r["ifd"], "NEI_IF_NATIVE_DESCRIPTION": r["native"],
                 "DISPLAY_PATH": n.name if r["ifd"] == n.name else f"{n.name}/{r['ifd']}"}
            if e.get("ALARM_ID"):
                d["ALARM_ID"] = e["ALARM_ID"]
            if r["state"] in ("CLEARED", "EVENT"):
                t_c = r["t_c"] if r.get("xt_c") is None else r["xt_c"]      # [TW] 1.3 masked clear (else real)
                e_c = r["e_c"] if r.get("xe_c") is None else r["xe_c"]
                d["CLEARED_TIME_NE"] = tstr(t_c)
                d["CLEARED_TIME_EMS"] = tstr(e_c)
                d["DURATION"] = int((t_c - r["t_r"]) * 1000)
            if "rlog" in r:
                d["RAISED_NATIVE_LOG_ID"] = r["rlog"]
                if r["state"] == "CLEARED" and "clog" in r:
                    d["CLEARED_NATIVE_LOG_ID"] = r["clog"]
                ev_share = (e.get("cleared_native_log_id_share_by_state") or {}).get("EVENT", 0)
                if r["state"] == "EVENT" and (self.style == "net_d" or ev_share >= 0.5):
                    d["CLEARED_NATIVE_LOG_ID"] = r["rlog"]
            if r["ifx"] is not None and e.get("interface_key_share", 0) >= 0.5:
                d["INTERFACE_KEY"] = f"{n.lek}_{r['ifx']}"
            self.stats[f"alarm_state_{r['state']}"] += 1
            out.append((r["e_r"], n.id, jmap(d)))
        return out

    # ---------------------------------------------------------------- write
    def write(self):
        os.makedirs(self.args.out, exist_ok=True)
        for f in os.listdir(self.args.out):
            if f.startswith(("cm_link__", "cm_linkstatus_", "cm_alarm_")) and f.endswith(".jsonl"):
                os.remove(os.path.join(self.args.out, f))
        meta = os.path.join(self.args.out, WRITER_META)
        if os.path.exists(meta):          # a marker of an earlier realism run in the same folder
            os.remove(meta)
        if self.realism is not None and self.clear_mask is None and self.split47 is None:
            self.write_meta(meta)         # (with [TW] 1.3 / 4.7 the marker is written after the alarm rows)
        # sidecar (not an Insight file): Insight NE -> simulator node / link end
        with open(os.path.join(self.args.out, self.args.ne_map), "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator=chr(10))
            w.writerow(["ne_ip", "ne_name", "node_id", "node_name", "link_id", "end", "device_type"])
            for nid, nes in self.nes_of_site.items():
                for ne in nes:
                    w.writerow([ne.ip, ne.name, nid, self.nodes[nid].name, ne.link, ne.side, ne.dt])
        self.write_wired_links()
        radio = [L for L in self.links if L.type == "radio"]
        with open(os.path.join(self.args.out, f"cm_link__{SRC}.jsonl"), "w", encoding="utf-8", newline="\n") as fh:
            for L in radio:
                for rec in (self.split_link_records(L) if L.kind == "split" else [self.link_record(L)]):
                    fh.write(json.dumps(rec) + "\n")
                    self.stats["cm_link"] += 1
        files = {}

        def out(prefix, t, rec):
            w = insight_week(t)
            name = f"{prefix}_{w}__{SRC}.jsonl"
            if name not in files:
                files[name] = open(os.path.join(self.args.out, name), "w", encoding="utf-8", newline="\n")
            files[name].write(json.dumps(rec) + "\n")
        try:
            for L in radio:
                for t, rec in (self.split_linkstatus_records(L) if L.kind == "split" else self.linkstatus_records(L)):
                    out("cm_linkstatus", t, rec)
                    self.stats["cm_linkstatus"] += 1
            for e_r, nid, rec in sorted(self.alarm_rows(), key=lambda x: (x[1], x[0])):
                out("cm_alarm", e_r, rec)
                self.stats["cm_alarm"] += 1
        finally:
            for fh in files.values():
                fh.close()
        self.stats["files"] = len(files) + 1
        if self.realism is not None and (self.clear_mask is not None or self.split47 is not None):
            self.write_meta(meta)

    def write_wired_links(self):
        """Sidecar wired_links.csv (not an Insight file): the wired / leased links of the topology.

        cm_link lists radio links only, as the real NMS export does, so without this file the
        algorithm input has no wired link and no site whose links are all wired (WIRED fix).
        One row per non-radio link; each end is the site's first NE (the NE that carries the
        site's Ethernet ports, as for eth-scope alarms), named and addressed as in ne_map.csv.
        The translator adds these links (and their end NEs) when the file is present.  Written always,
        with the header only when the topology has no wired link."""
        cols = ["link_id", "type", "a_node", "z_node", "a_ne_ip", "z_ne_ip", "a_ne_name", "z_ne_name",
                "a_lat", "a_lon", "z_lat", "z_lon", "a_device_type", "z_device_type", "capacity_mbps",
                "distance_km"]
        with open(os.path.join(self.args.out, self.args.wired_links), "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator=chr(10))
            w.writerow(cols)
            for L in self.links:
                if L.type == "radio":
                    continue
                A, Z = self.nes_of_site[L.a][0], self.nes_of_site[L.b][0]
                w.writerow([L.id, L.type, L.a, L.b, A.ip, Z.ip, A.name, Z.name,
                            "" if A.lat is None else A.lat, "" if A.lon is None else A.lon,
                            "" if Z.lat is None else Z.lat, "" if Z.lon is None else Z.lon,
                            A.display, Z.display, "" if L.capacity is None else f"{L.capacity:.3f}",
                            "" if L.distance_km is None else L.distance_km])
                self.stats["wired_links"] += 1

    def write_meta(self, meta):
        # realism v1 marker (sidecar, not an Insight file; only for bundles with manifest["realism"]):
        # tells validate_insight.py that this output must carry the operator's own alarm vocabulary
        # (B5 FAILs there; legacy outputs keep their vocabulary and get WARN only)
        tw = {}                            # [TW] 1.3 / 4.7 records (only when those steps are on)
        if self.clear_mask is not None:
            tw["clear_mask"] = dict(self.clear_mask.info, rows_masked=self.stats["1.3 clear masked"],
                                    rows_kept=self.stats["1.3 clear kept"],
                                    rows_masked_ems_equal=self.stats["1.3 clear masked, EMS clear = EMS raise"])
        if self.split47 is not None:
            tw["split_2x1p0"] = {"rule": "2-carrier hops (no XPIC, not 1+1) written as two ungrouped 1+0 links on "
                                         "the same NE pair (realism step 4.7)",
                                 "share_by_devices": {("-".join(k) if k else "pooled"): round(v, 4)
                                                      for k, v in self.split47.items()},
                                 "links": sorted(L.id for L in self.links if L.kind == "split"),
                                 "dropped_abc_group_rows": dict(sorted(self.dropped47.items()))}
        with open(meta, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"writer": "unified_sim/writer/insight_writer.py", "style": self.style,
                                 "realism": self.realism, "alarm_key_aliases": self.alias,
                                 "config_columns": sorted(self.cfg_cols),
                                 **({"device_alarm_aliases": {f"{k}@{d}": v for (k, d), v in
                                                              sorted(self.dev_alias.items())}}
                                    if self.dev_alias else {}),
                                 **({"ems_delay": self.ems_info} if self.ems_info else {}), **tw,
                                 **({"sites_without_radio_link": {
                                     "sites": sorted(self.no_radio_sites, key=lambda x: (len(x), x)),
                                     "rule": "no NE in cm_link (radio links only): events not written"}}
                                    if self.no_radio_sites else {})},
                                indent=1, sort_keys=True) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", required=True, help="canonical bundle directory")
    ap.add_argument("--out", required=True, help="output directory for the Insight files")
    ap.add_argument("--catalog", default=os.path.join(HERE, "alarm_catalog.json"))
    ap.add_argument("--conventions", default=os.path.join(HERE, "device_conventions.json"))
    ap.add_argument("--style", choices=STYLES, default="net_a",
                    help="operator whose per-type ADDITIONAL_TEXT / PROBABLE_CAUSE / SEVERITY variant is copied")
    ap.add_argument("--ems-delay-s", type=int, default=1,
                    help="NE -> NMS delivery delay added to RAISED/CLEARED_TIME_EMS (s)")
    ap.add_argument("--db-id-base", type=int, default=100000000, help="first DB_ID - 1")
    ap.add_argument("--ne-mode", choices=("per-link-end", "per-node"), default="per-link-end",
                    help="per-link-end (real inventories): one NE per radio-link end; per-node: one NE per node")
    ap.add_argument("--site-alarms", choices=("all", "first"), default="all",
                    help="NE-level events of a node with several NEs: raised on all its NEs or on the first")
    ap.add_argument("--ne-map", default="ne_map.csv", help="sidecar file name for the NE -> node map")
    ap.add_argument("--wired-links", default="wired_links.csv",
                    help="sidecar file name for the wired / leased links (cm_link carries radio links only)")
    ap.add_argument("--no-lost-contact-from-reach", action="store_true",
                    help="do not synthesise LOST CONTACT rows from reach.csv")
    args = ap.parse_args()
    w = Writer(args)
    w.load()
    w.build_links()
    w.write()
    # the simulator's VPN inventory and path
    # history are copied beside the Insight files as non-Insight sidecars (like ne_map.csv).  The real
    # export has no service inventory; the translator reads these only when they are present.
    for src, dst in (("vpns.csv", "service_vpns.csv"), ("vpn_paths.csv", "service_vpn_paths.csv")):
        sp = os.path.join(args.bundle, src)
        if os.path.isfile(sp):
            shutil.copyfile(sp, os.path.join(args.out, dst))
            w.stats["sidecar_" + dst] += 1
    print(json.dumps({"out": args.out, "stats": dict(w.stats), "warnings": dict(w.warn)}, indent=1))


if __name__ == "__main__":
    main()
