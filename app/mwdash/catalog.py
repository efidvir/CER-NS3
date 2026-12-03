"""Catalogue of everything an experiment can choose: GET meta, sysinfo and docs (DESIGN.md section 4.1).

The shipped sources decide what exists: scenarios, target kinds, parameters, simulator options, defaults, realism steps.
catalog/arguments.json adds labels, units, ranges and help.  A scenario, parameter or option that only the source knows
still appears, with its own name.  differences() compares the file with the sources (tools/check_catalog.py prints it, and
``meta`` carries it), so an image built from another simulator says by itself what the file does not describe.

Other modules may use: simulator, arguments, scenarios, host, active_algorithm.
"""
from __future__ import annotations

import ast
import functools
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from . import config
from .config import APP, CODE, LABELS, NAME, NEW_IDS, Bad, load_json
from .http import Req, route

TEXTS = APP / "catalog/arguments.json"
#: facts of the image build, written by newer images: trace, debug_binary, ns3, profile, log_components, log_all_only
IMAGE_INFO = APP.parent / "image_info.json"
SIM = CODE / "unified_sim/cc/mw-unified.cc"
CALIB = CODE / "unified_sim/calib"
ALARMS = CODE / "unified_sim/writer/alarm_catalog.json"
#: program name in arguments.json -> its source file
PROGRAMS = {"make_cases.py": "unified_sim/runner/make_cases.py", "run_case.py": "unified_sim/runner/run_case.py",
            "launch.py": "unified_sim/runner/launch.py", "insight_writer.py": "unified_sim/writer/insight_writer.py",
            "insight_to_algorithm_input.py": "unified_sim/translate/insight_to_algorithm_input.py",
            "magneton.py": "magneton_runner/adapters/magneton.py", "common.py": "unified_sim/report/common.py"}
DOCS = {"scenarios": "SCENARIOS.md", "realism": "REALISM.md", "algorithms": "ALGORITHMS_AND_EVALUATION.md"}
#: the dashboard's own documents, copied into the image by the Dockerfile
OWN_DOCS = {"guide": "README.md", "design": "DESIGN.md"}
#: every Arg has these keys (DESIGN.md 4.1), then path, source, why, format, on_label and unavailable
ARG = {"key": None, "label": None, "type": "text", "default": None, "min": None, "max": None, "step": None, "choices": [],
       "unit": None, "help": "", "where": "simulator", "flag": None, "advanced": False, "only_if": {}, "path": None,
       "source": None, "why": None, "format": None, "on_label": None, "unavailable": None}


def once_per_version(fn):
    """fn(path), computed again when the file changed.  One look at the file per second: on a mounted folder each costs
    some milliseconds, and one answer needs the texts many times."""
    kept: dict[Path, tuple] = {}

    @functools.wraps(fn)
    def get(path: Path):
        old = kept.get(path)
        if old and time.monotonic() - old[0] < 1:
            return old[2]
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
        val = old[2] if old and old[1] == sig else fn(path)
        kept[path] = (time.monotonic(), sig, val)
        return val
    return get


@once_per_version
def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise Bad(f"{path} is not valid JSON ({e}); correct the file") from None


def texts() -> dict:
    return read_json(TEXTS)


def number(s: str):
    """The number a source writes as text; None for an empty or another text."""
    try:
        return int(s) if re.fullmatch(r"-?\d+", s) else float(s)
    except ValueError:
        return None


# ---------------------------------------------------------------------------- what the simulator source says

