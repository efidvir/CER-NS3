#!/usr/bin/env python3
"""Alarm codes of the first simulator for the unified simulator's scenarios.

    python orig_alarms.py --bundle <canonical_dir> [--out <bundle>/alarms_orig.csv]
        [--insight-out <insight_dir> [--ne-map <insight_dir>/ne_map.csv]] [--rules orig_alarm_rules.json]

Reads ONLY, from the canonical bundle: manifest.json (start_epoch, sim_seconds), nodes.csv
(id, father_id), links.csv (link_id, a, b) and orig_state/*.csv (written by
``mw-unified --emitOrigState=1``).  It never reads truth.json, the faults string, events.csv or
any Insight alarm text, so the original codes are derived from simulated state only.

Writes
  * ``alarms_orig.csv`` in the original simulator's alarms.csv format: header
    ``time,node,peer,code,ctx,`` (the trailing comma of the original Csv::line), rows
    ``YYYY-MM-DDTHH:MM:SSZ,node,peer,code,ctx`` with raise and clear rows, ``ctx`` key=value
    pairs separated by ``;`` (never a comma), starting ``device=<node>;`` and ending
    ``;src=orig_layer;rule=<context>``; sorted by time then node;
  * optionally (``--insight-out``) ``cm_alarm_<yyyy>_w<ww>__sim-orig.jsonl``, one Insight-schema
    row per raise, kept apart from the nm-db files by its source name and marked as
    simulator-origin (DESCRIPTION = raw original code, PROBABLE_CAUSE = "simulator-origin",
    PROBABLE_CAUSE_QUALIFIER = "sim_orig:<raise>|<clear>", ALARM_ID null, DB_ID from 900000001).
    Run it AFTER insight_writer.py: the writer deletes every cm_alarm_*.jsonl of its out dir.

Rules: ``orig_alarm_rules.json`` (one entry per original code, contexts with condition,
reporter, peer and clear code).
"""
from __future__ import annotations

import argparse
import bisect
import collections
import csv
import json
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from insight_writer import insight_week, tstr  # noqa: E402  (file-name week and time format only)

SRC = "sim-orig"
STATE_FILES = ("ne.csv", "link.csv", "cd_10s.csv", "ld_10s.csv", "flow_10s.csv")
HEADER = "time,node,peer,code,ctx,"
CTX_SUFFIX = "src=orig_layer"


# ----------------------------------------------------------------------------------------
# small helpers: piecewise-constant signals and half-open interval lists [(a, b)], a < b


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def num(x, default=None):
    x = (x or "").strip()
    if x == "":
        return default
    return float(x)


class Sig:
    """Value v[i] from t[i] (relative s) until t[i+1]; t[0] == 0."""

    __slots__ = ("t", "v")

    def __init__(self, t, v):
        self.t, self.v = t, v

    def at(self, x):
        i = bisect.bisect_right(self.t, x) - 1
        return self.v[max(i, 0)]


def make_sig(points, default):
    """[(t, value)] sorted by t -> Sig with repeated values folded (value `default` before the first)."""
    t, v = [0], [default]
    for x, val in points:
        if x <= 0:
            v[0] = val
            continue
        if val != v[-1]:
            t.append(x)
            v.append(val)
    return Sig(t, v)


def ivals(sig, pred, S):
    out = []
    for i, (t, v) in enumerate(zip(sig.t, sig.v)):
        end = sig.t[i + 1] if i + 1 < len(sig.t) else S
        if t >= end or not pred(v):
            continue
        if out and out[-1][1] == t:
            out[-1] = (out[-1][0], end)
        else:
            out.append((t, end))
    return out


def iand(x, y):
    out, i, j = [], 0, 0
    while i < len(x) and j < len(y):
        a, b = max(x[i][0], y[j][0]), min(x[i][1], y[j][1])
        if a < b:
            out.append((a, b))
        if x[i][1] < y[j][1]:
            i += 1
        else:
            j += 1
    return out


def ior(*xs):
    out = []
    for a, b in sorted(iv for x in xs for iv in x):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def inot(x, S):
    out, cur = [], 0
    for a, b in x:
        if cur < a:
            out.append((cur, a))
        cur = max(cur, b)
    if cur < S:
        out.append((cur, S))
    return out


def tick_episodes(true_ticks, tick, S):
    """Sorted ticks at which a condition holds -> [(first, first tick after)], open end = S."""
    out = []
    for T in true_ticks:
        if out and out[-1][1] == T:
            out[-1] = (out[-1][0], T + tick)
        else:
            out.append((T, T + tick))
    return [(a, min(b, S)) for a, b in out]


