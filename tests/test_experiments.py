"""mwdash/experiments.py, prepare_cases.py and build_dataset.py with the real simulator.

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p test_experiments.py

A server of its own works in a data folder of its own, so the experiments of /data stay as they are.  The expected values come
from the simulator itself (truth.json of finished cases), from runner/make_cases.py and from the files on disk.  About 4 minutes
on a quiet machine, with at most 3 simulations at a time.  The test of version 1 reads $MWU_DATA/experiments/e2e when it exists.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

APP = Path(os.environ.get("MWU_APP") or Path(__file__).resolve().parent.parent / "app")
sys.path.insert(0, str(APP))
from mwdash import config, http  # noqa: E402
from mwdash import experiments as X  # noqa: E402

NET = "generator_real/real_s001_n70"
#: one simulated hour with the fault from 00:30 to 00:50, window 00:15 to 01:00
HOUR = {"sim_hours": 1, "fault_t0": 1800, "fault_t1": 3000, "win_start_utc": "2030-01-06 00:15", "win_hours": 0.75,
        "win_baseline_hours": 0.25}
TMP, SERVER, PORT = None, None, 0


def call(method, path, body=None):
    rq = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/{path}", method=method, headers={"Content-Type": "application/json"},
                                data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(rq, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def get(path):
    code, d = call("GET", path)
    assert code == 200, (path, code, d)
    return d


def post(path, body=None):
    return call("POST", path, body or {})


def serve():
    global SERVER, PORT
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        PORT = s.getsockname()[1]
    SERVER = subprocess.Popen([sys.executable, "-B", str(APP / "server.py"), "--host", "127.0.0.1", "--port", str(PORT)],
                              env=dict(os.environ, MWU_DATA=str(TMP)), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(240):
        try:
            return get("health")
        except OSError:
            time.sleep(0.5)
    raise AssertionError("the server does not answer")


def kill_all():
    """What a restart of the container does: nothing survives."""
    for p in Path("/proc").glob("[0-9]*"):
        try:
            if str(TMP).encode() in (p / "cmdline").read_bytes():
                os.kill(int(p.name), signal.SIGKILL)
        except OSError:
            pass
    SERVER.kill()
    SERVER.wait()


def wait(name, limit=900):
    end = time.time() + limit
    while time.time() < end:
        st = get(f"exp/{name}")["stages"]
        if not any(s["state"] in ("running", "queued") for s in st.values()):
            return st
        time.sleep(0.5)
    raise AssertionError(f"{name} did not end: {st}")


def make(name, **cfg):
    code, d = post("experiments", {"name": name, "topos": [NET], "args": dict(HOUR), "jobs": 3, **cfg})
    assert code == 200, d
    return TMP / "experiments" / name


def setUpModule():
    global TMP
    TMP = Path(tempfile.mkdtemp(prefix="mwdash_exps_test_"))
    serve()


def tearDownModule():
    kill_all()
    shutil.rmtree(TMP, ignore_errors=True)


def own(tag, *faults, topo=NET, **k):
    return {"tag": tag, "topo": topo, "faults": [dict(zip(("id", "target", "params", "t0", "t1"), f)) for f in faults], **k}


class Settings(unittest.TestCase):
    """clean_config() alone: no experiment is made."""

    def bad(self, text, **q):
        with self.assertRaises(config.Bad) as e:
            X.clean_config({"name": "x", "topos": [NET], "scenarios": ["P-1"], **q})
        self.assertIn(text, str(e.exception))

    def test_every_mistake_gets_a_sentence(self):
        for text, q in (("letters, digits", {"name": "a b"}), ("at least one topology", {"topos": []}),
                        ("unknown topology", {"topos": ["x/y"]}), ("bad value", {"topos": ["generator_real/../../etc"]}),
                        ("unknown scenarios: P-99", {"scenarios": ["P-99"]}), ("place a fault of your own", {"scenarios": []}),
                        ("only in the realism model", {"scenarios": ["P-27"], "model": "batch2"}),
                        ("simulation ends at 21600 s", {"args": {"sim_hours": 6}}), ("unknown argument 'foo'", {"args": {"foo": 1}}),
                        ("is not a number", {"args": {"sim_hours": "long"}}), ("a value from", {"args": {"sim_hours": 0.1}}),
                        ("whole number", {"args": {"seed": 1.5}}), ("is not a time", {"args": {"win_start_utc": "noon"}}),
                        ("calibration 'x'", {"args": {"calib": "x"}}), ("different numbers", {"args": {"seeds": [1, 1]}}),
                        ("is not allowed", {"sim_flags": {"outDir": "/tmp/x"}}),
                        ("is not allowed", {"sim_flags": {"vpnShare": "1 --legacy=1"}}),
                        ("is not allowed", {"sim_flags": {"vpnShare": "$(id)"}}), ("fidelity: choose", {"fidelity": "best"}),
                        ("no Magneton version", {"algorithm": {"version": "nope"}}), ("tau", {"algorithm": {"options": {"tau": 9}}}),
                        ("send an object", {"args": 5}), ("send a list", {"custom_cases": "x"}),
                        # ranges and choices of arguments.json count for the API, too
                        ("from 0 to 1", {"sim_flags": {"vpnShare": 7}}), ("from 0 to 1", {"args": {"tcpShare": -1}}),
                        ("from 64 to 1448", {"sim_flags": {"pktSize": 99999}}), ("whole number", {"sim_flags": {"vpnMinHops": 0.5}}),
                        ("leaf or hub", {"sim_flags": {"vpnPolicy": "tree"}}), ("0 or 1", {"sim_flags": {"emit1s": "maybe"}}),
                        ("time limit", {"timeout_min": 10**9}), ("time limit", {"timeout_min": 5}),
                        ("stands alone", {"realism_skip": "none,2.4"}), ("99.9 does not exist", {"realism_skip": ["99.9"]}),
                        ("0.1 is always on", {"realism_skip": "0.1"}),
                        # wrong types
                        ("calibration", {"args": {"calib": ["x"]}}), ("win_start_utc", {"args": {"win_start_utc": 1e30}}),
                        ("not a number", {"args": {"sim_hours": "9" * 400}}), ("as 2030-01-06", {"args": {"start_epoch": [1]}}),
                        ("send an object", {"algorithm": {"options": [1]}}),
                        # ns-3 log period, seconds inside the run
                        ("after its start", {"ns3_log": {"on": True, "components": "A", "from_s": 600, "to_s": 600}}),
                        ("after its start", {"ns3_log": {"on": True, "components": "A", "from_s": 86400}}),
                        ("from 0 to 86400", {"ns3_log": {"on": True, "components": "A", "to_s": 90000}}),
                        ("whole number", {"ns3_log": {"on": True, "components": "A", "from_s": 1.5}})):
            with self.subTest(text=text, q=q):
                self.bad(text, **q)

    def test_mistakes_in_own_cases(self):
        f = ("P-1", "11-12", {}, 50400, 61200)
        for text, c in (("different from BASE", own("P-01", f)), ("different from BASE", own("a b", f)),
                        ("not among the chosen", own("A", f, topo="generator_real/real_s002_n73")),
                        ("at least one fault", own("A")), ("choose a target", own("A", ("P-1", "11;12", {}, 1, 2))),
                        ("has no parameter 'deep'", own("A", ("P-1", "11-12", {"deep": 1}, 1, 2))),
                        ("bad value", own("A", ("P-1", "11-12", {"depth_db": "4,P-2:1@5"}, 1, 2))),
                        ("as an object", own("A", ("P-1", "11-12", ["depth_db"], 1, 2))),
                        ("must be after the start", own("A", ("P-1", "11-12", {}, 9, 5))),
                        ("simulation ends", own("A", ("P-1", "11-12", {}, 90000, None))),
                        ("choose a scenario", own("A", ("BG", "1", {}, 1, 2)))):
            with self.subTest(text=text):
                self.bad(text, custom_cases=[c])

    def test_values_find_their_place(self):
        """args may hold every key of arguments.json; the file says where each one belongs."""
        c = X.clean_config({"name": "x", "topos": [NET], "scenarios": ["P-1", "BASE"], "args": {
            "vpnShare": 0.3, "validate": "warn", "seed": "7", "start_epoch": "2030-01-07 06:00", "win_start_utc": "2030-01-07T18:00",
            "keep_insight": False, "seeds": 3, "background": True, "jobs": 10_000, "calib": ""}, "rate_scale": 500})
        self.assertEqual((c["sim_flags"], c["validate"], c["keep_insight"], c["scenarios"]),
                         ({"vpnShare": "0.3"}, "warn", False, ["P-1"]))
        self.assertEqual(c["args"], {"seed": 7, "start_epoch": 1893996000, "win_start_utc": "2030-01-07 18:00", "seeds": 3,
                                     "background": 1, "rate_scale": 500.0})
        self.assertEqual((c["version"], c["jobs"]), (2, config.cpus()))

    def test_simulator_options_as_text(self):
        for name, v, want in (("vpnShare", 0.2, "0.2"), ("vpnShare", "0", "0"), ("vpnShare", None, ""), ("vpnMinHops", "3.0", "3"),
                              ("emit1s", True, "1"), ("emit1s", "false", "0"), ("vpnPolicy", "hub", "hub")):
            self.assertEqual(X.check_flag(name, v), want)

    def test_without_a_fault(self):
        for q, want in (({"scenarios": ["BASE"]}, ["BASE"]), ({"scenarios": ["BASE", "P-1"]}, ["P-1"]),
                        ({"scenarios": ["BASE"], "custom_cases": [own("A", ("P-2", "39", {}, 50400, 61200))]}, [])):
            self.assertEqual(X.clean_config({"name": "x", "topos": [NET], **q})["scenarios"], want)

    def test_ns3_log_period(self):
        for t0, t1 in ((None, None), (0, None), (None, 600), (300, 600)):
            c = X.clean_config({"name": "x", "topos": [NET], "scenarios": ["P-1"],
                                "ns3_log": {"on": False, "components": "A", "from_s": t0, "to_s": t1}})
            self.assertEqual(c["ns3_log"], {"on": False, "components": "A", "from_s": t0, "to_s": t1})

    def test_the_check_of_settings_writes_nothing(self):
        before = sorted(TMP.rglob("*"))
        X.clean_config({"name": "x", "topos": [NET], "scenarios": ["P-1"]})
        self.assertEqual(sorted(TMP.rglob("*")), before)

    def test_fault_text_and_back(self):
        for text in ("P-1:11-12:depth_db=45;ramp_s=60@50400:57600", "P-2:39:silent=false@100", "N-6:g:all:share=0.1@50400:61200",
                     "P-15:13-38#2:mode=cochannel@0.5:900", "N-4:g:p20@50400:61200"):
            self.assertEqual(X.fault_string(X.parse_fault(text)), text)
        self.assertEqual(X.fault_times("P-1:1-2@300:900,P-2:3@100:400,P-5:1-2@700"), ("100", "900"))

    def test_registry_and_options_come_from_the_source(self):
        reg = X.registry()
        self.assertEqual(len(reg), 27)
        self.assertEqual(reg["P-14"]["params"]["kind"], ("rain", ["rain", "storm", "temp", "mains"]))
        self.assertEqual(reg["P-18"]["targets"], ["node", "group"])
        self.assertEqual(X.sim_options(), {"vpnShare", "vpnMinHops", "vpnExtra", "vpnPolicy", "tcpShare", "pktSize", "emit1s",
                                           "realism55ForcedBer"})       # the list of version 1


class Queue(unittest.TestCase):
    def test_what_a_request_sees_right_after_a_stage_ended(self):
        """In a process of its own without the watcher thread: no idle moment between two stages, and nothing left to write into
        the folder after the trash."""
        code = f"""
