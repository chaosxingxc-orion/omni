"""Registered model adapters, keyed by the id an experiment writes in ``experiment.model``.

Resolution is an explicit table rather than a scan of this directory: a scan would
make every importable module an adapter, including ``_template.py``, whose
placeholders are not facts.  Adding a model is a one-line edit here plus a test,
which is also the moment a reviewer sees a new model enter the base.
"""
from __future__ import annotations

from .contract import AdapterError, ModelAdapter
from .qwen3_omni import ADAPTER as QWEN3_OMNI

REGISTRY = {adapter.name: adapter for adapter in (QWEN3_OMNI,)}


def registered():
    """Adapter ids in a stable order, for error messages and CLI listings."""
    return sorted(REGISTRY)


def resolve(name):
    """The adapter an experiment's ``experiment.model`` names, or ``AdapterError``.

    The message lists what is registered: an unknown id is almost always a typo or
    a model that was never declared, and both are fixed by reading one line.
    """
    if not isinstance(name, str) or name not in REGISTRY:
        raise AdapterError(f"unknown model adapter {name!r}; registered: {registered()}")
    return REGISTRY[name]


def describe(name, params=None):
    """The canonical export plus its digest -- what ``config.py`` freezes."""
    adapter = resolve(name)
    export = adapter.export(params)
    return {"name": adapter.name, "digest": adapter.digest(params), "adapter": export}


__all__ = ["AdapterError", "ModelAdapter", "REGISTRY", "registered", "resolve", "describe"]