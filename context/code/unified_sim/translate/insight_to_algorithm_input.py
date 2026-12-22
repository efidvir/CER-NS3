#!/usr/bin/env python3
"""Insight-format NMS files -> ``algorithm_input.json``, the simulator's algorithm input.

Component C of the unified simulator.  Reads ONLY
Insight exports -- ``cm_link__<src>.jsonl``, ``cm_linkstatus_<yyyy>_w<ww>__<src>.jsonl``,
``cm_alarm_<yyyy>_w<ww>__<src>.jsonl`` -- plus an optional coordinates /
topology file and the optional sidecar ``wired_links.csv`` (wired / leased links, which cm_link
does not carry; read when present, ``--wired-links``), and writes one analysis window (default 12 h baseline + 6 h
analysis) in the algorithm-input contract of the simulator pipeline, which
``magneton_runner/adapters/magneton.py`` (the Magneton arms) reads.  The same
code runs on real Insight data and on the
simulator's Insight writer output; it never reads canonical simulator files or
truth, and ``root_causes`` is always ``[]``.

Contract written:

    WINDOW, SD.links (datarate_kbps, ports), SD.vpns (devices, path_history),
    COMPS (id, name, lat, lon, ports = node*1000+k, srlg), OBS (symptoms),
    DEVICE_KPIS, DEVICE_DEVIATIONS, KPI_CORRELATIONS, CORRELATED_NEIGHBOURS,
    KPI_TEMPORAL_EVENTS, root_causes = []


Example::

    python unified_sim/translate/insight_to_algorithm_input.py \
        --insight-dir /path/to/export --start "2030-01-06 12:00" \
        --node site --site-key name --out /tmp/net_b_case/algorithm_input.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
REPO_ROOT = Path(os.environ.get('INSIGHT_TRANSLATE_REPO_ROOT', HERE.parent.parent))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import kpi_analytics as KA  # noqa: E402  (repo root; reused unchanged)

try:  # reuse the shared thresholds/gap-fill tables (not modified)
    from real_data_adapter import config as RC  # noqa: E402
    _RC_THRESHOLDS = dict(RC.REAL_EVENT_THRESHOLDS)
    _RC_GAP_FILL = dict(RC.GAP_FILL_KPIS)
    _RC_ANALYTIC = list(RC.REAL_ALL_KPIS)
    _RC_DISCRETE = list(RC.REAL_DISCRETE_KPIS)
except Exception:  # pragma: no cover - fallback copy of config.py values (2026-10-22)
    _RC_THRESHOLDS = {
        'rsl_min_dbm': 3.0, 'rsl_max_dbm': 3.5, 'mse_max_db': 3.0, 'xpi_min_db': 3.0,
        'tx_power_max_dbm': 3.0, 'bbe': 3.0, 'es_s': 3.0, 'ses_s': 3.0,
        'eth_capacity_min_mbps': 2.5, 'eth_util_max_pct': 3.5, 'eth_tput_mean_mbps': 3.5,
        'atpc_swing_db': 3.0, 'mse_spread_db': 3.0, 'eth_saturation_pct': 3.0,
        'alarm_flap_rate': 2.5, 'path_loss_max_db': 3.0, 'uas_s': 1.0,
        'pm_silence_ratio': 2.5, 'n_links_degraded': 2.5, 'fade_depth_max_db': 3.0,
        'rsl_second_worst_dbm': 3.0, 'alarm_active_at_start': 3.0,
    }
    _RC_GAP_FILL = {'pm_silence_ratio': 1.0, 'n_links_degraded': 0.0,
                    'fade_depth_max_db': 0.0, 'rsl_second_worst_dbm': None,
                    'alarm_active_at_start': 0.0}
    _RC_ANALYTIC = ['rsl_min_dbm', 'rsl_max_dbm', 'mse_max_db', 'xpi_min_db',
                    'tx_power_max_dbm', 'bbe', 'es_s', 'ses_s', 'eth_capacity_min_mbps',
                    'eth_util_max_pct', 'eth_tput_mean_mbps', 'atpc_swing_db',
                    'mse_spread_db', 'path_loss_max_db', 'uas_s']
    _RC_DISCRETE = ['uas_s']

PM_WINDOW_S = 900
TS_FMT = '%Y%m%dT%H%M%SZ'

# ---------------------------------------------------------------------------
# KPI schema (per node per 15-min window, worst-link semantics)
# ---------------------------------------------------------------------------
#: Insight-only KPIs, absent from the first schema.
NEW_ANALYTIC_KPIS = ['acm_profile_min', 'acm_bitrate_min_mbps']
#: Feed deviation / correlation / temporal-event analytics.  Same list as the
#: real-data adapter (config.REAL_ALL_KPIS) plus the ACM pair; the discrete
#: ``uas_s`` stays last, as in config.py.
ANALYTIC_KPIS = ([k for k in _RC_ANALYTIC if k not in _RC_DISCRETE]
                 + NEW_ANALYTIC_KPIS + list(_RC_DISCRETE))
DISCRETE_KPIS = list(_RC_DISCRETE)
#: Exported in DEVICE_KPIS (analytics KPIs + observables kept out of analytics,
#: the derived and catalogue columns).
EXPORT_KPIS = list(dict.fromkeys(ANALYTIC_KPIS + [
    'eth_tput_max_mbps', 'eth_saturation_pct', 'avail_min_ratio', 'alarm_flap_rate',
    'pm_silence_ratio', 'n_links_degraded', 'fade_depth_max_db',
    'rsl_second_worst_dbm', 'alarm_active_at_start',
]))
EVENT_THRESHOLDS = {k: v for k, v in _RC_THRESHOLDS.items() if k in EXPORT_KPIS}
EVENT_THRESHOLDS.update({'acm_profile_min': 2.5, 'acm_bitrate_min_mbps': 2.5,
                         'eth_tput_max_mbps': 3.5, 'avail_min_ratio': 2.0})
GAP_FILL = {k: v for k, v in _RC_GAP_FILL.items() if k in EXPORT_KPIS}

# Insight per-end PM key suffixes -> short names used internally.
RADIO_KEYS = {
    'rpl_min': '__PM__ANALOG_IP20__RPL_MIN', 'rpl_max': '__PM__ANALOG_IP20__RPL_MAX',
    'tpl_min': '__PM__ANALOG_IP20__TPL_MIN', 'tpl_max': '__PM__ANALOG_IP20__TPL_MAX',
    'mse_min': '__PM__MSE__MSE_MIN', 'mse_max': '__PM__MSE__MSE_MAX',
    'pr_min': '__PM__RADIO__MIN_PR', 'bt_min': '__PM__RADIO__MIN_BT',
    'bt_max': '__PM__RADIO__MAX_BT',
    'xpi_min': '__PM__RADIO__MIN_XPIC', 'xpi_max': '__PM__RADIO__MAX_XPIC',
    'es': '__PM__G826_IPX_RADIO_AGG__ES', 'ses': '__PM__G826_IPX_RADIO_AGG__SES',
    'uas': '__PM__G826_IPX_RADIO_AGG__UAS', 'bbe': '__PM__G826_IPX_RADIO_AGG__BBE',
    'avail': '__AVAILABILITY_SEC',
}
ETH_KEYS = {
    'ac': '__PM__ETHERNET__AC', 'at': '__PM__ETHERNET__AT',
    'pc': '__PM__ETHERNET__PC', 'pt': '__PM__ETHERNET__PT',
    'pu': '__PM__ETHERNET__PU', 'au': '__PM__ETHERNET__AU',
}
#: An end counts as radio PM if it carries any of these.
_RADIO_PRESENCE = ('rpl_min', 'rpl_max', 'mse_max', 'es', 'uas', 'pr_min')


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def parse_ts(s: str | None) -> pd.Timestamp | None:
    """Insight ``YYYYMMDDTHHMMSSZ`` -> naive UTC Timestamp (None if absent/bad)."""
    if not s:
        return None
    try:
        return pd.Timestamp(datetime.strptime(s, TS_FMT))
    except (TypeError, ValueError):
        return None


def fmt_ts(t: pd.Timestamp) -> str:
    return t.strftime(TS_FMT)


def insight_week(d: date) -> str:
    """Java ``yyyy_'w'ww`` (US, Sunday-based) week code, as in the Insight file names.

    Follows the week code of the export: the last days of December get ``<same year>_w01``.
    """
    jan1 = date(d.year, 1, 1)
    start = jan1 - timedelta(days=(jan1.weekday() + 1) % 7)
    w = (d - start).days // 7 + 1
    nj = date(d.year + 1, 1, 1)
    nstart = nj - timedelta(days=(nj.weekday() + 1) % 7)
    if d >= nstart:
        w = 1
    return f'{d.year}_w{w:02d}'


def _num(v: Any) -> float:
    """JSON value -> float (NaN for null / missing / non-numeric)."""
    if v is None:
        return math.nan
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _ip_key(ip: str):
    try:
        return tuple(int(x) for x in ip.split('.'))
    except ValueError:
        return (999, ip)


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

_WEEK_FILE = re.compile(r'^(cm_alarm|cm_linkstatus)_(\d{4})_w(\d{2})__(?P<src>[A-Za-z0-9\-]+)\.jsonl$')


def week_files(insight_dir: Path, family: str, sources: list[str],
               codes: set[str] | None = None) -> list[Path]:
    """Weekly files of one family (``cm_alarm`` / ``cm_linkstatus``) for the sources.

    Only names matching the weekly pattern are considered, so ``cm_importsource*``
    and every other companion file are never opened.
    """
    out = []
    for p in sorted(insight_dir.iterdir()):
        m = _WEEK_FILE.match(p.name)
        if not m or m.group(1) != family or m.group('src') not in sources:
            continue
        if codes is not None and f'{m.group(2)}_w{m.group(3)}' not in codes:
            continue
        out.append(p)
    return out


def codes_for_span(t_lo: pd.Timestamp, t_hi: pd.Timestamp) -> set[str]:
    """Week codes of every calendar day touched by [t_lo, t_hi]."""
    codes = set()
    d = t_lo.date()
    while d <= t_hi.date():
        codes.add(insight_week(d))
        d += timedelta(days=1)
    return codes


def first_timestamp(path: Path, key: str) -> str | None:
    rx = re.compile(r'"%s"\s*:\s*"(\d{8}T\d{6}Z)"' % key)
    with open(path, encoding='utf-8') as f:
        for i, line in enumerate(f):
            m = rx.search(line)
            if m:
                return m.group(1)
            if i > 1000:
                break
    return None


def scan_jsonl(path: Path, ts_key: str, lo: str | None, hi: str | None,
               hi_inclusive: bool = False):
    """Yield parsed records whose ``ts_key`` is in [lo, hi) (or [lo, hi]).

    Timestamps are compared as strings (the fixed ``YYYYMMDDTHHMMSSZ`` form
    sorts chronologically); a regex pre-filter avoids parsing lines outside
    the span, which matters for the ~1 GB/week linkstatus files.
    """
    rx = re.compile(r'"%s"\s*:\s*"(\d{8}T\d{6}Z)"' % ts_key)
    with open(path, encoding='utf-8') as f:
        for line in f:
            m = rx.search(line)
            if not m:
                continue
            ts = m.group(1)
            if lo is not None and ts < lo:
                continue
            if hi is not None and (ts > hi if hi_inclusive else ts >= hi):
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


# ---------------------------------------------------------------------------
# Inventory: cm_link -> NEs and logical links
# ---------------------------------------------------------------------------

def _end_ip(rec: dict, side: str) -> str | None:
    # some exports use A_/Z_NEI_IP instead of A_/Z_NEI_IP_V4.
    return rec.get(f'{side}_NEI_IP_V4') or rec.get(f'{side}_NEI_IP')


def load_links(insight_dir: Path, sources: list[str], keep_obsolete: bool = False):
    """Parse cm_link snapshots.  Returns (links, nes, notes)."""
    links: list[dict] = []
    nes: dict[str, dict] = {}
    notes = Counter()
    for src in sources:
        p = insight_dir / f'cm_link__{src}.jsonl'
        if not p.is_file():
            continue
        for line in open(p, encoding='utf-8'):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if (not keep_obsolete and rec.get('NMS_PRESENCE_AT_LAST_IMPORT') == 'OBSOLETE'):
                notes['obsolete_skipped'] += 1
                continue
            a_ip, z_ip = _end_ip(rec, 'A'), _end_ip(rec, 'Z')
            if not a_ip or not z_ip:
                notes['no_ip_skipped'] += 1
                continue
            a_if, z_if = str(rec.get('A_NEI_IF_INDEX', '')), str(rec.get('Z_NEI_IF_INDEX', ''))
            group = rec.get('A_NEI_GROUP_DESCRIPTION') or '1+0'
            if src == 'sdn':
                prefix = f"{a_ip}_{rec.get('A_NEI_UUID', '')}__{z_ip}_{rec.get('Z_NEI_UUID', '')}"
                link_id = f'{prefix}__sdn'
            else:
                prefix = f'{a_ip}_{a_if}__{z_ip}_{z_if}'
                link_id = f'{prefix}__{group}__{src}'
            iface = {'A': set(), 'Z': set()}
            for side, ip, ifx in (('A', a_ip, a_if), ('Z', z_ip, z_if)):
                for k in rec.get(f'{side}_INTERFACE_ALARM_KEY') or []:
                    iface[side].add(k)
                iface[side].add(f'{ip}_{ifx}')
            for k in rec.get('LINK_ENDS_KEYS') or []:   # '<ip>_<ifIndex>' forms
                for side, ip in (('A', a_ip), ('Z', z_ip)):
                    if k.startswith(ip + '_'):
                        iface[side].add(k)
            for pl in rec.get('PHYSICAL_LINKS') or []:   # carrier ifIndexes of group links
                nd = str(pl.get('NESTED_DOCUMENT_ID') or '')
                parts = nd.split('__')
                if len(parts) == 2:
                    for side, part in zip(('A', 'Z'), parts):
                        iface[side].add(part)
            links.append({
                'idx': len(links), 'link_id': link_id, 'prefix': prefix, 'src': src,
                'a_ip': a_ip, 'z_ip': z_ip, 'group': group, 'iface': iface,
            })
            for side, ip in (('A', a_ip), ('Z', z_ip)):
                ne = nes.setdefault(ip, {'ip': ip, 'name': None, 'device_type': None,
                                         'lat': None, 'lon': None, 'n_links': 0})
                ne['n_links'] += 1
                ne['name'] = ne['name'] or rec.get(f'{side}_NEI_NAME') or ip
                ne['device_type'] = (ne['device_type']
                                     or rec.get(f'{side}_NEI_DEVICE_TYPE_FOR_DISPLAY')
                                     or rec.get(f'{side}_NEI_PRODUCT_TYPE'))
                geo = rec.get(f'NON_NMS_INFO__{side}_GEOLOCATION')
                if isinstance(geo, dict) and ne['lat'] is None:
                    lat, lon = _num(geo.get('lat')), _num(geo.get('lon'))
                    if not (math.isnan(lat) or math.isnan(lon)) and (lat, lon) != (0.0, 0.0):
                        ne['lat'], ne['lon'] = lat, lon
    return links, nes, notes


def load_wired_links(path: Path | None) -> list[dict]:
    """Optional sidecar ``wired_links.csv`` -> wired / leased links (WIRED fix).

    The NMS link inventory (cm_link) carries radio links only, as the real export does, so the wired
    and leased links of a network, and every site whose links are all wired, are not in the Insight
    files.  insight_writer.py writes them to this sidecar (one row per link: link_id, type, both end
    NEs with ip, name, coordinates and device type, capacity_mbps); on real data the same file can come
    from the operator's planning inventory.  Absent file -> [] (the input is unchanged).
    """
    if path is None or not Path(path).is_file():
        return []
    import csv
    with open(path, encoding='utf-8', newline='') as fh:
        rows = [r for r in csv.DictReader(fh) if (r.get('a_ne_ip') or '').strip() and (r.get('z_ne_ip') or '').strip()]
    return rows


def load_topology_file(path: Path | None) -> dict:
    """Optional coordinates/topology file -> {'by_ip', 'by_name', 'core_keys'}.

    Accepted forms: the unified-sim ``topology.json`` (``devices[]`` with ip,
    name, lat, lon, power_group, role; ``meta.core_ids``), a JSON object
    ``{ip_or_name: {"lat":..,"lon":..}}``, or a CSV with a name/ip column and
    lat/lon columns.
    """
    out = {'by_ip': {}, 'by_name': {}, 'core_keys': set()}
    if path is None:
        return out
    path = Path(path)
    if path.suffix.lower() == '.csv':
        df = pd.read_csv(path)
        cols = {c.lower(): c for c in df.columns}
        for _, r in df.iterrows():
            entry = {'lat': _num(r.get(cols.get('lat', 'lat'))),
                     'lon': _num(r.get(cols.get('lon', 'lon')))}
            if 'ip' in cols and isinstance(r[cols['ip']], str):
                out['by_ip'][r[cols['ip']]] = entry
            if 'name' in cols and isinstance(r[cols['name']], str):
                out['by_name'][r[cols['name']]] = entry
        return out
    data = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(data, dict) and isinstance(data.get('devices'), list):
        id_to = {}
        for d in data['devices']:
            entry = {k: d.get(k) for k in ('lat', 'lon', 'power_group', 'role',
                                           'mgmt_group', 'father_id', 'id', 'name', 'ip')}
            id_to[d.get('id')] = entry
            if d.get('ip'):
                out['by_ip'][str(d['ip'])] = entry
            if d.get('name'):
                out['by_name'][str(d['name'])] = entry
            if str(d.get('role') or '').lower() == 'core':
                out['core_keys'].update(str(x) for x in (d.get('ip'), d.get('name')) if x)
        for cid in (data.get('meta') or {}).get('core_ids') or []:
            e = id_to.get(cid)
            if e:
                out['core_keys'].update(str(x) for x in (e.get('ip'), e.get('name')) if x)
    elif isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, dict):
                (out['by_ip'] if re.match(r'^\d+\.\d+\.\d+\.\d+$', k) else out['by_name'])[k] = v
    return out


# ---------------------------------------------------------------------------
# Nodes: NE (default) or site
# ---------------------------------------------------------------------------

def assign_sites(nes: dict, mode: str, name_regex: str, radius_m: float) -> tuple[dict, str]:
    """NE ip -> site key.  ``mode`` in none|name|coords|auto."""
    if mode == 'auto':
        with_geo = sum(1 for n in nes.values() if n['lat'] is not None)
        mode = 'coords' if nes and with_geo >= 0.5 * len(nes) else 'none'
    if mode == 'none':
        return {ip: ip for ip in nes}, 'none'
    if mode == 'name':
        rx = re.compile(name_regex)
        out = {}
        for ip, ne in nes.items():
            m = rx.search(ne['name'] or '')
            out[ip] = (m.group(1).strip().lower() if m and m.group(1) else ip)
        return out, 'name'
    if mode == 'coords':
        ips = sorted(nes, key=_ip_key)
        parent = {ip: ip for ip in ips}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        geo = [ip for ip in ips if nes[ip]['lat'] is not None]
        for i, a in enumerate(geo):
            for b in geo[i + 1:]:
                if haversine_m(nes[a]['lat'], nes[a]['lon'], nes[b]['lat'], nes[b]['lon']) <= radius_m:
                    ra, rb = find(a), find(b)
                    if ra != rb:
                        parent[max(ra, rb, key=_ip_key)] = min(ra, rb, key=_ip_key)
        return {ip: f'site@{find(ip)}' for ip in ips}, 'coords'
    raise ValueError(f'unknown site key mode {mode!r}')


def build_nodes(nes: dict, site_of: dict, node_mode: str, topo: dict):
    """Returns (node_of_ip, nodes) where nodes[id] = {...}."""
    def coords_of(ne):
        e = topo['by_ip'].get(ne['ip']) or topo['by_name'].get(ne['name'] or '')
        if e and e.get('lat') is not None and e.get('lon') is not None:
            return float(e['lat']), float(e['lon']), e
        return ne['lat'], ne['lon'], e

    members = defaultdict(list)
    for ip in nes:
        members[site_of[ip]].append(ip)
    for k in members:
        members[k].sort(key=lambda ip: (nes[ip]['name'] or '', _ip_key(ip)))

    nodes: dict[int, dict] = {}
    node_of_ip: dict[str, int] = {}
    if node_mode == 'ne':
        order = sorted(nes, key=lambda ip: (site_of[ip], nes[ip]['name'] or '', _ip_key(ip)))
        names_seen = Counter(nes[ip]['name'] for ip in order)
        for i, ip in enumerate(order, start=1):
            ne = nes[ip]
            lat, lon, e = coords_of(ne)
            name = ne['name'] if names_seen[ne['name']] == 1 else f"{ne['name']} ({ip})"
            nodes[i] = {'id': i, 'name': name, 'lat': lat, 'lon': lon, 'ips': [ip],
                        'site': site_of[ip], 'device_type': ne['device_type'],
                        'power_group': (e or {}).get('power_group'),
                        'core_hint': (ip in topo['core_keys'] or ne['name'] in topo['core_keys']
                                      or site_of[ip] in topo['core_keys'])}
            node_of_ip[ip] = i
    elif node_mode == 'site':
        for i, site in enumerate(sorted(members), start=1):
            ips = members[site]
            pts = [coords_of(nes[ip]) for ip in ips]
            lats = [p[0] for p in pts if p[0] is not None]
            lons = [p[1] for p in pts if p[1] is not None]
            pg = next(((p[2] or {}).get('power_group') for p in pts if (p[2] or {}).get('power_group')), None)
            name = site
            if site.startswith('site@'):   # coordinate cluster: label it with its first NE name
                name = nes[ips[0]]['name'] or site
            nodes[i] = {'id': i, 'name': name, 'lat': float(np.mean(lats)) if lats else None,
                        'lon': float(np.mean(lons)) if lons else None, 'ips': ips,
                        'site': site, 'device_type': nes[ips[0]]['device_type'],
                        'power_group': pg,
                        'core_hint': any(ip in topo['core_keys'] or nes[ip]['name'] in topo['core_keys']
                                         or site in topo['core_keys'] for ip in ips)}
            for ip in ips:
                node_of_ip[ip] = i
        # de-duplicate display names
        cnt = Counter(n['name'] for n in nodes.values())
        for n in nodes.values():
            if cnt[n['name']] > 1:
                n['name'] = f"{n['name']} [{n['id']}]"
    else:
        raise ValueError(f'unknown node mode {node_mode!r}')
    return node_of_ip, nodes


# ---------------------------------------------------------------------------
# Alarms -> symptoms
# ---------------------------------------------------------------------------

class AlarmTyper:
    """DESCRIPTION -> canonical type via ``alarm_type_map.json`` (cached)."""

    def __init__(self, path: Path):
        spec = json.loads(Path(path).read_text(encoding='utf-8'))
        self.default = spec.get('default', 'other')
        self.pairs = {k: v for k, v in (spec.get('event_pairs') or {}).items() if k != 'about'}
        self.new_types = set(spec.get('new_types') or [])
        self.rules = []
        for r in spec['rules']:
            ids = {str(x) for x in r.get('alarm_id', [])} or None
            self.rules.append((re.compile(r['regex'], re.I), ids, r['type']))
        self._cache: dict[tuple, str] = {}
        self.unmapped = Counter()

    def __call__(self, rec: dict) -> str:
        key = (rec.get('ALARM_ID'), rec.get('DESCRIPTION'), rec.get('PROBABLE_CAUSE_QUALIFIER'))
        hit = self._cache.get(key)
        if hit is not None:
            if hit == self.default:
                self.unmapped[str(rec.get('DESCRIPTION'))] += 1
            return hit
        text = [str(rec.get('DESCRIPTION') or ''), str(rec.get('PROBABLE_CAUSE_QUALIFIER') or '')]
        out = self.default
        for rx, ids, typ in self.rules:
            if ids is not None and str(rec.get('ALARM_ID')) not in ids:
                continue
            if any(rx.search(t) for t in text if t):
                out = typ
                break
        self._cache[key] = out
        if out == self.default:
            self.unmapped[str(rec.get('DESCRIPTION'))] += 1
        return out

    @staticmethod
    def is_clear(t: str) -> bool:
        return t == 'link_up' or t.endswith('_clear')


#: Opt-in source of the original simulator codes (unified_sim/writer/orig_alarms.py,
#: orig_alarms.py).  Read only when named in --sources; never mixed into the KPIs.
SIM_ORIG = 'sim-orig'
_PEER_IP = re.compile(r'peer_ip=([0-9.]+)')


def _sim_orig_rows(path: Path, t_lo: pd.Timestamp, t_hi: pd.Timestamp, orig_clears: bool) -> list[dict]:
    """Rows of one sim-orig file: the raw original code is the type (no alarm_type_map.json), the
    peer comes from ADDITIONAL_TEXT ``peer_ip=<ip>``; with ``orig_clears`` a CLEARED row also gives a
    clear row (its original clear code at the clear time), as the original export did."""
    out = []
    for line in open(path, encoding='utf-8'):
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        raised = parse_ts(rec.get('RAISED_TIME_EMS'))
        if raised is None:
            continue
        state = rec.get('STATE')
        pcq = str(rec.get('PROBABLE_CAUSE_QUALIFIER') or '')
        clear = pcq.split('|', 1)[1] if pcq.startswith('sim_orig:') and '|' in pcq else ''
        m = _PEER_IP.search(str(rec.get('ADDITIONAL_TEXT') or ''))
        cleared = parse_ts(rec.get('CLEARED_TIME_EMS')) if state == 'CLEARED' else None
        base = {'rec': rec, 'state': state, 'ip': rec.get('NEI_IP'), 'iface_key': None,
                'if_desc': rec.get('NEI_IF_DESCRIPTION'), 'origin': SIM_ORIG,
                'peer_ip': m.group(1) if m else None, 'orig_code': rec.get('DESCRIPTION'),
                'orig_clear': clear or None}
        if t_lo <= raised < t_hi:
            # an EVENT has no lifetime (None, as for an nm-db EVENT), so --debounce-s keeps it
            dur = float((cleared - raised).total_seconds()) if cleared is not None else None
            out.append(dict(base, raised=raised, raised_ne=parse_ts(rec.get('RAISED_TIME_NE')),
                            type=str(rec.get('DESCRIPTION')), duration_s=dur, orig_event='raise'))
        if orig_clears and clear and cleared is not None and t_lo <= cleared < t_hi:
            out.append(dict(base, raised=cleared, raised_ne=parse_ts(rec.get('CLEARED_TIME_NE')),
                            type=clear, duration_s=0.0, orig_event='clear',
                            sort_id=f"{rec.get('DB_ID')}c"))
    return out


def load_alarms(insight_dir: Path, sources: list[str], t_lo: pd.Timestamp,
                t_hi: pd.Timestamp, typer: AlarmTyper,
                orig_clears: bool = True) -> tuple[list[dict], list[str]]:
    """All alarm rows with RAISED_TIME_EMS in [t_lo, t_hi), with canonical type.

    Rows of the opt-in ``sim-orig`` source carry ``origin='sim-orig'`` (see _sim_orig_rows).
    """
    files = week_files(insight_dir, 'cm_alarm', sources, codes_for_span(t_lo, t_hi))
    rows = []
    for p in files:
        if _WEEK_FILE.match(p.name).group('src') == SIM_ORIG:
            rows += _sim_orig_rows(p, t_lo, t_hi, orig_clears)
            continue
        for rec in scan_jsonl(p, 'RAISED_TIME_EMS', fmt_ts(t_lo), fmt_ts(t_hi)):
            raised = parse_ts(rec.get('RAISED_TIME_EMS'))
            if raised is None:
                continue
            state = rec.get('STATE')
            dur_s = None
            if state == 'CLEARED':
                # DURATION is the NE-clock lifetime (ms).  In Network B nm-db the NE clear
                # time equals the raise time on >90% of CLEARED rows while the EMS
                # times differ by seconds-minutes, so take the larger of the two.
                cands = []
                if rec.get('DURATION') is not None:
                    cands.append(_num(rec.get('DURATION')) / 1000.0)
                c_ems = parse_ts(rec.get('CLEARED_TIME_EMS'))
                if c_ems is not None and c_ems >= raised:
                    cands.append(float((c_ems - raised).total_seconds()))
                cands = [c for c in cands if not math.isnan(c)]
                dur_s = max(cands) if cands else None
            rows.append({
                'rec': rec, 'raised': raised, 'state': state,
                'raised_ne': parse_ts(rec.get('RAISED_TIME_NE')),
                'type': typer(rec),
                'ip': rec.get('NEI_IP'),
                'iface_key': rec.get('INTERFACE_KEY'),
                'if_desc': rec.get('NEI_IF_DESCRIPTION'),
                'duration_s': dur_s,
            })
    rows.sort(key=lambda r: (r['raised'], r.get('sort_id') or str(r['rec'].get('DB_ID'))))
    return rows, [p.name for p in files]


def pair_events(rows: list[dict], pairs: dict, t_end: pd.Timestamp) -> None:
    """Give EVENT down-rows a duration = time to the next paired up-EVENT (in place)."""
    if not pairs:
        return
    ups = {v: k for k, v in pairs.items()}
    nxt_up: dict[tuple, dict] = {}
    # walk backwards so each down sees the earliest later up on its interface
    for r in reversed(rows):
        if r['state'] != 'EVENT':
            continue
        ikey = r['iface_key'] or r['if_desc'] or ''
        if r['type'] in ups:
            nxt_up[(r['ip'], ikey, ups[r['type']])] = r
        elif r['type'] in pairs:
            up = nxt_up.get((r['ip'], ikey, r['type']))
            if up is not None:
                # The down/up pair is on one NE, so its duration is the
                # NE-clock difference (any NE clock offset cancels).  The EMS difference is 0 for
                # an NE that was unreachable during the outage (both rows delivered at the
                # reconnect): a 3-h cut got duration 0.  EMS is kept when NE times are missing
                # or inconsistent.
                d = None
                if r.get('raised_ne') is not None and up.get('raised_ne') is not None:
                    d = float((up['raised_ne'] - r['raised_ne']).total_seconds())
                if d is None or d < 0:
                    d = float((up['raised'] - r['raised']).total_seconds())
                r['duration_s'] = d
                r['open'] = False
            else:
                r['duration_s'] = float(max(0.0, (t_end - r['raised']).total_seconds()))
                r['open'] = True


def build_iface_index(links: list[dict]) -> dict[str, tuple[int, str]]:
    idx = {}
    for l in links:
        for side in ('A', 'Z'):
            for k in l['iface'][side]:
                idx.setdefault(k, (l['idx'], side))
    return idx


def alarm_peer(row: dict, iface_idx: dict, links: list[dict], ne_links: dict) -> str | None:
    """Far-end NE ip of the link an alarm is on (None if NE-level / unknown)."""
    hit = None
    k = row['iface_key']
    if k:
        hit = iface_idx.get(k)
        if hit is None and '_' in k:
            hit = iface_idx.get(f"{row['ip']}_{k.rsplit('_', 1)[1]}")
    if hit is None:
        # A radio-interface alarm on an NE with exactly one link is about that link.
        desc = str(row['if_desc'] or '')
        if desc.lower().startswith(('radio', 'mc-abc', 'mcabc')) and len(ne_links.get(row['ip'], [])) == 1:
            li = ne_links[row['ip']][0]
            hit = (li, 'A' if links[li]['a_ip'] == row['ip'] else 'Z')
    if hit is None:
        return None
    l = links[hit[0]]
    if l['a_ip'] == row['ip']:
        return l['z_ip']
    if l['z_ip'] == row['ip']:
        return l['a_ip']
    return None


# ---------------------------------------------------------------------------
# PM (cm_linkstatus) -> per-node 15-min KPIs
# ---------------------------------------------------------------------------

def load_pm(insight_dir: Path, sources: list[str], t_lo: pd.Timestamp, t_hi: pd.Timestamp,
            links: list[dict]) -> tuple[pd.DataFrame, pd.DataFrame, Counter, list[str]]:
    """Per-end radio and Ethernet rows for bins whose START is in [t_lo, t_hi).

    ``PM_TIMESTAMP_NE`` is the bin END, so the end-time span read is (t_lo, t_hi].
    """
    by_prefix = {l['prefix']: l for l in links}
    files = week_files(insight_dir, 'cm_linkstatus', sources,
                       codes_for_span(t_lo, t_hi + pd.Timedelta(seconds=PM_WINDOW_S)))
    radio, eth = [], []
    notes = Counter()
    lo = fmt_ts(t_lo + pd.Timedelta(seconds=1))
    hi = fmt_ts(t_hi)
    for p in files:
        for rec in scan_jsonl(p, 'PM_TIMESTAMP_NE', lo, hi, hi_inclusive=True):
            notes['records'] += 1
            lid = str(rec.get('LINK_ID') or '')
            parts = lid.split('__')
            link = by_prefix.get('__'.join(parts[:2])) if len(parts) >= 2 else None
            if link is None:
                notes['records_unmatched_link'] += 1
                continue
            t_end = parse_ts(rec.get('PM_TIMESTAMP_NE'))
            start = t_end - pd.Timedelta(seconds=PM_WINDOW_S)
            carrier = rec.get('GROUPED_PHYSICAL_LINK_ID') or ''
            for side, far in (('A', 'Z'), ('Z', 'A')):
                ip = link['a_ip'] if side == 'A' else link['z_ip']
                vals = {k: _num(rec.get(side + suf)) for k, suf in RADIO_KEYS.items()}
                if any(not math.isnan(vals[k]) for k in _RADIO_PRESENCE):
                    vals['far_tpl_max'] = _num(rec.get(far + RADIO_KEYS['tpl_max']))
                    radio.append({'ip': ip, 'start': start, 'link': link['idx'],
                                  'carrier': carrier, 'side': side, **vals})
                ev = {k: _num(rec.get(side + suf)) for k, suf in ETH_KEYS.items()}
                if any(not math.isnan(v) for v in ev.values()):
                    eth.append({'ip': ip, 'start': start, 'link': link['idx'], 'side': side, **ev})
    return pd.DataFrame(radio), pd.DataFrame(eth), notes, [p.name for p in files]


def aggregate_node_kpis(radio: pd.DataFrame, eth: pd.DataFrame, node_of_ip: dict,
                        alarms: list[dict], t_lo, t_hi) -> pd.DataFrame:
    """Per-(node, start) KPI rows with worst-link semantics."""
    frames = []
    if len(radio):
        r = radio.copy()
        r['node'] = r['ip'].map(node_of_ip)
        r = r[r['node'].notna()]
        r['node'] = r['node'].astype(int)
        # XPI is only meaningful on XPIC carriers; non-XPIC ends report 0.
        r['xpi_min_x'] = r['xpi_min'].where(r['xpi_max'] > 0)
        g = r.groupby(['node', 'start'])
        ragg = pd.DataFrame({
            'rsl_min_dbm': g['rpl_min'].min(),
            'rsl_max_dbm': g['rpl_max'].max(),
            'mse_max_db': g['mse_max'].max(),
            'xpi_min_db': g['xpi_min_x'].min(),
            'tx_power_max_dbm': g['tpl_max'].max(),
            'bbe': g['bbe'].sum(min_count=1),
            'es_s': g['es'].sum(min_count=1),
            'ses_s': g['ses'].sum(min_count=1),
            'uas_s': g['uas'].sum(min_count=1),
            'acm_profile_min': g['pr_min'].min(),
            'acm_bitrate_min_mbps': g['bt_min'].min(),
            'atpc_swing_db': (g['tpl_max'].max() - g['tpl_min'].min()).clip(lower=0),
            'mse_spread_db': (g['mse_max'].max() - g['mse_min'].min()).clip(lower=0),
            'avail_min_ratio': (g['avail'].min() / PM_WINDOW_S).clip(0, 1),
            'pm_rows': g.size(),
        })
        r['path_loss'] = r['far_tpl_max'] - r['rpl_max']
        ragg['path_loss_max_db'] = r.groupby(['node', 'start'])['path_loss'].max()
        # worst-link blindness breakers (catalogue 1.2)
        per_end = r.groupby(['node', 'link', 'carrier', 'side', 'start']).agg(
            rsl=('rpl_min', 'min'), uas=('uas', 'sum')).reset_index()
        med = per_end.groupby(['node', 'link', 'carrier', 'side'])['rsl'].transform('median')
        per_end['degraded'] = ((per_end['uas'] > 0) | (per_end['rsl'] < med - 6.0)).astype(float)
        per_end['fade_depth'] = (med - per_end['rsl']).clip(lower=0)
        la = per_end.groupby(['node', 'start']).agg(
            n_links_degraded=('degraded', 'sum'),
            fade_depth_max_db=('fade_depth', 'max'),
            rsl_second_worst_dbm=('rsl', lambda s: float(sorted(s.dropna())[1])
                                  if s.notna().sum() > 1 else float(s.min())))
        # ACM capacity of each link end = sum of its carriers' MIN_BT; node value =
        # worst link.  (Insight ETHERNET AC/PC track AT/PT, not the air capacity:
        # so the radio bitrate is used instead.)
        lcap = r.groupby(['node', 'link', 'side', 'start'])['bt_min'].sum(min_count=1)
        ragg['eth_capacity_min_mbps'] = lcap.groupby(level=['node', 'start']).min()
        frames.append(ragg.join(la, how='left'))
    if len(eth):
        e = eth.copy()
        e['node'] = e['ip'].map(node_of_ip)
        e = e[e['node'].notna()]
        e['node'] = e['node'].astype(int)
        g = e.groupby(['node', 'start'])
        eagg = pd.DataFrame({
            'eth_util_max_pct': g['pu'].max(),
            'eth_tput_mean_mbps': g['at'].mean(),
            'eth_tput_max_mbps': g['pt'].max(),
            'eth_rows': g.size(),
        })
        frames.append(eagg)
    if not frames:
        return pd.DataFrame(columns=['node', 'start'])
    out = frames[0] if len(frames) == 1 else frames[0].join(frames[1], how='outer')
    tput, cap = out.get('eth_tput_mean_mbps'), out.get('eth_capacity_min_mbps')
    if tput is not None and cap is not None:
        out['eth_saturation_pct'] = (100.0 * tput / cap.clip(lower=1e-6)).where(cap > 1.0, 0.0).clip(upper=200.0)

    # PM silence (catalog 1.1): missing share of the node's usual reporting.
    rows = out.get('pm_rows', pd.Series(0, index=out.index)).fillna(0)
    if 'eth_rows' in out:
        rows = rows + out['eth_rows'].fillna(0)
    medr = rows.groupby(level='node').transform('median').replace(0, np.nan)
    out['pm_silence_ratio'] = (1.0 - (rows / medr).clip(0, 1)).fillna(1.0)
    out = out.drop(columns=[c for c in ('pm_rows', 'eth_rows') if c in out])

    # Alarm-derived observables (catalog 3.2 + flap rate), non-clear alarms only.
    grid = pd.date_range(t_lo, t_hi, freq=f'{PM_WINDOW_S}s', inclusive='left')
    act = defaultdict(lambda: np.zeros(len(grid)))
    flap = defaultdict(lambda: np.zeros(len(grid)))
    g0 = grid[0] if len(grid) else t_lo
    for a in alarms:
        n = node_of_ip.get(a['ip'])
        if n is None or AlarmTyper.is_clear(a['type']):
            continue
        k = int((a['raised'] - g0).total_seconds() // PM_WINDOW_S)
        if 0 <= k < len(grid):
            flap[n][k] += 1
        if a.get('duration_s') or a['state'] == 'RAISED':
            end = (a['raised'] + pd.Timedelta(seconds=a['duration_s'])
                   if a.get('duration_s') else t_hi)
            for j in range(max(0, k + 1), len(grid)):    # active at the START of bin j
                if grid[j] >= end:
                    break
                act[n][j] += 1
    extra = []
    for n in set(act) | set(flap):
        extra.append(pd.DataFrame({'node': n, 'start': grid,
                                   'alarm_active_at_start': act[n] if n in act else 0.0,
                                   'alarm_flap_rate': flap[n] if n in flap else 0.0}))
    if extra:
        ex = pd.concat(extra).set_index(['node', 'start'])
        out = out.join(ex, how='left')
    for c in ('alarm_active_at_start', 'alarm_flap_rate'):
        out[c] = out[c].fillna(0.0) if c in out else 0.0
    return out.reset_index()


def build_device_kpis(node_kpis: pd.DataFrame, t0, t_lo, t_hi) -> dict[int, list[dict]]:
    """Node id -> aligned 15-min windows (same grid for all; gaps filled)."""
    grid = pd.date_range(t_lo, t_hi, freq=f'{PM_WINDOW_S}s', inclusive='left')
    out = {}
    if node_kpis is None or not len(node_kpis):
        return out
    for nid, grp in node_kpis.groupby('node'):
        g = grp.set_index('start').sort_index()
        g = g[~g.index.duplicated(keep='first')].reindex(grid)
        for col, fv in GAP_FILL.items():
            if fv is not None and col in g.columns:
                g[col] = g[col].fillna(fv)
        g = g.ffill().bfill()
        windows = []
        for ts, row in g.iterrows():
            entry = {'window_start': float((ts - t0).total_seconds())}
            for col in EXPORT_KPIS:
                v = row.get(col)
                entry[col] = round(float(v), 4) if v is not None and pd.notna(v) else 0.0
            windows.append(entry)
        out[int(nid)] = windows
    return out


def kpi_correlation_numpy(device_kpis: dict, node_ids: list, kpis: list[str]) -> list:
    """KPI correlation with numpy, with the KPI
    list as a parameter (the original reads config.REAL_ALL_KPIS)."""
    n = len(node_ids)
    T = max((len(v) for v in device_kpis.values()), default=0)
    if T < 2 or n == 0:
        return [[0.0] * n for _ in range(n)]
    acc = np.zeros((n, n))
    cnt = np.zeros((n, n))
    for k in kpis:
        X = np.zeros((n, T))
        valid = np.zeros(n, dtype=bool)
        for i, nid in enumerate(node_ids):
            w = device_kpis.get(nid, [])
            if len(w) != T:
                continue
            xs = np.array([x.get(k, 0.0) for x in w], dtype=float)
            sd = xs.std()
            if sd > 1e-12:
                X[i] = (xs - xs.mean()) / sd
                valid[i] = True
        if valid.sum() < 2:
            continue
        mask = np.outer(valid, valid)
        acc += np.abs((X @ X.T) / T) * mask
        cnt += mask
    m = np.divide(acc, cnt, out=np.zeros_like(acc), where=cnt > 0)
    np.fill_diagonal(m, 0.0)
    if m.max() > 0:
        m = m / m.max()
    return [[round(float(v), 4) for v in row] for row in m]


# ---------------------------------------------------------------------------
# Service paths
# ---------------------------------------------------------------------------

def build_vpns(node_ids: list[int], sd_links: list[dict], nodes: dict,
               core_spec: list[str]) -> tuple[dict, list[int]]:
    """One service path per non-core node -> its component's core gateway."""
    import networkx as nx
    G = nx.Graph()
    G.add_nodes_from(node_ids)
    for l in sd_links:
        a, b = l['ports'][0] // 1000, l['ports'][1] // 1000
        w = 0.1 if l['type'] == 'LAN' else 1.0
        if G.has_edge(a, b):
            w = min(w, G[a][b]['weight'])
        G.add_edge(a, b, weight=w)
    wanted = set()
    for c in core_spec:
        for n in nodes.values():
            if c == str(n['id']) or c == n['name'] or c in n['ips'] or c == n['site']:
                wanted.add(n['id'])
    for n in nodes.values():
        if n.get('core_hint'):
            wanted.add(n['id'])
    vpns, cores = {}, []
    vi = 0
    for comp in sorted(nx.connected_components(G), key=lambda c: min(c)):
        if len(comp) < 2:
            continue
        given = sorted(wanted & comp)
        core = given[0] if given else max(sorted(comp), key=lambda x: (G.degree(x), -x))
        cores.append(core)
        paths = nx.single_source_dijkstra_path(G, core, weight='weight')
        for n in sorted(comp):
            if n == core:
                continue
            # Devices are written core gateway -> ... -> node.
            # Magneton's activity matrix (magneton_runner/adapters/magneton.py::_activity_matrix)
            # makes a symptom at device i explainable by any device listed at or BEFORE i on a
            # path.  With the old source -> core order a cut on a tree hop was "explained" by
            # the deepest leaf below it (the leaf that only shows LOST CONTACT), so Magneton
            # missed every link-down fault even with background off (control set: P-1, P-7,
            # P-17, N-1, N-5 all unranked).  Core-first matches how NMS-observed alarms
            # propagate (outward from the management core).
            devs = list(paths[n])                     # core gateway -> node
            vpns[f'vpn_{vi}'] = {
                'dscp': 0, 'queues': [], 'devices': devs, 'src': n, 'dst': core,
                'path_history': [{'timestamp': 0.0, 'path': list(devs), 'active': True}],
            }
            vi += 1
    return vpns, cores


