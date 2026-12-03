"""mwdash/http.py and mwdash/trash.py: who may ask what, damaged requests, archives, the trash.

    docker exec <container> python -m unittest discover -s /opt/mwu/tests -p "test_http.py"

A server of its own with a data folder of its own; nothing in /data is touched.
"""
from __future__ import annotations

import http.client as http_client
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

APP = Path(os.environ.get("MWU_APP") or Path(__file__).resolve().parent.parent / "app")
sys.path.insert(0, str(APP))
from mwdash import config, files, http, trash  # noqa: E402,F401

CALLS: list[dict] = []
tmp: tempfile.TemporaryDirectory
server: http.Server
#: the folders that the addresses below use, in a data folder of this test
OWN = [mock.patch.object(m, n, None) for m, n in ((config, "EXP"), (trash, "EXP"), (trash, "ALGOS"), (trash, "TRASH"))]


@http.route("POST", "test/post")
def _post(rq):
    CALLS.append(rq.body)
    return {"ok": True}


@http.route("GET", "test/get")
def _get(rq):
    CALLS.append({})
    return {"ok": True}


@http.route("GET", "test/tar")
def _tar(rq):
    return http.TarFiles("in puts", [(__file__, "a/test.py"), ("/no/such/file", "gone")], [("commands.sh", "echo ü\n"), ("MD5SUMS.txt", "")])


def setUpModule():
    global tmp, server
    tmp = tempfile.TemporaryDirectory(prefix="mwdash_http_test_")
    for x, sub in zip(OWN, ("experiments", "experiments", "algorithms", "trash")):
        x.new = Path(tmp.name, sub)
        x.start()
    server = http.Server(("127.0.0.1", 0), http.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def tearDownModule():
    server.shutdown()
    server.server_close()
    for x in OWN:
        x.stop()
    tmp.cleanup()


def raw(text: bytes, limit: float = 10) -> bytes:
    """The answer to these bytes, until the server closes the connection or ``limit`` seconds are over."""
    with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=limit) as s:
        s.sendall(text)
        out = b""
        try:
            while b := s.recv(65536):
                out += b
        except TimeoutError:
            pass
    return out


def ask(method: str, path: str, body: bytes | None = None, **headers):
    """-> status, headers, body"""
    rq = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", method=method, data=body,
                                headers={k.replace("_", "-"): v for k, v in headers.items()})
    try:
        with urllib.request.urlopen(rq, timeout=30) as a:
            return a.status, a.headers, a.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


