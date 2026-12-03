"""Magneton versions and runs (DESIGN.md section 4.9).

A version holds the files that take part in a Magneton run.  The server stores, compares and checks them as text; their
code runs in processes of its own (app/magneton_rerun.py), so a broken version stops a run and leaves the dashboard alone.

    /data/algorithms/active.json          {"version": "builtin"}: the version that new runs use
    /data/algorithms/<name>/meta.json     base, created, notes
    /data/algorithms/<name>/code/         the files a run uses
    /data/algorithms/<name>/base/         the same files as they were when the version was made (for diff and revert)
    /data/algorithms/<name>/old/<time>/   the texts that a save, an upload or a revert has replaced
    /data/algorithms/<name>/tests.json    last result of the test button, with its output in tests.log
    /data/algorithms/_builtin/            the test result of the image's own code, which itself is read-only
"""
from __future__ import annotations

import ast
import base64
import difflib
import functools
import gzip
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
import zlib
from pathlib import Path

from . import config as C
from .config import Bad
from .http import Req, route

BUILTIN = "builtin"
#: the Magneton results that the simulation stage stored with each case; analysis.py calls them the same
STAGE_RUN = "built-in"
RESERVED = (BUILTIN, STAGE_RUN, "active", "runner")
#: folders a version holds; real_data_adapters is the alarm vocabulary that the symptom model imports
TOPS = ("magneton_runner", "alg_sfl_based", "vendor", "real_data_adapters", "unified_sim/translate")
#: the other files of unified_sim/translate belong to the translator, which runs with the simulation
TRANSLATE = ("unified_sim/translate/magneton_insight.py", "unified_sim/translate/symptom_model_extra.json")
KINDS = {".py": "python", ".json": "json", ".md": "text"}
SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}")
MAX_FILE, MAX_ZIP, MAX_TREE, MAX_ENTRIES = 2 << 20, 20 << 20, 40 << 20, 3000
TEST_LIMIT_S = 300
LOCK = threading.RLock()
TESTING: dict[str, threading.Thread] = {}

#: the files a run of the two arms opens, with their job (tests/test_algorithms.py traces a run and compares)
ABOUT = {
    "magneton_runner/adapters/magneton.py": "The method: spectrum, conflicts, diagnoses, likelihood and ranking",
    "magneton_runner/symptom_model.json": "The alarm types Magneton knows, and how duration, severity and type become an error",
    "magneton_runner/symptom_model.py": "Turns one alarm into an error between 0 and 1",
    "magneton_runner/hitting_sets.py": "The bounded search for minimal diagnoses",
    "magneton_runner/schema.py": "The result format; builds the site ranking from the diagnoses",
    "magneton_runner/base.py": "The interface between a case and an algorithm",
    "magneton_runner/registry.py": "The register of algorithm names",
    "magneton_runner/repo.py": "The import path of the code folder",
    "magneton_runner/__init__.py": "Start of the package",
    "magneton_runner/adapters/__init__.py": "Start of the package",
    "real_data_adapters/alarm_vocabulary.py": "All alarm codes, and which of them only clear an alarm",
    "unified_sim/translate/magneton_insight.py": "The arm magneton_insight: Magneton with extra alarm types",
    "unified_sim/translate/symptom_model_extra.json": "The extra alarm types of the arm magneton_insight",
    "alg_sfl_based/sfl_based_staccato.py": "The unlimited search (option hitting_sets = staccato-all)",
    "alg_sfl_based/sfl_based_helpers.py": "Scales the probabilities to a sum of 1 (option log_domain off)",
}
#: what the remaining files are for, by the start of their path
REST = (("magneton_runner/tests/", "Unit tests, run by the test button"),
        ("vendor/", "magneton-25, a method that needs training; the dashboard runs only its contract tests"),
        ("alg_sfl_based/", "The original port, used by the variant as-vendored"),
        ("magneton_runner/", "Command line and evaluation helpers; a dashboard run leaves them out"))


# ---------------------------------------------------------------------------- files of a version

def tree(root: Path, builtin: bool = False) -> dict[str, Path]:
    """{path: file} of the algorithm's text files below ``root``, sorted by path."""
    out = {}
    for top in TOPS:
        for d, subs, names in os.walk(root / top):
            subs[:] = [s for s in subs if s != "__pycache__"]
            for x in names:
                p, rel = Path(d, x), f"{d}/{x}"[len(str(root)) + 1:]
                if (p.suffix in KINDS and x[0] != "." and not p.is_symlink()
                        and not (builtin and top == "unified_sim/translate" and rel not in TRANSLATE)):
                    out[rel] = p
    return dict(sorted(out.items()))


def folder(v: str) -> Path:
    """The folder of one of the user's versions."""
    if v == BUILTIN:
        raise Bad("the built-in version is read-only: duplicate it and change the copy")
    if not C.NAME.fullmatch(v or "") or not (C.ALGOS / v / "meta.json").is_file():
        raise Bad(f"no Magneton version '{v}'")
    return C.ALGOS / v


def files_of(v: str) -> dict[str, Path]:
    return tree(C.CODE, True) if v == BUILTIN else tree(folder(v) / "code")


def base_of(v: str) -> dict[str, Path]:
    return files_of(v) if v == BUILTIN else tree(folder(v) / "base")


def md5s(files: dict[str, Path]) -> dict[str, str]:
    return {rel: C.md5_file(p) or "" for rel, p in files.items()}


def digest(md5: dict[str, str]) -> str:
    """One checksum for a set of files (the formula of run_case.py code_group)."""
    return hashlib.md5("".join(f"{k}:{v}\n" for k, v in sorted(md5.items())).encode()).hexdigest()


def compare_md5(old: dict[str, str], new: dict[str, str]) -> dict[str, str]:
    """{path: same | changed | added | deleted}, from ``old`` to ``new``."""
    return {p: "added" if p not in old else "deleted" if p not in new else "same" if old[p] == new[p] else "changed"
            for p in sorted(old.keys() | new.keys())}


def copy_files(files: dict[str, Path], dst: Path) -> dict[str, str]:
    """Copy a version's files; returns the checksums of the copies."""
    out = {}
    for rel, p in files.items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dst / rel)
        out[rel] = C.md5_file(dst / rel)
    return out


