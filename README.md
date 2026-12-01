# Omni：从原始语音理解到系统强化学习

Omni 研究如何让模型从原始语音提取可核验的证据，并在提升整套系统的同时，知道改动来自知识供给、节点决策还是参数学习。研究以 SLURP 为基准，用 openJiuwen 编排工作流。当前业务基座为 **Qwen3-Omni-30B-A3B-Instruct，thinking OFF**。

- **证据先于决策。** P 在实际检索到的候选中排序意图；S1 独立判断槽位类型，S2 按实际类型和音频抽取值，D 汇合真实上游证据。
- **用有限可验动作做系统学习。** 直接对完整 token 事件的绝对概率求梯度，保留未枚举概率。上游动作改变时，沿真实路由重建下游输入与终局奖励。
- **统一工程从实验走到采用。** 由配置选择节点或系统目标。固定入口负责逐包生产和训练、断点恢复、独立归档、评测与策略采用。

已验收的结果包括：历史 Thinking 系统在完整 TEST 上取得 **74.2334% 官方 SLU F1**，较同谱系基模直出高 **27.6775 个百分点**；P 知识库 v2 在约定 TRAIN 人口上的动态 Top‑5 为 **106,018/107,060**；直接策略梯度已完成八卡有界更新并归档恢复点。训练后模型的节点成绩与验收范围见[研究结论](docs/research/Research-Summary.md#最终结论)。

从仓库根目录验证配置、统一入口和本地恢复边界，无需模型：

```bash
python3 scripts/experiments/onboarding_drill.py
```

[研究目标、方法和结论](docs/research/Research-Summary.md) · [复现、验收和扩展](docs/engineering/Reproduction.md) · [资产锁](docs/datasets.lock.json) · [GitHub Wiki](https://github.com/chaosxingxc-orion/omni/wiki)