def sample(iv, tick, S):
    """1-s intervals -> episodes on the tick grid (true at tick T iff second T is inside)."""
    ticks = []
    for a, b in iv:
        T = max(tick, -(-a // tick) * tick)
        while T < b and T < S:
            ticks.append(T)
            T += tick
    return tick_episodes(ticks, tick, S)


# ----------------------------------------------------------------------------------------
# bundle


class Bundle:
    def __init__(self, d):
        self.dir = d
        man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
        self.start = int(man["start_epoch"])
        self.S = int(man.get("sim_seconds") or round(float(man["sim_hours"]) * 3600))
        od = os.path.join(d, "orig_state")
        missing = [f for f in STATE_FILES if not os.path.exists(os.path.join(od, f))]
        if missing:
            raise SystemExit(f"{od}: missing {missing}; run mw-unified with --emitOrigState=1")
        # topology
        self.nes, self.father = [], {}
        for r in read_csv(os.path.join(d, "nodes.csv")):
            n = int(r["id"])
            self.nes.append(n)
            f = (r.get("father_id") or "").strip()
            self.father[n] = int(f) if f else None
        self.links, self.link_of, self.links_of = {}, {}, collections.defaultdict(list)
        for r in read_csv(os.path.join(d, "links.csv")):
            lid, a, b = r["link_id"].strip(), int(r["a"]), int(r["b"])
            self.links[lid] = (a, b)
            self.link_of[(min(a, b), max(a, b))] = lid
            self.links_of[a].append(lid)
            self.links_of[b].append(lid)
        # 1-s state, change-only
        rel = self.rel
        ne_pts = collections.defaultdict(list)
        for r in read_csv(os.path.join(od, "ne.csv")):
            ne_pts[int(r["ne_id"])].append((rel(r["t"]), r))
        self.powered, self.gasp, self.loss, self.sync, self.temp, self.uv = {}, {}, {}, {}, {}, {}
        for n in self.nes:
            pts = sorted(ne_pts.get(n, []), key=lambda x: x[0])
            self.powered[n] = make_sig([(t, int(r["powered"])) for t, r in pts], 1)
            self.gasp[n] = make_sig([(t, int(r["gasp"])) for t, r in pts], 0)
            self.loss[n] = make_sig([(t, float(r["loss"])) for t, r in pts], 0.0)
            self.sync[n] = make_sig([(t, int(r["sync"])) for t, r in pts], 0)
            self.temp[n] = make_sig([(t, int(r["temp"])) for t, r in pts], 0)
            self.uv[n] = make_sig([(t, int(r["uv"])) for t, r in pts], 0)
        lk_pts = collections.defaultdict(list)
        for r in read_csv(os.path.join(od, "link.csv")):
            lk_pts[r["link_id"].strip()].append((rel(r["t"]), r))
        self.route_up, self.hole = {}, {}
        for lid in self.links:
            pts = sorted(lk_pts.get(lid, []), key=lambda x: x[0])
            self.route_up[lid] = make_sig([(t, int(r["route_up"])) for t, r in pts], 1)
            self.hole[lid] = make_sig([(t, int(r["blackhole"])) for t, r in pts], 0)
        # 10-s windows, sparse; keyed by the window end (relative s)
        self.cd = collections.defaultdict(dict)       # (link, carrier, rx_side) -> {T: row}
        for r in read_csv(os.path.join(od, "cd_10s.csv")):
            self.cd[(r["link_id"].strip(), r["carrier"].strip(), r["rx_side"].strip())][rel(r["t_end"])] = r
        self.ld = collections.defaultdict(dict)       # (link, "ab"|"ba") -> {T: row}
        for r in read_csv(os.path.join(od, "ld_10s.csv")):
            self.ld[(r["link_id"].strip(), r["dir"].strip())][rel(r["t_end"])] = r
        self.flow = collections.defaultdict(dict)     # (site, "down"|"up") -> {T: row}
        for r in read_csv(os.path.join(od, "flow_10s.csv")):
            self.flow[(int(r["site_id"]), r["dir"].strip())][rel(r["t_end"])] = r
        self.sites = collections.defaultdict(list)
        for site, dr in sorted(self.flow):
            self.sites[site].append(dr)

    def rel(self, epoch):
        return int(float(epoch)) - self.start

    def ld_ends(self, ld):
        """'<link>:ab|ba' -> (tx NE, rx NE)."""
        lid, d = ld.rsplit(":", 1)
        a, b = self.links[lid]
        return (a, b) if d == "ab" else (b, a)

    def far(self, lid, n):
        a, b = self.links[lid]
        return b if n == a else a


# ----------------------------------------------------------------------------------------
# conditions -> episodes.  An episode: subject key -> [(a, b, info)] in relative seconds, b = S
# when still true at the end.


class Conditions:
    def __init__(self, B, params):
        self.B, self.P, S = B, params, B.S
        self.S = S
        self.ticks10 = list(range(10, S, 10))
        self.pw = {n: ivals(B.powered[n], lambda v: v == 1, S) for n in B.nes}
        self.cache = {}

    def get(self, name):
        if name not in self.cache:
            self.cache[name] = getattr(self, "c_" + name)()
        return self.cache[name]

    # ---- 1-s NE state
    def c_PWR_LOSS(self):
        """Non-silent power loss: powered 1 -> 0 with gasp = 1; ends at the power-up."""
        B, out = self.B, {}
        for n in B.nes:
            eps = [(a, b, {"cond": "PWR_LOSS"}) for a, b in inot(self.pw[n], self.S) if B.gasp[n].at(a) == 1]
            if eps:
                out[n] = eps
        return out

    def _ne_state(self, cond, sig, pred):
        out = {}
        for n in self.B.nes:
            iv = iand(ivals(sig[n], pred, self.S), self.pw[n])
            if iv:
                out[n] = [(a, b, {"cond": cond}) for a, b in iv]
        return out

    def c_UV(self):
        return self._ne_state("UV", self.B.uv, lambda v: v == 1)

    def c_TEMP(self):
        return self._ne_state("TEMP", self.B.temp, lambda v: v == 1)

    def c_PARTIAL_DROP(self):
        return self._ne_state("PARTIAL_DROP", self.B.loss, lambda v: 0 < v < 1)

    def c_FULL_DROP(self):
        return self._ne_state("FULL_DROP", self.B.loss, lambda v: v >= 1)

    def _root_raw(self):
        """sync = 1 at n while its DCN father (nodes.csv) has sync = 0 over a tree link in routing
        (or n has no father): a local reference loss, not a cascade."""
        if "_root" in self.cache:
            return self.cache["_root"]
        B, S, out = self.B, self.S, {}
        for n in B.nes:
            iv = ivals(B.sync[n], lambda v: v == 1, S)
            f = B.father.get(n)
            if iv and f is not None:
                ok = ivals(B.sync[f], lambda v: v == 0, S)
                lid = B.link_of.get((min(n, f), max(n, f)))
                if lid is not None:
                    ok = iand(ok, ivals(B.route_up[lid], lambda v: v == 1, S))
                iv = iand(iv, ok)
            out[n] = iv
        self.cache["_root"] = out
        return out

    def c_GPS_ROOT(self):
        out = {}
        for n, iv in self._root_raw().items():
            iv = iand(iv, self.pw[n])
            if iv:
                out[n] = [(a, b, {"cond": "GPS_ROOT"}) for a, b in iv]
        return out

    def c_TIMING(self):
        """(a) sync = 1 without the root condition (cascade), or (b) a DCN-tree descendant of a root."""
        B, S, root, out = self.B, self.S, self._root_raw(), {}
        for n in B.nes:
            own = iand(ivals(B.sync[n], lambda v: v == 1, S), inot(root[n], S))
            anc, f, seen = [], B.father.get(n), {n}
            while f is not None and f not in seen:
                anc.append(root.get(f, []))
                seen.add(f)
                f = B.father.get(f)
            iv = iand(ior(own, *anc), self.pw[n])
            if iv:
                out[n] = [(a, b, {"cond": "TIMING"}) for a, b in iv]
        return out

    def c_FULL_DROP_NB(self):
        """NE m powered, a link neighbour n with FULL_DROP while the shared link is in routing."""
        B, S, fd, out = self.B, self.S, self.get("FULL_DROP"), {}
        for m in B.nes:
            parts = []
            for lid in B.links_of[m]:
                n = B.far(lid, m)
                if n in fd:
                    parts.append(iand([(a, b) for a, b, _ in fd[n]], ivals(B.route_up[lid], lambda v: v == 1, S)))
            iv = iand(ior(*parts), self.pw[m]) if parts else []
            if iv:
                out[m] = [(a, b, {"cond": "FULL_DROP_NB"}) for a, b in iv]
        return out

    def c_SILENT_DARK_NB(self):
        """NE m powered, neighbour n (on link m-n) unpowered with gasp = 0 (silent outage)."""
        B, S, out = self.B, self.S, {}
        for lid, (a, b) in B.links.items():
            for m, n in ((a, b), (b, a)):
                dark = iand(inot(self.pw[n], S), ivals(B.gasp[n], lambda v: v == 0, S))
                iv = iand(dark, self.pw[m])
                if iv:
                    out[(m, n)] = [(x, y, {"cond": "SILENT_DARK_NB", "link": lid}) for x, y in iv]
        return out

    # ---- 1-s link state
    def c_ROUTE_DOWN(self):
        """The link leaves routing (route_up 1 -> 0); ends when it re-enters (10 s clean hold)."""
        B, S, out = self.B, self.S, {}
        scope = self.P.get("ospf_neighbor_down_scope", "all_links")
        for lid, (a, b) in B.links.items():
            eps = []
            for x, y in ivals(B.route_up[lid], lambda v: v == 0, S):
                if scope == "node_failures" and B.powered[a].at(x) and B.powered[b].at(x):
                    continue
                eps.append((x, y, {"cond": "ROUTE_DOWN", "link": lid}))
            if eps:
                out[lid] = eps
        return out

    def c_BLACKHOLE(self):
        B, out = self.B, {}
        for lid in B.links:
            iv = ivals(B.hole[lid], lambda v: v == 1, self.S)
            if iv:
                out[lid] = iv
        return out

    # ---- 10-s windows
    def c_FADE_LOF(self):
        """Carrier-direction in LOF caused by attenuation in the window; ends at the first window
        without a fade-LOF second."""
        B, out = self.B, {}
        for key, rows in B.cd.items():
            ticks = [T for T in self.ticks10 if T in rows and int(rows[T]["lof_fade_s"]) > 0]
            if ticks:
                out[key] = [(a, b, {"cond": "FADE_LOF", "link": key[0], "carrier": key[1]})
                            for a, b in tick_episodes(ticks, 10, self.S)]
        return out

    def _cong(self):
        """CONG per link-direction: segments (a, b, class)."""
        if "_cong" in self.cache:
            return self.cache["_cong"]
        P, out = self.P, {}
        k_full, k_end = int(P["cong_full_min_s"]), int(P["cong_end_empty_windows"])
        k_shaped, k_rf = float(P["cong_shaped_cap_over_air"]), float(P["cong_rf_air_over_planned"])

        def cls(r):
            cap, air, plan = num(r["cap_min_mbps"], 0), num(r["air_min_mbps"], 0), num(r["planned_mbps"], 0)
            if cap < k_shaped * air:
                return "SHAPED"
            if air < k_rf * plan:
                return "RF"
            return "LOAD"
        for (lid, d), rows in self.B.ld.items():
            segs, on, empty, c, start = [], False, 0, None, None
            for T in self.ticks10:
                r = rows.get(T)
                full = int(r["full_s"]) if r else 0
                if not on:
                    if full >= k_full:
                        on, empty, c, start = True, 0, cls(r), T
                    continue
                empty = empty + 1 if full == 0 else 0
                if full >= k_full and cls(r) != c:
                    segs.append((start, T, c))
                    c, start = cls(r), T
                if empty >= k_end:
                    segs.append((start, T, c))
                    on = False
            if on:
                segs.append((start, self.S, c))
            if segs:
                out[f"{lid}:{d}"] = segs
        self.cache["_cong"] = out
        return out

    def c_CONG(self):
        out = {}
        for ld, segs in self._cong().items():
            for a, b, c in segs:
                out.setdefault((ld, c), []).append((a, b, {"cond": "CONG", "ld": ld, "class": c}))
        return out

    def _err(self):
        """ERR_FORCED and ERR_ASYM per carrier-direction, on 60-s windows: lists of on-ticks."""
        if "_err" in self.cache:
            return self.cache["_err"]
        P = self.P
        w, k_runs, k_win = int(P["err_window_s"]), int(P["err_runs_min"]), int(P["err_windows"])
        k_end, k_low = int(P["err_end_windows"]), int(P["err_end_runs_max"])
        ticks = list(range(w, self.S, w))
        stats = {}
        for key, rows in self.B.cd.items():
            runs, nominal = [], []
            for T in ticks:
                rs = [rows[x] for x in range(T - w + 10, T + 1, 10) if x in rows]
                runs.append(sum(int(r["es_runs"]) for r in rs))
                nom = True
                for r in rs:
                    rsl, t1 = num(r["rsl_min_dbm"]), num(r["rsl_t1_dbm"])
                    mse, thr = num(r["mse_max_db"]), num(r["mse_thr_db"])
                    if (rsl is not None and rsl < t1) or (mse is not None and mse > thr):
                        nom = False
                nominal.append(nom)
            stats[key] = (runs, nominal)
        forced = {}
        for key, (runs, _) in stats.items():
            on, cons, low, st = False, 0, 0, []
            for r in runs:
                if not on:
                    cons = cons + 1 if r >= k_runs else 0
                    if cons >= k_win:
                        on, low = True, 0
                else:
                    low = low + 1 if r <= k_low else 0
                    if low >= k_end:
                        on, cons = False, 0
                st.append(on)
            forced[key] = st
        asym = {}
        for key, (runs, nominal) in stats.items():
            lid, car, side = key
            rev = [k for k in forced if k[0] == lid and k[2] != side]
            on, cons, st = False, 0, []
            for j, r in enumerate(runs):
                cons = cons + 1 if (r >= k_runs and nominal[j]) else 0
                rv = any(forced[k][j] for k in rev)
                if not on:
                    on = forced[key][j] and cons >= k_win and not rv
                elif not forced[key][j] or rv:
                    on = False
                st.append(on)
            asym[key] = st
        res = (ticks, forced, asym)
        self.cache["_err"] = res
        return res

    def c_ERR_FORCED(self):
        ticks, forced, _ = self._err()
        out = {}
        for key, st in forced.items():
            on = [T for T, s in zip(ticks, st) if s]
            if on:
                out[key] = [(a, b, {"cond": "ERR_FORCED", "link": key[0], "carrier": key[1]})
                            for a, b in tick_episodes(on, int(self.P["err_window_s"]), self.S)]
        return out

    def c_ERR_ASYM(self):
        """Per link-direction: a carrier of that direction in ERR_ASYM."""
        ticks, _, asym = self._err()
        per_ld = collections.defaultdict(set)
        for (lid, car, side), st in asym.items():
            ld = f"{lid}:{'ba' if side == 'A' else 'ab'}"   # received at A = direction b -> a
            per_ld[ld].update(T for T, s in zip(ticks, st) if s)
        out = {}
        for ld, on in per_ld.items():
            if on:
                out[ld] = [(a, b, {"cond": "ERR_ASYM", "ld": ld})
                           for a, b in tick_episodes(sorted(on), int(self.P["err_window_s"]), self.S)]
        return out

    def c_SILENCE(self):
        """Site powered with demand whose service flows delivered nothing for >= silence_s,
        checked at the 10-s ticks; ends at the first tick whose window delivered."""
        B, S, k = self.B, self.S, int(self.P["silence_s"])
        out = {}
        for site, dirs in B.sites.items():
            ups = [a for a, _ in self.pw[site] if a > 0]
            last_ok, send_start, on_ticks = None, 0, []
            for T in self.ticks10:
                while ups and ups[0] <= T - 1:
                    send_start = ups.pop(0)
                rows = [B.flow[(site, d)].get(T) for d in dirs]
                ok = any(r is None or num(r["last_ok_tick"]) == B.start + T for r in rows)
                if ok:
                    last_ok = T
                    continue
                intended = sum(num(r["intended_avg_mbps"], 0) for r in rows)
                since = max(last_ok if last_ok is not None else 0, send_start)
                if B.powered[site].at(T - 1) == 1 and intended > 0 and T - since >= k:
                    on_ticks.append(T)
            if on_ticks:
                out[site] = [(a, b, {"cond": "SILENCE"}) for a, b in tick_episodes(on_ticks, 10, S)]
        return out

    def c_CROSSING(self):
        """Per (element kind, class): sites whose routed flow (down or up) crosses an element in that
        state, from the flow_10s lists (elements crossed for >= 5 s of the window)."""
        B, S = self.B, self.S
        cong = collections.defaultdict(set)     # (class, T) -> lds in CONG
        for ld, segs in self._cong().items():
            for a, b, c in segs:
                for T in range(a, b, 10):
                    cong[(c, T)].add(ld)
        asym = collections.defaultdict(set)     # T -> lds in ERR_ASYM (state of the last 60-s tick <= T)
        for ld, eps in self.get("ERR_ASYM").items():
            for a, b, _ in eps:
                for T in range(a, b, 10):
                    asym[T].add(ld)
        out = {}
        for site, dirs in B.sites.items():
            path = {d: [] for d in dirs}
            hits = collections.defaultdict(list)   # kind -> [(T, via)]
            for T in self.ticks10:
                rows = {}
                for d in dirs:
                    r = B.flow[(site, d)].get(T)
                    if r is not None:
                        path[d] = [x for x in r["path_lds"].split(";") if x]
                        rows[d] = r
                lossy = [x for r in rows.values() for x in r["lossy_nodes"].split(";") if x and int(x) != site]
                if lossy:
                    hits[("PARTIAL_DROP", None)].append((T, lossy[0]))
                holes = [x for r in rows.values() for x in r["blackhole_links"].split(";") if x]
                if holes:
                    hits[("BLACKHOLE", None)].append((T, holes[0]))
                lds = [x for d in dirs for x in path[d]]
                for c in ("SHAPED", "RF", "LOAD"):
                    via = [x for x in lds if x in cong.get((c, T), ())]
                    if via:
                        hits[("CONG", c)].append((T, via[0]))
                via = [x for x in lds if x in asym.get(T, ())]
                if via:
                    hits[("ERR_ASYM", None)].append((T, via[0]))
            for kind, lst in hits.items():
                first = {}
                for T, v in lst:
                    first.setdefault(T, v)
                eps = tick_episodes([T for T, _ in lst], 10, S)
                out.setdefault(kind, {})[site] = [(a, b, {"cond": "CROSSING", "of": kind[0], "via": first[a]})
                                                  for a, b in eps]
        return out


# ----------------------------------------------------------------------------------------
# contexts -> alarm episodes per (code, node, peer)


class Episode:
    __slots__ = ("a", "b", "tick", "edge", "ungated", "order", "ctx", "info")

    def __init__(self, a, b, tick, edge, ungated, order, ctx, info):
        self.a, self.b, self.tick, self.edge, self.ungated = a, b, tick, edge, ungated
        self.order, self.ctx, self.info = order, ctx, info


ROLES = {("ne", "none"), ("neighbour", "none"), ("neighbour", "dark"), ("ends", "far"), ("end_a", "end_b"),
         ("rx", "far"), ("tx", "rx"), ("rx", "tx"), ("tx_rx", "far"), ("site", "none")}


def context_episodes(C, ctx):
    """One rule context -> {(node, peer): [(a, b, info)]}."""
    B, cond, rep, peer = C.B, ctx["condition"], ctx["reporter"], ctx["peer"]
    if (rep, peer) not in ROLES:
        raise SystemExit(f"rules: reporter/peer {rep}/{peer} not supported ({ctx['rule']}, {cond})")
    out = collections.defaultdict(list)

    def add(key, eps):
        out[key].extend(eps)
    if cond in ("PWR_LOSS", "UV", "TEMP", "GPS_ROOT", "TIMING", "PARTIAL_DROP", "FULL_DROP", "FULL_DROP_NB"):
        for n, eps in C.get(cond).items():
            add((n, 0), eps)
    elif cond == "SILENT_DARK_NB":
        for (m, n), eps in C.get(cond).items():
            add((m, n), eps)
    elif cond == "ROUTE_DOWN":
        for lid, eps in C.get(cond).items():
            a, b = B.links[lid]
            add((a, b), eps)
            add((b, a), eps)
    elif cond == "BLACKHOLE":
        for lid, iv in C.get(cond).items():
            a, b = B.links[lid]
            info = {"cond": "BLACKHOLE", "link": lid}
            if rep == "end_a":
                add((a, b), [(x, y, info) for x, y in sample(iv, int(ctx["tick_s"]), C.S)])
            else:
                add((a, b), [(x, y, info) for x, y in iv])
                add((b, a), [(x, y, info) for x, y in iv])
    elif cond in ("FADE_LOF", "ERR_FORCED"):
        for (lid, car, side), eps in C.get(cond).items():
            a, b = B.links[lid]
            rx, tx = (a, b) if side == "A" else (b, a)
            add((rx, tx), eps)
    elif cond == "ERR_ASYM":
        for ld, eps in C.get(cond).items():
            tx, rx = B.ld_ends(ld)
            add((rx, tx) if rep == "rx" else (tx, rx), eps)
    elif cond == "CONG":
        for (ld, c), eps in C.get(cond).items():
            if c != ctx["class"]:
                continue
            tx, rx = B.ld_ends(ld)
            if rep in ("tx", "tx_rx"):
                add((tx, rx), eps)
            if rep in ("rx", "tx_rx"):
                add((rx, tx), eps)
    elif cond == "SILENCE":
        for site, eps in C.get(cond).items():
            add((site, 0), eps)
    elif cond == "CROSSING":
        for site, eps in C.get("CROSSING").get((ctx["of"], ctx.get("class")), {}).items():
            add((site, 0), eps)
    else:
        raise SystemExit(f"rules: unknown condition {cond!r}")
    return out


def latch(episodes, power, S):
    """One alarm (code, node, peer): union of its context episodes, the reporter's power freeze and
    the power-up clear.  Returns [(raise_t, clear_t or None, raising Episode)]."""
    pts = power.t
    ups = [pts[i] for i in range(1, len(pts)) if power.v[i] == 1]
    times = set()
    for e in episodes:
        times.add(e.a)
        if e.b < S:
            times.add(e.b)
        for u in ups:
            if e.a < u < e.b and not e.edge:
                g = -(-u // e.tick) * e.tick
                if g < e.b:
                    times.add(g)
    times.update(x for x in pts[1:] if x < S)
    out, cur = [], None
    for t in sorted(times):
        p = power.at(t) == 1
        p_prev = power.at(t - 1) == 1 if t > 0 else True
        if cur is not None and p and not p_prev:         # the NE powers up: its open alarms clear
            out.append((cur[0], t, cur[1]))
            cur = None
        active = [e for e in episodes if e.a <= t < e.b]
        if cur is not None:
            if not p:                                    # unpowered: frozen
                continue
            if not active:
                out.append((cur[0], t, cur[1]))
                cur = None
        if cur is None:
            cands = [e for e in active if (e.ungated and t == e.a) or
                     (p and (t == e.a if e.edge else t % e.tick == 0))]
            if cands:
                e = min(cands, key=lambda x: (x.a, x.order))
                cur = (t, e)
    if cur is not None:
        out.append((cur[0], None, cur[1]))
    return out


def evaluate(B, rules):
    C = Conditions(B, rules["params"])
    alarms = []          # (code, node, peer, raise_t, clear_t, ctx, info)
    for code in rules["codes"]:
        per_key = collections.defaultdict(list)
        for order, ctx in enumerate(code["contexts"]):
            for key, eps in context_episodes(C, ctx).items():
                for a, b, info in eps:
                    per_key[key].append(Episode(a, b, int(ctx["tick_s"]), ctx["condition"] == "ROUTE_DOWN",
                                                ctx["condition"] == "PWR_LOSS", order, ctx, info))
        for (node, peer), eps in sorted(per_key.items()):
            for t_r, t_c, e in latch(eps, B.powered[node], B.S):
                alarms.append((code["code"], node, peer, t_r, t_c, e.ctx, e.info))
    return alarms


# ----------------------------------------------------------------------------------------
# output


def iso(epoch):
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ctx_string(node, ctx, info):
    parts = [f"device={node}"]
    for k in ("cond", "of", "class", "link", "carrier", "ld", "via"):
        if info.get(k) not in (None, ""):
            parts.append(f"{k}={info[k]}")
    parts += [CTX_SUFFIX, f"rule={ctx['rule']}"]
    return ";".join(str(p).replace(",", ";") for p in parts)


def csv_rows(B, alarms):
    rows = []
    for code, node, peer, t_r, t_c, ctx, info in alarms:
        cs = ctx_string(node, ctx, info)
        rows.append((t_r, node, peer, code, 1, code, cs))
        if t_c is not None and ctx["clear"]:
            rows.append((t_c, node, peer, code, 0, ctx["clear"], cs))
    rows.sort(key=lambda r: r[:5])
    return [f"{iso(B.start + t)},{node},{peer},{name},{cs}" for t, node, peer, _, _, name, cs in rows]


def load_ne_map(path):
    first, by_end, rows = {}, {}, read_csv(path)
    for r in rows:
        nid = int(r["node_id"])
        first.setdefault(nid, r)
        if (r.get("link_id") or "").strip():
            by_end[(r["link_id"].strip(), nid)] = r
    return first, by_end


def insight_rows(B, alarms, ne_map_path, db_base):
    first, by_end = load_ne_map(ne_map_path)
    out = []
    items = sorted(alarms, key=lambda x: (x[3], x[1], x[2], x[0]))
    for seq, (code, node, peer, t_r, t_c, ctx, info) in enumerate(items, start=1):
        lid = B.link_of.get((min(node, peer), max(node, peer))) if peer else None
        ne = by_end.get((lid, node)) or first.get(node)
        if ne is None:
            raise SystemExit(f"{ne_map_path}: no NE for node {node}")
        clear = ctx["clear"]
        rec = {"DB_ID": str(db_base + seq),
               "STATE": "EVENT" if not clear else ("CLEARED" if t_c is not None else "RAISED"),
               "SEVERITY": "INDETERMINATE",
               "DESCRIPTION": code,
               "PROBABLE_CAUSE_QUALIFIER": f"sim_orig:{code}|{clear or ''}",
               "PROBABLE_CAUSE": "simulator-origin",
               "ALARM_ID": None,
               "ADDITIONAL_TEXT": "N/A",
               "ADDITIONAL_INFO": ctx_string(node, ctx, info),
               "RAISED_TIME_NE": tstr(B.start + t_r), "RAISED_TIME_EMS": tstr(B.start + t_r),
               "NEI_IP": ne["ne_ip"], "NE_NAME": ne["ne_name"], "DEVICE_TYPE": ne["device_type"],
               "NEI_IF_DESCRIPTION": ne["ne_name"], "NEI_IF_NATIVE_DESCRIPTION": ne["ne_name"],
               "DISPLAY_PATH": ne["ne_name"]}
        if peer:
            pne = by_end.get((lid, peer)) or first.get(peer)
            if pne is not None:
                rec["ADDITIONAL_TEXT"] = f"peer_ip={pne['ne_ip']}"
        if not clear:
            rec["CLEARED_TIME_NE"] = rec["CLEARED_TIME_EMS"] = rec["RAISED_TIME_NE"]
            rec["DURATION"] = 0
        elif t_c is not None:
            rec["CLEARED_TIME_NE"] = rec["CLEARED_TIME_EMS"] = tstr(B.start + t_c)
            rec["DURATION"] = int((t_c - t_r) * 1000)
        out.append((B.start + t_r, rec))
    return out


def write_insight(out_dir, rows):
    os.makedirs(out_dir, exist_ok=True)
    for f in os.listdir(out_dir):
        if f.startswith("cm_alarm_") and f.endswith(f"__{SRC}.jsonl"):
            os.remove(os.path.join(out_dir, f))
    files = {}
    try:
        for t, rec in rows:
            name = f"cm_alarm_{insight_week(t)}__{SRC}.jsonl"
            if name not in files:
                files[name] = open(os.path.join(out_dir, name), "w", encoding="utf-8", newline="\n")
            files[name].write(json.dumps(rec) + "\n")
    finally:
        for fh in files.values():
            fh.close()
    return sorted(files)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", required=True, help="canonical bundle written with --emitOrigState=1")
    ap.add_argument("--out", default=None, help="output CSV (default <bundle>/alarms_orig.csv)")
    ap.add_argument("--rules", default=os.path.join(HERE, "orig_alarm_rules.json"))
    ap.add_argument("--insight-out", default=None,
                    help="also write cm_alarm_<yyyy>_w<ww>__sim-orig.jsonl into this Insight directory")
    ap.add_argument("--ne-map", default=None, help="ne_map.csv of the Insight writer (default <insight-out>/ne_map.csv)")
    ap.add_argument("--db-id-base", type=int, default=900000000, help="first DB_ID - 1 of the sim-orig rows")
    args = ap.parse_args(argv)
    rules = json.load(open(args.rules, encoding="utf-8"))
    B = Bundle(args.bundle)
    alarms = evaluate(B, rules)
    lines = csv_rows(B, alarms)
    out = args.out or os.path.join(args.bundle, "alarms_orig.csv")
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(HEADER + "\n")
        for ln in lines:
            fh.write(ln + "\n")
    stats = {"out": out, "alarms": len(alarms), "rows": len(lines),
             "raises_by_code": dict(sorted(collections.Counter(a[0] for a in alarms).items())),
             "open_at_end": sum(1 for a in alarms if a[4] is None and a[5]["clear"])}
    if args.insight_out:
        ne_map = args.ne_map or os.path.join(args.insight_out, "ne_map.csv")
        stats["insight_files"] = write_insight(args.insight_out, insight_rows(B, alarms, ne_map, args.db_id_base))
    print(json.dumps(stats, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
