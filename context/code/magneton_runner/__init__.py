"""Runner for the Magneton fault-localisation algorithm.

Reads ``algorithm_input.json`` cases, runs a registered algorithm and writes
the common result files; see ``magneton_runner/registry.py`` for how to add
an algorithm.
"""
from __future__ import annotations

from .base import Case, RCAAlgorithm
from .registry import available, build, get, register
from .schema import AlgorithmResult, Candidate, Diagnosis, read_result

__all__ = ['Case', 'RCAAlgorithm', 'AlgorithmResult', 'Candidate', 'Diagnosis',
           'read_result', 'register', 'get', 'build', 'available']
__version__ = '0.1.0'
