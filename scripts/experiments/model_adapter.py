#!/usr/bin/env python3
"""Inspect a model adapter, and check it against the checkpoint it describes.

Two questions this answers, both before a run exists:

    model_adapter.py list
    model_adapter.py describe qwen3-omni-30b-a3b-instruct [--params '{"k": 1}']
    model_adapter.py check qwen3-omni-30b-a3b-instruct --checkpoint DIR

``describe`` prints the canonical export and its digest -- the exact bytes
``config.py`` freezes, so two machines can compare adapters by diffing output.

``check`` reads the checkpoint's own ``config.json`` and weight index and reports
every declared fact they contradict.  It only claims what those two files can
prove; a fact they cannot show is reported as unchecked rather than assumed
correct.  Exit code is nonzero when anything mismatches.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tools.experiments import model_adapters


def emit(value, output=None):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


def thinker_text(config):
    """The thinker's text config -- the submodel the training worker actually loads."""
    thinker = config.get("thinker_config") if isinstance(config.get("thinker_config"), dict) else config
    return thinker.get("text_config") if isinstance(thinker.get("text_config"), dict) else thinker


def text_layers(config):
    """Decoder depth as the checkpoint states it."""
    depth = thinker_text(config).get("num_hidden_layers")
    return depth if type(depth) is int else None


def text_vocab(config):
    """The text vocabulary.  Talker and code-predictor declare smaller ones."""
    value = thinker_text(config).get("vocab_size")
    return value if type(value) is int else None


def mrope_section(config):
    sections = set()

    def collect(node):
        if isinstance(node, dict):
            scaling = node.get("rope_scaling")
            if isinstance(scaling, dict) and isinstance(scaling.get("mrope_section"), list):
                sections.add(tuple(scaling["mrope_section"]))
            for value in node.values():
                collect(value)
    collect(config)
    return [list(v) for v in sorted(sections)]


def check(adapter, checkpoint):
    root = Path(checkpoint)
    config = json.loads((root / "config.json").read_text(encoding="utf-8"))
    index_path = root / "model.safetensors.index.json"
    index = (json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else None)
    checks, mismatches = [], []

    def compare(name, declared, observed):
        ok = observed is not None and declared == observed
        checks.append({"fact": name, "declared": declared, "observed": observed, "ok": ok})
        if not ok:
            mismatches.append(name)

    architectures = config.get("architectures")
    compare("identity.architecture", adapter.identity["architecture"],
            architectures[0] if isinstance(architectures, list) and architectures else None)
    compare("identity.model_type", adapter.identity["model_type"], config.get("model_type"))
    compare("vocab_size", adapter.vocab_size, text_vocab(config))
    compare("checkpointable_layers.count", adapter.checkpointable_layers["count"], text_layers(config))
    sections = mrope_section(config)
    compare("forward_contract.mrope_section", adapter.forward_contract["mrope_section"],
            sections[0] if len(sections) == 1 else sections)

    if index is None:
        checks.append({"fact": "weight index", "declared": "present",
                       "observed": None, "ok": False})
        mismatches.append("weight index")
    else:
        modules = {key[:-len(".weight")] for key in index["weight_map"] if key.endswith(".weight")}
        for prefix in adapter.frozen_modules:
            present = any(module == prefix or module.startswith(prefix + ".") for module in modules)
            checks.append({"fact": f"frozen_modules[{prefix}]", "declared": True,
                           "observed": present, "ok": present})
            if not present:
                mismatches.append(f"frozen_modules[{prefix}]")
        # LoRA patterns address the loaded submodel, so the checkpoint's prefix for it
        # is stripped first; otherwise a pattern that is right at runtime matches zero
        # checkpoint tensors and the check would report a false failure.
        prefix = adapter.identity["trainable_prefix"] + "."
        loaded = {module[len(prefix):] for module in modules if module.startswith(prefix)}
        counted = sorted({re.sub(r"\.\d+\.", ".N.", module) for module in loaded
                          if any(re.fullmatch(p, module) for p in adapter.lora_targets["include"])})
        excluded = [module for module in counted
                    if any(re.fullmatch(p, module) for p in adapter.lora_targets["exclude"])]
        checks.append({"fact": "lora_targets.match", "declared": True, "observed": bool(counted),
                       "ok": bool(counted), "detail": counted})
        checks.append({"fact": "lora_targets.excluded", "declared": True, "observed": not excluded,
                       "ok": not excluded, "detail": excluded})
        if not counted:
            mismatches.append("lora_targets.match")
        if excluded:
            mismatches.append("lora_targets.excluded")
    # The processor class and the serving identity are runtime names, not checkpoint
    # facts; saying so is more useful than a green tick that proves nothing.
    for name in ("processor", "serving", "load_trainable"):
        checks.append({"fact": name, "declared": True, "observed": None, "ok": None,
                       "detail": "runtime fact; not derivable from checkpoint files"})
    return {"schema_version": 1, "adapter": adapter.name, "checkpoint": str(root),
            "checks": checks, "mismatches": mismatches, "ok": not mismatches}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("list", "describe", "check"))
    parser.add_argument("name", nargs="?")
    parser.add_argument("--params", default="{}", help="declared component parameters (JSON object)")
    parser.add_argument("--checkpoint", help="local checkpoint directory for 'check'")
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            emit({"registered": model_adapters.registered(), "schema_version": 1}, args.output)
            return 0
        if not args.name:
            parser.error(f"{args.command} needs a model adapter id")
        params = json.loads(args.params)
        if not isinstance(params, dict):
            parser.error("--params must be a JSON object")
        if args.command == "describe":
            emit({"schema_version": 1, **model_adapters.describe(args.name, params)}, args.output)
            return 0
        if not args.checkpoint:
            parser.error("check needs --checkpoint DIR")
        adapter = model_adapters.resolve(args.name)
        adapter.resolve(params)
        report = check(adapter, args.checkpoint)
        emit(report, args.output)
        return 0 if report["ok"] else 1
    except (model_adapters.AdapterError, OSError, ValueError) as error:
        emit({"error": str(error), "state": "REJECTED"}, args.output)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
