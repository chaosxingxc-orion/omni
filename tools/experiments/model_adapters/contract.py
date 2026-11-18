"""Declarative model capability contract: nine facts, no execution.

The base already names its datasets, algorithms and scoring by configuration.  What
still named a model were literals inside training code: the vocabulary size, the
LoRA target pattern, the frozen towers, the decoder layer class and count, the
processor class, and the serving identity.  An adapter states those facts once per
model; ``config.py`` resolves it while parsing, so an unknown model id fails before
any run directory is written.

Declaring is deliberately inert.  Nothing here imports torch, transformers or a
model runtime, so the contract is testable on a CPU-only host, and its export can
be frozen into ``config_sha256``.  Editing any declared fact changes the export,
the digest, and therefore the configuration digest: a prepared run cannot silently
reuse a different adapter, which is the same rule that already refuses a changed
configuration.

The field shapes are closed on purpose.  When a second model needs a fact this
contract has no field for, add the field here with a test instead of smuggling it
through an existing one -- a field that means two things makes two experiments
look identical.
"""
from __future__ import annotations

import copy
import re

from ..config import canonical, digest


class AdapterError(ValueError):
    """A model adapter declaration is incomplete, contradictory, or unknown."""


NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,95}\Z")
MODULE = re.compile(r"[A-Za-z0-9_.]+\Z")
KINDS = {"string": lambda v: isinstance(v, str) and bool(v),
         "integer": lambda v: type(v) is int,
         "number": lambda v: type(v) in (int, float),
         "boolean": lambda v: type(v) is bool}


def _text(value, label):
    if not isinstance(value, str) or not value or "\0" in value:
        raise AdapterError(f"{label}: expected nonempty string")
    return value


def _object(value, label, required, optional=()):
    if not isinstance(value, dict):
        raise AdapterError(f"{label}: expected object")
    missing, extra = set(required) - value.keys(), value.keys() - set(required) - set(optional)
    if missing or extra:
        raise AdapterError(f"{label}: missing={sorted(missing)}, unknown={sorted(extra)}")
    return value


def _positive(value, label):
    if type(value) is not int or value <= 0:
        raise AdapterError(f"{label}: expected positive integer")
    return value


def _strings(value, label, allow_empty=False):
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v for v in value):
        raise AdapterError(f"{label}: expected list of nonempty strings")
    if not value and not allow_empty:
        raise AdapterError(f"{label}: expected at least one entry")
    return list(value)


def _patterns(value, label):
    for pattern in value:
        try:
            re.compile(pattern)
        except re.error as error:
            raise AdapterError(f"{label}: invalid regular expression {pattern!r}: {error}") from error
    return list(value)


