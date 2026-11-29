# S2：八卡每卡 16 条的同动作校验

S2 在冻结 S1 提供的 TRAIN 输入上训练。20,150 条录音共产生 21,358 个（录音，槽类型）输入。一次完整更新按 32 个输入、每输入 4 条独立轨迹组织；八卡每卡 16 条轨迹，梯度累积 1，LoRA rank 256。

首个正式窗口在第 1 次优化器更新前退出。在同一批 128 条真实轨迹的 907 个动作上，将打分宽度设为 16、8 和 1，三组均有 473 个动作超过 1e-8，最大绝对差均为 0.48690176。降低 micro-batch 没有解决该故障。

逐层对照在一个样本的首层确认，四组注意力的 Q、K/V 前缀和注意力输出完全相同，O 投影随后出现一个 BF16 元素差异。另一个样本的第二层 Q 投影也出现偏差。将冻结的 Q/O 基座投影切换到与 K/V 一致的分组矩阵乘法后，保持原始采样条件和种子，重新采样 32 组、128 条轨迹、924 个动作。八卡各自打分 16 条，新策略的采样与打分最大绝对差均为 0。此次对照没有更新模型。

首次正式派发误把 21,358 个候选分支当成训练集，已在首步更新前停止，优化器更新数为 0。正式样本须来自冻结 S1 在 TRAIN 的真实输出。75,610 条 selection 录音中，55,460 条 S1 判空，20,150 条进入 S2。冻结 S2 对 21,358 个候选分支执行确定性模型评测；在可观测金标上，值多重集匹配的作为简单例，未匹配或模型回复不可解析的作为难例。无监督和服务未决均不当作难例。以（录音，槽类型）为单位按难易 4:1、固定 seed 无放回抽取，不设固定总数。正式 RL 只接收封存名单。

冻结 S2 实测 21,358 / 21,358 个分支：难例 5,881、简单例 15,477。无放回封存 5,880 难 + 1,470 易 = 7,350 个不同分支，覆盖 7,208 条不同 TRAIN 录音，精确 80:20。训练容器预检实读封存数据、准备首窗，整轮 230 窗。

The first measured window passed same-action alignment (maximum absolute difference 0) but stopped before the first update: the training consumer required both factors of the sampling probability. The materializer now records both and admission checks the full list once. All 7,350 branch identities and their order match the previous release; screening was not repeated.
