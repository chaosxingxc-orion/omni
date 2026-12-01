# System RL 工程验收

业务基座为 Qwen3-Omni-30B-A3B-Instruct、thinking OFF。推理保持 `tp4-batched-decode-v2` [性能锁](../tools/system_rl/instruct_activation/decode-baselines/CURRENT.json)。

| 验收项 | 结论 |
| --- | --- |
| 有限候选直接 PG | 八卡 P/S1/S2 混编连续完成三次更新；D 和 system 各完成一次有界更新。完整恢复点由独立归档客户端验证。 |
| 跨机固定镜像 | 在登记的冻结输入上，锚策略对 12 个状态的 47 个唯一动作评分，独立归档发布 READY，八卡消费者完成一次更新并归档恢复点。范围限于此次有界作业。 |
| 正式采用 | 有界结果未晋级。全量 TRAIN 的实际工作流消费、生产推理图数值验收、连续多代切换和完整 DEV/TEST 业务收益仍待验收。 |

[研究与评测结论](research/Research-Summary.md#最终结论) · [工程复现](engineering/Reproduction.md#正式有限候选训练)
