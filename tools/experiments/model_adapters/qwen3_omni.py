"""Qwen3-Omni-30B-A3B-Instruct: the baseline this study already trains and serves.

Every fact below is declared from the checkpoint itself, not from a paper or a
summary: ``config.json`` gives ``architectures``, ``model_type``, the thinker text
``vocab_size`` 152064, 48 decoder layers and ``mrope_section`` [24, 20, 20]; the
weight index gives the module prefixes that stay frozen.  The LoRA scope, frozen
towers and the 48 checkpointed decoder units are the ones the existing DP8 training
worker enforces with a hard ``require``, so an adapter that disagreed with it would
fail at the first optimizer step rather than here.

``scripts/experiments/model_adapter.py check --checkpoint DIR`` re-derives the
checkpoint-side facts from a local copy and reports every mismatch.
"""
from .contract import ModelAdapter

ADAPTER = ModelAdapter(
    name="qwen3-omni-30b-a3b-instruct",
    identity={"checkpoint": "Qwen/Qwen3-Omni-30B-A3B-Instruct",
              "architecture": "Qwen3OmniMoeForConditionalGeneration",
              "model_type": "qwen3_omni_moe",
              # The checkpoint stores thinker, talker and code2wav side by side; the
              # training worker loads only the thinker, so its module names lose this
              # prefix (``model.layers.N...`` rather than ``thinker.model.layers.N...``).
              "trainable_prefix": "thinker"},
    vocab_size=152064,
    processor="Qwen3OmniMoeProcessor",
    # The training worker loads the thinker on rank 0 and materializes meta tensors
    # on its peers, keeping frozen weights in bfloat16 and LoRA masters in float32:
    # one flat parameter may not mix the two dtypes, which is why the masters are
    # separate FSDP units rather than part of the sharded decoder.
    load_trainable={"loader": "cpu_thinker_meta_peers", "weights_dtype": "bfloat16",
                    "trainable_dtype": "float32"},
    lora_targets={"include": [r"model\.layers\.\d+\.self_attn\.(q_proj|k_proj|v_proj|o_proj)"],
                  "exclude": [r".*(audio_tower|visual|projector|merger).*"]},
    frozen_modules=["thinker.audio_tower", "thinker.visual", "talker", "code2wav"],
    checkpointable_layers={"pattern": r"Qwen3OmniMoeThinkerTextDecoderLayer", "count": 48},
    forward_contract={"use_remove_padding": False, "ulysses_parallel_size": 1,
                      "param_dtype": "bfloat16", "reduce_dtype": "float32",
                      "mrope_section": [24, 20, 20]},
    # Identity of the resident service the business path calls.  ``thinking`` is
    # part of the declaration because the baseline is Instruct with thinking OFF;
    # the experiment's own ``experiment.thinking`` is checked against it.
    serving={"engine": "vllm", "model": "qwen3-omni-30b-a3b-instruct", "thinking": False},
)