import sys, time
sys.path.insert(0, {str(APP)!r})
from mwdash import experiments as X
X._watch = lambda: None
d = X.EXP / "e"; d.mkdir(parents=True); (d / "experiment.json").write_text("{{}}")
py = lambda s: [sys.executable, "-c", s]
X.start(d, "cases", py("pass"), cwd=d, then=[("check", py("import time; time.sleep(2)"), None, d)])
X.PROCS[("e", "cases")].wait()
assert X.running(d) == "check"
X.PROCS[("e", "check")].wait()
assert X.running(d) is None and not X.PROCS
assert [s["state"] for s in X.stages(d).values()] == ["done", "done"]
X.to_trash(d)
assert not d.exists()
"""
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run([sys.executable, "-B", "-c", code], env=dict(os.environ, MWU_DATA=td), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)


def alone(code: str, **env) -> subprocess.CompletedProcess:
    """Run code in a process with a data folder of its own; X is experiments.py, call(fn, body, **path) a request."""
    head = f"""
import errno, json, os, sys, time
from pathlib import Path
sys.path.insert(0, {str(APP)!r})
from mwdash import experiments as X, config
def call(fn, body, **p):
    return fn(type("R", (), {{"body": body, "p": p}})())
"""
    with tempfile.TemporaryDirectory() as td:
        return subprocess.run([sys.executable, "-B", "-c", head + code], env=dict(os.environ, MWU_DATA=td, **env),
                              capture_output=True, text=True)


class FullDisk(unittest.TestCase):
    """The disk is full at the moment when a file is written: nothing is lost and no name stays blocked."""

    def test_a_new_experiment(self):
        p = alone(f"""
