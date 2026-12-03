#!/usr/bin/env python3
"""Magneton adapter + the translator's extra modelled symptom types.

``magneton_runner/adapters/magneton.py`` builds its ``SymptomModel`` from
``magneton_runner/symptom_model.json`` and has no option for an extra vocabulary.
The runner package is not edited (component C rule), so this loose-file
adapter subclasses it and merges ``symptom_model_extra.json`` into the model
after construction.  Everything else -- spectrum, conflicts, hitting sets,
ranking, variants and ``--set`` options -- is the stock adapter.

Use it through the runner's loose-file form (run from the repo root)::

    python -m magneton_runner.run \
        --algorithm unified_sim/translate/magneton_insight.py:MagnetonInsight \
        --cases <dir-with-algorithm_input.json> --out <results dir> \
        --set conflict_gate=threshold --set tau=0.5

Extra option: ``--set symptom_model_extra=<path>`` (default: the JSON next to
this file).  The stock ``--algorithm magneton`` also loads the translator's
output; it only counts the extra types as ``unmodelled`` (no error), which is
the difference this adapter removes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from magneton_runner.adapters.magneton import Magneton  # noqa: E402

DEFAULT_EXTRA = _HERE / 'symptom_model_extra.json'


def merge_extra(symptom_model, extra_path: str | Path = DEFAULT_EXTRA) -> list[str]:
    """Add the extra entries to a ``magneton_runner.symptom_model.SymptomModel`` in place.

    Existing entries win (the shared vocabulary is never overridden).  Returns
    the types actually added.
    """
    extra = json.loads(Path(extra_path).read_text(encoding='utf-8'))
    added = []
    for e in extra.get('modelled_symptoms', []):
        t = str(e['type']).strip().lower()
        if t not in symptom_model.entries:
            symptom_model.entries[t] = dict(e, type=t)
            added.append(t)
    return added


class MagnetonInsight(Magneton):
    """Magneton (repaired / as-vendored) with the Insight translator's extra symptom types."""

    name = 'magneton-insight'

    def __init__(self, variant: str | None = None, *, symptom_model_extra: str | None = None,
                 **options: Any) -> None:
        super().__init__(variant, **options)
        self.extra_path = Path(symptom_model_extra) if symptom_model_extra else DEFAULT_EXTRA
        self.extra_added = merge_extra(self.symptoms, self.extra_path)
        self.options['symptom_model_extra'] = str(self.extra_path)
