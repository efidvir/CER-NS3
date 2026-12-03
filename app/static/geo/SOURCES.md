# Map background: sources and licences

Written by `tools/make_geo.py`; run it again to change these files.

| Content | Source | Licence |
|---|---|---|
| Coast lines, islands, lakes, borders, rivers | GSHHG 2.3.6 (P. Wessel and W. H. F. Smith, with WDBII borders and rivers), intermediate resolution, from the PyPI package `basemap-data` 2.0.0 | LGPL-3.0-or-later: `COPYING.LESSER.txt`, `COPYING.txt` |
| Places and their names | GeoNames (<https://www.geonames.org>), from the PyPI package `geonamescache` 3.0.2 | Creative Commons Attribution 4.0 (<https://creativecommons.org/licenses/by/4.0/>) |
| Online layer, only when the user switches it on | tiles of <https://tile.openstreetmap.org>, not stored here | (c) OpenStreetMap contributors, ODbL 1.0 (<https://www.openstreetmap.org/copyright>) |

**Changes to the GSHHG data:** coordinates rounded to 1/500 degree; land below 1.5 km2, lakes below 2 km2 (30 km2 in the far
north and south) and Antarctica left out; river pieces joined at their common ends; stored in the text form that
`tools/make_geo.py` describes. The map draws the lines with rounded corners when it is zoomed in.
**Changes to the GeoNames data:** a selection by population and distance.

**Accuracy:** the lines are general to about 1 km. A site near the coast can appear in the water; sites stand where the
topology file puts them. The project's OpenStreetMap cache holds place points of some regions only, so GeoNames is used
everywhere.

| File group | Files | Size | Content |
|---|---|---|---|
| `world.json` | 1 | 0.57 MB | 1161 wide shapes and borders, 2187 large places |
| `c_<lon>_<lat>_<size>.json` | 51 | 2.38 MB | 28456 islands, lakes and rivers, 66417 places |

Package files read: `basemap_data-2.0.0-py3-none-any.whl` (SHA-256 `56103a0dfa411c77...`); `geonamescache-3.0.2-py3-none-any.whl` (SHA-256 `b830e8942f2d58c7...`).