q = {{"name": "e", "topos": [{NET!r}], "scenarios": ["P-1"]}}
real = X.write_json
def full(*a, **k): raise OSError(errno.ENOSPC, "No space left on device")
for where in ("write_json", "start"):
    old = getattr(X, where); setattr(X, where, full)
    try:
        call(X.create, q); raise SystemExit("no error")
    except config.Bad as e:
        assert "No space left" in str(e) and "nothing of it is left" in str(e), e
    setattr(X, where, old)
    assert not list(X.EXP.iterdir()), list(X.EXP.iterdir())
(X.EXP / "e").mkdir(parents=True)                     # what earlier versions left behind: a folder without experiment.json
X.start = lambda *a, **k: None
assert call(X.create, q)["ok"] and (X.EXP / "e/experiment.json").is_file()
assert len(list((config.DATA / "trash").iterdir())) == 1
""")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_changed_case_list(self):
        p = alone("""
d = X.EXP / "e"
rows = [dict.fromkeys(("set", "topo", "faults", "sim_hours"), "1") | {"case_id": f"a/b/low/{x}"} for x in "AB"]
for r in rows:
    (d / "cases" / r["case_id"]).mkdir(parents=True)
    (d / "cases" / r["case_id"] / "status.json").write_text('{"state": "done"}')
    (d / "magneton_runs/m1" / r["case_id"]).mkdir(parents=True)
X.write_rows(d / "cases.csv", rows)
X.write_rows(d / "scores.csv", [{"case_id": r["case_id"], "rank": 1} for r in rows])
(d / "scores_summary.json").write_text("{}")
look = lambda: {str(p.relative_to(d)): p.read_bytes() if p.is_file() else None for p in d.rglob("*") if "replaced" not in p.parts}
before = look()
new = [dict(rows[0], sim_hours="2"), rows[1]]
for blocked in (".cases.csv.tmp", ".scores.csv.tmp"):
    (d / blocked).mkdir()
    try:
        X.replace_list(d, new, ["a/b/low/A"]); raise SystemExit("no error")
    except OSError:
        (d / blocked).rmdir()
    assert look() == before, blocked
X.replace_list(d, new, ["a/b/low/A"])
assert [r["sim_hours"] for r in X.cases_of(d)] == ["2", "1"]
assert [r["case_id"] for r in config.read_csv(d / "scores.csv")] == ["a/b/low/B"]
X.replace_list(d, new[:1], ["a/b/low/B"])
assert config.read_csv(d / "scores.csv") == [] and (d / "scores.csv").read_text().startswith("case_id,rank")
assert not (d / "scores_summary.json").exists() and len(list((d / "replaced").glob("a__b__low__?__*/status.json"))) == 2
assert len(list((d / "replaced").glob("*/magneton_runs/m1"))) == 2
""")
        self.assertEqual(p.returncode, 0, p.stderr)


class LeftOvers(unittest.TestCase):
    def test_a_killed_program_and_its_folders(self):
        """launch.py is killed as the out-of-memory killer does it: its cases end too, the reason is named, and the next stage
        starts with an empty tmp folder."""
        p = alone("""