class ModelAdapter:
    """One model's nine declared capabilities.

    Construction validates; it never loads a checkpoint.  :meth:`export` is the
    canonical, byte-stable description that ``config.py`` freezes, and
    ``scripts/experiments/model_adapter.py check`` is the command that compares a
    declaration against the weights it claims to describe.
    """

    def __init__(self, *, name, identity, vocab_size, processor, load_trainable,
                 lora_targets, frozen_modules, checkpointable_layers,
                 forward_contract, serving, params=None):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise AdapterError(f"model adapter name: expected lowercase identifier, got {name!r}")
        self.name = name
        identity = _object(identity, f"{name}.identity",
                           {"checkpoint", "architecture", "model_type", "trainable_prefix"})
        self.identity = {key: _text(identity[key], f"{name}.identity.{key}")
                         for key in ("checkpoint", "architecture", "model_type", "trainable_prefix")}
        self.vocab_size = _positive(vocab_size, f"{name}.vocab_size")
        self.processor = _text(processor, f"{name}.processor")
        load = _object(load_trainable, f"{name}.load_trainable",
                       {"loader", "weights_dtype", "trainable_dtype"})
        self.load_trainable = {key: _text(load[key], f"{name}.load_trainable.{key}")
                               for key in ("loader", "weights_dtype", "trainable_dtype")}
        targets = _object(lora_targets, f"{name}.lora_targets", {"include", "exclude"})
        self.lora_targets = {
            "include": _patterns(_strings(targets["include"], f"{name}.lora_targets.include"),
                                 f"{name}.lora_targets.include"),
            "exclude": _patterns(_strings(targets["exclude"], f"{name}.lora_targets.exclude",
                                          allow_empty=True), f"{name}.lora_targets.exclude")}
        frozen = _strings(frozen_modules, f"{name}.frozen_modules")
        for module in frozen:
            if not MODULE.fullmatch(module):
                raise AdapterError(f"{name}.frozen_modules: invalid module prefix {module!r}")
        self.frozen_modules = frozen
        layers = _object(checkpointable_layers, f"{name}.checkpointable_layers", {"pattern", "count"})
        self.checkpointable_layers = {
            "pattern": _patterns([_text(layers["pattern"], f"{name}.checkpointable_layers.pattern")],
                                 f"{name}.checkpointable_layers")[0],
            "count": _positive(layers["count"], f"{name}.checkpointable_layers.count")}
        forward = _object(forward_contract, f"{name}.forward_contract",
                          {"use_remove_padding", "ulysses_parallel_size", "param_dtype",
                           "reduce_dtype", "mrope_section"})
        if type(forward["use_remove_padding"]) is not bool:
            raise AdapterError(f"{name}.forward_contract.use_remove_padding: expected boolean")
        section = forward["mrope_section"]
        if (not isinstance(section, (list, tuple)) or not all(type(v) is int and v > 0 for v in section)):
            raise AdapterError(f"{name}.forward_contract.mrope_section: expected positive integers")
        self.forward_contract = {
            "use_remove_padding": forward["use_remove_padding"],
            "ulysses_parallel_size": _positive(forward["ulysses_parallel_size"],
                                               f"{name}.forward_contract.ulysses_parallel_size"),
            "param_dtype": _text(forward["param_dtype"], f"{name}.forward_contract.param_dtype"),
            "reduce_dtype": _text(forward["reduce_dtype"], f"{name}.forward_contract.reduce_dtype"),
            "mrope_section": list(section)}
        serving = _object(serving, f"{name}.serving", {"engine", "model", "thinking"})
        if type(serving["thinking"]) is not bool:
            raise AdapterError(f"{name}.serving.thinking: expected boolean")
        self.serving = {"engine": _text(serving["engine"], f"{name}.serving.engine"),
                        "model": _text(serving["model"], f"{name}.serving.model"),
                        "thinking": serving["thinking"]}
        self.params = self._declare(params)

    def _declare(self, params):
        if params is None:
            return {}
        if not isinstance(params, dict):
            raise AdapterError(f"{self.name}.params: expected object")
        declared = {}
        for key, spec in params.items():
            if not isinstance(key, str) or not NAME.fullmatch(key):
                raise AdapterError(f"{self.name}.params: invalid component name {key!r}")
            spec = _object(spec, f"{self.name}.params.{key}", {"type", "default"})
            kind = spec["type"]
            if kind not in KINDS:
                raise AdapterError(f"{self.name}.params.{key}.type: expected one of {sorted(KINDS)}")
            if not KINDS[kind](spec["default"]):
                raise AdapterError(f"{self.name}.params.{key}.default: expected {kind}")
            declared[key] = {"type": kind, "default": spec["default"]}
        return declared

    def resolve(self, values=None):
        """Named component parameters with their declared defaults filled in.

        An adapter that declares no parameter rejects every value rather than
        accepting and ignoring one: the approved baseline fixes its adapter exactly,
        so a per-experiment override would be a claim the run does not honour.
        """
        values = {} if values is None else values
        if not isinstance(values, dict):
            raise AdapterError(f"{self.name}: model_params must be an object")
        unknown = sorted(set(values) - set(self.params))
        if unknown:
            raise AdapterError(f"{self.name}: no component parameter named {unknown}; "
                               f"declared: {sorted(self.params)}")
        resolved = {}
        for key in sorted(self.params):
            value = values.get(key, self.params[key]["default"])
            if not KINDS[self.params[key]["type"]](value):
                raise AdapterError(f"{self.name}.model_params.{key}: "
                                   f"expected {self.params[key]['type']}")
            resolved[key] = value
        return resolved

    def export(self, params=None):
        """The canonical description; ``params`` may only name declared components."""
        return {"adapter": self.name, "identity": dict(self.identity),
                "vocab_size": self.vocab_size, "processor": self.processor,
                "load_trainable": dict(self.load_trainable),
                "lora_targets": copy.deepcopy(self.lora_targets),
                "frozen_modules": list(self.frozen_modules),
                "checkpointable_layers": dict(self.checkpointable_layers),
                "forward_contract": copy.deepcopy(self.forward_contract),
                "serving": dict(self.serving), "params": self.resolve(params)}

    def export_bytes(self, params=None):
        return canonical(self.export(params))

    def digest(self, params=None):
        return digest(self.export(params))
