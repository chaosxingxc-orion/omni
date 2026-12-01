# Omni 研究总结

Omni 的目标是提高原始语音到结构化业务答案的准确性，并把系统组织带来的增益与参数学习带来的增益分别测出。SLURP 提供可核验的意图和槽位标签。统一的 openJiuwen 图同时承载固定系统、冻结参数的 TFRL 和 LoRA 系统强化学习。

## 系统设计

```mermaid
flowchart LR
    A["原始音频与冻结供给"] --> P["P · 意图排序"]
    A --> S1["S1 · 槽位类型判断"]
    S1 --> S2["S2 · 槽值抽取"]
    A --> S2
    P --> D["D · 证据汇合与决策"]
    S1 --> D
    S2 --> D
    D --> R["官方 SLU 评分"]
```

P 只排序实际召回候选，召回覆盖与节点排序分别计量。S1 按类型提供显式判决，S2 在实际收到的类型和音频上抽值，证据确实为空时允许返回空。D 使用真实上游证据，按原生输出协议生成意图和槽位。固定节点边界支持局部验收、受控替换以及按录音回放完整请求。 [节点接口与依赖](../decisions/Harness-Offline-Policy/dependencies.md)

## 算法创新

- **把工作流约束带入候选构造。** 在真实输入和原生解析器下枚举有限、合法、互斥的动作。P 的效用反映金标在真实候选中的名次，S1 评价类型集合，S2 评价类型和值，D 和 system 以业务终局计奖。对没有奖励差的输入保留来源和统计，优化使用有可验证信号的输入。 [目标与奖励](../../delivery/system-rl-transition-v1/jev-system-rl/offline-policy-design/harness_objective.py)
- **直接优化可评分动作的概率。** 冻结锚策略用 teacher forcing 给出完整 token 事件的绝对概率。当前策略对同一动作重算可微的绝对概率，按冻结锚的概率加权平均奖励做中心化，直接对候选期望效用求梯度。候选外概率质量进入残余桶，以含残余桶的 KL 约束策略变化。 [目标公式与适用条件](#有限候选策略梯度)
- **按真实依赖传播系统奖励。** 上游动作改变时，依据真实路由重建下游输入。整条终局事件由各步条件概率相乘，计奖限于互斥的完整路径和可核验的失败前缀。D 独立训练固定上游，system 训练联合考虑节点及路径；混编按不同录音归约。 [终局与录音归约](../decisions/Harness-Offline-Policy/global-and-batch.md)
- **分开知识优化和参数优化。** TFRL 允许迭代知识、示例和规则并冻结基模。LoRA 冻结多模态塔及原投影，按目标范围更新适配器。正式采用由独立录音、实际策略身份和固定评分判断。 [逐包训练与采用](../../delivery/system-rl-transition-v1/jev-system-rl/offline-policy-design/finite-run.md)

## 有限候选策略梯度

对一个固定工作流状态，设 $C$ 为互斥的可验证事件集合，$p_0$ 为冻结锚，$p_\theta$ 为训练策略，$r$ 为业务效用。每个事件的绝对概率由完整动作及终止条件对应的 token 概率计算。令 $b=\sum_{a\in C}p_0(a)r(a)/\sum_{a\in C}p_0(a)$，将各事件概率与剩余质量 $1-\sum_{a\in C}p(a)$ 组成 $\tilde p$，优化：

$$
-\sum_{a\in C} p_\theta(a)[r(a)-b] + \beta D_{\mathrm{KL}}(\tilde p_\theta\,\|\,\tilde p_0).
$$

该目标可对可验证候选直接评分，包括冻结策略未随机采中的动作。联合系统在真实条件路径上计算概率，未覆盖的路径留在剩余质量中。锚的已知质量为零时记录覆盖缺口；没有可区分奖励时，候选不提供改进信号。业务收益仍由独立录音上的真实策略判决验收。混编先按同一录音内的节点和有效状态归约，再按不同录音平均，避免多 fold 或较长路径改变录音权重。

## 最终结果

| 结论 | 范围 | 证据 |
| --- | --- | --- |
| A0 系统获得 **+27.6775 个百分点**官方 SLU F1 | 历史 Thinking 同谱系，完整 TEST 13,078 条，Direct **46.5558%**，A0 **74.2334%**。 | [Direct](../../studies/speech-aware-evidence-acquisition/docs/results/direct-fulltest-result.json) · [A0](../../studies/speech-aware-evidence-acquisition/docs/results/a0-fulltest-result.json) |
| P 知识库 v2 动态 Top‑5 命中 **106,018/107,060（99.0267%）** | 约定的有效 TRAIN 召回人口。 | [召回与训练名单](https://github.com/chaosxingxc-orion/omni/blob/e36e1a81b22f36cc7b9d76713d87fdb9cf7bd32b/docs/system-rl-baseline-status.md) |
| 强化后的 P（step 93）完成官方 TEST **13,078/13,078** | P@1 **80.85%**，P@3 **90.07%**，未通过覆盖保护项，维持原策略。双 TP4 已测连续 24 个整块，共 **6,144** 条，含评分 **1.301 条/秒**。 | [终态发布记录](../operations/p-rollout-inference-performance.md) |
| 直接策略梯度完成实卡有界更新 | 八卡 P/S1/S2 混编连续 **3** 次；D 和 system 各 **1** 次并独立归档恢复点。 | [实卡验收与边界](https://github.com/chaosxingxc-orion/omni/blob/e36e1a81b22f36cc7b9d76713d87fdb9cf7bd32b/docs/system-rl-baseline-status.md#2026-12-01omni-dag-直接-pg-实卡验收) |

强化后的 S1（step 100）已停止评测，尚无全量成绩。Instruct 三臂端到端评测、正式 system RL 多代采用和完整业务收益仍待验收。

## 后续实验口径

官方 TRAIN **119,881** 条用于构造训练人口，包括真实 50,628 条、合成 69,253 条。完整 DEV **8,690** 条用于选模；冻结后在相同的官方 TEST **13,078** 条录音及评分器上比较 A（同 Instruct 基座直出）、B（冻结系统）和 C（系统加 DEV 选定的 RL LoRA）。报告 B−A、C−B、C−A，连同有效回答率、意图、联合指标和成本。未决录音留在分母，节点指标注明节点及策略版本。 [资产来源](../datasets.lock.json) · [复现与验收](../engineering/Reproduction.md)
