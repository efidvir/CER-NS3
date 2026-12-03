"""Magneton versions and runs (DESIGN.md section 4.9) on real data.

    python -m unittest discover -s /opt/mwu/tests -p "test_algorithms.py"        in the container, about two minutes

The tests start a dashboard server of their own on a temporary data folder with a copy of one finished experiment, so /data
stays as it is.  Without a finished experiment in /data they are skipped.
"""
import base64
import csv
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

APP = Path(os.environ.get("MWU_APP") or Path(__file__).resolve().parent.parent / "app")
sys.path.insert(0, str(APP))
from mwdash import algorithms as A, config as C  # noqa: E402

ADAPTER, MODEL = "magneton_runner/adapters/magneton.py", "magneton_runner/symptom_model.json"
#: first lines of Magneton.run in the adapter; the tests put faults of their own in front of them
ENTRY = "        started = time.perf_counter()\n        try:\n"
FILES = ("status.json", "truth.json", "ne_map.csv", "score.json", "algorithm_input.json", "algorithm_input.json.gz")
ARMS = ("magneton", "magneton_insight")
RESULTS = {"window": "results", "onset": "results_onset"}
TMP, SERVER, EXP, BASE, IDS = None, None, None, None, []


def find_experiment() -> tuple[Path, list[dict]] | None:
    """The experiment with the smallest networks that has at least four finished cases with a score."""
    best = None
    for d in sorted(C.EXP.glob("*")) if C.EXP.is_dir() else ():
        rows = [r for r in (C.read_csv(d / "cases.csv") if (d / "cases.csv").is_file() else ())
                if C.load_json(d / "cases" / r["case_id"] / "status.json").get("state") == "done"
                and (d / "cases" / r["case_id"] / "score.json").is_file()
                and (d / "cases" / r["case_id"] / "results_onset").is_dir()]
        rows = sorted(rows, key=lambda r: int(float(r["n_sites"])))[:12]
        size = sum(int(float(r["n_sites"])) for r in rows)
        if sum(bool(r["faults"]) for r in rows) >= 4 and (best is None or size < best[0]):
            best = (size, d, rows)
    return best and best[1:]


