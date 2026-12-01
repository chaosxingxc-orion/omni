# 配置驱动的实验基座

统一入口负责配置冻结、依赖调度、互斥和状态观察。业务任务复用 FlightRuntime、TaskAdapter、ContactJournal 与官方评分器；算力租约由原 guard 管理。

## 配置与生命周期

`validate` 和 `plan` 验证配置和依赖。 `prepare` 保存原配置、已解析字段与身份； `run` 驱动原任务并收取终态。 `status` 和 `reconcile` 可从原快照观察，既有请求继续沿原账本核对。部署字段由本地配置绑定；任务参数使用数组，宏只展开已声明的键。新版本用新 ID；中断后依照原身份和快照恢复。

CPU 和设备任务可以独立推进。满足实际依赖才进入对应 lane，业务任务保持前台直到终态，控制器可脱离会话运行。配置绑定固定镜像和只读输入，所有热缓存、日志和运行锁写已验收的本地盘。封闭产物经独立客户端校验后归档。

[可执行的接入与接续步骤](Reproduction.md) · [热状态与归档](Hot-State-Storage-Policy.md)

## 扩展接口

| 能力 | 接口 |
| --- | --- |
| 按键处理 CPU 数据 | `scripts/experiments/stage.py` 的 `plan`、`run-all`、`merge`、`verify`。声明键、单项计算与核验；不同分片数产出同一结果，缺分片不发布。 |
| 注册模型 | `scripts/experiments/model_adapter.py` 的 `list`、`describe`、`check`。声明处理器、冻结模块、训练参数、前向及服务身份。权重文件静态检查与实际运行验收分开。 |
| 接入站点与容器 | [固定镜像构建](../../docker/saea-base/release/README.md)及[部署配置示例](../../configs/local/deployment.example.json)。绑定实际镜像、只读输入、热路径、权限和资源。 |
| 接入节点和奖励 | [统一训练入口](Reproduction.md#正式有限候选训练)。声明实际输入、合法动作和奖励；复用训练、恢复和评测。 |
