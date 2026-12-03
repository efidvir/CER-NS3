#!/usr/bin/env python3
"""Algorithm registry.

Three ways to make an algorithm available, in increasing order of
convenience for someone who does not want to touch this package:

1. Drop a module into ``magneton_runner/adapters/`` that defines an
   :class:`~magneton_runner.base.RCAAlgorithm` subclass decorated with
   ``@register``.  It is discovered automatically.
2. Point at any importable module: ``--algorithm mypkg.my_algo:MyAlgo``.
3. Point at a loose file: ``--algorithm C:/work/my_algo.py:MyAlgo``.

Forms 2 and 3 need no edit anywhere in this repository, which is the point:
a new algorithm arrives as a file, not as a patch.
"""
from __future__ import annotations

import importlib
import importlib.util
import pkgutil
import sys
from pathlib import Path
from typing import Any, Callable

from .base import RCAAlgorithm

_REGISTRY: dict[str, type[RCAAlgorithm]] = {}
_DISCOVERED = False


def register(name: str) -> Callable[[type[RCAAlgorithm]], type[RCAAlgorithm]]:
    """Class decorator: make an algorithm available as ``name``."""

    def _wrap(cls: type[RCAAlgorithm]) -> type[RCAAlgorithm]:
        if not issubclass(cls, RCAAlgorithm):
            raise TypeError(f'{cls.__name__} must subclass RCAAlgorithm')
        existing = _REGISTRY.get(name)
        if existing is not None and existing is not cls:
            raise ValueError(f'algorithm name {name!r} already registered by '
                             f'{existing.__module__}.{existing.__name__}')
        cls.name = name
        _REGISTRY[name] = cls
        return cls

    return _wrap


def discover() -> None:
    """Import every module in ``magneton_runner.adapters`` so they self-register."""
    global _DISCOVERED
    if _DISCOVERED:
        return
    _DISCOVERED = True
    from . import adapters
    for mod in pkgutil.iter_modules(adapters.__path__):
        if mod.name.startswith('_'):
            continue
        try:
            importlib.import_module(f'{adapters.__name__}.{mod.name}')
        except ModuleNotFoundError as exc:
            # an adapter with a requirement that is not installed stays out; the others work
            print(f'[registry] adapter {mod.name} left out: {exc}', file=sys.stderr, flush=True)


def available() -> list[str]:
    discover()
    return sorted(_REGISTRY)


def get(name: str) -> type[RCAAlgorithm]:
    """Resolve a registry key, or an external ``module:Class`` / ``path.py:Class``."""
    discover()
    if name in _REGISTRY:
        return _REGISTRY[name]
    if ':' in name:
        return load_external(name)
    raise KeyError(f'unknown algorithm {name!r}; registered: {available()}. '
                   f'For an external algorithm pass "module:Class" or "path/to/file.py:Class".')


def load_external(spec: str) -> type[RCAAlgorithm]:
    """Load an algorithm class from outside this package.

    ``spec`` is ``<module-or-path>:<ClassName>``.  A spec ending in ``.py``
    (or naming an existing file) is loaded from that path; anything else is
    imported normally.  The class need not be decorated with ``@register``.
    """
    target, _, cls_name = spec.rpartition(':')
    if not target or not cls_name:
        raise ValueError(f'bad algorithm spec {spec!r}; expected "module:Class" '
                         f'or "path/to/file.py:Class"')
    path = Path(target)
    if target.endswith('.py') or path.is_file():
        if not path.is_file():
            raise FileNotFoundError(f'no such algorithm file: {path}')
        mod_name = f'_magneton_runner_external_{path.stem}'
        spec_obj = importlib.util.spec_from_file_location(mod_name, path)
        if spec_obj is None or spec_obj.loader is None:
            raise ImportError(f'cannot load {path} as a python module')
        module = importlib.util.module_from_spec(spec_obj)
        sys.modules[mod_name] = module
        spec_obj.loader.exec_module(module)
    else:
        module = importlib.import_module(target)
    try:
        cls = getattr(module, cls_name)
    except AttributeError as exc:
        raise ImportError(f'{target} defines no {cls_name!r}') from exc
    if not (isinstance(cls, type) and issubclass(cls, RCAAlgorithm)):
        raise TypeError(f'{spec}: {cls_name} must subclass magneton_runner.base.RCAAlgorithm')
    if not cls.name:
        cls.name = cls_name.lower()
    return cls


def build(name: str, variant: str | None = None, **options: Any) -> RCAAlgorithm:
    """Instantiate a registered or external algorithm."""
    return get(name)(variant=variant, **options)
