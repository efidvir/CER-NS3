"""mwdash/analysis.py against independent calculations from the raw files of real experiments.

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p test_analysis.py

The answers come over HTTP from a server started here.  The expected values come from pandas and networkx on the files of
the case folders, and from the runner's score.json and scores.csv; nothing of analysis.py is used for them.  The tests read
the finished cases in $MWU_DATA/experiments (made by the simulator) and are skipped without one.  MWU_TEST_CASES limits the
number of cases per test (default 12, spread over all of them), MWU_TEST_EXP names the experiments (comma list).  Cases
without PM files, live trace or twin are included.
"""
import contextlib
import gzip
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import cached_property
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import networkx as nx
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from mwdash import algorithms, analysis, config, http  # noqa: E402,F401  (algorithms: the address compare)

ROW = ["alarm_key", "ne_id", "link_id", "raised"]      # the fault-caused rule of gates.py: a multiset on these columns
#: protocol -> result folder, key in score.json (runner/score.py)
PROTOCOL = {"window": ("results", "arms"), "onset": ("results_onset", "arms_onset"),
            "window_orig": ("results_orig", "arms_window_orig"), "onset_orig": ("results_orig_onset", "arms_onset_orig")}
PORT = 0


def setUpModule():
    global PORT
    srv = http.Server(("127.0.0.1", 0), http.Handler)
    PORT = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def api(path, **q):
    """The decoded answer; NaN and Infinity are not JSON and fail the test."""
    def bad(x):
        raise AssertionError(f"{path}: {x} in the answer")
    url = f"http://127.0.0.1:{PORT}/api/{path}" + ("?" + urllib.parse.urlencode(q) if q else "")
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.loads(r.read(), parse_constant=bad)


def read(p: Path):
    """A JSON file or its .gz copy."""
    return json.loads(p.read_text(encoding="utf-8") if p.is_file() else gzip.open(f"{p}.gz", "rt", encoding="utf-8").read())


#: (experiment, case id, folder) of the finished cases
CASES = [(st.parts[-7], "/".join(st.parts[-5:-1]), st.parent) for st in sorted(config.EXP.glob("*/cases/*/*/*/*/status.json"))
         if read(st).get("state") == "done" and st.parts[-7] in os.environ.get("MWU_TEST_EXP", st.parts[-7]).split(",")]
MOST = int(os.environ.get("MWU_TEST_CASES", 12))


class Raw:
    """The files of one case, read in the plainest way."""

    def __init__(self, d: Path):
        self.dir, self.man = d, read(d / "manifest.json")
        self.start, self.sim_s = self.man["start_epoch"], self.man["sim_seconds"]
        self.truth = [t for t in read(d / "truth.json") if t["id"] != "BG"]
        self.score = read(d / "score.json") if (d / "score.json").is_file() else None
        self.links = pd.read_csv(d / "links.csv", dtype={"link_id": str})
        # a finished no-fault case of the same topology and fidelity with the same seed
        self.twin = next((m.parent for m in sorted(d.parent.glob("BASE*/manifest.json"))
                          if read(m)["seed"] == self.man["seed"] and read(m.parent / "status.json")["state"] == "done"), None)

    @cached_property
    def ev(self) -> pd.DataFrame:
        df = pd.read_csv(self.dir / "events.csv.gz", dtype=str, keep_default_na=False)
        return df.assign(t=df.raised.astype(int) - self.start)

    @cached_property
    def extra(self) -> pd.DataFrame:
        """Rows more than in the twin, per ROW, with their number n."""
        tw = pd.read_csv(self.twin / "events.csv.gz", dtype=str, keep_default_na=False)
        x = self.ev.groupby(ROW).size().sub(tw.groupby(ROW).size(), fill_value=0)
        self.missing = int(-x[x < 0].sum())
        x = x[x > 0].astype(int).reset_index(name="n")
        return x.assign(node=x.ne_id.astype(int), t=x.raised.astype(int) - self.start)

    @cached_property
    def node_of(self) -> dict[int, tuple[int, str]]:
        """Site id of algorithm_input.json -> (simulator node, name), by name: the writer calls an NE <node name>-<k> and the
        translator's site is that name in lower case.  analysis.py goes through the IP addresses."""
        nodes = pd.read_csv(self.dir / "nodes.csv", dtype={"name": str})
        low = {n.lower(): (i, n) for i, n in zip(nodes.id.tolist(), nodes.name.tolist())}
        return {c["id"]: low[c["name"]] for c in read(self.dir / "algorithm_input.json")["COMPS"]}

    def seconds(self, utc: str) -> int:
        return int(pd.Timestamp(utc, tz="UTC").timestamp()) - self.start

    def pm(self, kind: str) -> pd.DataFrame | None:
        p = self.dir / f"pm_{kind}.csv.gz"
        if not p.is_file():
            return None
        if kind not in self.__dict__:
            df = pd.read_csv(p, dtype={"link_id": str})
            self.__dict__[kind] = df.assign(t=df.t_end - self.start - 900)
        return self.__dict__[kind]


def each(want=lambda r: True, after=None):
    """Run the test once per finished case that ``want`` accepts; ``after`` checks what it counted in self.seen."""
    def deco(fn):
        def test(self):
            self.seen, hits = Counter(), [c for c in CASES if want(Raw(c[2]))]
            if not hits:
                self.skipTest("no finished case of this kind in the data folder")
            for i in sorted(set(np.linspace(0, len(hits) - 1, min(MOST, len(hits))).round().astype(int).tolist())):
                exp, cid, d = hits[i]
                with self.subTest(exp=exp, case=cid):
                    fn(self, exp, cid, Raw(d))
            if after:
                after(self)
        test.__name__, test.__doc__ = fn.__name__, fn.__doc__
        return test
    return deco


