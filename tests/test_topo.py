"""Tests of mwdash/topo.py on the shipped topologies, the real experiment e2e and the release simulator.

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p "test_topo.py"

Every check of a fault rule asks the simulator: what targets() offers must be accepted, what it leaves out must be refused or
must change nothing in the output.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from mwdash import config, http, topo  # noqa: E402

E2E = config.EXP / "e2e"
SMALL = ("generator_real", "real_s001_n70")
BIG = ("generator_real", "real_s040_n987")
DEFAULT = topo.options({})
tmp: tempfile.TemporaryDirectory
server: http.Server


def setUpModule():
    """A cache of its own, so that the runs of the tests are real runs; and the real HTTP server on a free port."""
    global tmp, server
    tmp = tempfile.TemporaryDirectory()
    topo.catalogue()
    topo.CACHE = Path(tmp.name)
    server = http.Server(("127.0.0.1", 0), http.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def tearDownModule():
    server.shutdown()
    server.server_close()
    topo.CACHE = config.CACHE
    tmp.cleanup()


def get(path: str, body: dict | None = None, **q):
    url = f"http://127.0.0.1:{server.server_address[1]}/api/{path}" + ("?" + urllib.parse.urlencode(q) if q else "")
    r = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=300) as a:
            return a.status, json.loads(a.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def rows(p: Path) -> list[dict]:
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class Sets(unittest.TestCase):
    def test_shipped_sets(self):
        code, a = get("topologies")
        self.assertEqual(code, 200)
        s = {x["id"]: x for x in a["sets"]}
        for k, n in (("generator_orig", 197), ("generator_orig_rf", 197), ("generator_real", 40)):
            self.assertEqual(s[k]["n"], n)
            self.assertEqual(len(s[k]["items"]), n)
            self.assertEqual((s[k]["coords"], s[k]["extra"]), ("real", False))
            self.assertNotEqual(s[k]["title"], k)
        for x in s.values():
            for i in x["items"]:
                self.assertIsInstance(i["sites"], int)
                self.assertTrue(-90 <= i["lat"] <= 90 and -180 <= i["lon"] <= 180 and i["where"], i)

    def test_positions_are_the_mean_of_the_file(self):
        items = {(x["id"], i["name"]): i for x in topo.catalogue() for i in x["items"]}
        for (s, n), i in list(items.items())[::60]:
            d = json.loads((config.SETS / s / f"{n}.json").read_text(encoding="utf-8"))["devices"]
            self.assertAlmostEqual(i["lat"], sum(x["lat"] for x in d) / len(d), places=3)
            self.assertAlmostEqual(i["lon"], sum(x["lon"] for x in d) / len(d), places=3)
            self.assertEqual(i["sites"], len(d))

    def test_attached_sets(self):
        """A set folder is linked, shown as shifted, and its stale link goes when the folder is gone."""
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "sets").mkdir()
            (t / "sets").chmod(0o555)                # as in the image, where the folder comes without a write bit
            for n in ("real_x", "no_index", "bad name"):
                (t / "extra" / n).mkdir(parents=True)
            src = json.loads((config.SETS / SMALL[0] / f"{SMALL[1]}.json").read_text(encoding="utf-8"))
            src["meta"].update(anonymised=True, coordinates="real_rotated_translated_jittered")
            for n in ("real_x", "bad name"):
                (t / "extra" / n / "a1.json").write_text(json.dumps(src), encoding="utf-8")
                (t / "extra" / n / "locked.json").write_text("{}")
                (t / "extra" / n / "locked.json").chmod(0)                     # an unreadable file does not break the list
                (t / "extra" / n / "index.csv").write_text("file,n_sites,n_links,population\na1.json,70,74,op\n../../x.json,1,1,\n"
                                                           "locked.json,1,1,\n")
            with mock.patch.multiple(topo, SETS=t / "sets", EXTRA=t / "extra", _sets={"key": None, "value": [], "at": 0.0}):
                self.assertEqual(topo.link_extra_sets(), ["real_x"])
                s, = topo.catalogue()
                self.assertTrue(s["note"].endswith(" 1 network of 70 sites."), s["note"])
                self.assertEqual((s["id"], s["coords"], s["extra"], s["n"]), ("real_x", "shifted", True, 1))
                self.assertEqual(s["items"][0]["where"], "op")
                g = topo.graph("real_x", "a1")
                self.assertEqual(g["coords"], "shifted")
                self.assertIn("the place is not", g["coords_note"])
                (t / "extra/real_x").rename(t / "extra/real_y")
                self.assertEqual(topo.link_extra_sets(), ["real_y"])
                self.assertEqual([x.name for x in (t / "sets").iterdir()], ["real_y"])
                # an index that Excel wrote in another encoding: the set says so, the others stay usable
                (t / "sets" / "good").mkdir()
                (t / "sets/good/a1.json").write_text(json.dumps(src), encoding="utf-8")
                (t / "sets/good/index.csv").write_text("file,n_sites,n_links\na1.json,70,74\n")
                (t / "extra/real_y/index.csv").write_bytes("file,n_sites,location\na1.json,70,חיפה\n".encode("windows-1255"))
                topo._sets.update(key=None, at=0.0)
                got = {s["id"]: s for s in topo.catalogue()}
                self.assertEqual({k: s["n"] for k, s in got.items()}, {"good": 1, "real_y": 0})
                self.assertIn("Save it again as CSV UTF-8", got["real_y"]["note"])


class Graphs(unittest.TestCase):
    NODE = {"id", "name", "lat", "lon", "role", "core", "father", "depth", "mgmt_group", "power_group", "device_type", "degree"}
    LINK = {"id", "a", "b", "type", "km", "freq_mhz", "bw_mhz", "carriers", "xpic", "protection", "rsl_dbm", "tx_dbm", "rx_th_dbm",
            "margin_db", "cap_mbps", "acm", "atpc", "tree", "bridge", "device_a", "device_b"}
    GRAPH = {"set", "name", "coords", "where", "bbox", "nodes", "links", "groups", "stats", "probe"}
    STATS = {"sites", "links", "radio", "leased", "cores", "trees_depth", "km_total", "bands", "devices", "bridges", "cycles"}

    def check(self, g: dict, item: dict):
        self.assertLessEqual(self.GRAPH, set(g))
        self.assertEqual(self.STATS, set(g["stats"]))
        self.assertTrue(all(set(n) == self.NODE for n in g["nodes"]))
        self.assertTrue(all(set(x) == self.LINK for x in g["links"]))
        ids = [n["id"] for n in g["nodes"]]
        self.assertEqual((len(set(ids)), len(g["links"])), (item["sites"], item["links"]), g["name"])
        self.assertEqual(len({x["id"] for x in g["links"]}), len(g["links"]))
        self.assertTrue(all(x["id"] == f"{x['a']}-{x['b']}" and x["a"] < x["b"] for x in g["links"]))
        self.assertTrue(all(x["type"] in ("radio", "leased") for x in g["links"]))
        w, s, e, n = g["bbox"]
        self.assertTrue(all(w <= x["lon"] <= e and s <= x["lat"] <= n for x in g["nodes"]))
        self.assertNotIn("NaN", json.dumps(g))
        st = g["stats"]
        self.assertEqual(st["radio"] + st["leased"], st["links"])
        self.assertEqual(st["bridges"], sum(x["bridge"] for x in g["links"]))
        self.assertEqual(sum(b["n"] for b in st["bands"]), sum(x["freq_mhz"] is not None for x in g["links"]))

    def test_shipped_topologies(self):
        """All of generator_real and every tenth of the others, from the file alone."""
        for s in topo.catalogue():
            if not s["extra"]:
                for i in s["items"][::1 if s["id"] == "generator_real" else 10]:
                    self.check(topo.graph(s["id"], i["name"]), i)

    def test_without_probe_open_fields_are_null(self):
        g = topo.graph("generator_orig", "resilient__s002_n190")
        self.assertIsNone(g["probe"])
        self.assertTrue(all(n["father"] is None and n["core"] is None and n["depth"] is None for n in g["nodes"]))
        self.assertTrue(all(x["tree"] is None and x["margin_db"] is None and x["acm"] is None for x in g["links"]))
        self.assertIsNone(g["stats"]["trees_depth"])

    def test_biggest_graph_is_fast(self):
        get("topology", set=BIG[0], name=BIG[1])
        t = time.perf_counter()
        code, g = get("topology", set=BIG[0], name=BIG[1])
        s = time.perf_counter() - t
        self.assertEqual((code, len(g["nodes"])), (200, 987))
        self.assertLess(s, 0.3)

    def test_links_written_as_a_and_b_or_only_as_linked_ids(self):
        """The two other ways in which the simulator reads links."""
        t = json.loads((config.SETS / SMALL[0] / f"{SMALL[1]}.json").read_text(encoding="utf-8"))
        want = topo.graph(*SMALL)
        ab = {**t, "links": [{"b": x["from"], "a": x["to"], **{k: v for k, v in x.items() if k not in ("from", "to")}} for x in t["links"]],
              "devices": [{**d, "linked_ids": []} for d in t["devices"]]}
        with tempfile.TemporaryDirectory() as x:
            for n, v in (("ab", ab), ("ids", {**t, "links": []})):
                Path(x, f"{n}.json").write_text(json.dumps(v), encoding="utf-8")
                g = topo._build("s", n, Path(x, f"{n}.json"), None, False)
                self.assertEqual({y["id"] for y in g["links"]}, {y["id"] for y in want["links"]})
                self.assertEqual({y["id"] for y in g["links"] if y["tree"]}, {y["id"] for y in want["links"] if y["tree"]})
                if n == "ab":
                    self.assertEqual(sorted(g["links"], key=lambda y: y["id"]), sorted(want["links"], key=lambda y: y["id"]))
            Path(x, "no.json").write_text("{}")
            with self.assertRaises(config.Bad):
                topo._build("s", "no", Path(x, "no.json"), None, False)

    def test_endless_chain_of_fathers(self):
        """A network can have fathers in a circle; make_cases.Tree alone would not return."""
        t = json.loads((config.SETS / SMALL[0] / f"{SMALL[1]}.json").read_text(encoding="utf-8"))
        d = {x["id"]: x for x in t["devices"]}
        d[12]["father_id"], d[19]["father_id"], d[20]["father_id"] = 19, 12, 4711
        d[1]["father_id"] = 3                                                  # the core: the simulator ignores it
        with tempfile.TemporaryDirectory() as x:
            f = Path(x, "loop.json")
            f.write_text(json.dumps(t), encoding="utf-8")
            out: list = []
            th = threading.Thread(target=lambda: out.append(topo._build("s", "loop", f, None, False)), daemon=True)
            th.start()
            th.join(20)
            self.assertTrue(out, "the graph was not built")
        n = {x["id"]: x for x in out[0]["nodes"]}
        self.assertEqual([n[i]["father"] for i in (1, 12, 19, 20, 21)], [None] * 5)     # 21 hangs below the circle
        self.assertEqual(n[18]["father"], 17)

    def test_bad_input(self):
        for q in ({"set": SMALL[0]}, {"set": "..", "name": "x"}, {"set": SMALL[0], "name": "../generator_orig/index"},
                  {"set": SMALL[0], "name": "nope"}, {"set": "nope", "name": "x"}, {"set": "a\0b", "name": "x"},
                  *({"set": SMALL[0], "name": SMALL[1], "probe": 1, **x} for x in
                    ({"seed": "abc"}, {"seed": "-1"}, {"calib": "nope"}, {"calib": "../x"}, {"model": "x"}, {"realism_skip": "1;rm"}))):
            code, a = get("topology", **q)
            self.assertEqual(code, 400, q)
            self.assertTrue(a["error"])


@unittest.skipUnless(Path(config.BINARY).is_file(), "no simulator in this container")
class Probes(unittest.TestCase):
    @unittest.skipUnless((E2E / "probe").is_dir(), "no experiment e2e")
    def test_same_probe_as_make_cases(self):
        """Seed, calibration and options give the files the runner's own probe left in the experiment."""
        for p in sorted((E2E / "probe").glob("*/*")):
            if not (p / "nodes.csv").is_file():
                continue
            mine = topo.probe(p.parent.name, p.name, **DEFAULT)["dir"]
            for f in ("nodes.csv", "links.csv", "vpn_paths.csv"):
                self.assertEqual((mine / f).read_bytes(), (p / f).read_bytes(), f"{p.name}/{f}")

    def test_filled_fields(self):
        code, g = get("topology", set=SMALL[0], name=SMALL[1], probe=1)
        self.assertEqual(code, 200)
        self.assertEqual(set(g["probe"]) - {"skip"}, {"seed", "calib", "model", "seconds", "cached"})
        self.assertEqual((g["probe"]["seed"], g["probe"]["calib"], g["probe"]["model"]), (912482, "net_a", "realism"))
        self.assertEqual([n["id"] for n in g["nodes"] if n["core"]], [1])
        self.assertTrue(all((n["father"] is None) == n["core"] and n["device_type"] for n in g["nodes"]))
        dep = {n["id"]: n["depth"] for n in g["nodes"]}
        self.assertTrue(all(dep[n["id"]] == dep[n["father"]] + 1 for n in g["nodes"] if not n["core"]))
        self.assertEqual(sum(x["tree"] for x in g["links"]), 69)
        for x in g["links"]:
            filled = [x[k] is not None for k in ("margin_db", "acm", "atpc", "carriers", "bw_mhz", "device_a", "device_b")]
            self.assertTrue(all(filled) if x["type"] == "radio" else not any(filled), x)
            self.assertIsNotNone(x["cap_mbps"])
        self.assertEqual(sum(len(v) for v in g["groups"]["power"].values()), 70)

    def test_cache_and_two_requests_at_once(self):
        runs = []
        real = topo.simulate
        with mock.patch.object(topo, "simulate", lambda *a, **k: (runs.append(1), real(*a, **k))[1]):
            out: list = []
            th = [threading.Thread(target=lambda: out.append(topo.probe(*SMALL, **{**DEFAULT, "seed": 4711}))) for _ in range(4)]
            [t.start() for t in th]
            [t.join() for t in th]
        self.assertEqual((len(runs), sorted(o["cached"] for o in out)), (1, [False, True, True, True]))
        self.assertEqual(len({o["dir"] for o in out}), 1)
        self.assertFalse(list(out[0]["dir"].parent.glob(".run_*")))
        self.assertFalse((out[0]["dir"] / "pm_radio.csv").exists())
        other = topo.probe(*SMALL, **{**DEFAULT, "seed": 4711, "skip": "3.1,2.4"})
        self.assertNotEqual(other["dir"], out[0]["dir"])
        self.assertFalse(other["cached"])
        self.assertEqual(topo.probe(*SMALL, seed=4711, skip="2.4,3.1"), {**other, "cached": True})

    def test_old_probes_go(self):
        with tempfile.TemporaryDirectory() as t:
            for i in range(6):
                d = Path(t, f"p{i}")
                d.mkdir()
                os.utime(d, (time.time() - (i > 0) * 7200 - i,) * 2)
            with mock.patch.object(topo, "PROBES", 3):
                topo._tidy(Path(t, "p0"))
            self.assertEqual(sorted(x.name for x in Path(t).iterdir()), ["p0", "p1", "p2"])

    def test_at_most_three_runs(self):
        now, most, guard = [0], [0], threading.Lock()

        class Run:
            returncode, stdout, stderr = 1, "", "[mw-unified] ERROR: test"

        def fake(*a, **k):
            with guard:
                now[0] += 1
                most[0] = max(most[0], now[0])
            time.sleep(0.05)
            with guard:
                now[0] -= 1
            return Run
        with mock.patch.object(topo.subprocess, "run", fake):
            th = [threading.Thread(target=topo.simulate, args=(Path("t"), Path("c"), 1, Path("o"))) for _ in range(12)]
            [t.start() for t in th]
            [t.join() for t in th]
        self.assertEqual(most[0], 3)

    def test_earlier_model(self):
        _, g = get("topology", set=SMALL[0], name=SMALL[1], probe=1, model="batch2")
        self.assertEqual(g["stats"]["cores"], 9)                     # every site with the role core is a core there
        self.assertTrue(all(x["acm"] is None for x in g["links"]))


