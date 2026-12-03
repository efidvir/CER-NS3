"""Small HTTP layer: route table, JSON, files, archives and server-sent events (DESIGN.md section 3).

A backend module registers its functions with ``@route``; server.py imports the modules and serves the table::

    from .http import route, Req
    @route("GET", "exp/{name}/hello")
    def hello(rq: Req):          # rq.p = {"name": ...}, rq.q = query values, rq.body = parsed JSON
        return {"hi": rq.p["name"]}   # dict or list -> JSON; File, Tar, TarFiles, Stream for the rest; raise Bad for a 400
"""
from __future__ import annotations

import errno
import gzip
import io
import json
import mimetypes
import os
import re
import sys
import tarfile
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from .config import APP, Bad

ROUTES: list[tuple[str, re.Pattern, object]] = []
STATIC = (APP / "static").resolve()
MAX_BODY = 64 << 20
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("text/plain", ".jsonl")
mimetypes.add_type("text/plain", ".log")
mimetypes.add_type("text/plain", ".py")

CSP = ("default-src 'self'; img-src 'self' data: blob: https://tile.openstreetmap.org; "
       "style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
#: files the simulator writes (reports/dashboard.html) have inline scripts: opened on their own, without API access
CSP_FILE = ("sandbox allow-scripts; default-src 'self' 'unsafe-inline' data: blob:; connect-src 'none'; form-action 'none'; "
            "frame-ancestors 'none'")
#: addresses that a sandboxed report page (its origin is null, so it counts as another page) loads its figures from
REPORT_FILES = re.compile(r"/api/(raw|exp/[^/]+/site/.+)")
#: JSON answers and the dashboard's own files are for its own pages only
OWN = {"Cross-Origin-Resource-Policy": "same-origin"}


def no_number(text: str):
    """NaN and Infinity are no JSON: stored and sent back, no browser could read the answer."""
    raise ValueError(f"{text} is not a number")


class Req:
    """One request: p = path values, q = query values (first of each), body = parsed JSON object."""

    def __init__(self, method: str, path: str, p: dict, q: dict, handler):
        self.method, self.path, self.p, self.q, self.handler = method, path, p, q, handler
        self._body = None

    @property
    def body(self) -> dict:
        if self._body is None:
            # a JSON body forces a CORS preflight, so another web page cannot post here from the user's browser
            if (self.handler.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                raise Bad("send JSON")
            size = self.handler.headers.get("Content-Length") or "0"
            if "Transfer-Encoding" in self.handler.headers:
                raise Bad("send the length of the request in Content-Length")
            if not re.fullmatch(r"[0-9]{1,18}", size):
                raise Bad("Content-Length is not a number of bytes")
            if int(size) > MAX_BODY:
                raise Bad(f"the request is larger than {MAX_BODY >> 20} MB")
            try:
                self._body = json.loads(self.handler.rfile.read(int(size)) or b"{}", parse_constant=no_number)
            except (ValueError, RecursionError) as e:
                raise Bad(f"the request body is not JSON: {e}") from None
            if not isinstance(self._body, dict):
                raise Bad("send a JSON object")
            self.handler.unread = False
        return self._body

    def need(self, *keys: str) -> list[str]:
        """Query values that must be present."""
        miss = [k for k in keys if not self.q.get(k)]
        if miss:
            raise Bad("missing: " + ", ".join(miss))
        return [self.q[k] for k in keys]


class File:
    def __init__(self, path: Path, download: bool = False, name: str | None = None):
        self.path, self.download, self.name = Path(path), download, name or Path(path).name


class Tar:
    """A folder streamed as .tar.gz without a temporary copy; links and the folders in ``skip`` are left out."""

    def __init__(self, path: Path, name: str, skip: tuple[str, ...] = ()):
        self.path, self.name, self.skip = Path(path), name, skip


class TarFiles:
    """A .tar.gz of chosen files, streamed without a temporary copy: ``members`` are (file, name in the archive) pairs, ``texts``
    are (name in the archive, text) pairs.  Every file is in the folder ``name``; one that is gone meanwhile is left out."""

    def __init__(self, name: str, members=(), texts=()):
        self.name, self.members, self.texts = name, list(members), list(texts)


class Bytes:
    def __init__(self, data: bytes, ctype: str, name: str | None = None):
        self.data, self.ctype, self.name = data, ctype, name


class Stream:
    """Server-sent events: ``gen`` yields (event name, JSON object) pairs, or None as a keep-alive."""

    def __init__(self, gen):
        self.gen = gen


def route(method: str, pattern: str):
    """Register a function for /api/<pattern>; {name} matches one path segment, {name...} the rest of the path."""
    rx = re.sub(r"\{(\w+)\.\.\.\}", r"(?P<\1>.+)", pattern)
    rx = re.compile("/api/" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", rx) + "/?")

    def deco(fn):
        ROUTES.append((method, rx, fn))
        return fn
    return deco


class Chunks:
    """Writes an answer whose length is not known before (Transfer-Encoding: chunked); end() tells that it is complete."""

    def __init__(self, out):
        self.out = out

    def write(self, b) -> int:
        if len(b):
            self.out.write(b"%X\r\n%b\r\n" % (len(b), b))
        return len(b)

    def end(self):
        self.out.write(b"0\r\n\r\n")


class Handler(BaseHTTPRequestHandler):
    server_version = "MagnetonSim"
    protocol_version = "HTTP/1.1"
    #: seconds without a byte of a request after which the connection ends; an answer may take as long as it needs
    timeout = 120

    def log_message(self, *a):
        pass

    # ------------------------------------------------------------------ answers
    def head(self, code: int, ctype: str, length: int | None, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if length is None:
            self.send_header("Connection", "close")
            self.close_connection = True
        else:
            self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        for k, v in {"Cache-Control": "no-cache", **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()

    def send_json(self, obj, code: int = 200):
        b = json.dumps(obj, separators=(",", ":"), default=str).encode()
        extra = dict(OWN)
        if len(b) > 20_000 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            b = gzip.compress(b, 4)
            extra["Content-Encoding"] = "gzip"
        self.head(code, "application/json", len(b), extra)
        self.wfile.write(b)

    @staticmethod
    def open_file(path: Path):
        for pause in (.1, .2, .4):
            try:
                return open(path, "rb")
            except PermissionError:
                time.sleep(pause)             # a shared Windows folder can lock a file for a moment after it was written
        return open(path, "rb")

    def send_file(self, f: File, csp: str, extra: dict | None = None):
        fh = self.open_file(f.path)
        try:
            # small files are read first: the size on a shared folder can lag behind, and a log can grow meanwhile
            data = fh.read(8 << 20)
            size = len(data) if len(data) < 8 << 20 else max(os.fstat(fh.fileno()).st_size, len(data))
            self.send_file_body(f, {"Content-Security-Policy": csp, **(extra or {})}, fh, data, size)
        finally:
            fh.close()

    def send_file_body(self, f: File, extra: dict, fh, data: bytes, size: int):
        if f.download:
            extra["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(f.name)}"
        self.head(200, mimetypes.guess_type(f.path.name)[0] or "application/octet-stream", size, extra)
        self.wfile.write(data)
        left = size - len(data)
        while left > 0:
            b = fh.read(min(left, 1 << 20))
            if not b:
                self.close_connection = True      # the file became shorter while it was sent
                break
            self.wfile.write(b)
            left -= len(b)

    def send_archive(self, name: str, fill):
        """A .tar.gz as a download; fill(tf) adds the files.  tarfile closes the archive properly also after an error, so only the
        missing last chunk tells the browser that the download failed."""
        chunked = self.request_version != "HTTP/1.0"
        self.head(200, "application/gzip", None, {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.tar.gz",
                                                  **({"Transfer-Encoding": "chunked"} if chunked else {})})
        out = Chunks(self.wfile) if chunked else self.wfile
        with tarfile.open(fileobj=out, mode="w|gz") as tf:
            fill(tf)
        if chunked:
            out.end()

    def add(self, tf: tarfile.TarFile, path: Path, arc: str, skip: tuple[str, ...] = ()):
        """A file, or a folder without links and without the names in ``skip``.  A running experiment changes meanwhile: what is
        gone is left out, and a small file is read first, so that its size fits."""
        try:
            m = tf.gettarinfo(path, arc)
            names = sorted(os.listdir(path)) if m and m.isdir() else []
            if not m or m.issym():
                return
            if not m.isreg():
                tf.addfile(m)
            else:
                with self.open_file(path) as f:
                    data = f.read(8 << 20)
                    if len(data) < 8 << 20:
                        m.size = len(data)
                        tf.addfile(m, io.BytesIO(data))
                    else:
                        m.size = os.fstat(f.fileno()).st_size
                        f.seek(0)
                        tf.addfile(m, f)
        except FileNotFoundError:
            return
        for x in names:
            if x not in skip:
                self.add(tf, Path(path, x), f"{arc}/{x}")

    def send_tar_files(self, t: TarFiles):
        def fill(tf):
            for arc, text in t.texts:
                data, m = text.encode("utf-8"), tarfile.TarInfo(f"{t.name}/{arc}")
                m.size, m.mtime, m.mode = len(data), int(time.time()), 0o755 if arc.endswith(".sh") else 0o644
                tf.addfile(m, io.BytesIO(data))
            for path, arc in t.members:
                if Path(path).is_file():
                    self.add(tf, Path(path).resolve(), f"{t.name}/{arc}")
        self.send_archive(t.name, fill)

    def send_tar(self, t: Tar):
        self.send_archive(t.name, lambda tf: self.add(tf, t.path, t.name, t.skip))

    def send_stream(self, s: Stream):
        self.head(200, "text/event-stream", None, {"X-Accel-Buffering": "no"})
        try:
            for item in s.gen:
                if item is None:
                    self.wfile.write(b": keep-alive\n\n")
                else:
                    ev, data = item
                    self.wfile.write(f"event: {ev}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n".encode())
                self.wfile.flush()
        finally:
            s.gen.close()

    # ------------------------------------------------------------------ requests
    def handle_any(self, method: str):
        started = False
        # a body that stays unread must never be taken for the next request of this connection: another web page could write a
        # whole request into it, with headers that a browser would not let it send
        self.unread = (self.headers.get("Content-Length") or "0").strip() != "0" or "Transfer-Encoding" in self.headers
        try:
            # only names that mean this machine, so a web page cannot reach the dashboard by DNS rebinding
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            allowed = {"localhost", "127.0.0.1", *os.environ.get("MWU_ALLOWED_HOSTS", "").lower().replace(",", " ").split()}
            if host.lower() not in allowed:
                return self.send_json({"error": f"host {host!r} is not in MWU_ALLOWED_HOSTS"}, 403)
            u = urlparse(self.path)
            path = unquote(u.path)
            if not path.startswith("/api/"):
                try:
                    f = (STATIC / (path.strip("/") or "index.html")).resolve()
                    found = method == "GET" and STATIC in f.parents and f.is_file()
                except (OSError, ValueError):     # a name that no file can have
                    found = False
                return self.send_file(File(f), CSP, OWN) if found else self.send_json({"error": "not found"}, 404)
            # browsers say where a request comes from: only the dashboard's own pages and the address bar may ask
            if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none") \
                    and not (method == "GET" and REPORT_FILES.fullmatch(path)):
                self.close_connection = True
                return self.send_json({"error": "requests of other web pages are refused; open the dashboard itself"}, 403)
            q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
            for m, rx, fn in ROUTES:
                hit = rx.fullmatch(path) if m == method else None
                if hit:
                    rq = Req(method, path, hit.groupdict(), q, self)
                    if method == "POST":
                        rq.body               # for every POST: the JSON check, and nothing unread before the next request
                    self.connection.settimeout(None)
                    out = fn(rq)
                    started = True
                    if isinstance(out, File):
                        return self.send_file(out, CSP_FILE)
                    if isinstance(out, Tar):
                        return self.send_tar(out)
                    if isinstance(out, TarFiles):
                        return self.send_tar_files(out)
                    if isinstance(out, Stream):
                        return self.send_stream(out)
                    if isinstance(out, Bytes):
                        extra = {"Content-Security-Policy": CSP_FILE}
                        if out.name:
                            extra["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(out.name)}"
                        self.head(200, out.ctype, len(out.data), extra)
                        return self.wfile.write(out.data)
                    return self.send_json(out)
            return self.send_json({"error": f"no such address: {method} {path}"}, 404)
        except Bad as e:
            self.close_connection = True      # the body of a refused request may be unread
            self.send_json({"error": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True      # the browser left
        except Exception as e:  # noqa: BLE001  (shown to the user, the server keeps running)
            traceback.print_exc(file=sys.stderr)
            self.close_connection = True
            if not started:
                full = isinstance(e, OSError) and e.errno == errno.ENOSPC
                self.send_json({"error": "the disk with the data folder is full; free some space and try again" if full
                                else f"{type(e).__name__}: {e}"}, 500)
        finally:
            self.close_connection |= self.unread
            self.connection.settimeout(self.timeout)

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
