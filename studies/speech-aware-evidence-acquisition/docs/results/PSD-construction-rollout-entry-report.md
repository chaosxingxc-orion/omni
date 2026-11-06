# PSD construction rollout 入口：部分实现，未达到完整交付

独立分支 HEAD `fbfd99a9` 在既有 NodeWorkload 上增加 construction campaign compiler、每副本 stage/prepare/register 调用入口和只读分组 reader。配置包含 K 个 seed、同一温度及单独的部署策略；每个副本独立 run、generation attempt 和 FIT run。示例绑定已有625名单与源基线，未抽样。现有 Fold 路径不变。编译器给出 K 份常规/上限/FIT 预算，也可由已准备的 launch/preflight pin 生成现有 configured-job-queue schema；launch/preflight 本身仍须由通用流程提供。

reader 调用已有完整 Flight、原生 episode 和评分来源校验，再检查注册配置、P/Slot/Decision 联系、FIT 和实际结果，按同题同 policy 组装原始响应、逐条评分、TF-GRPO batch 与完整证据投影。重复输出仍各占一份权重；seed 变化不是多样性证明。TRAIN gold 仅在离线评分材料中读取，不进入节点请求。原生原始音频、历史祖先曝光和运行互斥检查没有豁免。固定难例池及规则仍需单独固定引用。

固定镜像 `sha256:7e60208fb45e8af3f1ab777cf24df7a7a415d8d84e2972ee76def4daf5c0f026`，`/opt/saea-venv/bin/python`，CPU、network none、源码只读；最终 121 passed、5 依赖弃用警告，34.71 秒。K2 真实 SDK 模拟传输执行了两条完整 P→Slot→Decision、实际解码参数、FIT fixture 和评分，验证相同结果的权重、不同知识策略拒绝、UNKNOWN 和缺失 FIT 拒绝。这个组合 fixture 对最终 Flight 封存/注册/FIT 来源边界采用了 mock；因此不能声称已验证真实完整 Flight→reader 端到端。真实625名单和既有两个查询向量在只读挂载下通过摘要、顺序与音频身份检查；没有读取原始音频核验祖先曝光。

**尚未达到用户要求的完整可执行链验收**：未成功运行真实资产的 stage→prepare→register，也未在该路径验证 compiler 到 queue 的完整组合；示例的运行时 receipt/session 是待提供的外部部署绑定，不可直接准入。当前原生 system feedback reader 明确拒绝 resume 来源，因此断点续跑后的完整分组尚不能消费；FIT fallback 原始请求与后续请求的完整成本/恢复衔接亦未完成实证。H1/H2 没有派生运行视图或查询向量，仅625入口。group reader 所输出 batch/evidence 的生产来源链与现有 TF-GRPO 消费端还需完整注册验收，不应据此启动采集。不能把本报告的 SDK fixture 当作真实业务轨迹或 37 历史组。

本任务新增 NPU、业务模型、外部教师调用均为0；训练样本进度0/625，卡数0，秒/条、ETA及业务成本未知。未修改生产、main 或 push。