class Senders(unittest.TestCase):
    def setUp(self):
        CALLS.clear()

    def test_only_json_is_accepted(self):
        """A browser sends the first group without asking the server (no CORS preflight)."""
        for t in ("text/plain", "text/plain; application/json", "text/plain;charset=application/json", "application/jsonp",
                  "application/x-www-form-urlencoded; a=application/json", "multipart/form-data; boundary=application/json",
                  "application/json, text/plain", "", "json"):
            with self.subTest(t):
                code, _, b = ask("POST", "/api/test/post", b"{}", Content_Type=t)
                self.assertEqual((code, json.loads(b)), (400, {"error": "send JSON"}))
        self.assertEqual(CALLS, [])
        for t in ("application/json", "Application/JSON; charset=utf-8", "application/json;charset=utf-8"):
            self.assertEqual(ask("POST", "/api/test/post", b'{"a": 1}', Content_Type=t)[0], 200, t)
        self.assertEqual(CALLS, [{"a": 1}] * 3)

    def test_other_pages_are_refused(self):
        """Sec-Fetch-Site cannot be set by a page; programs on the command line leave it out."""
        for site in ("cross-site", "same-site", "same-origin, cross-site", "new-word"):
            for method, path in (("POST", "/api/test/post"), ("GET", "/api/test/get")):
                for mode in ("no-cors", "cors", "navigate"):
                    with self.subTest(site=site, method=method, mode=mode):
                        code, _, b = ask(method, path, b"{}" if method == "POST" else None, Content_Type="application/json",
                                         Sec_Fetch_Site=site, Sec_Fetch_Mode=mode)
                        self.assertEqual(code, 403)
                        self.assertIn("other web pages", json.loads(b)["error"])
        self.assertEqual(CALLS, [])
        for site in ("same-origin", "none"):
            self.assertEqual(ask("POST", "/api/test/post", b"{}", Content_Type="application/json", Sec_Fetch_Site=site)[0], 200)
            self.assertEqual(ask("GET", "/api/test/get", Sec_Fetch_Site=site)[0], 200)

    def test_a_sandboxed_report_loads_its_figures(self):
        """Its origin is null, so its requests count as those of another page."""
        d = config.EXP / "rep/reports/figures"
        d.mkdir(parents=True)
        (config.EXP / "rep/experiment.json").write_text("{}")
        (d / "a.png").write_bytes(b"png")
        (d.parent / "index.html").write_text("<p>report</p>")
        for path in ("/api/exp/rep/site/figures/a.png", "/api/raw?root=exp:rep&path=reports/figures/a.png"):
            code, h, b = ask("GET", path, Sec_Fetch_Site="cross-site", Sec_Fetch_Mode="no-cors")
            self.assertEqual((code, b, h["Cross-Origin-Resource-Policy"]), (200, b"png", None), path)
        csp = ask("GET", "/api/exp/rep/site/index.html")[1]["Content-Security-Policy"]
        for x in ("sandbox allow-scripts;", "connect-src 'none'", "form-action 'none'", "frame-ancestors 'none'"):
            self.assertIn(x, csp)
        self.assertNotIn("allow-same-origin", csp)
        self.assertEqual(ask("GET", "/api/ls?root=exp:rep", Sec_Fetch_Site="cross-site")[0], 403)

    def test_host(self):
        self.assertEqual(ask("GET", "/api/test/get", Host="evil.example")[0], 403)
        self.assertEqual(ask("GET", "/api/test/get", Host="localhost:8090")[0], 200)
        with mock.patch.dict(os.environ, MWU_ALLOWED_HOSTS="pc1, PC2,"):
            for host, code in (("pc1", 200), ("pc2:8090", 200), ("PC2", 200), ("pc3", 403), ("", 403)):
                self.assertEqual(ask("GET", "/api/test/get", Host=host)[0], code, host)

    def test_an_unread_body_is_never_the_next_request(self):
        """A page may send text to a foreign name of this machine; the text could be a whole request of its own choice."""
        CALLS.clear()
        inner = b"POST /api/test/post HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
        size = b"Content-Length: %d\r\n\r\n" % len(inner)
        for head in (b"POST /x HTTP/1.1\r\nHost: foo.localhost\r\n", b"POST /api/test/post HTTP/1.1\r\nHost: foo.localhost\r\n",
                     b"POST /x HTTP/1.1\r\nHost: localhost\r\n", b"GET / HTTP/1.1\r\nHost: localhost\r\n",
                     b"GET /api/test/post HTTP/1.1\r\nHost: localhost\r\n",
                     b"POST /api/test/post HTTP/1.1\r\nHost: localhost\r\nSec-Fetch-Site: same-site\r\n"):
            self.assertEqual(raw(head + size + inner, 3).count(b"HTTP/1.1 "), 1, head)
        chunked = b"POST /api/test/post HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
        self.assertEqual(raw(chunked + inner, 3).count(b"HTTP/1.1 "), 1)
        self.assertEqual(CALLS, [])
        ok = b"POST /api/test/post HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
        self.assertEqual(raw(ok + ok, 2).count(b'{"ok":true}'), 2)           # a connection with whole requests goes on

    def test_own_answers_are_for_own_pages(self):
        for path in ("/", "/js/app.js", "/api/test/get", "/api/none"):
            self.assertEqual(ask("GET", path)[1]["Cross-Origin-Resource-Policy"], "same-origin", path)
        self.assertIn("frame-ancestors 'none'", ask("GET", "/")[1]["Content-Security-Policy"])


class Damaged(unittest.TestCase):
    def post(self, body: bytes, length) -> tuple[int, str]:
        a = raw(b"POST /api/test/post HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nConnection: close\r\n"
                + f"Content-Length: {length}\r\n\r\n".encode() + body)
        return int(a.split()[1]), json.loads(a.split(b"\r\n\r\n", 1)[1])["error"]

    def test_lengths(self):
        CALLS.clear()
        t = time.time()
        for n in (-1, "abc", "1e3", "+5", "9" * 40, "5 5"):
            self.assertEqual(self.post(b"{}", n), (400, "Content-Length is not a number of bytes"), n)
        self.assertEqual(self.post(b"{}", (64 << 20) + 1), (400, "the request is larger than 64 MB"))
        self.assertLess(time.time() - t, 5)
        self.assertEqual(CALLS, [])

    def test_bodies(self):
        CALLS.clear()
        for body, text in ((b"{", "is not JSON"), (b"[1]", "send a JSON object"), (b'{"a": NaN}', "NaN is not a number"),
                           (b'{"a": [-Infinity]}', "-Infinity is not a number"), (b"\xff\xfe", "is not JSON"),
                           (b"[" * 100_000, "is not JSON")):
            code, msg = self.post(body, len(body))
            self.assertEqual((code, text in msg), (400, True), msg)
        self.assertEqual(CALLS, [])

    def test_names_that_no_file_has(self):
        for path in ("/%00", "/" + "a" * 5000, "/../config.py", "/..%2f..%2fserver.py", "/js/" + "%ff" * 10):
            code, _, b = ask("GET", path)
            self.assertEqual((code, json.loads(b)), (404, {"error": "not found"}), path[:20])

    def test_an_idle_connection_ends(self):
        """With a short limit: a half request is closed, and an answer may take longer than the limit."""
        @http.route("GET", "test/slow")
        def slow(rq):
            time.sleep(2.5)
            return {"ok": 1}
        old, http.Handler.timeout = http.Handler.timeout, 1
        try:
            t = time.time()
            self.assertEqual(raw(b"POST /api/test/post HTTP/1.1\r\nHost: localhost\r\n"), b"")
            self.assertLess(time.time() - t, 5)
            self.assertIn(b'{"ok":1}', raw(b"GET /api/test/slow HTTP/1.1\r\nHost: localhost\r\n\r\n"))
        finally:
            http.Handler.timeout = old