def active() -> str:
    """The version that new runs use; the built-in one when the chosen version is gone."""
    v = str(C.load_json(C.ALGOS / "active.json").get("version") or BUILTIN)
    return v if C.NAME.fullmatch(v) and (C.ALGOS / v / "meta.json").is_file() else BUILTIN


def resolve(v) -> str:
    """A version name of a request; empty or "active" means the active version."""
    v = str(v or "").strip()
    if v in ("", "active"):
        return active()
    if v != BUILTIN:
        folder(v)
    return v


def clean_path(rel) -> str:
    """The path of a file that a version may hold: a known top folder, plain names, .py, .json or .md."""
    rel = str(rel or "").strip()
    if not rel.startswith(tuple(t + "/" for t in TOPS)):
        raise Bad(f"path {rel[:120]!r}: use a file below " + ", ".join(t + "/" for t in TOPS))
    if len(rel) > 240 or not all(SEGMENT.fullmatch(x) and x != "__pycache__" for x in rel.split("/")):
        raise Bad(f"path {rel[:120]!r}: use short names of letters, digits, _, - and ., each starting with a letter, a digit "
                  "or _")
    if Path(rel).suffix not in KINDS:
        raise Bad(f"{rel}: a version holds " + ", ".join(KINDS) + " files")
    if rel.startswith("unified_sim/translate/") and rel not in TRANSLATE and (C.CODE / rel).is_file():
        raise Bad(f"{rel} belongs to the translator, which runs with the simulation; a Magneton run does not use it")
    return rel


# ---------------------------------------------------------------------------- options of the adapter

def _option(label: str, kind: str, text: str, choices: dict | None = None, unit: str = "", lim: tuple | None = None,
            advanced: bool = False, only_if: dict | None = None) -> dict:
    """Words and limits (smallest, largest, step) of one option; its default is read from the code."""
    return {"label": label, "type": kind, "help": text, "choices": choices or {}, "unit": unit, "lim": lim or (None, None, None),
            "advanced": advanced, "only_if": only_if or {}}


OPTION_TEXT = {
    "variant": _option(
        "Method", "enum", "Repaired is the method the runner uses. As vendored is the original port: it stops with an error on "
        "today's inputs, which a version of your own can repair.", {"repaired": "Repaired", "as-vendored": "As vendored"}),
    "conflict_gate": _option(
        "Conflict gate", "enum", "Which sites need an explanation. Threshold takes every site whose mean alarm error reaches "
        "tau. Strict takes only sites with the full error 1, so it stays silent on gradual degradations.",
        {"threshold": "Threshold (tau)", "strict": "Strict (error = 1)"}),
    "tau": _option(
        "Tau", "number", "Mean alarm error a site must reach to become a conflict. A lower value gives more conflicts.",
        lim=(0, 1, 0.05), only_if={"conflict_gate": ["threshold"]}),
    "interaction": _option(
        "Path position factor", "enum", "Each site gets a factor from its hop distance to the alarming sites on the service "
        "paths. Multiply: likelihood times factor. Replace: the factor alone (the original code). Off: the likelihood alone.",
        {"multiply": "Multiply", "replace": "Replace", "off": "Off"}),
    "hitting_sets": _option(
        "Search", "enum", "A minimal diagnosis is a set of sites that explains every conflict and from which no site can be left "
        "out. Bounded looks for them up to the limits below. Staccato-all looks for all of them and often needs more time than a "
        "run allows; such a result is recorded as a timeout.",
        {"bounded": "Bounded", "staccato-all": "Staccato, all solutions"}),
    "max_cardinality": _option(
        "Sites per diagnosis", "int", "Largest number of sites a diagnosis may name beyond the ones that a conflict of a single "
        "site forces into it.", unit="sites", lim=(1, 8, 1), only_if={"hitting_sets": ["bounded"]}),
    "max_diagnoses": _option(
        "Diagnoses kept", "int", "The bounded search stops after this number of diagnoses.", lim=(1, 1000000, 1), advanced=True,
        only_if={"hitting_sets": ["bounded"]}),
    "max_ranked": _option(
        "Diagnoses ranked", "int", "The diagnoses are ordered by their number of sites, the fewest first, and this many of them "
        "get a likelihood; the result notes say when more were found.", lim=(1, 100000, 1), advanced=True),
    "step": _option(
        "Gradient step", "number", "Step length of the gradient ascent that looks for the best likelihood of a diagnosis.",
        lim=(0.01, 5, 0.01), advanced=True),
    "budget_s": _option(
        "Time budget", "number", "Time for the search and, again, for the ranking of one input. Magneton then keeps what it has. "
        "A result that needs more than twice this time plus one minute is a timeout.", unit="s", lim=(1, 36000, 1), advanced=True),
    "log_domain": _option(
        "Rank in log space", "bool", "On keeps a ranking on large networks, where the plain product of probabilities becomes 0. "
        "Off is the arithmetic of the original code.", advanced=True),
}


def literals(path: Path) -> tuple[dict, dict]:
    """(constants, {"Class.method": {argument: default}}) of a Python file, read without running it.  For reading only."""
    try:
        s = path.stat()
    except OSError:
        return {}, {}
    return _literals(path, s.st_mtime_ns, s.st_size)


@functools.lru_cache(256)
def _literals(path: Path, mtime: int, size: int) -> tuple[dict, dict]:
    consts, args = {}, {}

    def value(node):
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, RecursionError, MemoryError):
            return None
    try:
        module = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, SyntaxError, RecursionError, MemoryError):
        return consts, args
    for owner in [module, *(n for n in module.body if isinstance(n, ast.ClassDef))]:
        for n in owner.body:
            target = n.targets[0] if isinstance(n, ast.Assign) else \
                n.target if isinstance(n, ast.AnnAssign) and n.value else None
            if isinstance(target, ast.Name):
                consts.setdefault(target.id, value(n.value))
            elif isinstance(n, ast.FunctionDef) and owner is not module:
                a = n.args
                pos = list(zip([x.arg for x in a.args][len(a.args) - len(a.defaults):], a.defaults))
                args[f"{owner.name}.{n.name}"] = {k: value(d) for k, d in pos + list(zip([x.arg for x in a.kwonlyargs],
                                                                                        a.kw_defaults)) if d is not None}
    return consts, args


def runner_opts() -> dict:
    """The options the simulation stage passes to Magneton (run_case.py MAGNETON_OPTS)."""
    return dict(literals(C.RUNNER / "run_case.py")[0].get("MAGNETON_OPTS") or {})


