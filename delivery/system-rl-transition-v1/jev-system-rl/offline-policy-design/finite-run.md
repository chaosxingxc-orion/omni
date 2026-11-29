# 有限候选训练的配置入口

在固定镜像或相应主机的部署 Python 中使用，加载工程原有的 `multimodal_jev.local_config`。站点文件为私有 `jev-local-macros-v1` 配置。正式实验优先使用同一份 `finite-experiment.template.json` 依次运行 `compile_fresh_generation.py` 和 `prepare_finite_kit.py`。两者共用登记快照；分阶段模板也可单独使用。实验和站点配置由原有宏解析器读取；解析快照随 kit 保存。包、LoRA、服务凭据和物理路径不发布。

| 入口 | 输入 | 产出及作用 |
| --- | --- | --- |
| `producer_input_inventory.py collect <STATIC-RUN-PLAN.json> <local-dir>` / `verify <INPUT-INVENTORY.json> <staged-root>` | 已封存窗口和原采样器的依赖清单 | 只投影本阶段实际读取的音频、原报文和数据引用；复制到生产主机后按原文件摘要核对。静态读回不登记新轨迹或放行派发。 |
| `compile_fresh_generation.py --experiment finite-experiment.template.json --site SITE.json` | 原采样控制器的准备凭据、真实 endpoint 回执、策略及父节点版本 | 从原 `SELECTED`、`RESERVED-CLOCK` 和数据引用生成 `SOURCE-ROSTER.json`、`SOURCE-BINDINGS.json` 及 `GENERATION.json`。不启动服务，不从事后回包推测本次 run。|
| `prepare_finite_kit.py --experiment finite-fresh.experiment.json --site SITE.json` | 计划摘要、训练部署绑定、候选目标、包间隔、课程阶段 | 打包首代常驻消费者，无需 READY 或 payload。历史单包诊断使用 `finite-diagnostic.experiment.json`，不能发布成正式包。|
| `stage_finite_actor.py /absolute/kit/STAGE.json` | 计算主机真实本地盘、原 trainer/初始权重、已转入的 kit | 在同一文件系统验证依赖和挂载布局后原子发布 TRAIN 配置。之后沿原 guard 调用 `launch_retained_hf_fsdp.py --config <TRAIN.local.json>`。|
| `package_roles.py --config finite-experiment.template.json --site SITE.json producer` / `archive` | 本机可读的原登记、capture roots、独立归档客户端和只读拉取配置 | 当前包的原生调用完整后即封存；独立端完成内容和存储验证后逐包发布 READY。消费使用持久化索引去重和顺序接续；下一包未完成不阻塞已就绪前缀。已解析的 `ROLES.json` 也可独立使用。|
| 原 actor 的 `finite_resident.serve` | READY 和恢复游标 | 同一 worker 消费；每 K 包或尾包保存，终包输出候选通知。没有分差或梯度时不伪造成功 step。|
| 原热切入口 `continuous_policy.activate` | 已提交的候选、实际拟合评分、独立归档凭证及固定的验收人口 | 在触碰服务前核对证据；未过保护项、旧策略不相符、缺少实例或缓存回执，均不能成为新代的生效策略。|
| `check_finite_startup.py --config <TRAIN.local.json> --producer-boot <采样主机 boot> --steps 3` | 原八卡作业的启动凭据、逐包 inbox/READY/实际 optimizer 回执 | 校对同一新 run 连续成功更新和有限全局 loss；跳过的空梯度包不计入。只读运行，不向服务发请求或要求额外保存 checkpoint。|

站点宏中的 `TRAINER_BINDINGS` 提供原 trainer 配置及摘要、目标本地目录、当前 boot/guard、逻辑资源到物理路径映射和行为策略引用。实际作业使用同一份具名运行配置生成生产者、消费者及归档角色绑定；不要把示例中的预算或 scope 当作实际测量。真实 `GENERATED.json` 必须匹配预先登记的 run、boot、父请求和 serving 证据，原始标记仅用于离线奖励。

统一配置中 `RESERVED_CAPTURE_SESSIONS` 是按来源命名的映射，每项含 `prepared_ref`、`capture_root`、`run_id`（原 `SELECTED.version`）、`boot_id`、`endpoint_ref` 和 `lanes`。S2 另给 `parent_folds_ref`，按原 S1 请求关联已验收 fold。先登记、再由原控制器派发；同一登记可重复读取，已开始的旧窗口不能开成新运行。生产者和消费者共读同一份配置引用的 objective、profile 和 settings。包尺寸按录音数设置，派发前用每个状态全 G 个动作均不同的上界核对 actor 容量；例如八卡 micro 8 × 累积 2 总计 128 轨迹槽，因此 G4 且每条录音一个状态时，每包至多 32 条录音，混编可能更少。

`ROLE_PLAN_READ_ROOT` 是各角色可读的原登记目录或逐字节镜像，包含 `REGISTERED.json`、`GENERATION.json` 和 `SOURCE-BINDINGS.json`。统一配置核对登记和来源摘要，无需预先填写未来的文件摘要。`PRODUCER_ROLE_BINDINGS` 保留原 capture roots、hot、boot、guard、发布 fence、processor 和持久盘预算。`ARCHIVE_ROLE_BINDINGS` 配置独立客户端的同类现场参数、`client_ref`、`archive_root`、`archive_workload_bytes`，并从两种来源中选一种：原只读挂载，或 `closed_pull`（`host`、`source_root`、`timeout_seconds`、`max_package_bytes`）按已验收站点的 SSH 绑定读取。后者在一次调用中获取一组未归档 ordinal 的小清单，只拉取已封闭的对象。远端只读，不需要挂载生产者热盘或启动常驻传输服务。源 boot、索引、字节上限、内容摘要、退出状态以及独立归档准入都通过后才发布 READY。

正式输入计划、节点目标及收据是不同事实。在 flow settings 中配置 `packaging.generations_in_run`（缺省 1）；同一课程阶段可连续多代。下一代编译时绑定 `previous_generation_ref` 和 `boundary_checkpoint_ref`，所有实际服务须返回新策略。独立归档端执行 `package_roles.py --config ROLES.json transition`，复用 archive 角色，对决策、父 checkpoint、endpoint、各实例的排空热切与缓存回执对账，发布前代唯一的 `NEXT.json`。消费者保留 worker 和 Adam，局部包序号从零开始、全局 optimizer step 和包链连续。迟到的旧包只存在于旧代命名空间；没有有效接续回执时不切换。中断后取已封闭恢复点，通过原 guard 重建已归档包前缀。CPU 两代协议与固定镜像小模型恢复分别验证；实际两代联调和部署限制见[验收记录](engineering-acceptance.md)。
