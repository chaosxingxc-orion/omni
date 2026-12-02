# 有限候选训练的配置入口

本页记录有限候选训练的配置入口。[Omni System RL](../../omni-system-rl/README.md) 从 TRAIN 游标构造并批量评分可验证候选，默认无需随机 rollout。冻结窗口 G4 仅用于已有实验复现，读取当时封存的 `GENERATED.json` 和行为概率。

在固定镜像或相应主机的部署 Python 中使用，加载工程原有的 `multimodal_jev.local_config`。站点文件为私有 `jev-local-macros-v1` 配置。正式实验优先使用同一份 `finite-experiment.template.json` 依次运行 `compile_fresh_generation.py` 和 `prepare_finite_kit.py`。两者共用登记快照；分阶段模板也可单独使用。实验和站点配置由原有宏解析器读取；解析快照随 kit 保存。包、LoRA、服务凭据和物理路径不发布。

Omni 直接 PG 使用统一实验配置。站点宏 `ACTOR_GEOMETRY` 声明设备数 `world`、动作行微批 `micro`、每包累积预算 `accumulation` 和每卡每次前向的 `padded_tokens_per_rank`。固定录音包可以独立配置累积预算。例如八卡、动作行微批 8、累积 8 对应每包最多 512 个动作行。实际前向按补齐长度和 token 上限调整微批及波次。配置上限不会给空波次发模型调用。单动作超过 token 预算时拒绝登记。运行回执记录实际微批、波次和动作行数。[统一实验配置](../../omni-system-rl/finite-pg-experiment.template.json)

跨机评分的消费者直接读同机 `anchor_handoff.registration_mirror`，以材料完成回执和原登记摘要互认。独立归档端运行封版树里的 `package_roles.py … archive`，入口从同一封版解析归档实现，按原传输和准入发布 READY。需要在固定镜像内交接时，在 `anchor_handoff.relay` 的端点中配置 `container.mounts` 和 `container.python_path`。每个 mount 提供 `source`、`target`、`writable`，可用 `direction` 限定 export 或 import。镜像使用实验配置指定的 ID，导出挂载只读。接收端发布前授予部署 UID 读权限。

连续多代时，若评分与训练共用同一 guard，则在 settings 中配置 `consume.boundary_worker=yield_for_scoring`。训练只在代末有成功优化且完整提交后交还设备；终态报告为 `waiting_for_policy_boundary`。把已退出的前任 bundle 路径作为 `consumer.deployment.yielded_owner`，用同一初代登记准备后继训练 kit。独立归档端须先发布已采用的 `NEXT.json`，后继只能沿原 claim 和 guard 恢复原优化器、游标与全局步数。后代 checkpoint 观察器读取其自己的已登记实验，并用 `roles.archive.checkpoint.initial_owner`（`bundle` 与 `generation_ref`）追溯初代 claim。

同一阶段内默认固定上游版本。若每次采用都要更新 P/S1/S2 的实际输入来源，设置 `packaging.upstream_policy=follow_applied_policy`。登记要求三个父节点都绑定新采用的策略和已登记实例；仅锚 LoRA 改变而上游采样仍来自旧实例的配置会被拒绝。

已有启动记录的作业沿原 guard 接续。存在已提交恢复点时使用正常 checkpoint 恢复。训练容器已终止、原登记一致且没有可见的结果、checkpoint 和换代时，配置 `consumer.deployment.retry_initial_owner` 为该失败 bundle，使用新的 bundle 接续同一登记。原首份 claim 保留，失败端最多保留一条后继边。独立 checkpoint 归档继续读取原实验和站点快照，按首次 claim 和已提交后继找到特定恢复序号。同一归档任务若已写入传输意图，重启后沿用已锁定的来源。

P 和 S1 各用一套 TP4 时，在实验配置增加 `"producer_lane_by_node": "${PRODUCER_LANE_BY_NODE}"`，站点宏填写节点到实例的映射，并给每个来源登记对应的单路。两路共用原请求账本和主机租约，各自派发各自的窗口。S1 使用封存的 fold 输入。将 S1 原解析器的两个文件按 `S1-SCREEN-PARSERS.json` 安装进封版，并把带摘要的引用传给 `formal_rollout.screened_s1_parser_refs`。准备阶段在请求登记前检查实际容器能加载这些文件。

