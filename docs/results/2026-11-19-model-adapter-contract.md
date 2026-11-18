# ModelAdapter 与 `schema_version: 2`（2026-11-19）

契约与用法见[实验基座 · 模型适配器](../engineering/Experiment-Base.md)。本文件只记录可复现证据与未完成范围。

## 1. 对真实 30B 权重的核对

```bash
python3 scripts/experiments/model_adapter.py check qwen3-omni-30b-a3b-instruct \
  --checkpoint <本地 qwen3-omni-30b-a3b-instruct 目录>
```

- 结果：`ok: true`，`mismatches: []`，墙钟 0.13 s（只读 `config.json` 与 `model.safetensors.index.json`，不加载权重）。
- 逐项：`identity.architecture` = `Qwen3OmniMoeForConditionalGeneration`；`identity.model_type` = `qwen3_omni_moe`；`vocab_size` = 152064（thinker `text_config`，非 talker 3072 / code_predictor 2048）；`checkpointable_layers.count` = 48；`forward_contract.mrope_section` = `[24, 20, 20]`；`frozen_modules` 四项（`thinker.audio_tower`、`thinker.visual`、`talker`、`code2wav`）在权重索引中均存在；LoRA 命中恰为 `model.layers.N.self_attn.{q,k,v,o}_proj`，排除项为空。
- `processor`、`serving`、`load_trainable` 是运行时事实，报告为 `"ok": null` 并注明不可从 checkpoint 文件推导——不用绿勾冒充验证。

第一次运行**失败过**，保留为根因记录：朴素实现把所有 `vocab_size` 展平成 `[2048, 3072, 152064]`，并把 LoRA 正则直接匹配带 `thinker.` 前缀的张量名，命中 0 个模块。修复是把词表/层数限定在 thinker 的 `text_config`，并在匹配前剥掉 `identity["trainable_prefix"]`。所以 `trainable_prefix` 是契约的必需字段，不是可选注释。

## 2. 配置面等价与负例

| 场景 | 结果 |
|---|---|
| v2 正常配置 | 冻结 `experiment.model_identity`（`adapter`/`digest`/`declaration`），`model_params` 被解析结果替换 |
| v1 封存配置 | 仍只要求 `experiment.model` 非空，字节等价；不接受 `model_params` |
| 未注册模型 id | 解析期报错并列出已注册 id |
| `thinking` 与适配器矛盾 | 解析期报错，不静默切换 |
| 对无参数适配器给 `model_params` | 报错 `no component parameter named [...]`，不静默忽略 |
| 改动适配器任一声明事实 | `config_sha256` 改变，已准备实验拒绝复用 |
| 冻结 `CONFIG.json` 回读 | 摘要不变（`status`/`reconcile` 能读自己的快照）；被编辑的快照报 `model_identity` 不一致 |

最后一条是**回归发现的缺陷**：v2 冻结的快照里有 `model_identity`，而解析器原先只允许 `model_params`，于是 `status --from-snapshot` 与 `run` 的 controller 子进程都报 `unknown=['model_identity']`，演练第 6 步（`run and observe`）与最后一步同时失败。修复是：v2 接受 `model_identity` 作为可选输入，但**必须与当前注册表重算结果逐字节相等**——接受快照不等于信任快照。修复后演练 11 步全绿。

## 3. 未完成范围（不冒充完成）

- **分层并行配额未实现**：计划里“组件参数 + 分层并行配额”的后者没有消费者，交一个没人读的字段比缺字段更糟，因此只交付组件参数（`params`）并让无参数适配器拒绝覆盖。
- **第二个模型未接入**：用户暂不指定，只交付 `model_adapters/_template.py`（不注册）与契约；接入验收单独一轮。
- **`implementation/` 字面量未清除**：`worker_dp8.py`、`abi_probe.py`、`diagnostic_index.py` 及 6 处 `152064` 位于 `delivery/system-rl-transition-v1/jev-system-rl/implementation/`，不在本公共仓，迁移是独立后续轮次。因此“取代全部字面量”**尚未发生**；当前状态是契约已就位、可被那些代码引用，但引用本身未做。

## 4. 回归

`python3 -m pytest -q tests/experiments`：**131 passed in 60.01 s**（改前 114 项，新增 17 项适配器测试）；`tests/experiments/test_model_adapters.py` 单独 17 项全过（含“导入适配器不引入 torch/transformers/peft”的子进程断言、导出逐字节稳定、模板不可解析）。`scripts/experiments/check_local_leak.py`：`scanned: 6817`、`violations: []`、`stale_allowlist: []`，新增文件不含本机信息。新人演练 `scripts/experiments/onboarding_drill.py` 11 步全绿（`/tmp/drill-check-2`，保留）。