class Archive(unittest.TestCase):
    def test_chosen_files(self):
        code, h, b = ask("GET", "/api/test/tar")
        self.assertEqual((code, h["Content-Type"]), (200, "application/gzip"))
        self.assertIn("in%20puts.tar.gz", h["Content-Disposition"])
        with tarfile.open(fileobj=io.BytesIO(b)) as tf:
            got = {m.name: tf.extractfile(m).read() for m in tf}
            self.assertEqual(tf.getmember("in puts/commands.sh").mode, 0o755)
        self.assertEqual(got, {"in puts/a/test.py": Path(__file__).read_bytes(), "in puts/commands.sh": "echo ü\n".encode(),
                               "in puts/MD5SUMS.txt": b""})


    def test_a_folder_that_changes_meanwhile(self):
        """A file that is gone is left out and the rest is there; after another error the download fails instead of ending as a
        whole archive with fewer files."""
        with tempfile.TemporaryDirectory() as td:
            for x in ("a.txt", "b/gone.txt", "b/z.txt", "c/long.bin", "tmp/no.txt", "b/tmp/yes.txt"):
                Path(td, x).parent.mkdir(exist_ok=True)
                Path(td, x).write_text(x)
            with open(Path(td, "c/long.bin"), "wb") as f:
                f.truncate((8 << 20) + 5)
            Path(td, "link").symlink_to(APP, target_is_directory=True)
            real = tarfile.TarFile.gettarinfo

            def info(tf, name, arcname=None):
                if str(name).endswith("gone.txt"):
                    os.unlink(name)
                if str(name).endswith("z.txt") and broken:
                    raise PermissionError("no")
                return real(tf, name, arcname)

            @http.route("GET", "test/folder")
            def folder(rq):
                return http.Tar(Path(td), "ex", ("tmp",))
            with mock.patch.object(tarfile.TarFile, "gettarinfo", info):
                broken = False
                b = ask("GET", "/api/test/folder")[2]
                with tarfile.open(fileobj=io.BytesIO(b)) as tf:
                    self.assertEqual({m.name: m.size for m in tf if m.isreg()}, {
                        "ex/a.txt": 5, "ex/b/z.txt": 7, "ex/b/tmp/yes.txt": 13, "ex/c/long.bin": (8 << 20) + 5})
                broken = True
                with self.assertRaises(http_client.IncompleteRead), mock.patch.object(http.traceback, "print_exc"):
                    ask("GET", "/api/test/folder")


class Files(unittest.TestCase):
    def test_json_files_of_another_kind(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td, "x.json")
            for text, default, want in (("[1]", None, {}), ('{"a": 1}', None, {"a": 1}), ('{"a": 1}', [], []), ("[1]", [], [1]),
                                        ("[1]", 0, [1]), ("{", 0, 0), ("7", None, {})):
                p.write_text(text)
                self.assertEqual(config.load_json(p, default), want, text)

    def test_a_failed_write_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td, "x.json")
            config.write_json(p, {"a": 1})
            with self.assertRaises(TypeError):
                config.write_json(p, {"a": object()})
            self.assertEqual((os.listdir(td), config.load_json(p)), (["x.json"], {"a": 1}))

    def test_a_table_saved_by_excel(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td, "index.csv")
            p.write_text("file,n\na.json,3\n", encoding="utf-8-sig")
            self.assertEqual(config.read_csv(p), [{"file": "a.json", "n": "3"}])