| 入口 | 输入 | 产出及作用 |
| --- | --- | --- |
| `producer_input_inventory.py collect <STATIC-RUN-PLAN.json> <local-dir>` / `verify <INPUT-INVENTORY.json> <staged-root>` | 已封存窗口和原采样器的依赖清单 | 只投影本阶段实际读取的音频、原报文和数据引用；复制到生产主机后按原文件摘要核对。静态读回不登记新轨迹或放行派发。 |
| 原控制器 `formal_rollout.py --iteration ITERATION.json --experiment EXPERIMENT.json --site SITE.json [--prepare-only]` | 生产机本地的原控制器配置、冻结窗口、实际 endpoint 和已授权账本 | 在同一原 mailbox 保存各来源请求及准备回执，等全代登记后派发。复用原 guard、请求账本及排空；正式模式检查归档空间和 inode。更新只由常驻训练端执行。 |
| `check_finite_producer.py --release <封版目录> --model-processor <只读模型目录>` | 本地已封闭生产者版本、固定镜像和实际 Omni 处理器目录 | 读回封版清单和实际模块位置；在无网络、无 NPU 设备的容器内初始化 CPU 处理器并复验旧登记、重启复用、归档不足拦截。没有模型推理或正式采样。 |
| `check_sampled_adapter.py --help` | 同主机的隔离 TP4 激活回执、已封闭的 P/S1 输入、原处理器及本地持久目录 | 用原传输、解析和封包入口生成两条录音的诊断包，并从载荷读回每个动作实际使用的 LoRA。接续沿原诊断账本核销已知回包。 |
| `compile_fresh_generation.py --experiment finite-experiment.template.json --site SITE.json` | 原采样控制器的准备凭据、真实 endpoint 回执、策略及父节点版本 | 从原 `SELECTED`、`RESERVED-CLOCK` 和数据引用生成 `SOURCE-ROSTER.json`、`SOURCE-BINDINGS.json` 及 `GENERATION.json`。不启动服务，不从事后回包推测本次 run。|
| `prepare_finite_kit.py --experiment finite-fresh.experiment.json --site SITE.json` | 计划摘要、训练部署绑定、候选目标、包间隔、课程阶段 | 打包首代常驻消费者，无需 READY 或 payload。历史单包诊断使用 `finite-diagnostic.experiment.json`，不能发布成正式包。|
| `stage_finite_actor.py /absolute/kit/STAGE.json [--submit]` | 计算主机真实本地盘、原 trainer/初始权重、已转入的 kit、部署 Python | 原子发布 TRAIN 配置。`--submit` 用准备该配置的同一个 Python 创建 systemd 用户服务，仍由原 launcher 和 guard 校验并执行。彻底分离准备和提交时，先省略 `--submit`，就绪后带同一份 STAGE 再运行。|
| `package_roles.py --config finite-experiment.template.json --site SITE.json producer` / `archive` | 本机可读的原登记、capture roots、独立归档客户端和只读拉取配置 | 当前包的原生调用完整后即封存；独立端完成内容和存储验证后逐包发布 READY。消费使用持久化索引去重和顺序接续；下一包未完成不阻塞已就绪前缀。已解析的 `ROLES.json` 也可独立使用。|
| 原 actor 的 `finite_resident.serve` | READY 和恢复游标 | 同一 worker 消费；每 K 包或尾包保存，终包输出候选通知。没有分差或梯度时不伪造成功 step。|
| 原归档入口 `checkpoint_archive.py --watch-finite --finite-experiment EXPERIMENT.json --site SITE.json --state-directory LOCAL_DIR` | 原实验配置、已登记代和常驻消费者的封闭结果 | 由独立客户端从对应封版运行，按配置的 checkpoint 节奏拉取完整恢复点。若已配置队列回收，成功发布后回收相应水位覆盖的共享载荷。归档失败留待原任务接续。 |
| 原热切入口 `continuous_policy.activate` | 已提交的候选、实际拟合评分、独立归档凭证及固定的验收人口 | 在触碰服务前核对证据；未过保护项、旧策略不相符、缺少实例或缓存回执，均不能成为新代的生效策略。|
| 原服务 inbox 的 LoRA 同步 | 通过代末采用决策的两个 PEFT 文件和 `ADAPTER-SYNC.json` | 二进制传输到推理机本地，排空、核对父策略及 rank/scale、清理旧缓存并加载。同步可以跨多个 optimizer step。 |
| `check_finite_startup.py --config <TRAIN.local.json> --producer-boot <采样主机 boot> --steps 3` | 原八卡作业的启动凭据、逐包 inbox/READY/实际 optimizer 回执 | 校对同一新 run 连续成功更新和有限全局 loss；跳过的空梯度包不计入。只读运行，不向服务发请求或要求额外保存 checkpoint。|

