"""mwdash/preflight.py against the simulator, the runner and the finished cases on this machine.

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p test_preflight.py

Commands are compared with what run_case.py wrote into provenance.json, the list of input files with the files that a real case
opens (audit hook), the strength rule of R-1 with the alarms of the simulator, and whole checks run on an experiment of their own
in a data folder of their own.  The finished cases of $MWU_DATA/experiments are only read.  About 3 minutes on a quiet machine.
"""
import contextlib
import io
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

APP = Path(os.environ.get("MWU_APP") or Path(__file__).resolve().parent.parent / "app")
sys.path.insert(0, str(APP))
from mwdash import config  # noqa: E402
from mwdash import experiments as X  # noqa: E402
from mwdash import files  # noqa: E402
from mwdash import preflight as P  # noqa: E402

SET, TOPO = "generator_real", "real_s001_n70"
TMP = None


def setUpModule():
    global TMP
    TMP = Path(tempfile.mkdtemp(prefix="mwdash_preflight_test_"))


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def in_own_data(code: str, *args: str) -> str:
    """Run Python with the app on the path and TMP as the data folder."""
    p = subprocess.run([sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {str(APP)!r})\n{code}", *args], text=True,
                       capture_output=True, env=dict(os.environ, MWU_DATA=str(TMP)), timeout=1200)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    return p.stdout