def add_service_paths(vpns: dict, insight_dir, nodes: dict, t0, t1, wired: list[dict] | None = None) -> int:
    """Add the simulator's leaf-to-leaf VPNs to SD.vpns.

    Reads the sidecars service_vpns.csv / service_vpn_paths.csv that insight_writer.py copies from a
    simulated bundle, plus ne_map.csv.  A path of sites s0..sk becomes the NE chain
    NE(s0, hop1), NE(s1, hop1), NE(s1, hop2), ... mapped to translator node ids (consecutive
    duplicates dropped, so --node site gives one entry per site).  path_history holds the path
    active at the window start (timestamp 0) and every change inside the window (seconds from the
    window start); a 'none' path is written as active False.  Real data has no such files, so real
    inputs are unchanged.  Returns the number of VPNs added.
    """
    import csv
    vf, pf, mf = (Path(insight_dir) / 'service_vpns.csv', Path(insight_dir) / 'service_vpn_paths.csv',
                  Path(insight_dir) / 'ne_map.csv')
    if not (vf.is_file() and pf.is_file() and mf.is_file()):
        return 0
    ip2node = {ip: n['id'] for n in nodes.values() for ip in n['ips']}
    end_ip = {}
    with open(mf, encoding='utf-8') as fh:
        for r in csv.DictReader(fh):
            end_ip[(r['link_id'], int(r['node_id']))] = r['ne_ip']
    for w in wired or []:   # WIRED: a hop over a wired / leased link maps to the NE that carries it
        for side in ('a', 'z'):
            end_ip.setdefault((w['link_id'], int(w[f'{side}_node'])), w[f'{side}_ne_ip'])
    def chain(sites):
        devs = []
        for a, b in zip(sites, sites[1:]):
            lid = f'{min(a, b)}-{max(a, b)}'
            for s in (a, b):
                ip = end_ip.get((lid, s))
                nid = ip2node.get(ip) if ip else None
                if nid is None:
                    return None
                if not devs or devs[-1] != nid:
                    devs.append(nid)
        return devs
    hist = {}
    with open(pf, encoding='utf-8') as fh:
        for r in csv.DictReader(fh):
            hist.setdefault(int(r['vpn_id']), []).append((int(r['t']), r['path']))
    e0, e1 = int(pd.Timestamp(t0).timestamp()), int(pd.Timestamp(t1).timestamp())
    added = 0
    with open(vf, encoding='utf-8') as fh:
        for r in csv.DictReader(fh):
            vid = int(r['vpn_id'])
            rows = sorted(hist.get(vid, []))
            before = [p for t, p in rows if t <= e0]
            entries = []
            if before:
                entries.append((0.0, before[-1]))
            entries += [(float(t - e0), p) for t, p in rows if e0 < t <= e1]
            if not entries:
                continue
            ph = []
            for ts, p in entries:
                devs = chain([int(x) for x in p.split(';')]) if p != 'none' else []
                if devs is None:
                    ph = []
                    break
                ph.append({'timestamp': ts, 'path': devs, 'active': bool(devs)})
            first = next((h['path'] for h in ph if h['path']), None)
            if not ph or not first:
                continue
            vpns[f'svc_vpn_{vid}'] = {'dscp': 0, 'queues': [], 'devices': list(first), 'src': first[0],
                                      'dst': first[-1], 'kind': 'sim_vpn_' + r.get('kind', ''),
                                      'path_history': ph}
            added += 1
    return added