@unittest.skipUnless(Path(config.BINARY).is_file(), "no simulator in this container")
class Targets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ans = {s: topo.targets(*SMALL, s, **DEFAULT) for s in topo.registry()}

    def output(self, faults: str = "") -> str:
        with tempfile.TemporaryDirectory() as t:
            rc, text, _ = topo.simulate(topo.topo_path(*SMALL), topo.calibration(*SMALL, "realism")[1], 912482, Path(t, "b"),
                                        faults=faults)
            self.assertEqual(rc, 0, text[-400:])
            return hashlib.md5(b"".join(Path(t, "b", f).read_bytes() for f in ("pm_radio.csv", "pm_eth.csv", "events.csv",
                                                                              "reach.csv"))).hexdigest()

    def test_registry(self):
        r = topo.registry()
        self.assertEqual(len(r), 27)
        self.assertEqual((r["P-1"], r["P-18"], r["N-6"], r["P-14"]), (["link", "carrier"], ["node", "group"], ["group"], ["node"]))

    def test_everything_offered_is_accepted(self):
        for s, a in self.ans.items():
            self.assertEqual(a["scenario"], s)
            par = ":scope=subnet" if s == "P-18" else ""
            spec = [f"{s}:{x}" for x in a["nodes"] + a["links"]] + [f"{s}:g:{x}{par}" for x in a["groups"]]
            self.assertTrue(spec, s)
            r = topo.try_fault(*SMALL, ",".join(f"{x}@3600:7200" for x in spec), **DEFAULT)
            self.assertTrue(r["ok"], f"{s}: {r['message']}")
            self.assertEqual(len(r["truth"]), len(spec))

    def test_left_out_elements(self):
        """Refused by the simulator, or accepted without any change in PM, events and reachability."""
        g = topo.graph(*SMALL, topo.probe(*SMALL, **DEFAULT))
        base = self.output()
        refused = nothing = 0
        for s, a in self.ans.items():
            kinds = topo.registry()[s]
            out = [x["id"] for x in g["links"] if x["id"] not in a["links"]] if "link" in kinds else []
            out += [x["id"] for x in g["nodes"] if x["id"] not in a["nodes"]] if "node" in kinds else []
            if not out or s == "N-5":                            # N-5: the simulator takes every link, the scenario needs the tree
                continue
            self.assertTrue(any("left out" in n for n in a["notes"]), s)
            r = topo.try_fault(*SMALL, f"{s}:{out[0]}@3600:7200", **DEFAULT)
            if r["ok"]:
                self.assertEqual(self.output(f"{s}:{out[0]}@100:800"), base, f"{s}:{out[0]}")
                nothing += 1
            else:
                refused += 1
        self.assertEqual((refused, nothing), (6, 8))

    def test_preferred_is_part_of_the_offer(self):
        for s, a in self.ans.items():
            for k, v in a["preferred"].items():
                self.assertLessEqual(set(v), set(a[k]), s)
            self.assertTrue(any(n.startswith("Automatic placement") for n in a["notes"]), s)

    @unittest.skipUnless((E2E / "cases_manifest.json").is_file(), "no experiment e2e")
    def test_targets_of_the_runner_are_preferred(self):
        """What make_cases.py picked for e2e must be among the preferred targets of the same topology."""
        n = 0
        for key, m in config.load_json(E2E / "cases_manifest.json")["topologies"].items():
            for s, p in m["picked"].items():
                a = topo.targets(*key.split("/"), s, **DEFAULT)
                tgt = topo.MC.split_target(p["target"])[0]
                lk = "-".join(sorted(tgt.split("-"), key=int))
                flat = {r["link_id"] for r in rows(topo.probe(*key.split("/"), **DEFAULT)["dir"] / "links.csv")
                        if s == "P-29" and r["planned_max_profile"] == "0"}
                self.assertIn(lk, a["links"] if lk in flat else a["preferred"]["links"], f"{key} {s}")
                if s in ("P-17", "P-29"):
                    lk = "-".join(sorted(tgt.split("-"), key=int))
                    self.assertEqual(a["write_as"].get(lk, lk), tgt)
                n += 1
        self.assertEqual(n, 8)

    def test_switching_needs_a_profile(self):
        """R-29 on a link whose highest ACM profile is 0 changes nothing in alarms and PM, so it is not preferred."""
        a, flat = self.ans["P-29"], "18-28"
        self.assertIn(flat, a["links"])
        self.assertNotIn(flat, a["preferred"]["links"])
        self.assertTrue(any("0 as their highest ACM profile" in n for n in a["notes"]), a["notes"])

    def test_steps_that_are_off(self):
        for q in ({"model": "batch2"}, {"realism_skip": "C1"}):
            code, a = get("topology/targets", set=SMALL[0], name=SMALL[1], scenario="P-26", **q)
            self.assertEqual((code, a["nodes"], a["links"]), (200, [], []))
            self.assertIn("realism step C1", a["notes"][0])

    def test_bad_input(self):
        for q in ({"scenario": "P-8"}, {"scenario": "BASE"}, {}, {"scenario": "P-14", "p14_kind": "x"}):
            self.assertEqual(get("topology/targets", set=SMALL[0], name=SMALL[1], **q)[0], 400, q)