def protocol_table() -> dict[str, tuple[str, str]]:
    """{protocol: (input folder, result folder)} of run_case.py."""
    return literals(C.RUNNER / "run_case.py")[0].get("PROTOCOLS") or {}


def defaults(v: str) -> dict:
    """{option: value used when the user sets nothing}: the version's own defaults, then the runner's options."""
    src = files_of(v).get("magneton_runner/adapters/magneton.py")
    consts, args = literals(src) if src else ({}, {})
    out = {**args.get("Magneton.__init__", {}), "variant": consts.get("DEFAULT_VARIANT")}
    if "max_ranked" in out and out["max_ranked"] is None:
        out["max_ranked"] = consts.get("MAX_RANKED")
    return {**out, **{k: x for k, x in runner_opts().items() if k in out}}


def run_options(v: str, given: dict) -> dict:
    """What a run passes to the adapter: the simulation stage's settings plus the user's, checked.  Every other option
    keeps the default that the version's code gives it."""
    base = {k: x for k, x in defaults(v).items() if k == "variant" or k in runner_opts()}
    return {**base, **clean_options(v, given)}


def options(v: str) -> list[dict]:
    """The adapter's options as [Arg] (DESIGN.md 4.1); an option the user added to the code appears with its own name."""
    d, out = defaults(v), []
    src = files_of(v).get("magneton_runner/adapters/magneton.py")
    variants = (literals(src)[0].get("VARIANTS") if src else None) or ()
    for key in [k for k in OPTION_TEXT if k in d] + [k for k in d if k not in OPTION_TEXT]:
        val = d[key]
        kind = "bool" if isinstance(val, bool) else "int" if isinstance(val, int) else \
            "number" if isinstance(val, float) else "text"
        o = OPTION_TEXT.get(key) or _option(key, kind, "An option of this version's code.", advanced=True)
        choices = {x: o["choices"].get(x, x) for x in variants if isinstance(x, str)} if key == "variant" else o["choices"]
        out.append({"key": key, "label": o["label"], "type": o["type"], "default": val, "unit": o["unit"], "help": o["help"],
                    **dict(zip(("min", "max", "step"), o["lim"])), "where": "algorithm", "flag": None,
                    "choices": [{"value": a, "label": b} for a, b in choices.items()],
                    "advanced": o["advanced"], "only_if": o["only_if"]})
    return out


def clean_options(v: str, given: dict) -> dict:
    """Check and convert the options the user set; empty values mean "keep the default"."""
    args, out = {a["key"]: a for a in options(v)}, {}
    for k, x in (given or {}).items():
        if x is None or x == "":
            continue
        a = args.get(k)
        if a is None:
            raise Bad(f"Magneton version '{v}' has no option {str(k)[:60]!r}; it knows " + ", ".join(args))
        if a["type"] == "bool":
            if str(x).lower() not in ("true", "false", "1", "0", "on", "off"):
                raise Bad(f"{k}: choose on or off")
            out[k] = str(x).lower() in ("true", "1", "on")
        elif a["type"] in ("int", "number"):
            try:
                n = float(x)
            except (TypeError, ValueError):
                n = math.nan
            if not math.isfinite(n) or (a["type"] == "int" and n != int(n)):
                raise Bad(f"{k}: {str(x)[:40]!r} is not a " + ("whole number" if a["type"] == "int" else "number"))
            if (a["min"] is not None and n < a["min"]) or (a["max"] is not None and n > a["max"]):
                raise Bad(f"{k}: use a value from {a['min']} to {a['max']}")
            out[k] = int(n) if a["type"] == "int" else n
        elif a["type"] == "enum" and v == BUILTIN:      # another version may have more choices: its class decides
            if x not in [c["value"] for c in a["choices"]]:
                raise Bad(f"{k}: choose " + " | ".join(c["value"] for c in a["choices"]))
            out[k] = x
        else:
            if not isinstance(x, (str, int, float, bool)) or not str(x).isprintable() or len(str(x)) > 200:
                raise Bad(f"{k}: use one short value")
            out[k] = x
    return out


# ---------------------------------------------------------------------------- check and write

#: runs in a process of its own: compiling a hostile file can end that process, the server keeps running
CHECKER = r"""
import json, sys, warnings
warnings.simplefilter("ignore")
out = {}
for path, text in json.load(sys.stdin).items():
    try:
        if path.endswith(".py"):
            compile(text, path, "exec")
        elif path.endswith(".json"):
            json.loads(text)
    except SyntaxError as e:
        lines = text.splitlines()
        src = lines[e.lineno - 1].strip()[:120] if e.lineno and 0 < e.lineno <= len(lines) else ""
        out[path] = f"line {e.lineno}: {e.msg}" + (f": {src}" if src else "")
    except json.JSONDecodeError as e:
        out[path] = f"line {e.lineno}: {e.msg}"
    except (ValueError, RecursionError, MemoryError) as e:
        out[path] = f"{type(e).__name__}: {e}"
print(json.dumps(out))
"""