# ---------------------------------------------------------------------------
# Window builder
# ---------------------------------------------------------------------------

def choose_start(insight_dir: Path, sources: list[str], mode: str, hours: float,
                 baseline_h: float, typer: AlarmTyper) -> pd.Timestamp:
    """'latest' or 'busiest' analysis-window start inside the latest PM week."""
    files = week_files(insight_dir, 'cm_linkstatus', sources)
    stamps = [(first_timestamp(p, 'PM_TIMESTAMP_NE'), p) for p in files]
    stamps = [(s, p) for s, p in stamps if s]
    if not stamps:
        raise SystemExit('no cm_linkstatus files with PM_TIMESTAMP_NE for --start auto modes')
    stamps.sort()
    last = stamps[-1][1]
    hi = None
    lo = None
    rx = re.compile(r'"PM_TIMESTAMP_NE"\s*:\s*"(\d{8}T\d{6}Z)"')
    for p in [s[1] for s in stamps[-2:]]:
        with open(p, encoding='utf-8') as f:
            for line in f:
                m = rx.search(line)
                if m:
                    ts = m.group(1)
                    hi = ts if hi is None or ts > hi else hi
                    if p == last:
                        lo = ts if lo is None or ts < lo else lo
    t_end = parse_ts(hi).floor('15min')
    if mode == 'latest':
        return t_end - pd.Timedelta(hours=hours)
    if mode != 'busiest':
        raise SystemExit(f'--start must be a timestamp, latest or busiest (got {mode!r})')
    t_first = parse_ts(lo) - pd.Timedelta(seconds=PM_WINDOW_S)
    rows, _ = load_alarms(insight_dir, sources, t_first, t_end, typer)
    rows = [r for r in rows if r.get('origin') != SIM_ORIG]   # the window choice uses real texts only
    times = np.array([r['raised'].value for r in rows
                      if not typer.is_clear(r['type']) and r['type'] not in typer.new_types])
    best, best_n = None, -1
    t = (t_first + pd.Timedelta(hours=baseline_h)).ceil('h')
    while t + pd.Timedelta(hours=hours) <= t_end:
        n = int(((times >= t.value) & (times < (t + pd.Timedelta(hours=hours)).value)).sum())
        if n > best_n:
            best, best_n = t, n
        t += pd.Timedelta(hours=1)
    if best is None:
        return t_end - pd.Timedelta(hours=hours)
    return best


