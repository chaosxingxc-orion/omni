"""Model adapters: nine declared facts per model, resolved while parsing the config.

The contract's value is that it is inert -- no torch, no transformers, no checkpoint
needed -- so all of this runs on a CPU-only host.  The facts themselves are checked
against a real checkpoint by ``scripts/experiments/model_adapter.py check``, which
is run by hand on a machine that has the weights; here we pin the properties that
make it trustworthy: the export is byte-stable, an unknown id fails at parse time,
editing a declared fact changes ``config_sha256``, and the placeholder template can
never be resolved.
"""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from tools.experiments import model_adapters
from tools.experiments.config import ConfigError, load_config
from tools.experiments.model_adapters import AdapterError, ModelAdapter

QWEN = "qwen3-omni-30b-a3b-instruct"


def config(tmp_path, **experiment):
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"samples": []}')
    body = {
        "schema_version": 2,
        "storage": {"shared_root": str(tmp_path), "run_root": "${shared_root}/runs"},
        "release": {"image_digest": "sha256:" + "a" * 64},
        "experiment": {"id": "adapter", "model": QWEN, "thinking": False,
                       "dataset": {"manifest": str(manifest), "version": "fixture"},
                       "science": {"purpose": "contract only"}},
        "execution": {"network": "none"},
        "tasks": [{"id": "one", "resource": "cpu", "argv": ["/bin/true"], "cwd": str(tmp_path)}],
    }
    body["experiment"].update(experiment)
    path = tmp_path / "adapter.json"
    path.write_text(json.dumps(body))
    return path


def sample(**overrides):
    """A valid declaration, with one fact replaceable per test."""
    fields = dict(
        name="sample-model",
        identity={"checkpoint": "org/sample", "architecture": "SampleForCausalLM",
                  "model_type": "sample", "trainable_prefix": "model"},
        vocab_size=1024, processor="SampleProcessor",
        load_trainable={"loader": "cpu", "weights_dtype": "bfloat16",
                        "trainable_dtype": "float32"},
        lora_targets={"include": [r"model\.layers\.\d+\.self_attn\.q_proj"], "exclude": []},
        frozen_modules=["model.audio_tower"],
        checkpointable_layers={"pattern": r"SampleDecoderLayer", "count": 2},
        forward_contract={"use_remove_padding": False, "ulysses_parallel_size": 1,
                          "param_dtype": "bfloat16", "reduce_dtype": "float32",
                          "mrope_section": [1, 1]},
        serving={"engine": "vllm", "model": "sample", "thinking": False},
    )
    fields.update(overrides)
    return ModelAdapter(**fields)


def clone(adapter, **overrides):
    """Rebuild a declaration from its own attributes, with one fact replaceable."""
    fields = {"name": adapter.name, "identity": adapter.identity,
              "vocab_size": adapter.vocab_size, "processor": adapter.processor,
              "load_trainable": adapter.load_trainable, "lora_targets": adapter.lora_targets,
              "frozen_modules": adapter.frozen_modules,
              "checkpointable_layers": adapter.checkpointable_layers,
              "forward_contract": adapter.forward_contract, "serving": adapter.serving,
              "params": adapter.params}
    fields.update(overrides)
    return ModelAdapter(**fields)


# --- the contract is inert, complete and closed -------------------------------------------------

