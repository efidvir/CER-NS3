#!/usr/bin/env python3
"""Per-case Word documents: every simulated case, in sequence, one section per case.

    python unified_sim/report/make_case_docs.py --data <report>/data --figures <report>/figures \
        --out <report>/case_docs [--max-mb 140] [--sets real_anon,...] [--limit N]

Splitting rule: one document per topology set; a set whose estimated size
exceeds ``--max-mb`` (default 140 MB, below the ~150 MB limit) is split into volumes
``<set>_vol<k>.docx`` at topology boundaries (a topology is never split).  The estimate is the
sum of the case-map PNG sizes plus the topology figure plus a fixed 30 kB per case for text and
tables; the real file size is reported afterwards.  ``00_INDEX.docx`` and ``index.csv`` map
every case (sequence number, case id) to its file.

Each case section: facts (set, topology, size, fidelity, calibration, seed), scenario and why
(mechanism + the picker's target reason), the truth (root sites, root links, affected NEs, label
sites), the map with the fault marked, then for each algorithm (Magneton,
Magneton-insight) status, rank of the true root, hit/miss at top-1/3/10, runtime, and the top-10
list side by side with the true roots highlighted.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import OrderedDict
from pathlib import Path

import pandas as pd
from docx.enum.text import WD_BREAK
from docx.shared import Cm

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402
import docx_util as D  # noqa: E402
import figures as F  # noqa: E402

HIT_FILL = "D9F2E3"
MISS_FILL = "FBE3E2"
ROOT_FILL = "FFE9A8"
PER_CASE_OVERHEAD = 30_000


def _j(s, default):
    try:
        return json.loads(s) if isinstance(s, str) and s else default
    except Exception:
        return default


def _num(x):
    try:
        v = float(x)
        return None if v != v else v
    except Exception:
        return None


def topo_fig(set_: str, topo: str) -> Path:
    return C.UNIFIED / "topology" / "figures" / set_ / f"{topo}.png"


def plan_volumes(cases: pd.DataFrame, fig_dir: Path, max_bytes: int):
    """{set: [[topo,...] per volume]} using the size estimate."""
    plan = OrderedDict()
    for set_ in [s for s in C.SETS if s in set(cases["set"])] + sorted(set(cases["set"]) - set(C.SETS)):
        sub = cases[cases["set"] == set_]
        vols, cur, cur_b = [], [], 0
        for topo, g in sub.groupby("topo", sort=True):
            b = sum((F.map_path(fig_dir, c).stat().st_size if F.map_path(fig_dir, c).is_file() else 0)
                    for c in g["case_id"]) + PER_CASE_OVERHEAD * len(g)
            tf = topo_fig(set_, topo)
            b += tf.stat().st_size if tf.is_file() else 0
            if cur and cur_b + b > max_bytes:
                vols.append(cur)
                cur, cur_b = [], 0
            cur.append(topo)
            cur_b += b
        if cur:
            vols.append(cur)
        plan[set_] = vols
    return plan


def case_section(doc, c: dict, arms: dict, fig_dir: Path):
    sid = c["scen_id"]
    name, group, purpose = C.SCEN.get(sid, (sid, "?", ""))
    doc.add_heading(f"#{c['seq']}  {c['case_id']}  -  {sid} {name}", level=2)
    unit = c.get("t_sim_s")
    facts = [
        ("Topology", f"{c['set']} / {c['topo']}  ({c['n_sites']} sites, {c['n_links']} links; size bucket {c['size_bucket']})"),
        ("Fidelity", c["fidelity"] + (f" (rateScale {c['rate_scale']})" if c["fidelity"] == "high" and c.get("rate_scale") else "")),
        ("Scenario", f"{sid}: {name}   [category group: {group}]"),
        ("Fault spec", c["faults"] or "none (no fault injected)"),
        ("Target and why", (c["target"] or "-") + "  -  " + (c["target_why"] or "-")),
        ("Calibration / seed", f"calib_{c['calib_pop']} (re-keyed runner copy) / seed {c['seed']}"),
        ("Translator window", f"{c.get('win_nodes') or '-'} sites, {c.get('win_nes') or '-'} NEs, "
                              f"{c.get('win_symptoms') or '-'} alarms (symptoms), {c.get('win_pm_records') or '-'} PM records; "
                              f"{c.get('n_bg_episodes') or 0} background episodes in truth.json"),
        ("Case state", f"{c['state']}; scoring: {c['score_state']}"
                       + (f"; sim {float(unit):.1f} s" if _num(unit) is not None else "")),
    ]
    D.kv_table(doc, facts)
    D.para(doc, "Why this scenario: " + purpose, italic=True, size=8.5, space_after=2)
    roots = _j(c["root_names"], [])
    rlinks = _j(c["root_links"], [])
    if c["score_state"] in ("scored", "score_pending", "no_root", "not_finished"):
        truth = (f"Truth: root site(s) {', '.join(roots) or '-'}"
                 + (f"; root link(s) {', '.join(rlinks)}" if rlinks else "")
                 + f"; {c['n_affected_ne']} affected NE(s); {c['n_label_sites']} label site(s) after mapping to the translator's sites"
                 + (f"; {c['label_unmapped']} root node(s) not in the Insight inventory (unmappable)" if str(c['label_unmapped']) not in ("0", "") else ""))
    else:
        truth = "Truth: no root cause (case not scored; BASE and N-6 have empty root lists)."
    D.para(doc, truth, bold=True, size=8.5, space_after=3)
    mp = F.map_path(fig_dir, c["case_id"])
    if mp.is_file():
        doc.add_picture(str(mp), width=Cm(17.0 if int(c["n_sites"]) > 60 else 12.5))
    else:
        D.para(doc, "(no map: case not finished)", italic=True)
    # results summary
    scored = c["score_state"] == "scored"
    hdr = ["Algorithm", "Status", "Rank of true root", "Universe", "Top-1", "Top-3", "Top-10", "Per-root rank", "Runtime s"]
    rows = []
    for arm in C.order_keys(arms):          # series "<arm>|<protocol>": both protocols, one row each
        a = arms.get(arm)
        if a is None:
            continue
        rk = _num(a.get("rank"))
        cells = [C.label_of(arm), a["status"]]
        if scored:
            uni = int(_num(a.get("universe")) or 0)
            miss = rk is not None and rk > uni
            cells.append((f"{int(rk)}" + (" (miss = universe+1)" if miss else ""),
                          {"bold": True, "fill": MISS_FILL if miss else None}))
            cells.append(uni)
            for k in C.KS:
                h = int(_num(a.get(f"top{k}")) or 0)
                cells.append(("hit" if h else "miss", {"fill": HIT_FILL if h else MISS_FILL, "bold": bool(h)}))
            pr = _j(a.get("rank_per_root"), {})
            cells.append(", ".join(f"{k}:{v if v is not None else 'not ranked'}" for k, v in pr.items()) or "-")
        else:
            cells += ["unscored", a.get("universe") or "-", "-", "-", "-", "-"]
        rt = _num(a.get("runtime_s"))
        cells.append(f"{rt:.2f}" if rt is not None else "-")
        rows.append(cells)
    D.table(doc, hdr, rows, widths_cm=[3.4, 1.6, 2.3, 1.4, 1.0, 1.0, 1.1, 3.6, 1.4], size=7.5, zebra=False)
    # top-10 side by side, one table per protocol
    for proto in [p for p in C.PROTOCOLS if any(C.ser_split(k)[1] == p for k in arms)]:
        top10_table(doc, {a: arms.get(C.ser_key(a, proto)) for a in C.ARMS}, C.PROTO_LABEL[proto])
    notes = [f"{C.short_of(a)}: {(arms.get(a) or {}).get('notes') or '-'}" for a in C.order_keys(arms)]
    D.para(doc, "Algorithm notes. " + " | ".join(notes), size=7, color="555555", space_after=2)
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def top10_table(doc, arms: dict, proto_label: str):
    tops = {arm: _j((arms.get(arm) or {}).get("top10_list"), []) for arm in C.ARMS}
    D.para(doc, f"Top-10 candidates per algorithm, protocol {proto_label} (rank, site, score; true root sites "
                "highlighted). Top-1 = row 1, top-3 = rows 1-3.", size=8, italic=True, space_after=1)
    trows = []
    for i in range(10):
        r = [str(i + 1)]
        any_ = False
        for arm in C.ARMS:
            lst = tops[arm]
            if i < len(lst):
                any_ = True
                _, _, _, disp, sc, is_root = lst[i]
                txt = f"{disp}  ({sc:.3g})" if isinstance(sc, (int, float)) else disp
                if is_root:
                    r.append((txt + "  ROOT", {"bold": True, "fill": ROOT_FILL}))
                else:
                    r.append(txt)
            else:
                r.append(("-" if i else f"(no ranking: {(arms.get(arm) or {}).get('status', '-')})", {"italic": True}))
        if any_ or i == 0:
            trows.append(r)
    D.table(doc, ["#"] + [C.ARM_LABEL[a] for a in C.ARMS], trows,
            widths_cm=[0.8] + [16.5 / len(C.ARMS)] * len(C.ARMS), size=7.5)


def topo_section(doc, set_: str, topo: str, g: pd.DataFrame, manifest: dict):
    doc.add_heading(f"Topology {set_} / {topo}", level=1)
    first = g.iloc[0]
    tinfo = ((manifest or {}).get("topologies") or {}).get(f"{set_}/{topo}") or {}
    pairs = [("Sites / links", f"{first['n_sites']} / {first['n_links']}"
              + (f" ({tinfo.get('n_radio')} radio, {tinfo.get('n_cores')} core)" if tinfo else "")),
             ("Calibration", f"calib_{first['calib_pop']}" + (f": {tinfo.get('calib_reason')}" if tinfo.get('calib_reason') else "")),
             ("Seed", str(first["seed"])),
             ("Cases in this document", f"{len(g)} (#{g['seq'].min()} .. #{g['seq'].max()}); fidelities: "
              + ", ".join(sorted(set(g['fidelity']))))]
    D.kv_table(doc, pairs)
    tf = topo_fig(set_, topo)
    if tf.is_file():
        doc.add_picture(str(tf), width=Cm(12.0))
        D.para(doc, "Topology figure (topology/figures): km east/north of the core site; red star = core site, "
                    "red = ring core, blue = hub, green = relay, grey = leaf; dashed orange = leased.", size=7.5, italic=True)
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def build(data: Path, fig_dir: Path, out: Path, max_mb: float, sets: list | None, limit: int | None,
          src_manifest: Path | None):
    cases = pd.read_csv(data / "cases_table.csv", dtype=str, keep_default_na=False)
    res = pd.read_csv(data / "results.csv", dtype=str, keep_default_na=False)
    cases["seq"] = cases["seq"].astype(int)
    cases = cases.sort_values("seq")
    if sets:
        cases = cases[cases["set"].isin(sets)]
    if limit:
        cases = cases.head(limit)
    unfinished = cases[cases["state"] != "done"]
    cases = cases[cases["state"] == "done"]  # documents cover finished cases; the index lists the rest
    arms_of = {}
    for r in res.to_dict("records"):
        arms_of.setdefault(r["case_id"], {})[C.ser_key(r["arm"], r.get("protocol") or "window")] = r
    manifest = C.load_json(src_manifest) if src_manifest else None
    meta = C.load_json(data / "collect_meta.json") or {}
    out.mkdir(parents=True, exist_ok=True)
    plan = plan_volumes(cases, fig_dir, int(max_mb * 1e6))
    index_rows, files = [], []
    for set_, vols in plan.items():
        for vi, topos in enumerate(vols, 1):
            fname = f"{set_}.docx" if len(vols) == 1 else f"{set_}_vol{vi:02d}.docx"
            sub = cases[(cases["set"] == set_) & (cases["topo"].isin(topos))]
            t0 = time.time()
            doc = D.new_document()
            doc.add_heading(f"Unified simulator corpus - per-case report: {set_}"
                            + (f" (volume {vi} of {len(vols)})" if len(vols) > 1 else ""), level=0)
            D.para(doc, f"Cases #{sub['seq'].min()} to #{sub['seq'].max()} ({len(sub)} cases) on {len(topos)} "
                        f"topolog{'y' if len(topos) == 1 else 'ies'}. Results source: {Path(meta.get('src', '')).name} "
                        f"(collected {meta.get('collected', '-')}). Generated {time.strftime('%Y-%m-%d %H:%M')}.")
            D.para(doc, "How to read a case: the map shows the network on a km grid relative to the core site "
                        "(no absolute coordinates). Red stars are the true root sites, thick red lines the root links, "
                        "amber rings the NEs the simulator lists as affected, and the open triangle / diamond "
                        "the top-1 site of Magneton / Magneton-insight. Rank = best 1-based rank of any "
                        "true root site; a non-answer or an unranked root counts as universe + 1 (a miss). BASE and N-6 "
                        "have no root and are not scored; their top-10 lists show what the algorithms flag without a fault. "
                        "Site names are the anonymised S#### ids (generator_orig sites are shown as N#### node ids).",
                   size=8.5)
            D.add_toc(doc, "1-2")
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
            for topo in topos:
                g = sub[sub["topo"] == topo]
                topo_section(doc, set_, topo, g, manifest)
                for c in g.to_dict("records"):
                    case_section(doc, c, arms_of.get(c["case_id"], {}), fig_dir)
                    index_rows.append({"seq": c["seq"], "case_id": c["case_id"], "set": set_, "topo": topo,
                                       "fidelity": c["fidelity"], "scenario": c["scen_id"],
                                       "scen_name": c["scen_name"], "group": c["group"],
                                       "score_state": c["score_state"], "file": fname,
                                       **{f"rank_{a}": (arms_of.get(c["case_id"], {}).get(C.ser_key(a)) or {}).get("rank", "")
                                          for a in C.ARMS},
                                       **{f"rank_{a}_onset": (arms_of.get(c["case_id"], {}).get(C.ser_key(a, "onset"))
                                                              or {}).get("rank", "") for a in C.ARMS}})
            p = out / fname
            doc.save(str(p))
            files.append({"file": fname, "set": set_, "volume": vi, "topologies": len(topos),
                          "cases": len(sub), "first_seq": int(sub["seq"].min()), "last_seq": int(sub["seq"].max()),
                          "mb": round(p.stat().st_size / 1e6, 2), "build_s": round(time.time() - t0, 1)})
            print(f"[case_docs] {fname}: {len(sub)} cases, {files[-1]['mb']} MB, {files[-1]['build_s']} s")
    for c in unfinished.to_dict("records"):
        index_rows.append({"seq": c["seq"], "case_id": c["case_id"], "set": c["set"], "topo": c["topo"],
                           "fidelity": c["fidelity"], "scenario": c["scen_id"], "scen_name": c["scen_name"],
                           "group": c["group"], "score_state": c["score_state"], "file": "(not finished)",
                           **{f"rank_{a}": "" for a in C.ARMS}, **{f"rank_{a}_onset": "" for a in C.ARMS}})
    index_rows.sort(key=lambda r: int(r["seq"]))
    if not index_rows:
        print("[case_docs] no cases")
        return files
    with open(out / "index.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(index_rows[0].keys()))
        w.writeheader()
        w.writerows(index_rows)
    # index document
    doc = D.new_document()
    doc.add_heading("Unified simulator corpus - per-case reports: index", level=0)
    D.para(doc, f"{len(index_rows)} cases, {len(index_rows) - len(unfinished)} finished and documented in {len(files)} document(s)"
                + (f"; {len(unfinished)} not finished at collection time (listed in index.csv as '(not finished)')" if len(unfinished) else "")
                + ". Splitting rule: one document per topology "
                f"set; a set larger than {max_mb:g} MB (estimated) is split into volumes at topology boundaries. "
                "The full case-by-case index (sequence number, case id, scenario, file, rank per algorithm) "
                "is index.csv next to this file; the dashboard has the same list with filters.")
    D.table(doc, ["File", "Set", "Vol", "Topologies", "Cases", "Seq range", "MB"],
            [[f["file"], f["set"], f["volume"], f["topologies"], f["cases"], f"#{f['first_seq']}..#{f['last_seq']}", f["mb"]]
             for f in files], size=8)
    doc.add_heading("Topologies", level=1)
    tro = []
    for (set_, topo), g in pd.DataFrame(index_rows).groupby(["set", "topo"], sort=False):
        g = g[g["file"] != "(not finished)"]
        if not len(g):
            continue
        tro.append([set_, topo, len(g), f"#{g['seq'].min()}..#{g['seq'].max()}", g["file"].iloc[0]])
    D.table(doc, ["Set", "Topology", "Cases", "Seq range", "File"], tro, size=7.5)
    if len(index_rows) <= 1500:
        doc.add_heading("Cases", level=1)
        D.table(doc, ["#", "Case", "Scenario", "Group", "File", "Rank M / MI"],
                [[r["seq"], r["case_id"], f"{r['scenario']} {r['scen_name']}", r["group"], r["file"],
                  " / ".join(str(r[f"rank_{a}"]) or "-" for a in C.ARMS)] for r in index_rows], size=7)
    doc.save(str(out / "00_INDEX.docx"))
    (out / "files.json").write_text(json.dumps(files, indent=1), encoding="utf-8")
    return files


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--figures", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--src", default=None, help="results dir, for the cases manifest (topology info)")
    ap.add_argument("--max-mb", type=float, default=140.0)
    ap.add_argument("--sets", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--jobs", type=int, default=8, help="processes for rendering missing maps")
    ap.add_argument("--update-toc", action="store_true",
                    help="fill the tables of contents with Microsoft Word (Windows + Word only; slow on big files)")
    a = ap.parse_args()
    F.render_maps(Path(a.data), Path(a.figures), a.jobs)
    man = C.find_manifest(Path(a.src)) if a.src else None
    files = build(Path(a.data), Path(a.figures), Path(a.out), a.max_mb, a.sets.split(",") if a.sets else None,
                  a.limit, man)
    if a.update_toc:
        failed = D.update_fields_with_word([Path(a.out) / f["file"] for f in files])
        print(f"[case_docs] TOC updated with Word; failed: {failed or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