d = X.EXP / "e"; (d / "tmp/magneton_x").mkdir(parents=True); (d / "experiment.json").write_text("{}")
(d / "tmp/a__b__low__C/bundle").mkdir(parents=True); (d / "tmp/a__b__low__C/live.jsonl").write_text("{}")
(d / "tmp/preview_used").mkdir(); (d / "exports").mkdir()
(d / "exports/.e.part").write_text("half"); (d / "exports/e_dataset.tar.gz").write_text("whole")
import subprocess
user = subprocess.Popen(["sh", "-c", "sleep 30; :", str(d / "tmp/preview_used")])
code = f"import subprocess, sys, time; subprocess.Popen(['sh', '-c', 'sleep 60; :', '{d}'], start_new_session=True); print('last words', flush=True); time.sleep(60)"
X.start(d, "run", [sys.executable, "-c", code], cwd=d)
left = [x.name for x in (d / "tmp").iterdir()]
assert sorted(left) == ["a__b__low__C", "preview_used"], left
assert [x.name for x in (d / "exports").iterdir()] == ["e_dataset.tar.gz"]
assert [x.name for x in (d / "tmp/a__b__low__C").iterdir()] == ["live.jsonl"]
user.kill(); user.wait()
while not X.pids_of(d): time.sleep(0.05)
time.sleep(0.5)
X.PROCS[("e", "run")].kill(); X.PROCS[("e", "run")].wait()
st = X.stages(d)["run"]
assert st["state"] == "failed" and st["rc"] == -9, st
assert "signal 9 (Killed)" in st["error"] and "fewer parallel cases" in st["error"] and "last words" in st["error"], st
end = time.time() + 5
while X.pids_of(d):
    assert time.time() < end, "the case goes on"
    time.sleep(0.05)
""")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_nothing_starts_while_a_stop_is_at_work(self):
        """The stop ends every process of the folder, so a stage that starts meanwhile would be ended with the others.  A runner
        that was started by hand is left alone."""
        p = alone("""
import subprocess, threading
d = X.EXP / "e"; d.mkdir(parents=True); (d / "experiment.json").write_text("{}")
(d / "launch.py").write_text("import time; time.sleep(30)")
rq = type("R", (), {"p": {"name": "e"}, "q": {}, "body": {}})()
def refused(word):
    for fn in (lambda: X.start(d, "dataset", ["true"], cwd=d), lambda: X.trash(rq)):
        try:
            fn()
        except X.Bad as e:
            assert word in str(e), e
        else:
            raise AssertionError("not refused")
X.start(d, "run", [sys.executable, "-c", "import signal, time; signal.signal(15, lambda *a: (time.sleep(1), sys.exit())); import sys; time.sleep(30)"], cwd=d)
time.sleep(0.5)
t = threading.Thread(target=X.stop, args=(rq,)); t.start(); time.sleep(0.3)
t.join()
assert X.stages(d)["run"]["state"] == "stopped" and X.STOPPING == []
X.STOPPING.append("e"); refused("is being stopped"); X.STOPPING.clear()
hand = subprocess.Popen([sys.executable, str(d / "launch.py"), "--work", str(d)]); time.sleep(0.3)
refused("started by hand")
assert hand.poll() is None
hand.kill(); hand.wait()
X.start(d, "dataset", ["true"], cwd=d)
""")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_json_files_that_are_no_object(self):
        p = alone("""
d = X.EXP / "e"; d.mkdir(parents=True)
for f in ("experiment.json", "stages.json", "preflight.json", "progress.json", "cases_manifest.json"):
    (d / f).write_text("[1]")
