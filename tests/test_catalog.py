"""The catalogue (mwdash/catalog.py, catalog/arguments.json) against the shipped sources and the real simulator.

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p test_catalog.py

The comparison of tools/check_catalog.py runs in any container.  The tool itself is started too where tools is
mounted beside tests/ (-v <repository>/tools:/opt/mwu/tools:ro).  The simulator tests take about one minute; with MWU_SLOW=1
every scenario is also simulated for three hours and its alarms are compared with the catalogue.
"""
import copy
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.environ.get("MWU_APP") or str(Path(__file__).resolve().parent.parent / "app"))
from mwdash import catalog, config, http  # noqa: E402

TOOL = Path(__file__).resolve().parent.parent / "tools/check_catalog.py"
ARG_TYPES = {"number", "int", "enum", "bool", "text", "datetime", "list"}
WHERE = {"cases", "simulator", "runner", "translator", "algorithm", "dashboard"}
GROUPS = {"one-element", "site", "silent", "network-wide", "traffic/control", "no-fault"}
#: settings of the experiment (DESIGN.md 4.3) that must exist under exactly these keys
KEYS = {"sim_hours", "start_epoch", "background", "seed", "seeds", "calib", "fault_t0", "fault_t1", "win_start_utc", "win_hours",
        "win_baseline_hours", "rate_scale", "vpnShare", "vpnMinHops", "vpnExtra", "vpnPolicy", "tcpShare", "pktSize", "emit1s",
        "realism55ForcedBer", "model", "fidelity", "realism_skip", "p14_kind", "orig_layer", "keep_insight", "validate", "jobs",
        "timeout_min"}


def words(x):
    """All texts of a JSON value."""
    return [x] if isinstance(x, str) else [t for v in (x.values() if isinstance(x, dict) else x) for t in words(v)] \
        if isinstance(x, (dict, list)) else []