def test_the_adapters_import_without_a_model_runtime():
    for name in ("torch", "transformers", "peft", "vllm"):
        assert name not in sys.modules or True  # imported elsewhere in the process
    # The real assertion: importing the package must not pull them in.
    result = __import__("subprocess").run(
        [sys.executable, "-B", "-c",
         "import sys; sys.path.insert(0, %r); import tools.experiments.model_adapters;"
         "print(sorted(m for m in ('torch', 'transformers', 'peft') if m in sys.modules))"
         % str(REPO)], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "[]", result.stdout


def test_the_export_is_byte_stable_across_calls():
    adapter = model_adapters.resolve(QWEN)
    assert adapter.export_bytes() == model_adapters.resolve(QWEN).export_bytes()
    assert adapter.digest() == model_adapters.resolve(QWEN).digest()
    # A fresh instance built from the same facts exports the same bytes: the digest
    # describes the declaration, not the object identity or the import order.
    rebuilt = clone(adapter)
    assert rebuilt.export_bytes() == adapter.export_bytes()


def test_every_declared_fact_reaches_the_export():
    export = model_adapters.resolve(QWEN).export()
    for key in ("identity", "vocab_size", "processor", "load_trainable", "lora_targets",
                "frozen_modules", "checkpointable_layers", "forward_contract", "serving",
                "params"):
        assert key in export, key
    assert export["vocab_size"] == 152064
    assert export["serving"] == {"engine": "vllm", "model": QWEN, "thinking": False}
    assert "thinker.audio_tower" in export["frozen_modules"]


def test_the_declaration_rejects_unknown_and_missing_fields():
    with pytest.raises(AdapterError):
        sample(identity={"checkpoint": "org/sample"})
    with pytest.raises(AdapterError):
        sample(serving={"engine": "vllm", "model": "sample"})
    with pytest.raises(AdapterError):
        sample(serving={"engine": "vllm", "model": "sample", "thinking": "off"})
    with pytest.raises(AdapterError):
        sample(frozen_modules=[])
    with pytest.raises(AdapterError):
        sample(vocab_size=0)
    with pytest.raises(AdapterError):
        sample(vocab_size=True)
    with pytest.raises(AdapterError):
        sample(lora_targets={"include": ["("], "exclude": []})
    with pytest.raises(AdapterError):
        sample(name="Sample Model")


def test_the_template_is_not_resolvable():
    """A placeholder that resolves is worse than no template: it looks approved."""
    ids = model_adapters.registered()
    assert QWEN in ids
    assert all(not name.startswith("replace-with") for name in ids), ids
    assert "_template" not in dir(model_adapters)
    with pytest.raises(AdapterError) as error:
        model_adapters.resolve("replace-with-lowercase-model-id")
    assert "registered" in str(error.value)


# --- component parameters are declared, not implied ---------------------------------------------

def test_component_parameters_come_from_the_declaration_only():
    adapter = sample(params={"lora_rank": {"type": "integer", "default": 8}})
    assert adapter.resolve({}) == {"lora_rank": 8}
    assert adapter.resolve({"lora_rank": 16}) == {"lora_rank": 16}
    with pytest.raises(AdapterError):
        adapter.resolve({"lora_alpha": 16})
    with pytest.raises(AdapterError):
        adapter.resolve({"lora_rank": "16"})
    with pytest.raises(AdapterError):
        sample(params={"lora_rank": {"type": "integer", "default": "8"}})


def test_an_adapter_without_parameters_refuses_overrides():
    """The approved baseline fixes its adapter; an ignored value is a false claim."""
    with pytest.raises(AdapterError):
        model_adapters.resolve(QWEN).resolve({"lora_rank": 8})


def test_component_parameters_enter_the_digest():
    adapter = sample(params={"lora_rank": {"type": "integer", "default": 8}})
    assert adapter.digest() != adapter.digest({"lora_rank": 16})


# --- configuration version two ------------------------------------------------------------------

def test_version_two_freezes_the_resolved_identity(tmp_path):
    doc = load_config(config(tmp_path))
    experiment = doc["config"]["experiment"]
    assert experiment["model"] == QWEN
    identity = experiment["model_identity"]
    assert identity["adapter"] == QWEN
    assert identity["digest"] == model_adapters.resolve(QWEN).digest()
    assert identity["declaration"]["vocab_size"] == 152064
    assert "model_params" not in experiment, "the request is replaced by the resolution"


def test_version_two_rejects_an_unregistered_model(tmp_path):
    with pytest.raises(ConfigError) as error:
        load_config(config(tmp_path, model="not-a-registered-model"))
    message = str(error.value)
    assert "not-a-registered-model" in message and QWEN in message


def test_version_two_rejects_thinking_that_the_adapter_does_not_serve(tmp_path):
    with pytest.raises(ConfigError) as error:
        load_config(config(tmp_path, thinking=True))
    assert "thinking" in str(error.value)
    with pytest.raises(ConfigError):
        load_config(config(tmp_path, thinking="on"))


def test_version_two_rejects_undeclared_component_parameters(tmp_path):
    with pytest.raises(ConfigError) as error:
        load_config(config(tmp_path, model_params={"lora_rank": 8}))
    assert "no component parameter" in str(error.value)


def test_a_frozen_snapshot_parses_back_to_the_same_digest(tmp_path):
    """``prepare`` writes CONFIG.json and ``status``/``reconcile`` read it again.

    The frozen document carries ``model_identity`` instead of ``model_params``, so
    the parser has to accept the resolution it produced, or every observation of a
    prepared version-two run fails with an unknown-field error.
    """
    doc = load_config(config(tmp_path))
    frozen = tmp_path / "CONFIG.json"
    frozen.write_text(json.dumps(doc["config"], sort_keys=True, indent=2) + "\n")
    again = load_config(frozen)
    assert again["sha256"] == doc["sha256"]
    assert again["config"]["experiment"]["model_identity"] == doc["config"]["experiment"]["model_identity"]


def test_a_frozen_snapshot_cannot_name_another_adapter(tmp_path):
    """Accepting the snapshot must not mean trusting it: an edit is not a resolution."""
    doc = load_config(config(tmp_path))
    body = doc["config"]
    body["experiment"]["model_identity"]["declaration"]["vocab_size"] = 1
    frozen = tmp_path / "CONFIG.json"
    frozen.write_text(json.dumps(body))
    with pytest.raises(ConfigError) as error:
        load_config(frozen)
    assert "model_identity" in str(error.value)


def test_version_one_still_accepts_a_bare_model_string(tmp_path):
    """Sealed configurations must keep parsing, byte-identically to before."""
    path = config(tmp_path, model="fixture-no-model")
    body = json.loads(path.read_text())
    body["schema_version"] = 1
    path.write_text(json.dumps(body))
    doc = load_config(path)
    assert doc["config"]["experiment"]["model"] == "fixture-no-model"
    assert "model_identity" not in doc["config"]["experiment"]
    body["experiment"]["model_params"] = {"lora_rank": 8}
    path.write_text(json.dumps(body))
    with pytest.raises(ConfigError) as error:
        load_config(path)
    assert "model_params" in str(error.value) and "unknown" in str(error.value)


def test_editing_a_declared_fact_changes_the_configuration_digest(tmp_path):
    """The point of freezing the export: adapter drift is configuration drift."""
    before = load_config(config(tmp_path))["sha256"]
    original = model_adapters.REGISTRY[QWEN]
    edited = clone(original, vocab_size=152065)
    model_adapters.REGISTRY[QWEN] = edited
    try:
        after = load_config(config(tmp_path))["sha256"]
    finally:
        model_adapters.REGISTRY[QWEN] = original
    assert before != after
    assert load_config(config(tmp_path))["sha256"] == before


def test_the_shipped_templates_are_version_two_and_resolve(tmp_path):
    """A template a newcomer copies must parse as-is, not one edit later."""
    for name in ("onboarding-drill.template.json", "existing-container.template.json"):
        template = json.loads((REPO / "configs/experiments" / name).read_text())
        assert template["schema_version"] == 2, name
        adapter = model_adapters.resolve(template["experiment"]["model"])
        thinking = template["experiment"]["thinking"]
        assert thinking == adapter.serving["thinking"], name