X.write_rows(d / "cases.csv", [{"case_id": "a/b/low/C", "set": "a", "topo": "b", "faults": ""}])
(d / "cases/a/b/low/C").mkdir(parents=True); (d / "cases/a/b/low/C/status.json").write_text("[1]")
rq = type("R", (), {"p": {"name": "e"}, "q": {}})()
assert X.listing(rq)[0]["n_cases"] == 1
assert X.detail(rq)["cases"][0]["state"] == "waiting"
""")
        self.assertEqual(p.returncode, 0, p.stderr)


class SameAsTheRunner(unittest.TestCase):
    def test_parts_give_the_list_of_one_run(self):
        """make_cases.py of the runner, started once for three networks, writes the same rows and the same manifest."""
        nets = [NET, "generator_orig_rf/resilient__s002_n190", "generator_real/real_s002_n73"]
        scen = ["P-1", "P-14", "P-17", "N-1", "P-29"]
        d = make("parts", topos=nets, scenarios=scen, fidelity="both", args={})
        self.assertEqual(wait("parts")["cases"]["state"], "done")
        work = TMP / "serial"
        work.mkdir()
        (work / "code").symlink_to(config.CODE, target_is_directory=True)
        p = subprocess.run([sys.executable, str(config.RUNNER / "make_cases.py"), "--work", str(work), "--sets",
                            "generator_real,generator_orig_rf", "--topos", ",".join(nets), "--scenarios", ",".join(scen), "--realism",
                            "--keep-insight-all", "--high", "generator_real:*,generator_orig_rf:*"], capture_output=True, text=True,
                           env=dict(os.environ, MWU_BINARY=config.BINARY, MWU_NS3_DIR=config.NS3))
        self.assertEqual(p.returncode, 0, p.stderr)
        mine, his = config.read_csv(d / "cases.csv"), config.read_csv(work / "cases.csv")
        for r in his:
            r["calib_file"] = r["calib_file"].replace(str(work), str(d))
        self.assertEqual(sorted(mine, key=lambda r: r["case_id"]), sorted(his, key=lambda r: r["case_id"]))
        a, b = config.load_json(d / "cases_manifest.json"), config.load_json(work / "cases_manifest.json")
        self.assertEqual({k: v for k, v in a.items() if k not in ("cases_csv", "dashboard")},
                         {k: v for k, v in b.items() if k != "cases_csv"})


class CaseList(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = make("list", scenarios=["P-1", "P-14", "N-4"], args={**HOUR, "seeds": 2, "background": 0}, custom_cases=[
            own("TWO", ("P-1", "11-12", {"depth_db": 45}, 1800, 2400), ("P-13", "39", {}, 2000, 3000)),
            own("PACKETS", ("P-2", "39", {"silent": False}, 1800, 3000), fidelity="high")])
        cls.stages = wait("list")
        cls.rows = get("exp/list")["cases"]

    def test_rows(self):
        self.assertEqual({k: v["state"] for k, v in self.stages.items()}, {"cases": "done", "check": "done"}, self.stages)
        ids = {r["case_id"].split("/", 2)[2]: r for r in self.rows}
        low = ["BASE", "P-01", "P-14", "N-04", "TWO"]
        self.assertEqual(set(ids), {f"{f}/{t}{s}" for f, tags in (("low", low), ("high", ["BASE", "PACKETS"])) for t in tags
                                    for s in ("", "_s2")})
        X.writer_styles()       # puts the runner on the path
        import make_cases
        seed = make_cases.topo_seed(*NET.split("/"))
        for t, r in ids.items():
            self.assertEqual(int(r["seed"]), seed + t.endswith("_s2"), t)
            self.assertEqual((r["background"], float(r["sim_hours"]), r["win_start_utc"]), ("0", 1.0, "2030-01-06 00:15"), t)
            self.assertEqual(r["state"], "waiting")
        self.assertEqual(ids["low/TWO"]["faults"], "P-1:11-12:depth_db=45@1800:2400,P-13:39@2000:3000")
        self.assertEqual((ids["low/TWO"]["fault_t0"], ids["low/TWO"]["fault_t1"], ids["low/TWO"]["scenario"]), ("1800", "3000", "P-1"))
        self.assertTrue(ids["low/P-01"]["faults"].endswith("@1800:3000"))
        self.assertEqual(float(ids["high/PACKETS"]["rate_scale"]), 1000)
        for t, r in ids.items():        # the onset input of a BASE case starts where the faults of the others start
            self.assertEqual(r["fault_t0"], "1800", t)
        for r in self.rows:     # every fault case has a BASE row that differs in the fault only
            same = ("topo_file", "seed", "calib_file", "fidelity", "sim_hours")
            twin = [b for b in self.rows if not b["faults"] and all(b[k] == r[k] for k in same)]
            self.assertEqual(len(twin), 1, r["case_id"])

    def test_planned_truth_is_what_the_simulator_says(self):
        """A run of 15 minutes of our own for every case, with its fault string alone."""
        for r in self.rows:
            if not r["faults"]:
                self.assertEqual(r["preview"], [])
                continue
            out = TMP / "truth"
            shutil.rmtree(out, ignore_errors=True)
            faults = r["faults"]
            for x in ("@1800:2400", "@2000:3000", "@1800:3000"):
                faults = faults.replace(x, "@100:800")
            p = subprocess.run([config.BINARY, f"--topo={config.CODE / r['topo_file']}", f"--calib={r['calib_file']}",
                                f"--seed={r['seed']}", "--simHours=0.25", f"--outDir={out}", "--faults=" + faults],
                               env=dict(os.environ, LD_LIBRARY_PATH=f"{config.NS3}/build/lib"), capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            real = [e for e in json.loads((out / "truth.json").read_text()) if e["id"] != "BG"]
            self.assertEqual([t["spec"] for t in r["preview"]], r["faults"].split(","))
            for t, e in zip(r["preview"], real):
                for a, b in (("root_nodes", "root_ne_ids"), ("root_links", "root_link_ids"), ("affected_nodes", "affected_ne_ids"),
                             ("affected_links", "affected_link_ids")):
                    self.assertEqual(t[a], e[b], (r["case_id"], a))
        self.assertEqual([(t["t0"], t["t1"], t["label"]) for r in self.rows if r["case_id"].endswith("low/TWO") for t in r["preview"]],
                         [(1800, 2400, "R-1"), (2000, 3000, "R-13")])

    def test_settings_of_the_list_reach_the_manifest(self):
        m = json.loads((self.d / "cases_manifest.json").read_text())
        self.assertEqual((m["n_cases"], m["sim_hours"], m["fault_window_s"], m["background"]), (len(self.rows), 1.0, [1800, 3000], 0))
        self.assertIn(NET, m["seeds"]["s2"]["topologies"])
        self.assertEqual(os.readlink(self.d / "code"), str(config.CODE))
        self.assertIn(f'sim_wrap.py {self.d} "$@"', (self.d / "sim.sh").read_text())


class OtherPages(unittest.TestCase):
    def test_a_post_without_json_is_refused(self):
        """A web page can send such a request from the user's browser without asking (no CORS preflight)."""
        d = TMP / "experiments/target"
        d.mkdir(parents=True)
        (d / "experiment.json").write_text('{"version": 2, "name": "target"}')
        for path in ("experiments", *(f"exp/target/{x}" for x in ("cases", "run", "stop", "report", "dataset", "duplicate", "trash",
                                                                  "check", "try-fault"))):
            rq = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/{path}", method="POST", data=b"{}",
                                        headers={"Content-Type": "text/plain"})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(rq, timeout=60)
            self.assertEqual((e.exception.code, json.loads(e.exception.read())), (400, {"error": "send JSON"}), path)
        self.assertEqual([p.name for p in d.iterdir()], ["experiment.json"])
        shutil.rmtree(d)


