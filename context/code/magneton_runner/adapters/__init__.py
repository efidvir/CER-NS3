"""Built-in algorithm adapters.

Every module here is imported at discovery time, so a module that defines a
``@register``-decorated :class:`~magneton_runner.base.RCAAlgorithm` subclass
becomes available with no further wiring.
"""
