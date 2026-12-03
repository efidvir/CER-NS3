#!/usr/bin/env python3
"""Figures for the reports (matplotlib, Agg).

* ``case_map(row, out_png)``: the topology on a local km grid (km east/north of the core site,
  so no absolute coordinates are shown) with the fault marked: true root sites (red stars),
  root links (thick red), affected NEs (orange rings), and the top-1 site of each algorithm.
  Topologies over 60 sites get a second, zoomed panel around the fault footprint.
* summary charts: ``bar_metrics``, ``median_rank_bars``, ``rank_cdf``, ``runtime_box``,
  ``stage_bars``, ``heatmap``.

    python unified_sim/report/figures.py --data <report>/data --out <report>/figures [--jobs 8]
        # renders every case map (used by make_case_docs.py; cached: existing PNGs are kept)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from functools import lru_cache
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

plt.rcParams.update({"font.size": 8, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.edgecolor": "#888888", "axes.labelcolor": "#333333",
                     "xtick.color": "#555555", "ytick.color": "#555555",
                     "axes.titlesize": 9, "legend.frameon": False})
GRID = "#e6e6e3"
ROOT = "#e34948"     # red: reserved for the truth in maps
AFFECT = "#eda100"   # yellow/amber ring: affected NEs


# --------------------------------------------------------------------------- topology
def topo_path(set_: str, topo: str) -> Path:
    return C.UNIFIED / "topology" / "sets" / set_ / f"{topo}.json"


@lru_cache(maxsize=8)
def topo_xy(set_: str, topo: str):
    """{id: (x_km, y_km)}, [(a, b, type)], core ids."""
    p = topo_path(set_, topo)
    t = json.loads(p.read_text(encoding="utf-8"))
    devs = t["devices"]
    pos = {int(d["id"]): (d.get("lat"), d.get("lon")) for d in devs if d.get("lat") is not None}
    cores = [int(c) for c in (t.get("meta") or {}).get("core_ids") or [] if int(c) in pos]
    if cores:
        lat0, lon0 = pos[cores[0]]
    else:
        lat0 = sum(v[0] for v in pos.values()) / len(pos)
        lon0 = sum(v[1] for v in pos.values()) / len(pos)
    cl = math.cos(math.radians(lat0))
    xy = {k: ((v[1] - lon0) * 111.32 * cl, (v[0] - lat0) * 110.57) for k, v in pos.items()}
    seen, links = set(), []
    for lk in t.get("links") or []:
        a, b = lk.get("from", lk.get("a")), lk.get("to", lk.get("b"))
        if a is None or b is None:
            continue
        key = (min(int(a), int(b)), max(int(a), int(b)))
        if key not in seen:
            seen.add(key)
            links.append((key[0], key[1], lk.get("type") or "radio"))
    for d in devs:
        for o in d.get("linked_ids") or []:
            key = (min(int(d["id"]), int(o)), max(int(d["id"]), int(o)))
            if key not in seen:
                seen.add(key)
                links.append((key[0], key[1], "radio"))
    return xy, links, cores


def _draw_base(ax, xy, links, cores, node_size):
    segs = [(xy[a], xy[b]) for a, b, ty in links if a in xy and b in xy and ty == "radio"]
    segl = [(xy[a], xy[b]) for a, b, ty in links if a in xy and b in xy and ty != "radio"]
    ax.add_collection(LineCollection(segs, colors="#b9b8b2", linewidths=0.6, zorder=1))
    if segl:
        ax.add_collection(LineCollection(segl, colors="#9a9892", linewidths=0.8, linestyles="--", zorder=1))
    xs = [v[0] for v in xy.values()]
    ys = [v[1] for v in xy.values()]
    ax.scatter(xs, ys, s=node_size, c="#7d7c77", edgecolors="none", zorder=2)
    if cores:
        ax.scatter([xy[c][0] for c in cores], [xy[c][1] for c in cores], s=70, marker="s",
                   facecolors="none", edgecolors="#333333", linewidths=0.9, zorder=3)
    ax.set_aspect("equal", adjustable="datalim")
    ax.grid(color=GRID, lw=0.5)
    ax.set_axisbelow(True)


def _overlay(ax, xy, roots, root_links, affected, tops, big):
    aff = [n for n in affected if n in xy and n not in roots]
    if aff:
        ax.scatter([xy[n][0] for n in aff], [xy[n][1] for n in aff], s=40 if big else 60,
                   facecolors="none", edgecolors=AFFECT, linewidths=1.2, zorder=4)
    segs = []
    for lid in root_links:
        a, _, b = str(lid).partition("-")
        try:
            a, b = int(a), int(b)
        except ValueError:
            continue
        if a in xy and b in xy:
            segs.append((xy[a], xy[b]))
    if segs:
        ax.add_collection(LineCollection(segs, colors=ROOT, linewidths=3.0, zorder=5))
    rr = [n for n in roots if n in xy]
    if rr:
        ax.scatter([xy[n][0] for n in rr], [xy[n][1] for n in rr], s=170, marker="*", c=ROOT,
                   edgecolors="white", linewidths=0.8, zorder=6)
    marks = {"magneton": "^", "magneton_insight": "D"}
    offs = {"magneton": (0, 0), "magneton_insight": (0, 0)}
    for arm, nid in tops.items():
        if nid is not None and nid in xy:
            x, y = xy[nid]
            dx, dy = offs[arm]
            ax.scatter([x + dx], [y + dy], s=95, marker=marks[arm], facecolors="none",
                       edgecolors=C.ARM_COLOR[arm], linewidths=1.8, zorder=7)


def case_map(row: dict, top1_nodes: dict, out_png: Path, dpi: int = 96) -> Path:
    """row: a cases_table row (dict). top1_nodes: {arm: node_id or None}."""
    xy, links, cores = topo_xy(row["set"], row["topo"])
    roots = json.loads(row["root_nodes"]) if isinstance(row["root_nodes"], str) else row["root_nodes"]
    root_links = json.loads(row["root_links"]) if isinstance(row["root_links"], str) else row["root_links"]
    affected = json.loads(row.get("affected_nodes") or "[]") if isinstance(row.get("affected_nodes"), str) \
        else (row.get("affected_nodes") or [])
    n = len(xy)
    big = n > 60
    node_size = 9 if n < 100 else (4 if n < 600 else 2)
    if big:
        fig, axs = plt.subplots(1, 2, figsize=(9.0, 4.3), dpi=dpi)
    else:
        fig, axs = plt.subplots(1, 1, figsize=(6.0, 4.3), dpi=dpi)
        axs = [axs]
    for ax in axs:
        _draw_base(ax, xy, links, cores, node_size)
        _overlay(ax, xy, roots, root_links, affected, top1_nodes, big)
        ax.set_xlabel("km east of core site")
    axs[0].set_ylabel("km north of core site")
    axs[0].set_title("whole network")
    if big:
        foot = [n for n in roots if n in xy]
        for lid in root_links:
            for p in str(lid).split("-"):
                if p.isdigit() and int(p) in xy:
                    foot.append(int(p))
        if foot:
            xs = [xy[k][0] for k in foot]
            ys = [xy[k][1] for k in foot]
            allx = [v[0] for v in xy.values()]
            ally = [v[1] for v in xy.values()]
            full = max(max(allx) - min(allx), max(ally) - min(ally))
            # window: the root footprint plus a margin of ~12 % of the network span (>= 6 km)
            half = max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + max(6.0, 0.12 * full)
            cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
            axs[1].set_xlim(cx - half, cx + half)
            axs[1].set_ylim(cy - half, cy + half)
            axs[1].set_aspect("equal", adjustable="box")
            axs[1].set_title("zoom on the fault footprint")
            # anonymised names of the roots in the zoom
            names = json.loads(row.get("root_names") or "[]") if isinstance(row.get("root_names"), str) else []
            for k, nm in zip(roots, names):
                if k in xy:
                    axs[1].annotate(nm, xy[k], xytext=(5, 5), textcoords="offset points",
                                    fontsize=7, color="#333333")
        else:
            axs[1].set_title("no fault footprint (no-root case)")
    h = [Line2D([], [], marker="*", ls="", color=ROOT, ms=10, label="true root site"),
         Line2D([], [], color=ROOT, lw=3, label="root link"),
         Line2D([], [], marker="o", ls="", mfc="none", mec=AFFECT, ms=7, label="affected NE"),
         Line2D([], [], marker="^", ls="", mfc="none", mec=C.ARM_COLOR["magneton"], mew=1.8, ms=8,
                label="Magneton top-1"),
         Line2D([], [], marker="D", ls="", mfc="none", mec=C.ARM_COLOR["magneton_insight"], mew=1.8, ms=7,
                label="Mag-insight top-1"),
         Line2D([], [], marker="s", ls="", mfc="none", mec="#333333", ms=7, label="core site")]
    fig.legend(handles=h, loc="lower center", ncol=6 if big else 3, fontsize=7, bbox_to_anchor=(0.5, -0.01))
    fig.tight_layout(rect=(0, 0.07 if big else 0.12, 1, 1))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=dpi)
    plt.close(fig)
    return out_png


# --------------------------------------------------------------------------- summary charts
def _save(fig, out: Path, dpi=150):
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(out, dpi=dpi)
    plt.close(fig)
    return out


def bar_metrics(table: dict, out: Path, title: str = "", metric_keys=("top1", "top3", "top10")):
    """table: {arm or series: {metric: value}} -> grouped bars (one group per metric, one bar per key)."""
    fig, ax = plt.subplots(figsize=(6.2, 3.0))
    arms = C.order_keys(table)
    w = 0.8 / max(1, len(arms))
    for i, arm in enumerate(arms):
        xs = [j + (i - (len(arms) - 1) / 2) * w for j in range(len(metric_keys))]
        vals = [table[arm].get(m) or 0 for m in metric_keys]
        ax.bar(xs, vals, width=w - 0.03, color=C.color_of(arm), label=C.short_of(arm))
        for x, v in zip(xs, vals):
            ax.text(x, v + 0.01, f"{v:.2f}", ha="center", va="bottom", fontsize=6.5, color="#333333")
    ax.set_xticks(range(len(metric_keys)))
    ax.set_xticklabels([m.replace("top", "top-") for m in metric_keys])
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("share of scored cases")
    ax.grid(axis="y", color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    ax.legend(ncol=3, loc="upper left")
    if title:
        ax.set_title(title)
    return _save(fig, out)


def grouped_by(df_rows: dict, out: Path, metric: str, title: str, ylabel: str, ylim=None):
    """df_rows: {category: {arm or series: value}} -> grouped bars per category."""
    cats = list(df_rows.keys())
    arms = C.order_keys({k for v in df_rows.values() for k in v}) or list(C.ARMS)
    fig, ax = plt.subplots(figsize=(max(6.2, 0.22 * len(arms) * len(cats) + 2), 3.1))
    w = 0.8 / len(arms)
    for i, arm in enumerate(arms):
        xs = [j + (i - (len(arms) - 1) / 2) * w for j in range(len(cats))]
        vals = [df_rows[c].get(arm) for c in cats]
        ax.bar(xs, [v if v is not None else 0 for v in vals], width=max(0.01, w - 0.02), color=C.color_of(arm),
               label=C.short_of(arm))
    ax.set_xticks(range(len(cats)))
    ax.set_xticklabels(cats, rotation=30 if len(cats) > 6 else 0, ha="right" if len(cats) > 6 else "center")
    if ylim:
        ax.set_ylim(*ylim)
    ax.set_ylabel(ylabel)
    ax.grid(axis="y", color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    ax.legend(ncol=3, loc="upper right", fontsize=6.5)
    ax.set_title(title)
    return _save(fig, out)


def rank_cdf(ranks: dict, out: Path, title="Rank of the true root (CDF)"):
    """ranks: {arm: [rank,...]} -> step CDF on a log x axis (misses = universe+1 included)."""
    fig, ax = plt.subplots(figsize=(6.2, 3.0))
    for arm in C.order_keys(ranks):
        r = sorted(ranks.get(arm) or [])
        if not r:
            continue
        ys = [(i + 1) / len(r) for i in range(len(r))]
        ax.step(r, ys, where="post", color=C.color_of(arm), lw=2, label=C.short_of(arm),
                ls="--" if C.ser_split(arm)[1] == "onset" else "-")
    for k in C.KS:
        ax.axvline(k, color="#bbbbbb", lw=0.6, ls=":")
    ax.set_xscale("log")
    ax.set_ylim(0, 1.02)
    ax.set_xlabel("rank (log scale; a miss counts as universe + 1)")
    ax.set_ylabel("share of scored cases")
    ax.grid(color=GRID, lw=0.5)
    ax.legend(loc="lower right")
    ax.set_title(title)
    return _save(fig, out)


def runtime_box(data: dict, out: Path, title: str, ylabel="seconds (log)"):
    """data: {label: [values]} -> box plot on a log y axis."""
    labs = [k for k, v in data.items() if v]
    fig, ax = plt.subplots(figsize=(max(6.2, 0.8 * len(labs) + 1.5), 3.1))
    ax.boxplot([data[k] for k in labs], showfliers=True, widths=0.5,
               medianprops=dict(color="#2a78d6", lw=2), flierprops=dict(markersize=3))
    ax.set_xticks(range(1, len(labs) + 1))
    ax.set_xticklabels(labs, rotation=25, ha="right")
    ax.set_yscale("log")
    ax.set_ylabel(ylabel)
    ax.grid(axis="y", color=GRID, lw=0.5)
    ax.set_title(title)
    return _save(fig, out)


def scatter_size(points: dict, out: Path, title: str, ylabel: str, logy=True):
    """points: {label: [(n_sites, value), ...]} (max 3 series)."""
    fig, ax = plt.subplots(figsize=(6.2, 3.0))
    cols = ["#2a78d6", "#eb6834", "#1baf7a"]
    for i, (lab, pts) in enumerate(points.items()):
        if pts:
            ax.scatter([p[0] for p in pts], [p[1] for p in pts], s=14, color=cols[i % 3], label=lab, alpha=0.8)
    ax.set_xlabel("sites")
    ax.set_ylabel(ylabel)
    if logy:
        ax.set_yscale("log")
    ax.grid(color=GRID, lw=0.5)
    ax.legend()
    ax.set_title(title)
    return _save(fig, out)


# --------------------------------------------------------------------------- batch maps
def _render_one(args):
    row, tops, out = args
    if Path(out).is_file():
        return out
    try:
        case_map(row, tops, Path(out))
    except Exception as e:  # never stop a batch on one figure
        return f"ERROR {row['case_id']}: {e}"
    return out


def map_path(fig_dir: Path, case_id: str) -> Path:
    return fig_dir / "maps" / (case_id.replace("/", "__") + ".png")


def map_jobs(data_dir: Path, fig_dir: Path):
    import pandas as pd
    cases = pd.read_csv(data_dir / "cases_table.csv", dtype=str, keep_default_na=False)
    res = pd.read_csv(data_dir / "results.csv", dtype=str, keep_default_na=False)
    tops = {}
    if "protocol" in res.columns:          # maps show the window protocol's top-1
        res = res[res["protocol"].isin(["", "window"])]
    for _, r in res.iterrows():
        lst = json.loads(r["top10_list"] or "[]")
        tops.setdefault(r["case_id"], {})[r["arm"]] = (int(lst[0][2]) if lst and lst[0][2] not in (None, "") else None)
    jobs = []
    for _, c in cases.iterrows():
        if c["state"] != "done":
            continue
        row = c.to_dict()
        jobs.append((row, tops.get(row["case_id"], {}), str(map_path(fig_dir, row["case_id"]))))
    return jobs


def render_maps(data_dir: Path, fig_dir: Path, jobs_n: int = 8) -> list:
    jobs = map_jobs(data_dir, fig_dir)
    todo = [j for j in jobs if not Path(j[2]).is_file()]
    print(f"[figures] {len(jobs)} case maps, {len(todo)} to render, {jobs_n} processes")
    errs = []
    if jobs_n > 1 and len(todo) > 4:
        from concurrent.futures import ProcessPoolExecutor
        # group by topology so each worker's lru_cache is reused
        todo.sort(key=lambda j: (j[0]["set"], j[0]["topo"]))
        with ProcessPoolExecutor(max_workers=jobs_n) as ex:
            for r in ex.map(_render_one, todo, chunksize=8):
                if str(r).startswith("ERROR"):
                    errs.append(r)
    else:
        for j in todo:
            r = _render_one(j)
            if str(r).startswith("ERROR"):
                errs.append(r)
    for e in errs[:20]:
        print("[figures]", e)
    return errs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    a = ap.parse_args()
    errs = render_maps(Path(a.data), Path(a.out), a.jobs)
    return 1 if errs else 0


if __name__ == "__main__":
    raise SystemExit(main())
