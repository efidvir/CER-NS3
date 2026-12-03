"""Live view: sim_wrap.py, the simulator's trace and mwdash/live.py, with the real simulator and the real experiment "e2e".

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p test_live.py
"""
import gzip
import io
import itertools
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.environ.get("MWU_APP", "/opt/mwu/app"))
import sim_wrap  # noqa: E402
from mwdash import config, http, live  # noqa: E402

E2E = config.EXP / "e2e"
INFO = config.load_json(Path("/opt/mwu/image_info.json"))
N70, N190 = "generator_real/real_s001_n70/low/P-01", "generator_orig_rf/resilient__s002_n190/low/P-17"
needs_e2e = unittest.skipUnless((E2E / "cases.csv").is_file(), "the experiment e2e is not in /data")
needs_trace = unittest.skipUnless(INFO.get("trace"), "this image's simulator has no live trace")
needs_debug = unittest.skipUnless(INFO.get("debug_binary"), "this image has no ns-3 debug build")


def unzip(p):
    with gzip.open(p) as f:
        return f.read()


def running(pid):
    """The process exists and is more than a zombie that waits for its parent."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


class Work:
    """A runner work folder with the rows of e2e, its calibration and sim.sh through sim_wrap.py; 15-minute runs."""

    def __init__(self, cfg=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "w"
        (self.d / "logs").mkdir(parents=True)
        (self.d / "experiment.json").write_text(json.dumps(cfg if cfg is not None else {"version": 2}))
        (self.d / "cases.csv").write_bytes((E2E / "cases.csv").read_bytes())
        (self.d / "sim.sh").write_text(f'#!/bin/sh\nexec {sys.executable} {config.APP}/sim_wrap.py {self.d} "$@"\n')
        (self.d / "sim.sh").chmod(0o755)

    def start(self, case, *extra, out=None, hours="0.25"):
        """As run_case.py starts it: MWU_BINARY is the script itself and the folders exist."""
        name = case.replace("/", "__")
        for p in (self.d / "tmp" / name, self.d / "cases" / case):
            p.mkdir(parents=True, exist_ok=True)
        args = [a for a in json.loads((E2E / "cases" / case / "provenance.json").read_text())["sim_cmd"][1:]
                if not a.startswith(("--outDir", "--simHours", "--faults"))]
        self.log = self.d / "cases" / case / "sim.log"
        with open(self.log, "w") as f:
            return subprocess.Popen([str(self.d / "sim.sh"), *args, f"--simHours={hours}", *extra,
                                     f"--outDir={out or self.d / 'tmp' / name / 'bundle'}"], stdout=f, stderr=subprocess.STDOUT,
                                    env=dict(os.environ, MWU_BINARY=str(self.d / "sim.sh")))

    def text(self):
        return self.log.read_text(encoding="utf-8", errors="replace")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.tmp.cleanup()


@needs_e2e
class SimWrap(unittest.TestCase):
    def test_case_is_found_by_id(self):
        with Work() as w:
            name = N190.replace("/", "__")
            self.assertEqual(sim_wrap.case_of(w.d, [f"--outDir={w.d}/tmp/{name}/bundle"]), N190)     # topology with "__"
            for out in (f"{w.d}/probe/x", f"{w.d}/tmp/{name}", f"{w.d}/tmp/nothing/bundle", f"/tmp/{name}/bundle"):
                self.assertIsNone(sim_wrap.case_of(w.d, [f"--outDir={out}"]), out)

    def test_options(self):
        self.assertEqual(sim_wrap.options({"sim_flags": {"vpnShare": 0.4, "emit1s": True, "vpnPolicy": ""}, "model": "batch2"}),
                         ["--vpnShare=0.4", "--emit1s=1", "--legacy=1"])
        for bad in ({"vpnShare": "1 --outDir=/x"}, {"a b": "1"}):
            with self.assertRaises(SystemExit):
                sim_wrap.options({"sim_flags": bad})

    def test_case_run_saves_files(self):
        with Work({"sim_flags": {"vpnShare": "0.2"}, "model": "realism"}) as w:
            p = w.start(N70, "--faults=P-1:11-12:depth_db=40@100:800")
            self.assertEqual(p.wait(), 0, w.text())
            c, b = w.d / "cases" / N70, w.d / "tmp" / N70.replace("/", "__") / "bundle"
            info = json.loads((c / "sim_build.json").read_text())
            self.assertEqual((info["rc"], info["options"], info["debug"]), (0, ["--vpnShare=0.2"], False))
            self.assertEqual(info["md5"], config.md5_file(info["binary"]))
            self.assertEqual(info["trace"], bool(INFO.get("trace")))
            self.assertEqual(info["cmd"], [info["binary"], "--vpnShare=0.2", *info["cmd"][2:]])
            self.assertIn(f"--outDir={b}", info["cmd"])
            for f in ("pm_radio.csv", "pm_eth.csv", "vpn_paths.csv", "vpns.csv"):
                self.assertEqual(unzip(c / (f + ".gz")), (b / f).read_bytes(), f)
            self.assertEqual(list(c.glob("1s_*")), [])
            self.assertIn('"vpn_share":0.2', (b / "manifest.json").read_text())
            self.assertEqual(sorted(x.name for x in c.glob(".*")), [])

    def test_per_second_files_are_kept(self):
        with Work({"sim_flags": {"emit1s": 1}, "model": "realism"}) as w:
            p = w.start(N70)
            self.assertEqual(p.wait(), 0, w.text())
            c, b = w.d / "cases" / N70, w.d / "tmp" / N70.replace("/", "__") / "bundle/debug_1s"
            names = sorted(x.name for x in b.glob("*.csv"))
            self.assertTrue(names)
            self.assertEqual(sorted(x.name for x in c.glob("1s_*")), [f"1s_{n}.gz" for n in names])
            for n in names:
                self.assertEqual(unzip(c / f"1s_{n}.gz"), (b / n).read_bytes(), n)

    def test_probe_runs_directly(self):
        with Work() as w:
            p = w.start(N70, out=w.d / "probe/x")
            self.assertEqual(p.wait(), 0, w.text())
            self.assertEqual([x.name for x in (w.d / "cases" / N70).iterdir()], ["sim.log"])

    def test_exit_code_and_damaged_settings(self):
        with Work() as w:
            self.assertEqual(w.start(N70, "--faults=P-1:nowhere@100:800").wait(), 2)
            self.assertIn("ERROR", w.text())
            (w.d / "experiment.json").write_text('{"sim_flags": ')
            self.assertEqual(w.start(N70).wait(), 1)
            self.assertIn("cannot be read", w.text())

    def test_stop_reaches_the_simulator(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGKILL):
            with Work() as w:
                p = w.start(N70, hours="24")
                while "[D5]" not in w.text() and "[MWU]" not in w.text() and p.poll() is None:
                    time.sleep(0.1)
                kids = [int(x) for x in Path(f"/proc/{p.pid}/task/{p.pid}/children").read_text().split()]
                self.assertEqual(len(kids), 1)
                p.send_signal(sig)
                self.assertEqual(p.wait(timeout=10), -sig)
                end = time.time() + 5
                while running(kids[0]) and time.time() < end:
                    time.sleep(0.1)
                self.assertFalse(running(kids[0]), f"the simulator survived {sig.name}")

    def test_log_prefix(self):
        """The log period needs the simulated time in front of every line."""
        for given, want in {"TcpSocketBase=level_info": "TcpSocketBase=level_info|prefix_time|prefix_node",
                            "A=level_info|prefix_time:B=debug|node": "A=level_info|prefix_time|prefix_node:B=debug|node|prefix_time",
                            "A=**:B:C=all|prefix_all:D=level_all|*": "A=**:B:C=all|prefix_all:D=level_all|*"}.items():
            self.assertEqual(sim_wrap.with_prefix(given), want)
        if "DefaultSimulatorImpl" in INFO.get("log_all_only", []):
            self.assertEqual(sim_wrap.with_prefix("DefaultSimulatorImpl=all"), "DefaultSimulatorImpl=all|*")

    def test_log_period(self):
        with tempfile.TemporaryDirectory() as td:
            w = Path(td)
            (w / "cases.csv").write_text("case_id,topo_file,faults\na/P,a,P-1:1-2@1800:2700;N-1:3@900\na/BASE,a,\nb/P,b,P-1:1@30:60\n"
                                         "b/BASE,b,\nc/BASE,c,\n")
            period = lambda case, **k: sim_wrap.log_period({"ns3_log": k}, w, case)[:2]  # noqa: E731
            self.assertEqual([period(c) for c in ("a/P", "a/BASE", "b/P", "b/BASE", "c/BASE")],
                             [(840, 1200), (840, 1200), (0, 330), (0, 330), (0, 330)])
            self.assertEqual(period("a/P", from_s=100, to_s=200), (100, 200))
            self.assertEqual(period("a/P", from_s=None, to_s=""), (840, 1200))
            self.assertEqual(period("a/P", from_s=5000), (5000, 5300))
            self.assertEqual(period("a/P", to_s=600), (300, 600))
            (w / "cases.csv").write_text("case_id,topo_file,faults\na/BASE,a,\n")
            self.assertEqual(period("a/BASE"), (0, 300))
            for bad in ({"from_s": 9, "to_s": 9}, {"from_s": "x"}):
                with self.assertRaises(SystemExit):
                    period("a/BASE", **bad)

    def log(self, lines, t0, t1, block=700, fault=None, **limits):
        """The lines through NsLog in blocks; (its output, its state)."""
        old = {k: getattr(sim_wrap, k) for k in limits}
        for k, v in limits.items():
            setattr(sim_wrap, k, v)
        try:
            out = io.BytesIO()
            f = sim_wrap.NsLog(t0, t1, fault, out)
            for i in range(0, len(lines), block):
                f.feed("".join(lines[i:i + block]).encode())
            return out.getvalue().decode(), f
        finally:
            for k, v in old.items():
                setattr(sim_wrap, k, v)

    def test_log_filter(self):
        """The head, then the lines of the period and nothing else, whatever the blocks are; the simulator's own lines always."""
        lines = [f"+{t}.{i}00000000s 5  [node 5] line\n" for t in range(1000) for i in range(10)]
        for t in (100, 500, 900):
            lines.insert(t * 10 + t // 400 + 5, f"[MWU] simulated {t}\n")
        for block in (1, 7, 700, len(lines)):
            text, f = self.log(lines, 300, 360, block, LOG_HEAD=5000)
            got = text.splitlines(True)
            ns = [x for x in got if x[0] == "+"]
            head = [x for x in lines if x[0] == "+"][:len(ns) - 600]
            self.assertTrue(5000 <= sum(map(len, head)) < 5050, block)
            self.assertEqual(ns, head + [x for x in lines if x[0] == "+" and 300 <= int(x[1:].split(".")[0]) < 360])
            self.assertEqual([x for x in got if x.startswith("[MWU]")], [x for x in lines if x[0] == "["])
            said = [x for x in got if x.startswith("[sim_wrap]")]
            self.assertEqual(len(said), 3, said)
            self.assertIn("simulated time 00:05:00: the period of the ns-3 log begins", said[1])
            self.assertIn("simulated time 00:06:00: the period of the ns-3 log ended", said[2])
            self.assertEqual(f.state, "after")

    def test_log_limit_and_messages(self):
        lines = [f"+{t}.{i}00000000s 5  [node 5] line\n" for t in range(1000) for i in range(10)]
        text, f = self.log(lines, 300, 900, LOG_HEAD=5000, LOG_MAX=20000)
        self.assertEqual(f.state, "full")
        self.assertIn("has reached its limit", text)
        kept = sum(len(x) for x in text.splitlines(True) if x[0] == "+")
        self.assertTrue(19900 < kept <= 20000, kept)
        text, f = self.log(lines, 300, 900, SAY_S=0, LOG_HEAD=5000)        # a message for every block that is left out
        self.assertIn("left out so far; it goes on at 00:05:00", text)
        self.assertEqual(self.log(lines[:20], 300, 900)[0], "".join(lines[:20]))     # a short log is complete

    def test_log_holds_the_fault(self):
        """A verbose log may not use up its space before the fault starts."""
        lines = [f"+{t}.{i}00000000s 5  [node 5] line\n" for t in range(1000) for i in range(10)]
        second = lambda x: int(x[1:].split(".")[0])  # noqa: E731
        for block in (1, 333, len(lines)):
            text, f = self.log(lines, 300, 900, block, 600, LOG_HEAD=5000, LOG_EARLY=12000, LOG_MAX=40000)
            ns = [x for x in text.splitlines(True) if x[0] == "+"]
            early, late = [x for x in ns if second(x) < 600], [x for x in ns if second(x) >= 600]
            self.assertTrue(11900 < sum(map(len, early)) <= 12000, block)
            self.assertEqual(late, lines[6000:6000 + len(late)])
            self.assertTrue(39900 < sum(map(len, ns)) <= 40000)
            self.assertIn("left out until 00:10:00, when the experiment's fault starts", text)
            self.assertEqual((text.count("[sim_wrap]"), f.state), (5, "full"), text[-300:])
        for fault in (100, 600):        # before the period, and reached with space left: nothing but the two ends is said
            text, f = self.log(lines, 300, 900, 333, fault, LOG_HEAD=5000)
            self.assertEqual([x for x in text.splitlines(True) if x[0] == "+" and second(x) >= 300], lines[3000:9000])
            self.assertEqual((text.count("[sim_wrap]"), f.state), (3, "after"))

    def test_crash_message_is_not_lost(self):
        """The last lines of a failed simulator are written when they were left out; its exit code comes through."""
        noise = "for i in range(3000): print(f'+{i}.0s 5 noise')\nprint('[MWU] simulated 9 h'); print('assert failed', end=''); exit(3)"
        code = ("import sim_wrap, sys; sim_wrap.LOG_HEAD = 5000; print(sim_wrap.run([sys.executable, '-c', "
                f"{noise!r}], None, sim_wrap.NsLog(9000, 9999)), file=sys.stderr)")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=config.APP)
        self.assertEqual(r.stderr.strip(), "(3, False)")
        out = r.stdout.split("[sim_wrap] last lines:\n")
        self.assertEqual([x for x in out[0].splitlines() if x.startswith("[MWU]")], ["[MWU] simulated 9 h"])
        self.assertIn("+2999.0s 5 noise\n[MWU] simulated 9 h\n", out[1])
        self.assertTrue(out[1].rstrip().endswith("assert failed"))
        self.assertLess(len(r.stdout), 8000)

    def test_long_log_is_packed(self):
        """sim.log.gz has everything, sim.log the simulator's own lines and the end of a failed run; a reader of sim.log
        gets every line once."""
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "sim.log"
            text = "[D5] first\n" + "+1.000000000s 5 x\n" * 150000 + "[MWU] simulated 1 h\n"
            log.write_text(text)
            t = live.Tail(log)
            got = t.read()[1]
            with open(log, "ab") as f:
                f.write(sim_wrap.LAST + b"+9.000000000s 5 y\nassert failed\n")
            whole = log.read_bytes()
            while (more := t.read()[1]) and len(got) < 60000:
                got += more
            got += more
            sim_wrap.pack_log(log.parent)
            self.assertEqual(unzip(log.with_name("sim.log.gz")), whole)
            short = log.read_text().splitlines()
            self.assertIn("sim.log.gz", short[0])
            self.assertEqual(short[1:], ["[D5] first", "[MWU] simulated 1 h", "[sim_wrap] last lines:", "+9.000000000s 5 y",
                                         "assert failed"])
            new, rest = t.read()
            self.assertFalse(new)
            self.assertEqual(got + rest, whole.decode().splitlines())
            self.assertEqual(t.read(), (False, []))
            self.assertEqual(live.Tail(log).read()[1], short)
            self.assertEqual([p.name for p in sorted(Path(td).iterdir())], ["sim.log", "sim.log.gz"])
            sim_wrap.pack_log(log.parent)                       # short now: nothing happens
            self.assertEqual(log.read_text().splitlines(), short)

    @needs_debug
    def test_ns3_log(self):
        cfg = {"on": True, "components": "DefaultSimulatorImpl=**"}
        with Work({"ns3_log": cfg}) as w:
            p = w.start(N70)
            self.assertEqual(p.wait(), 0, w.text()[-2000:])
            info = json.loads((w.d / "cases" / N70 / "sim_build.json").read_text())
            self.assertEqual((info["debug"], info["ns_log"]), (True, "DefaultSimulatorImpl=**"))
            t0 = sim_wrap.first_fault(next(r["faults"] for r in config.read_csv(w.d / "cases.csv") if r["case_id"] == N70))
            self.assertEqual(info["ns_log_period"], [t0 - 60, t0 + 300])
            self.assertIn("[MWU] fidelity=low", w.text())
            self.assertGreater(w.text().count("DefaultSimulatorImpl:Schedule("), 890)      # one event per simulated second
        with Work({"ns3_log": {"on": True, "components": "no such;"}}) as w:
            self.assertEqual(w.start(N70).wait(), 1)
            self.assertIn("not allowed", w.text())