class Refused(unittest.TestCase):
    def test_a_refused_fault_stops_and_can_be_corrected(self):
        """11-12 is a bridge, so R-6 has no backup there."""
        cases = [own("GOOD", ("P-1", "11-12", {}, 1800, 3000)),
                 own("NO_BACKUP", ("P-2", "39", {}, 1800, 3000), ("P-6", "11-12", {}, 1800, 3000))]
        d = make("refused", custom_cases=cases)
        st = wait("refused")["cases"]
        self.assertEqual(st["state"], "failed")
        for text in ("NO_BACKUP", "R-6 (P-6:11-12@1800:3000)", "P-6 needs an alternative path (link is a bridge)"):
            self.assertIn(text, st["error"])
        self.assertFalse((d / "cases.csv").exists())
        self.assertIn("case list is not ready", post("exp/refused/run")[1]["error"])
        self.assertEqual(post("exp/refused/prepare"), (200, {"ok": True}))      # the loaded network is used again
        self.assertEqual(wait("refused")["cases"]["error"], st["error"])
        self.assertIn(f"[make_cases] {NET}: n=70 seed 1 is ready from the earlier attempt", (d / "logs/stage_cases.log").read_text())
        again = post("exp/refused/duplicate")[1]
        self.assertEqual(again["name"], "refused")
        self.assertEqual(post("experiments", {**again, "custom_cases": again["custom_cases"][:1]})[0], 200)
        self.assertEqual(wait("refused")["check"]["state"], "done")
        self.assertEqual([r["case_id"].rsplit("/", 1)[1] for r in get("exp/refused")["cases"]], ["BASE", "GOOD"])
        self.assertIn("has its case list", post("exp/refused/prepare")[1]["error"])
        self.assertFalse((d / "tmp/parts").exists())
        self.assertEqual(len(list((TMP / "trash").glob("refused__*"))), 1)
        code, e = post("experiments", {**again, "custom_cases": again["custom_cases"][:1]})
        self.assertEqual((code, "exists already" in e["error"]), (400, True))


