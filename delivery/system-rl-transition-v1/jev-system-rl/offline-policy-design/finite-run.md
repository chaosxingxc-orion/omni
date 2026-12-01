# 有限候选训练的配置入口

在固定镜像或相应主机的部署 Python 中使用，加载工程原有的 `multimodal_jev.local_config`。站点文件为私有 `jev-local-macros-v1` 配置。正式实验优先使用同一份 `finite-experiment.template.json` 依次运行 `compile_fresh_generation.py` 和 `prepare_finite_kit.py`。两者共用登记快照；分阶段模板也可单独使用。实验和站点配置由原有宏解析器读取；解析快照随 kit 保存。包、LoRA、服务凭据和物理路径不发布。

| 入口 | 输入 | 产出及作用 |
| --- | --- | --- |
| `producer_input_inventory.py collect <STATIC-RUN-PLAN.json> <local-dir>` / `verify <INPUT-INVENTORY.json> <staged-root>` | 已封存窗口和原采样器的依赖清单 | 只投影本阶段实际读取的音频、原报文和数据引用；复制到生产主机后按原文件摘要核对。静态读回不登记新轨迹或放行派发。 |
| 原控制器 `formal_rollout.py --iteration ITERATION.json --experiment EXPERIMENT.json --site SITE.json [--prepare-only]` | 生产机本地的原控制器配置、冻结窗口、实际 endpoint 和已授权账本 | 在同一原 mailbox 保存各来源请求及准备回执，等全代登记后派发。复用原 guard、请求账本及排空；正式模式检查归档空间和 inode。更新只由常驻训练端执行。 |
| `check_finite_producer.py --release <封版目录> --model-processor <只读模型目录>` | 本地已封闭生产者版本、固定镜像和实际 Omni 处理器目录 | 读回封版清单和实际模块位置；在无网络、无 NPU 设备的容器内初始化 CPU 处理器并复验旧登记、重启复用、归档不足拦截。没有模型推理或正式采样。 |
| `compile_fresh_generation.py --experiment finite-experiment.template.json --site SITE.json` | 原采样控制器的准备凭据、真实 endpoint 回执、策略及父节点版本 | 从原 `SELECTED`、`RESERVED-CLOCK` 和数据引用生成 `SOURCE-ROSTER.json`、`SOURCE-BINDINGS.json` 及 `GENERATION.json`。不启动服务，不从事后回包推测本次 run。|
| `prepare_finite_kit.py --experiment finite-fresh.experiment.json --site SITE.json` | 计划摘要、训练部署绑定、候选目标、包间隔、课程阶段 | 打包首代常驻消费者，无需 READY 或 payload。历史单包诊断使用 `finite-diagnostic.experiment.json`，不能发布成正式包。|
| `stage_finite_actor.py /absolute/kit/STAGE.json` | 计算主机真实本地盘、原 trainer/初始权重、已转入的 kit | 在同一文件系统验证依赖和挂载布局后原子发布 TRAIN 配置。之后沿原 guard 调用 `launch_retained_hf_fsdp.py --config <TRAIN.local.json>`。|
| `package_roles.py --config finite-experiment.template.json --site SITE.json producer` / `archive` | 本机可读的原登记、capture roots、独立归档客户端和只读拉取配置 | 当前包的原生调用完整后即封存；独立端完成内容和存储验证后逐包发布 READY。消费使用持久化索引去重和顺序接续；下一包未完成不阻塞已就绪前缀。已解析的 `ROLES.json` 也可独立使用。|
| 原 actor 的 `finite_resident.serve` | READY 和恢复游标 | 同一 worker 消费；每 K 包或尾包保存，终包输出候选通知。没有分差或梯度时不伪造成功 step。|
| 原归档入口 `checkpoint_archive.py --watch-finite --finite-experiment EXPERIMENT.json --site SITE.json --state-directory LOCAL_DIR` | 同一实验配置、已登记代和常驻消费者的封闭结果 | 由独立客户端后台运行。按配置的 checkpoint 节奏拉取当前代的完整恢复点，成功发布后自动回收所覆盖的共享队列载荷。归档失败留待原任务接续。 |
| 原热切入口 `continuous_policy.activate` | 已提交的候选、实际拟合评分、独立归档凭证及固定的验收人口 | 在触碰服务前核对证据；未过保护项、旧策略不相符、缺少实例或缓存回执，均不能成为新代的生效策略。|
| 原服务 inbox 的 LoRA 同步 | 通过代末采用决策的两个 PEFT 文件和 `ADAPTER-SYNC.json` | 二进制传输到推理机本地，排空、核对父策略及 rank/scale、清理旧缓存并加载。同步可以跨多个 optimizer step。 |
| `check_finite_startup.py --config <TRAIN.local.json> --producer-boot <采样主机 boot> --steps 3` | 原八卡作业的启动凭据、逐包 inbox/READY/实际 optimizer 回执 | 校对同一新 run 连续成功更新和有限全局 loss；跳过的空梯度包不计入。只读运行，不向服务发请求或要求额外保存 checkpoint。|

站点宏中的 `TRAINER_BINDINGS` 提供原 trainer 配置及摘要、目标本地目录、当前 boot/guard、逻辑资源到物理路径映射和行为策略引用。实际作业使用同一份具名运行配置生成生产者、消费者及归档角色绑定；不要把示例中的预算或 scope 当作实际测量。真实 `GENERATED.json` 必须匹配预先登记的 run、boot、父请求和 serving 证据，原始标记仅用于离线奖励。

