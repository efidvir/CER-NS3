"""Tests of mwdash/files.py on the real experiment e2e and on temporary files, through the real HTTP server.

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p "test_files.py"
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import os
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from mwdash import config, files, http  # noqa: E402

E2E = config.EXP / "e2e"
CASE = "cases/generator_orig_rf/resilient__s002_n190/low/P-17"
tmp: tempfile.TemporaryDirectory
server: http.Server


def setUpModule():
    global tmp, server
    tmp = tempfile.TemporaryDirectory()
    files.VIEW = Path(tmp.name, "view")
    server = http.Server(("127.0.0.1", 0), http.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def tearDownModule():
    server.shutdown()
    server.server_close()
    files.VIEW = files.CACHE / "view"
    tmp.cleanup()


def ask(path: str, /, **q):
    """-> status, headers, body"""
    url = f"http://127.0.0.1:{server.server_address[1]}/api/{path}" + ("?" + urllib.parse.urlencode(q) if q else "")
    try:
        with urllib.request.urlopen(url, timeout=120) as a:
            return a.status, a.headers, a.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def get(path: str, /, **q):
    code, _, b = ask(path, **q)
    return code, json.loads(b)


@unittest.skipUnless((E2E / "experiment.json").is_file(), "no experiment e2e")
class Real(unittest.TestCase):
    """Everything the viewer shows of e2e is what the plain Python readers give."""

    def view(self, path: str, /, **q) -> dict:
        code, a = get("view", root="exp:e2e", path=path, **q)
        self.assertEqual(code, 200, a)
        return a

    def test_ls(self):
        _, a = get("ls", root="exp:e2e")
        names = [x["name"] for x in a]
        self.assertIn("cases.csv", names)
        self.assertFalse({"code", "tmp"} & set(names))
        self.assertEqual([x["dir"] for x in a], sorted((x["dir"] for x in a), reverse=True))
        self.assertTrue(all(set(x) == {"name", "dir", "size", "modified"} for x in a))
        c = next(x for x in a if x["name"] == "cases.csv")
        self.assertEqual((c["size"], c["modified"]), ((E2E / "cases.csv").stat().st_size, int((E2E / "cases.csv").stat().st_mtime)))
        self.assertIsNone(next(x for x in a if x["dir"])["size"])

    def test_csv(self):
        want = list(csv.reader(io.StringIO((E2E / "cases.csv").read_text(encoding="utf-8"), newline="")))
        a = self.view("cases.csv")
        self.assertEqual((a["kind"], a["columns"], a["rows"], a["total"], a["more"]), ("csv", want[0], want[1:], 10, False))
        self.assertEqual(self.view("cases.csv", offset=8, limit=1)["rows"], want[9:10])
        with gzip.open(E2E / CASE / "events.csv.gz", "rt", encoding="utf-8", newline="") as f:
            want = list(csv.reader(f))
        a = self.view(f"{CASE}/events.csv.gz", offset=6300, limit=1000)
        self.assertEqual((a["columns"], a["rows"], a["total"]), (want[0], want[6301:], len(want) - 1))

    def test_json_jsonl_text(self):
        self.assertEqual(self.view(f"{CASE}/truth.json")["data"], json.loads((E2E / CASE / "truth.json").read_text()))
        want = [json.loads(x) for x in (E2E / "progress.jsonl").read_text().splitlines()]
        a = self.view("progress.jsonl", offset=2, limit=3)
        self.assertEqual((a["rows"], a["total"], a["more"]), (want[2:5], len(want), True))
        want = (E2E / "logs/stage_report.log").read_text().splitlines()
        a = self.view("logs/stage_report.log")
        self.assertEqual((a["kind"], a["lines"], a["total"]), ("text", want, len(want)))
        a = self.view("logs/stage_report.log", offset=-5)
        self.assertEqual((a["lines"], a["offset"], a["more"]), (want[-5:], len(want) - 5, False))

    def test_big_json_in_one_line(self):
        p = f"{CASE}/algorithm_input.json.gz"
        a = self.view(p, limit=1000)
        self.assertEqual((a["kind"], a["broken_into_lines"], a["cut"]), ("text", True, 0))
        text, at = a["lines"], 1000
        while a["more"]:
            a = self.view(p, limit=1000, offset=at)
            text += a["lines"]
            at += 1000
        self.assertEqual(len(text), a["total"])
        with gzip.open(E2E / CASE / "algorithm_input.json.gz", "rt", encoding="utf-8") as f:
            self.assertEqual(json.loads("\n".join(text)), json.load(f))

    def test_archive(self):
        p = E2E / CASE / "insight.tgz"
        a = self.view(f"{CASE}/insight.tgz")
        with tarfile.open(p) as t:
            want = {m.name: m.size for m in t if m.isreg()}
            self.assertEqual((a["kind"], {e["name"]: e["size"] for e in a["entries"]}), ("archive", want))
            big = max(want, key=want.get)
            for n in (big, "MWU/ne_map.csv", "MWU/writer_meta.json"):
                data = t.extractfile(n).read()
                a = self.view(f"{CASE}/insight.tgz", entry=n, limit=2)
                if n == big:
                    ln = data.splitlines()
                    self.assertEqual((a["kind"], a["rows"], a["total"]), ("jsonl", [json.loads(x) for x in ln[:2]], len(ln)))
                    t0 = time.perf_counter()
                    a = self.view(f"{CASE}/insight.tgz", entry=n, offset=len(ln) - 1)
                    self.assertLess(time.perf_counter() - t0, 3)
                    self.assertEqual(a["rows"], [json.loads(ln[-1])])
                elif n.endswith(".csv"):
                    self.assertEqual((a["kind"], a["total"]), ("csv", len(data.splitlines()) - 1))
                else:
                    self.assertEqual(a["data"], json.loads(data))
                code, h, b = ask("raw", root="exp:e2e", path=f"{CASE}/insight.tgz", entry=n, dl=1)
                self.assertEqual((code, b == data), (200, True))
                self.assertIn(n.rsplit("/", 1)[1], h["Content-Disposition"])

    def test_gz_inside_an_archive(self):
        with tarfile.open(E2E / "exports/e2e_dataset.tar.gz") as t:
            n = next(m.name for m in t if m.name.endswith("truth.json.gz") or m.name.endswith(".csv.gz")
                     or m.name.endswith("algorithm_input.json.gz"))
            data = t.extractfile(n).read()
        a = self.view("exports/e2e_dataset.tar.gz", entry=n, limit=1)
        self.assertEqual((a["size"], a["decoded_size"]), (len(data), len(gzip.decompress(data))))
        self.assertEqual(ask("raw", root="exp:e2e", path="exports/e2e_dataset.tar.gz", entry=n)[2], data)

    def test_parquet(self):
        import pandas as pd
        want = pd.read_parquet(E2E / "reports/data/results.parquet")
        a = self.view("reports/data/results.parquet", offset=10, limit=20)
        self.assertEqual((a["kind"], a["columns"], a["total"], len(a["rows"]), a["more"]), ("csv", list(want), len(want), 20, True))
        i = a["columns"].index("case_id")
        self.assertEqual([r[i] for r in a["rows"]], list(want["case_id"][10:30]))
        self.assertEqual(self.view("reports/data/results.parquet", offset=len(want))["rows"], [])

    def test_binary_and_image(self):
        self.assertEqual(self.view("reports/summary.docx")["kind"], "binary")
        png = next((E2E / "reports").rglob("*.png")).relative_to(E2E).as_posix()
        self.assertEqual(self.view(png)["kind"], "image")
        code, h, b = ask("raw", root="exp:e2e", path=png)
        self.assertEqual((code, h["Content-Type"], b), (200, "image/png", (E2E / png).read_bytes()))
        self.assertIn("sandbox", h["Content-Security-Policy"])

    def test_raw(self):
        code, h, b = ask("raw", root="exp:e2e", path="cases.csv", dl=1)
        self.assertEqual((code, b), (200, (E2E / "cases.csv").read_bytes()))
        self.assertIn("attachment", h["Content-Disposition"])
        self.assertIsNone(ask("raw", root="exp:e2e", path="cases.csv")[1]["Content-Disposition"])
        self.assertIn("attachment", ask("raw", root="exp:e2e", path=f"{CASE}/events.csv.gz")[1]["Content-Disposition"])

    def test_export(self):
        code, h, b = ask("export", root="exp:e2e", path="reports")
        self.assertEqual((code, h["Content-Type"]), (200, "application/gzip"))
        self.assertIn("e2e__reports.tar.gz", h["Content-Disposition"])
        with tarfile.open(fileobj=io.BytesIO(b)) as t:
            got = {m.name: m.size for m in t if m.isreg()}
        d = E2E / "reports"
        self.assertEqual(got, {f"e2e__reports/{f.relative_to(d).as_posix()}": f.stat().st_size for f in d.rglob("*") if f.is_file()})

    def test_site(self):
        html = (E2E / "reports/dashboard.html").read_bytes()
        for p in ("reports/dashboard.html", "dashboard.html"):
            code, h, b = ask(f"exp/e2e/site/{p}")
            self.assertEqual((code, h["Content-Type"], b), (200, "text/html", html))
        png = next((E2E / "reports/figures").rglob("*.png")).relative_to(E2E / "reports").as_posix()
        self.assertEqual(ask(f"exp/e2e/site/reports/{png}")[2], ask(f"exp/e2e/site/{png}")[2])
        for p in ("reports/nope.html", "../../../etc/passwd", "%2e%2e/%2e%2e/%2e%2e/etc/passwd", "code/BUILD_INFO.json"):
            self.assertEqual(ask(f"exp/e2e/site/{p}")[0], 400, p)

    def test_paths_stay_inside(self):
        for root, path in (("exp:e2e", "../../../etc/passwd"), ("exp:e2e", "/../../etc/passwd"), ("exp:e2e", "code/BUILD_INFO.json"),
                           ("exp:e2e", "cases/../../../cache"), ("code", "../bin/mw-unified"), ("code", "unified_sim/../../app/server.py"),
                           ("exp:..", "x"), ("exp:nope", "x"), ("algo:nope", "x"), ("algo:../x", "y"), ("", "x"), ("/etc", "passwd"),
                           ("exp:e2e", "a\0b"), ("exp:e2e", "x" * 300), ("exp:e2e", "x/" * 3000), ("exp:e2e", "cases")):
            for p in ("view", "raw"):
                code, a = get(p, root=root, path=path)
                self.assertEqual(code, 400, (p, root, path[:40]))
                self.assertTrue(a["error"])
        for p in ("ls", "export"):
            self.assertEqual(get(p, root="exp:e2e", path="code")[0], 400)
            self.assertEqual(get(p, root="exp:e2e", path="cases.csv")[0], 400)

    def test_code_root(self):
        _, a = get("view", root="code", path="unified_sim/cc/mw-unified.cc", offset=0, limit=2)
        self.assertEqual((a["kind"], a["lines"][0][:16]), ("text", "/* mw-unified.cc"))
        self.assertEqual(get("view", root="algo:builtin", path="BUILD_INFO.json")[1]["kind"], "json")


class Made(unittest.TestCase):
    """Files that e2e does not have: damaged, hostile, odd."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = Path(self.t.name, "experiments/x1")
        self.d.mkdir(parents=True)
        (self.d / "experiment.json").write_text("{}")
        p = mock.patch.object(config, "EXP", self.d.parent)
        p.start()
        self.addCleanup(p.stop)

    def view(self, name: str, data: bytes | None = None, /, want: int = 200, **q) -> dict:
        if data is not None:
            (self.d / name).write_bytes(data)
        code, a = get("view", root="exp:x1", path=name, **q)
        self.assertEqual(code, want, a)
        return a

    def test_odd_content(self):
        self.assertEqual(self.view("a.json", b'{"x":NaN,"y":[1,Infinity]}')["data"], {"x": None, "y": [1, "Infinity"]})
        self.assertEqual(self.view("half.json", b'{"x": [1, 2')["lines"], ['{"x": [1, 2'])
        self.assertEqual(self.view("e.csv", b"")["columns"], [])
        self.assertEqual(self.view("h.csv", b"a,b\n")["total"], 0)
        a = self.view("q.csv", b'a,b\n1,"x\ny"\n2,z')
        self.assertEqual((a["rows"], a["total"]), ([["1", "x\ny"], ["2", "z"]], 2))
        self.assertEqual(self.view("b.jsonl", b'{"a":1}\nnot json\n{"a":NaN}')["rows"], [{"a": 1}, {"not_json": "not json"}, {"a": None}])
        self.assertEqual(self.view("e.log", b"")["lines"], [])
        a = self.view("long.log", b"x" * 5000 + b"\nshort\r\n")
        self.assertEqual((a["cut"], len(a["lines"][0]), a["lines"][1], a["total"]), (1, 4000, "short", 2))
        self.assertEqual(self.view("latin.txt", "caf\xe9".encode("latin-1"))["lines"], ["caf\ufffd"])
        self.assertEqual(self.view("VERSION", "3.45 \u20ac\n".encode())["kind"], "text")
        self.assertEqual(self.view("core", b"\x7fELF\0\0")["kind"], "binary")
        self.assertEqual(self.view("note.gz", gzip.compress(b"hello\n"))["lines"], ["hello"])

    def test_pages(self):
        (self.d / "n.log").write_text("".join(f"{i}\n" for i in range(5000)))
        self.assertEqual(self.view("n.log", offset=10, limit=3)["lines"], ["10", "11", "12"])
        self.assertEqual(len(self.view("n.log", limit=99999)["lines"]), files.PAGE_MAX)
        self.assertEqual(self.view("n.log", offset=9000)["lines"], [])
        for q in ({"offset": "x"}, {"limit": "1.5"}):
            self.view("n.log", want=400, **q)
        with mock.patch.object(files, "PAGE_BYTES", 50_000):     # long rows are cut, and the page keeps all its rows
            (self.d / "long.jsonl").write_text("".join(json.dumps({"i": i, "x": "y" * 30_000}) + "\n" for i in range(9)))
            a = self.view("long.jsonl", limit=5, offset=2)
            self.assertEqual([("i" in r, r.get("bytes")) for r in a["rows"]], [(True, None)] + [(False, 30018)] * 4)
            self.assertEqual((a["total"], a["more"]), (9, True))
        a = self.view("long.csv", b"a,b\n1," + b"z" * 9000 + b"\n2,3\n")
        self.assertEqual(([len(r[1]) for r in a["rows"]], a["cut"]), ([4000, 1], 1))
        with mock.patch.dict(files.COUNT_MAX, {"lines": 10, "csv": 10}):
            (self.d / "n.csv").write_text("a\n" + "1\n" * 500)
            a = self.view("n.csv", limit=2)
            self.assertEqual((a["total"], a["more"]), (None, True))
            self.assertEqual((self.view("n.log", limit=2)["total"], self.view("n.log", offset=4999)["more"]), (None, False))

    def test_damaged_files(self):
        z = gzip.compress(os.urandom(200_000))
        for n, b in (("a.csv.gz", z[:5000]), ("b.csv.gz", b"no gzip"), ("c.tgz", z[:5000]), ("d.tar.gz", b"x"), ("e.zip", b"PK\3\4"),
                     ("f.parquet", b"PAR1xPAR1"), ("g.tar.xz", b"\xfd7zXZ\0"), ("h.tar.bz2", b"BZh9")):
            a = self.view(n, b, want=400)
            self.assertIn("cannot be decoded", a["error"])
        self.assertEqual([x for x in files.VIEW.glob(".*")], [])

    def test_hostile_archives(self):
        """Names that point outside, links and devices: only plain files are listed, and nothing is written by name."""
        with tarfile.open(self.d / "evil.tgz", "w:gz") as t:
            for n, b in (("../../escaped.txt", b"out"), ("/abs.txt", b"abs"), ("ok/a.csv", b"a\n1\n")):
                m = tarfile.TarInfo(n)
                m.size = len(b)
                t.addfile(m, io.BytesIO(b))
            for n, kind, to in (("sym", tarfile.SYMTYPE, "/etc/passwd"), ("hard", tarfile.LNKTYPE, "ok/a.csv"), ("dev", tarfile.CHRTYPE, "")):
                m = tarfile.TarInfo(n)
                m.type, m.linkname = kind, to
                t.addfile(m)
        with zipfile.ZipFile(self.d / "evil.zip", "w") as z:
            z.writestr("../../escaped.txt", "out")
            z.writestr("ok/a.csv", "a\n1\n")
        before = sorted(p for p in Path(self.t.name).rglob("*"))
        self.assertEqual([e["name"] for e in self.view("evil.tgz")["entries"]], ["../../escaped.txt", "/abs.txt", "ok/a.csv"])
        for f in ("evil.tgz", "evil.zip"):
            self.assertEqual(self.view(f, entry="../../escaped.txt")["lines"], ["out"])
            self.assertEqual(self.view(f, entry="ok/a.csv")["rows"], [["1"]])
            code, h, b = ask("raw", root="exp:x1", path=f, entry="../../escaped.txt", dl=1)
            self.assertEqual((code, b), (200, b"out"))
            self.assertIn("''escaped.txt", h["Content-Disposition"])
            for e in ("sym", "hard", "dev", "nope", "ok"):
                self.view(f, want=400, entry=e)
                self.assertEqual(ask("raw", root="exp:x1", path=f, entry=e)[0], 400)
        self.assertEqual(sorted(p for p in Path(self.t.name).rglob("*")), before)
        self.view("experiment.json", want=400, entry="x")
        self.assertEqual(ask("raw", root="exp:x1", path="experiment.json", entry="x")[0], 400)

    def test_links_are_not_followed(self):
        out = Path(self.t.name, "secret.txt")
        out.write_text("secret")
        (self.d / "f.txt").symlink_to(out)
        (self.d / "code").symlink_to(config.CODE, target_is_directory=True)
        (self.d / "tmp").mkdir()
        (self.d / "tmp/scratch.txt").write_text("x")
        (self.d / "sub").mkdir()
        (self.d / "sub/tmp").mkdir()
        (self.d / ".hidden").write_text("x")
        self.assertEqual([x["name"] for x in get("ls", root="exp:x1")[1]], ["sub", "experiment.json"])
        self.assertEqual([x["name"] for x in get("ls", root="exp:x1", path="sub")[1]], ["tmp"])
        self.view("f.txt", want=400)
        self.assertEqual(ask("raw", root="exp:x1", path="f.txt")[0], 400)
        with tarfile.open(fileobj=io.BytesIO(ask("export", root="exp:x1")[2])) as t:
            self.assertEqual(sorted(m.name for m in t), ["x1", "x1/.hidden", "x1/experiment.json", "x1/sub", "x1/sub/tmp"])

    def test_attached_set_is_the_only_link_out_of_the_code(self):
        t = Path(self.t.name)
        (t / "extra/real_x").mkdir(parents=True)
        (t / "extra/real_x/index.csv").write_text("file\na.json\n")
        (t / "code/sets").mkdir(parents=True)
        (t / "code/sets/real_x").symlink_to(t / "extra/real_x", target_is_directory=True)
        (t / "code/sets/etc").symlink_to("/etc", target_is_directory=True)
        with mock.patch.multiple(files, CODE=(t / "code").resolve(), EXTRA=t / "extra"):
            self.assertEqual([x["name"] for x in get("ls", root="code", path="sets")[1]], ["real_x"])
            self.assertEqual(get("view", root="code", path="sets/real_x/index.csv")[1]["rows"], [["a.json"]])
            for p in ("sets/etc/passwd", "sets/real_x/../../../experiments/x1/experiment.json", "../extra/real_x/index.csv"):
                self.assertEqual(get("view", root="code", path=p)[0], 400, p)

    def test_decoded_copies(self):
        """A copy is reused, has a size limit, and old copies go."""
        with mock.patch.multiple(files, VIEW=Path(self.t.name, "v"), COPY_MAX=1000, COPIES=3):
            self.assertIn("larger than", self.view("big.txt.gz", gzip.compress(b"x" * 2000), want=400)["error"])
            for i in range(5):
                self.view(f"c{i}.txt.gz", gzip.compress(b"%d\n" % i))
                time.sleep(0.02)
            self.assertEqual(len(list(files.VIEW.iterdir())), 3)
            f, = (x for x in files.VIEW.iterdir() if x.read_bytes() == b"4\n")
            s = f.stat()
            self.view("c4.txt.gz")
            self.assertEqual((f.stat().st_mtime_ns, f.stat().st_ino), (s.st_mtime_ns, s.st_ino))
            self.assertEqual(self.view("c0.txt.gz")["lines"], ["0"])
            for n in (".half", ".new"):                          # a copy that a stopped container left, and one in work
                (files.VIEW / n).write_text("x")
            os.utime(files.VIEW / ".half", (1, 1))
            self.assertEqual(self.view("c0.txt.gz", gzip.compress(b"new\n"))["lines"], ["new"])
            self.assertEqual([x.name for x in files.VIEW.glob(".*")], [".new"])


if __name__ == "__main__":
    unittest.main()
