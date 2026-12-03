#!/usr/bin/env python3
"""Repository paths and sys.path setup.

Repository-root modules (``alg_sfl_based``, ``real_data_adapters``,
``vendor``) are imported by putting the root on ``sys.path``.  Centralized
here so every adapter does it identically.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = REPO_ROOT / 'outputs'
#: Result and model-cache root.
COMPARISON_OUT = OUTPUTS / 'results'

_SEARCH_PATHS = (REPO_ROOT,)


def ensure_paths() -> None:
    """Make repo-root modules importable. Idempotent."""
    for p in _SEARCH_PATHS:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)