部署端准备和提交入口要求 Python 3.11 或以上。两阶段走同一个部署解释器。模型进程仍运行在实验配置锁定的镜像内。

直接 PG 可以合并多个固定录音包。每包录音数由 `consume.recording_micro_batch_size × ACTOR_GEOMETRY.world` 推导，每步再乘 `consume.packages_per_optimizer_step`。八卡、录音微批 2、每步两包时，每包 16 条，每次 optimizer 更新消费 32 条。节点配额之和须等于推导出的包大小。旧配置若显式声明 `distinct_recordings_per_full_package`，固定录音模式下也须与计算结果一致。同一 macro batch 按官方录音身份去重，实际训练回执按 32 条对账，loss 仍按配置的节点权重及各节点录音数归一化。旧配置保持逐包更新。[固定录音包示例](../../omni-system-rl/fixed-recording-batch.settings.json)

生产端逐包封存，归档端逐包发布 READY。训练端等待当前 macro batch 所需的相邻包，在一次 verl 更新内累计梯度并共同推进包水位。配额缺口继续沿 TRAIN 游标取样；到了扫描上限或来源耗尽仍不满时，报告包序号、节点缺口和原因，保留原游标，不发布短包。恢复与策略发布周期都按完整更新的整数倍配置。若每次更新都尝试同步，令 `packages_per_policy_release=packages_per_optimizer_step`。本示例只运行一代；多代持续供给还需要配置采用门、下一代输入及 `generations_in_run`。LoRA 通过采用验收后热加载；下代可提前准备不依赖 LoRA 的录音、特征和检索，依赖策略的证据必须等实际生效。完整 checkpoint 按恢复周期写入及归档，队列回收按已归档水位执行。

站点宏中的 `TRAINER_BINDINGS` 提供原 trainer 配置及摘要、目标本地目录、当前 boot/guard、逻辑资源到物理路径映射和行为策略引用。实际作业使用同一份具名运行配置生成生产者、消费者及归档角色绑定；不要把示例中的预算或 scope 当作实际测量。真实 `GENERATED.json` 必须匹配预先登记的 run、boot、父请求和 serving 证据，原始标记仅用于离线奖励。

统一配置中 `FINITE_CAPTURE_REQUESTS` 按来源列原请求序号、`input_ref` 和实际 `endpoint_ref`；`RESERVED_CAPTURE_SESSIONS` 按同名来源配置 `capture_root`、`boot_id` 和 `lanes`。原控制器先准备所有来源，生产者登记时直接从 `PREPARED.json` 补齐摘要、`SELECTED.version` 和实际 endpoint，无需在两个入口之间改配置。S2 另给 `parent_folds_ref`，按原 S1 请求关联已验收 fold。原控制器和各 lane 用当前 boot 及不可变的输入、Clock 和 endpoint 验证登记后才放行请求。同一登记可以重读，已开始的旧窗口不能开成新运行。

采样控制器与封包进程运行在同一获授生产机。采样直连本机推理端口，资源代理复用原服务 guard inode 和原账本。封包处理完整录音组，半成品不得发布 READY。生产者和消费者共读同一配置引用的 objective、profile 和 settings。每包按不同录音数计：八卡 micro 8 × 累积 2 总计 128 个轨迹槽，G4 且每条录音一个状态时最多 32 条录音，混编时按全部实际状态核算。