class Finished(unittest.TestCase):
    """The real cases of this machine."""

    def cases(self):
        for f in sorted(config.EXP.glob("*/cases/*/*/*/*/provenance.json")):
            work = f.parents[5]
            yield work, config.load_json(work / "experiment.json"), config.load_json(f), f.parent

    def test_commands_are_those_of_the_runner(self):
        n = 0
        for work, cfg, prov, d in self.cases():
            with self.subTest(case=prov["case_id"], experiment=work.name):
                self.assertEqual(P.runner_args(work, prov["case"], cfg.get("realism_skip") or ""), prov["sim_cmd"][1:])
                n += 1
        print(f"\n{n} commands compared with provenance.json", file=sys.stderr)
        if not n:
            self.skipTest("no finished case")

    def test_options_are_those_of_sim_wrap(self):
        n = 0
        for work, cfg, prov, d in self.cases():
            b = config.load_json(d / "sim_build.json")
            rows = X.cases_of(work)
            if b and any(r["case_id"] == prov["case_id"] for r in rows):
                e = P.Exp(work)
                e.rows = [r for r in rows if r["case_id"] == prov["case_id"]]
                c = P.commands(e)[0]
                self.assertEqual((c["program"], c["args"][:len(b["options"])]), (b["binary"], b["options"]), prov["case_id"])
                n += 1
        if not n:
            self.skipTest("no case that sim_wrap.py ran")

    def test_the_estimate_uses_the_measured_times(self):
        """The factor per network, calculated here from status.json and launch.py."""
        launch, real = P.runner("launch"), defaultdict(list)
        for work in sorted(config.EXP.iterdir()):
            if (config.load_json(work / "experiment.json").get("ns3_log") or {}).get("on"):
                continue
            for r in X.cases_of(work):
                s = config.load_json(work / "cases" / r["case_id"] / "status.json")
                if s.get("state") == "done":
                    real[(r["topo_file"], r["fidelity"])].append(sum(s["stages_s"].values()) / launch.est_seconds(r))
        if not real:
            self.skipTest("no finished case")
        got = defaultdict(list)
        for r, ratio, _ in P.measured():
            got[(r["topo_file"], r["fidelity"])].append(ratio)
        mid = lambda m: {k: round(statistics.median(v), 6) for k, v in m.items()}  # noqa: E731
        self.assertEqual(mid(got), mid(real))
        work = next(w for w in sorted(config.EXP.iterdir()) if X.cases_of(w))
        e = P.Exp(work)
        e.cfg, e.todo = dict(e.cfg, jobs=2), e.rows
        est, sec = P.estimate(e)
        self.assertEqual(est["seconds_serial"], round(sum(sec.values())))
        self.assertTrue(max(sec.values()) <= est["seconds_wall"] + 1 <= sum(sec.values()) + 2)
        self.assertGreaterEqual(est["seconds_wall"], est["seconds_serial"] // 2)
        self.assertIn("finished case", est["basis"])


class Networks(unittest.TestCase):
    def look(self, devices, links, **meta):
        p = TMP / "t.json"
        p.write_text(json.dumps({"devices": devices, "links": links, "meta": meta}))
        return P.look_at(p)

    def test_a_good_file_of_every_set(self):
        for idx in sorted(config.SETS.glob("*/index.csv")):
            rows = config.read_csv(idx)
            for r in rows[:3] + rows[-1:]:
                t = P.look_at(idx.parent / r["file"])
                self.assertEqual([t[k] for k in ("file", "ids", "links", "coords", "parts")], [[]] * 5, r["file"])
                self.assertIn(f"{r['n_sites']} sites, {r['n_links']} links", t["seen"]["file"])

    def test_every_kind_of_problem(self):
        site = [{"id": i, "lat": 49 + i / 100, "lon": 11} for i in range(1, 6)]
        link = [{"from": 1, "to": 2}, {"a": 2, "b": 3}]
        self.assertEqual(self.look(site[:3], link)["parts"], [])
        self.assertIn("2 sites are cut off: 4, 5", self.look(site, link + [{"from": 4, "to": 5}])["parts"][0])
        self.assertIn("1-9 names a site that does not exist", self.look(site[:3], link + [{"from": 1, "to": 9}])["links"][0])
        self.assertIn("used twice", self.look(site[:3] + site[:1], link)["ids"][0])
        self.assertIn("outside the earth", self.look([dict(site[0], lat=95), *site[1:3]], link)["coords"][0])
        self.assertIn("no position", self.look([{"id": 1}, *site[1:3]], link)["coords"][0])
        self.assertIn("another length", self.look(site[:3], [dict(x, distance_km=50) for x in link])["coords"][0])
        self.assertIn("no usable link", self.look(site[:3], [])["links"][0])
        (TMP / "broken.json").write_text("{")
        self.assertTrue(P.look_at(TMP / "broken.json")["file"])


class Reads(unittest.TestCase):
    def test_inputs_are_the_files_that_a_case_opens(self):
        """One simulated hour through run_case.py; Python's audit hook notes every file below the code and work folders.  The
        checksums of provenance.json are left out: they touch files that no step uses."""
        work = TMP / "reads"
        (work / "tmp").mkdir(parents=True)
        (work / "calib").mkdir()
        (work / "code").symlink_to(config.CODE)
        (work / "sim.sh").write_text(f"#!/bin/sh\necho x >> {work}/started\nexec {config.BINARY} \"$@\"\n")
        (work / "sim.sh").chmod(0o755)
        calib = work / "calib/calib_net_a.runner.json"
        shipped = "unified_sim/calib/calib_net_a.json"
        subprocess.run([sys.executable, str(config.RUNNER / "calib_keys.py"), "--calib", str(config.CODE / shipped),
                        "--catalog", str(P.CATALOG), "--out", str(calib)], check=True, capture_output=True)
        row = {"case_id": f"{SET}/{TOPO}/low/P-01", "set": SET, "topo": TOPO,
               "topo_file": f"unified_sim/topology/sets/{SET}/{TOPO}.json", "n_sites": 70, "n_links": 74, "scenario": "P-1",
               "target": "11-12", "target_why": "", "faults": "P-1:11-12@1800:3000",
               "fidelity": "low", "rate_scale": "", "sim_hours": 1, "start_epoch": 1893888000, "seed": 912482, "background": 1,
               "calib_pop": "net_a", "calib_file": str(calib), "writer_style": "net_a", "fault_t0": 1800, "fault_t1": 3000,
               "win_start_utc": "2030-01-06 00:15", "win_hours": 0.75, "win_baseline_hours": 0.25, "cores": "10.200.0.1",
               "keep_insight": 1}
        X.write_rows(work / "cases.csv", [row])
        (work / "experiment.json").write_text(json.dumps({"version": 2, "name": "reads", "jobs": 1}))
        hook = TMP / "hook.py"
        hook.write_text(f"""
import os, runpy, sys
seen = set()
def note(ev, a):
    if ev == "open" and isinstance(a[0], (str, bytes, os.PathLike)) and not (isinstance(a[1], str) and set(a[1]) & set("wax")):
        p = os.path.realpath(os.fsdecode(a[0]))
        if p.startswith(({str(config.CODE)!r}, {str(work)!r})) and p not in seen:
            seen.add(p)
            fd = os.open({str(TMP / 'opened.txt')!r}, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
            os.write(fd, (p + "\\n").encode()); os.close(fd)
sys.addaudithook(note)
script, sys.argv = sys.argv[1], sys.argv[1:]
sys.path[0] = os.path.dirname(script)
if script.endswith("run_case.py"):
    import run_case
    run_case.provenance = lambda c, cmd: {{}}
    run_case.PY = {str(TMP / 'py')!r}
    raise SystemExit(run_case.main())
runpy.run_path(script, run_name="__main__")
""")
        (TMP / "py").write_text(f"#!/bin/sh\nexec {sys.executable} -B {hook} \"$@\"\n")
        (TMP / "py").chmod(0o755)
        p = subprocess.run([str(TMP / "py"), str(config.RUNNER / "run_case.py"), "--work", str(work), "--case-id", row["case_id"]],
                           env=dict(os.environ, MWU_BINARY=str(work / "sim.sh"), MWU_NS3_DIR=config.NS3), capture_output=True,
                           text=True)
        self.assertEqual(p.returncode, 0, p.stdout[-2000:] + p.stderr[-2000:])
        opened = {x for x in (TMP / "opened.txt").read_text().splitlines()
                  if "/__pycache__/" not in x and not x.startswith((f"{work}/tmp/", f"{work}/cases/"))}
        # the programs and libraries of the image lie outside the folders that the hook notes
        listed = {str((config.CODE if i["root"] == "code" else work) / i["path"]): i for i in P.inputs(P.Exp(work))
                  if i["root"] == "code" or i["root"].startswith("exp:")}
        self.assertEqual(opened - set(listed), set(), "files that a case reads and the list does not name")
        rest = {f for f, i in listed.items() if f not in opened}
        never = {str(work / "sim.sh"), str(work / "experiment.json"), str(calib),            # read by the shell and the simulator
                 *(str(config.CODE / x) for x in ("unified_sim/cc/mw-unified.cc", shipped, row["topo_file"],
                                                  *(f"unified_sim/runner/{p}.py" for p in ("launch", "run_topo", "score"))))}
        self.assertEqual(rest - never, set(), "files of the list that a case does not read")
        for f, i in listed.items():
            self.assertEqual((i["md5"], i["size"]), (config.md5_file(Path(f)), Path(f).stat().st_size), f)


class Strength(unittest.TestCase):
    def test_r1_shows_when_it_exceeds_the_margin(self):
        """The rule of the check against the alarms of the simulator: loss of frame at both ends, or none."""
        from mwdash import topo
        pr = topo.probe(SET, TOPO)
        calib = topo.calibration(SET, TOPO, "realism")[1]
        tree = P.runner("make_cases").Tree(config.read_csv(pr["dir"] / "nodes.csv"), config.read_csv(pr["dir"] / "links.csv"))
        net = P.SimpleNamespace(tree=tree, dir=pr["dir"], atpc=None)
        e = P.SimpleNamespace(cfg={"model": "realism"}, net=lambda x: net)
        row = P.radio_row(tree, "11-12")
        margin = float(row["designed_rsl_dbm"]) - float(row["rx_threshold_dbm"])
        for depth, want, ends in ((margin - 8, "warn", set()), (margin + 2, "warn", None), (margin + 8, "pass", {"11", "12"})):
            t = {"id": "P-1", "target": "11-12", "params": {"depth_db": round(depth, 1)}}
            self.assertEqual(P.strength(e, {"calib_file": str(calib)}, t, P.runner("make_cases"), P.runner("common"))[0], want, depth)
            if ends is None:
                continue
            out = TMP / "r1"
            shutil.rmtree(out, ignore_errors=True)
            rc, text, _ = topo.simulate(topo.topo_path(SET, TOPO), calib, pr["seed"], out,
                                        faults=f"P-1:11-12:depth_db={depth:.1f};ramp_s=30@100:800")
            self.assertEqual(rc, 0, text)
            lof = {r["ne_id"] for r in config.read_csv(out / "events.csv")
                   if r["alarm_key"] == "radio_lof" and r["link_id"] == "11-12"}
            self.assertEqual(lof, ends, f"depth {depth:.1f} dB, margin {margin:.1f} dB")


    def test_what_the_equipment_makes_of_it(self):
        """ATPC, the backup of R-6 and a link without ACM profiles, on links of a real probe."""
        from mwdash import topo
        mc, com, pr = P.runner("make_cases"), P.runner("common"), topo.probe(SET, TOPO)
        tree = mc.Tree(config.read_csv(pr["dir"] / "nodes.csv"), config.read_csv(pr["dir"] / "links.csv"))
        e = P.SimpleNamespace(cfg={"model": "realism"}, net=lambda x: P.SimpleNamespace(tree=tree, dir=pr["dir"], atpc=15.0))

        def ask(fid, target, roots=(), **par):
            return P.strength(e, {}, {"id": fid, "target": target, "params": par, "root_links": list(roots)}, mc, com)
        row = P.radio_row(tree, "1-3")
        self.assertTrue(mc.is_atpc(row))
        for fid, par in (("P-12", {"extra_db": 12}), ("P-16", {"extra_db": 12}), ("P-1", {"depth_db": 12})):
            kind, text = ask(fid, "1-3", **par)
            self.assertEqual(kind, "warn" if fid == "P-1" else "info", text)
            self.assertIn("12 dB on a link with ATPC: the transmitter makes up for the first 15 dB", text)
        self.assertEqual(ask("P-12", "1-3", extra_db=60)[0], "strong")
        self.assertEqual(ask("P-6", "3-5", ("1-3", "3-5"), backup_extra_db=20)[0], "strong")      # 20 + 15 dB, margin 34.1 dB
        kind, text = ask("P-6", "3-5", ("1-3", "3-5"), backup_extra_db=10)
        self.assertEqual((kind, "25 dB (up to 15 dB of ATPC range included)" in text), ("pass", True), text)
        self.assertEqual((ask("P-29", "18-28")[0], ask("P-29", "1-3")[0]), ("warn", "info"))
        # the depth that make_cases.py writes is never too small for its own rule, whatever the rounding
        for r in tree.links:
            if P.margin_of(r) and not mc.is_atpc(r):
                pick = {"P-1": (f"{r['a']}-{r['b']}:depth_db=40", "")}
                depth = mc.size_r1_depth(pick, tree)["depth_db"]
                self.assertEqual(ask("P-1", f"{r['a']}-{r['b']}", depth_db=depth)[0], "pass", (r["link_id"], depth))


class Format(unittest.TestCase):
    def test_fails_like_the_cases(self):
        """The check reports the FAIL lines that run_case.py finds in the case: an IP-10 network with the Network C calibration, and a
        network without any alarm."""
        from mwdash import topo
        for pop, bg, want in (("net_c", 1, "IP10R2"), ("net_b", 0, P.NO_ALARM), ("net_a", 1, "")):
            work = TMP / f"format_{pop}"
            (work / "tmp").mkdir(parents=True)
            (work / "code").symlink_to(config.CODE)
            calib = topo.calibration(SET, TOPO, "realism", pop)[1]
            row = {"case_id": f"{SET}/{TOPO}/low/BASE", "set": SET, "topo": TOPO,
                   "topo_file": f"unified_sim/topology/sets/{SET}/{TOPO}.json", "n_sites": 70, "n_links": 74, "scenario": "BASE",
                   "target": "", "target_why": "", "faults": "", "fidelity": "low", "rate_scale": "", "sim_hours": 1,
                   "start_epoch": 1893888000, "seed": 912482, "background": bg, "calib_pop": pop, "calib_file": str(calib),
                   "writer_style": pop, "fault_t0": "", "fault_t1": "", "win_start_utc": "2030-01-06 00:15", "win_hours": 0.75,
                   "win_baseline_hours": 0.25, "cores": "", "keep_insight": 0}
            X.write_rows(work / "cases.csv", [row])
            (work / "experiment.json").write_text(json.dumps({"version": 2, "name": work.name, "validate": "fail"}))
            subprocess.run([sys.executable, "-B", str(config.RUNNER / "run_case.py"), "--work", str(work), "--case-id", row["case_id"]],
                           env=dict(os.environ, MWU_BINARY=config.BINARY, MWU_NS3_DIR=config.NS3), capture_output=True, timeout=600)
            st = config.load_json(work / "cases" / row["case_id"] / "status.json")
            r = P.Report()
            with contextlib.redirect_stdout(io.StringIO()):
                P.check_format(r, P.Exp(work))
            c, = r.checks
            self.assertEqual((c["status"], st.get("failed_stage")), ("fail", "validate") if want else ("pass", None), (pop, c, st))
            self.assertIn(want, c["evidence"])
            real = [P.plain_fail(s[7:]) for s in st["validate"]["fail"] if "cm_alarm_" not in s]
            self.assertEqual([s for s in real if s not in c["evidence"]], [], pop)


class Ns3Log(unittest.TestCase):
    @unittest.skipUnless(os.access(config.BINARY_DEBUG, os.X_OK), "this image has no ns-3 debug build")
    def test_check_and_commands(self):
        """An experiment with the ns-3 log on: the part "High fidelity" runs to its end, and commands.sh logs as a run does."""
        cfg = {"name": "log", "topos": [f"{SET}/{TOPO}"], "scenarios": ["P-1"], "fidelity": "high", "jobs": 2,
               "ns3_log": {"on": True, "components": "TcpSocketBase=level_info"},
               "args": {"sim_hours": 0.5, "fault_t0": 600, "fault_t1": 1200, "win_start_utc": "2030-01-06 00:15", "win_hours": 0.25,
                        "win_baseline_hours": 0.25}}
        st = json.loads(in_own_data(WholeCheck.MAKE, json.dumps(cfg)).splitlines()[-1])
        self.assertEqual(st["check"]["state"], "done", st)
        c = {x["id"]: x for x in config.load_json(TMP / "experiments/log/preflight.json")["checks"]}
        self.assertEqual([k for k in c if k.startswith("error.")], [])
        self.assertIn("simulated time 00:09 to 00:15: 2 cases", c["high.log"]["evidence"])
        self.assertIn("high.time", c)
        text = in_own_data("from mwdash import preflight as P, config; print(P.shown_script(P.Exp(config.EXP / 'log')))")
        self.assertIn("NS_LOG='TcpSocketBase=level_info|prefix_time|prefix_node'", text)


class WholeCheck(unittest.TestCase):
    MAKE = """
import json, time
from mwdash import experiments as X
X.create(type("R", (), {"body": json.loads(sys.argv[1])})())
while X.WATCHER: time.sleep(.3)
print(json.dumps(X.stages(X.EXP / json.loads(sys.argv[1])["name"])))"""

    @classmethod
    def setUpClass(cls):
        weak = {"id": "P-1", "target": "11-12", "params": {"depth_db": 10}, "t0": 7200, "t1": 9000}
        cfg = {"name": "check", "topos": [f"{SET}/{TOPO}"], "scenarios": ["P-1", "P-5"], "jobs": 2, "sim_flags": {"vpnShare": 0.2},
               "args": {"sim_hours": 3, "fault_t0": 7200, "fault_t1": 9000, "win_start_utc": "2030-01-06 01:30", "win_hours": 1.5,
                        "win_baseline_hours": 1.5},
               "custom_cases": [{"tag": "WEAK", "topo": f"{SET}/{TOPO}", "faults": [weak]}]}
        st = json.loads(in_own_data(cls.MAKE, json.dumps(cfg)).splitlines()[-1])
        assert st["check"]["state"] == "done", st
        cls.d = TMP / "experiments/check"
        cls.first = config.load_json(cls.d / "preflight.json")

    def by_id(self, c):
        return {x["id"]: x for x in c["checks"]}

    def test_1_result(self):
        c = self.first
        ids = self.by_id(c)
        bad = {k: (x["status"], x["evidence"]) for k, x in ids.items()
               if x["status"] in ("warn", "fail") and not k.startswith("host.")}
        self.assertEqual(set(bad), {"fault.strength"}, bad)
        self.assertIn("low/WEAK: R-1 11-12: 10 dB do not exceed the link's margin", ids["fault.strength"]["evidence"])
        self.assertTrue(ids["fault.strength"]["fix"])
        self.assertIn("low/P-05: R-5", ids["fault.silent"]["evidence"])
        self.assertEqual(c["verdict"], "warnings")
        self.assertEqual(sum(c["counts"].values()), len(c["checks"]))
        self.assertEqual(len(set(ids)), len(c["checks"]))
        for x in c["checks"]:
            self.assertEqual(set(x), {"group", "id", "title", "status", "detail", "evidence", "fix"})
        log = (self.d / "logs/stage_check.log").read_text()
        for x in c["checks"]:
            self.assertIn(f"{P.Report.MARK[x['status']]} {x['title']}", log)
        md5 = subprocess.run(["md5sum", config.BINARY], capture_output=True, text=True).stdout.split()[0]
        self.assertIn(md5, ids["sim.binary"]["evidence"])

    def test_2_settings(self):
        s = {x["key"]: x for x in self.first["settings"]}
        known = X.arguments()
        self.assertTrue(known, "catalog/arguments.json is missing")
        for k in ("sim_hours", "vpnShare", "fault_t0", "jobs"):
            self.assertEqual((s[k]["changed"], s[k]["source"]), (True, "form"), s[k])
        self.assertEqual((float(s["sim_hours"]["value"]), s["sim_hours"]["default"], s["sim_hours"]["unit"]), (3.0, 24, "h"))
        self.assertEqual((s["tcpShare"]["changed"], s["tcpShare"]["source"]),
                         (False, "simulator default (mw-unified.cc Config.tcpShare)"))
        self.assertTrue(s["seed"]["source"].startswith("runner rule") and s["calib"]["value"] == "net_a")
        self.assertEqual([s["seed"][k] for k in ("value", "default", "changed")], ["912482", "912482", False])
        self.assertEqual([s["calib"][k] for k in ("default", "changed")], ["net_a", False])
        self.assertEqual([s["realism_skip"][k] for k in ("value", "default", "changed")],
                         ["7.4, 7.6", "7.4, 7.6 (list of this build)", False])
        self.assertEqual([s["win_start_utc"][k] for k in ("value", "default", "changed")],
                         ["2030-01-06 01:30", "2030-01-06 12:00", True])
        e = P.Exp(self.d)
        for own, value, changed in (("2.3,7.4,7.6", "2.3, 7.4, 7.6", True), ("7.6,7.4", "7.6, 7.4", False),
                                    ("2.4,7.4", "2.4, 7.4 (7.6 is on)", True), ("none", "none (7.4 and 7.6 are on)", True)):
            e.cfg = dict(e.cfg, realism_skip=own)
            self.assertEqual(P.effective(e)["realism_skip"][::2], (value, changed))
        e.rows[0]["seed"] = "5"
        self.assertEqual(P.effective(e)["seed"], ("5, 912482", "912482", True))
        self.assertNotIn("rate_scale", s)       # applies to high fidelity only
        self.assertEqual([s["P-1.depth_db"][k] for k in ("value", "default", "changed")], ["40, 10", "40", True])
        self.assertTrue(any(x["source"] == "calibration" for x in self.first["settings"]))
        rc, text = P.execute([config.BINARY, "--PrintHelp"], LD_LIBRARY_PATH=f"{config.NS3}/build/lib")
        self.assertEqual((rc, len(P.options_of(text)) > 15), (0, True), text[-500:])
        for k, v in P.options_of(text).items():      # defaults of the catalogue are those of the program
            if known.get(k, {}).get("where") == "simulator" and v:
                self.assertTrue(P.same(known[k]["default"], v), (k, v))

    def test_3_commands_and_inputs(self):
        for c in self.first["commands"]:
            self.assertEqual((c["program"], c["args"][0]), (config.BINARY, "--vpnShare=0.2"))
        self.assertEqual([c["case_id"].rsplit("/", 1)[1] for c in self.first["commands"]], ["BASE", "P-01", "P-05", "WEAK"])
        roots = {i["root"] for i in self.first["inputs"]}
        self.assertEqual(roots, {"exp:check", "code", "app", "bin", "ns3"})
        for i in self.first["inputs"]:           # every file opens in the viewer (GET view and raw)
            p = (self.d if i["root"] == "exp:check" else files.root_dir(i["root"])) / i["path"]
            self.assertEqual(i["md5"], config.md5_file(p), p)
        # the simulator takes the command as it is (the last case, cut to 15 minutes)
        c = self.first["commands"][0]
        a = [x for x in c["args"] if not x.startswith(("--simHours", "--outDir"))] + ["--simHours=0.25", f"--outDir={TMP / 'cmd'}"]
        rc, text = P.execute([c["program"], *a], LD_LIBRARY_PATH=f"{config.NS3}/build/lib")
        self.assertEqual(rc, 0, text[-500:])

    def test_3b_archive_of_the_inputs(self):
        """GET exp/{name}/inputs: the checksums fit, and commands.sh runs the simulator with the files of the archive."""
        in_own_data("import pathlib, types\nfrom mwdash import preflight\n"
                    "t = preflight.get_inputs(types.SimpleNamespace(p={'name': 'check'}))\n"
                    "d = pathlib.Path(sys.argv[1])\n"
                    "for src, name in t.members:\n    (d / name).parent.mkdir(parents=True, exist_ok=True)\n"
                    "    (d / name).write_bytes(pathlib.Path(src).read_bytes())\n"
                    "for name, text in t.texts:\n    (d / name).write_text(text)\n", str(TMP / "inputs"))
        d = TMP / "inputs"
        p = subprocess.run(["md5sum", "-c", "MD5SUMS.txt"], cwd=d, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout[-500:] + p.stderr[-500:])
        self.assertEqual(len(p.stdout.splitlines()), len(self.first["inputs"]))
        text = (d / "commands.sh").read_text()
        for old in (str(config.CODE), str(self.d), "/opt/mwu/bin"):
            self.assertNotIn(old, text)
        self.assertEqual(text.count("--outDir=out/"), 4)
        (d / "short.sh").write_text(text.split("\n# " + self.first["commands"][1]["case_id"])[0]
                                    .replace("--simHours=3.0", "--simHours=0.25"))
        p = subprocess.run(["sh", str(d / "short.sh")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertTrue((d / f"out/{SET}__{TOPO}__low__BASE/pm_radio.csv").is_file())

    def test_3c_estimate_before_it_exists(self):
        """POST experiments/estimate counts the cases that the stage makes and costs them like the check; it writes nothing."""
        cfg = config.load_json(self.d / "experiment.json")
        ask = ("import io, json, types\nfrom mwdash import preflight\n"
               "print(json.dumps(preflight.post_estimate(types.SimpleNamespace(body=json.loads(sys.argv[1])))))")
        before = sorted(str(p) for p in (TMP / "experiments").glob("*"))
        a = json.loads(in_own_data(ask, json.dumps({k: v for k, v in cfg.items() if k != "name"})).splitlines()[-1])
        self.assertEqual(sorted(str(p) for p in (TMP / "experiments").glob("*")), before)
        self.assertEqual(set(a), {"cases", "networks", "prepare_s", "work_s", "wall_s", "jobs", "disk_mb", "basis", "notes"})
        est = self.first["estimate"]
        self.assertEqual((a["cases"], a["networks"], a["work_s"], a["wall_s"], a["jobs"], a["disk_mb"]), (
            4, 1, est["seconds_serial"], est["seconds_wall"], 2, est["disk_mb"]))
        more = dict(cfg, fidelity="both", args=dict(cfg["args"], seeds=2), sim_flags={"emit1s": 1}, scenarios=["P-1"])
        b = json.loads(in_own_data(ask, json.dumps(more)).splitlines()[-1])
        self.assertEqual(b["cases"], 10)        # BASE and R-1 at both fidelities and the own case, for two seeds
        self.assertGreater(b["disk_mb"], 10 * 70 * 3 * 0.16)
        with self.assertRaises(AssertionError) as err:
            in_own_data(ask, json.dumps(dict(cfg, topos=[])))
        self.assertIn("choose at least one topology", str(err.exception))

    def test_4_everything_that_can_go_wrong(self):
        """An edited list with one mistake per row; the planned truth of changed rows is made again by the check."""
        rows = X.cases_of(self.d)
        base, p1 = rows[0], rows[1]
        new = lambda tag, **k: dict(p1, **{"case_id": p1["case_id"] + tag, "target_why": "edited in the dashboard", **k})  # noqa: E731
        c = json.loads(Path(p1["calib_file"]).read_text())
        c["alarms"]["rate_per_ne_day_by_key"]["no_such_alarm"] = 1.0
        (self.d / "calib/broken.json").write_text(json.dumps(c))
        mistakes = [new("_refused", faults="P-6:11-12@7200:9000"), new("_outside", faults="P-1:11-12@600:1200"),
                    new("_late", faults="P-1:11-12@9000:20000"), new("_before", faults="P-1:11-12@4000:7000"),
                    new("_nobase", seed="5"), new("_calib", calib_file=str(self.d / "calib/broken.json")),
                    new("_odd", start_epoch="1893888100"), new("_window", win_start_utc="2030-01-09 00:00"),
                    new("_nobaseline", win_start_utc="2030-01-06 00:00"), new("_place", faults="P-1:1-5@7200:9000")]
        X.write_rows(self.d / "cases.csv", [base, p1, *mistakes])
        cfg = config.load_json(self.d / "experiment.json")
        config.write_json(self.d / "experiment.json", dict(cfg, jobs=999))
        in_own_data("import runpy; sys.argv = ['preflight', '--work', sys.argv[1]]\n"
                    "runpy.run_module('mwdash.preflight', run_name='__main__')", str(self.d))
        c = config.load_json(self.d / "preflight.json")
        ids = self.by_id(c)
        self.assertEqual(c["verdict"], "blocked")
        for cid, status, text in (("fault.accepted", "fail", "_refused: R-6 (P-6:11-12@7200:9000): P-6 needs an alternative path"),
                                  ("fault.time", "warn", "_late: R-1 02:30 to 05:33"),
                                  ("fault.window", "fail", "_outside: R-1 00:10 to 00:20 is outside"),
                                  ("fault.window", "fail", "_before: R-1 01:06"), ("case.twin", "warn", "_nobase"),
                                  ("cal.net_a", "fail", "no_such_alarm"), ("time.grid", "fail", "2030-01-06 00:01"),
                                  ("time.window", "fail", "2030-01-09 00:00"),
                                  ("time.baseline", "warn", "no simulated time before the window"),
                                  ("host.cpu", "warn", "999 parallel cases"),
                                  ("fault.place", "warn", "_place: R-1 1-5: this target is not offered")):
            hits = [x for x in c["checks"] if x["id"] == cid and text in x["evidence"] + x["detail"]]
            self.assertTrue(hits, (cid, text, ids[cid]["evidence"][:800], ids[cid]["detail"]))
            self.assertEqual(hits[0]["status"], status, cid)
            self.assertTrue(hits[0]["fix"], cid)
        planned = config.load_json(self.d / f"preview/{SET}__{TOPO}.json")
        self.assertIn("alternative path", planned[p1["case_id"] + "_refused"][0]["error"])
        self.assertIsNone(planned[p1["case_id"] + "_refused"][0]["root_nodes"])
        self.assertEqual(planned[p1["case_id"] + "_nobase"][0]["seed"], "5")

    def test_5_no_case_list(self):
        d = TMP / "experiments/empty"
        (d / "logs").mkdir(parents=True)
        (d / "experiment.json").write_text('{"version": 2, "name": "empty"}')
        why = "STOP: own case A: the simulator refuses it"
        (d / "logs/stage_cases.log").write_text(why + "\n")
        with contextlib.redirect_stdout(io.StringIO()):
            c = P.check(d)
        self.assertEqual((c["verdict"], c["estimate"], c["checks"][0]["evidence"]), ("blocked", None, why))


if __name__ == "__main__":
    unittest.main()