class Life(unittest.TestCase):
    """One experiment from the run over stop, restart and editing to the dataset and the trash."""

    def rows(self):
        return {r["case_id"].rsplit("/", 1)[1]: r for r in get("exp/life")["cases"]}

    def test_life(self):
        d = make("life", scenarios=["P-1"], custom_cases=[own("DARK", ("P-2", "39", {}, 1800, 3000))], sim_flags={"vpnShare": 0.2},
                 args={**HOUR, "sim_hours": 4}, algorithm={"options": {"tau": 0.4}})
        self.assertEqual(wait("life")["check"]["state"], "done")

        with self.subTest("stop in the middle"):
            self.assertEqual(post("exp/life/run", {"jobs": 3}), (200, {"ok": True, "jobs": 3, "timeout_min": 7200, "note": None}))
            self.assertEqual({k: v["state"] for k, v in get("exp/life")["stages"].items() if k in ("run", "magneton")},
                             {"run": "running", "magneton": "queued"})
            for path, body in (("run", {}), ("check", {}), ("cases", {"rows": []}), ("trash", {}), ("dataset", {})):
                self.assertEqual(post(f"exp/life/{path}", body)[0], 400, path)
            self.until(lambda: list((d / "tmp").glob("*/bundle/nodes.csv")))
            self.assertEqual({r["state"] for r in self.rows().values()} - {"running", "waiting"}, set())
            self.assertTrue(X.pids_of(d))
            self.assertEqual(post("exp/life/stop")[1]["stages"]["run"]["state"], "stopped")
            self.assertEqual(X.pids_of(d), [])
            self.assertEqual(list((d / "tmp").glob("*/bundle")), [])
            self.assertNotIn("magneton", get("exp/life")["stages"])
            self.assertEqual({r["state"] for r in self.rows().values()} - {"interrupted", "waiting"}, set())

        with self.subTest("the container restarts in the middle"):
            post("exp/life/run")
            self.until(lambda: list((d / "tmp").glob("*/bundle/nodes.csv")))
            kill_all()
            (d / "launch.pid").write_text("1")      # a pid of the old container that belongs to a living process now
            serve()
            self.assertEqual({k: v["state"] for k, v in get("exp/life")["stages"].items() if k in ("run", "magneton")},
                             {"run": "interrupted", "magneton": "interrupted"})
            self.assertEqual({e["name"]: e["running"] for e in get("experiments")}["life"], 0)

        with self.subTest("the run goes on and Magneton follows with the other option"):
            self.assertEqual(post("exp/life/run")[0], 200)
            st = wait("life")
            self.assertEqual({k: v["state"] for k, v in st.items()}, dict.fromkeys(("cases", "check", "run", "magneton"), "done"), st)
            e = get("exp/life")
            self.assertEqual([(m["run"], m["options"]["tau"]) for m in e["magneton_runs"]], [("auto_builtin", 0.4)])
            self.assertEqual((e["progress"]["done"], e["progress"]["total"], e["progress"]["final"]), (3, 3, True))
            self.assertEqual(e["answer"], {"run": "auto_builtin", "version": "builtin", "options": {"tau": 0.4}, "label": "built-in, tau 0.4"})
            self.assertEqual(next(x["answer"] for x in get("experiments") if x["name"] == "life"), e["answer"])
            res = e["magneton_runs"][0]["results"]
            self.assertEqual(e["scores"], {f"{p}/all": {a: res[f"{p}/{a}"] for a in X.ARMS} for p in ("window", "onset")})
            auto = {(x["case_id"], x["protocol"], x["arm"]): int(x["rank"]) for x in config.read_csv(d / "magneton_runs/auto_builtin/scores.csv")}
            for tag, r in self.rows().items():
                s = json.loads((d / "cases" / r["case_id"] / "status.json").read_text())
                self.assertEqual((r["state"], r["stage"], r["error"], r["stages_s"]), ("done", None, "", s["stages_s"]))
                self.assertEqual(r["ranks"], {p: {a: auto[r["case_id"], p, a] for a in X.ARMS if tag != "BASE"} for p in ("window", "onset")})
                own_ = X.case_state(d, r, False)["ranks"]["window"]         # the simulation stage's own answer
                self.assertEqual(own_, {a: s["score"][a]["rank"] for a in X.ARMS} if tag != "BASE" else {})
                cmd = json.loads((d / "cases" / r["case_id"] / "sim_build.json").read_text())
                self.assertEqual((cmd["rc"], cmd["options"]), (0, ["--vpnShare=0.2"]))

        with self.subTest("planned and real root causes agree"):
            for r in self.rows().values():
                real = [x for x in json.loads((d / "cases" / r["case_id"] / "truth.json").read_text()) if x["id"] != "BG"]
                mine = ("spec", "t0", "t1", "params", "root_nodes", "root_links", "affected_nodes", "affected_links")
                his = (*mine[:4], "root_ne_ids", "root_link_ids", "affected_ne_ids", "affected_link_ids")
                self.assertEqual([[t[k] for k in mine] for t in r["preview"]], [[x[k] for k in his] for x in real])

        with self.subTest("the case list is edited"):
            rows = self.rows()
            base = {k: {"from": r["case_id"], **{c: r.get(c, "") for c in X.EDITABLE}} for k, r in rows.items()}
            new = dict(base["P-01"], case_id=base["P-01"]["case_id"] + "_net_b", calib_pop="net_b")
            deep = dict(base["P-01"], faults="P-1:11-12:depth_db=60@1800:3000")
            md5 = get("exp/life")["cases_md5"]
            self.assertEqual(md5, config.md5_file(d / "cases.csv"))
            code, e = post("exp/life/cases", {"rows": [base["BASE"]], "md5": "0" * 32})
            self.assertEqual((code, e["error"]), (400, "the case list was changed in another window; load the page again and repeat "
                                                       "your change"))
            self.assertEqual(post("exp/life/cases", {"rows": [base["BASE"], deep, base["DARK"], new], "md5": md5})[0], 200)
            self.assertEqual(wait("life")["check"]["state"], "done")
            now = self.rows()
            self.assertEqual({k: r["state"] for k, r in now.items()},
                             {"BASE": "done", "P-01": "waiting", "DARK": "done", "P-01_net_b": "waiting"})
            self.assertEqual((now["P-01_net_b"]["calib_file"], now["P-01_net_b"]["writer_style"]),
                             (str(d / "calib/calib_net_b.runner.json"), "net_b"))
            self.assertEqual((now["P-01"]["target"], now["P-01"]["preview"][0]["params"]["depth_db"]), ("11-12:depth_db=60", 60))
            self.assertEqual(len(config.read_csv(d / "cases.orig.csv")), 3)
            old = next((d / "replaced").glob("*__low__P-01__*"))
            self.assertEqual(json.loads((old / "truth.json").read_text())[0]["spec"].split("@")[1], "1800:3000")
            self.assertTrue((old / "magneton_runs/auto_builtin/window/magneton.json").is_file())
            self.assertFalse((d / "cases" / now["P-01"]["case_id"]).exists() or (d / "scores_summary.json").exists())
            for f in (d / "scores.csv", d / "magneton_runs/auto_builtin/scores.csv"):
                self.assertEqual({r["case_id"] for r in config.read_csv(f)}, {now["DARK"]["case_id"]})
            shown = get("exp/life")
            self.assertEqual((shown["answer"]["run"], shown["scores"]["window/all"]["magneton"]["n"]), ("auto_builtin", 1))
            self.assertEqual(now["P-01"]["ranks"], {"window": {}, "onset": {}})
            for text, wrong in (("unknown case", {"from": "x"}), ("use generator_real", {"case_id": "x/y/low/Z"}),
                                ("write it as P-1", {"faults": "P-1:1-2"}), ("write it as P-1", {"faults": "P-1:1-2@5,P-2:3@"}),
                                ("only letters", {"faults": "P-1:1-2@5;`id`"}), ("not a whole number", {"seed": "x"}),
                                ("not in this image", {"calib_pop": "net_x"}), ("a value from", {"start_epoch": "9" * 18}),
                                ("not a whole number", {"start_epoch": "9" * 400}), ("choose 0 or 1", {"keep_insight": 'x,"z'}),
                                ("does not exist", {"realism_skip": "99.9"}), ("always on", {"realism_skip": "0.1"}),
                                ("unknown case", {"from": [1]}), ("unknown case", {"from": {}})):
                code, e = post("exp/life/cases", {"rows": [{**new, **wrong}]})
                self.assertEqual((code, text in e["error"]), (400, True), e)
            dup = post("exp/life/duplicate")[1]
            self.assertEqual((dup["name"], [c["tag"] for c in dup["custom_cases"]]), ("life_2", ["DARK", "P-01_edited"]))
            self.assertEqual(dup["custom_cases"][1]["faults"][0]["params"], {"depth_db": "60"})
            self.assertEqual(dup["lost"], ["P-01_net_b of real_s001_n70: the added case"])
            skip = dict(base["DARK"], realism_skip="7.4,7.6,2.4", keep_insight=0, seed=99)
            self.assertEqual(post("exp/life/cases", {"rows": [base["BASE"], skip]})[0], 200)
            self.assertEqual(wait("life")["check"]["state"], "done")
            self.assertEqual({k: self.rows()["DARK"][k] for k in ("realism_skip", "keep_insight", "seed", "state")},
                             {"realism_skip": "7.4,7.6,2.4", "keep_insight": "0", "seed": "99", "state": "waiting"})
            self.assertEqual(post("exp/life/duplicate")[1]["lost"], [
                "DARK of real_s001_n70: seed, keep_insight, realism_skip", "P-01 of real_s001_n70: it was removed and comes back"])

        with self.subTest("the Magneton version is gone"):
            cfg = json.loads((d / "experiment.json").read_text())
            config.write_json(d / "experiment.json", {**cfg, "algorithm": {"version": "mag9", "options": {}, "auto": True}})
            code, r = post("exp/life/run", {"jobs": 2})
            self.assertEqual((code, "mag9" in r["note"], "is left out" in r["note"]), (200, True, True), r)
            self.assertNotIn("magneton", {k for k, v in get("exp/life")["stages"].items() if v["state"] == "queued"})
            wait("life")
            e = get("exp/life")
            self.assertEqual((e["answer"]["run"], e["progress"]["done"]), ("built-in", 2))      # auto_builtin answered another DARK
            self.assertIn("--realismSkip=2.4,7.4,7.6", (d / "cases" / self.rows()["DARK"]["case_id"] / "provenance.json").read_text())

        with self.subTest("dataset"):
            post("exp/life/dataset")
            self.assertEqual(wait("life")["dataset"]["state"], "done")
            with tarfile.open(d / "exports/life_dataset.tar.gz") as tf:
                names = set(tf.getnames())
            c = f"life/cases/{self.rows()['DARK']['case_id']}"
            for f in ("pm_radio.csv.gz", "pm_eth.csv.gz", "vpn_paths.csv.gz", "sim_build.json", "events.csv.gz", "truth.json"):
                self.assertIn(f"{c}/{f}", names)
            for f in ("magneton_runs/auto_builtin/scores.csv", "magneton_runs/auto_builtin/summary.json", "dataset/index.csv",
                      "cases.csv"):
                self.assertIn(f"life/{f}", names)

        with self.subTest("trash"):
            r = post("exp/life/trash")[1]
            to = Path(r["moved_to"])
            self.assertTrue((to / "cases.csv").is_file() and to.parent == TMP / "trash")
            self.assertEqual(call("GET", "exp/life")[0], 400)
            self.assertIn((r["id"], "life"), [(x["id"], x["name"]) for x in get("trash")["items"]])
            self.assertEqual(post("trash/restore", {"id": r["id"]}), (200, {"ok": True, "kind": "experiment", "name": "life"}))
            self.assertEqual(get("exp/life")["progress"]["done"], 2)

    def until(self, what, limit=120):
        end = time.time() + limit
        while not what():
            self.assertLess(time.time(), end, "nothing happens")
            time.sleep(0.1)