生产者部署使用原 `build.py --delta-manifest <封存差异> --output <本地新目录>`，从已封闭父版本固定实际模块。差异清单以 `logical_root` 和 `jev_logical_root` 分别绑定控制器和 Jev 宏解析器；不从镜像中碰巧可见的工作区加载宏解析器。运行容器将封版树、静态输入和模型只读挂载，CPU 封包的缓存和热目录单独放本地盘。镜像中的 NPU 扩展仅服务于真正的设备任务；封包入口的处理器初始化不需要该扩展。

`ROLE_PLAN_READ_ROOT` 是归档和 kit 编制端可读的登记目录，包含 `REGISTERED.json`、`GENERATION.json` 和 `SOURCE-BINDINGS.json`。`PRODUCER_ROLE_BINDINGS` 配置本机 capture roots、hot、boot、guard、发布 fence、processor 和持久盘预算。`ARCHIVE_ROLE_BINDINGS` 配置独立客户端、`client_ref`、`archive_root` 和 `archive_workload_bytes`。使用 `closed_pull`（`host`、`source_root`、`timeout_seconds`、`max_package_bytes`）时，独立端先从原生产机自动拉取登记三件套，核对后最后提交 `REGISTERED.json`；再成组拉取未归档序号的清单和对应的已封闭对象。也可用已验收的只读源挂载。源 boot、索引、字节上限、摘要、传输退出状态和独立归档准入都通过后才发布 READY。

正式输入计划、节点目标及收据是不同事实。在 flow settings 中配置 `packaging.generations_in_run`（缺省 1）；同一课程阶段可连续多代。下一代编译时绑定 `previous_generation_ref` 和 `boundary_checkpoint_ref`，所有实际服务须返回新策略。独立归档端执行 `package_roles.py --config ROLES.json transition`，复用 archive 角色，对决策、父 checkpoint、endpoint、各实例的排空热切与缓存回执对账，发布前代唯一的 `NEXT.json`。消费者保留 worker 和 Adam，局部包序号从零开始、全局 optimizer step 和包链连续。迟到的旧包只存在于旧代命名空间；没有有效接续回执时不切换。中断后取已封闭恢复点，通过原 guard 重建已归档包前缀。CPU 两代协议与固定镜像小模型恢复分别验证；实际两代联调和部署限制见[验收记录](engineering-acceptance.md)。

共享归档统一读取 `roles.archive_min_free_bytes`（新模板为十进制 100 GB），按剩余字节 ≥ 此值 + 待写预算检查。可用 inode 由文件系统报告时需达到 5%。CephFS 未提供可用 inode 时，要求完整挂载，并检查目标到挂载根每级目录的文件数和字节配额。文件数配额需保留 5%，字节配额需满足同一预算。配置 `consume.queue_retention=after_archived_checkpoint` 启用回收。站点的 `ARCHIVE_ROLE_BINDINGS` 提供归档角色本地热目录下独立的 `retention_guard`，以及 `checkpoint` 对象的 `host`、`local_staging_bytes`、`max_bytes`、`timeout_seconds`、`poll_seconds`。独立客户端通过 `client_ref` 归档。每次归档后，按已核验恢复点和包链记录回收凭据，再清理已覆盖的共享队列载荷。保留 READY 清单、摘要、消费记录与 checkpoint，旧恢复点不能重新消费已回收载荷。回收范围仅限本次运行的共享队列载荷。

生产者从站点配置读取每路在途上限和 `dispatch_unit`。`training_batch` 先核对旧请求，再连续补充在途请求，HTTP 回包已经持久化时即可补位，解析和组封闭仍由单个写入者完成。生产者日志逐包记录本次新封存的录音数及耗时，最终记录从角色启动到封存结束的完整录音吞吐。按 G4 报告时每条录音须收齐四个候选回包。各 lane 的 `lease/<lane>/timing` 另记录输入准备、派发到结果封闭以及其中 CPU 结果处理耗时。CPU 结果处理与 HTTP 并行，不相加作为端到端时延。

