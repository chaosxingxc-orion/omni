# 语音研究目录规约

继承 [Omni 项目规约](../../AGENTS.md)。本目录实现语音证据获取、节点运行和官方评测。业务模型、实验和部署规则以根规约及实际配置为准。

- `src/speech_aware_evidence_acquisition/` 保存可复用实现；`scripts/analysis/` 保存分析入口；`configs/` 保存有版本的模板和协议；`tests/unit/` 保存执行契约验证。
- 复用 FlightRuntime、原生图、统一模型适配器及官方评分器。新增任务应接入既有接口，原封闭执行树和数据资产按摘要只读使用。
- Python 遵循邻近代码风格。变更需验证实际触发与消费边界；覆盖范围、失败与未验收项随回执记录。
- 最终研究结论和稳定复现路径分别见 [研究总结](../../docs/research/Research-Summary.md) 与 [工程复现指南](../../docs/engineering/Reproduction.md)。过程证据保留版本，公开产物不包含部署身份、原始音频或轨迹。
