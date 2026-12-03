#!/usr/bin/env python3
"""Ground truth for scoring. Never reaches an algorithm.

Simulated labels come from the injected-fault spec in each topology's
``manifest.json``, parsed by :func:`parse_ground_truth` below -- one
implementation, so every score reads the spec strings the same way.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .repo import OUTPUTS

P_MATRIX_ROOT = OUTPUTS / 'p_matrix_100'


def parse_ground_truth(failures_arg: str) -> set[int]:
    """Extract affected node IDs from a --failures= string."""
    gt: set[int] = set()
    if not failures_arg:
        return gt
    body = failures_arg.split(":", 1)[-1] if ":" in failures_arg else failures_arg
    # P-14 env:power:1-2-3:60@60
    if failures_arg.startswith("P-14"):
        m = re.search(r":(?:power|weather|fiber):([\d\-]+):", failures_arg)
        if m:
            for part in m.group(1).split("-"):
                if part.isdigit():
                    gt.add(int(part))
            return gt
    # link patterns P-1:1-2:...
    m = re.match(r"^P-\d+:([\d]+)-([\d]+):", failures_arg)
    if m:
        return {int(m.group(1)), int(m.group(2))}
    # node patterns P-2:318:...
    m = re.match(r"^P-\d+:([\d]+):", failures_arg)
    if m:
        return {int(m.group(1))}
    for tok in re.findall(r"\d+", body.split("@")[0].split("|")[0]):
        if tok.isdigit():
            gt.add(int(tok))
    return gt


#: Patterns whose ``--failures`` spec names one physical edge. P-14 is a
#: power/SRLG group written with the same ``a-b`` shape, so it is not in
#: this set: exact-link equality cannot describe it.
_LINK_PATTERNS = {1, 4, 5, 6, 8, 12}
_LINK_SPEC = re.compile(r'^P-\d+:(\d+)-(\d+):')
_NODE_SPEC = re.compile(r'^P-\d+:(\d+):')


def strict_fields(pattern: str, spec: str, nodes: set[int]) -> tuple[frozenset[int], bool]:
    """The exact component set, and whether the strict metric may use it.

    A link spec is the two endpoints of one edge. A node spec is one device.
    ``P-14:power:1-14:...`` names a group, so it stays in the endpoint metric
    and is left out of exact-set aggregates.
    """
    try:
        number = int(str(pattern).split('-')[1])
    except (IndexError, ValueError):
        number = None
    if number == 14 or str(spec).startswith('P-14'):
        return frozenset(int(n) for n in nodes), False
    link = _LINK_SPEC.match(spec or '')
    if link:
        return frozenset({int(link.group(1)), int(link.group(2))}), True
    node = _NODE_SPEC.match(spec or '')
    if node:
        return frozenset({int(node.group(1))}), True
    if len(nodes) == 1:
        return frozenset(int(n) for n in nodes), True
    if len(nodes) == 2 and number in _LINK_PATTERNS:
        return frozenset(int(n) for n in nodes), True
    return frozenset(int(n) for n in nodes), False


@dataclass
class Label:
    """The truth for one case."""

    case_id: str
    #: Node ids considered correct. Link faults label both endpoints; SRLG
    #: patterns label every member, matching the published convention.
    nodes: set[int] = field(default_factory=set)
    #: The raw ``--failures=`` spec, kept so any label question can be
    #: traced back to what the simulator was actually told to break.
    spec: str = ''
    pattern: str = ''
    #: The component set an exact-match diagnosis must equal: one device, or
    #: the two endpoints of one link. Empty when the case has no such set.
    exact: frozenset[int] = field(default_factory=frozenset)
    #: False for group faults (P-14) and incomplete real endpoints. Those
    #: cases stay in the endpoint metric and drop out of strict aggregates.
    strict_applicable: bool = True

    def __bool__(self) -> bool:
        return bool(self.nodes)


def _pattern_from_case_id(case_id: str) -> str:
    """``s001_n1379/P-02`` -> ``P-2`` (manifest keys are unpadded)."""
    tail = case_id.rsplit('/', 1)[-1]
    if tail.startswith('P-'):
        try:
            return f'P-{int(tail.split("-")[1])}'
        except (IndexError, ValueError):
            return tail
    return tail


def sim_labels(slugs: list[str] | None = None) -> dict[str, Label]:
    """Every labelled simulated cell, keyed by the case id ``cases.py`` builds."""
    out: dict[str, Label] = {}
    if not P_MATRIX_ROOT.is_dir():
        return out
    for slug_dir in sorted(P_MATRIX_ROOT.iterdir()):
        manifest = slug_dir / 'manifest.json'
        if not manifest.is_file():
            continue
        if slugs and slug_dir.name not in slugs:
            continue
        failures = json.loads(manifest.read_text(encoding='utf-8')).get('failures') or {}
        for pattern, spec in failures.items():
            try:
                n = int(pattern.split('-')[1])
            except (IndexError, ValueError):
                continue
            case_id = f'{slug_dir.name}/P-{n:02d}'
            nodes = parse_ground_truth(spec)
            exact, applicable = strict_fields(pattern, spec, nodes)
            out[case_id] = Label(case_id=case_id, nodes=nodes, spec=spec,
                                 pattern=pattern, exact=exact,
                                 strict_applicable=applicable)
    return out


def load(path: str | Path) -> dict[str, Label]:
    """Read a labels file written by :func:`dump`."""
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    out: dict[str, Label] = {}
    for k, v in raw.items():
        nodes = set(v['nodes'])
        if 'exact' in v:
            exact = frozenset(int(n) for n in v['exact'])
            applicable = bool(v.get('strict_applicable', True))
        else:
            exact, applicable = strict_fields(v.get('pattern', ''), v.get('spec', ''), nodes)
        out[k] = Label(case_id=k, nodes=nodes, spec=v.get('spec', ''),
                       pattern=v.get('pattern', ''), exact=exact,
                       strict_applicable=applicable)
    return out


def dump(labels: dict[str, Label], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(
        {k: {'nodes': sorted(v.nodes), 'spec': v.spec, 'pattern': v.pattern,
             'exact': sorted(v.exact), 'strict_applicable': v.strict_applicable}
         for k, v in sorted(labels.items())}, indent=1), encoding='utf-8')
    return path
