#!/usr/bin/env python3
"""Build the offline map background: app/static/geo/*.json, its licence files and SOURCES.md.

The dashboard works without internet, so the map needs its own coast lines, borders, rivers, lakes and place names.
They come from two PyPI packages that are read as zip archives; none of their code runs, nothing of them is installed:

    basemap-data   coast, lakes, borders, rivers of GSHHG 2.3.6, intermediate resolution (about 1 km)    LGPL-3.0-or-later
    geonamescache  places with at least 500 inhabitants, from GeoNames                                   CC BY 4.0

Run it in a throw-away container, in the folder of this repository (the simulator image has numpy; about 2 minutes):

    docker run --rm -v "${PWD}:/repo" -e HOME=/tmp cer-ns3:v8 python -I /repo/tools/make_geo.py

It downloads the two package files into a temporary folder; --wheels names a folder that has them already.

Output
    world.json                  land and lakes wider than 5 degrees, all borders, large places, list of the other files
    c_<lon>_<lat>_<size>.json   the rest of one cell: islands, lakes, rivers, places.  A cell is 40 degrees wide and is
                                divided until its file is small enough, so a view loads little
A line is a string: differences of round(degrees * 500), lon and lat in turn, each as 1, 2 or 4 characters (``encode``).
map.js decodes it (``decodeLine``).  A place has a first zoom level, chosen so that names stay apart on the screen.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np

Q = 500          # 1/500 degree = 222 m; the lines themselves are accurate to about 1 km
WIDE = 5.0       # degrees; wider shapes go to world.json so that a cell never reaches far beyond its border
CELL = 40        # degrees; a cell with more than SPLIT characters is divided into four
SPLIT = 170_000
PACKAGES = ("basemap-data==2.0.0", "geonamescache==3.0.2")
SHA = {"basemap_data-2.0.0-py3-none-any.whl": "56103a0dfa411c77bec1888b232bb70e7ceb089f83679531fbb4bb6efafa5035",
       "geonamescache-3.0.2-py3-none-any.whl": "b830e8942f2d58c7e68782dcf4dff2ffe8c4104a35ee881ed1ad4023cefcdba4"}
#: printable characters without the backslash; the double quote is below '#', so JSON needs no escapes
ALPHA = [chr(c) for c in range(35, 127) if c != 92]
#: where places get names down to zoom 11 (Europe and the other regions of the shipped topologies), elsewhere to zoom 9
DETAIL = [(-32, 27, 33, 62), (54, -22.5, 59, -19), (126, 24, 131, 28), (114, -9.5, 117, -7.5), (-75, 38, -73, 42),
          (-72.5, -35, -69.5, -32), (119, 12, 123, 19), (74, 8, 78, 13), (-79, 17, -76, 19)]


def encode(points: np.ndarray) -> str:
    """Integer points (n x 2) as text: zigzag differences, 70 one-character values, two characters up to 1889, else four."""
    d = np.diff(np.vstack([[0, 0], points]), axis=0).reshape(-1)
    out, a = [], ALPHA
    for v in (np.abs(d) * 2 - (d > 0)).tolist():
        if v < 70:
            out.append(a[v])
        elif v < 70 + 20 * 91:
            v -= 70
            out.append(a[70 + v // 91] + a[v % 91])
        else:
            out.append(a[90] + a[v // 8281] + a[v // 91 % 91] + a[v % 91])
    return "".join(out)


def decode(s: str) -> np.ndarray:
    """The inverse of ``encode``; used to check the files that were written."""
    val = {c: i for i, c in enumerate(ALPHA)}
    out, i = [], 0
    while i < len(s):
        v = val[s[i]]
        if v == 90:
            v, i = val[s[i + 1]] * 8281 + val[s[i + 2]] * 91 + val[s[i + 3]], i + 4
        elif v >= 70:
            v, i = (v - 70) * 91 + val[s[i + 1]] + 70, i + 2
        else:
            i += 1
        out.append(-(v // 2) if v % 2 == 0 else (v + 1) // 2)
    return np.cumsum(np.array(out).reshape(-1, 2), axis=0)


def read_lines(z: zipfile.ZipFile, name: str):
    """(type, area in km2, points) of every line in a basemap-data file pair."""
    base = "mpl_toolkits/basemap_data/"
    data = z.read(f"{base}{name}_i.dat")
    for row in z.read(f"{base}{name}meta_i.dat").decode().splitlines():
        typ, area, n, _, _, off, *_ = row.split()
        yield int(typ), float(area), np.frombuffer(data, "<f4", 2 * int(n), int(off)).reshape(-1, 2).astype(float)


def quantise(p: np.ndarray, closed: bool) -> np.ndarray:
    """Whole units of 1/Q degree without repeated points; a closed line loses its last point."""
    q = np.rint(p * Q).astype(int)
    q = q[np.r_[True, (np.diff(q, axis=0) != 0).any(1)]]
    return q[:-1] if closed and len(q) > 1 and (q[0] == q[-1]).all() else q


def join(lines: list[np.ndarray]) -> list[np.ndarray]:
    """Join lines where exactly two ends meet: fewer start points, and the map can smooth over the joint."""
    ends = defaultdict(list)
    for i, l in enumerate(lines):
        ends[tuple(l[0])].append(i)
        ends[tuple(l[-1])].append(i)
    used, out = set(), []
    for i, l in enumerate(lines):
        if i in used:
            continue
        used.add(i)
        for _ in range(2):                       # grow at the end, turn around, grow at the other end
            while True:
                nxt = [j for j in ends[tuple(l[-1])] if j not in used]
                if len(ends[tuple(l[-1])]) != 2 or not nxt or np.ptp(l, axis=0).max() > WIDE / 2 * Q:
                    break
                m = lines[nxt[0]]
                used.add(nxt[0])
                l = np.vstack([l, (m if (m[0] == l[-1]).all() else m[::-1])[1:]])
            l = l[::-1]
        out.append(l)
    return out


def places(z: zipfile.ZipFile) -> list[tuple]:
    """(first zoom, size class, lon, lat, name): at zoom z no two places are closer than 100 px, the larger one wins."""
    rows = [p for p in json.loads(z.read("geonamescache/data/cities500.json")).values() if p["population"] > 0]
    capitals = {(c["iso"], c["capital"]) for c in json.loads(z.read("geonamescache/data/countries.json")).values()}
    rows.sort(key=lambda p: -p["population"])
    lon, lat = (np.array([p[k] for p in rows], float) for k in ("longitude", "latitude"))
    s = np.sin(np.radians(lat))
    x, y = (lon + 180) / 360, .5 - np.log((1 + s) / (1 - s)) / (4 * np.pi)
    detail = np.any([(lon > a) & (lon < c) & (lat > b) & (lat < d) for a, b, c, d in DETAIL], axis=0)
    first: dict[int, int] = {}
    for zoom in range(3, 12):
        d = 100 / (256 * 2 ** zoom)
        grid = defaultdict(list)
        # places of the earlier levels stay, the others follow by population
        for i in [*first, *(j for j in range(len(rows)) if j not in first)]:
            if zoom > 9 and not detail[i]:
                continue
            cx, cy = int(x[i] // d), int(y[i] // d)
            if i in first or not any((x[i] - x[j]) ** 2 + (y[i] - y[j]) ** 2 < d * d
                                     for gx in (cx - 1, cx, cx + 1) for gy in (cy - 1, cy, cy + 1) for j in grid[gx, gy]):
                grid[cx, cy].append(i)
                first.setdefault(i, zoom)
    size = np.digitize([p["population"] for p in rows], [5e3, 2e4, 1e5, 5e5])
    return [(zoom, 5 if (rows[i]["countrycode"], rows[i]["name"]) in capitals else int(size[i]), lon[i], lat[i],
             rows[i]["name"]) for i, zoom in first.items()]


def place_block(rows: list[tuple]) -> dict:
    """Column form: names joined with '|', coordinates as one line, zoom (hexadecimal) and size class as digits."""
    rows = sorted(rows, key=lambda r: (r[0], -r[1]))
    return {"n": "|".join(r[4] for r in rows), "c": encode(np.rint(np.array([r[2:4] for r in rows]) * Q).astype(int)),
            "z": "".join(f"{r[0]:x}" for r in rows), "k": "".join(str(r[1]) for r in rows)}


SOURCES = """# Map background: sources and licences

