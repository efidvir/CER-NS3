"""Files: list, view, download and export (DESIGN.md section 4.8).

Roots are ``exp:<experiment>``, ``code`` (the repository tree of the image) and ``algo:<version>``.  Every path goes
through config.inside.  Compressed files and archive entries are decoded into a copy in cache/view, so that paging
through a 94 MB Insight file stays fast; the names inside an archive never become paths on disk.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import lzma
import os
import re
import tarfile
import tempfile
import time
import zipfile
import zlib
from contextlib import contextmanager
from functools import lru_cache
from itertools import islice
from pathlib import Path

from .config import ALGOS, APP, BINARY, CACHE, CODE, EXTRA, NAME, NS3, NS3_DEBUG, Bad, inside, need
from .http import File, Req, Tar, route

VIEW = CACHE / "view"
ARCHIVES = (".tgz", ".tar.gz", ".tar", ".tar.bz2", ".tar.xz", ".zip")
KINDS = {"json": "json", "csv": "csv", "jsonl": "jsonl", "ndjson": "jsonl", "parquet": "parquet",
         **dict.fromkeys(("png", "jpg", "jpeg", "gif", "svg", "webp"), "image"),
         **dict.fromkeys(("docx", "xlsx", "pptx", "pdf", "so", "o", "bin"), "binary"),
         **dict.fromkeys("log txt py md sh cc c h cpp hpp js css html xml yml yaml toml cfg ini patch diff bat ps1".split(),
                         "text")}
#: a .json file up to this size is sent as parsed JSON
JSON_MAX = 2 << 20
#: a larger .json file without line breaks gets a line for every object and inner list, up to this size
BREAK_MAX = 128 << 20
BREAK_AT = [a + b for a in (b"[", b"[ ", b",", b", ", b":", b": ") for b in (b"{", b"[") if not (a[:1] == b":" and b == b"[")]
#: rows are counted up to this size; beyond it ``total`` is null and ``more`` tells whether a next page exists
COUNT_MAX = {"csv": 32 << 20, "lines": 512 << 20}
#: decoded copies in cache/view: largest single one, how many, how much together
COPY_MAX, COPIES, COPIES_SIZE = 2 << 30, 16, 3 << 30
#: rows of a page, bytes of JSON rows of a page, characters of a text line or table cell, files of an archive listing
PAGE_MAX, PAGE_BYTES, LINE_MAX, ENTRIES_MAX = 1000, 8 << 20, 4000, 5000
csv.field_size_limit(64 << 20)      # a ranking inside a cell is longer than the default limit


# ---------------------------------------------------------------------------- paths

#: folders of the image that hold input files of a run: the dashboard's own code, the simulator programs, the ns-3 libraries
IMAGE = {"app": APP, "bin": Path(BINARY).parent, "ns3": Path(NS3), "ns3-debug": Path(NS3_DEBUG)}


def root_dir(root: str) -> Path:
    kind, _, name = str(root or "").partition(":")
    if kind == "exp":
        return need(name)
    if root in ("code", "algo:builtin"):
        return CODE
    if kind == "algo" and NAME.fullmatch(name) and (ALGOS / name).is_dir():
        return ALGOS / name
    if root in IMAGE:
        return IMAGE[root].resolve()
    raise Bad("root: exp:<experiment>, code, algo:<version>, " + " or ".join(IMAGE))


def locate(root: str, rel: str) -> Path:
    """The path below a root.  The only link out of a root that is followed: an attached topology set in the code tree."""
    base, rel = root_dir(root), str(rel or "")
    if chr(0) in rel or any(len(x.encode("utf-8", "replace")) > 255 for x in rel.split("/")) or len(rel) > 2000:
        raise Bad("bad path")
    try:
        return inside(base, rel)
    except Bad:
        p = (base / rel.lstrip("/")).resolve()
        if base == CODE and EXTRA.resolve() in p.parents and ".." not in rel.split("/"):
            return p
        raise


def a_file(root: str, rel: str) -> Path:
    p = locate(root, rel)
    if not p.is_file():
        raise Bad(f"'{rel}' is a folder; open it in the list" if p.is_dir() else f"there is no file '{rel}'")
    return p


# ---------------------------------------------------------------------------- decoding

@contextmanager
def reading(p: Path):
    """Turns the many errors of a damaged or unfinished file into one sentence."""
    try:
        yield
    except (tarfile.TarError, zipfile.BadZipFile, lzma.LZMAError, EOFError, zlib.error, RuntimeError, csv.Error, ValueError,
            OSError) as e:
        if getattr(e, "errno", None):                               # the disk, not the content
            raise
        raise Bad(f"{p.name} cannot be decoded ({e}). It is damaged or still being written; try again or download it") from None


def is_archive(name: str) -> bool:
    return name.lower().endswith(ARCHIVES)


def kind_of(name: str) -> str | None:
    """json, csv, jsonl, parquet, image, text, binary or archive by name (.gz ignored); None: look into the file."""
    n = name.lower().rsplit("/", 1)[-1]
    if is_archive(n):
        return "archive"
    n = n.removesuffix(".gz")
    return KINDS.get(n.rsplit(".", 1)[1]) if "." in n[1:] else None


@lru_cache(maxsize=16)
def _entries(path: str, mtime: int, size: int) -> list[dict]:
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            return [{"name": i.filename, "size": i.file_size} for i in z.infolist() if not i.is_dir()]
    with tarfile.open(path, "r:*") as t:
        return [{"name": m.name, "size": m.size} for m in t if m.isreg()]


def entries(p: Path) -> list[dict]:
    """Files of an archive; links and folders are left out."""
    with reading(p):
        s = p.stat()
        return _entries(str(p), s.st_mtime_ns, s.st_size)


@contextmanager
def _source(p: Path, entry: str | None):
    if entry is None:
        with gzip.open(p) as f:
            yield f
    elif p.name.lower().endswith(".zip"):
        with zipfile.ZipFile(p) as z, z.open(entry) as f:
            yield f
    else:
        with tarfile.open(p, "r:*") as t:
            yield t.extractfile(entry)


def _copy(key: list, ext: str, write) -> Path:
    """The file cache/view/<hash of key><ext>, made by write(file) when it is missing.  The COPIES used last are kept."""
    out = VIEW / (hashlib.sha1(json.dumps(key).encode()).hexdigest() + ext)
    if not out.is_file():
        VIEW.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=VIEW, prefix=".")
        try:
            with os.fdopen(fd, "wb") as f:
                write(f)
            os.replace(tmp, out)
        finally:
            Path(tmp).unlink(missing_ok=True)
    try:
        os.utime(out, ns=(time.time_ns(), out.stat().st_mtime_ns))  # last use; the change time is part of other keys
        total = 0
        for i, f in enumerate(sorted(VIEW.glob("[!.]*"), key=lambda x: -x.stat().st_atime_ns)):
            total += f.stat().st_size
            if i and (i >= COPIES or total > COPIES_SIZE):
                f.unlink()
        for f in VIEW.glob(".*"):                                   # half a copy that a stopped container left behind
            if time.time() - f.stat().st_mtime > 7200:
                f.unlink()
    except FileNotFoundError:
        pass                                                        # another request cleaned up at the same moment
    return out


def unpack(p: Path, entry: str | None = None, gunzip: bool = True) -> Path:
    """The file itself, or a decoded copy of a .gz file or an archive entry."""
    if entry is not None and entry not in {e["name"] for e in entries(p)}:
        raise Bad(f"the archive {p.name} has no file '{entry}'")
    name = entry or p.name
    gz = gunzip and name.lower().endswith(".gz")
    if entry is None and not gz:
        return p
    s, ext = p.stat(), re.search(r"\.[A-Za-z0-9]{1,8}$", name[:-3] if gz else name)      # the content type comes from it

    def write(dst):
        with reading(p), _source(p, entry) as raw:
            src, n = gzip.GzipFile(fileobj=raw) if entry is not None and gz else raw, 0
            while b := src.read(1 << 20):
                n += len(b)
                if n > COPY_MAX:
                    raise Bad(f"{name} is larger than {COPY_MAX >> 30} GB when it is decoded; download it")
                dst.write(b)
    return _copy([str(p), s.st_mtime_ns, s.st_size, entry, gz], ext[0] if ext else "", write)


# ---------------------------------------------------------------------------- pages

def _page(q: dict) -> tuple[int, int]:
    try:
        o, n = int(q.get("offset") or 0), int(q.get("limit") or 200)
    except ValueError:
        raise Bad("offset and limit are whole numbers") from None
    return o, max(1, min(n, PAGE_MAX))


@lru_cache(maxsize=256)
def _count(path: str, mtime: int, size: int, how: str) -> int:
    if how == "csv":
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            return max(0, sum(1 for _ in csv.reader(f)) - 1)
    n, last = 0, b"\n"
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            n, last = n + b.count(b"\n"), b[-1:]
    return n + (last != b"\n")


def count(f: Path, how: str) -> int | None:
    s = f.stat()
    return _count(str(f), s.st_mtime_ns, s.st_size, how) if s.st_size <= COUNT_MAX[how] else None


def _text(b: bytes) -> str:
    return b.decode("utf-8", "replace").rstrip("\r\n")


def _lines(f: Path, offset: int, limit: int, keep: int) -> tuple[list[tuple[bytes, int]], bool]:
    """``limit`` lines, each with its length, and whether more follow.  The lines of a page hold ``keep`` bytes in all;
    what is longer is cut, so that a page always has all its lines and little memory is used."""
    out = []
    with open(f, "rb") as fh:                                   # beyond 64 MB a line goes on as the next one
        for b in islice(iter(lambda: fh.readline(64 << 20), b""), offset, None):
            if len(out) == limit:
                return out, True
            out.append((b[:max(keep, 4 * LINE_MAX)], len(b)))
            keep -= len(out[-1][0])
    return out, False


def _json(s):
    """NaN is no JSON; a missing number is null."""
    return json.loads(s, parse_constant=lambda c: None if c == "NaN" else c)


def _row(b: bytes, size: int):
    if len(b) < size:
        return {"too_long_to_show": _text(b)[:LINE_MAX], "bytes": size}
    try:
        return _json(b)
    except ValueError:
        return {"not_json": _text(b)[:LINE_MAX]}


def _cells(rows: list[list]) -> tuple[list[list], int]:
    """Rows with long texts cut, and how many were cut."""
    n = sum(isinstance(c, str) and len(c) > LINE_MAX for r in rows for c in r)
    return [[c[:LINE_MAX] if isinstance(c, str) else c for c in r] for r in rows] if n else rows, n


def text_page(f: Path, offset: int, limit: int) -> dict:
    total = count(f, "lines")
    if offset < 0:                                              # counted from the end, as tail does
        offset = max(0, (total or 0) + offset)
    ln, more = _lines(f, offset, limit, 0)
    tx = [_text(b) for b, _ in ln]
    return {"kind": "text", "lines": [x[:LINE_MAX] for x in tx], "cut": sum(len(x) > LINE_MAX for x in tx),
            "offset": offset, "total": total, "more": more}


def jsonl_page(f: Path, offset: int, limit: int) -> dict:
    ln, more = _lines(f, max(0, offset), limit, PAGE_BYTES)
    return {"kind": "jsonl", "rows": [_row(*x) for x in ln], "offset": max(0, offset), "total": count(f, "lines"),
            "more": more}


def csv_page(f: Path, offset: int, limit: int) -> dict:
    with open(f, newline="", encoding="utf-8", errors="replace") as fh, reading(f):
        rd = csv.reader(fh)
        head = next(rd, [])
        rows = list(islice(rd, max(0, offset), max(0, offset) + limit + 1))
        total = count(f, "csv")
    more, (rows, cut) = len(rows) > limit, _cells(rows[:limit])
    return {"kind": "csv", "columns": head, "rows": rows, "cut": cut, "offset": max(0, offset), "total": total, "more": more}


def parquet_page(f: Path, offset: int, limit: int) -> dict:
    """Only the row groups of the page are read; cells are JSON values, dates are text."""
    import pandas as pd
    import pyarrow.parquet as pq
    offset, parts, at = max(0, offset), [], 0
    with reading(f):
        pf = pq.ParquetFile(f)
        for i in range(pf.num_row_groups):
            n = pf.metadata.row_group(i).num_rows
            if at < offset + limit and at + n > offset:
                parts.append(pf.read_row_group(i).to_pandas(ignore_metadata=True).iloc[max(0, offset - at):offset + limit - at])
            at += n
        df = pd.concat(parts) if parts else pf.schema_arrow.empty_table().to_pandas()
    t = json.loads(df.to_json(orient="split", date_format="iso", index=False, default_handler=str))
    rows, cut = _cells(t["data"])
    return {"kind": "csv", "columns": [str(c) for c in t["columns"]], "rows": rows, "cut": cut, "offset": offset, "total": at,
            "more": offset + limit < at, "source": "parquet"}


def json_page(f: Path, offset: int, limit: int) -> dict:
    """Parsed JSON, or text pages of a large file; line breaks are added to a large file that is one long line."""
    s = f.stat()
    if s.st_size <= JSON_MAX:
        try:
            return {"kind": "json", "data": _json(f.read_bytes())}
        except ValueError:
            return text_page(f, offset, limit)                  # unfinished or not JSON: show what is there
    if s.st_size > BREAK_MAX or (count(f, "lines") or 0) > s.st_size / LINE_MAX:
        return text_page(f, offset, limit)

    def write(dst):
        b = f.read_bytes()
        for x in BREAK_AT:                                      # only line breaks are added; far faster than parsing
            b = b.replace(x, x[:-1] + b"\n" + x[-1:])
        dst.write(b)
    out = _copy([str(f), s.st_mtime_ns, s.st_size, "lines"], ".lines.json", write)
    return {**text_page(out, offset, limit), "broken_into_lines": True}


def _looks_text(f: Path) -> bool:
    with open(f, "rb") as fh:
        b = fh.read(4096)
    if b"\0" in b:
        return False
    try:
        b.decode("utf-8")
    except UnicodeDecodeError as e:
        return e.start > len(b) - 4                             # a character cut at the end of the sample
    return True


def view_file(p: Path, entry: str | None = None, offset: int = 0, limit: int = 200) -> dict:
    s = p.stat()
    head = {"name": entry or p.name, "size": s.st_size, "modified": int(s.st_mtime)}
    kind = kind_of(entry or p.name)
    if entry is None and kind == "archive":
        e = entries(p)
        return {**head, "kind": "archive", "entries": e[:ENTRIES_MAX], "total": len(e)}
    if entry is not None:
        if not is_archive(p.name):
            raise Bad(f"{p.name} is not an archive; leave out entry")
        head["size"] = next((e["size"] for e in entries(p) if e["name"] == entry), None)
        if head["size"] is None:
            raise Bad(f"the archive {p.name} has no file '{entry}'")
    if kind in ("image", "binary", "archive"):                  # an archive in an archive: download it
        return {**head, "kind": "image" if kind == "image" else "binary"}
    f = unpack(p, entry)
    if f != p:
        head["decoded_size"] = f.stat().st_size
    if kind is None:
        kind = "text" if _looks_text(f) else "binary"
    if kind == "binary":
        return {**head, "kind": kind}
    fn = {"json": json_page, "csv": csv_page, "jsonl": jsonl_page, "parquet": parquet_page, "text": text_page}[kind]
    return {**head, **fn(f, offset, limit)}


# ---------------------------------------------------------------------------- addresses

@route("GET", "ls")
def ls(rq: Req):
    """Folders first, then files; modified is Unix seconds, the size of a folder is null."""
    root, rel = rq.need("root")[0], rq.q.get("path", "")
    d = locate(root, rel)
    if not d.is_dir():
        raise Bad(f"there is no folder '{rel}'")
    top, out = d == root_dir(root).resolve(), []
    for x in sorted(d.iterdir(), key=lambda x: x.name):
        if x.name.startswith(".") or (top and root.startswith("exp:") and x.name == "tmp"):
            continue
        try:
            if x.is_symlink():                                  # only an attached topology set passes
                locate(root, f"{rel}/{x.name}")
            s = x.stat()
        except (Bad, OSError):
            continue
        isdir = x.is_dir()
        out.append({"name": x.name, "dir": isdir, "size": None if isdir else s.st_size, "modified": int(s.st_mtime)})
    return sorted(out, key=lambda r: not r["dir"])


@route("GET", "view")
def view(rq: Req):
    root, rel = rq.need("root", "path")
    return view_file(a_file(root, rel), rq.q.get("entry") or None, *_page(rq.q))


@route("GET", "raw")
def raw(rq: Req):
    root, rel = rq.need("root", "path")
    p, entry, dl = a_file(root, rel), rq.q.get("entry") or None, rq.q.get("dl") == "1"
    if entry and not is_archive(p.name):
        raise Bad(f"{p.name} is not an archive; leave out entry")
    name = (entry or p.name).rsplit("/", 1)[-1]
    f = unpack(p, entry, gunzip=False) if entry else p
    return File(f, dl or name.lower().endswith((".gz", ".tgz")), name)      # a browser would show a .csv.gz as text


@route("GET", "export")
def export(rq: Req):
    root, rel = rq.need("root")[0], rq.q.get("path", "")
    d, top = locate(root, rel), root_dir(root).resolve()
    if not d.is_dir():
        raise Bad(f"there is no folder '{rel}'")
    return Tar(d, top.name if d == top else f"{top.name}__{d.name}", ("tmp",) if d == top and root.startswith("exp:") else ())


@route("GET", "exp/{name}/site/{path...}")
def site(rq: Req):
    """A report with its relative links: site/reports/dashboard.html, site/reports/figures/...; reports/ may be left out."""
    root, rel = f"exp:{rq.p['name']}", rq.p["path"]
    for p in (locate(root, rel), locate(root, "reports/" + rel)):
        if p.is_file():
            return File(p)
    raise Bad(f"there is no report file '{rel}'; build the reports first")