class File(unittest.TestCase):
    """arguments.json agrees with the sources, and a mistake in it is found."""

    def test_no_differences(self):
        bad, accepted = catalog.differences()
        self.assertEqual(bad, [])
        self.assertTrue(accepted and all(len(x) > 20 for x in accepted))

    @unittest.skipUnless(TOOL.is_file(), "tools is not mounted beside tests/")
    def test_tool(self):
        p = subprocess.run([sys.executable, "-B", str(TOOL)], capture_output=True, text=True,
                           env={**os.environ, "MWU_CODE": str(config.CODE)})
        self.assertEqual((p.returncode, p.stderr), (0, ""), p.stdout)
        self.assertIn("\n0 differences", p.stdout)

    def test_finds_mistakes(self):
        def arg(f, key):
            return next(a for g in f["groups"] for a in g["args"] if a["key"] == key)

        def drop(f, key):
            for g in f["groups"]:
                g["args"] = [a for a in g["args"] if a["key"] != key]
        step = {"id": "99.1", "title": "x", "where": "simulator", "round": "X"}
        mistakes = [
            (lambda f: drop(f, "vpnShare"), "mw-unified.cc: vpnShare is neither an argument nor in fixed"),
            (lambda f: drop(f, "tau"), "Magneton: option tau is missing"),
            (lambda f: arg(f, "sim_hours").update(default=12), "sim_hours: default 12, but make_cases.py SIM_HOURS says 24.0"),
            (lambda f: arg(f, "background").update(default=0), "make_cases.py row background says 1"),
            (lambda f: arg(f, "tau").update(default=0.4), "run_case.py MAGNETON_OPTS.tau says 0.5"),
            (lambda f: arg(f, "max_ranked").update(default=100), "magneton.py Magneton.MAX_RANKED says 200"),
            (lambda f: arg(f, "validate").update(default="warn"), "run_case.py --validate says 'fail'"),
            (lambda f: arg(f, "seed").update(source="make_cases.py no_such()"), "does not exist"),
            (lambda f: arg(f, "vpnShare").update(flag="--vpnSharr"), "no program has the option --vpnSharr"),
            (lambda f: arg(f, "validate").update(flag="MWU_VALID"), "environment: MWU_VALID does not exist"),
            (lambda f: arg(f, "jobs").update(why=None), "jobs = None, chosen by the dashboard: None"),
            (lambda f: arg(f, "tau").update(only_if={"conflict_gate": ["treshold"]}), "only_if names conflict_gate = treshold"),
            (lambda f: arg(f, "win_hours").update(min=7), "win_hours: the default 6 is outside 7"),
            (lambda f: f["groups"][0]["args"].append(dict(arg(f, "seed"))), "uses a key twice"),
            (lambda f: f["fixed"]["launch.py"].pop("nice"), "launch.py: nice is neither"),
            (lambda f: f["fixed"]["launch.py"].update(nicer="x"), "launch.py: nicer does not exist"),
            (lambda f: f["calibrations"][1].update(writer_style="net_a"), "calibration net_b: make_cases.py uses another"),
            (lambda f: f["scenarios"].pop("P-28"), "scenario P-28 is missing"),
            (lambda f: f["scenarios"].update({"P-99": f["scenarios"]["P-1"]}), "scenario P-99 is missing or unknown"),
            (lambda f: f["scenarios"]["P-1"]["params"].pop("ramp_s"), "P-1: parameter ramp_s is missing"),
            (lambda f: f["scenarios"]["P-1"]["params"]["depth_db"].update(max=30), "P-1 depth_db: the default 40 is outside"),
            (lambda f: f["scenarios"]["P-17"]["params"]["mode"]["choices"].pop(), "P-17 mode: type, help or choices"),
            (lambda f: f["scenarios"]["P-13"]["signature"].append("Radio los of frame"), "P-13: alarm 'Radio los of frame'"),
            (lambda f: f["scenarios"]["P-13"]["signature"].pop(0), "P-13: alarm 'System Synchronization Reference in"),
            (lambda f: (f["scenarios"]["P-13"]["signature"].append("No such alarm"),
                        f["scenarios"]["P-13"].update(added={"No such alarm": "x"})), "P-13: alarm 'No such alarm' is missing"),
            (lambda f: f["scenarios"]["P-1"].pop("left_out"), "P-1: alarm 'Radio excessive BER' is missing"),
            (lambda f: f["scenarios"]["P-5"].update(group="site"), "are ('site', False), but the sources say ('silent', False)"),
            (lambda f: f["scenarios"]["P-26"].update(needs_realism=False), "are ('traffic/control', False), but"),
            (lambda f: f["realism_steps"].pop(10), "realism step 2.1 has no title"),
            (lambda f: f["realism_steps"].append(step), "realism step 99.1 is not in this build")]
        for change, text in mistakes:
            f = copy.deepcopy(catalog.texts())
            change(f)
            with self.subTest(text), mock.patch.object(catalog, "texts", return_value=f):
                self.assertTrue([x for x in catalog.differences()[0] if text in x], catalog.differences()[0])

    def test_texts(self):
        f = catalog.texts()
        dashes = chr(0x2013) + chr(0x2014)
        self.assertFalse([t for t in words(f) if t != t.strip() or "  " in t or set(dashes) & set(t)])
        helps = [(a["key"], a["help"]) for g in f["groups"] for a in g["args"]] \
            + [(f"{i} {k}", p["help"]) for i, s in f["scenarios"].items() for k, p in s["params"].items()]
        for k, t in helps + [(i, s["mechanism"]) for i, s in f["scenarios"].items()]:
            with self.subTest(k):
                self.assertTrue(t.endswith(".") and len(t) < 400 and len(re.findall(r"\.(?:\s|$)", t)) <= 3, t)
        for i, s in f["scenarios"].items():
            self.assertTrue(s["title"] and s["target_rule"] and s["root_rule"] and (s["signature"] or s["signature_note"]), i)
            self.assertRegex(s["target_rule"], r"By hand: |by hand: ")       # the setup page splits the rule there