对正式有限窗，可在 `formal_rollout` 中启用 `overlap_fresh_preparation`。它只用于全新 `training_batch` 窗，第一条请求完成准入后即可发送。CPU 继续准备后续请求，仍受每路在途上限限制。已有组目录时沿用原全窗对账。启用后 `first_submit_seconds` 表示窗内准备开始至首派，`preparation_overlapped_seconds` 表示累计 CPU 准备墙钟，`dispatch_to_group_seconds` 从首派起算。派发窗和训练包独立，实测收益及规模限制见[实验台账](producer-output-horizon.md)。

跨机部署时将缓存物理目录挂载到冻结配置中的原逻辑路径，以保留已准备窗口的输入身份。CPU 采样控制器和封包容器设置 `TORCH_DEVICE_BACKEND_AUTOLOAD=0`。同机资源代理使用部署绑定的真实本地持久盘和原 guard，容器内的 Docker CLI 用于核对常驻推理实例的身份。

终态采样在原生产者释放租约后写入 `BOUNDARY-PROJECTION.json`。实验的 `boundary_handoff.anchor` / `boundary_handoff.candidate` 通过站点宏配置该清单 pin、源/目标 boot、目标本地 `staging_root`、允许的 `logical_roots`、传输字节预算及目标宿主的 `reader_uid`。沿用 `pg_anchor_handoff.py --experiment EXPERIMENT.json --site SITE.json relay boundary --arm anchor`；relay 配置提供 `source`、`destination`、本地 spool 和超时。接收完成后，启动器 `native_boundary_projections` 配置引用目标清单及相同根路径，逐项只读投影。已有同摘要文件及清单可重复读取，不触发模型调用。

原 prompt 长度索引与生产者镜像的实际处理器一致时直接复用。处理器变化时，原采样入口在取得租约前用当前 CPU 处理器对已锁定窗口重新计算实际长度，并保存绑定窗口、标注、处理器和采样 profile 的测量回执。下一阶段读取回执，沿用原样本、原 Clock 及原 endpoint；发挥复用作用的范围限于已登记的 prompt。

新代在站点宏设置 `ROLLOUT_COMPLETION_TOKENS_BY_NODE`（例如 `{"P": 256}`）和 `ROLLOUT_CONTEXT_LIMIT`。运行前用同一值核对每个实际推理实例、训练模型上下文、整窗 token/请求预留及按 token 计算的 HTTP 超时；登记及封包再核对各自消费的配置、请求和回包。旧运行读原配置。新代输出预算随新请求身份冻结，运行中不自动扩容、重发或改变采样规则。

真实回包若恰好用尽请求上限、没有 EOS 且返回 `length`，保留其原始 token 和概率，按可观测的模型失败计算奖励并继续封包。截断率和实际最长输出按节点计入耗时回执。缺 token/概率、假截断或未知请求仍走原错误与对账链。极长动作若绝对概率超出 FP64 可表示范围，保留实测 log probability，目标不人为补造质量。

本轮 P 节点的目标是双 TP4 稳态每秒封存至少一条完整录音。G4 需要两路合计至少四个有效候选回包每秒。完整系统另以 openJiuwen DAG 的终态、系统分支与完整封包实测为准。历史 P 评测的每秒 1.301 条使用不同的请求形态，只用于定位工程差异。

代末证据在 `parent_endpoints_refs` 引用登记时的所有推理端点。原热切入口校对这些端点摘要及实例集合，读取已验收的父策略 step，发送两个 PEFT 文件和一份小清单。完整恢复归档由原训练侧保管，推理端依赖自己加载的基座。收齐推理实例的实际切换和缓存回执才发布下一代使用的策略。

直接 PG 的独立配对验收也读取同一份实验配置中的 `boundary_evaluation`。`pg_boundary_scores.py --experiment EXPERIMENT.json --site SITE.json --roster-only` 封存 `ACCEPTANCE-ROSTER.json`；把其引用作为原采用入口的 `finite_acceptance_roster_ref`，不得根据候选输出改动人口。P/S1/S2 仍使用各自独立的候选概率面板。纯 D/system 不配置局部面板和局部评分运行。终局作用域在 `terminal_rosters` 中各引用自己的 `recordings: {录音身份: 输入摘要}` 与 `official_scorer`；后者是官方评分包装、计算核和金标加载器三个摘要的有序身份。评测录音与拟合录音不重叠。

