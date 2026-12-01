# TP4 推理性能基线

当前锁定版本是 **`tp4-batched-decode-v2`**。后续性能优化以发布的源码、镜像、权重、精度、缓存和实测配置为父版本，用同输入、同负载、同缓存的配对回执验收差量。原实现留作历史复现和精度对照。 [当前版本](../../tools/system_rl/instruct_activation/decode-baselines/CURRENT.json) · [版本与验收锁](../../tools/system_rl/instruct_activation/decode-baselines/tp4-batched-decode-v2/LOCK.json)

锁定验收覆盖两条实际 P 录音、26 轮、每侧 148 个请求。并发 8 的最慢一轮 decode TPOT 为 **558.23 ms/token**；固定动作回放 86 个动作的逐 token 和整段 logprob 差均为零。该范围对应锁内模型、权重和负载。

强化后的 P step 93 完成官方 TEST **13,078/13,078**，全部有效、未决 **0**。其中两套 TP4 并行的 24 个完整块共 **6,144** 条，含评分 **1.301 条/秒**；15 个等长请求窗口的吞吐中位数 **1.344 请求/秒**。该窗口沿用此评测作业已封存的历史快版，指标独立于工程基线锁测量。最终 P@1 **80.85%**，P@3 **90.07%**，未过覆盖保护项。 [封存终态记录](https://github.com/chaosxingxc-orion/omni/blob/fd9b9632b31a737a87bb1cf9a8417ad4bbf06c3c/docs/operations/p-rollout-inference-performance.md)

启动和热切按精度锁校验已发布 adapter 的摘要、rank 与 `alpha/r`，并验证实际权重与缓存回执。新的精度或拓扑应按 [工程复现与扩展](../engineering/Reproduction.md) 验收。
