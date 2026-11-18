"""Copy-me template for a second model.  It is deliberately not registered.

The registry in ``__init__.py`` is an explicit tuple, not a directory scan, so a
typo can never select a half-filled placeholder.  To add a model:

1. copy this file to ``<vendor>_<model>.py`` in this directory;
2. replace every ``REPLACE_WITH_*`` with what the checkpoint's own ``config.json``
   and weight index say -- never with what a paper or a service name implies;
3. add the module's ``ADAPTER`` to ``REGISTRY`` in ``__init__.py``;
4. run ``python3 scripts/experiments/model_adapter.py describe <name>`` and read
   the export, then ``... check --checkpoint DIR`` against a local copy of the
   weights;
5. add the name to ``tests/experiments/test_model_adapters.py``.

``params`` exists for component parameters an experiment may legitimately vary.
An adapter that declares none rejects every override instead of accepting and
ignoring it: a frozen parameter that the run does not honour is worse than a
missing one.  Declare only what the executing code actually reads.

The ``REPLACE_WITH_`` prefix is the repository's long-standing placeholder marker.
This module is never imported by the base, so its placeholder values cannot reach
a configuration digest.
"""
from .contract import ModelAdapter

ADAPTER = ModelAdapter(
    name="replace-with-lowercase-model-id",
    identity={"checkpoint": "REPLACE_WITH_HF_CHECKPOINT",
              "architecture": "REPLACE_WITH_ARCHITECTURE_CLASS",
              "model_type": "REPLACE_WITH_MODEL_TYPE"},
    vocab_size=1,
    processor="REPLACE_WITH_PROCESSOR_CLASS",
    load_trainable={"loader": "REPLACE_WITH_LOADER", "weights_dtype": "REPLACE_WITH_DTYPE",
                    "trainable_dtype": "REPLACE_WITH_DTYPE"},
    lora_targets={"include": [r"REPLACE_WITH_TARGET_REGEX"],
                  "exclude": [r"REPLACE_WITH_EXCLUDE_REGEX"]},
    frozen_modules=["REPLACE_WITH_MODULE_PREFIX"],
    checkpointable_layers={"pattern": r"REPLACE_WITH_DECODER_LAYER_CLASS", "count": 1},
    forward_contract={"use_remove_padding": False, "ulysses_parallel_size": 1,
                      "param_dtype": "REPLACE_WITH_DTYPE", "reduce_dtype": "REPLACE_WITH_DTYPE",
                      "mrope_section": [1]},
    serving={"engine": "REPLACE_WITH_ENGINE", "model": "REPLACE_WITH_SERVED_NAME",
             "thinking": False},
    params={"REPLACE_WITH_PARAMETER": {"type": "integer", "default": 1}},
)