Written by `tools/make_geo.py`; run it again to change these files.

| Content | Source | Licence |
|---|---|---|
| Coast lines, islands, lakes, borders, rivers | GSHHG 2.3.6 (P. Wessel and W. H. F. Smith, with WDBII borders and rivers), intermediate resolution, from the PyPI package `basemap-data` 2.0.0 | LGPL-3.0-or-later: `COPYING.LESSER.txt`, `COPYING.txt` |
| Places and their names | GeoNames (<https://www.geonames.org>), from the PyPI package `geonamescache` 3.0.2 | Creative Commons Attribution 4.0 (<https://creativecommons.org/licenses/by/4.0/>) |
| Online layer, only when the user switches it on | tiles of <https://tile.openstreetmap.org>, not stored here | (c) OpenStreetMap contributors, ODbL 1.0 (<https://www.openstreetmap.org/copyright>) |

**Changes to the GSHHG data:** coordinates rounded to 1/{Q} degree; land below 1.5 km2, lakes below 2 km2 (30 km2 in the far
north and south) and Antarctica left out; river pieces joined at their common ends; stored in the text form that
`tools/make_geo.py` describes. The map draws the lines with rounded corners when it is zoomed in.
**Changes to the GeoNames data:** a selection by population and distance.

**Accuracy:** the lines are general to about 1 km. A site near the coast can appear in the water; sites stand where the
topology file puts them. The project's OpenStreetMap cache holds place points of some regions only, so GeoNames is used
everywhere.

| File group | Files | Size | Content |
|---|---|---|---|
{rows}

Package files read: {shas}.
"""


def build(wheels: Path, out_dir: Path) -> None:
    """Read the two package files and write everything below ``out_dir``."""
    for name, sha in SHA.items():
        if hashlib.sha256((wheels / name).read_bytes()).hexdigest() != sha:
            raise SystemExit(f"{name}: unexpected content. Download it again, or check the new file and update SHA.")
    maps, names = (zipfile.ZipFile(wheels / n) for n in SHA)
    world: dict = defaultdict(list)
    items: list[tuple] = []                      # (kind, box, text or place, characters) of everything that goes to a cell

    def put(kind: str, pts: np.ndarray) -> None:
        box = np.r_[pts.min(0), pts.max(0)] / Q
        if max(box[2] - box[0], box[3] - box[1]) > WIDE or kind in ("border", "state"):
            world[kind].append(encode(pts))
        else:
            items.append((kind, box, text := encode(pts), len(text) + 3))

    # GSHHG levels: 1 land, 2 lake, 3 island in a lake, 5 Antarctica (no network there)
    for typ, area, p in read_lines(maps, "gshhs"):
        kind = {1: "land", 2: "lake", 3: "isle"}.get(typ)
        q = quantise(p, True)
        smallest = 30 if p[:, 1].min() > 68 or p[:, 1].max() < -46 else 2 if kind == "lake" else 1.5      # km2
        if kind and len(q) > 2 and area >= smallest and p[:, 1].max() > -60:
            put(kind, q)
    for name, kind in (("countries", "border"), ("states", "state"), ("rivers", "river")):
        lines = [q for _, _, p in read_lines(maps, name) if len(q := quantise(p, False)) > 1]
        for q in join(lines) if kind == "river" else lines:
            put(kind, q)
    far = []
    for r in places(names):
        if r[0] <= 6:
            far.append(r)
        else:
            items.append(("place", np.array([r[2], r[3], r[2], r[3]]), r, len(r[4].encode()) + 7))

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in [*out_dir.glob("c_*.json"), *out_dir.glob("world.json")]:
        old.unlink()

    def save(name: str, obj: dict) -> int:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        (out_dir / name).write_text(text, encoding="utf-8", newline="\n")
        for kind, lines in obj.items():
            for s in lines if isinstance(lines, list) and kind != "cells" else []:
                assert encode(decode(s)) == s, f"{name} {kind}: a line does not survive decoding"
        return len(text.encode())

    index: list[list] = []
    total = 0

    def cell(lon: int, lat: int, size: int, inside: list[tuple]) -> None:
        """One file, or four smaller cells when it would be too large."""
        nonlocal total
        if sum(i[3] for i in inside) > SPLIT and size > 5:
            half, parts = size // 2, defaultdict(list)
            for i in inside:
                parts[(i[1][0] + i[1][2]) / 2 >= lon + half, (i[1][1] + i[1][3]) / 2 >= lat + half].append(i)
            for (east, north), part in sorted(parts.items()):
                cell(lon + half * east, lat + half * north, half, part)
            return
        obj: dict = defaultdict(list)
        for kind, _, v, _ in inside:
            obj[kind].append(v)
        name, box = f"c_{lon}_{lat}_{size}", np.array([i[1] for i in inside])
        total += save(name + ".json", {k: place_block(v) if k == "place" else v for k, v in obj.items()})
        index.append([name, *(round(float(v), 2) for v in (*box[:, :2].min(0), *box[:, 2:].max(0)))])

    first = defaultdict(list)
    for i in items:
        x, y = (i[1][0] + i[1][2]) / 2, (i[1][1] + i[1][3]) / 2
        first[int((x + 180) // CELL) * CELL - 180, int((y + 80) // CELL) * CELL - 80].append(i)
    for (lon, lat), inside in sorted(first.items()):
        cell(lon, lat, CELL, inside)
    size_world = save("world.json", {"v": 1, "q": Q, "cells": index, **world, "place": place_block(far)})
    for src, dst in (("COPYING", "COPYING.txt"), ("COPYING.LESSER", "COPYING.LESSER.txt")):
        (out_dir / dst).write_bytes(maps.read(f"basemap_data-2.0.0.dist-info/licenses/{src}"))
    n_places = len(far) + sum(i[0] == "place" for i in items)
    rows = [f"| `world.json` | 1 | {size_world / 1e6:.2f} MB | {sum(len(v) for v in world.values())} wide shapes and borders, "
            f"{len(far)} large places |",
            f"| `c_<lon>_<lat>_<size>.json` | {len(index)} | {total / 1e6:.2f} MB | {sum(i[0] != 'place' for i in items)} islands, "
            f"lakes and rivers, {n_places - len(far)} places |"]
    (out_dir / "SOURCES.md").write_text(SOURCES.format(Q=Q, rows="\n".join(rows), shas="; ".join(
        f"`{n}` (SHA-256 `{s[:16]}...`)" for n, s in SHA.items())), encoding="utf-8", newline="\n")
    print("\n".join(rows))
    print(f"total {(total + size_world) / 1e6:.2f} MB, {n_places} places")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wheels", type=Path, help="folder with the two package files; without it they are downloaded")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "app/static/geo")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        if not a.wheels:
            subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary", ":all:", "-d", tmp,
                            *PACKAGES], check=True)
        build(a.wheels or Path(tmp), a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