def build_window(args) -> dict:
    insight_dir = Path(args.insight_dir)
    sources = [s.strip() for s in args.sources.split(',') if s.strip()]
    typer = AlarmTyper(Path(args.alarm_map))
    drop_types = {s.strip() for s in (args.drop_types or '').split(',') if s.strip()}

    links, nes, link_notes = load_links(insight_dir, sources, args.keep_obsolete)
    if not links:
        raise SystemExit(f'no cm_link__<src>.jsonl links found in {insight_dir} for {sources}')
    wired_path = None
    if getattr(args, 'wired_links', 'auto') not in (None, '', 'none'):
        wired_path = (insight_dir / 'wired_links.csv' if args.wired_links == 'auto' else Path(args.wired_links))
    wired = load_wired_links(wired_path)
    n_wired_nes = 0
    for w in wired:   # WIRED: an end NE that no radio link carries (a site with wired links only)
        for side in ('a', 'z'):
            ip = w[f'{side}_ne_ip'].strip()
            if ip not in nes:
                nes[ip] = {'ip': ip, 'name': (w.get(f'{side}_ne_name') or '').strip() or ip,
                           'device_type': (w.get(f'{side}_device_type') or '').strip() or None,
                           'lat': _num(w.get(f'{side}_lat')) if (w.get(f'{side}_lat') or '').strip() else None,
                           'lon': _num(w.get(f'{side}_lon')) if (w.get(f'{side}_lon') or '').strip() else None,
                           'n_links': 0}
                n_wired_nes += 1
    topo = load_topology_file(Path(args.topology) if args.topology else None)
    for ip, ne in nes.items():   # coordinates file overrides cm_link geolocation
        e = topo['by_ip'].get(ip) or topo['by_name'].get(ne['name'] or '')
        if e and e.get('lat') is not None and e.get('lon') is not None:
            ne['lat'], ne['lon'] = float(e['lat']), float(e['lon'])
    site_of, site_mode = assign_sites(nes, args.site_key, args.site_name_regex, args.coord_radius_m)
    node_of_ip, nodes = build_nodes(nes, site_of, args.node, topo)

    # --- time window --------------------------------------------------------
    if args.start in ('latest', 'busiest'):
        t0 = choose_start(insight_dir, sources, args.start, args.hours, args.baseline_hours, typer)
    else:
        t0 = pd.Timestamp(args.start)
        if t0.tzinfo is not None:
            t0 = t0.tz_convert('UTC').tz_localize(None)
    t0 = t0.floor('15min')
    t1 = t0 + pd.Timedelta(hours=args.hours)
    t_lo = t0 - pd.Timedelta(hours=args.baseline_hours)
    nb = int(round(args.baseline_hours * 3600 / PM_WINDOW_S))
    nr = int(round(args.hours * 3600 / PM_WINDOW_S))

    # --- topology: SD.links + ports -----------------------------------------
    port_seq: dict[int, int] = defaultdict(int)
    ports: dict[int, list] = defaultdict(list)
    sd_links: list[dict] = []
    link_sd: dict[int, int] = {}

    def new_port(nid: int) -> int:
        pid = nid * 1000 + port_seq[nid]
        port_seq[nid] += 1
        ports[nid].append({'id': pid, 'name': f"{nodes[nid]['name']}:p{pid % 1000}", 'qoss': []})
        return pid

    for l in links:
        a, b = node_of_ip[l['a_ip']], node_of_ip[l['z_ip']]
        if a == b:   # both ends folded into one site
            continue
        link_sd[l['idx']] = len(sd_links)
        sd_links.append({'id': len(sd_links), 'name': f"{nodes[a]['name']}<->{nodes[b]['name']}",
                         'type': 'MW', 'datarate_kbps': 0, 'ports': [new_port(a), new_port(b)],
                         'insight_link_id': l['link_id'], 'group': l['group']})
    n_lan = 0
    if args.node == 'ne' and not args.no_site_links and site_mode != 'none':
        by_site = defaultdict(list)
        for nid, n in nodes.items():
            by_site[n['site']].append(nid)
        for site, nids in sorted(by_site.items()):
            nids.sort()
            for other in nids[1:]:   # star around the site's lowest-id NE
                sd_links.append({'id': len(sd_links),
                                 'name': f"{nodes[nids[0]]['name']}<->{nodes[other]['name']}",
                                 'type': 'LAN', 'datarate_kbps': 1_000_000,
                                 'ports': [new_port(nids[0]), new_port(other)]})
                n_lan += 1

    n_wired = 0
    for w in wired:   # WIRED: after the radio and LAN links, so their ids are those of a radio-only input
        a, b = node_of_ip[w['a_ne_ip'].strip()], node_of_ip[w['z_ne_ip'].strip()]
        if a == b:
            continue
        cap = _num(w.get('capacity_mbps')) if (w.get('capacity_mbps') or '').strip() else float('nan')
        kind = (w.get('type') or 'wired').strip().upper()
        sd_links.append({'id': len(sd_links), 'name': f"{nodes[a]['name']}<->{nodes[b]['name']}",
                         'type': kind, 'datarate_kbps': 0 if math.isnan(cap) else int(round(cap * 1000)),
                         'ports': [new_port(a), new_port(b)], 'wired_link_id': w['link_id']})
        n_wired += 1

    # --- alarms -------------------------------------------------------------
    al_rows, alarm_files = load_alarms(insight_dir, sources, t_lo, t1, typer,
                                       getattr(args, 'orig_clear_symptoms', True))
    pair_events([r for r in al_rows if r.get('origin') != SIM_ORIG], typer.pairs, t1)
    for r in al_rows:   # open (RAISED) alarms run to the window end
        if r['state'] == 'RAISED' and r['duration_s'] is None:
            r['duration_s'] = float(max(0.0, (t1 - r['raised']).total_seconds()))
            r['open'] = True
    if args.debounce_s > 0:
        kept = [r for r in al_rows if not (r.get('duration_s') is not None and not r.get('open')
                                           and r['duration_s'] < args.debounce_s
                                           and not typer.is_clear(r['type'])
                                           and r.get('orig_event') != 'clear')]
        # a debounced sim-orig raise takes its clear row with it
        gone = ({id(r['rec']) for r in al_rows if r.get('orig_event') == 'raise'}
                - {id(r['rec']) for r in kept if r.get('orig_event') == 'raise'})
        al_rows = [r for r in kept if not (r.get('orig_event') == 'clear' and id(r['rec']) in gone)]
    ne_links = defaultdict(list)
    for l in links:
        ne_links[l['a_ip']].append(l['idx'])
        ne_links[l['z_ip']].append(l['idx'])
    iface_idx = build_iface_index(links)

    symptoms, skipped, dropped, n_orig = [], 0, 0, 0
    type_counts = Counter()
    for r in al_rows:
        if not (t0 <= r['raised'] < t1):
            continue
        loc = node_of_ip.get(r['ip'])
        if loc is None:
            skipped += 1
            continue
        if r['type'] in drop_types:
            dropped += 1
            continue
        orig = r.get('origin') == SIM_ORIG
        peer_ip = r['peer_ip'] if orig else alarm_peer(r, iface_idx, links, ne_links)
        peer = node_of_ip.get(peer_ip, 0) if peer_ip else 0
        if peer == loc:
            peer = 0
        rec = r['rec']
        sev = str(rec.get('SEVERITY') or '').lower()
        type_counts[r['type']] += 1
        symptoms.append({
            'id': len(symptoms),
            'name': r['type'] if orig else rec.get('DESCRIPTION'),
            'type': r['type'],
            'category': sev,
            'location': loc,
            'peer': peer,
            'rel_time': float((r['raised'] - t0).total_seconds()),
            'parameters': {
                'device': loc,
                'ne_ip': r['ip'],
                'alarm_id': rec.get('ALARM_ID'),
                'interface': r['if_desc'],
                'state': r['state'],
                'probable_cause': rec.get('PROBABLE_CAUSE'),
                'duration_s': r.get('duration_s'),
                'open': bool(r.get('open', False)),
                'severity': sev,
            },
        })
        if orig:
            n_orig += 1
            symptoms[-1]['parameters'].update({'origin': SIM_ORIG, 'orig_event': r['orig_event'],
                                               'orig_code': r['orig_code'], 'orig_clear': r['orig_clear']})

    # --- PM -> KPIs -----------------------------------------------------------
    radio, eth, pm_notes, pm_files = load_pm(insight_dir, sources, t_lo, t1, links)
    # alarm-derived KPIs come from the NMS texts only (sim-orig rows feed OBS only)
    node_kpis = aggregate_node_kpis(radio, eth, node_of_ip, [r for r in al_rows if r.get('origin') != SIM_ORIG],
                                    t_lo, t1)
    # device universe: nodes with at least one PM row in the slice
    pm_nodes = set()
    for df in (radio, eth):
        if len(df):
            pm_nodes |= {node_of_ip[ip] for ip in df['ip'].unique() if ip in node_of_ip}
    if len(node_kpis):
        node_kpis = node_kpis[node_kpis['node'].isin(pm_nodes)]
    device_kpis = build_device_kpis(node_kpis, t0, t_lo, t1)

    # link capacity: median over bins of the summed carrier max ACM bitrate
    if len(radio):
        rb = radio.groupby(['link', 'carrier', 'start'])['bt_max'].max().groupby(['link', 'start']).sum()
        cap = rb.groupby(level='link').median()
        for li, sdi in link_sd.items():
            v = cap.get(li)
            if v is not None and pd.notna(v):
                sd_links[sdi]['datarate_kbps'] = int(round(float(v) * 1000))

    deviations = KA.compute_per_node_deviations(device_kpis, baseline_windows=nb,
                                                recent_windows=nr, kpis=ANALYTIC_KPIS)
    kpi_ids = sorted(device_kpis)
    corr = kpi_correlation_numpy(device_kpis, kpi_ids, ANALYTIC_KPIS)
    neighbours = KA.detect_correlated_neighbours(kpi_ids, corr, deviations)
    events = KA.extract_temporal_events(device_kpis, baseline_windows=nb,
                                        thresholds=EVENT_THRESHOLDS, discrete=DISCRETE_KPIS)
    events = [e for e in events if e['window_start'] >= 0]

    # --- COMPS + SRLG -------------------------------------------------------
    srlg_of = {}
    if args.node == 'ne':
        site_size = Counter(n['site'] for n in nodes.values())
        for nid, n in nodes.items():
            if n.get('power_group'):
                srlg_of[nid] = str(n['power_group'])
            elif site_mode != 'none' and site_size[n['site']] > 1:
                srlg_of[nid] = n['site']
    else:
        pg_size = Counter(n['power_group'] for n in nodes.values() if n.get('power_group'))
        for nid, n in nodes.items():
            if n.get('power_group') and pg_size[n['power_group']] > 1:
                srlg_of[nid] = str(n['power_group'])
    comps = []
    for nid in sorted(nodes):
        n = nodes[nid]
        comps.append({'id': nid, 'name': n['name'], 'lat': n['lat'], 'lon': n['lon'],
                      'ports': ports.get(nid, []), 'srlg': srlg_of.get(nid),
                      'ne_ips': n['ips'], 'site': n['site'], 'device_type': n['device_type']})

    core_spec = [c.strip() for c in (args.core or '').split(',') if c.strip()]
    vpns, cores = build_vpns(sorted(nodes), sd_links, nodes, core_spec)
    n_svc = add_service_paths(vpns, insight_dir, nodes, t0, t1, wired)

    operator = insight_dir.name
    result = {
        'WINDOW': {
            'source': 'insight', 'operator': operator, 'sources': sources,
            'start_utc': str(t0), 'end_utc': str(t1), 'baseline_start_utc': str(t_lo),
            'node_mode': args.node, 'site_key': site_mode,
            'nes': len(nes), 'nodes': len(nodes), 'sites': len(set(site_of.values())),
            'links_radio': len(link_sd), 'links_lan': n_lan, 'links_wired': n_wired,
            'nes_wired_only': n_wired_nes,
            'cores': [nodes[c]['name'] for c in cores],
            'symptoms': len(symptoms), 'symptoms_skipped_offtopology': skipped,
            'symptoms_dropped_by_type': dropped,
            'symptom_type_counts': dict(type_counts.most_common()),
            'unmapped_descriptions_top': dict(typer.unmapped.most_common(15)),
            'pm_records': pm_notes.get('records', 0),
            'pm_records_unmatched_link': pm_notes.get('records_unmatched_link', 0),
            'kpi_nodes': len(device_kpis), 'kpi_windows': nb + nr,
            'cm_link_notes': dict(link_notes),
            'files': {'alarm': alarm_files, 'linkstatus': pm_files,
                      'wired_links': str(wired_path.name) if wired else None,
                      'link': [f'cm_link__{s}.jsonl' for s in sources
                               if (insight_dir / f'cm_link__{s}.jsonl').is_file()]},
            'translator': 'unified_sim/translate/insight_to_algorithm_input.py',
        },
        'SD': {'links': sd_links, 'vpns': vpns},
        'COMPS': comps,
        'OBS': [{'id': 0, 'name': f'{operator}_{t0:%Y%m%d_%H%M}', 'time': 0,
                 'symptoms': symptoms}],
        'DEVICE_KPIS': {str(k): v for k, v in device_kpis.items()},
        'DEVICE_DEVIATIONS': {str(k): v for k, v in deviations.items()},
        'KPI_CORRELATIONS': {'node_ids': kpi_ids, 'matrix': corr},
        'CORRELATED_NEIGHBOURS': {str(k): v for k, v in neighbours.items()},
        'KPI_TEMPORAL_EVENTS': events,
        'root_causes': [],
    }
    if n_svc:   # simulated VPN inventory present (P-1 rework); absent for real data
        result['WINDOW']['service_vpns'] = n_svc
    if SIM_ORIG in sources:   # opt-in only, so the default contract is unchanged
        result['WINDOW']['symptoms_sim_orig'] = n_orig
        result['WINDOW']['orig_clear_symptoms'] = bool(getattr(args, 'orig_clear_symptoms', True))
    return result