class FirstVersion(unittest.TestCase):
    def test_old_experiments_are_read_and_stay_as_they_are(self):
        d = config.EXP / "e2e"
        if config.load_json(d / "experiment.json").get("version") == 2 or not (d / "cases.csv").is_file():
            self.skipTest("no experiment e2e of version 1")

        def look():
            return {str(p.relative_to(d)): (p.lstat().st_mtime_ns, p.lstat().st_size) for p in d.rglob("*")}
        before = look()
        e = X.detail(http.Req("GET", "", {"name": "e2e"}, {}, None))
        mine = next(x for x in X.listing(http.Req("GET", "", {}, {}, None)) if x["name"] == "e2e")
        self.assertEqual(look(), before)
        self.assertEqual((mine["n_cases"], mine["done"], e["progress"]["done"]), (10, 10, 10))
        self.assertTrue(all(r["ranks"]["window"] for r in e["cases"] if r["faults"]))
        self.assertEqual({a["arm"] for a in config.read_csv(d / "scores.csv")}, set(X.ARMS))
        cfg = X.clean_config({**X.duplicate(type("R", (), {"p": {"name": "e2e"}, "body": {}})()), "name": "e2e_copy"})
        self.assertEqual((cfg["topos"], cfg["scenarios"], cfg["args"]["rate_scale"]),
                         (e["config"]["topos"], e["config"]["scenarios"], 1000))


class Speed(unittest.TestCase):
    def test_fifty_experiments_and_two_thousand_cases(self):
        """Copies of one status file, in a process of its own with its own data folder."""
        code = f"""
import csv, json, os, sys, time
from pathlib import Path
sys.path.insert(0, {str(APP)!r})
from mwdash import experiments as X, http
row = dict.fromkeys(("set", "topo", "faults", "keep_insight"), "x")
for k in range(50):
    d = X.EXP / f"e{{k}}"; d.mkdir(parents=True)
    (d / "experiment.json").write_text('{{"version": 2, "topos": ["a/b"]}}')
    rows = [dict(row, case_id=f"a/b/low/C_{{i}}") for i in range(2000 if k == 0 else 41)]
    X.write_rows(d / "cases.csv", rows)
    for r in rows:
        p = d / "cases" / r["case_id"]; p.mkdir(parents=True)
        (p / "status.json").write_text('{{"state": "done", "stages_s": {{"sim": 5}}}}')
rq = http.Req("GET", "", {{"name": "e0"}}, {{}}, None)
out = []
for fn in (X.listing, X.listing, X.detail, X.detail):
    t = time.perf_counter(); a = fn(rq); out.append(time.perf_counter() - t)
assert len(X.listing(rq)) == 50 and len(a["cases"]) == 2000 and a["progress"]["done"] == 2000
print(json.dumps(out))
"""
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run([sys.executable, "-B", "-c", code], env=dict(os.environ, MWU_DATA=td), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        cold, warm, _, one = json.loads(p.stdout)
        print(f"\nlist of 50 experiments with 4009 cases: first {cold:.2f} s, then {warm:.3f} s; one with 2000 cases {one:.3f} s",
              file=sys.stderr)
        self.assertLess(warm, 1.5)      # 0.06 s on a quiet machine
        self.assertLess(one, 1.5)


if __name__ == "__main__":
    unittest.main()
