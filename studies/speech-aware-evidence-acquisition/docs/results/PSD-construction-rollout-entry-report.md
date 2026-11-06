# PSD construction rollout 入口：审查修复，仍未验收

本轮提交 `e3161876`、`4d3d3ce1` 修复父经验身份和知识供给诊断。`verify_actor_parent` 对空经验要求 actor 未声明 TF-GRPO 经验且无自定义 Slot/Decision；非空经验要求同一 actor、同一目标、同一 pinned 审核来源，调用既有 `tfgrpo_psd_parent.verify` 重放候选、模板和曝光祖先。语义映射和跨部署别名暂时拒绝；另一节点的自定义策略也拒绝。恢复来源的历史成本尚未完整合并，reader 明确拒绝相关 predecessor/replay 标记，不能伪装为完整成本。

逐请求 diagnostics 从实际 `supplied_evidence` 的 value ID 出发，用运行配置中的 pinned 知识快照解析来源话语和同话语标记；无法唯一解析时为 null，不把库内存在说成实际供给。该诊断保留请求ID和请求摘要，可回查原始记录。最新知识审计指出625/625话语存在于固定 TRAIN exemplar 快照，Fold A/B 与三个库来源交集为零；这不证明运行时该示例被供给。

固定镜像 `sha256:7e60208fb45e8af3f1ab777cf24df7a7a415d8d84e2972ee76def4daf5c0f026`、`/opt/saea-venv/bin/python`，CPU、network none、源码只读：本轮相关测试 13 passed，5依赖警告，17.63秒。`test_two_round_target_bound_source_to_actual_node` 覆盖真实审核来源两轮、Slot/Decision 两目标、错误 parent/target及来源篡改；`test_parent_cannot_be_invented_or_hidden` 覆盖空/非空错配；`test_knowledge_diagnostics_resolve_only_actual_snapshot_values` 覆盖来源索引与摘要变更。SDK K2 fixture 仍 mock 封存 Flight、注册、FIT、输入摘要验证，不能证明生产 reader 真实端到端。

**仍未完成用户要求，不应合入或启动采集。** 未完成真实注册并封存 K2→完整来源校验→reader→TF-GRPO 的无 mock 组合测试；未完成真实 stage/prepare/register 和实际队列 preflight；learning common、learning_config 仍来自 recipe，未与独立注册绑定；断点/历史总成本不能全链读取；H1/H2 运行视图未派生，当前只提供625入口。现有 queue manifest 给每个任务空依赖，是否实际并发由既有 guard、launcher 和部署决定，本轮未验证或声称并行能力。重复 reward 保留但不构成 contrast。原始音频与祖先曝光原生检查不能跳过。

本轮新模型、NPU、外部教师调用均为0；没有修改生产、main或push。