def scored(r) -> bool:
    return r.score is not None


def has_pm(r) -> bool:
    return (r.dir / "pm_radio.csv.gz").is_file()


def has_vpns(r) -> bool:
    return (r.dir / "vpn_paths.csv.gz").is_file()


def old_runs(exp: Path, cid: str) -> list[str]:
    """Magneton runs that began before the case was simulated (for the last time)."""
    end = read(exp / "cases" / cid / "status.json").get("finished") or ""
    return [s.parent.name for s in sorted(exp.glob("magneton_runs/*/summary.json"))
            if (s.parent / cid).is_dir() and read(s).get("started", end) < end]


#: protocol -> folder of its algorithm_input.json
INPUT = {"window": "", "onset": "onset", "window_orig": "orig", "onset_orig": "orig_onset"}


@unittest.skipUnless(CASES, "no finished case in the data folder")
class RealCases(unittest.TestCase):
    maxDiff = 2000

    @each()
    def test_truth_and_windows(self, exp, cid, r):
        j = api(f"exp/{exp}/case", case=cid)
        self.assertEqual((j["case"]["case_id"], j["status"]["state"], j["truth_from"]), (cid, "done", "run"))
        self.assertEqual([(t["id"], t["spec"], t["t0"], t["t1"], t["root_nodes"], t["root_links"], t["affected_nodes"],
                           t["affected_links"], t["notes"], t["component"], t["vpn_ids"]) for t in j["truth"]],
                         [(t["id"], t["spec"], t["t0"], t["t1"], t["root_ne_ids"], t["root_link_ids"], t["affected_ne_ids"],
                           t["affected_link_ids"], t.get("notes", []), t.get("component"), t.get("vpn_ids", [])) for t in r.truth])
        bg = [t for t in read(r.dir / "truth.json") if t["id"] == "BG"]
        self.assertEqual([(t["kind"], t["target"], t["t0"], t["t1"]) for t in j["background"]],
                         [(t["kind"], t["target"], t["t0"], t["t1"]) for t in bg])
        w, o = (read(r.dir / f)["WINDOW"] for f in ("algorithm_input.json", "onset/algorithm_input.json"))
        t, s = j["times"], r.seconds
        self.assertEqual((t["start_epoch"], t["sim_s"]), (r.start, r.sim_s))
        self.assertEqual(t["win"], [s(w["start_utc"]), s(w["end_utc"])])
        self.assertEqual(t["baseline"], [s(w["baseline_start_utc"]), s(w["start_utc"])])
        # a case without a fault can have its slice after the end of the simulation
        o = [s(o["slice_start_utc"]), s(o["slice_end_utc"])]
        self.assertEqual(t["onset"], o if o[0] < r.sim_s else None)
        self.assertEqual({k: j["have"][k] for k in ("pm", "live", "insight", "base_twin", "events", "events_error", "vpns")},
                         {"pm": has_pm(r), "live": (r.dir / "live.jsonl.gz").is_file(),
                          "insight": (r.dir / "insight.tgz").is_file(), "base_twin": r.twin is not None, "events": True,
                          "events_error": None, "vpns": has_vpns(r)})

    @each()
    def test_obs_is_the_input_of_magneton(self, exp, cid, r):
        have = [p for p, d in INPUT.items() if any((r.dir / d / f"algorithm_input.json{x}").is_file() for x in ("", ".gz"))]
        n_orig = {}
        for proto, sub in INPUT.items():
            if proto not in have:
                with self.assertRaises(urllib.error.HTTPError) as e:
                    api(f"exp/{exp}/obs", case=cid, proto=proto)
                with e.exception as x:
                    self.assertEqual(x.code, 400)
                continue
            f, j = read(r.dir / sub / "algorithm_input.json"), api(f"exp/{exp}/obs", case=cid, proto=proto)
            w, sy, t0 = f["WINDOW"], f["OBS"][0]["symptoms"], r.seconds(f["WINDOW"]["start_utc"])
            site = {0: None, **{k: v[0] for k, v in r.node_of.items()}}
            self.assertEqual((j["proto"], j["n"], len(j["rows"])), (proto, w["symptoms"], len(sy)))
            self.assertEqual(Counter(map(tuple, j["rows"])),
                             Counter((t0 + s["rel_time"], site[s["location"]], site[s["peer"]], s["type"], s["name"],
                                      s["category"].upper() or None) for s in sy))
            self.assertEqual([x[0] for x in j["rows"]], sorted(x[0] for x in j["rows"]))
            a, b = (w[k] for k in (("slice_start_utc", "slice_end_utc") if "slice_start_utc" in w else ("start_utc", "end_utc")))
            self.assertEqual((j["from"], j["to"]), (r.seconds(a), r.seconds(b)))
            self.assertTrue(all(j["from"] <= x[0] < j["to"] for x in j["rows"]))
            if "slice_start_utc" not in w:
                self.assertEqual(j["skipped"], w["symptoms_skipped_offtopology"])
            n_orig[proto] = sum(s["parameters"].get("origin") == "sim-orig" for s in sy)
            self.assertEqual(j["n_orig"], n_orig[proto])
        got, st = api(f"exp/{exp}/case", case=cid)["orig_symptoms"], read(r.dir / "status.json")
        self.assertEqual(got, {p: n for p, n in n_orig.items() if p.endswith("_orig")} or None)
        if got:
            self.assertEqual(got["window_orig"], st["window_orig"]["symptoms_sim_orig"])

    @each(has_vpns)
    def test_vpn_paths(self, exp, cid, r):
        df, inv = pd.read_csv(r.dir / "vpn_paths.csv.gz"), r.dir / "vpns.csv.gz"
        df = df.assign(t=df.t - r.start)
        for t in (0, r.sim_s // 2, r.truth[0]["t0"] + 600 if r.truth else 1, r.sim_s):
            j, last = api(f"exp/{exp}/vpns", case=cid, t=t), df[df.t <= t].groupby("vpn_id").last()
            self.assertEqual({v["id"]: (v["changed_at"], v["path"]) for v in j["vpns"]},
                             {i: (x.t, [] if x.path == "none" else [int(n) for n in x.path.split(";")]) for i, x in last.iterrows()})
            for v in j["vpns"]:
                self.assertTrue(not v["path"] or (v["path"][0], v["path"][-1]) == (v["src"], v["dst"]))
            if inv.is_file():
                want = pd.read_csv(inv).set_index("vpn_id")
                self.assertEqual({v["id"]: (v["src"], v["dst"], v["share"], v["kind"]) for v in j["vpns"]},
                                 {i: (x.src, x.dst, x.share, x.kind) for i, x in want.iterrows()})

    @each(scored)
    def test_label_and_hops(self, exp, cid, r):
        j, lab = api(f"exp/{exp}/case", case=cid), r.score["label"]
        self.assertEqual((j["label"]["site_ids"], j["label"]["root_nodes"], j["label"]["scoreable"], j["label"]["unmapped"]),
                         (lab["sites"], lab["root_nodes"], lab["scoreable"], lab["unmapped"]))
        # every true root that has a site is shown at its own node
        self.assertEqual(j["label"]["sites"], sorted(set(lab["root_nodes"]) - set(lab["unmapped"])))
        g = nx.Graph()
        g.add_nodes_from(pd.read_csv(r.dir / "nodes.csv").id.tolist())
        g.add_edges_from(zip(r.links.a.tolist(), r.links.b.tolist()))
        roots = set(lab["root_nodes"])
        want = nx.multi_source_dijkstra_path_length(g, roots) if roots else {}
        self.assertEqual(j["hops"], {str(n): want.get(n) for n in g.nodes} if roots else {})

    @each()
    def test_alarm_counts(self, exp, cid, r):
        a = api(f"exp/{exp}/case", case=cid)["alarms"]
        self.assertEqual((a["total"], a["total"]), (len(r.ev), r.man["rows"]["events"]))
        self.assertEqual({x["key"]: x["n"] for x in a["by_key"]}, r.ev.alarm_key.value_counts().to_dict())
        self.assertEqual({x["id"]: x["n"] for x in a["by_node"]}, r.ev.ne_id.astype(int).value_counts().to_dict())
        edges = np.arange(0, r.sim_s + a["timeline"]["bin_s"], a["timeline"]["bin_s"])

        def bins(df, **kw):          # an alarm of the very last second belongs to the last bin
            return np.histogram(df.t.clip(upper=r.sim_s - 1), edges, **kw)[0].astype(int).tolist()
        self.assertEqual(a["timeline"]["all"], bins(r.ev))
        if r.twin is None:
            self.assertEqual((a["fault_caused"], a["suppressed"], a["timeline"]["fault"]), (None, None, None))
            return
        x = r.extra
        self.assertEqual((a["fault_caused"], a["suppressed"]), (int(x.n.sum()), r.missing))
        self.assertEqual({k["key"]: k["fault"] for k in a["by_key"] if k["fault"]}, x.groupby("alarm_key").n.sum().to_dict())
        self.assertEqual({k["id"]: (k["fault"], k["first_fault_t"]) for k in a["by_node"] if k["fault"]},
                         {n: (int(g.n.sum()), int(g.t.min())) for n, g in x.groupby("node")})
        self.assertEqual(a["timeline"]["fault"], bins(x, weights=x.n))

    @each()
    def test_event_rows_and_filters(self, exp, cid, r):
        ev = r.ev

        def rows(df):
            return Counter((int(e.t), int(e.cleared) - r.start if e.state == "CLEARED" else None, int(e.ne_id),
                            e.link_id or None, int(e.carrier) if e.carrier else None, e.alarm_key, e.state)
                           for e in df.itertuples())

        def got(**q):
            j = api(f"exp/{exp}/events", case=cid, **{"limit": 20000, **q})
            return j, Counter((x["t"], x["t_end"], x["node"], x["link"], x["carrier"], x["key"], x["state"])
                              for x in j["rows"])
        node, key, link = ev.ne_id.mode()[0], ev.alarm_key.mode()[0], ev.link_id[ev.link_id != ""].mode()[0]
        for q, hit in (({"node": node}, ev.ne_id == node), ({"link": link}, ev.link_id == link),
                       ({"key": key, "from": 50400, "to": 61200}, (ev.alarm_key == key) & ev.t.between(50400, 61199)),
                       ({"node": node, "key": "no_such_key"}, ev.t < 0)):
            j, rr = got(**q)
            self.assertEqual(j["total"], int(hit.sum()), q)
            self.assertEqual(rr if hit.sum() <= 20000 else None, rows(ev[hit]) if hit.sum() <= 20000 else None, q)
        j, rr = got(limit=7, offset=3)
        self.assertEqual((j["total"], rr), (len(ev), rows(ev.iloc[3:10])))
        if r.twin is not None:
            j, _ = got(fault=1)
            self.assertEqual(Counter((e["key"], str(e["node"]), e["link"] or "", str(e["t"] + r.start)) for e in j["rows"]),
                             Counter(r.extra.set_index(ROW).n.to_dict()))
            self.assertEqual(got(fault=0, limit=1)[0]["total"], len(ev) - int(r.extra.n.sum()))

    @each()
    def test_replay(self, exp, cid, r):
        j = api(f"exp/{exp}/replay", case=cid)
        self.assertLess(len(json.dumps(j, separators=(",", ":"))), 3_000_000)
        self.assertEqual(j["links"], r.links.link_id.tolist())
        got = Counter((a[0], a[1], a[2], j["links"][a[3]] if a[3] >= 0 else "", j["keys"][a[4]]) for a in j["alarms"])
        end = {"EVENT": lambda e: e.t, "RAISED": lambda e: -1, "CLEARED": lambda e: int(e.cleared) - r.start}
        self.assertEqual(got, Counter((e.t, end[e.state](e), int(e.ne_id), e.link_id, e.alarm_key) for e in r.ev.itertuples()))
        if r.twin is not None:
            self.assertEqual(sum(a[5] for a in j["alarms"]), int(r.extra.n.sum()))
        reach = pd.read_csv(r.dir / "reach.csv")
        self.assertEqual(j["reach"], [[n, a - r.start, b - r.start] for n, a, b in reach.values.tolist()])
        live = r.dir / "live.jsonl.gz"
        if not live.is_file():
            self.assertEqual([j[k] for k in ("link_state", "ticks", "power")], [None] * 3)
            return
        recs = [json.loads(x) for x in gzip.open(live, "rt") if x.endswith("\n")]
        self.assertEqual([[t, j["links"][i], up] for t, i, up in j["link_state"]],
                         [[x["t"], x["l"], x["up"]] for x in recs if x["k"] == "ln"])
        self.assertEqual([x["t"] for x in j["ticks"]], [x["t"] for x in recs if x["k"] == "tick"][::j["tick_step"]])

    @each(scored, lambda s: s.assertGreater(s.seen["other id"], 0, "site and node ids are equal everywhere: mapping untested"))
    def test_magneton_answers(self, exp, cid, r):
        site = r.node_of
        self.seen["other id"] += sum(k != v[0] for k, v in site.items())
        j = api(f"exp/{exp}/case", case=cid)
        self.assertEqual(j["outdated"], old_runs(r.dir.parents[4], cid))
        got = {(m["run"], m["protocol"], m["arm"]): m for m in j["magneton"]}
        files, ranks, e = {}, {}, r.dir.parents[4]
        for proto, (folder, arms) in PROTOCOL.items():
            for p in (r.dir / folder).glob("*.json"):
                files["built-in", proto, p.stem] = p
                ranks["built-in", proto, p.stem] = ((r.score.get(arms) or {}).get(p.stem) or {}).get("rank")
        old = old_runs(e, cid)
        for f in (f for f in e.glob("magneton_runs/*/scores.csv") if f.parent.name not in old):
            files |= {(f.parent.name, p.parent.name, p.stem): p for p in (f.parent / cid).glob("*/*.json")}
            df = pd.read_csv(f)
            ranks |= {(f.parent.name, x.protocol, x.arm): x.rank for x in df[df.case_id == cid].itertuples()}
        self.assertEqual(set(got), set(files) | set(ranks))
        roots = set(r.score["label"]["root_nodes"])
        for k, p in files.items():
            res, m = read(p), got[k]
            self.assertEqual((m["status"], m["rank"]), (res["status"], ranks.get(k)), k)
            self.assertEqual(m["options"]["tau"], res["options"]["tau"])
            self.assertEqual([(x["id"], x["name"], x["score"], x["rank"], x["evidence"]) for x in m["ranking"]],
                             [(*site[x["id"]], x["score"], i, x["evidence"]) for i, x in enumerate(res["ranking"], 1)])
            self.assertEqual([x["components"] for x in m["diagnoses"]],
                             [[site[c][0] for c in x["components"]] for x in res["diagnoses"][:50]])
            # the rank shown is the place of the first true root in the list shown
            if m["rank"] is not None and res["status"] == "ok":
                place = [x["rank"] for x in m["ranking"] if x["id"] in roots]
                self.assertEqual(m["rank"], place[0] if place else m["universe"] + 1)

    @each()
    def test_node_deviation(self, exp, cid, r):
        dev, j = read(r.dir / "algorithm_input.json")["DEVICE_DEVIATIONS"], api(f"exp/{exp}/nodekpi", case=cid)
        self.assertEqual(j["values"], {str(r.node_of[int(k)][0]): v["aggregate_score"] for k, v in dev.items()})
        self.assertEqual({k: [[x["kpi"], x["z"]] for x in v] for k, v in j["top"].items()},
                         {str(r.node_of[int(k)][0]): v["top_kpis"][:3] for k, v in dev.items()})

    @each(has_pm, lambda s: s.seen["missing bin"] or s.skipTest("all series agree, but no PM bin is missing in this data folder"))
    def test_pm_series(self, exp, cid, r):
        names = {"prof_min": "acm_min_profile", "prof_max": "acm_max_profile", "tput_avg": "tput_avg_mbps",
                 "tput_peak": "tput_peak_mbps", "util_avg": "util_avg_pct", "util_peak": "util_peak_pct", "cap_avg": "cap_avg_mbps"}
        radio, eth, ends = r.pm("radio"), r.pm("eth"), r.links.set_index("link_id")[["a", "b"]]
        n = radio.groupby("link_id").size() / radio.groupby("link_id").carrier.nunique()     # the link with the most gaps
        links = {t["root_link_ids"][0] for t in r.truth if t["root_link_ids"]} | {n.idxmin(), eth.link_id.iloc[-1]}
        for link in sorted(links | set(r.links[r.links.type != "radio"].link_id[:1])):
            j = api(f"exp/{exp}/pm", case=cid, link=link)
            self.assertEqual(j["t"], list(range(0, r.sim_s, 900)))
            row = r.links[r.links.link_id == link].iloc[0].astype(object).where(lambda x: x.notna(), None)
            self.assertEqual({k: j["design"][k] for k in ("tx_power_dbm", "planned_max_profile", "acm_mode", "atpc")},
                             {"tx_power_dbm": row.tx_power_dbm, "planned_max_profile": row.planned_max_profile,
                              "acm_mode": row.get("acm_mode"), "atpc": row.get("atpc") if row.type == "radio" else None})
            for part, df, ks in (("radio", radio, ["carrier", "side"]), ("eth", eth, ["side"])):
                groups = {k: g.set_index("t") for k, g in df[df.link_id == link].groupby(ks)}
                self.assertEqual({tuple(x[k] for k in ks) for x in j[part]}, set(groups))
                for x in j[part]:
                    g = groups[tuple(x[k] for k in ks)]
                    self.assertEqual(x["node"], ends.loc[link, "b" if x["side"] == "Z" else "a"])
                    self.seen["missing bin"] += len(j["t"]) - len(g)
                    for k in [k for k in x if isinstance(x[k], list)]:
                        want = g[names.get(k, k)].reindex(j["t"])
                        self.assertEqual([y is None for y in x[k]], want.isna().tolist(), (link, k))
                        np.testing.assert_allclose([y for y in x[k] if y is not None], want.dropna(), atol=2e-3, rtol=1e-6)

    @each(lambda r: not has_pm(r))
    def test_old_cases_without_pm(self, exp, cid, r):
        j = api(f"exp/{exp}/pm", case=cid, link=r.links.link_id[0])
        self.assertEqual((j["t"], j["radio"], j["eth"]), ([], None, None))
        j = api(f"exp/{exp}/linkkpi", case=cid, metric="rsl_drop")
        self.assertEqual((j["basis"], set(j["values"].values())), (None, {None}))

    @each(has_pm, lambda s: s.assertTrue(s.seen["twin"] and s.seen["before"], s.seen))
    def test_link_metrics(self, exp, cid, r):
        f, ends = r.truth, r.links.set_index("link_id")[["a", "b"]]
        if f:
            a, b = min(t["t0"] for t in f), max(t["t1"] for t in f)
        else:                                       # without a fault the analysis window
            a, b = (r.seconds(read(r.dir / "algorithm_input.json")["WINDOW"][k]) for k in ("start_utc", "end_utc"))
        tw = Raw(r.twin) if r.twin and r.twin != r.dir else None

        def cut(df, col, ks, x, y):                 # the bins that touch x..y
            return df[(df.t < y) & (df.t + 900 > x)].set_index([*ks, "t"])[col].dropna()
        for metric, part, col, how in (("uas", "radio", "uas", "sum"), ("es", "radio", "es", "sum"),
                                       ("mse", "radio", "mse_max", "max"), ("util", "eth", "util_avg_pct", "max"),
                                       ("rsl_drop", "radio", "rsl_min", "drop"), ("tput_drop", "eth", "tput_avg_mbps", "drop")):
            ks, df = ["link_id", "carrier", "side"] if part == "radio" else ["link_id", "side"], r.pm(part)
            for q in ({}, {"from": a + 100, "to": a + 1100}):
                t0, t1 = (q["from"], q["to"]) if q else (a, b)
                j, now = api(f"exp/{exp}/linkkpi", case=cid, metric=metric, **q), cut(df, col, ks, t0, t1)
                if how != "drop":
                    per = now.groupby(ks).agg(how)
                    self.assertIsNone(j["basis"])
                elif tw and tw.pm(part) is not None:
                    both = pd.concat([now, cut(tw.pm(part), col, ks, t0, t1)], axis=1, join="inner", keys=["now", "ref"])
                    per = both.ref.groupby(ks).mean() - both.now.groupby(ks).mean()
                    self.assertEqual((j["basis"], config.EXP / exp / "cases" / j["ref"]["case_id"]), ("twin", r.twin))
                else:                               # as many bins directly before the fault, or before the range
                    lo, hi = t0 // 900, -(-t1 // 900)
                    end = min(lo, a // 900) if f else lo
                    ref = cut(df, col, ks, max(0, end - (hi - lo)) * 900, end * 900)
                    per = (ref.groupby(ks).mean() - now.groupby(ks).mean()).dropna()
                    self.assertEqual(j["basis"], "before")
                self.seen[j["basis"]] += 1
                want = per.groupby("link_id").max()
                dark = (now <= -99).groupby(ks).sum()
                got = {k: v for k, v in j["values"].items() if v is not None}
                self.assertEqual((set(got), set(j["values"])), (set(want.index), set(r.links.link_id)), metric)
                np.testing.assert_allclose([got[k] for k in want.index], want, atol=0.006, rtol=1e-5, err_msg=metric)
                for link, w in j["worst"].items():      # the carrier and side it names is the worst one
                    k = (link, w["carrier"], w["side"]) if part == "radio" else (link, w["side"])
                    self.assertAlmostEqual(per[k], want[link], delta=0.006 + 1e-5 * abs(want[link]))
                    if metric == "rsl_drop":
                        n = int(dark[k])
                        self.assertEqual((w["signal"], w["dark_bins"]), (n == 0, n))
                        self.seen["no signal"] += n > 0
                    x, y = ends.loc[link]
                    # radio side A receives from b, Ethernet side A sends to b
                    self.assertEqual(w["dir"], [x, y] if (w["side"] == "Z") == (part == "radio") else [y, x])

    def test_titles_are_the_catalogue_descriptions(self):
        cat = read(config.CODE / "unified_sim/writer/alarm_catalog.json")["types"]
        for x in api(f"exp/{CASES[0][0]}/case", case=CASES[0][1])["alarms"]["by_key"]:
            self.assertEqual(x["title"], cat[x["key"]]["DESCRIPTION"])

    def test_first_answer_and_repeat(self):
        """First answer under 1.5 s and repeated ones under 0.1 s on the largest case of up to 200 sites.  The best of three
        counts, because other jobs may use the machine."""
        size = {c: len(pd.read_csv(c[2] / "nodes.csv")) for c in CASES}
        exp, cid, d = max((c for c in CASES if size[c] <= 200), key=lambda c: (size[c], (c[2] / "pm_radio.csv.gz").is_file()))
        link = pd.read_csv(d / "links.csv").link_id[0]
        for path, q in (("case", {}), ("replay", {}), ("events", {"fault": 0}), ("pm", {"link": link}), ("obs", {}),
                        ("linkkpi", {"metric": "rsl_drop"}), ("nodekpi", {}), ("matrix", {})):
            first, again = [], []
            for _ in range(3):
                for m in (analysis.ROWS, analysis.NETS, analysis.INPUTS, analysis.EVENTS, analysis.OBS, analysis.PMS):
                    m.d.clear()
                for times in (first, again):
                    t = time.perf_counter()
                    api(f"exp/{exp}/{path}", case=cid, **q)
                    times.append(time.perf_counter() - t)
            self.assertLess(min(first), 1.5, path)
            self.assertLess(min(again), 0.1, path)

    def test_parallel_requests_agree(self):
        exp, cid, _ = CASES[0]
        for m in (analysis.INPUTS, analysis.EVENTS, analysis.NETS):
            m.d.clear()
        with ThreadPoolExecutor(8) as ex:
            out = list(ex.map(lambda _: json.dumps(api(f"exp/{exp}/case", case=cid)), range(8)))
        self.assertEqual(len(set(out)), 1)

    def test_wrong_requests_get_a_sentence(self):
        exp, cid, _ = CASES[0]
        for path, q in (("case", {}), ("case", {"case": "../../e2e"}), ("case", {"case": "a/b/low/NOPE"}),
                        ("pm", {"case": cid}), ("pm", {"case": cid, "link": "0-0"}), ("linkkpi", {"case": cid, "metric": "x"}),
                        ("linkkpi", {"case": cid, "from": 900, "to": 900}), ("linkkpi", {"case": cid, "from": "nan"}),
                        ("events", {"case": cid, "from": "1;2"}), ("events", {"case": cid, "node": "999999"}),
                        ("events", {"case": cid, "fault": "2"}), ("matrix", {"run": "../x"}), ("matrix", {"arm": "zz"})):
            with self.subTest(path=path, q=q):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    api(f"exp/{exp}/{path}", **q)
                with e.exception as x:
                    self.assertEqual(x.code, 400)
                    self.assertGreater(len(json.loads(x.read())["error"]), 10)


@unittest.skipUnless(CASES, "no finished case in the data folder")
class RealExperiments(unittest.TestCase):
    def test_matrix(self):
        for exp in sorted({c[0] for c in CASES}):
            d = config.EXP / exp
            runs = {"built-in": d / "scores.csv", **{p.parent.name: p for p in d.glob("magneton_runs/*/scores.csv")}}
            runs = {k: p for k, p in runs.items() if p.is_file() and len(pd.read_csv(p))}      # edited cases leave an empty one
            if "built-in" in runs:              # without scores.csv (stopped run) the score.json files are used
                self.assertEqual(set(api(f"exp/{exp}/matrix")["runs"]), set(runs))
            for run, p in runs.items():
                df = pd.read_csv(p)
                old = {c for c in df.case_id if run in old_runs(d, c)}
                for (proto, arm), g in df[~df.case_id.isin(old)].groupby(["protocol", "arm"]):
                    with self.subTest(exp=exp, run=run, protocol=proto, arm=arm):
                        j = api(f"exp/{exp}/matrix", run=run, protocol=proto, arm=arm)
                        self.assertEqual(set(j["outdated"]), old)
                        self.one(j, g)

    def one(self, j, g):
        o = j["overall"]
        self.assertEqual((o["n"], o["answered"], o["median_rank"]), (len(g), int((g.status == "ok").sum()), g["rank"].median()))
        self.assertAlmostEqual(o["mrr"], g.rr.mean(), places=4)
        for k in (1, 3, 10):
            s = o[f"top{k}"]
            self.assertEqual((s["k"], s["n"]), (int(g[f"top{k}"].sum()), len(g)))
            self.assertAlmostEqual(s["share"], g[f"top{k}"].mean(), places=4)
            self.assertTrue(s["lo"] <= s["share"] <= s["hi"])
            # the Wilson bounds are the p with (share - p)^2 = z^2 p (1 - p) / n
            for p in (s["lo"], s["hi"]):
                if 0 < p < 1:
                    self.assertAlmostEqual((s["k"] / s["n"] - p) ** 2, 1.959964 ** 2 * p * (1 - p) / s["n"], delta=2e-4)
        self.assertEqual({c["case_id"]: c["rank"] for x in j["cells"] for c in x["cases"]}, dict(zip(g.case_id, g["rank"])))
        self.assertEqual([sum(t["n"] for t in j[k]) for k in ("topos", "scenarios", "cells")], [len(g)] * 3)

    def test_summary(self):
        for exp in sorted({c[0] for c in CASES}):
            for _ in range(120):
                j = api(f"exp/{exp}/summary")
                if not j["pending"]:
                    break
                time.sleep(1)
            self.assertEqual(j["pending"], 0)
            self.assertEqual(sum(j["states"].values()), len(j["cases"]))
            for c in j["cases"]:
                d = config.EXP / exp / "cases" / c["case_id"]
                if (exp, c["case_id"], d) in CASES:
                    with self.subTest(exp=exp, case=c["case_id"]):
                        r, st = Raw(d), read(d / "status.json")
                        self.assertEqual((c["alarms"], c["rows"]), (len(r.ev), r.man["rows"]))
                        self.assertEqual((c["stages_s"], c["bytes"], c["validate"]["result"], c["validate"]["n_fail"]),
                                         (st["stages_s"], st["sizes_bytes"], st["validate"]["result"], st["validate"].get("n_fail")))
                        if r.twin is not None:
                            self.assertEqual((c["fault_caused"], c["fault_nodes"], c["suppressed"]),
                                             (int(r.extra.n.sum()), r.extra.node.nunique(), r.missing))
            if j["dataset"]:
                self.assertEqual({f["path"]: f["bytes"] for f in j["dataset"]["files"]},
                                 {f"dataset/{p.name}": p.stat().st_size for p in (config.EXP / exp / "dataset").iterdir()})


@unittest.skipUnless(any(r.twin and r.twin != r.dir for r in (Raw(c[2]) for c in CASES)), "no finished fault case with its BASE")
class ChangedFiles(unittest.TestCase):
    """A copy of one real case and its twin, with damaged files and with an older Magneton run."""

    def setUp(self):
        src = next(r for r in (Raw(c[2]) for c in CASES) if r.twin and r.twin != r.dir)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        patch = mock.patch.object(config, "EXP", Path(td.name))
        patch.start()
        self.addCleanup(patch.stop)
        for m in (analysis.ROWS, analysis.NETS, analysis.INPUTS, analysis.EVENTS):
            m.d.clear()
        self.exp, e = Path(td.name) / "copy", src.dir.parents[4]
        for d in (src.dir, src.twin):
            shutil.copytree(d, self.exp / d.relative_to(e))
        for f in ("experiment.json", "cases.csv"):
            shutil.copy2(e / f, self.exp / f)
        self.cid, self.base = ("/".join(d.parts[-4:]) for d in (src.dir, src.twin))
        self.dir = self.exp / "cases" / self.cid

    def case(self):
        return api("exp/copy/case", case=self.cid)

    def test_a_cut_events_file_hides_only_the_alarms(self):
        want = self.case()
        for cid in (self.cid, self.base):
            p = self.exp / "cases" / cid / "events.csv.gz"
            whole = p.read_bytes()
            p.write_bytes(whole[:len(whole) // 2])
            j = self.case()
            self.assertIn(f"events.csv.gz of {cid} cannot be read (EOFError", j["have"]["events_error"])
            self.assertEqual((j["have"]["events"], j["alarms"]), (False, None))
            for k in ("truth", "magneton", "hops", "label", "times"):
                self.assertEqual(j[k], want[k], k)
            p.write_bytes(whole)
        self.assertEqual(self.case(), want)

    def test_damaged_files_give_a_sentence(self):
        link = (self.dir / "links.csv").read_text().splitlines()[1].split(",")[0]
        for f, text, asks in (("links.csv", lambda s: s[:len(s) // 2].rsplit(",", 8)[0], ("events", "linkkpi", "case")),
                              ("status.json", lambda s: "[1]", ("case", "summary", "matrix")),
                              ("manifest.json", lambda s: "[1]", ("case", "replay", "pm")),
                              ("truth.json", lambda s: "[7]", ("case",)), ("score.json", lambda s: "[7]", ("matrix", "case"))):
            p = self.dir / f
            whole = p.read_text(encoding="utf-8")
            p.write_text(text(whole), encoding="utf-8")
            for path in asks:
                with self.subTest(file=f, path=path), contextlib.redirect_stderr(io.StringIO()):
                    try:
                        api(f"exp/copy/{path}", case=self.cid, link=link)
                    except urllib.error.HTTPError as e:
                        with e:
                            self.assertEqual(e.code, 400)
            p.write_text(whole, encoding="utf-8")

    def test_answers_of_an_earlier_simulation_are_left_out(self):
        run, st = self.exp / "magneton_runs/m1", read(self.dir / "status.json")
        for proto, (folder, _) in list(PROTOCOL.items())[:2]:
            shutil.copytree(self.dir / folder, run / self.cid / proto)
        rows = [{"case_id": self.cid, "protocol": p, "arm": a, **x} for p, (_, k) in list(PROTOCOL.items())[:2]
                for a, x in read(self.dir / "score.json")[k].items()]
        pd.DataFrame(rows).to_csv(run / "scores.csv", index=False)
        for started, old in ((st["finished"], False), ("2000-01-01 00:00:00", True)):
            (run / "summary.json").write_text(json.dumps({"run": "m1", "started": started}))
            j, m = self.case(), api("exp/copy/matrix", run="m1")
            self.assertEqual((j["outdated"], any(x["run"] == "m1" for x in j["magneton"])), (["m1"] * old, not old))
            self.assertEqual((m["outdated"], m["overall"]["n"]), ([self.cid] * old, 1 - old))
            c = api("exp/copy/magneton/compare", a="m1", b="built-in")
            self.assertEqual((c["a"]["outdated"], c["b"]["outdated"]), ([self.cid] * old, []))
            self.assertEqual({r["a"] is None for r in c["rows"]}, {old})
        # an edited case waits for its simulation: even a young run answers for the old one
        (run / "summary.json").write_text(json.dumps({"run": "m1", "started": "2999-01-01 00:00:00"}))
        self.assertEqual(self.case()["outdated"], [])
        (self.dir / "status.json").unlink()
        self.assertEqual((self.case()["outdated"], self.case()["magneton"]), (["m1"], []))
        self.assertEqual(api("exp/copy/matrix", run="m1")["outdated"], [self.cid])


class Parts(unittest.TestCase):
    """Small parts that real files do not reach on every machine."""

    def test_several_faults_are_a_scenario_of_their_own(self):
        """The score of such a case counts the best fault, so it must not raise the share of the first one."""
        two = {"scenario": "P-1", "faults": "P-1:18-35:depth_db=45@9000:10800,P-2:15@12600:15300"}
        self.assertEqual(analysis.scenario_of(two, "TWO"), "P-1 + P-2")
        self.assertEqual(analysis.scenario_label("P-1 + P-2"), "R-1 + R-2")
        self.assertEqual(analysis.scenario_of({**two, "faults": two["faults"].split(",")[0]}, "ONE"), "P-1")
        self.assertEqual([analysis.scenario_of(r, "P-01") for r in ({}, {"scenario": "P-1", "faults": ""})], ["P-1", "P-1"])

    def test_memo_follows_the_file(self):
        with tempfile.TemporaryDirectory() as td:
            f, made, m = Path(td) / "x", [], analysis.Memo(2)

            def make():
                made.append(f.read_text())
                return made[-1]
            f.write_text("one")
            self.assertEqual([m.get("k", [f], make) for _ in range(3)], ["one"] * 3)
            f.write_text("three")
            self.assertEqual((m.get("k", [f], make), len(made)), ("three", 2))
            for k in "abc":
                m.get(k, [f], lambda: k)
            self.assertEqual(sorted(m.d), ["b", "c"])          # the oldest go first
            big = SimpleNamespace(bytes=800_000)
            m = analysis.Memo(9, 1)                            # 1 MB
            self.assertEqual([m.get(k, [f], lambda: big) and len(m.d) for k in "abc"], [1, 1, 1])

    def test_answers_without_a_place_or_form(self):
        """A candidate that belongs to no node keeps its own name, NaN becomes null, a damaged file does not stop the page."""
        c = SimpleNamespace(input=SimpleNamespace(node={1: 11, 2: None}), net=SimpleNamespace(names={11: "S0011"}),
                            exp=config.EXP)
        res = {"status": "ok", "ranking": [{"id": 1, "name": "s0011", "score": float("nan")}, {"id": 2, "name": "x"}, {"id": 9}],
               "diagnoses": [{"components": [2, 1], "names": ["x", "s0011"], "probability": 0.5}]}
        with tempfile.TemporaryDirectory() as td:
            good, bad = Path(td) / "good.json", Path(td) / "bad.json"
            good.write_text(json.dumps(res))
            bad.write_text('{"status": "ok", "ranking": [7]}')
            files = [("built-in", "window", p.stem, p, {}) for p in (good, bad, Path(td) / "none.json")]
            with mock.patch.object(analysis, "results", lambda c: files):
                a, b, n = analysis.answers(c, None)
        self.assertEqual([(x["id"], x["node"], x["name"], x["score"]) for x in a["ranking"]],
                         [(11, 11, "S0011", None), (None, None, "x", None), (None, None, "9", None)])
        self.assertEqual((a["diagnoses"][0]["components"], a["diagnoses"][0]["names"]), ([None, 11], ["x", "S0011"]))
        self.assertEqual((b["status"], b["ranking"], n["status"]), ("unreadable", [], "missing"))

    def test_sections_fall_back_to_the_whole_file(self):
        obj = {"WINDOW": {"a": 1}, "SD": {}, "COMPS": [{"id": 1}], "DEVICE_DEVIATIONS": {}}
        for t in (json.dumps(obj), json.dumps(obj, indent=1), json.dumps(obj, separators=(",", ":"))):
            got = analysis.sections(t, WINDOW=dict, COMPS=list, DEVICE_DEVIATIONS=dict)
            self.assertEqual(got, {k: obj[k] for k in got})

    @unittest.skipUnless(any("real_s001_n70" in c[1] for c in CASES), "needs a case of generator_real/real_s001_n70")
    def test_live_records(self):
        """The example records of DESIGN.md section 5, with a cut last line as a stopped run leaves it."""
        lines = ['{"k":"tick","t":300,"w":0.61,"ev":123,"on":17,"ld":3,"un":1,"off":0,"offered":812.4,"delivered":811.9,"rc":4,"ns":301}',
                 '{"k":"al","t":50401,"i":123,"ne":11,"l":"11-12","c":1,"key":"lof"}', '{"k":"cl","t":61200,"i":123}',
                 '{"k":"ln","t":50401,"l":"11-12","up":0}', '{"k":"re","t":50410,"ne":12,"up":0}', '{"k":"pw","t":50400,"ne":11,"on":0}',
                 '{"k":"rf","t":50700,"l":"11-12","d":0,"rsl":-84.1,"mse":-3.2,"prof":0,"br":0}', '{"k":"end","t":864']
        net = analysis.Net(next(c[2] for c in CASES if "real_s001_n70" in c[1]))
        i = net.ids.index("11-12")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "live.jsonl.gz"
            with gzip.open(p, "wt") as f:
                f.write("\n".join(lines))
            v = analysis.Live(p, net)
            self.assertEqual((v.links, v.power), ([[50401, i, 0]], [[50400, 11, 0]]))
            self.assertEqual(([x["ev"] for x in v.ticks], v.step), ([123], 1))
            with gzip.open(p, "wt") as f:
                f.writelines(f'{{"k":"tick","t":{t}}}\n' for t in range(0, 50_000, 10))
            v = analysis.Live(p, net)
            self.assertEqual((len(v.ticks), v.step, v.ticks[1]["t"]), (1667, 3, 30))


if __name__ == "__main__":
    unittest.main()