@needs_e2e
@needs_trace
class TraceRecords(unittest.TestCase):
    """One hour with a fault: the records agree with the simulator's own output files."""

    @classmethod
    def setUpClass(cls):
        cls.w = Work()
        p = cls.w.start(N70, "--faults=P-1:11-12:depth_db=40@900:2400", hours="1")
        assert p.wait() == 0, cls.w.text()
        cls.bundle = cls.w.d / "tmp" / N70.replace("/", "__") / "bundle"
        cls.recs = [json.loads(x) for x in unzip(cls.w.d / "cases" / N70 / "live.jsonl.gz").splitlines()]
        cls.by = {k: list(g) for k, g in itertools.groupby(sorted(cls.recs, key=lambda r: r["k"]), key=lambda r: r["k"])}

    @classmethod
    def tearDownClass(cls):
        cls.w.tmp.cleanup()

    def test_frame(self):
        a, z = self.recs[0], self.recs[-1]
        self.assertEqual((a["k"], a["sim_s"], a["seed"], a["nes"], a["fidelity"]), ("init", 3600, 912482, 70, "low"))
        self.assertEqual([(f["id"], f["t0"], f["t1"]) for f in a["faults"]], [("P-1", 900, 2400)])
        self.assertEqual((z["k"], z["t"], z["ev"]), ("end", 3600, len(self.by["al"])))
        self.assertEqual([r["t"] for r in self.by["tick"]], list(range(0, 3601, 300)))
        self.assertEqual([(r["t"], r["on"]) for r in self.by["fa"]], [(900, 1), (2400, 0)])

    def test_alarms_agree_with_events_csv(self):
        t0, ev = self.recs[0]["start_epoch"], config.read_csv(self.bundle / "events.csv")
        al, cl = {r["i"]: r for r in self.by["al"]}, {r["i"]: r["t"] for r in self.by["cl"]}
        self.assertEqual(len(al), len(self.by["al"]))
        got = Counter((str(r["ne"]), r.get("l", ""), str(r.get("c", "")), r["key"], str(t0 + r["t"]),
                       str(t0 + cl[i]) if i in cl else "", "EVENT" if r.get("inst") else "CLEARED" if i in cl else "RAISED")
                      for i, r in al.items())
        self.assertEqual(got, Counter(tuple(r.values()) for r in ev))

    def test_reach_agrees_with_reach_csv(self):
        t0, down, got = self.recs[0]["start_epoch"], {}, []
        for r in self.by["re"]:
            if r["up"]:
                got.append((str(r["ne"]), str(t0 + down.pop(r["ne"])), str(t0 + r["t"])))
            else:
                down[r["ne"]] = r["t"]
        got += [(str(n), str(t0 + t), str(t0 + 3600)) for n, t in down.items()]
        self.assertEqual(Counter(got), Counter(tuple(r.values()) for r in config.read_csv(self.bundle / "reach.csv")))

    def test_ticks_agree_with_the_records(self):
        on, n, ld, un, off = set(), 0, set(), set(), set()
        for r in self.recs:
            k = r["k"]
            if k == "al":
                n += 1
                on |= set() if r.get("inst") else {r["i"]}
            elif k == "cl":
                on.discard(r["i"])
            elif k in ("ln", "re", "pw"):
                s, x, up = {"ln": (ld, "l", "up"), "re": (un, "ne", "up"), "pw": (off, "ne", "on")}[k]
                (s.discard if r[up] else s.add)(r[x])
            elif k == "tick":
                self.assertEqual((r["ev"], r["on"], r["ld"], r["un"], r["off"]), (n, len(on), len(ld), len(un), len(off)), r)

    def test_fault_link_goes_down(self):
        self.assertIn(("11-12", 0), [(r["l"], r["up"]) for r in self.by["ln"]])
        rf = {t: [r for r in self.by["rf"] if r["t"] == t] for t in (0, 1500)}
        # loss of frame: MSE 0 and no capacity; the link has a fixed modulation script, so its profile stays
        self.assertEqual([(r["l"], r["d"], r["mse"], r["br"], r["tp"]) for r in rf[1500]], [("11-12", d, 0, 0, 0) for d in (0, 1)])
        self.assertTrue(all(a["rsl"] - b["rsl"] > 30 and a["br"] > 0 for a, b in zip(rf[0], rf[1500])), rf)