每个终局作用域各跑锚和候选两臂。原 `formal_rollout.py` 使用 `capture_placement.admission=native_boundary` 和 `capture.native_boundary_scope`；每次提交只含一臂和一个窗口。候选实例必须用同一推理基线和隔离服务，禁止在正式实例上预装候选；每条录音只采一份业务判断，业务配置使用获准的采样协议。D 冻结原 P/S1/S2 closure 和 D 报文。system 走配置中的 openJiuwen DAG，固定录音、音频、外部供给和 P/S1 根输入，允许实际下游路径不同。该窗口没有训练授权，也不能被逐包生产者登记为训练数据。

验收独立性按官方 `recording_ref_id` 判断。训练包内部继续使用 `sample_id` 和原游标；新登记同时封存其官方录音映射。旧登记不改写，可在 `boundary_evaluation` 引用原 `fit_source_bindings_ref`，若索引位于训练容器或异机，用 `fit_source_index_mirrors` 按原文件摘要映射到本地只读副本。登记面板、控制器派发和采用门都核对同一代的官方录音身份；缺失或重叠即拒绝。

system 的 S2、D 输入取决于上游实际输出。原入口按同一配置中的上下文、节点输出上限和每条录音调用上限，在登记前将这两个动态节点的可用上下文纳入整窗预算。运行时沿用已登记的预算和实际 token 测量。旧窗口因配置错误失败时，`formal_rollout.py --reconcile-run <原运行目录>` 沿原守卫核对请求回包和账本，不补发；修订输入预算应开独立窗口，保留原证据。

在独立准备目录运行原控制器的 `--prepare-only`，由实际输入生成 `PREPARED.json` 和 `BOUNDARY-INPUTS.json`。登记最终验收人口前使用 `pg_boundary_scores.py --seal-terminal-roster D|system`，输入来自 `terminal_evaluation.prepared_roster_sources`，评分器仍读统一配置。两臂都在 `capture.native_boundary_roster_ref` 引用这份锁定人口；只读准备可在该引用尚未生成时运行。正式 dispatch 前核对准备摘要，采样时核对真正使用的根请求。隔离候选 endpoint 额外引用 `precision_lock_ref`；路由校验设备权重回读、精度、KV 与 prefix cache 状态。完成一臂后原控制器输出 `BOUNDARY-OUTCOME.json`，配对写入者可直接读该引用。

`terminal_evaluation.capture_outcomes_ref` 引用按作用域和两臂组织的数据：每臂提供原 `prepared_ref`、`endpoint_ref`、`closure_ref`（原 `DRAINED.json`）和 `generation_inventory_ref`；未封闭臂为 `null`。同一配置段指定官方 TRAIN 来源与原评分器资产。写入者直接从关窗清单读回各 episode，再验证响应字节、实际 LoRA 激活和官方金标。缺配对保持等待；已观察的模型失败可以计入官方业务指标。两臂完整后发布 `PAIRED-SYSTEM-SCORES.json`。配置了独立归档和原父端点引用的情况下，写出 `ADOPTION-EVIDENCE.json`，以 `finite_boundary_evidence_ref` 接到原采用门。训练队列和候选评测各用自己的回执。

独立评分从封版显式载入官方评分模块，并在构造评分器前设置本地可写索引和只读证据根。D 单节点配对使用同一个 `native_d_output_contract` 和节点输出预算，只重判已封存的 D 请求。system 配对则按同一配置重新执行完整 DAG。

从已封存采集窗建立 TRAIN 来源时，使用 [训练来源导入模板](../../omni-system-rl/native-train-capture-rosters.template.json)。`tasks` 为每个作用域独立填写 `selection_ref` 和 `windows`；所引用的 `omni-native-pg-task-selection-v1` 清单包含 `split=TRAIN`、`scope`、`version` 和按游标顺序排列的 `recording_refs`。各任务可复用同一份已验回执或音频，但每个任务的名单和顺序由自己的配置决定。独立来源由 `TASK-TRAIN-SOURCES.json` 中的引用传给同一实验配置。