@unittest.skipUnless(Path(config.BINARY).is_file(), "no simulator in this container")
class TryFault(unittest.TestCase):
    def ask(self, faults, **k):
        return get("topology/try-fault", {"set": SMALL[0], "name": SMALL[1], "faults": faults, **k})

    @unittest.skipUnless((E2E / "cases.csv").is_file(), "no experiment e2e")
    def test_same_truth_as_the_full_runs(self):
        """Roots and affected elements of the 15-minute check are those of the 24-hour cases of e2e."""
        n = 0
        for r in rows(E2E / "cases.csv"):
            if r["faults"]:
                a = get("topology/try-fault", {"set": r["set"], "name": r["topo"], "faults": r["faults"], "seed": r["seed"],
                                               "calib": r["calib_pop"]})[1]
                want = topo.truth_rows(E2E / "cases" / r["case_id"] / "truth.json")
                self.assertEqual(len(want), 1)
                self.assertEqual({**a["truth"][0], "params": 0, "notes": 0}, {**want[0], "params": 0, "notes": 0}, r["case_id"])
                n += 1
        self.assertEqual(n, 8)

    def test_forms_of_the_request(self):
        code, a = self.ask([{"id": "P-2", "target": 10, "params": {"silent": False, "dur_s": ""}, "t0": 3600, "t1": 7200}])
        self.assertEqual((code, a["ok"], a["truth"][0]["spec"]), (200, True, "P-2:10:silent=false@3600:7200"))
        _, a = self.ask("P-17:37-18@50400, P-16:10-11:drift=ramp@3600:7200")
        self.assertEqual([(t["label"], t["t0"], t["t1"]) for t in a["truth"]], [("R-17", 50400, None), ("R-16", 3600, None)])
        self.assertEqual(set(a), {"ok", "rc", "message", "seconds", "truth"})

    def test_refusals_carry_the_words_of_the_simulator(self):
        for f, k, want in (("P-1:11-99@50400:61200", {}, "fault 'P-1:11-99@50400:61200': unknown NE in '11-99'"),
                           ("P-1:11-12", {}, "missing @t0"), ("P-1:11-12@x", {}, "bad time"),
                           ("P-1:11-12@7200:3600", {}, "t1 must be > t0"), ("P-1:10@1:2", {}, "target kind not allowed"),
                           ("P-1:11-12:depth=3@1:2", {}, "unknown param 'depth' for P-1"),
                           ("P-26:11-12@1:2", {"model": "batch2"}, "legacy"), ("P-26:11-12@1:2", {"realism_skip": "C1"}, "C1"),
                           ("BG:1@1:2", {}, "BG is not injected"), ("P-6:10-11@1:2", {}, "link is a bridge")):
            code, a = self.ask(f, **k)
            self.assertEqual((code, a["ok"], a["truth"]), (200, False, []), f)
            self.assertIn(want, a["message"])

    def test_bad_input(self):
        for f in ("", None, "P-1:11-12@1:2; rm -rf $(x)", "P-1:11-12@1:2\n--legacy=1", [{"id": "P-1"}], ["x"], "x" * 20001):
            self.assertEqual(self.ask(f)[0], 400, str(f)[:40])
        self.assertEqual(get("topology/try-fault", {"set": "../x", "name": "y", "faults": "P-2:1@1"})[0], 400)
        for k, v in (("vpnShare", 7), ("tcpShare", -1), ("pktSize", 99999), ("vpnPolicy", "x"), ("topo", "x"), ("vpnShare", "a b")):
            code, a = self.ask("P-2:10@1:2", sim_flags={k: v})
            self.assertEqual(code, 400, (k, v))
        self.assertEqual(topo.sim_flags({"vpnShare": 0.2, "vpnExtra": False, "pktSize": None}), ("--vpnShare=0.2", "--vpnExtra=0"))


if __name__ == "__main__":
    unittest.main()