class Answers(unittest.TestCase):
    """GET meta, sysinfo and docs as DESIGN.md 4.1 describes them."""

    @classmethod
    def setUpClass(cls):
        cls.m = json.loads(json.dumps(catalog.meta()))

    def test_meta(self):
        m = self.m
        self.assertLessEqual({"build", "host", "binary_ok", "default_skip", "calibrations", "scenarios", "arguments", "realism_steps",
                              "active_algorithm", "ns3_log_components", "ns3_log_all_only"}, set(m))
        self.assertEqual(m["ns3_log_all_only"], config.load_json(catalog.IMAGE_INFO).get("log_all_only") or [])
        self.assertLessEqual(set(m["ns3_log_all_only"]), set(m["ns3_log_components"]))
        self.assertNotIn("log_all_only", m["build"])
        self.assertLessEqual({"simulator", "source_md5", "ns3", "profile", "trace", "debug_binary"}, set(m["build"]))
        self.assertEqual(m["catalog_differences"], [])
        self.assertEqual(m["build"]["source_md5"], config.md5_file(catalog.SIM))
        self.assertIsInstance(m["active_algorithm"], str)
        for c in m["calibrations"]:
            self.assertTrue((config.CODE / c["file"]).is_file() and c["note"] and c["writer_style"])

    def test_arguments(self):
        args = [a for g in self.m["arguments"] for a in g["args"]]
        self.assertFalse(KEYS - {a["key"] for a in args})
        paths = [a["path"] for a in args]
        self.assertEqual(len(paths), len(set(paths)))
        for a in args:
            with self.subTest(a["key"]):
                self.assertLessEqual(set(catalog.ARG), set(a))
                self.assertIn(a["type"], ARG_TYPES)
                self.assertIn(a["where"], WHERE)
                self.assertTrue(a["type"] != "enum" or a["default"] in [c["value"] for c in a["choices"]])
                self.assertTrue(all(isinstance(v, list) for v in a["only_if"].values()))
        by = {a["key"]: a for a in args}
        self.assertEqual((by["jobs"]["max"], by["jobs"]["default"]), (config.cpus(), max(1, config.cpus() // 2)))
        self.assertIn("net_a", [c["value"] for c in by["calib"]["choices"]])
        self.assertEqual(by["calib"]["default"], None)

    def test_scenarios(self):
        self.assertEqual([s["id"] for s in self.m["scenarios"]], [s["id"] for s in catalog.simulator()["scenarios"]])
        self.assertEqual(len(self.m["scenarios"]), 27)
        for s in self.m["scenarios"]:
            with self.subTest(s["id"]):
                self.assertIn(s["group"], GROUPS)
                self.assertEqual(s["label"], s["id"].replace("P-", "R-"))
                self.assertTrue(set(s["targets"]) <= {"node", "link", "carrier", "group"} and s["targets"])
                self.assertEqual(len(s["signature"]), len(s["signature_keys"]))
                self.assertNotIn(None, s["signature_keys"])
                for p in s["params"]:
                    self.assertIn(p["type"], {"number", "enum", "bool", "text"})
                    self.assertTrue(p["help"] and (p["type"] != "number" or p["min"] < p["max"]), p["name"])
                    self.assertTrue(p["type"] != "enum" or p["default"] in [c["value"] for c in p["choices"]], p["name"])
        p1 = self.m["scenarios"][0]
        self.assertEqual([(p["name"], p["default"], p["unit"]) for p in p1["params"]],
                         [("depth_db", 40, "dB"), ("ramp_s", 120, "s")])

    def test_steps(self):
        st, sim = {s["id"]: s for s in self.m["realism_steps"]}, catalog.simulator()
        self.assertTrue(set(sim["steps"]) <= set(st) and all(s["title"] and s["where"] and s["round"] for s in st.values()))
        self.assertEqual(sorted(i for i, s in st.items() if not s["default_on"]), sorted(sim["default_skip"].split(",")))
        self.assertEqual({i for i in sim["steps"] if not st[i]["switchable"]}, set(sim["fixed"]))
        ids = [s["id"] for s in self.m["realism_steps"]]
        self.assertLess(ids.index("2.9"), ids.index("2.10"))

    def docs(self, **q):
        return catalog.docs(http.Req("GET", "/api/docs", {}, q, None))

    def test_docs(self):
        for s in self.m["scenarios"]:
            for i in {s["id"], s["label"]}:
                self.assertTrue(self.docs(page="scenarios", id=i)["text"].startswith("### " + s["label"]), i)
        for s in catalog.simulator()["steps"]:
            self.assertIn("| Id | What | Where | Switch | Round |", self.docs(page="realism", id=s)["text"], s)
        self.assertIn("| 6.6-6.9 |", self.docs(page="realism", id="6.8")["text"])
        self.assertNotIn("| 2.1 |", self.docs(page="realism", id="2.10")["text"])
        whole = self.docs(page="algorithms")
        self.assertEqual(whole["text"], "\n".join((config.CODE / whole["file"]).read_text(encoding="utf-8").splitlines()))
        self.assertTrue(all(self.docs(page="algorithms", id=x["id"])["text"] for x in whole["sections"]))
        for q in ({}, {"page": "../x"}, {"page": "scenarios", "id": "R-99"}, {"page": "realism", "id": "../../etc/passwd"}):
            with self.assertRaises(config.Bad):
                self.docs(**q)

    def test_documents_of_the_dashboard(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, MWU_DOCS=t):
            with self.assertRaises(config.Bad):
                self.docs(page="guide")
            Path(t, "README.md").write_text("# Guide\n\n## 1. Start\n\nText.\n\n## 2. Next\n", encoding="utf-8")
            Path(t, "DESIGN.md").write_text("# Design\n\n### 4.1 Catalogue (`catalog.py`)\n", encoding="utf-8")
            a = self.docs(page="guide")
            self.assertEqual((a["title"], a["root"], a["file"]), ("Guide", None, "docs/README.md"))
            self.assertEqual([s["id"] for s in a["sections"]], ["guide", "1", "2"])
            self.assertEqual(self.docs(page="guide", id="1")["text"], "## 1. Start\n\nText.")
            self.assertEqual(self.docs(page="design", id="4.1")["title"], "4.1 Catalogue (catalog.py)")

    @unittest.skipUnless(Path("/proc/meminfo").exists(), "no /proc on this machine")
    def test_sysinfo(self):
        a, b = catalog.sysinfo(), catalog.sysinfo()
        kb = int(re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())[1])
        self.assertEqual((a["mem_total"], a["cpus"]), (min(kb * 1024, config.memory()[0]), config.cpus()))
        self.assertTrue(0 <= b["cpu"] <= 1 and 0 < b["mem_available"] <= b["mem_total"] and 0 < b["disk_free"] <= b["disk_total"])

    def test_limits_of_the_container(self):
        """MWU_CPUS and MWU_MEMORY of the compose file arrive as limits of the control group."""
        files = {"cpu.max": "250000 100000", "memory.max": "1000000000", "memory.current": "400000000",
                 "memory.stat": "inactive_file 100000000"}
        with mock.patch.object(config, "_cgroup", lambda n: files.get(n, "")), mock.patch("os.cpu_count", lambda: 8):
            self.assertEqual(config.cpus(), 3)
            total, free = config.memory()
            self.assertEqual(total, 1000000000)
            self.assertLessEqual(free, 700000000)
            files.update({"cpu.max": "max 100000", "memory.max": "max"})
            self.assertEqual(config.cpus(), 8)
            self.assertGreater(config.memory()[0], 1000000000)

    def test_http(self):
        srv = http.Server(("127.0.0.1", 0), http.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/"
        try:
            for path in ("meta", "sysinfo", "docs?page=realism&id=C3"):
                with urllib.request.urlopen(url + path, timeout=60) as r:
                    self.assertEqual((r.status, r.headers["Content-Type"]), (200, "application/json"))
                    self.assertTrue(json.load(r))
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(url + "docs?page=scenarios&id=R-99", timeout=60)
            self.assertEqual(e.exception.code, 400)
            self.assertIn("R-99", json.load(e.exception)["error"])
        finally:
            srv.shutdown()
            srv.server_close()


class OtherImage(unittest.TestCase):
    """What a newer image brings appears by itself: build facts, Magneton versions, scenarios, options and steps."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def arg(self, key):
        return next(a for g in catalog.arguments() for a in g["args"] if a["key"] == key)

    def test_image_info(self):
        info, prog = self.d / "image_info.json", self.d / "mw-unified-debug"
        info.write_text(json.dumps({"trace": True, "debug_binary": True, "ns3": "3.45", "profile": "optimized",
                                    "log_components": ["TcpSocketBase", "Ipv4GlobalRouting"]}))
        with mock.patch.object(catalog, "IMAGE_INFO", info), mock.patch.object(config, "BINARY_DEBUG", str(prog)):
            m = catalog.meta()
            self.assertEqual((m["build"]["trace"], m["build"]["profile"], m["build"]["debug_binary"]), (True, "optimized", False))
            self.assertEqual(m["ns3_log_components"], ["TcpSocketBase", "Ipv4GlobalRouting"])
            self.assertTrue(self.arg("ns3_log_on")["unavailable"])      # announced, but the program is not there
            prog.write_text("x")
            prog.chmod(0o755)
            self.assertTrue(catalog.build()["debug_binary"])
            self.assertIsNone(self.arg("ns3_log_on")["unavailable"])
        with mock.patch.object(catalog, "IMAGE_INFO", self.d / "none.json"):
            b = catalog.build()
            self.assertEqual((b["trace"], b["debug_binary"], b["log_components"]), (False, False, []))

    def test_active_algorithm(self):
        with mock.patch.object(config, "ALGOS", self.d):
            self.assertEqual(catalog.active_algorithm(), "builtin")
            (self.d / "active.json").write_text('{"version": "mine"}')
            self.assertEqual(catalog.active_algorithm(), "builtin")         # the folder is gone
            (self.d / "mine").mkdir()
            (self.d / "mine/meta.json").write_text("{}")
            self.assertEqual(catalog.active_algorithm(), "mine")
            self.assertEqual([c["value"] for c in self.arg("algorithm_version")["choices"]], ["builtin", "mine"])
            (self.d / "active.json").write_text('{"version": "../x"}')
            self.assertEqual(catalog.active_algorithm(), "builtin")

    def test_new_source(self):
        src = catalog.SIM.read_text(encoding="utf-8")
        fault = '{"P-30", TK_NODE | TK_LINK, {{"x_db", "3", ""}, {"how", "a", "a|b"}, {"on", "true", "true|false"}}, "a new fault"},'
        for a, b in ((r"    return reg;", f"    {fault}\n    return reg;"),
                     (r'    cmd.AddValue("topo"', '    cmd.AddValue("newShare", "a new share", cfg.newShare);\n    cmd.AddValue("topo"'),
                     (r"    int emit1s = 0;", "    int emit1s = 0;\n    double newShare = 0.25;"),
                     (r'",\"10.10\""', r'",\"10.10\",\"11.1\""'),
                     (r'kRealismDefaultSkip = "7.4,7.6"', 'kRealismDefaultSkip = "7.6"')):
            self.assertEqual(src.count(a), 1, a)
            src = src.replace(a, b)
        (self.d / "mw-unified.cc").write_text(src, encoding="utf-8")
        with mock.patch.object(catalog, "SIM", self.d / "mw-unified.cc"):
            s = catalog.scenarios()[-1]
            self.assertEqual((s["id"], s["title"], s["targets"], s["group"]), ("P-30", "a new fault", ["node", "link"], None))
            self.assertEqual([(p["name"], p["type"], p["default"], [c["value"] for c in p["choices"]]) for p in s["params"]],
                             [("x_db", "number", 3, []), ("how", "enum", "a", ["a", "b"]), ("on", "bool", "true", [])])
            a = self.arg("newShare")
            self.assertEqual((a["type"], a["default"], a["help"], a["path"]), ("number", 0.25, "a new share", "sim_flags.newShare"))
            st = {x["id"]: x for x in catalog.steps()}
            self.assertEqual((st["11.1"]["switchable"], st["7.4"]["default_on"], st["7.6"]["default_on"]), (True, True, False))
            bad = catalog.differences()[0]
            self.assertEqual(len(bad), 3, bad)
            self.assertTrue("newShare" in bad[0] and "P-30" in bad[1] and "11.1" in bad[2], bad)

    def test_damaged_file(self):
        (self.d / "arguments.json").write_text('{"groups": [')
        with mock.patch.object(catalog, "TEXTS", self.d / "arguments.json"), self.assertRaises(config.Bad) as e:
            catalog.meta()
        self.assertIn("correct the file", str(e.exception))


@unittest.skipUnless(os.access(config.BINARY, os.X_OK), "this machine has no simulator program")
class Simulator(unittest.TestCase):
    """The catalogue's defaults, choices and limits, put to the simulator itself."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d, cls.n = Path(cls.tmp.name), 0
        (cls.d / "code").symlink_to(config.CODE)
        env = {**os.environ, "MWU_BINARY": config.BINARY, "MWU_NS3_DIR": config.NS3}
        env.pop("MWU_REALISM_SKIP", None)
        topos = "generator_real/real_s001_n70,generator_real/real_s002_n73,generator_orig_rf/resilient__s002_n190"
        cmd = [sys.executable, "-B", str(config.RUNNER / "make_cases.py"), "--work", str(cls.d), "--realism",
               "--sets", "generator_real,generator_orig_rf", "--topos", topos, "--sample-insight", ""]
        p = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if p.returncode:
            raise AssertionError(p.stdout + p.stderr)
        with open(cls.d / "cases.csv", newline="") as f:
            cls.rows = {r["scenario"]: r for r in reversed(list(csv.DictReader(f)))}       # the first network that has it

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def sim(self, *opts, row=None):
        """(exit code, output) of a 15-minute run."""
        row, type(self).n = row or self.rows["BASE"], self.n + 1
        cmd = [config.BINARY, f"--topo={config.CODE / row['topo_file']}", f"--calib={row['calib_file']}", f"--seed={row['seed']}",
               f"--alarmCatalog={catalog.ALARMS}", "--simHours=0.25", f"--outDir={self.d}/o{self.n}", *opts]
        p = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, "LD_LIBRARY_PATH": f"{config.NS3}/build/lib"})
        return p.returncode, p.stdout + p.stderr

    def test_help(self):
        """The program in the image has the options and defaults of the shipped source."""
        text = subprocess.run([config.BINARY, "--help"], capture_output=True, text=True,
                              env={**os.environ, "LD_LIBRARY_PATH": f"{config.NS3}/build/lib"}).stdout
        said = {m[1]: m[2] for m in re.finditer(r"^    --(\w+): .*?(?:\[([^\[\]]*)\])?$", text.split("\nGeneral Arguments")[0], re.M)}
        opts = catalog.simulator()["options"]
        self.assertEqual(set(said), set(opts))
        for k, o in opts.items():
            if k != "realismSkip":          # set after the struct, from kRealismDefaultSkip
                self.assertEqual(str(o["default"]).removesuffix(".0"), said[k] or "", k)

    def test_options(self):
        """Limits and choices of every simulator option of the form."""
        for a in [a for g in catalog.arguments() for a in g["args"] if str(a["path"]).startswith("sim_flags.")]:
            for v in [c["value"] for c in a["choices"]] or ([0, 1] if a["type"] == "bool" else [a["min"], a["max"]]):
                rc, text = self.sim(f"--{a['key']}={v}", "--background=1")
                self.assertEqual(rc, 0, f"{a['key']}={v}: {text[-300:]}")

    def test_steps(self):
        """Every switchable step can be switched off; a fixed one is refused."""
        st = [s for s in catalog.steps() if s["id"] in catalog.simulator()["steps"]]
        rc, text = self.sim("--background=1", "--realismSkip=" + ",".join(s["id"] for s in st if s["switchable"]))
        self.assertEqual(rc, 0, text[-300:])
        for s in [s for s in st if not s["switchable"]]:
            rc, text = self.sim("--realismSkip=" + s["id"])
            self.assertTrue(rc == 2 and "not switchable" in text, s["id"])

    @unittest.skipUnless(os.environ.get("MWU_SLOW"), "set MWU_SLOW=1 for this comparison of three minutes")
    def test_alarms(self):
        """No scenario raises an alarm that its list of expected alarms lacks (case minus its BASE twin, 3 hours)."""
        rows = [r for r in self.rows.values() if r["topo"] == self.rows["BASE"]["topo"]]

        def run(r):
            out, faults = self.d / ("a_" + r["scenario"]), re.sub(r"@\d+:\d+", "@3600:7200", r["faults"])
            rc, text = self.sim("--simHours=3", "--background=1", f"--outDir={out}", *(["--faults=" + faults] if faults else []), row=r)
            self.assertEqual(rc, 0, text[-300:])
            return Counter((e["alarm_key"], e["ne_id"], e["link_id"], e["raised"]) for e in config.read_csv(out / "events.csv"))
        with ThreadPoolExecutor(4) as pool:
            got = dict(zip([r["scenario"] for r in rows], pool.map(run, rows)))
        for s in [s for s in catalog.scenarios() if s["id"] in got]:
            with self.subTest(s["id"]):
                self.assertLessEqual({k[0] for k in got[s["id"]] - got["BASE"]}, set(s["signature_keys"]))
        print(f"\nalarms of {len(got) - 1} scenarios compared")

    def test_parameters(self):
        """Every choice and both limits of every scenario parameter, at the targets that make_cases.py picked."""
        tried, missing = 0, []
        for s in catalog.scenarios():
            row = self.rows.get(s["id"])
            if row is None:
                missing.append(s["id"])
                continue
            body = row["faults"].split("@")[0].split(":")
            target = ":".join(body[1:3]) if body[1] == "g" else body[1]
            own = {}
            if s["id"] == "P-18":
                nodes = config.read_csv(self.d / "probe" / row["set"] / row["topo"] / "nodes.csv")
                own["group"] = next(n["mgmt_group"] for n in nodes if n["id"] == target) + ";scope=subnet"
            specs = [f"{s['id']}:{target}:{p['name']}={v}@100:800" for p in s["params"] for v in
                     ([own[p["name"]]] if p["name"] in own else [c["value"] for c in p["choices"] if c["value"]]
                      or (["true", "false"] if p["type"] == "bool" else [p["min"], p["max"]]))] or [f"{s['id']}:{target}@100:800"]
            rc, text = self.sim("--faults=" + ",".join(specs), row=row)
            tried += len(specs)
            self.assertEqual(rc, 0, f"{specs}: {text[-400:]}")
        print(f"\n{tried} fault strings accepted; no target on the three networks: {missing or 'none'}")
        self.assertLessEqual(len(missing), 1, missing)


if __name__ == "__main__":
    unittest.main()
