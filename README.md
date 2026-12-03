# Omni：从原始语音理解到系统强化学习

给模型一段录音，输出中哪些意图与槽值真正属于这段话？本项目在 SLURP 上比较三个阶段：同一 Qwen3-Omni-30B-A3B-Instruct 直接听音、openJiuwen 编排的冻结 Omni Agentic System，用 Training-Free RL 改知识与判决规则，以及在同一工作流上用 System Level RL 训练 LoRA。

在完整 TEST 的 13,078 条录音上，前两阶段的意图准确率 **50.31% → 80.56%**，官方槽位 SLU F1 **33.31% → 51.75%**，整帧全对却从 **18.29% 降到 16.41%**。有槽录音多答对 906 帧，无槽录音少答对 1,152 帧。第三阶段已有真实策略更新和恢复验收，完整系统相对冻结基线的收益尚未测得。

[研究进展：三阶段结果与归因](docs/research/Research-Summary.md) · [技术方案：用强化学习对齐语音证据与语义帧](docs/research/Technical-Report.md)

从仓库根目录验证配置、统一入口和本地恢复边界，无需模型：

```bash
python3 scripts/experiments/onboarding_drill.py
```

[研究目标、方法和结论](docs/research/Research-Summary.md) · [复现、验收和扩展](docs/engineering/Reproduction.md) · [资产锁](docs/datasets.lock.json) · [GitHub Wiki](https://github.com/chaosxingxc-orion/omni/wiki)
