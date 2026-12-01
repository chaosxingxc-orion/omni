# 固定意图供给的全量 TEST 结论

冻结的相似问与意图描述合并方案在 **13,078** 条官方 TEST 录音中覆盖正确意图 **12,677 条（96.9338%）**，漏召 **401** 条。TEST 未用于调参，完整官方分母保持不变。

方案用真实音频向量查找 15 条独立来源相似问和 5 个意图描述，再按标签取并集。知识库和向量配方在评分前冻结。该数值衡量 P 之前的意图供给，属于该冻结版本；后续 P 排序和系统最终判决分别验收。

[研究结论与评分口径](../research/Research-Summary.md) · [原定稿](https://github.com/chaosxingxc-orion/omni/blob/edf3d254d329728e3f4dd2d0c9fb22de4dd43475/docs/results/Recall-Full-Test-Evaluation.md)