@once_per_version
def _simulator(path: Path) -> dict:
    src = path.read_text(encoding="utf-8", errors="replace")
    reg = src[src.index("ScenarioDef>& Registry()"):]
    reg = reg[:reg.index("return reg;")]
    scen = [{"id": m[1], "text": m[4], "targets": [t.strip().replace("TK_", "").lower() for t in m[2].split("|")],
             "params": [{"name": a, "default": b, "enum": c} for a, b, c in
                        re.findall(r'\{"(\w+)",\s*"([^"]*)",\s*"([^"]*)"\}', m[3])]}
            for m in re.finditer(r'\{"([PN]-\d+)",\s*([A-Z_ |]+?),\s*(\{.*?\}),\s*"([^"]*)"\}', reg, re.S)]
    # struct Config: "type name = value, name = value;" gives the defaults of the command line
    block = re.sub(r"//.*", "", src[src.index("struct Config\n"):].split("\n};", 1)[0])
    conf = {}
    for kind, names in re.findall(r"^\s+([\w:]+) ([^;{}]+);", block, re.M):
        for name, text in re.findall(r'(\w+)(?:\s*=\s*("[^"]*"|[^,\s]+))?', names):
            x = text.strip('"') if "string" in kind else number(text or "0")
            conf[name] = float(x) if kind == "double" and x is not None else x
    opts = {}
    for flag, text, var in re.findall(r'cmd\.AddValue\("(\w+)",\s*((?:"(?:[^"\\]|\\.)*"\s*)+),\s*cfg\.(\w+)\)', src):
        opts[flag] = {"help": "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', text)), "default": conf.get(var)}

    def ids(name):          # the quoted ids of a list that runs over several lines with comments
        at = src.find(f"static const char* {name} =")
        return re.findall(r'\\"([^"\\]+)\\"', re.sub(r"//.*", "", src[at:at + 6000]).split(";")[0]) if at >= 0 else []
    skip = re.search(r'kRealismDefaultSkip = "([^"]*)"', src)
    return {"scenarios": scen, "config": conf, "options": opts, "steps": ids("kRealismSteps"), "fixed": ids("kRealismFixed"),
            "default_skip": skip[1] if skip else ""}


def simulator() -> dict:
    """{scenarios, config, options, steps, fixed, default_skip} of the shipped mw-unified.cc."""
    return _simulator(SIM)


def parameter(p: dict, q: dict) -> dict:
    """One scenario parameter: name, default and allowed values from the source ``p``, the rest from arguments.json ``q``."""
    enum = p["enum"].split("|") if "|" in p["enum"] else []
    kind = q.get("type") or ("bool" if enum == ["true", "false"] else "enum" if enum else "text" if p["enum"] else "number")
    known = {c["value"]: c for c in q.get("choices") or []}         # "" stands for a parameter that is left out
    choices = [c for v, c in known.items() if v == "" or v in enum]
    choices += [{"value": v, "label": v} for v in enum if v not in known]
    return {"name": p["name"], "label": q.get("label") or p["name"], "default": number(p["default"]) if kind == "number" else p["default"], "type": kind,
            "choices": [] if kind == "bool" else choices, **{k: q.get(k) for k in ("unit", "min", "max", "step", "help")}}


def scenarios() -> list[dict]:
    """The scenarios of Registry(), with the texts of arguments.json."""
    words, types, out = texts().get("scenarios") or {}, read_json(ALARMS)["types"], []
    # the alarm key of a name: that of expected_popups.json, else the most frequent one with this name
    key_of = {t.get("DESCRIPTION"): k for k, t in sorted(types.items(), key=lambda x: x[1].get("count") or 0)}
    key_of.update({types[k]["DESCRIPTION"]: k for k in popups()["description_of_key"] if k in types})
    for s in simulator()["scenarios"]:
        i, t = s["id"], words.get(s["id"]) or {}
        alarms, pars = t.get("signature") or [], t.get("params") or {}
        # step: the realism step without which the simulator refuses the scenario; ends: what the two ends of a target mean
        out.append({"id": i, "label": LABELS.get(i, i), "title": t.get("title") or s["text"], "text": s["text"],
                    "targets": s["targets"], "needs_realism": t.get("needs_realism", i in NEW_IDS),
                    "step": _new_steps(CODE / "unified_sim/runner/make_cases.py").get(i), "ends": t.get("ends"),
                    **{k: t.get(k) for k in ("group", "mechanism", "target_rule", "root_rule", "signature_note")},
                    "signature": alarms, "signature_keys": [key_of.get(a) for a in alarms],
                    "params": [parameter(p, pars.get(p["name"]) or {}) for p in s["params"]]})
    return out


@once_per_version
def _new_steps(path: Path) -> dict:
    m = re.search(r"^NEW_STEP\s*=\s*(\{.*?\})", path.read_text(encoding="utf-8"), re.M | re.S)
    return ast.literal_eval(m[1]) if m else {}


def popups() -> dict:
    return read_json(CODE / "unified_sim/runner/expected_popups.json")


def steps() -> list[dict]:
    """Realism steps: those of the build, then the runner's own; default_on is the build's state without --realismSkip."""
    sim, words = simulator(), {s["id"]: s for s in texts().get("realism_steps") or []}
    off = sim["default_skip"].split(",")
    out = [{"id": i, "title": "", "where": "simulator", "round": None, **words.get(i, {}),
            "switchable": i not in sim["fixed"], "default_on": i not in off} for i in sim["steps"]]
    out += [{**s, "switchable": False, "default_on": True} for i, s in words.items()
            if i not in sim["steps"] and not by_simulator(s)]

    def order(s):           # 2.9 before 2.10, the letters last
        return [(not x.isdigit(), int(x) if x.isdigit() else 0, x) for x in re.findall(r"\d+|\D+", s["id"])]
    return sorted(out, key=order)


def by_simulator(step: dict) -> bool:
    return bool(re.search("simulator|writer", step["where"]))


# ---------------------------------------------------------------------------- calibrations, arguments, build, host

@once_per_version
def _facts(path: Path) -> str:
    s = json.loads(path.read_text(encoding="utf-8")).get("source") or {}
    win = [str(x)[:10] for x in s.get("pm_window_utc") or []]
    part = [f"{s['pm_link_ends']:,} link ends"] if s.get("pm_link_ends") else []
    part += [f"PM from {win[0]} to {win[1]}"] if len(win) == 2 else []
    part += [f"{s['alarm_rows_kept']:,} alarms"] if s.get("alarm_rows_kept") else []
    return "Measured on " + ", ".join(part) + "." if part else ""


def calibrations() -> list[dict]:
    """The calibrations whose file is in the image; the numbers in the note come from the file itself."""
    out = []
    for c in texts().get("calibrations") or []:
        p = CALIB / f"calib_{c['id']}.json"
        if p.is_file():
            out.append({**c, "file": p.relative_to(CODE).as_posix(), "note": f"{c['note']} {_facts(p)}".strip()})
    return out


def arguments() -> list[dict]:
    """The groups of arguments.json, completed with what only this image and this machine know."""
    f, sim, cpus, b = texts(), simulator(), config.cpus(), build()
    groups = [{"note": None, **g, "args": [{**ARG, **a} for a in g["args"]]} for g in f["groups"]]
    seen = " ".join(str(a["flag"]) for g in groups for a in g["args"])
    more = [{**ARG, "key": k, "label": k, "type": {str: "text", int: "int", float: "number"}.get(type(o["default"]), "text"),
             "default": o["default"], "help": o["help"], "flag": "--" + k, "path": "sim_flags." + k, "advanced": True}
            for k, o in sim["options"].items() if not re.search(rf"--{k}\b", seen) and k not in f["fixed"]["mw-unified.cc"]]
    if more:
        groups.append({"id": "more", "title": "Further simulator options", "note": "Options of this build that the catalogue "
                       "does not describe yet; the help is the simulator's own.", "args": more})
    by = {a["key"]: a for g in groups for a in g["args"]}
    versions = [p.parent.name for p in sorted(config.ALGOS.glob("*/meta.json")) if NAME.fullmatch(p.parent.name)]
    for key, more_choices in (("calib", [(c["id"], c["label"]) for c in calibrations()]),
                              ("realism_skip", [(s["id"], f"{s['id']} {s['title']}") for s in steps() if s["switchable"]]),
                              ("algorithm_version", [(v, v) for v in versions]),
                              ("ns3_log_components", [(c, c) for c in b["log_components"]])):
        by[key]["choices"] = by[key]["choices"] + [{"value": v, "label": text} for v, text in more_choices]
    by["jobs"].update(default=max(1, cpus // 2), max=cpus)
    if not b["debug_binary"]:
        by["ns3_log_on"]["unavailable"] = "This image has no ns-3 debug build; build the image with it to use the log."
    return groups


def build() -> dict:
    """What is in this image.  Without image_info.json (image v8) ns-3 version and profile come from the library names."""
    info, img = load_json(CODE / "BUILD_INFO.json"), load_json(IMAGE_INFO)
    lib = next((m for p in Path(config.NS3, "build/lib").glob("libns3*-core*.so*")
                if (m := re.fullmatch(r"libns(3[\d.]*)-core(?:-(\w+))?\.so", p.name))), None)
    return {**{k: info.get(k) for k in ("simulator", "source_md5", "sets")}, "ns3": img.get("ns3") or (lib and lib[1]),
            "profile": img.get("profile") or (lib and (lib[2] or "release")), "trace": bool(img.get("trace")),
            "debug_binary": bool(img.get("debug_binary")) and os.access(config.BINARY_DEBUG, os.X_OK),
            "magneton": config.has_magneton(),
            **{k: [str(c) for c in img.get(k) or []] for k in ("log_components", "log_all_only")}}


def active_algorithm() -> str:
    """The Magneton version of /data/algorithms/active.json; the built-in one when its folder is gone."""
    v = str(load_json(config.ALGOS / "active.json").get("version") or "")
    return v if NAME.fullmatch(v) and (config.ALGOS / v / "meta.json").is_file() else "builtin"


def host() -> dict:
    """Processors, memory and disk that the container may use (in Docker Desktop: of its virtual machine), in bytes."""
    total, free = config.memory()
    disk = shutil.disk_usage(next(p for p in (config.DATA, *config.DATA.parents) if p.exists()))
    return {"cpus": config.cpus(), "mem_total": total, "mem_available": free,
            "disk_free": disk.free, "disk_total": disk.total}


_CPU, _CPU_LOCK = {"t": 0.0, "total": 0, "idle": 0, "share": None}, threading.Lock()


def cpu_share() -> float | None:
    """Busy part of all cores (0 to 1) since the last call; within half a second the last value is given again."""
    def sample():
        v = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
        return sum(v), v[3] + v[4]
    with _CPU_LOCK:
        try:
            if not _CPU["t"]:
                _CPU["total"], _CPU["idle"] = sample()
                time.sleep(0.1)
            elif time.time() - _CPU["t"] < 0.5:
                return _CPU["share"]
            total, idle = sample()
        except (OSError, ValueError):
            return None
        if total > _CPU["total"]:
            _CPU["share"] = round(1 - (idle - _CPU["idle"]) / (total - _CPU["total"]), 3)
        _CPU.update(t=time.time(), total=total, idle=idle)
        return _CPU["share"]


@route("GET", "sysinfo")
def sysinfo(rq: Req | None = None) -> dict:
    return {**host(), "cpu": cpu_share(), "load": [round(x, 2) for x in os.getloadavg()] if hasattr(os, "getloadavg") else None}


@route("GET", "meta")
def meta(rq: Req | None = None) -> dict:
    b = build()
    parts, all_only = b.pop("log_components"), b.pop("log_all_only")
    return {"build": b, "host": host(), "binary_ok": os.access(config.BINARY, os.X_OK), "default_skip": simulator()["default_skip"],
            "calibrations": calibrations(), "scenarios": scenarios(), "arguments": arguments(), "realism_steps": steps(),
            "ns3_log_components": parts, "ns3_log_all_only": all_only, "active_algorithm": active_algorithm(),
            "fixed": texts()["fixed"], "catalog_differences": safe_differences()}


# ---------------------------------------------------------------------------- the shipped documents

def document(page: str) -> Path:
    if page in DOCS:
        return CODE / "docs" / DOCS[page]
    p = Path(os.environ.get("MWU_DOCS") or APP.parent / "docs", OWN_DOCS[page])
    if not p.is_file():
        raise Bad(f"this image does not hold {p.name}; read it in the folder of the dashboard, or build the image again")
    return p


def sections(page: str) -> tuple[list[str], list[dict]]:
    """(lines, headings) of a document.  A heading's id is R-1 in the scenario page, its number, or its words; in the realism
    page it is section-2.2, because 2.2 is a step there."""
    lines, out, code = document(page).read_text(encoding="utf-8").splitlines(), [], False
    for i, line in enumerate(lines):
        code ^= line.lstrip().startswith("```")
        m = None if code else re.match(r"(#{1,5}) (.+)", line)
        if m:
            n = re.match(r"([RN]-\d+|BG)\b|(\d+(?:\.\d+)*)", m[2])
            words = re.sub(r"[^a-z0-9]+", "-", m[2].lower()).strip("-")
            num = n and ("section-" if page == "realism" else "") + n[0]
            out.append({"id": num if n and (n[2] or page == "scenarios") else words, "title": re.sub(r"[`*]", "", m[2]),
                        "level": len(m[1]), "line": i})
    return lines, out


def covers(cell: str, step: str) -> bool:
    """Is the step in a table cell such as "4.1-4.4, 4.8", "2.8 (2.8u)" or "C1-C4, C4b"?"""
    for x in re.split(r"[,\s()]+", cell.strip(" `*")):
        m = re.fullmatch(r"(\D*(?:\d+\.)?)(\d+)-\1(\d+)", x)         # a range: the same prefix, then two numbers
        n = step[len(m[1]):] if m and step.startswith(m[1]) else ""
        if step in x.split("-") or n.isdigit() and int(m[2]) <= int(n) <= int(m[3]):
            return True
    return False


def step_text(lines: list[str], heads: list[dict], step: str) -> str:
    """The rows of a realism step in the tables of REALISM.md section 2, each with the words that stand before its table."""
    out = []
    for i, line in enumerate(lines):
        at = next((h for h in reversed(heads) if h["line"] < i), {"id": ""})
        if at["id"].startswith("section-2") and line.startswith("|") and covers(line.split("|")[1], step):
            top = next(j for j in range(i, 0, -1) if not lines[j - 1].startswith("|"))      # first line of the table
            out += ["\n".join([lines[top], lines[top + 1], line]), "\n".join(lines[at["line"] + 1:top]).strip()]
    return "\n\n".join(out)


@route("GET", "docs")
def docs(rq: Req) -> dict:
    """A shipped document, or its section for ``id``: R-1 (or P-1), a realism step such as 2.4, a section number, a heading.
    ``root`` and ``file`` open it in the viewer; root is null for the dashboard's own documents."""
    page, want = rq.q.get("page") or "", (rq.q.get("id") or "").strip()
    if page not in DOCS | OWN_DOCS:
        raise Bad("page: choose " + ", ".join(DOCS | OWN_DOCS))
    lines, heads = sections(page)
    out = {"page": page, "id": want or None, "title": heads[0]["title"], "root": "code" if page in DOCS else None,
           "file": "docs/" + (DOCS | OWN_DOCS)[page],
           "text": "\n".join(lines), "sections": [{k: h[k] for k in ("id", "title", "level")} for h in heads]}
    if not want:
        return out
    step = next((s for s in steps() if s["id"] == want), None) if page == "realism" else None
    if step and (text := step_text(lines, heads, want)):
        return {**out, "title": f"Step {want}: {step['title']}", "text": text}
    want = LABELS.get(want, want)
    hit = next((i for i, h in enumerate(heads) if h["id"] in (want, "section-" + want)), None)
    if hit is None:
        raise Bad(f"{Path(out['file']).name} has no section {want[:60]!r}; without id the whole page comes, with the list of its "
                  "sections")
    end = next((h["line"] for h in heads[hit + 1:] if h["level"] <= heads[hit]["level"]), len(lines))
    return {**out, "id": heads[hit]["id"], "title": heads[hit]["title"], "text": "\n".join(lines[heads[hit]["line"]:end]).rstrip()}


# ---------------------------------------------------------------------------- arguments.json against the sources

def value(node):
    """Value of a constant expression of a Python source (numbers, texts, tuples, products); None for anything else."""
    if isinstance(node, (ast.Tuple, ast.List)):
        return (tuple if isinstance(node, ast.Tuple) else list)(value(x) for x in node.elts)
    if isinstance(node, ast.Dict):
        return {value(k): value(v) for k, v in zip(node.keys, node.values) if k is not None}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        a, b = value(node.left), value(node.right)
        return a * b if isinstance(a, (int, float)) and isinstance(b, (int, float)) else None
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "os.environ.get" and len(node.args) == 2:
        return value(node.args[1])          # the default of an environment variable
    return node.value if isinstance(node, ast.Constant) else None


@once_per_version
def _program(path: Path) -> dict:
    """{constants, options: {--name: default}, functions, env: names} of a Python program, read without running it."""
    src = path.read_text(encoding="utf-8")
    tree, out = ast.parse(src), {"const": {}, "options": {}, "functions": set(), "init": {}, "src": src}
    out["env"] = set(re.findall(r"""os\.environ\.get\(["'](\w+)""", src))
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            t, v = n.targets[0], value(n.value)
            pairs = zip(t.elts, v) if isinstance(t, ast.Tuple) and isinstance(v, tuple) else [(t, v)]
            out["const"].update({x.id: y for x, y in pairs if isinstance(x, ast.Name) and x.id not in out["const"]})
        elif isinstance(n, ast.FunctionDef):
            out["functions"].add(n.name)
            if n.name == "__init__":
                out["init"].update({a.arg: value(d) for a, d in zip(n.args.kwonlyargs, n.args.kw_defaults)})
        elif isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "add_argument" and str(value(n.args[0])).startswith("--"):
            kw = {k.arg: k.value for k in n.keywords}
            out["options"][value(n.args[0])[2:]] = False if value(kw.get("action")) == "store_true" else value(kw.get("default"))
    return out


def program(name: str) -> dict:
    if name == "magneton.py" and not config.has_magneton():
        return {"const": {}, "options": {}, "functions": set(), "init": {}, "src": "", "env": set()}
    return _program(CODE / PROGRAMS[name])


def source_value(source: str) -> tuple[bool, object]:
    """(found, value) of an argument's ``source``, for example "make_cases.py SIM_HOURS" or "launch.py --jobs"."""
    prog, _, what = source.partition(" ")
    if prog == "mw-unified.cc":
        name = what.removeprefix("Config.")
        return name in simulator()["config"], simulator()["config"].get(name)
    p = program(prog)
    if what.endswith("()"):             # a rule instead of a value: the argument's default is empty
        return what[:-2] in p["functions"], None
    if what.startswith("--"):
        return what[2:] in p["options"], p["options"].get(what[2:])
    if what.startswith("row "):         # a constant in the case rows that make_cases.py writes
        m = re.search(rf'"{what[4:]}": (\d+)[,}}]', p["src"])
        return bool(m), m and int(m[1])
    name, _, key = what.partition(".")
    if prog == "magneton.py":
        return (True, p["const"][key]) if key in p["const"] else (key in p["init"], p["init"].get(key))
    v = p["const"].get(name)
    return (name in p["const"], v) if not key else (isinstance(v, dict) and key in v, (v or {}).get(key))


def check_arguments(f: dict, args: dict) -> tuple[list, list]:
    """Every argument is complete, its default is that of its source, and only_if names what exists."""
    bad, ok = ["arguments.json uses a key twice"] * (len(args) < sum(len(g["args"]) for g in f["groups"])), []
    for k, a in args.items():
        vals = [c["value"] for c in a["choices"]]
        if not (a["label"] and a["help"] and a["flag"] and a["path"]) or a["type"] == "enum" and a["default"] not in vals:
            bad.append(f"{k}: label, help, flag, path, or the default among the choices is missing")
        if isinstance(a["default"], (int, float)) and not (a["min"] or 0) <= a["default"] <= (a["max"] or 1e99):
            bad.append(f"{k}: the default {a['default']} is outside {a['min']} to {a['max']}")
        bad += [f"{k}: only_if names {o} = {v}, which no argument offers" for o, vs in a["only_if"].items() for v in vs
                if o not in args or args[o]["choices"] and v not in [c["value"] for c in args[o]["choices"]]]
        if a["source"] == "dashboard":
            (ok if a["why"] else bad).append(f"{k} = {a['default']}, chosen by the dashboard: {a['why']}")
            continue
        if str(a["source"]).startswith("magneton.py") and not config.has_magneton():
            ok.append(f"{k}: an option of Magneton, which this image does not hold")
            continue
        found, v = source_value(a["source"] or "mw-unified.cc ?")
        if not found or v != a["default"]:
            bad.append(f"{k}: default {a['default']!r}, but {a['source']} " + (f"says {v!r}" if found else "does not exist"))
    return bad, ok


def check_options(f: dict, args: dict) -> tuple[list, list]:
    """Every option of every program is an argument of the form, or is listed in ``fixed`` with the reason."""
    bad, ok, flags = [], [], " ".join(a["flag"] or "" for a in args.values())
    names = set(re.findall(r"--([\w-]+)", flags))
    have = {"mw-unified.cc": set(simulator()["options"]), "environment": set().union(*(program(p)["env"] for p in PROGRAMS)),
            "calibrations": {p.stem[6:] for p in CALIB.glob("calib_*.json")},
            **{p: set(program(p)["options"]) for p in PROGRAMS if program(p)["options"]}}
    used = {"environment": set(re.findall(r"\bMWU_\w+", flags)), "calibrations": {c["id"] for c in f["calibrations"]}}
    for prog, there in have.items():
        listed, offered = f["fixed"].get(prog) or {}, used.get(prog, names)
        bad += [f"{prog}: {x} is neither an argument nor in fixed" for x in sorted(there - set(listed) - offered)]
        bad += [f"{prog}: {x} does not exist" for x in sorted((set(listed) | used.get(prog, set())) - there)]
        ok += [f"{prog} {x} is fixed: {why}" for x, why in listed.items()]
    bad += [f"no program has the option --{x}" for x in sorted(names - set().union(*have.values()))]
    magneton = {k for k, a in args.items() if str(a["path"]).startswith("algorithm.options.")}
    if config.has_magneton():
        bad += [f"Magneton: option {x} is missing or unknown"
                for x in sorted(magneton ^ {*program("magneton.py")["init"], "variant"})]
    style = program("make_cases.py")["const"].get("WRITER_STYLE") or {}
    bad += [f"calibration {c['id']}: make_cases.py uses another writer style" for c in f["calibrations"]
            if c["writer_style"] != style.get(c["id"], "net_a" if c["id"] == "net_e" else None)]
    return bad, ok


def check_scenarios(f: dict) -> tuple[list, list]:
    """Ids, parameters, choices, ranges, expected alarms, report group and model of every scenario."""
    alarms, report = read_json(ALARMS)["types"], program("common.py")["const"]
    real = {a.get("DESCRIPTION") for a in alarms.values()}
    new, reg = program("make_cases.py")["const"].get("NEW_SCENARIOS") or [], {s["id"]: s for s in simulator()["scenarios"]}
    bad, ok = [f"scenario {x} is missing or unknown" for x in sorted(set(reg) ^ set(f["scenarios"]))], []
    for i in [x for x in reg if x in f["scenarios"]]:
        t, pars = f["scenarios"][i], {p["name"]: p for p in reg[i]["params"]}
        bad += [f"{i}: parameter {x} is missing or unknown" for x in sorted(set(pars) ^ set(t["params"]))]
        left, added = t.get("left_out") or {}, t.get("added") or {}
        want = {alarms[k]["DESCRIPTION"] for x in popups()["scenarios"][i]["popups"] for k in x.get("any_of") or [x["key"]]}
        want = want - set(left) | set(added) & real
        bad += [f"{i}: alarm {x!r} is missing or unknown" for x in sorted(want ^ set(t["signature"]))]
        ok += [f"{i}: alarm {x!r} of expected_popups.json is left out: {why}" for x, why in left.items()]
        ok += [f"{i}: alarm {x!r} comes in addition to expected_popups.json: {why}" for x, why in added.items()]
        group = "silent" if i in (report.get("SILENT_SCEN") or ()) else (report.get("SCEN") or {}).get(i, (0, t["group"]))[1]
        mine = (t["group"], t["needs_realism"])
        if mine != (group, i in new):
            bad.append(f"{i}: group and needs_realism are {mine}, but the sources say {(group, i in new)}")
        for n in [x for x in pars if x in t["params"]]:
            q, enum, d = t["params"][n], pars[n]["enum"], pars[n]["default"]
            kinds = ("text",) if enum == "*" else ("enum", "bool") if enum else ("number",)
            mine = {c["value"] for c in q.get("choices") or [] if c["value"]}
            if q["type"] not in kinds or not q.get("help") or q["type"] == "enum" and mine != set(enum.split("|")):
                bad.append(f"{i} {n}: type, help or choices do not fit the simulator ({enum or 'a number'})")
            if q["type"] == "number" and d and not q["min"] <= float(d) <= q["max"]:
                bad.append(f"{i} {n}: the default {d} is outside {q['min']} to {q['max']}")
    return bad, ok


def check_steps(f: dict) -> tuple[list, list]:
    """The realism steps of the build all have a title, and the file names no other simulator or writer step."""
    mine, real = {s["id"]: s for s in f["realism_steps"]}, simulator()["steps"]
    extra = [s for i, s in mine.items() if i not in real]
    bad = [f"realism step {x} has no title" for x in real if not (mine.get(x) or {}).get("title")]
    bad += [f"realism step {s['id']} is not in this build" for s in extra if by_simulator(s)]
    return bad, [f"realism step {s['id']} is not in the simulator: it belongs to the {s['where']}" for s in extra
                 if not by_simulator(s)]


def differences() -> tuple[list[str], list[str]]:
    """(differences, accepted) between arguments.json and the shipped sources; an accepted one has its reason."""
    f = texts()
    args = {a["key"]: {**ARG, **a} for g in f["groups"] for a in g["args"]}
    parts = [check_arguments(f, args), check_options(f, args), check_scenarios(f), check_steps(f)]
    return [x for bad, _ in parts for x in bad], [x for _, ok in parts for x in ok]


_DIFF: list = []


def safe_differences() -> list[str]:
    """The open differences, computed once per start; a source this code cannot read is one of them."""
    if not _DIFF:
        try:
            _DIFF.append(differences()[0])
        except Exception as e:  # noqa: BLE001  (the page must open with any simulator source)
            _DIFF.append([f"the comparison of arguments.json with the sources failed: {type(e).__name__}: {e}"])
    return _DIFF[0]
