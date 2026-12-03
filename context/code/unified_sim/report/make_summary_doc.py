#!/usr/bin/env python3
"""Extensive summary Word document for a unified-simulator batch.

    python unified_sim/report/make_summary_doc.py --data <report>/data --src <results dir> \
        --out <report>/summary.docx [--figures <report>/figures/summary]

Sections: executive summary; what was simulated (topologies, scenarios, fidelity, calibration,
format); methods (pipeline, translator, algorithms, scoring); results (overall, by set and
fidelity, size, category group, scenario, rank distribution, answer status); per-category
analysis; runtime; what the results mean for Magneton; limitations;
appendix per topology.  Every number is computed from the collected results
table (``collect.py``) and the batch manifest; the prose around the numbers is conditional on
them, so the same script works on two cases and on a full corpus.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from docx.enum.text import WD_BREAK
from docx.shared import Cm

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402
import docx_util as D  # noqa: E402
import figures as F  # noqa: E402


# --------------------------------------------------------------------------- helpers
#: series shown (arm x protocol, common.SERIES order), set by build() from the results table
SER: list = [C.ser_key(a) for a in C.ARMS]
M_W, MI_W = (C.ser_key(a, "window") for a in C.ARMS)
M_O, MI_O = (C.ser_key(a, "onset") for a in C.ARMS)


def pct(v):
    return "-" if v is None or (isinstance(v, float) and np.isnan(v)) else f"{100 * v:.1f}%"


def num(v, nd=1):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return f"{int(v)}" if float(v).is_integer() else f"{v:.{nd}f}"


def summarize(df: pd.DataFrame) -> dict:
    """df: scored rows of one arm."""
    n = len(df)
    if not n:
        return {"n": 0}
    return {"n": n, "top1": df["top1"].mean(), "top3": df["top3"].mean(), "top10": df["top10"].mean(),
            "mrr": df["rr"].mean(), "median": float(df["rank"].median()),
            "answered": (df["status"] == "ok").mean()}


def by(sc: pd.DataFrame, key, order=None):
    """{category: {arm: summary}}"""
    cats = list(sc[key].dropna().unique())
    if order:
        cats = [c for c in order if c in cats] + sorted(c for c in cats if c not in order)
    else:
        cats = sorted(cats)
    return {c: {a: summarize(sc[(sc[key] == c) & (sc["series"] == a)]) for a in SER} for c in cats}


def metric_table(doc, tbl: dict, first_col: str, size=7.5):
    """One column block per series; with both protocols the block is top-1 / top-10 / median."""
    wide = len(SER) <= 3
    hdr = [first_col, "n"]
    for a in SER:
        s = C.short_of(a)
        hdr += [f"{s} top-1", "top-3", "top-10", "median"] if wide else [f"{s} top-1", "top-10", "median"]
    rows = []
    for cat, arms in tbl.items():
        n = max((arms[a].get("n", 0) for a in SER), default=0)
        r = [str(cat), n]
        for a in SER:
            s = arms[a]
            r += ([pct(s.get("top1")), pct(s.get("top3")), pct(s.get("top10")), num(s.get("median"))] if wide
                  else [pct(s.get("top1")), pct(s.get("top10")), num(s.get("median"))])
        rows.append(r)
    k = 4 if wide else 3
    return D.table(doc, hdr, rows, size=size if wide else min(size, 6.5),
                   widths_cm=[3.0, 0.7] + [(1.08 if wide else 0.78)] * (k * len(SER)))


def fig(doc, path, width=15.5, caption=None):
    doc.add_picture(str(path), width=Cm(width))
    if caption:
        D.para(doc, caption, italic=True, size=8, color="555555")


def note_kind(notes: str) -> str:
    s = (notes or "").lower()
    if "zero likelihood" in s:
        return "all diagnoses had zero likelihood"
    if "no minimal hitting set" in s:
        return "no minimal hitting set within the cardinality bound"
    if "no conflicts" in s:
        return "no conflicts (no symptom with error)"
    if "timeout" in s or "budget" in s:
        return "time budget"
    return "other"


def format_changes_counts() -> dict:
    p = C.UNIFIED / "FORMAT_CHANGES.md"
    out = {}
    if not p.is_file():
        return out
    comp = None
    for line in p.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^## Component (\w+): (\w+)", line)
        if m:
            comp = m.group(2)
            out[comp] = 0
            continue
        if comp and line.startswith("| ") and not line.startswith("| what") and not line.startswith("|---"):
            out[comp] += 1
    return out


# --------------------------------------------------------------------------- build
def build(data: Path, src: Path | None, out: Path, fig_dir: Path):
    global SER
    res = pd.read_csv(data / "results.csv")
    if "protocol" not in res.columns:          # batches collected before the protocol dimension
        res["protocol"] = "window"
    res["series"] = res["arm"] + "|" + res["protocol"].fillna("window")
    SER = [k for k in C.SERIES if k in set(res["series"])]
    has_onset = M_O in SER
    cases = pd.read_csv(data / "cases_table.csv")
    meta = C.load_json(data / "collect_meta.json") or {}
    man = C.load_json(C.find_manifest(src)) if src and C.find_manifest(src) else {}
    sc = res[res["scored"] == 1].copy()
    fig_dir.mkdir(parents=True, exist_ok=True)
    n_cases = len(cases)
    n_done = int((cases["state"] == "done").sum())
    n_scored = int((cases["score_state"] == "scored").sum())
    overall = {a: summarize(sc[sc["series"] == a]) for a in SER}
    partial = meta.get("progress_final") is False or n_done < n_cases

    doc = D.new_document()
    doc.add_heading("Unified microwave simulator corpus: RCA evaluation summary", level=0)
    D.para(doc, f"Results source: {Path(meta.get('src', '')).name} ({meta.get('cases_csv')}); collected "
                f"{meta.get('collected')}; generated {time.strftime('%Y-%m-%d %H:%M')} by "
                "unified_sim/report/make_summary_doc.py. Every number in this document is computed from the "
                "collected results (results.csv) and the batch manifest.", size=8.5, color="555555")
    if partial:
        D.para(doc, f"PARTIAL RESULTS: {n_done} of {n_cases} cases had finished when the results were collected; "
                    "numbers will change when the batch completes.", bold=True, color="B03030")
    D.add_toc(doc, "1-2")
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # ---------------------------------------------------------------- 1 executive summary
    doc.add_heading("1. Executive summary", level=1)
    sets_in = [s for s in C.SETS if s in set(cases["set"])]
    n_topo = cases.groupby(["set", "topo"]).ngroups
    fids = ", ".join(f"{f}: {int((cases['fidelity'] == f).sum())}" for f in sorted(cases["fidelity"].unique()))
    D.para(doc, f"The batch has {n_cases} cases on {n_topo} topologies ({', '.join(sets_in)}); fidelity {fids}. "
                f"{n_done} cases finished, {n_scored} are scored (BASE and N-6 have no root cause and are not scored).")
    rows = []
    for a in SER:
        s = overall[a]
        rows.append([C.label_of(a), s.get("n", 0), pct(s.get("top1")), pct(s.get("top3")), pct(s.get("top10")),
                     num(s.get("median")), f"{s.get('mrr', 0):.3f}" if s.get("n") else "-", pct(s.get("answered"))])
    D.table(doc, ["Algorithm", "Scored", "Top-1", "Top-3", "Top-10", "Median rank", "MRR", "Answered"], rows, size=8.5)
    p_bar = F.bar_metrics({a: overall[a] for a in SER if overall[a].get("n")}, fig_dir / "overall.png",
                          "All scored cases")
    fig(doc, p_bar, 13.5)
    m, mi = (overall.get(k, {}) for k in (M_W, MI_W))
    if m.get("n"):
        D.bullet(doc, f" ranks the true root in its top-10 in {pct(m['top10'])} of scored cases (top-1 {pct(m['top1'])}, median "
                      f"rank {num(m['median'])}); the Magneton-insight variant in {pct(mi.get('top10'))}.", bold_prefix="Magneton")
        D.bullet(doc, f" Magneton returned a ranking in {pct(m['answered'])} of scored cases. "
                      "Non-answers count as misses at rank universe + 1, so Magneton's numbers are dominated by its answer rate.",
                 bold_prefix="Answer rate.")
    if has_onset:
        mo = overall.get(M_O, {})
        D.bullet(doc, f" every case is scored twice from the same simulation: on the whole 6-h window (blind) and on the "
                      f"15 min after the injected fault start. "
                      f"Magneton top-1 {pct(m.get('top1'))} (window) vs {pct(mo.get('top1'))} (onset). The onset protocol is told when the fault started, "
                      "so it is an upper bound for a deployed system; the window protocol is the blind one.",
                 bold_prefix="Two protocols:")
    gtab = by(sc, "group", list(C.GROUPS))
    if gtab:
        best = max(gtab, key=lambda g: gtab[g][M_W].get("top10", -1))
        worst = min(gtab, key=lambda g: gtab[g][M_W].get("top10", 2))
        D.bullet(doc, f" Magneton is strongest on '{best}' faults (top-10 {pct(gtab[best][M_W].get('top10'))}) and "
                      f"weakest on '{worst}' faults (top-10 {pct(gtab[worst][M_W].get('top10'))}).",
                 bold_prefix="By category:")

    # ---------------------------------------------------------------- 2 what was simulated
    doc.add_heading("2. What was simulated", level=1)
    doc.add_heading("2.1 Topologies", level=2)
    D.para(doc, "Topology sets: generator_orig = converted copies of the "
                "original generator batch; generator_real = a new generator that reproduces the real connectivity logic "
                "(ring core, trees, leased lines) and passes the acceptance gate.")
    trows = []
    for s in sets_in:
        sub = cases[cases["set"] == s].drop_duplicates(["topo"])
        idx = C.UNIFIED / "topology" / "sets" / s / "index.csv"
        n_set = len(pd.read_csv(idx)) if idx.is_file() else "-"
        trows.append([s, n_set, len(sub), f"{sub['n_sites'].min()}-{sub['n_sites'].max()}",
                      int(sub["n_sites"].median()), int((cases["set"] == s).sum())])
    D.table(doc, ["Set", "Topologies in set", "Topologies in batch", "Sites (min-max)", "Median sites", "Cases"], trows, size=8.5)
    sz = cases.drop_duplicates(["set", "topo"]).groupby("size_bucket").size()
    D.para(doc, "Topologies per size bucket (sites): " + ", ".join(
        f"{b[2]}: {int(sz.get(b[2], 0))}" for b in C.SIZE_BUCKETS), size=8.5)
    doc.add_heading("2.2 Scenarios and category groups", level=2)
    D.para(doc, "The cases are BASE (no fault) and the chosen scenarios (docs/SCENARIOS.md); a scenario without a valid "
                "target in a topology is left out. Fault window and background are in section 2.3. Unless "
                "they were set by hand, targets are picked by make_cases.py from the simulator's own management tree with a "
                "seeded choice and a recorded reason. For reporting the scenarios are put in five category groups "
                "(this grouping is a report convention):")
    srows = []
    cnt = cases.groupby("scen_id").size()
    for sid in sorted(C.SCEN, key=C.scen_sort_key):
        nm, g, purpose = C.SCEN[sid]
        srows.append([sid, nm, g, "no" if g == "no-fault" else "yes", int(cnt.get(sid, 0)), purpose])
    D.table(doc, ["Id", "Mechanism", "Group", "Scored", "Cases", "Purpose"], srows,
            widths_cm=[1.0, 3.4, 2.2, 1.1, 1.1, 8.6], size=7)
    doc.add_heading("2.3 Fidelity, timing and background", level=2)
    tw = (man or {}).get("translator_window") or {}
    D.bullet(doc, " both fidelities share the RF, alarm, reachability and truth model (common random numbers, "
                  "byte-identical radio PM and events); low fidelity routes fluid traffic, high fidelity carries "
                  f"ns-3 packets (TCP and UDP) at rateScale {(man or {}).get('rate_scale', '-')} (Ethernet counters from byte counters).",
             bold_prefix="Fidelity:")
    D.bullet(doc, f" {man.get('sim_hours', '-')} h per case from 2030-01-06 00:00 UTC, fault window "
                  f"{(man.get('fault_window_s') or ['-', '-'])[0]}-{(man.get('fault_window_s') or ['-', '-'])[1]} s; translator "
                  f"analysis window {tw.get('hours', '-')} h from {tw.get('start_utc', '-')} with a "
                  f"{tw.get('baseline_hours', '-')} h baseline.", bold_prefix="Timing:")
    D.bullet(doc, " background=1 in every case: calibrated fades, chronic hops, PM gaps, nuisance and scheduled alarms. "
                  f"Background episodes per case in truth.json: median {num(cases['n_bg_episodes'].median())}, max "
                  f"{num(cases['n_bg_episodes'].max())}. Translator alarms (symptoms) in the window: median "
                  f"{num(cases['win_symptoms'].median())}, max {num(cases['win_symptoms'].max())}.", bold_prefix="Background:")
    doc.add_heading("2.4 Calibration", level=2)
    crow = []
    for r_ in (man.get("calibration_rules") or []):
        crow.append([r_.get("set"), r_.get("name_regex"), "calib_" + str(r_.get("population")), r_.get("reason")])
    if crow:
        D.table(doc, ["Set", "Topology match", "Calibration", "Reason"], crow, widths_cm=[2.5, 2.5, 2.6, 9.5], size=8)
    rk = man.get("calibration_rekey") or {}
    for pop, v in rk.items():
        D.para(doc, f"Alarm-key re-mapping for calib_{pop}: {len(v.get('mapping') or {})} real ALARM_IDs mapped to "
                    f"alarm-catalog keys, {len(v.get('dropped') or [])} dropped (no catalog entry). Reason: {v.get('why')}.",
               size=8.5)
    D.para(doc, "Each calibration file holds the anonymised statistics of one network; networks are never pooled. "
                "Synthetic topologies use Network A, the largest multi-hop network.", size=8.5)
    doc.add_heading("2.5 Output format", level=2)
    fc = format_changes_counts()
    D.para(doc, "The writer turns each canonical simulator bundle into Ceragon Insight nm-db exports (cm_link, weekly "
                "cm_linkstatus and cm_alarm JSONL, one NE per radio-link end) and the translator turns those files - the "
                "same code path as for real Insight data - into algorithm_input.json. Deviations from the real format are "
                "listed in the header of writer/insight_writer.py"
                + (": " + ", ".join(f"{v} entries for the {k}" for k, v in fc.items()) if fc else "") + ".")

    # ---------------------------------------------------------------- 3 methods
    doc.add_heading("3. Methods", level=1)
    doc.add_heading("3.1 Pipeline", level=2)
    for t in ["simulator mw-unified (ns-3.45, --fidelity low|high, --background 1) writes the canonical bundle and truth.json;",
              "writer/insight_writer.py writes the Insight files and ne_map.csv (node to NE IPs);",
              "translate/insight_to_algorithm_input.py builds algorithm_input.json from the Insight files only (sites = "
              "NE-name prefix, cores = the simulator's tree roots, root_causes = []);",
              "Magneton (magneton_runner adapter, 'repaired', conflict_gate=threshold, tau=0.5) and Magneton-insight (the same "
              "plus the translator's symptom_model_extra.json for five informational alarm types) run per case;",
              "runner/score.py scores each case against truth.json (the algorithms never see the label)."]:
        D.bullet(doc, " " + t)
    doc.add_heading("3.2 Evaluation protocols", level=2)
    D.para(doc, "Each case is evaluated under two protocols from one simulation (runner/run_case.py): "
                "'window' gives the algorithms every alarm of the 6-hour analysis window (12:00-18:00) and the KPIs; "
                "'onset' gives them only the alarms raised in the 15 minutes after the injected fault start "
                "(14:00-14:15; BASE and N-6 use the same slot), with the topology and KPIs of the full window. 'onset' "
                "uses the known fault time, so it is an UPPER-BOUND "
                "protocol: a deployed system would have to find the onset itself. Tables show both protocols side by side "
                "('win' / 'onset').", size=9)
    doc.add_heading("3.3 Scoring definition", level=2)
    for t in ["Label: the truth.json faults whose id is not BG; true root nodes = root_ne_ids plus both endpoints of every "
              "root_link_ids entry; mapped to translator sites through ne_map.csv and COMPS[].ne_ips.",
              "Rank: the best 1-based rank of any true root site in the algorithm's ranking.",
              "Misses: a non-answer (degenerate, crashed, timeout, missing) or an unranked root counts as rank universe + 1, "
              "with universe = max(universe_size, len(ranking), 1).",
              "Top-k = rank <= k; MRR = mean of 1/rank (0 for a miss); median rank includes misses.",
              "BASE and N-6 have no root and are not scored; a root node without a radio NE in cm_link cannot be named "
              "by any algorithm (label_unmapped)."]:
        D.bullet(doc, " " + t)
    nun = int(cases.loc[cases["score_state"] == "scored", "label_unmapped"].gt(0).sum())
    D.para(doc, f"Scored cases with at least one unmappable root node: {nun}. "
                f"Rank check: {meta.get('checks', {}).get('rank_checked', 0)} ranks recomputed by the report from the "
                f"result files, {meta.get('checks', {}).get('rank_mismatch_vs_score_json', 0)} differ from score.json.",
           size=8.5)

    # ---------------------------------------------------------------- 4 results
    doc.add_heading("4. Results", level=1)
    doc.add_heading("4.1 By topology set and fidelity", level=2)
    sc["set_fid"] = sc["set"] + "/" + sc["fidelity"]
    t = by(sc, "set_fid")
    metric_table(doc, t, "Set / fidelity")
    p = F.grouped_by({k: {a: v[a].get("top10") for a in SER} for k, v in t.items()}, fig_dir / "by_setfid.png",
                     "top10", "Top-10 by set and fidelity", "top-10 share", (0, 1.05))
    fig(doc, p, 14)
    if "high" in set(sc["fidelity"]):
        both = sc.groupby(["set", "topo"])["fidelity"].nunique()
        pairs = both[both > 1].index.tolist()
        if pairs:
            sub = sc[sc.set_index(["set", "topo"]).index.isin(pairs)]
            keep = sub.groupby(["set", "topo", "scen_id", "series"])["fidelity"].transform("nunique") > 1
            sub = sub[keep]
            t2 = {f: {a: summarize(sub[(sub["fidelity"] == f) & (sub["series"] == a)]) for a in SER}
                  for f in ("low", "high")}
            D.para(doc, f"Paired low vs high fidelity (same topology and scenario, {len(sub) // (2 * len(SER))} pairs):", bold=True)
            metric_table(doc, t2, "Fidelity")
    doc.add_heading("4.2 By topology size", level=2)
    t = by(sc, "size_bucket", [b[2] for b in C.SIZE_BUCKETS])
    metric_table(doc, t, "Sites")
    p = F.grouped_by({k: {a: v[a].get("top10") for a in SER} for k, v in t.items()}, fig_dir / "by_size.png",
                     "top10", "Top-10 by topology size (sites)", "top-10 share", (0, 1.05))
    fig(doc, p, 14)
    doc.add_heading("4.3 By category group", level=2)
    t = by(sc, "group", list(C.GROUPS))
    metric_table(doc, t, "Group")
    for mk, lab in (("top1", "Top-1"), ("top10", "Top-10")):
        p = F.grouped_by({k: {a: v[a].get(mk) for a in SER} for k, v in t.items()}, fig_dir / f"by_group_{mk}.png",
                         mk, f"{lab} by category group", f"{lab.lower()} share", (0, 1.05))
        fig(doc, p, 13)
    doc.add_heading("4.4 By scenario", level=2)
    t = by(sc, "scen_id", sorted(sc["scen_id"].unique(), key=C.scen_sort_key))
    t = {f"{k} {C.SCEN.get(k, (k,))[0]}": v for k, v in t.items()}
    metric_table(doc, t, "Scenario", size=7)
    p = F.grouped_by({k.split()[0]: {a: v[a].get("top10") for a in SER} for k, v in t.items()},
                     fig_dir / "by_scenario.png", "top10", "Top-10 by scenario", "top-10 share", (0, 1.05))
    fig(doc, p, 16)
    doc.add_heading("4.5 Rank distribution and answer status", level=2)
    p = F.rank_cdf({a: sc[sc["series"] == a]["rank"].tolist() for a in SER}, fig_dir / "rank_cdf.png")
    fig(doc, p, 13.5, "Cumulative share of scored cases with rank <= x. Misses (universe + 1) are included, so each "
                      "curve reaches 100 % only at the largest universe.")
    st = sc.groupby(["series", "status"]).size().unstack(fill_value=0)
    D.table(doc, ["Algorithm"] + list(st.columns), [[C.label_of(a)] + [int(st.loc[a, c]) for c in st.columns]
                                                    for a in SER if a in st.index], size=8.5)
    for a in [k for k in SER if C.ser_split(k)[0] in ("magneton", "magneton_insight")]:
        dg = sc[(sc["series"] == a) & (sc["status"] != "ok")]
        if len(dg):
            kinds = dg["notes"].fillna("").map(note_kind).value_counts()
            D.para(doc, f"{C.label_of(a)} non-answers by reason (from the adapter notes): "
                        + "; ".join(f"{k}: {v}" for k, v in kinds.items()) + ".", size=8.5)
    # answer rate vs symptom load
    mg = sc[sc["series"] == M_W].copy()
    if len(mg) and mg["win_symptoms"].notna().any():
        ok_s = mg.loc[mg["status"] == "ok", "win_symptoms"]
        no_s = mg.loc[mg["status"] != "ok", "win_symptoms"]
        D.para(doc, f"Alarm load and Magneton answers: median translator symptoms {num(ok_s.median())} in cases where "
                    f"Magneton answered (n={len(ok_s)}) vs {num(no_s.median())} where it did not (n={len(no_s)}).", size=8.5)
        bysz = mg.groupby("size_bucket").agg(ans=("answered", "mean"), sym=("win_symptoms", "median"), n=("answered", "size"))
        D.table(doc, ["Sites", "Scored cases", "Magneton answered", "Median symptoms in window"],
                [[b[2], int(bysz.loc[b[2], "n"]), pct(bysz.loc[b[2], "ans"]), num(bysz.loc[b[2], "sym"])]
                 for b in C.SIZE_BUCKETS if b[2] in bysz.index], size=8.5)
    # unscored cases: what is flagged without a fault
    un = res[(res["scen_id"].isin(["BASE", "N-6"])) & (res["status"] == "ok")]
    if len(un):
        D.para(doc, f"Unscored cases (BASE, N-6): the algorithms still return rankings in "
                    + ", ".join(f"{C.short_of(a)} {int((un['series'] == a).sum())}" for a in SER)
                    + f" of {int(res['scen_id'].isin(['BASE', 'N-6']).sum() // len(SER))} cases; "
                    "there is no 'no fault' output, so these rankings are false alarms by construction.", size=8.5)

    # ---------------------------------------------------------------- 5 per category
    doc.add_heading("5. Per-category analysis", level=1)
    for g in C.GROUPS:
        if g == "no-fault":
            continue
        sub = sc[sc["group"] == g]
        if not len(sub):
            continue
        doc.add_heading(f"5.{C.GROUPS.index(g) + 1} {g}", level=2)
        ids = sorted(sub["scen_id"].unique(), key=C.scen_sort_key)
        D.para(doc, "Scenarios: " + ", ".join(f"{i} ({C.SCEN[i][0]})" for i in ids) + ".", size=8.5)
        tg = by(sub, "scen_id", ids)
        metric_table(doc, {f"{k} {C.SCEN[k][0]}": v for k, v in tg.items()}, "Scenario", size=7)
        s_m = summarize(sub[sub["series"] == M_W])
        bestk = max(tg, key=lambda k: tg[k][M_W].get("top10", -1))
        worstk = min(tg, key=lambda k: tg[k][M_W].get("top10", 2))
        D.para(doc, f"Magneton: top-10 {pct(s_m.get('top10'))}, median rank {num(s_m.get('median'))} over {s_m.get('n')} "
                    f"cases; best scenario {bestk} ({pct(tg[bestk][M_W].get('top10'))}), weakest {worstk} "
                    f"({pct(tg[worstk][M_W].get('top10'))}); answered {pct(s_m.get('answered'))}.", size=9)
        if g == C.SILENT:
            D.para(doc, "These faults raise no alarm, as real equipment raises none for them (P-3, P-4, P-5, P-9, P-10, P-11, "
                        "N-2, and P-15 in the cases where the interference did not raise a degrade alarm). The only "
                        "evidence is in PM: Ethernet utilisation/throughput or G.826 counters, which the alarm-driven "
                        "Magneton cannot use. Under the onset "
                        "protocol the alarm list is empty, so both arms return no evidence-based ranking.",
                   size=8.5, italic=True)
        if g == "network-wide":
            D.para(doc, "A single root with many dependents: rank uses the best-ranked true root site, so a cascade whose "
                        "root shares the symptom-rich subtree can still be named early; N-4 has several root sites "
                        "(all group members), which makes a hit easier.", size=8.5, italic=True)

    # ---------------------------------------------------------------- 6 runtime
    doc.add_heading("6. Runtime", level=1)
    done = cases[cases["state"] == "done"].copy()
    done["set_fid"] = done["set"] + "/" + done["fidelity"]
    stg = [("t_sim_s", "sim"), ("t_writer_s", "writer"), ("t_translator_s", "translator"),
           ("t_magneton_s", "magneton"), ("t_magneton_insight_s", "mag-insight"),
           ("wall_s", "case wall")]
    rows = []
    for k, g in done.groupby("set_fid"):
        r_ = [k, len(g), f"{g['n_sites'].min()}-{g['n_sites'].max()}"]
        for c, _ in stg:
            v = g[c].dropna()
            r_.append(f"{v.median():.1f} / {v.quantile(.9):.1f}" if len(v) else "-")
        rows.append(r_)
    D.table(doc, ["Set / fid", "Cases", "Sites"] + [f"{l} med/p90 s" for _, l in stg], rows, size=6.5)
    tot = done[[c for c, _ in stg[:-1]]].sum().sum()
    D.para(doc, f"Summed stage time of the finished cases: {tot / 3600:.1f} CPU-hours (inside the loaded batch).", size=8.5)
    pts = {f: list(zip(g["n_sites"], g["t_sim_s"])) for f, g in done.groupby("fidelity")}
    p = F.scatter_size(pts, fig_dir / "sim_vs_sites.png", "Simulator wall seconds per 24-h case", "seconds (log)")
    fig(doc, p, 13)
    arm_rt = {C.short_of(a): res[(res["series"] == a)]["runtime_s"].dropna().clip(lower=1e-3).tolist() for a in SER}
    p = F.runtime_box(arm_rt, fig_dir / "algo_runtime.png", "Algorithm inference seconds per case")
    fig(doc, p, 12)

    # ---------------------------------------------------------------- 7 interpretation
    doc.add_heading("7. What this means for Magneton", level=1)
    if m.get("n"):
        D.bullet(doc, f" Magneton answers in {pct(m['answered'])} of scored cases. When it does not answer, the cause is "
                      "in the adapter notes (section 4.5), for example no minimal hitting set within the largest allowed "
                      "cardinality, or every diagnosis has zero likelihood. "
                      f"Top-10 over all scored cases: {pct(m['top10'])}. Section 4.5 "
                      "relates the answer rate to the alarm load in the window.", bold_prefix="Magneton.")
    if mi.get("n") and m.get("n"):
        D.bullet(doc, f" Modelling the five informational alarm types changes top-10 from {pct(m['top10'])} to "
                      f"{pct(mi['top10'])} and the answer rate from {pct(m['answered'])} to {pct(mi['answered'])}.", bold_prefix="Magneton-insight.")
    D.bullet(doc, " Numbers are per scenario family and topology mix of this batch; size and set strongly change "
                  "both alarm load and universe, so compare like with like (sections 4.1-4.2).", bold_prefix="Scope.")

    # ---------------------------------------------------------------- 8 limitations
    doc.add_heading("8. Limitations", level=1)
    lims = [
        ("Calibration mapping choices. ", "the generator sets have no calibration of their own; the alarm "
         "rates and scheduled operations of the chosen calibration (normally calib_net_a) are therefore imposed on networks "
         "of another size."),
        ("Alarm-key re-mapping. ", "calibration alarm keys (ALARM_ID strings) are re-keyed to alarm-catalog keys by the "
         "runner (calib_keys.py); IDs without a catalog entry are dropped (section 2.4)."),
        ("Cases without an answer. ", "with background=1 the larger topologies produce many alarms in the window; a case in "
         "which the search returns no diagnosis counts as a miss in the scoring."),
        ("Format gaps. ", "no __sdn feeds; wired and leased links are absent from cm_link (roots on "
         "leased-only sites are unmappable); one frequency per link; RSL_T2, OTC/OTT and the MRMC/THROUGHPUT calculation "
         "keys are omitted; no NMS clock skew beyond outages; synthetic service paths (Insight has no service inventory)."),
        ("Label granularity. ", "the label is the root site(s); a link fault counts as found when either endpoint is "
         "ranked, so link faults are easier to hit than single-site faults at the same cut-off."),
        ("Background coincidences. ", "background episodes (fades, chronic hops) can fall on or near the fault target; "
         "they are listed in truth.json but are not part of the label."),
        ("Unscored storm and baseline. ", "BASE and N-6 measure false alarms only qualitatively; neither algorithm has a "
         "'no fault' output."),
        ("Single target per scenario and topology. ", "each scenario is one seeded target per topology; per-scenario "
         "numbers on a few topologies have wide uncertainty."),
    ]
    for b, t in lims:
        D.bullet(doc, t, bold_prefix=b)
    if partial:
        D.bullet(doc, f"only {n_done} of {n_cases} cases had finished at collection time.", bold_prefix="Partial batch: ")

    # ---------------------------------------------------------------- appendix
    doc.add_heading("Appendix A. Per-topology results", level=1)
    sc["topo_key"] = sc["set"] + "/" + sc["topo"] + "/" + sc["fidelity"]
    t = by(sc, "topo_key")
    metric_table(doc, t, "Topology / fidelity", size=6.5)
    doc.add_heading("Appendix B. Files", level=1)
    D.para(doc, "results.csv / results.parquet (one row per case and algorithm), cases_table.csv, collect_meta.json, "
                "dashboard.html, case_docs/*.docx with 00_INDEX.docx and index.csv. Built by unified_sim/report/; "
                "see unified_sim/report/make_all.py.", size=8.5)
    doc.save(str(out))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--src", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--figures", default=None)
    ap.add_argument("--update-toc", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    fig_dir = Path(a.figures) if a.figures else out.parent / "figures" / "summary"
    build(Path(a.data), Path(a.src) if a.src else None, out, fig_dir)
    if a.update_toc:
        D.update_fields_with_word([out])
    print(f"[summary] {out} ({out.stat().st_size / 1e6:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