def onset_slice(contract: dict, onset: pd.Timestamp, minutes: float = 15.0,
                offset_min: float = 0.0) -> dict:
    """Onset-slice protocol: the same contract with OBS restricted to the alarms raised in
    ``[onset + offset_min, onset + offset_min + minutes)``.  Topology, KPIs and analytics are
    those of the full window.  The default slice starts at the onset because a simulated fault
    raises nothing before t0 (``offset_min`` moves it, e.g. -7.5 centres it on the onset).

    The onset time comes from OUTSIDE the Insight files (an incident label on real data, the
    injected fault start in the simulator), so this is an upper-bound protocol:
    the algorithms are told when the incident started.
    """
    out = json.loads(json.dumps(contract))
    t0 = pd.Timestamp(contract['WINDOW']['start_utc'])
    lo = (onset - t0).total_seconds() + offset_min * 60.0
    hi = lo + minutes * 60.0
    syms = [s for s in contract['OBS'][0]['symptoms'] if lo <= float(s['rel_time']) < hi]
    out['OBS'] = [{'id': 0, 'name': f"{contract['WINDOW'].get('operator')}_onset_slice", 'time': 0,
                   'symptoms': [dict(x, id=i) for i, x in enumerate(syms)]}]
    out['WINDOW'].update({
        'protocol': 'onset', 'onset_utc': str(onset), 'onset_slice_min': minutes,
        'onset_offset_min': offset_min,
        'slice_start_utc': str(t0 + pd.Timedelta(seconds=lo)),
        'slice_end_utc': str(t0 + pd.Timedelta(seconds=hi)),
        'symptoms_window': len(contract['OBS'][0]['symptoms']), 'symptoms': len(syms),
    })
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--insight-dir', required=True,
                   help='directory holding cm_link__<src>.jsonl and the weekly cm_alarm/cm_linkstatus files')
    p.add_argument('--out', required=True,
                   help='output file, or a directory (algorithm_input.json is written inside)')
    p.add_argument('--start', default='latest',
                   help='analysis-window start, UTC ("2030-01-06 12:00"), or latest | busiest '
                        '(chosen inside the latest PM week). Default latest')
    p.add_argument('--hours', type=float, default=6.0, help='analysis window length (default 6)')
    p.add_argument('--baseline-hours', type=float, default=12.0, help='leading baseline (default 12)')
    p.add_argument('--sources', default='nm-db',
                   help='comma list of Insight sources to read (default nm-db; '
                        'nm-db,sim-orig adds the original simulator codes)')
    p.add_argument('--orig-clear-symptoms', action=argparse.BooleanOptionalAction, default=True,
                   help='with the sim-orig source: one more symptom per original clear code at the clear '
                        'time, as the original export (default on)')
    p.add_argument('--node', choices=('ne', 'site'), default='ne',
                   help='one node per NE (NEI_IP, default) or per site group')
    p.add_argument('--site-key', choices=('auto', 'none', 'coords', 'name'), default='auto',
                   help='how NEs are grouped into sites: auto = coords if >=50%% of NEs have '
                        'coordinates else none')
    p.add_argument('--site-name-regex', default=r'^\s*([^\s>\-_]+)',
                   help='site key = group 1 of this regex on NE_NAME (for --site-key name)')
    p.add_argument('--coord-radius-m', type=float, default=150.0,
                   help='NEs within this distance are one site (for --site-key coords)')
    p.add_argument('--no-site-links', action='store_true',
                   help='in --node ne mode, do not add intra-site LAN links between NEs of one site')
    p.add_argument('--wired-links', default='auto',
                   help="wired / leased links sidecar (WIRED fix): 'auto' = <insight-dir>/wired_links.csv when present, "
                        "a path, or 'none' for the radio-only graph of cm_link")
    p.add_argument('--topology', help='optional coordinates/topology file (topology.json, JSON map, or CSV)')
    p.add_argument('--core', help='comma list of core gateways (NE ip, NE/site name or node id); '
                                  'default: from --topology, else highest degree per component')
    p.add_argument('--alarm-map', default=str(HERE / 'alarm_type_map.json'))
    p.add_argument('--drop-types', default='', help='comma list of canonical types to leave out of OBS')
    p.add_argument('--debounce-s', type=float, default=0.0,
                   help='drop non-clear alarms that cleared in under this many seconds (default 0 = keep)')
    p.add_argument('--onset-utc', default=None,
                   help='also write the onset-slice contract (alarms in the slice after this UTC time; '
                        'KPIs of the full window), see onset_slice()')
    p.add_argument('--onset-minutes', type=float, default=15.0, help='onset slice length (default 15)')
    p.add_argument('--onset-offset-min', type=float, default=0.0,
                   help='slice start relative to the onset in minutes (default 0; -7.5 = centred on the onset)')
    p.add_argument('--onset-out', default=None,
                   help='output file or directory of the onset-slice contract (needs --onset-utc)')
    p.add_argument('--keep-obsolete', action='store_true',
                   help='keep cm_link records with NMS_PRESENCE_AT_LAST_IMPORT=OBSOLETE')
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    result = build_window(args)
    out = Path(args.out)
    if out.suffix.lower() != '.json':
        out = out / 'algorithm_input.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    result['WINDOW']['protocol'] = 'window'
    out.write_text(json.dumps(result), encoding='utf-8')
    if args.onset_utc and args.onset_out:
        on = pd.Timestamp(args.onset_utc)
        if on.tzinfo is not None:
            on = on.tz_convert('UTC').tz_localize(None)
        oc = onset_slice(result, on, args.onset_minutes, args.onset_offset_min)
        oo = Path(args.onset_out)
        if oo.suffix.lower() != '.json':
            oo = oo / 'algorithm_input.json'
        oo.parent.mkdir(parents=True, exist_ok=True)
        oo.write_text(json.dumps(oc), encoding='utf-8')
        print(f"Wrote {oo} (onset slice {oc['WINDOW']['slice_start_utc']} .. {oc['WINDOW']['slice_end_utc']}, "
              f"symptoms={oc['WINDOW']['symptoms']})")
    w = result['WINDOW']
    print(f'Wrote {out}')
    print(f"  {w['operator']} {w['start_utc']} .. {w['end_utc']} (baseline from {w['baseline_start_utc']})")
    print(f"  nodes={w['nodes']} ({w['node_mode']}, sites by {w['site_key']}: {w['sites']}) "
          f"links={w['links_radio']}+{w['links_lan']}LAN vpns={len(result['SD']['vpns'])} "
          f"cores={w['cores'][:5]}")
    print(f"  symptoms={w['symptoms']} (off-topology {w['symptoms_skipped_offtopology']}) "
          f"types={w['symptom_type_counts']}")
    print(f"  pm_records={w['pm_records']} (unmatched {w['pm_records_unmatched_link']}) "
          f"kpi_nodes={w['kpi_nodes']} events={len(result['KPI_TEMPORAL_EVENTS'])}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