统一配置中 `FINITE_CAPTURE_REQUESTS` 按来源列原请求序号、`input_ref` 和实际 `endpoint_ref`；`RESERVED_CAPTURE_SESSIONS` 按同名来源配置 `capture_root`、`boot_id` 和 `lanes`。原控制器先准备所有来源，生产者登记时直接从 `PREPARED.json` 补齐摘要、`SELECTED.version` 和实际 endpoint，无需在两个入口之间改配置。S2 另给 `parent_folds_ref`，按原 S1 请求关联已验收 fold。原控制器和各 lane 用当前 boot 及不可变的输入、Clock 和 endpoint 验证登记后才放行请求。同一登记可以重读，已开始的旧窗口不能开成新运行。

采样控制器与封包进程运行在同一获授生产机。采样直连本机推理端口，资源代理复用原服务 guard inode 和原账本。封包处理完整录音组，半成品不得发布 READY。生产者和消费者共读同一配置引用的 objective、profile 和 settings。每包按不同录音数计：八卡 micro 8 × 累积 2 总计 128 个轨迹槽，G4 且每条录音一个状态时最多 32 条录音，混编时按全部实际状态核算。

生产者部署使用原 `build.py --delta-manifest <封存差异> --output <本地新目录>`，从已封闭父版本固定实际模块。差异清单以 `logical_root` 和 `jev_logical_root` 分别绑定控制器和 Jev 宏解析器；不从镜像中碰巧可见的工作区加载宏解析器。运行容器将封版树、静态输入和模型只读挂载，CPU 封包的缓存和热目录单独放本地盘。镜像中的 NPU 扩展仅服务于真正的设备任务；封包入口的处理器初始化不需要该扩展。

`ROLE_PLAN_READ_ROOT` 是归档和 kit 编制端可读的登记目录，包含 `REGISTERED.json`、`GENERATION.json` 和 `SOURCE-BINDINGS.json`。`PRODUCER_ROLE_BINDINGS` 配置本机 capture roots、hot、boot、guard、发布 fence、processor 和持久盘预算。`ARCHIVE_ROLE_BINDINGS` 配置独立客户端、`client_ref`、`archive_root` 和 `archive_workload_bytes`。使用 `closed_pull`（`host`、`source_root`、`timeout_seconds`、`max_package_bytes`）时，独立端先从原生产机自动拉取登记三件套，核对后最后提交 `REGISTERED.json`；再成组拉取未归档序号的清单和对应的已封闭对象。也可用已验收的只读源挂载。源 boot、索引、字节上限、摘要、传输退出状态和独立归档准入都通过后才发布 READY。

正式输入计划、节点目标及收据是不同事实。在 flow settings 中配置 `packaging.generations_in_run`（缺省 1）；同一课程阶段可连续多代。下一代编译时绑定 `previous_generation_ref` 和 `boundary_checkpoint_ref`，所有实际服务须返回新策略。独立归档端执行 `package_roles.py --config ROLES.json transition`，复用 archive 角色，对决策、父 checkpoint、endpoint、各实例的排空热切与缓存回执对账，发布前代唯一的 `NEXT.json`。消费者保留 worker 和 Adam，局部包序号从零开始、全局 optimizer step 和包链连续。迟到的旧包只存在于旧代命名空间；没有有效接续回执时不切换。中断后取已封闭恢复点，通过原 guard 重建已归档包前缀。CPU 两代协议与固定镜像小模型恢复分别验证；实际两代联调和部署限制见[验收记录](engineering-acceptance.md)。

共享归档统一读取 `roles.archive_min_free_bytes`（新模板为十进制 100 GB），按剩余字节 ≥ 此值 + 待写预算检查；可用 inode 需独立达到 5%。在封闭的 flow settings 中设置 `consume.queue_retention=after_archived_checkpoint` 启用回收。站点的 `ARCHIVE_ROLE_BINDINGS` 提供归档角色本地热目录下独立的 `retention_guard`，以及 `checkpoint` 对象的 `host`、`local_staging_bytes`、`max_bytes`、`timeout_seconds`、`poll_seconds`；归档使用现有 `client_ref`，训练端还是只读共享盘。每次归档只处理配置指定的 checkpoint 边界，回收时用已核验的恢复点和包链，记录回收凭据后清掉其覆盖的共享队列载荷。READY 清单、摘要、消费记录与 checkpoint 保留；旧恢复点不能重新消费已回收的载荷。现有历史队列、生产机原始回包和本地封存源不在回收范围。

代末证据在 `parent_endpoints_refs` 引用登记时的所有推理端点。原热切入口校对这些端点摘要及实例集合，读取已验收的父策略 step，发送两个 PEFT 文件和一份小清单。完整恢复归档由原训练侧保管，推理端依赖自己加载的基座。收齐推理实例的实际切换和缓存回执才发布下一代使用的策略。

终态采样在原生产者释放租约后写入 `BOUNDARY-PROJECTION.json`。实验的 `boundary_handoff.anchor` / `boundary_handoff.candidate` 通过站点宏配置该清单 pin、源/目标 boot、目标本地 `staging_root`、允许的 `logical_roots`、传输字节预算及目标宿主的 `reader_uid`。沿用 `pg_anchor_handoff.py --experiment EXPERIMENT.json --site SITE.json relay boundary --arm anchor`；relay 配置提供 `source`、`destination`、本地 spool 和超时。接收完成后，启动器 `native_boundary_projections` 配置引用目标清单及相同根路径，逐项只读投影。已有同摘要文件及清单可重复读取，不触发模型调用。