def setUpModule():
    global TMP, SERVER, EXP, BASE, IDS
    found = find_experiment()
    if not found:
        raise unittest.SkipTest(f"{C.EXP} has no experiment with four finished, scored cases")
    src, rows = found
    TMP = Path(tempfile.mkdtemp(prefix="mwdash_algos_test_"))
    EXP, IDS = TMP / "experiments" / src.name, [r["case_id"] for r in rows]
    for cid in IDS:
        dst = EXP / "cases" / cid
        (dst / "onset").mkdir(parents=True)
        for f in [*FILES, *(f"onset/{x}" for x in FILES[-2:])]:
            if (src / "cases" / cid / f).is_file():
                shutil.copy2(src / "cases" / cid / f, dst / f)
        for x in RESULTS.values():
            shutil.copytree(src / "cases" / cid / x, dst / x)
    shutil.copy2(src / "experiment.json", EXP / "experiment.json")
    with open(EXP / "cases.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    BASE = f"http://127.0.0.1:{port}/api/"
    with open(TMP / "server.log", "w", encoding="utf-8") as log:
        SERVER = subprocess.Popen([C.PY, "-B", str(APP / "server.py"), "--host", "127.0.0.1", "--port", str(port)], stdout=log,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=dict(os.environ, MWU_DATA=str(TMP)))
    end = time.time() + 180
    while time.time() < end:
        try:
            if call("GET", "algorithms")[0] == 200:
                return
        except (OSError, ValueError):
            time.sleep(0.5)
    tearDownModule()
    raise RuntimeError("the server did not start")


def tearDownModule():
    if SERVER:
        SERVER.terminate()
        SERVER.wait(20)
    if TMP:
        shutil.rmtree(TMP, ignore_errors=True)


def call(method: str, path: str, body=None, ctype="application/json") -> tuple[int, dict]:
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    rq = urllib.request.Request(BASE + path, method=method, data=data, headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(rq, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def text_of(v: str, path: str) -> str:
    return call("GET", f"algorithms/{v}/file?path={path}")[1]["text"]


def runs() -> Path:
    return EXP / "magneton_runs"


class Case(unittest.TestCase):
    def ok(self, method, path, body=None) -> dict:
        code, out = call(method, path, body)
        self.assertEqual(code, 200, out)
        return out

    def refused(self, path, body, words: str) -> None:
        code, out = call("POST", path, body)
        self.assertEqual(code, 400, out)
        self.assertIn(words, out["error"])

    def version(self, name: str, changes: dict[str, str] | None = None, of="builtin") -> None:
        self.ok("POST", f"algorithms/{of}/duplicate", {"name": name, "notes": "made by a test"})
        for path, text in (changes or {}).items():
            self.ok("POST", f"algorithms/{name}/save", {"path": path, "text": text})

    def run_stage(self, run: str, version: str, **more) -> dict:
        self.ok("POST", f"exp/{EXP.name}/magneton", {"run": run, "version": version, **more})
        while True:
            st = self.ok("GET", f"exp/{EXP.name}")["stages"]["magneton"]
            if st["state"] not in ("running", "queued"):
                return st
            time.sleep(0.5)

    def result(self, run: str, cid: str, proto: str, arm: str) -> dict:
        """A result file without its run time."""
        r = json.loads((runs() / run / cid / proto / f"{arm}.json").read_text(encoding="utf-8"))
        r.pop("runtime_s")
        return r

    def scores(self, run: str) -> dict:
        return {(r["case_id"], r["protocol"], r["arm"]): r for r in C.read_csv(runs() / run / "scores.csv")}


class Versions(Case):
    def test_builtin_is_listed_with_the_options_in_force(self):
        a = self.ok("GET", "algorithms?version=builtin")
        v = a["versions"][0]
        self.assertEqual((v["name"], v["builtin"], v["changed"]), ("builtin", True, 0))
        # the simulation stage recorded the options its adapter object really had
        stored = C.load_json(EXP / "cases" / IDS[-1] / "results/magneton.json")
        self.assertEqual({k: x for k, x in v["defaults"].items() if k != "variant"}, stored["options"])
        self.assertEqual(v["defaults"]["variant"], stored["variant"])
        self.assertEqual({o["key"]: o["default"] for o in a["options"]}, v["defaults"])
        for o in a["options"]:
            self.assertTrue(o["help"] and o["label"] and o["where"] == "algorithm", o)
            self.assertTrue(o["type"] != "enum" or o["default"] in [c["value"] for c in o["choices"]], o)

    def test_the_files_of_a_version_are_the_ones_a_run_opens(self):
        self.version("trace")
        code = ("import sys, json, types\nfrom pathlib import Path\nseen = set()\n"
                "def hook(ev, a):\n    if ev == 'open' and isinstance(a[0], str) and '/code/' in a[0] and '__pycache__' not in a[0]:\n"
                "        seen.add(a[0].split('/code/', 1)[1])\n"
                f"sys.addaudithook(hook)\nsys.path.insert(0, {str(APP)!r})\nimport magneton_rerun as M\n"
                f"root = Path({str(TMP / 'algorithms/trace/code')!r})\nCase, arms = M.load(root)\n"
                f"case = Path({str(EXP / 'cases' / IDS[-1])!r})\nimport tempfile\n"
                "td = Path(tempfile.mkdtemp()); inp = M.unpack(case / 'algorithm_input.json', td / 'x')\n"
                "for cls in arms.values():\n    for o in ({}, {'log_domain': False}):\n"
                "        r = cls('repaired', conflict_gate='threshold', tau=0.5, **o).run(Case(case_id='x', input_path=inp))\n"
                "        assert r.status == 'ok', r.notes\n"
                "print(json.dumps([sorted(seen), M.foreign(root)]))")
        p = subprocess.run([C.PY, "-B", "-c", code], capture_output=True, text=True, timeout=300,
                           env=dict(os.environ, MWU_DATA=str(TMP), TMPDIR=str(TMP)))
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        seen, foreign = json.loads(p.stdout.splitlines()[-1])
        self.assertEqual(foreign, [])
        self.assertEqual({f for f in seen if not f.startswith("unified_sim/runner/")}, set(A.ABOUT))
        listed = {f["path"]: f for f in self.ok("GET", "algorithms/trace/files")["files"]}
        self.assertEqual({p for p, f in listed.items() if f["used"]}, set(A.ABOUT))
        self.assertTrue(all(f["about"] for f in listed.values()))

    def test_changes_that_are_refused(self):
        self.version("strict")
        src = text_of("strict", ADAPTER)
        n = src[:src.index("def _activity_matrix")].count("\n") + 1
        broken = src.replace("def _activity_matrix(", "def _activity_matrix((", 1)
        self.refused("algorithms/strict/save", {"path": ADAPTER, "text": broken}, f"{ADAPTER}, line {n}: ")
        self.refused("algorithms/strict/save", {"path": MODEL, "text": '{"a": 1,\n"b": }'}, f"{MODEL}, line 2: ")
        self.refused("algorithms/strict/save", {"path": ADAPTER, "text": "(" * 100000}, "nothing was saved")
        self.refused("algorithms/strict/save", {"path": ADAPTER, "text": "x = 1\ny = '\ud800'"}, "line 2")
        for bad in ("../meta.json", "/etc/x.py", "other/x.py", "", "unified_sim/runner/score.py", "magneton_runner"):
            self.refused("algorithms/strict/save", {"path": bad, "text": ""}, "use a file below")
        for bad in ("magneton_runner/../../x.py", "magneton_runner/.x.py", "magneton_runner/a\\b.py", "magneton_runner//x.py",
                    "magneton_runner/a b.py", "magneton_runner/__pycache__/x.py", "magneton_runner/" + "x" * 250 + ".py"):
            self.refused("algorithms/strict/save", {"path": bad, "text": ""}, "use short names of letters")
        self.refused("algorithms/strict/save", {"path": "magneton_runner/x.sh", "text": ""}, "a version holds")
        self.refused("algorithms/strict/save", {"path": "unified_sim/translate/insight_to_algorithm_input.py", "text": ""},
                     "translator")
        self.refused("algorithms/strict/save", {"path": ADAPTER + "/x.py", "text": ""}, "same name")
        self.refused("algorithms/strict/save", {"path": ADAPTER, "text": src, "md5": "0" * 32}, "another window")
        self.refused("algorithms/builtin/save", {"path": ADAPTER, "text": src}, "read-only")
        self.refused("algorithms/builtin/duplicate", {"name": "strict"}, "exists already")
        for name in ("builtin", "built-in", "active", "a/b", "..", ""):
            self.refused("algorithms/builtin/duplicate", {"name": name}, "version name")
        self.assertEqual(self.ok("GET", "algorithms/strict/diff")["files"], [])
        self.assertEqual(sorted(p.name for p in (TMP / "algorithms/strict").iterdir()), ["base", "code", "meta.json"])

    def test_edit_diff_and_revert(self):
        self.version("edit")
        src = text_of("edit", ADAPTER)
        text = src.replace("_EPS = 1e-5", "_EPS = 1e-6").replace("\n", "\r\n")      # a Windows editor
        r = self.ok("POST", "algorithms/edit/save", {"path": ADAPTER, "text": text})
        self.assertEqual((r["changed"], r["version"]["changed"]), ([ADAPTER], 1))
        self.ok("POST", "algorithms/edit/save", {"path": "magneton_runner/extra/helper.py", "text": "X = 1\n"})
        d = self.ok("GET", "algorithms/edit/diff")
        self.assertEqual([(f["path"], f["state"], f["added"], f["removed"]) for f in d["files"]],
                         [(ADAPTER, "changed", 1, 1), ("magneton_runner/extra/helper.py", "added", 1, 0)])
        self.assertIn("\n-_EPS = 1e-5\n+_EPS = 1e-6\n", d["text"])
        self.assertEqual(self.ok("GET", f"algorithms/edit/file?path={ADAPTER}")["base_text"], src)
        self.assertTrue(self.ok("POST", "algorithms/edit/revert", {"path": "magneton_runner/extra/helper.py"})["removed"])
        self.assertEqual(self.ok("POST", "algorithms/edit/revert", {"path": ADAPTER})["version"]["changed"], 0)
        self.assertEqual(text_of("edit", ADAPTER), src)

    def test_replaced_texts_are_kept(self):
        self.version("kept")
        src, d = text_of("kept", ADAPTER), TMP / "algorithms/kept"
        r = self.ok("POST", "algorithms/kept/save", {"path": ADAPTER, "text": src + "# mine\n"})
        self.assertRegex(r["kept"], r"^old/\d{8}_\d{6}$")
        self.assertEqual((d / r["kept"] / ADAPTER).read_text(encoding="utf-8"), src)
        # an upload replaces the user's own text
        up = {"name": "magneton.py", "data_base64": base64.b64encode(b"# new\n").decode()}
        r = self.ok("POST", "algorithms/kept/upload", up)
        self.assertEqual((d / r["kept"] / ADAPTER).read_text(encoding="utf-8"), src + "# mine\n")
        self.assertIsNone(self.ok("POST", "algorithms/kept/upload", up)["kept"])      # the same text again
        r = self.ok("POST", "algorithms/kept/revert", {"path": ADAPTER})
        self.assertEqual((d / r["kept"] / ADAPTER).read_text(encoding="utf-8"), "# new\n")
        self.assertIsNone(self.ok("POST", "algorithms/kept/revert", {"path": ADAPTER})["kept"])
        self.assertIsNone(self.ok("POST", "algorithms/kept/save", {"path": "magneton_runner/n.py", "text": "x = 1"})["kept"])
        self.assertEqual(len(list((d / "old").iterdir())), 3)
        self.assertEqual(self.ok("GET", "algorithms/kept/diff")["changed"], 1)      # old/ is no part of the version

    def test_of_two_saves_at_the_same_moment_one_is_refused(self):
        self.version("twice")
        for n in range(4):
            f = self.ok("GET", f"algorithms/twice/file?path={MODEL}")
            texts = [f["text"] + " " * (2 * n + i + 1) for i in (0, 1)]
            with ThreadPoolExecutor(2) as ex:
                got = list(ex.map(lambda t: call("POST", "algorithms/twice/save", {"path": MODEL, "text": t, "md5": f["md5"]}), texts))
            self.assertEqual(sorted(x[0] for x in got), [200, 400], got)
            self.assertIn("another window", next(x[1]["error"] for x in got if x[0] == 400))
            self.assertEqual(text_of("twice", MODEL), texts[[x[0] for x in got].index(200)])

    def test_a_write_that_fails_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "x.py"
            A.write(f, b"old")
            with mock.patch.object(A.os, "replace", side_effect=OSError(28, "No space left on device")):
                self.assertRaises(OSError, A.write, f, b"new")
            self.assertEqual([(p.name, p.read_bytes()) for p in Path(td).iterdir()], [("x.py", b"old")])

    def test_a_new_option_of_the_code_appears(self):
        src = text_of("builtin", ADAPTER)
        self.version("newopt", {ADAPTER: src.replace("log_domain: bool = True,", "log_domain: bool = True, bonus: float = 0.25,")
                                .replace("max_cardinality: int = 3", "max_cardinality: int = 2")})
        o = {x["key"]: x for x in self.ok("GET", "algorithms?version=newopt")["options"]}
        self.assertEqual((o["bonus"]["default"], o["bonus"]["type"], o["max_cardinality"]["default"]), (0.25, "number", 2))
        for version, more, words in (("builtin", {"options": {"bonus": 1}}, "has no option 'bonus'"),
                                     ("newopt", {"options": {"tau": 7}}, "from 0 to 1"),
                                     ("builtin", {"options": {"interaction": "maybe"}}, "choose multiply"),
                                     ("builtin", {"run": "built-in"}, "run name"),
                                     ("builtin", {"cases": ["a/b/low/c"]}, "not finished or not in this experiment"),
                                     ("builtin", {"protocols": ["all"]}, "protocols: choose from window")):
            self.refused(f"exp/{EXP.name}/magneton", {"run": "x", "version": version, **more}, words)

    def test_upload(self):
        self.version("up")
        src = text_of("up", ADAPTER)

        def body(name, data, **more):
            return {"name": name, "data_base64": base64.b64encode(data).decode(), **more}

        def pack(files: dict, change=None) -> bytes:
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in files.items():
                    i = zipfile.ZipInfo(name)
                    i.compress_type = zipfile.ZIP_DEFLATED
                    if change:
                        change(i)
                    z.writestr(i, data)
            return b.getvalue()
        r = self.ok("POST", "algorithms/up/upload", body("magneton.py", (src + "# one\r\n").encode()))
        self.assertEqual((r["changed"], text_of("up", ADAPTER)), ([ADAPTER], src + "# one\n"))
        self.refused("algorithms/up/upload", body("__init__.py", b""), "choose a file with content")
        self.refused("algorithms/up/upload", body("__init__.py", b"#"), "several files are called")
        self.refused("algorithms/up/upload", body("new.py", b"#"), "has no file new.py")
        r = self.ok("POST", "algorithms/up/upload", body("new.py", b"#", path="magneton_runner/"))
        self.assertEqual(r["added"], ["magneton_runner/new.py"])
        self.refused("algorithms/up/upload", body("magneton.py", b"def ("), "magneton.py, line 1: ")
        self.refused("algorithms/up/upload", body("x.exe", b"MZ"), "choose a .py, .json or .md file")
        self.refused("algorithms/up/upload", {"name": "magneton.py", "data_base64": "%%%"}, "did not arrive complete")
        # a GitHub style archive: wrapping folder, unknown folders and other file types are left out and named
        good = {"proj-main/" + ADAPTER: src + "# two\n", "proj-main/README.md": "x",
                "proj-main/alg_sfl_based/spectrum.png": b"\x89PNG", "proj-main/magneton_runner/new2.json": "{}",
                "proj-main/" + MODEL: text_of("up", MODEL), "proj-main/old/magneton_runner/x.py": "(",
                "proj-main/unified_sim/translate/insight_to_algorithm_input.py": "x = 1\n"}
        r = self.ok("POST", "algorithms/up/upload", body("a.zip", pack(good)))
        self.assertEqual((r["added"], r["changed"], r["same"]), (["magneton_runner/new2.json"], [ADAPTER], 1))
        self.assertEqual(sorted(x["path"] for x in r["ignored"]),
                         ["proj-main/README.md", "proj-main/alg_sfl_based/spectrum.png", "proj-main/old/magneton_runner/x.py",
                          "proj-main/unified_sim/translate/insight_to_algorithm_input.py"])
        before = self.ok("GET", "algorithms/up/diff")["text"]
        for files, words, change in (
                ({"magneton_runner/../../x.py": ""}, "unsafe path", None), ({"/magneton_runner/x.py": ""}, "unsafe path", None),
                ({"magneton_runner\\x.py": ""}, "unsafe path", None), ({"C:/magneton_runner/x.py": ""}, "unsafe path", None),
                ({"magneton_runner/x.py": "/etc/passwd"}, "link", lambda i: setattr(i, "external_attr", 0o120777 << 16)),
                ({"src/x.py": ""}, "none of the folders", None), ({"magneton_runner/x.txt": ""}, "no .py, .json or .md", None),
                ({"a/magneton_runner/x.py": "", "b/magneton_runner/x.py": ""}, "more than one copy", None),
                ({"magneton_runner/ok.py": "x = 1", "magneton_runner/bad.py": "x = ("}, "bad.py, line 1", None),
                ({"magneton_runner/big.py": "#" * (3 << 20)}, "limits are 2 MB", None),
                ({f"magneton_runner/f{i}.py": "" for i in range(3001)}, "more than 3000 files", None)):
            self.refused("algorithms/up/upload", body("a.zip", pack(files, change)), words)
        self.refused("algorithms/up/upload", body("a.zip", b"not a zip"), "not a .zip")
        self.assertEqual(self.ok("GET", "algorithms/up/diff")["text"], before)      # all or none
        self.refused("algorithms/builtin/upload", body("a.zip", pack(good)), "read-only")

    def test_active_and_trash(self):
        self.version("act")
        self.assertTrue(self.ok("POST", "algorithms/act/activate", {})["warning"])
        self.assertEqual(self.ok("GET", "algorithms")["active"], "act")
        self.assertEqual(self.ok("GET", "algorithms/active/files")["version"], "act")
        self.assertEqual(self.ok("GET", "algorithms/act/used")["experiments"], [])
        d = TMP / "experiments/uses_act"
        d.mkdir()
        (d / "experiment.json").write_text(json.dumps({"algorithm": {"version": "act", "auto": True}}))
        self.assertEqual(self.ok("GET", "algorithms/act/used"), {"version": "act", "experiments": ["uses_act"]})
        self.assertEqual(self.ok("GET", "algorithms/builtin/used")["experiments"], [EXP.name])
        shutil.rmtree(d)
        r = self.ok("POST", "algorithms/act/trash", {})
        self.assertEqual(r["active"], "builtin")
        self.assertEqual(call("GET", "algorithms/act/files")[0], 400)
        self.assertTrue((TMP / "trash" / r["id"] / "code" / ADAPTER).is_file())
        self.refused("algorithms/builtin/trash", {}, "read-only")

    def test_posts_of_other_web_pages_are_refused(self):
        self.version("csrf")
        for path in [f"algorithms/csrf/{x}" for x in ("duplicate", "save", "upload", "revert", "activate", "test", "trash")] + \
                [f"exp/{EXP.name}/magneton"]:
            code, out = call("POST", path, b"x=1", "text/plain")
            self.assertEqual((code, out.get("error")), (400, "send JSON"), path)
        self.assertEqual(self.ok("GET", "algorithms")["active"], "builtin")


class Runs(Case):
    @classmethod
    def setUpClass(cls):
        c = cls("test_builtin_equals_the_simulation_stage_and_an_unchanged_copy_equals_builtin")
        c.assertEqual(c.run_stage("b", "builtin")["state"], "done")

    def test_builtin_equals_the_simulation_stage_and_an_unchanged_copy_equals_builtin(self):
        self.version("copy")
        self.assertEqual(self.run_stage("c", "copy")["state"], "done")
        scores, n = {r: self.scores(r) for r in ("b", "c")}, 0
        for cid in IDS:
            told = C.load_json(EXP / "cases" / cid / "score.json")
            for proto, sub in RESULTS.items():
                for arm in ARMS:
                    stage = C.load_json(EXP / "cases" / cid / sub / f"{arm}.json")
                    stage.pop("runtime_s")
                    b, c = self.result("b", cid, proto, arm), self.result("c", cid, proto, arm)
                    self.assertEqual(b, c)
                    for r in (stage, b):      # the only other difference: where the extra symptom model lies
                        r["options"].pop("symptom_model_extra", None)
                    self.assertEqual(stage, b, (cid, proto, arm))
                    if told["label"]["scoreable"]:
                        n += 1
                        want = told["arms" if proto == "window" else "arms_onset"][arm]
                        for r in scores.values():
                            got = r[cid, proto, arm]
                            self.assertEqual([got[k] for k in ("status", "rank", "universe", "top1", "top3", "top10", "rr")],
                                             [str(want[k]) for k in ("status", "rank", "universe", "top1", "top3", "top10", "rr")])
        self.assertEqual({len(r) for r in scores.values()}, {n})
        s = C.load_json(runs() / "b/summary.json")
        self.assertEqual((s["version"], s["variant"], s["state"], s["n_cases"], s["n_crashes"], s["foreign_modules"]),
                         ("builtin", "repaired", "done", len(IDS), 0, []))
        self.assertEqual(set(s["case_seconds"]), set(IDS))
        self.assertEqual(s["code_md5"], C.load_json(runs() / "c/summary.json")["code_md5"])
        self.assertLessEqual(s["started"], s["finished"])
        c = self.ok("GET", f"exp/{EXP.name}/magneton/compare?b=c")
        both = [r for r in c["rows"] if r["b"]]      # the stage also has the inputs with original codes when the layer was on
        self.assertEqual((c["a"]["run"], c["b"]["run"], len(both)), ("built-in", "c", n))
        self.assertEqual({r["delta"] for r in both}, {0})
        self.assertTrue(all(x["a"] == x["b"] and x["same"] == x["n"] for x in c["summary"]))
        self.assertEqual(self.ok("GET", f"exp/{EXP.name}/magneton/compare?a=b&b=c")["code"], {"same": True, "files": []})
        self.refused(f"exp/{EXP.name}/magneton", {"run": "b"}, "exists already")

    def test_a_changed_symptom_model_changes_the_answers_and_shows_in_the_comparison(self):
        m = json.loads(text_of("builtin", MODEL))
        for e in m["modelled_symptoms"]:
            if e["type"] in ("lof", "link_down", "rf_marginal", "low_rssi"):
                e["categorical_error"] = 0.2
        m["duration_bounds"] = [60.0, 7200.0]
        self.version("weights", {MODEL: json.dumps(m, indent=1)})
        self.run_stage("w", "weights")
        old, new = ([self.result(r, cid, "window", "magneton")["ranking"] for cid in IDS] for r in ("b", "w"))
        self.assertNotEqual(old, new)
        c = self.ok("GET", f"exp/{EXP.name}/magneton/compare?a=b&b=w")
        self.assertEqual([f["path"] for f in c["code"]["files"]], [MODEL])
        self.assertIn("+  7200.0", c["code"]["files"][0]["diff"])
        self.assertEqual(sum(x["better"] + x["worse"] for x in c["summary"]), sum(r["delta"] != 0 for r in c["rows"]))
        self.assertNotEqual(c["a"]["code_md5"], c["b"]["code_md5"])

    def test_crashes_are_recorded_and_the_rest_goes_on(self):
        a, b, c, d = [x for x in IDS if C.load_json(EXP / "cases" / x / "score.json")["label"]["scoreable"]
                      and C.load_json(EXP / "cases" / x / "results/magneton.json")["status"] == "ok"][:4]
        src = text_of("builtin", ADAPTER)
        self.assertEqual(src.count(ENTRY), 1)
        # an error, a hard exit, a result with a wrong form, and an error that the adapter itself catches
        self.version("bad", {ADAPTER: src.replace(ENTRY, f"        if case.case_id == {a!r}: raise RuntimeError('on purpose')\n"
                                                         f"        if case.case_id == {b!r}: os._exit(3)\n" + ENTRY)
                             .replace("        ranking = ranking_from_diagnoses(out, names)\n",
                                      "        ranking = ranking_from_diagnoses(out, names)\n"
                                      f"        if case.case_id == {c!r}: ranking[0].id = 'x'\n"
                                      f"        if case.case_id == {d!r}: raise KeyError('caught')\n")})
        st = self.run_stage("bad", "bad")
        s, rows = C.load_json(runs() / "bad/summary.json"), self.scores("bad")
        self.assertEqual((st["state"], s["n_cases"]), ("done", len(IDS)))
        self.assertEqual([x["case_id"] for x in s["crashes"][:8]], [a] * 4 + [b] * 4)
        self.assertEqual({x["case_id"] for x in s["crashes"]}, {a, b, c, d})
        self.assertEqual(s["n_crashes"], len(s["crashes"]))
        place = r"\(magneton_runner/adapters/magneton.py line \d+"
        for cid, text in ((a, "RuntimeError: on purpose " + place), (b, "the process ended with code 3"),
                          (c, "the result file has a wrong form: ValueError"), (d, "KeyError: 'caught' " + place)):
            r, label = self.result("bad", cid, "window", "magneton"), C.load_json(EXP / "cases" / cid / "score.json")["label"]
            self.assertEqual((r["status"], r["ranking"]), ("crashed", []))
            self.assertRegex(next(x["error"] for x in s["crashes"] if x["case_id"] == cid), text)
            self.assertEqual(int(rows[cid, "window", "magneton"]["rank"]), label["universe"] + 1)
        other = next(x for x in IDS if x not in (a, b, c, d))
        want = C.load_json(EXP / "cases" / other / "results/magneton.json")
        self.assertEqual(self.result("bad", other, "window", "magneton")["ranking"], want["ranking"])
        # a version that cannot even be imported: the stage fails with the reason, nothing is listed, the server lives
        self.ok("POST", "algorithms/bad/save", {"path": ADAPTER, "text": src.replace("_EPS = 1e-5", "_EPS = 1 / 0")})
        st = self.run_stage("import", "bad")
        self.assertEqual(st["state"], "failed")
        self.assertIn(f"ZeroDivisionError: division by zero ({ADAPTER} line 50: _EPS = 1 / 0)", st["error"])
        self.assertFalse((runs() / "import").exists())
        self.assertNotIn("algorithms", self.ok("GET", "health")["failed"])
        # a version that reaches for the built-in code: the program notices where its modules came from
        leak = src.replace("\nensure_paths()\n", f"\nensure_paths()\nimport sys\nsys.path.insert(0, {str(C.CODE)!r})\n")
        self.assertNotEqual(leak, src)
        self.ok("POST", "algorithms/bad/save", {"path": ADAPTER, "text": leak})
        st = self.run_stage("leak", "bad")
        self.assertEqual(st["state"], "failed")
        self.assertIn("did not come from the version", st["error"])
        self.assertIn(f"alg_sfl_based.sfl_based_helpers from {C.CODE}", st["error"])

    def program(self, *args, **kw) -> subprocess.Popen:
        return subprocess.Popen([C.PY, "-B", str(APP / "magneton_rerun.py"), "--work", str(EXP), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, env=dict(os.environ, MWU_DATA=str(TMP)), **kw)

    def test_command_line_of_the_first_dashboard(self):
        cases = json.dumps(IDS[:2])
        for args in (["--tag", "old", "--tau", "0.4", "--conflict-gate", "threshold", "--interaction", "off"],
                     ["--run", "new", "--options-json", '{"tau": "0.4", "interaction": "off"}']):
            p = self.program(*args, "--version", "builtin", "--cases-json", cases)
            out = p.communicate(timeout=300)[0]
            self.assertEqual(p.returncode, 0, out)
            self.assertEqual(sum(ln.startswith("[") for ln in out.splitlines()), 8, out)
        a, b = (C.load_json(runs() / r / "summary.json") for r in ("old", "new"))
        self.assertEqual((a["options"], a["results"]), (b["options"], b["results"]))
        self.assertEqual((a["options"]["tau"], a["options"]["interaction"], a["n_cases"]), (0.4, "off", 2))
        p = self.program("--run", "x", "--options-json", '{"taus": 1}')
        self.assertIn("has no option 'taus'", p.communicate(timeout=300)[0])
        self.assertEqual((p.returncode, (runs() / "x").exists()), (1, False))

    def test_long_case_list_and_the_protocols_with_original_codes(self):
        """The first case gets the folder orig/ that the original codes layer makes (here a copy of its onset input)."""
        shutil.copytree(EXP / "cases" / IDS[0] / "onset", EXP / "cases" / IDS[0] / "orig")
        cmd = A.command(EXP, "long", "builtin", {}, IDS[:2] * 1000, "onset,window_orig")      # too long for one argument
        self.assertTrue(cmd[-1].startswith("@"))
        p = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, MWU_DATA=str(TMP)), timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        s = C.load_json(runs() / "long/summary.json")
        self.assertEqual((s["n_cases"], s["protocols"], s["n_crashes"]), (2, ["onset", "window_orig"], 0))
        a, b = (self.result("long", IDS[0], proto, "magneton") for proto in ("onset", "window_orig"))
        self.assertEqual(a, b)
        self.assertFalse((runs() / "long" / IDS[1] / "window_orig").exists())
        shutil.rmtree(EXP / "cases" / IDS[0] / "orig")

    def test_the_code_inputs_run_when_the_experiment_has_them(self):
        with tempfile.TemporaryDirectory() as td:
            for layer, want in (("0", False), ("1", True)):
                d = Path(td, layer)
                d.mkdir()
                (d / "cases.csv").write_text(f"case_id,orig_layer\na/b/low/P-01,{layer}\n")
                cmd = A.command(d, "r", "builtin", {})
                self.assertEqual("--protocols" in cmd, want)
            self.assertEqual(cmd[cmd.index("--protocols") + 1], "window,onset,window_orig,onset_orig")
            self.assertEqual(A.command(d, "r", "builtin", {}, None, "onset")[-1], "onset")      # the user's choice counts

    def test_the_unpacked_inputs_go_after_each_case(self):
        code = (f"import sys, os\nsys.path.insert(0, {str(APP)!r})\nimport magneton_rerun as M\nfrom pathlib import Path\n"
                "import tempfile\ntd = Path(tempfile.mkdtemp())\nseen = []\n"
                "def work(job):\n    assert not list(td.iterdir()), 'left over'\n    job['tmp'].mkdir()\n"
                "    (job['tmp'] / 'x').write_text('x')\n    if job['id'] == 1: os._exit(3)\n"
                "def done(job, s, why):\n    seen.append((job['id'], (job['tmp'] / 'x').is_file(), why))\n"
                "M.processes([{'id': i, 'tmp': td / str(i)} for i in range(3)], 1, 60, work, done)\n"
                "assert seen == [(0, True, None), (1, True, 'the process ended with code 3'), (2, True, None)], seen\n"
                "assert not list(td.iterdir())\ntd.rmdir()")
        p = subprocess.run([C.PY, "-B", "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_stop_keeps_the_finished_cases(self):
        src, first = text_of("builtin", ADAPTER), IDS[0]
        self.version("slow", {ADAPTER: src.replace(ENTRY, f"        while case.case_id != {first!r}: pass\n" + ENTRY)})
        for n, delay in enumerate((0.005, 1)):      # while the next case's process is being made, and later
            p = self.program("--run", f"stopped{n}", "--version", "slow", "--cases-json", json.dumps(IDS[:3]),
                             start_new_session=True)
            lines = 0
            for ln in p.stdout:
                lines += ln.startswith("[1/3]")
                if lines == 4:
                    break
            time.sleep(delay)
            os.killpg(p.pid, signal.SIGTERM)      # as the stop button: the whole group, more than once
            os.killpg(p.pid, signal.SIGTERM)
            p.communicate(timeout=60)
            s = C.load_json(runs() / f"stopped{n}/summary.json")
            self.assertEqual((p.returncode, s["state"], list(s["case_seconds"])), (143, "stopped", [first]))
            self.assertEqual([x for x in (EXP / "tmp").glob("magneton_*") if x.is_dir()], [])
            self.assertEqual(subprocess.run(["pgrep", "-f", f"stopped{n}"], capture_output=True, text=True).stdout, "")


class TestButton(Case):
    def wait(self, v: str) -> dict:
        while True:
            t = self.ok("GET", f"algorithms/{v}/tests")
            if t["state"] != "running":
                return t
            time.sleep(0.5)

    def test_passes_for_a_copy_and_fails_for_a_spoilt_version(self):
        self.version("tested")
        self.assertEqual(self.ok("GET", "algorithms/tested/tests")["state"], "none")
        self.ok("POST", "algorithms/tested/test", {})
        self.refused("algorithms/tested/test", {}, "still running")
        self.refused("algorithms/tested/trash", {}, "wait for the running test")
        t = self.wait("tested")
        state = {c["name"]: c["state"] for c in t["checks"]}
        self.assertEqual((t["state"], t["stale"], state["import"], state["smoke run"]), ("passed", False, "passed", "passed"), t)
        self.assertGreaterEqual(sum(s == "passed" for s in state.values()), 14)
        self.assertNotIn("failed", state.values())
        src = text_of("tested", ADAPTER)
        text = src.replace("return log_const + math.log(best)", "return math.log(best)")
        r = self.ok("POST", "algorithms/tested/save", {"path": ADAPTER, "text": text})
        self.assertTrue(r["version"]["tests"]["stale"])
        self.ok("POST", "algorithms/tested/test", {})
        t = self.wait("tested")
        self.assertEqual((t["state"], t["stale"]), ("failed", False))
        self.assertIn("log_likelihood", t["summary"])

    def test_time_limit_and_hard_exit(self):
        src = text_of("builtin", ADAPTER)
        for name, line, words in (("endless", "while True: pass", "time limit of 6 s"),
                                  ("exit", "os._exit(5)", "ended with code 5")):
            self.version(name, {ADAPTER: src.replace("_EPS = 1e-5", f"_EPS = 1e-5\n{line}")})
            with mock.patch.multiple(C, DATA=TMP, ALGOS=TMP / "algorithms", EXP=TMP / "experiments"):
                A.start_test(name, 6 if name == "endless" else 120)
                A.TESTING[name].join(180)
                t = A.tests_of(name, "")
            self.assertEqual(t["state"], "failed")
            self.assertIn(words, t["summary"])
        self.assertEqual(list(Path(tempfile.gettempdir()).glob("magneton_test_*")), [])
        self.assertNotIn("algorithms", self.ok("GET", "health")["failed"])


if __name__ == "__main__":
    unittest.main()