`terminal_evaluation.official_index_cache_root` 由部署宏绑定到评分容器可写的本地持久盘。官方标注、采样回包和评分产物仍是固定文件；SQLite 只缓存录音 ID 和源文件偏移，便于小面板重复查标签。两臂共享评分侧索引；评分只读挂载旧采样目录，仍校验原始官方来源及每条标签的身份。不把索引放进封包或发布，也不将只读采样目录作为评分缓存。

新代的原始回包保存实际执行的适配器 ID、权重 SHA-256 和激活收据 SHA-256。采样端按登记的实例引用请求对应激活，接收后在原账本保存回包。封包端按登记实例的实际权重校对回包并把身份保存在消费包中。四个 TP rank 的权重回读仅在激活时执行，正常采样复用激活收据。

`packaging.sampling_curriculum` 的 `phases` 声明 `from_optimizer_step`、四节点的 `sampling_weights` 和独立的 `node_loss_weights`。代末按已提交的成功 optimizer 步数解析下一代。32 条每包时，三阶段比例 5:5:0:0、3:4:3:0、1:1:4:4 对应 16/16、10/13/9、3/3/13/13。示例阈值可在 `FLOW_SETTINGS_REF` 引用的配置中替换。`sampling_curriculum` 与固定的 `recordings_per_node_per_package` 二选一。消费端在已验收的代切换后读取节点 loss 配置，沿用同一个常驻模型和优化器。S2 绑定实际 S1 父判决；D 与 system 分别绑定真实上游证据。两种封包均已完成有界实卡更新，正式多代换权仍待验收。

跨机独立归档在 `ARCHIVE_ROLE_BINDINGS.reader_uid` 和 `TRAINER_BINDINGS.reader_uid` 配置训练容器的同一数字 UID。登记前校对两处配置，175 staging 和 launcher 校对实际 UID。已封存运行遇到权限遗漏时，可由原独立归档角色使用 `--reconcile-reader-uid` 补授本代的只读权限，原封存配置与轨迹内容保留。只有确认消费者在首包读取时退出、未消费包也未更新优化器，原 launcher 才能使用 `--resume-initial-read` 在原 guard 下接续同一容器。

评分接续使用原实验和站点文件：`prepare_finite_kit.py --experiment EXPERIMENT.json --site SITE.json --role anchor_scorer --anchor-retry RETRY.json`。私有重试配置 `schema=finite-anchor-retry-v1`，指定新的 `destination` 和与原部署同级的 `bundle`。只准备和复用已发布的 kit；启动时由原 guard 校对退出状态、镜像、登记、输入和零评分凭证。评分转运优先用原已发布槽；缺失时才沿 claim 查合规后继。正式采用门仍独立核对业务结果及双 TP4 实际权重。

启用 `packaging.ready_dispatch` 后，`recordings_per_node_per_package` 或当前课程阶段给出跨包目标。以 8P+8S1 为例，P 有 7 条、S1 有 9 条就登记完整的 16 条，欠 P 的 1 条带入下一包。同一录音的多个 fold 共占一个录音位置。跨策略边界仅在阶段与目标一致时继承欠额，新包使用新锚登记和评分。省略 `ready_dispatch` 的旧配置按逐包固定配额运行。

`lookahead_packages` 指定预计供给的包数，`feedback_interval_seconds` 控制各实例读取缺口的频率。生产者优先查当前依赖下的已封存材料，只有就绪录音不足时才制作缺少的材料。每个已预约满包按序号保存，重试从持久游标和选定证据恢复。openJiuwen 把依赖满足的节点请求交给原传输，每个实例按缺口、入选率和本实例在途的不同录音调整排队顺序。实例复用同一份生产反馈，并各自遵守已授予的并发上限。请求总量仍取决于输入和 DAG。

当前消费者在整代名册登记后读取 READY 包。示例每代两个包，恰好组成一次更新。若将一次策略发布配置为多次更新，首步仍要等待本代名册登记完成。新调度的实卡吞吐及等待时长待下一次正式实验测量。