@needs_e2e
@needs_trace
class TraceIsHarmless(unittest.TestCase):
    """One simulated hour with a site failure, with and without MWU_LIVE_TRACE."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = Path(cls.tmp.name)
        a = [x for x in json.loads((E2E / "cases" / N70 / "provenance.json").read_text())["sim_cmd"][1:]
             if not x.startswith(("--outDir", "--simHours", "--faults"))]
        env = {k: v for k, v in os.environ.items() if k != "MWU_LIVE_TRACE"} | {"LD_LIBRARY_PATH": f"{config.NS3}/build/lib"}
        for name, more in (("with", {"MWU_LIVE_TRACE": str(cls.d / "live.jsonl")}), ("without", {})):
            subprocess.run([config.BINARY, *a, "--simHours=1", "--faults=P-2:20@600:2100", f"--outDir={cls.d / name}"], check=True,
                           env=env | more, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_files_are_byte_identical(self):
        files = [{p.relative_to(self.d / x).as_posix(): config.md5_file(p) for p in (self.d / x).rglob("*")
                  if p.is_file() and p.name != "manifest.json"} for x in ("with", "without")]     # manifest.json has wall times
        self.assertGreater(len(files[0]), 8)
        self.assertEqual(*files)

    def test_a_site_without_power_measures_nothing(self):
        recs = [json.loads(x) for x in (self.d / "live.jsonl").read_text().splitlines()]
        off, seen = set(), Counter()
        for r in recs:
            if r["k"] == "pw":
                (off.discard if r["on"] else off.add)(r["ne"])
            elif r["k"] == "rf":
                rx = int(r["l"].split("-")[1 - r["d"]])
                dark = [r[x] is None for x in ("rsl", "mse", "prof", "br")]
                self.assertEqual(dark[2:], [rx in off] * 2, r)
                self.assertTrue(all(dark) or rx not in off, r)
                seen[rx in off] += 1
        self.assertTrue(seen[True] and seen[False], seen)


class Tails(unittest.TestCase):
    def test_tail(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.log"
            t = live.Tail(p)
            self.assertEqual(t.read(), (False, []))
            p.write_text("one\ntw")
            self.assertEqual(t.read(), (True, ["one"]))
            with open(p, "a") as f:
                f.write("o\nthree\n")
            self.assertEqual((t.read(), t.read()), ((False, ["two", "three"]), (False, [])))
            p.write_text("new\n")                                   # shorter: a new log with the same name
            self.assertEqual(t.read(), (True, ["new"]))
            p.unlink()
            self.assertEqual(t.read(), (False, []))

    def test_long_log_is_cut(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.log"
            p.write_text("".join(f"line {i}\n" for i in range(50000)))
            new, got = live.Tail(p, live.HISTORY).read()
            self.assertTrue(new and "left out" in got[0] and got[-1] == "line 49999")
            self.assertLess(sum(map(len, got)), live.HISTORY + 200)


@needs_e2e
class Stream(unittest.TestCase):
    def test_case_without_a_trace(self):
        """No live trace (an old case, or a simulator built without it): ticks come from sim.log, and say so."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "cases.csv").write_bytes((E2E / "cases.csv").read_bytes())
            (d / "cases" / N70).mkdir(parents=True)
            for f in (E2E / "cases" / N70).iterdir():
                if f.is_file() and not f.name.startswith("live."):
                    (d / "cases" / N70 / f.name).write_bytes(f.read_bytes())
            row = next(r for r in live.read_csv(d / "cases.csv") if r["case_id"] == N70)
            new, recs = live.Trace(d, row).read()
            ticks = [r for r in recs if r["k"] == "tick"]
            self.assertTrue(new)
            self.assertEqual((recs[0]["k"], recs[0]["sim_s"], recs[-1]["k"]), ("init", 86400, "end"))
            self.assertEqual([r["t"] for r in ticks], [3600 * i for i in range(1, 25)])
            self.assertEqual({r["src"] for r in recs}, {"sim.log"})
            self.assertEqual(recs[-1]["ev"], len(unzip(d / "cases" / N70 / "events.csv.gz").splitlines()) - 1)

    def test_snapshot(self):
        s = live.Board(E2E).snapshot()
        self.assertEqual((s["progress"]["total"], s["progress"]["done"], len(s["cases"])), (10, 10, 10))
        self.assertEqual({c["state"] for c in s["cases"]}, {"done"})
        c = next(c for c in s["cases"] if c["case_id"] == N70)
        self.assertEqual((c["sim"]["t"], c["sim"]["sim_s"]), (86400, 86400))
        self.assertTrue(0 < s["sys"]["mem"] < 1 and s["sys"]["disk_free"] > 0)

    def test_snapshot_changes(self):
        """The first snapshot is complete, later ones carry the changed rows, another case list comes complete again."""
        a = {"cases": [{"case_id": "x", "state": "running"}, {"case_id": "y", "state": "waiting"}], "progress": {"total": 2}}
        b = {"cases": [{"case_id": "x", "state": "done"}, {"case_id": "y", "state": "waiting"}], "progress": {"total": 2}}
        self.assertEqual(live.changes(a, None), a)
        self.assertEqual(live.changes(b, a["cases"]), {"cases": b["cases"][:1], "progress": {"total": 2}, "partial": True, "n_cases": 2})
        self.assertEqual(live.changes({"cases": b["cases"][:1]}, b["cases"]), {"cases": b["cases"][:1]})

    def test_damaged_trace(self):
        """A live.jsonl.gz with damaged bytes is passed over: the ticks come from sim.log and the stream goes on."""
        with Work() as w:
            row = next(r for r in live.read_csv(w.d / "cases.csv") if r["case_id"] == N70)
            case = w.d / "cases" / N70
            case.mkdir(parents=True)
            (case / "sim.log").write_text("[MWU] simulated 1 h, wall 2.0 s\n")
            data = bytearray(gzip.compress(os.urandom(4000).hex().encode()))
            data[100:500] = b"\xff" * 400
            (case / "live.jsonl.gz").write_bytes(data)
            new, recs = live.Trace(w.d, row).read()
            self.assertEqual((new, [(r["k"], r["src"]) for r in recs]), (True, [("init", "sim.log"), ("tick", "sim.log")]))

    def test_states(self):
        """waiting, running (the process exists), interrupted (it does not), failed; stage from what is on disk."""
        with Work() as w:
            row = next(r for r in live.read_csv(w.d / "cases.csv") if r["case_id"] == N70)
            f = w.d / "cases" / N70 / "status.json"
            state = lambda: next(c for c in live.Board(w.d).snapshot()["cases"] if c["case_id"] == N70)  # noqa: E731
            self.assertEqual(state()["state"], "waiting")
            f.parent.mkdir(parents=True)
            f.write_text(json.dumps({"state": "running", "stages_s": {"sim": 49.3, "writer": 11.2}}))
            os.utime(f, (time.time() - 60,) * 2)
            self.assertEqual((state()["state"], state()["stage"]), ("interrupted", "validate"))
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", str(w.d), "--case-id", N70])
            try:
                time.sleep(0.3)
                got = state()
                self.assertEqual((got["state"], got["stage"], got["sim"]["wall_s"]), ("running", "validate", 49.3))
                self.assertLess(abs(got["stage_since"] - time.time() + 60), 5)
                f.write_text(json.dumps({"state": "running", "stages_s": {}}))
                self.assertEqual(state()["stage"], "sim")
                full = {s: 1 for s in ("sim", "writer", "validate", "translator")}
                f.write_text(json.dumps({"state": "running", "stages_s": full}))
                self.assertEqual(state()["stage"], "archive" if row["keep_insight"] == "1" else "magneton")
            finally:
                p.kill()
                p.wait()
            f.write_text(json.dumps({"state": "failed", "failed_stage": "sim", "error": "rc=2", "stages_s": {"sim": 1}}))
            self.assertEqual((state()["state"], state()["stage"], state()["error"]), ("failed", "sim", "sim: rc=2"))

    def test_trace_moves_to_the_saved_file(self):
        """A running case is followed in tmp/; when the folder is gone, the rest comes from live.jsonl.gz, without a gap."""
        with Work() as w:
            row = next(r for r in live.read_csv(w.d / "cases.csv") if r["case_id"] == N70)
            text = "".join(f'{{"k":"tick","t":{300 * i}}}\n' for i in range(6))
            tmp, case = w.d / "tmp" / N70.replace("/", "__"), w.d / "cases" / N70
            tmp.mkdir(parents=True)
            case.mkdir(parents=True)
            t = live.Trace(w.d, row)
            self.assertEqual(t.read(), (False, []))
            (tmp / "live.jsonl").write_text(text[:50])               # ends inside a record
            new, a = t.read()
            with gzip.open(case / "live.jsonl.gz", "wt") as f:
                f.write(text)
            (tmp / "live.jsonl").unlink()
            again, b = t.read()
            self.assertEqual((new, again, [r["t"] for r in a + b]), (True, False, [0, 300, 600, 900, 1200, 1500]))
            self.assertEqual(t.read(), (False, []))
            self.assertEqual([r["t"] for r in live.Trace(w.d, row).read()[1]], [0, 300, 600, 900, 1200, 1500])

    def test_logs_that_begin_again(self):
        """A log that was cut to nothing and a stage that runs again with the same first lines come with "reset"; the
        stream ends when the browser leaves."""
        with Work() as w:
            row = next(r for r in live.read_csv(w.d / "cases.csv") if r["case_id"] == N70)
            log, stage, st = w.d / "cases" / N70 / "sim.log", w.d / "logs/stage_run.log", w.d / "stages.json"
            log.parent.mkdir(parents=True)
            log.write_text("one\n")
            stage.write_text("$ run\n")
            st.write_text('{"run": {"state": "done", "started": "10:00"}}')
            here, browser = socket.socketpair()
            stream = (e[1] for e in live.follow(w.d, row, here) if e and e[0] == "log")

            def take():
                d = next(stream)
                return d["src"], d["reset"], d["lines"]
            self.assertEqual([take(), take()], [("sim", True, ["one"]), ("stage:run", True, ["$ run"])])
            log.write_text("")
            self.assertEqual(take(), ("sim", True, []))
            log.write_text("two\n")
            self.assertEqual(take(), ("sim", False, ["two"]))
            st.write_text('{"run": {"state": "done", "started": "11:00"}}')
            self.assertEqual(take(), ("stage:run", True, ["$ run"]))
            browser.close()
            self.assertEqual(list(stream), [])
            here.close()

    def test_http(self):
        srv = http.Server(("127.0.0.1", 0), http.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/exp/e2e/stream"
        try:
            with urllib.request.urlopen(url + "?" + urllib.parse.urlencode({"case": N70}), timeout=10) as r:
                self.assertEqual(r.headers["Content-Type"], "text/event-stream")
                got, seen = [], set()
                while not {"snapshot", "trace", "log"} <= seen or sum(len(d.get("recs", [])) for _, d in got) < 26:
                    line = r.readline().decode()
                    if line.startswith("event: "):
                        ev = line[7:].strip()
                        seen.add(ev)
                        got.append((ev, json.loads(r.readline()[6:])))
            self.assertEqual((got[0][0], got[0][1]["reset"]), ("trace", True))
            for q in ("case=" + urllib.parse.quote("a/b/low/P-01"), "case=../../x"):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(url + "?" + q, timeout=10)
                self.assertEqual(e.exception.code, 400)
                e.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