def check(new: dict[str, str]) -> dict[str, str]:
    """{path: error with its line} of the files that do not compile (.py) or parse (.json)."""
    try:
        p = subprocess.run([C.PY, "-I", "-S", "-B", "-c", CHECKER], input=json.dumps(new), capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        return json.loads(p.stdout)
    except (subprocess.TimeoutExpired, ValueError):
        return {", ".join(list(new)[:3]): "the syntax check ended early; the file may be nested too deeply"}


def write(dst: Path, data: bytes) -> None:
    """Atomic: a run that starts now copies the old or the new file, never a part."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
    except BaseException:      # a full disk for example: the file stays as it was and nothing is left behind
        Path(tmp).unlink(missing_ok=True)
        raise


def keep_old(v: str, files: list[str]) -> str | None:
    """Copy these files of a version, which are about to be replaced, to old/<time>/; returns that folder.  Needs LOCK."""
    if not files:
        return None
    name = base = time.strftime("%Y%m%d_%H%M%S")
    n = 2
    while (folder(v) / "old" / name).exists():
        name, n = f"{base}_{n}", n + 1
    copy_files({rel: folder(v) / "code" / rel for rel in files}, folder(v) / "old" / name)
    return f"old/{name}"


def store(v: str, new: dict[str, str], was: str | None = None) -> dict:
    """Check files, then write them: all or none.  Returns {"added": [...], "changed": [...], "same": n, "kept": the folder
    with the replaced texts or None}.  ``was`` is the checksum that the one file must still have."""
    code, data = folder(v) / "code", {}
    for rel, text in new.items():
        try:
            data[rel] = text.encode("utf-8")
        except UnicodeEncodeError as e:
            raise Bad(f"{rel}, line {text.count(chr(10), 0, e.start) + 1}: a character that UTF-8 cannot store") from None
        if len(data[rel]) > MAX_FILE:
            raise Bad(f"{rel} is larger than {MAX_FILE >> 20} MB")
        if any(o.startswith(rel + "/") for o in new):
            raise Bad(f"{rel}: a file and a folder cannot have the same name")
    errors = check(new)
    if errors:
        raise Bad("nothing was saved. " + "; ".join(f"{p}, {e}" for p, e in list(errors.items())[:5]))
    with LOCK:
        old, out = tree(code), {"added": [], "changed": [], "same": 0}
        for rel in new if was else ():
            if (C.md5_file(code / rel) or was) != was:
                raise Bad(f"{rel} was changed in another window; load it again and repeat your change")
        if sum(p.stat().st_size for r, p in old.items() if r not in new) + sum(map(len, data.values())) > MAX_TREE:
            raise Bad(f"the version would be larger than {MAX_TREE >> 20} MB")
        for rel in data:
            dst = C.inside(code, rel)
            if dst.is_dir() or any(q.is_file() for q in dst.parents if code.resolve() in q.parents):
                raise Bad(f"{rel}: a file and a folder cannot have the same name")
        for rel, body in data.items():
            if rel in old and old[rel].read_bytes() == body:
                out["same"] += 1
            else:
                out["changed" if rel in old else "added"].append(rel)
        out["kept"] = keep_old(v, out["changed"])
        for rel in out["changed"] + out["added"]:
            write(code / rel, data[rel])
    return out


def decode(data: bytes, rel: str) -> str:
    """The text of an uploaded file, with Linux line ends."""
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise Bad(f"{rel} is not UTF-8 text") from None


def unpack_zip(data: bytes) -> list[tuple[str, object]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError):
        raise Bad("this file is not a .zip archive") from None
    infos = [i for i in zf.infolist() if not i.is_dir()]
    for i in infos:
        if i.orig_filename != i.filename:
            raise Bad(f"the archive has an unsafe path: {i.filename[:120]!r}")
        if (i.external_attr >> 16) & 0o170000 == 0o120000:
            raise Bad(f"the archive has a link ({i.filename[:120]!r}); pack files only")
        if i.flag_bits & 1:
            raise Bad("the archive is encrypted; pack it without a password")

    def read(i, n: int) -> bytes:
        with zf.open(i) as f:
            return f.read(n)
    return [(i.filename, functools.partial(read, i)) for i in infos]


def unpack_tar(data: bytes) -> list[tuple[str, object]]:
    try:
        raw = gzip.GzipFile(fileobj=io.BytesIO(data)).read(3 * MAX_TREE + 1)
        if len(raw) > 3 * MAX_TREE:
            raise Bad("the unpacked archive is too large: pack only the algorithm's folders")
        tf = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")
        infos = [m for m in tf.getmembers() if not m.isdir()]
    except (tarfile.TarError, zlib.error, EOFError, OSError, ValueError):
        raise Bad("this file is not a .tar.gz archive") from None
    for m in infos:
        if not m.isreg():
            raise Bad(f"the archive has a link or a special file ({m.name[:120]!r}); pack files only")
    return [(m.name.removeprefix("./"), lambda n, m=m: tf.extractfile(m).read(n)) for m in infos]


def read_archive(data: bytes, name: str) -> tuple[dict[str, str], list[dict]]:
    """(files, ignored) of a .zip or .tar.gz of the code tree.  One wrapping folder, as GitHub and the download of a version
    make it, is taken off.

    An archive with a path trick (.., absolute, backslash, link) or an encrypted entry is refused as a whole; files
    outside the known folders and files of another type are left out and listed."""
    if len(data) > MAX_ZIP:
        raise Bad(f"the archive is larger than {MAX_ZIP >> 20} MB")
    infos = unpack_zip(data) if name.lower().endswith(".zip") else unpack_tar(data)
    if len(infos) > MAX_ENTRIES:
        raise Bad(f"the archive has more than {MAX_ENTRIES} files: pack only the algorithm's folders")
    prefixes, split = {}, {}
    for path, _ in infos:
        parts = path.split("/")
        if "\\" in path or chr(0) in path or ":" in parts[0] or any(x in ("", ".", "..") for x in parts):
            raise Bad(f"the archive has an unsafe path: {path[:120]!r}")
        for k in range(len(parts)):
            if "/".join(parts[k:]).startswith(tuple(t + "/" for t in TOPS)):
                pre = "/".join(parts[:k])
                split[path] = (pre, "/".join(parts[k:]))
                prefixes[pre] = k
                break
    if not prefixes:
        raise Bad("the archive has none of the folders " + ", ".join(TOPS)
                  + ": pack the folder itself, not only its content")
    top = sorted(p for p in prefixes if prefixes[p] == min(prefixes.values()))
    if len(top) > 1:
        raise Bad(f"the archive has more than one copy of the algorithm ({', '.join(top[:3])}): pack one of them")
    pre, out, ignored, total = top[0], {}, [], 0
    for path, read in infos:
        p, rel = split.get(path, (None, ""))
        if p != pre:
            ignored.append({"path": path, "why": "outside the algorithm's folders"})
            continue
        try:
            rel = clean_path(rel)
        except Bad as e:
            ignored.append({"path": path, "why": str(e)})
            continue
        if rel in out:
            raise Bad(f"the archive has {rel} twice")
        try:
            body = read(MAX_FILE + 1)             # the size in the archive's table may be false
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError, ValueError) as e:
            raise Bad(f"{path} cannot be unpacked: {e}") from None
        except Exception as e:  # noqa: BLE001  (zlib.error and lzma errors have no common base)
            raise Bad(f"{path} cannot be unpacked: {type(e).__name__}") from None
        total += len(body)
        if len(body) > MAX_FILE or total > MAX_TREE:
            raise Bad(f"{path}: the limits are {MAX_FILE >> 20} MB per file and {MAX_TREE >> 20} MB in all")
        out[rel] = decode(body, rel)
    if not out:
        raise Bad("the archive has no .py, .json or .md file in the algorithm's folders")
    return out, ignored


def upload_target(v: str, name: str) -> str:
    """Where an uploaded .py or .json goes: the given path, or the one file of the version that has this name."""
    if "/" in name:
        return clean_path(name)
    hits = [p for p in files_of(v) if p.rsplit("/", 1)[-1] == name]
    if len(hits) != 1:
        raise Bad((f"several files are called {name}: " + ", ".join(hits) if hits else f"the version has no file {name}")
                  + "; give the full path, for example magneton_runner/adapters/" + name)
    return hits[0]


def diff(old: dict[str, Path], new: dict[str, Path], a: str, b: str) -> list[dict]:
    """Unified diffs of the files that differ: [{path, state, added, removed, diff}]."""
    out = []
    for rel, state in compare_md5(md5s(old), md5s(new)).items():
        if state == "same":
            continue
        x, y = (f[rel].read_text(encoding="utf-8", errors="replace").splitlines() if rel in f else [] for f in (old, new))
        if len(x) + len(y) > 40000:
            lines = ["@@ the file is too long for a line by line comparison @@"]
        else:
            lines = list(difflib.unified_diff(x, y, f"{a}/{rel}" if rel in old else "/dev/null",
                                              f"{b}/{rel}" if rel in new else "/dev/null", lineterm=""))
        out.append({"path": rel, "state": state, "added": sum(ln[:1] == "+" for ln in lines[2:]),
                    "removed": sum(ln[:1] == "-" for ln in lines[2:]), "diff": "\n".join(lines)})
    return out


# ---------------------------------------------------------------------------- test button

def test_dir(v: str) -> Path:
    return C.ALGOS / "_builtin" if v == BUILTIN else folder(v)


def tests_of(v: str, md5: str) -> dict:
    """Last test: state none | running | passed | failed; stale = the code changed after it."""
    r = C.load_json(test_dir(v) / "tests.json")
    state, text = r.get("state") or "none", r.get("summary")
    if state == "running" and v not in TESTING:
        state, text = "failed", "the server restarted during the test; run it again"
    return {"state": state, "when": r.get("when"), "summary": text, "stale": bool(r) and r.get("md5") != md5}


def start_test(v: str, limit_s: float = TEST_LIMIT_S) -> None:
    """Run magneton_runner/tests and a smoke run on one finished case in a process group with a time limit."""
    md5 = digest(md5s(files_of(v)))
    d = test_dir(v)
    with LOCK:
        if v in TESTING:
            raise Bad(f"the test of version '{v}' is still running")
        d.mkdir(parents=True, exist_ok=True)
        TESTING[v] = threading.Thread(target=_test, args=(v, d, md5, limit_s), daemon=True)
        try:
            C.write_json(d / "tests.json", {"state": "running", "when": time.strftime("%Y-%m-%d %H:%M:%S"), "md5": md5,
                                            "summary": "the test is running", "checks": []})
            TESTING[v].start()
        except (OSError, RuntimeError):
            del TESTING[v]
            raise


def _test(v: str, d: Path, md5: str, limit_s: float) -> None:
    """Wait for the test process, then store its result.  The stored result is final when v leaves TESTING."""
    when, t0, part = time.strftime("%Y-%m-%d %H:%M:%S"), time.monotonic(), d / ".tests.part.json"
    why = None
    try:
        part.unlink(missing_ok=True)
        # the folder is the server's: a process that is killed cannot clean up after itself
        with tempfile.TemporaryDirectory(prefix="magneton_test_", ignore_cleanup_errors=True) as tmp, \
                open(d / "tests.log", "w", encoding="utf-8") as log:
            env = dict(os.environ, MWU_DATA=str(C.DATA), MWU_CODE=str(C.CODE), TMPDIR=tmp, MPLBACKEND="Agg",
                       PYTHONDONTWRITEBYTECODE="1")
            p = subprocess.Popen([C.PY, "-B", str(C.APP / "magneton_rerun.py"), "--test", str(part), "--version", v],
                                 stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                 cwd=tmp, env=env)
            try:
                rc = p.wait(limit_s)
            except subprocess.TimeoutExpired:
                rc, why = None, f"stopped after the time limit of {limit_s:g} s"
            finally:
                try:
                    os.killpg(p.pid, signal.SIGKILL)      # also ends processes that the version left behind
                except (ProcessLookupError, PermissionError):
                    pass
                p.wait()
        r = C.load_json(part)
        if r.get("state") not in ("passed", "failed"):
            last = (r.get("checks") or [{}])[-1].get("name") or "the start"
            why = why or (f"ended with signal {-rc}" if rc < 0 else f"ended with code {rc}")
            r.update(state="failed", summary=f"the test process {why}, after: {last}")
    except Exception as e:  # noqa: BLE001  (a result is stored in every case)
        r = {"state": "failed", "summary": f"the test did not start: {type(e).__name__}: {e}"}
    try:
        r.update(when=when, md5=md5, seconds=round(time.monotonic() - t0, 1))
        r.setdefault("checks", [])
        C.write_json(d / "tests.json", r)
        part.unlink(missing_ok=True)
    finally:
        TESTING.pop(v, None)


# ---------------------------------------------------------------------------- addresses: versions

def row(v: str) -> dict:
    now = md5s(files_of(v))
    st = compare_md5(md5s(base_of(v)), now)
    changed = [p for p, s in st.items() if s != "same"]
    md5 = digest(now)
    if v == BUILTIN:
        m = {"notes": "The image's own code. Duplicate it to change it." if C.has_magneton() else
             "This image holds no Magneton: its cases are simulated and exported without an answer. README.md section 6 says how "
             "to add it."}
    else:
        m = C.load_json(folder(v) / "meta.json")
    return {"name": v, "builtin": v == BUILTIN, "base": m.get("base"), "created": m.get("created"),
            "notes": m.get("notes") or "", "files": len(now), "changed": len(changed), "changed_files": changed, "md5": md5,
            "defaults": defaults(v), "tests": tests_of(v, md5)}


@route("GET", "algorithms")
def versions(rq: Req):
    """The versions; ``options`` are those of ?version= or of the active version."""
    mine = sorted(p.name for p in C.ALGOS.glob("*") if C.NAME.fullmatch(p.name) and (p / "meta.json").is_file())
    return {"active": active(), "versions": [row(v) for v in [BUILTIN, *mine]],
            "options": options(resolve(rq.q.get("version")))}


@route("GET", "algorithms/{v}/files")
def list_files(rq: Req):
    v = resolve(rq.p["v"])
    now, base = files_of(v), base_of(v)
    out = []
    for rel, state in compare_md5(md5s(base), md5s(now)).items():
        about = ABOUT.get(rel) or next((t for pre, t in REST if rel.startswith(pre)), "Added to this version")
        out.append({"path": rel, "size": (now.get(rel) or base[rel]).stat().st_size, "kind": KINDS[Path(rel).suffix],
                    "state": state, "used": rel in ABOUT, "about": about})
    return {"version": v, "readonly": v == BUILTIN, "files": out}


@route("GET", "algorithms/{v}/file")
def one_file(rq: Req):
    """A file's text; base_text is the text it started from, when that differs or the file is gone."""
    v, rel = resolve(rq.p["v"]), clean_path(rq.need("path")[0])
    now, base = files_of(v).get(rel), base_of(v).get(rel)
    if not (now or base):
        raise Bad(f"version '{v}' has no file {rel}")
    text, old = (p.read_text(encoding="utf-8", errors="replace") if p else None for p in (now, base))
    return {"version": v, "path": rel, "kind": KINDS[Path(rel).suffix], "readonly": v == BUILTIN, "text": text,
            "md5": C.md5_file(now) if now else None, "size": now.stat().st_size if now else None,
            "state": "added" if not base else "deleted" if not now else "same" if text == old else "changed",
            "base_text": None if text == old else old, "about": ABOUT.get(rel, "")}


@route("GET", "algorithms/{v}/diff")
def version_diff(rq: Req):
    """Against the base, or against the present code of ?against=<version>."""
    v, other = resolve(rq.p["v"]), rq.q.get("against")
    name = resolve(other) if other else (C.load_json(folder(v) / "meta.json").get("base") if v != BUILTIN else None)
    files = diff(files_of(resolve(other)) if other else base_of(v), files_of(v), name or BUILTIN, v)
    return {"version": v, "base": name, "changed": len(files), "files": files,
            "text": "\n".join(f["diff"] for f in files)}


@route("GET", "algorithms/{v}/tests")
def test_result(rq: Req):
    """The last test in full: checks and the end of its output."""
    v = resolve(rq.p["v"])
    d = test_dir(v)
    log = (d / "tests.log").read_text(encoding="utf-8", errors="replace")[-20000:] if (d / "tests.log").is_file() else ""
    part = C.load_json(d / ".tests.part.json") if v in TESTING else {}
    return {**C.load_json(d / "tests.json"), **({"checks": part["checks"]} if part.get("checks") else {}),
            **tests_of(v, digest(md5s(files_of(v)))), "log": log}


@route("GET", "algorithms/{v}/used")
def used(rq: Req):
    """The experiments whose settings name this version: after the simulation they run it, and their check loads it."""
    v = resolve(rq.p["v"])
    cfgs = ((p.parent.name, C.load_json(p)) for p in sorted(C.EXP.glob("*/experiment.json")))
    return {"version": v, "experiments": [n for n, c in cfgs if isinstance(c, dict)
                                          and ((c.get("algorithm") or {}).get("version") or BUILTIN) == v]}


@route("POST", "algorithms/{v}/duplicate")
def duplicate(rq: Req):
    v, name = resolve(rq.p["v"]), str(rq.body.get("name") or "").strip()
    if not C.NAME.fullmatch(name) or name in RESERVED:
        raise Bad("version name: letters, digits, _ and - only, up to 51 characters, and none of " + ", ".join(RESERVED))
    with LOCK:
        if (C.ALGOS / name).exists():
            raise Bad(f"version '{name}' exists already; choose another name")
        part = C.ALGOS / f".{name}.part"
        shutil.rmtree(part, ignore_errors=True)
        md5 = copy_files(files_of(v), part / "code")
        copy_files(tree(part / "code"), part / "base")
        C.write_json(part / "meta.json", {"name": name, "base": v, "base_md5": digest(md5),
                                          "notes": str(rq.body.get("notes") or "")[:2000],
                                          "created": time.strftime("%Y-%m-%d %H:%M:%S")})
        part.rename(C.ALGOS / name)
    return {"ok": True, "name": name, "version": row(name)}


@route("POST", "algorithms/{v}/save")
def save(rq: Req):
    """Replace or add one file.  ``md5`` (optional) is the checksum the editor loaded: a newer file is kept."""
    v, b = rq.p["v"], rq.body
    d, rel, text = folder(v), clean_path(b.get("path")), b.get("text")
    if not isinstance(text, str):
        raise Bad("send the file's text")
    out = store(v, {rel: text.replace("\r\n", "\n")}, b.get("md5"))
    return {"ok": True, "path": rel, "md5": C.md5_file(d / "code" / rel), **out, "version": row(v)}


@route("POST", "algorithms/{v}/upload")
def upload(rq: Req):
    """A .zip or .tar.gz of the tree, or one .py, .json or .md for the path in ``path`` or ``name``."""
    v, b = rq.p["v"], rq.body
    folder(v)
    name = str(b.get("name") or "").strip().replace("\\", "/")
    raw = str(b.get("data_base64") or "")
    try:      # a browser's data: address is accepted too
        data = base64.b64decode(raw.split(",", 1)[-1] if raw.startswith("data:") else raw, validate=True)
    except ValueError:
        raise Bad("the file did not arrive complete; send it again") from None
    if not name or not data:
        raise Bad("choose a file with content")
    if name.lower().endswith((".zip", ".tar.gz", ".tgz")):
        new, ignored = read_archive(data, name)
    else:
        if Path(name).suffix not in KINDS:
            raise Bad("choose a .py, .json or .md file, or a .zip or .tar.gz of the code tree")
        to = str(b.get("path") or "")
        rel = clean_path(to + name if to.endswith("/") else to) if to else upload_target(v, name)
        if Path(rel).suffix != Path(name).suffix:
            raise Bad(f"{name} cannot replace {rel}: the file types differ")
        new, ignored = {rel: decode(data, rel)}, []
    return {"ok": True, **store(v, new), "ignored": ignored, "version": row(v)}


@route("POST", "algorithms/{v}/revert")
def revert(rq: Req):
    """Put one file back to the text the version started from; a file that the base does not have is removed."""
    v, rel = rq.p["v"], clean_path(rq.body.get("path"))
    d = folder(v)
    with LOCK:
        now, base = files_of(v).get(rel), base_of(v).get(rel)
        if not (now or base):
            raise Bad(f"version '{v}' has no file {rel}")
        kept = keep_old(v, [rel] if now and not (base and now.read_bytes() == base.read_bytes()) else [])
        if base:
            write(C.inside(d / "code", rel), base.read_bytes())
        else:
            now.unlink()
    return {"ok": True, "path": rel, "removed": not base, "kept": kept, "version": row(v)}


@route("POST", "algorithms/{v}/activate")
def activate(rq: Req):
    v, _ = resolve(rq.p["v"]), rq.body      # reading the body makes http.py refuse posts of other web pages
    C.write_json(C.ALGOS / "active.json", {"version": v})
    t = row(v)["tests"]
    fine = t["state"] == "passed" and not t["stale"]
    return {"ok": True, "active": v, "warning": "" if fine or v == BUILTIN else "this code has not passed a test yet"}


@route("POST", "algorithms/{v}/test")
def test(rq: Req):
    v, _ = resolve(rq.p["v"]), rq.body
    start_test(v)
    return {"ok": True, "version": v, "state": "running", "limit_s": TEST_LIMIT_S}


@route("POST", "algorithms/{v}/trash")
def trash(rq: Req):
    """Move a version to /data/trash; ``id`` is its folder there.  Runs keep their own copy of the code, so their results
    stay complete."""
    v, _ = rq.p["v"], rq.body
    d = folder(v)
    with LOCK:
        if v in TESTING:
            raise Bad("wait for the running test to finish")
        was = active()
        C.TRASH.mkdir(parents=True, exist_ok=True)
        tid = f"algorithm_{v}_{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns() % 1000000}"
        shutil.move(d, C.TRASH / tid)
        if was == v:
            C.write_json(C.ALGOS / "active.json", {"version": BUILTIN})
    return {"ok": True, "active": active(), "id": tid}


# ---------------------------------------------------------------------------- addresses: runs

def finished(d: Path) -> list[str]:
    """Case ids with a finished simulation, in the order of cases.csv."""
    rows = C.read_csv(d / "cases.csv") if (d / "cases.csv").is_file() else []
    return [r["case_id"] for r in rows if C.load_json(C.case_dir(d, r["case_id"]) / "status.json").get("state") == "done"]


def run_dir(d: Path, run: str) -> Path:
    """Folder of a new Magneton run."""
    if not C.NAME.fullmatch(run) or run in RESERVED:
        raise Bad("run name: letters, digits, _ and - only, up to 51 characters, and none of " + ", ".join(RESERVED))
    if (d / "magneton_runs" / run / "summary.json").is_file():
        raise Bad(f"Magneton run '{run}' exists already; choose another name")
    return d / "magneton_runs" / run


def command(d: Path, run: str, version: str, opts: dict, cases: list[str] | None = None,
            protocols: str = "") -> list[str]:
    """The stage program's command line for one run.  Without ``protocols`` an experiment with the original codes layer gets
    the two inputs with these codes too; a case that has none of them is left out there."""
    from .experiments import cases_of
    if not protocols and any(str(r.get("orig_layer") or "0") == "1" for r in cases_of(d)):
        protocols = ",".join(protocol_table())
    cmd = [C.PY, str(C.APP / "magneton_rerun.py"), "--work", str(d), "--run", run, "--version", version,
           "--jobs", str(max(1, min(4, C.cpus() // 2)))]
    cmd += ["--options-json", json.dumps(opts)] if opts else []
    cmd += ["--protocols", protocols] if protocols else []
    if cases is not None:
        text = json.dumps(cases)
        if len(text) > 60000:      # Linux allows 128 kB per argument
            (d / "tmp").mkdir(exist_ok=True)
            C.write_json(d / "tmp" / f"magneton_{run}.cases.json", cases)
            text = f"@{d / 'tmp' / f'magneton_{run}.cases.json'}"
        cmd += ["--cases-json", text]
    return cmd


@route("POST", "exp/{name}/magneton")
def run_magneton(rq: Req):
    """Start the stage ``magneton``: a version with options on all finished cases or on the chosen ones."""
    from . import experiments
    d, b = C.need(rq.p["name"]), rq.body
    run = str(b.get("run") or b.get("tag") or "").strip() or next(
        x for x in (f"run{i}" for i in range(1, 100000)) if not (d / "magneton_runs" / x).exists())
    run_dir(d, run)
    version, given = resolve(b.get("version")), b.get("options") or {}
    if not isinstance(given, dict):
        raise Bad("options: send an object like {\"tau\": 0.4}")
    # the first dashboard sent the options next to the run name
    opts = clean_options(version, {**{k: b[k] for k in OPTION_TEXT if k in b}, **given})
    protocols = b.get("protocols") or []
    protocols = protocols.split(",") if isinstance(protocols, str) else protocols
    if not isinstance(protocols, list) or any(not isinstance(p, str) or p not in protocol_table() for p in protocols):
        raise Bad("protocols: choose from " + ", ".join(protocol_table()))
    done, cases = finished(d), b.get("cases")
    if not done:
        raise Bad("no case is finished yet: run the simulation first")
    if cases is not None:
        if not isinstance(cases, list) or not cases or not all(isinstance(c, str) for c in cases):
            raise Bad("choose at least one case")
        want = set(cases)
        if want - set(done):
            raise Bad(f"case {sorted(want - set(done))[0][:120]!r} is not finished or not in this experiment")
        cases = None if want == set(done) else [c for c in done if c in want]
    experiments.start(d, "magneton", command(d, run, version, opts, cases, ",".join(protocols)), {})
    return {"ok": True, "run": run, "version": version, "options": opts, "cases": len(cases or done)}


def finish_times(d: Path) -> dict[str, str]:
    """{case of cases.csv: when its simulation ended}, "" while it has no result."""
    from .experiments import cached, cases_of
    return {r["case_id"]: cached(f"{d}/cases/{r['case_id']}/status.json", _finish_time) or "" for r in cases_of(d)}


def run_scores(d: Path, run: str) -> list[dict]:
    """The rows of a run's scores.csv with numbers as numbers."""
    from .experiments import cached
    return cached(f"{d}/magneton_runs/{run}/scores.csv", _run_scores) or []


def score_rows(d: Path, run: str, done: dict[str, str]) -> tuple[list[dict], list[str]]:
    """(score rows, cases left out) of a Magneton run, or of the simulation stage's own results (``built-in``).

    An answer belongs to one simulation.  A case that was simulated again after the run started, or that has no finished
    simulation now (edited, failed, stopped), is left out.  ``done`` = finish_times(d)."""
    from .experiments import cached
    if run == STAGE_RUN:      # inside the case folder, so always of its last simulation
        return [x for cid, t in done.items() if t for x in cached(f"{d}/cases/{cid}/score.json", _stage_scores) or ()], []
    rows, t = run_scores(d, run), run_start(d, run)
    old = {cid for cid, f in done.items() if not f or f > t}
    return [r for r in rows if r["case_id"] not in old], list(dict.fromkeys(r["case_id"] for r in rows if r["case_id"] in old))


def _finish_time(status: str) -> str:
    s = json.loads(Path(status).read_text(encoding="utf-8"))
    return (s.get("finished") or "0") if s.get("state") == "done" else ""


def run_start(d: Path, run: str) -> str:
    """When a Magneton run began.  A run without a summary (running, killed) has the time of its code folder, a run of the
    first dashboard that of its scores."""
    p = d / "magneton_runs" / run
    f = next((x for x in (p / "code", p / "scores.csv", p) if x.exists()), None)
    return C.load_json(p / "summary.json").get("started") or \
        (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f.stat().st_mtime)) if f else "")


def _run_scores(p: str) -> list[dict]:
    """A last row that was cut off is left out."""
    num = {"rank": int, "universe": int, "top1": int, "top3": int, "top10": int, "rr": float, "runtime_s": float}
    return [{k: num[k](v) if k in num and v else v or None for k, v in r.items()} for r in C.read_csv(p)
            if None not in r.values()]


def _stage_scores(p: str) -> list[dict]:
    """The rows of a case's score.json, in the form of scores.csv."""
    cid = "/".join(Path(p).parts[-5:-1])
    return [{"case_id": cid, "protocol": key[5:] or "window", "arm": arm, **r}
            for key, arms in json.loads(Path(p).read_text(encoding="utf-8")).items() if key.startswith("arms")
            for arm, r in arms.items()]


def score_module():
    """runner/score.py of the image: the only place where ranks and averages are defined."""
    spec = importlib.util.spec_from_file_location("mw_score", C.RUNNER / "score.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run_info(d: Path, run: str) -> dict:
    """Description of a Magneton run or of the simulation stage's own results."""
    if run in ("", STAGE_RUN, BUILTIN, "runner"):
        return {"run": STAGE_RUN, "title": "Simulation stage", "version": BUILTIN, "variant": "repaired",
                "options": runner_opts(), "finished": None, "code_md5": None}
    s = C.load_json(d / "magneton_runs" / run / "summary.json") if C.NAME.fullmatch(run) else {}
    if not s:
        raise Bad(f"no finished Magneton run '{run[:60]}' in this experiment")
    # a summary of the first dashboard names no version: it had only the built-in one
    return {"run": run, "title": run, "version": s.get("version") or BUILTIN,
            **{k: s.get(k) for k in ("variant", "options", "finished", "code_md5")}}


@route("GET", "exp/{name}/magneton/compare")
def compare(rq: Req):
    """Ranks of the true root in two runs, case by case.  The run ``built-in`` (default of a) stands for the results of the
    simulation stage; the default of b is the newest run.  ``outdated`` of a and b: the cases that this run answered before
    they were simulated again; they are left out."""
    d = C.need(rq.p["name"])
    newest = max((d / "magneton_runs").glob("*/summary.json"), key=lambda p: p.stat().st_mtime, default=None)
    qa, qb = rq.q.get("a") or STAGE_RUN, rq.q.get("b") or (newest.parent.name if newest else STAGE_RUN)
    a, b, done = run_info(d, qa), run_info(d, qb), finish_times(d)
    for x in (a, b):
        x["scores"], x["outdated"] = score_rows(d, x["run"], done)
    ra, rb = ({(r["case_id"], r["protocol"], r["arm"]): r for r in x.pop("scores")} for x in (a, b))
    info = {r["case_id"]: r for r in C.read_csv(d / "cases.csv")} if (d / "cases.csv").is_file() else {}
    order = {c: i for i, c in enumerate(info)}
    rows, groups, pick, protos = [], {}, ("status", "rank", "universe"), list(protocol_table())
    for key in sorted(ra.keys() | rb.keys(),
                      key=lambda k: (order.get(k[0], 1 << 30), k[0], protos.index(k[1]) if k[1] in protos else 9, k[2])):
        cid, proto, arm = key
        x, y, parts = ra.get(key), rb.get(key), cid.split("/")
        rows.append({"case_id": cid, "topo": "/".join(parts[:2]), "fidelity": parts[2], "tag": parts[3],
                     "scenario": info.get(cid, {}).get("scenario"), "protocol": proto, "arm": arm,
                     "a": {k: x.get(k) for k in pick} if x else None, "b": {k: y.get(k) for k in pick} if y else None,
                     "delta": y["rank"] - x["rank"] if x and y else None})
        if x and y:
            groups.setdefault((proto, arm), []).append((x, y))
    summarize = score_module().summarize
    summary = [{"protocol": p, "arm": arm, "n": len(g), "better": sum(y["rank"] < x["rank"] for x, y in g),
                "worse": sum(y["rank"] > x["rank"] for x, y in g), "same": sum(y["rank"] == x["rank"] for x, y in g),
                "a": summarize([x for x, _ in g]), "b": summarize([y for _, y in g])} for (p, arm), g in groups.items()]
    code = None
    # the simulation stage uses the image's own code; a run of the first dashboard kept no copy of its code
    fa, fb = (files_of(BUILTIN) if r["run"] == STAGE_RUN else tree(d / "magneton_runs" / r["run"] / "code") for r in (a, b))
    if fa and fb:
        files = diff(fa, fb, a["run"], b["run"])
        code = {"same": not files, "files": files}
    return {"a": a, "b": b, "rows": rows, "summary": summary, "code": code}
