# Omni

Omni 研究如何让多模态模型从原始语音获取任务证据、完成语义判决，并用可验证的业务反馈优化整条流程。项目以 SLURP 的意图识别和槽位抽取为基准，使用 openJiuwen 编排，并在 Ascend 上运行 Qwen3-Omni。现行业务基座为 **Qwen3-Omni-30B-A3B-Instruct，thinking OFF**。

## 研究贡献

- **把语音理解拆成可验证的决策。** P 在实际召回的知识中排序意图，S1 判断槽位类型，S2 从音频抽取对应槽值，D 汇合证据后输出业务答案。节点回执可独立评分，完整流程保留端到端验收。
- **从真实决策状态构造策略梯度。** 对合法互斥动作计算完整 token 事件的绝对概率，保留候选之外的概率质量。用节点奖励和完整路径奖励统一训练，显式处理上游动作改变对下游输入的影响。
- **让实验可配置、可恢复。** 节点训练与系统训练共享生产、消费、优化器提交、恢复和评测链路。运行绑定镜像、权重、精度、数据与评分器，性能优化在已锁定的基线上以版本差量交付。

## 已验收结果

- 历史 **Thinking** 谱系在完整 SLURP TEST 的 13,078 条录音上，A0 系统将官方 SLU F1 从 **46.5558%** 提升到 **74.2334%**，提升 **27.6775 个百分点**。 [官方结果回执](studies/speech-aware-evidence-acquisition/docs/results/A0-Full-Test-Baseline.md)
- P 知识库 v2 在约定的 TRAIN 召回人口中，动态 Top‑5 命中 **106,018/107,060（99.0267%）**。强化后的 P 已完成官方全量 TEST，按 Top‑3 保护项维持原策略。 [结果与证据范围](docs/research/Research-Summary.md)
- 直接策略梯度在真实八卡环境完成 **P/S1/S2 混编连续三次更新**，D 和整套系统各完成 **一次有界更新**。正式多代采用和完整 DEV/TEST 的系统 RL 收益待验。 [实卡验收](docs/research/Research-Summary.md#最终结果)

## 复现与扩展

第一次接入可先运行 CPU 演练。它从空目录生成配置，执行原入口的验证、计划、准备、运行和状态读取。

```bash
python3 scripts/experiments/onboarding_drill.py
```

正式实验从版本化模板和本地部署配置开始。固定镜像、数据身份、权重、图和评分器的配置方法，以及新节点、新站点和中断恢复流程均有对应入口。 [工程复现指南](docs/engineering/Reproduction.md)

- 研究目标、算法与评测。 [研究总结](docs/research/Research-Summary.md)
- 模型与数据版本、来源和准备依赖。 [资产锁](docs/datasets.lock.json)
- 语音研究、运行时与单元测试。 [研究源码](studies/speech-aware-evidence-acquisition/)
- 读者导航与已验收成果。 [GitHub Wiki](https://github.com/chaosxingxc-orion/omni/wiki)