class Trash(unittest.TestCase):
    def call(self, method, path, body=None):
        code, _, b = ask(method, "/api/" + path, json.dumps(body).encode() if body is not None else None,
                         Content_Type="application/json")
        return code, json.loads(b)

    def put(self, name: str, **files) -> Path:
        d = trash.TRASH / name
        d.mkdir(parents=True)
        for k, v in files.items():
            (d / f"{k}.json").write_text(v)
        return d

    def test_list_restore_empty(self):
        a = self.put("exp_1__20261202_190119", experiment="{}", data="x" * 1000)
        (a / "code").symlink_to(APP, target_is_directory=True)
        self.put("exp_1__20261202_190119x", experiment="{}")
        self.put("algorithm_mag_2_20261201_080000_123456", meta="{}")
        self.put("by_hand", something="{}")
        code, t = self.call("GET", "trash")
        self.assertEqual([(x["id"], x["kind"], x["name"], x["when"]) for x in t["items"]], [
            *sorted([("exp_1__20261202_190119", "experiment", "exp_1", "2026-12-02 19:01:19"),
                     ("exp_1__20261202_190119x", "experiment", "exp_1", "2026-12-02 19:01:19")],
                    key=lambda x: [y["id"] for y in t["items"]].index(x[0])),
            ("algorithm_mag_2_20261201_080000_123456", "algorithm", "mag_2", "2026-12-01 08:00:00"),
            ("by_hand", "other", "by_hand", None)])
        size = {x["id"]: x["bytes"] for x in t["items"]}
        self.assertTrue(1002 <= size["exp_1__20261202_190119"] < 1200)       # the code behind the link does not count
        self.assertEqual(t["bytes"], sum(size.values()))

        self.assertEqual(self.call("POST", "trash/restore", {"id": "exp_1__20261202_190119"}),
                         (200, {"ok": True, "kind": "experiment", "name": "exp_1"}))
        self.assertEqual((config.EXP / "exp_1/data.json").read_text(), "x" * 1000)
        self.assertEqual(self.call("POST", "trash/restore", {"id": "algorithm_mag_2_20261201_080000_123456"})[1]["name"], "mag_2")
        self.assertTrue((trash.ALGOS / "mag_2/meta.json").is_file())
        for i, text in (("exp_1__20261202_190119x", "is in use"), ("by_hand", "neither"), ("nothing", "has no item"),
                        ("../experiments/exp_1", "has no item"), ("..", "has no item"), (None, "has no item"), ([1], "has no item")):
            code, e = self.call("POST", "trash/restore", {"id": i})
            self.assertEqual((code, text in e["error"]), (400, True), e)

        self.assertEqual(self.call("POST", "trash/empty", {"ids": ["by_hand", "../experiments/exp_1"]})[0], 400)
        self.assertEqual(self.call("POST", "trash/empty", {})[0], 400)
        self.assertTrue((trash.TRASH / "by_hand").is_dir())                  # one wrong id: nothing goes
        code, r = self.call("POST", "trash/empty", {"ids": ["exp_1__20261202_190119x"]})
        self.assertEqual((code, r), (200, {"ok": True, "removed": 1, "bytes": size["exp_1__20261202_190119x"]}))
        self.assertEqual([x["id"] for x in self.call("GET", "trash")[1]["items"]], ["by_hand"])
        self.assertTrue((APP / "server.py").is_file())

    def test_no_restore_while_it_is_removed(self):
        self.put("late__20261202_190119", experiment="{}", a="1")
        real = trash.shutil.rmtree

        def slow(p):
            time.sleep(.5)
            real(p)
        with mock.patch.object(trash.shutil, "rmtree", slow):
            t = threading.Thread(target=self.call, args=("POST", "trash/empty", {"ids": ["late__20261202_190119"]}))
            t.start()
            time.sleep(.2)
            code, e = self.call("POST", "trash/restore", {"id": "late__20261202_190119"})
            t.join()
        self.assertEqual((code, "has no item" in e["error"], (config.EXP / "late").exists()), (400, True, False), e)


class Start(unittest.TestCase):
    def test_the_first_line_names_the_address_on_the_pc(self):
        with tempfile.TemporaryDirectory() as td, socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
            p = subprocess.Popen([sys.executable, "-B", str(APP / "server.py"), "--port", str(port)], text=True,
                                 env=dict(os.environ, MWU_DATA=td), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                line = p.stdout.readline()
            finally:
                p.kill()
                p.wait()
                p.stdout.close()
        self.assertIn(f"listening on port {port} inside the container", line)
        self.assertIn("http://127.0.0.1:8090", line)
        self.assertNotIn("FAILED", line)


if __name__ == "__main__":
    unittest.main()
