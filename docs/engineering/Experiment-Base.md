# 配置驱动的实验基座

当前存储约束覆盖下方旧共享部署说明：未修复175/181采用本地持久热状态并保留fsync，由已修复或已验收的独立客户端拉取已封闭不可变提交归档Ceph；禁止Ceph热写和目标文件/目录fsync。旧模板未完成适配前不能启动。见[存储规约](Hot-State-Storage-Policy.md)。

公共入口管理配置冻结、依赖调度、进程回执与状态观察；业务继续使用已有 FlightRuntime、TaskAdapter、ContactJournal 和官方评分器。它不替代模型服务，也不绕过 card_queue_guardian 或 generation lease。新增实验应提交配置差异，不能在 delivery 中复制旧 launcher、用源码字符串替换生成新程序。

## 日常接口

```bash
python3 scripts/experiments/experiment.py validate --config experiment.json --local-config configs/local/deployment.json
python3 scripts/experiments/experiment.py plan --config experiment.json --local-config configs/local/deployment.json
python3 scripts/experiments/experiment.py prepare --config experiment.json --local-config configs/local/deployment.json
python3 scripts/experiments/experiment.py run --config experiment.json --local-config configs/local/deployment.json
python3 scripts/experiments/experiment.py status --config experiment.json --local-config configs/local/deployment.json
python3 scripts/experiments/experiment.py reconcile --from-snapshot <run_dir> --phase cpu
```

`validate/plan` 只读。`prepare` 固化完整配置、数据清单和输入身份；配置变更必须使用新 experiment.id。`run` 在执行主机启动独立会话，不依赖 SSH 持续连接。`status/reconcile` 区分历史状态与当前可观测的进程身份；reconcile 只观察，不能自动修复、清租约或重发。`--phase cpu|npu|all` 可以分阶段执行，依赖尚未完成的阶段不抢 NPU 配额。

## 本地部署配置（唯一本地信息入口）

主机别名、共享/热/归档根、模型与数据根、镜像引用、服务地址与端口、UID/GID 只允许出现在**本地部署配置**里，不进入公共代码或实验配置。

```bash
cp configs/local/deployment.example.json configs/local/deployment.json   # 不提交
```

- 实验配置只通过 `${local.<dotted.key>}` 引用，例如 `${local.storage.shared_root}`、`${local.image.digest}`。
- 键集合固定（`hosts.*`、`storage.*`、`roots.*`、`image.*`、`services.*`、`identity.*`），未知键、相对路径、含 `${}` 的值、疑似凭据的键名立即报错。
- 引用未提供的键时，错误信息给出具体键名和 `--local-config`，不猜默认值。
- 本地文件解析期只读一次；之后所有阶段读冻结的 `CONFIG.json`。
- `prepare` 额外落 `LOCAL.json`：只含本次实际引用的键、`file_sha256` 与 `local_sha256`；`CONFIG-LOCK.json` 增 `local_sha256`。历史运行无该字段照常观察，不补写封存证据。
- 已准备实验若本地引用值发生变化（即使解析结果相同）拒绝复用；`--from-snapshot <run_dir>` 用冻结配置观察，不需要本地文件，跨机也只读。

新协作者从镜像启动实验的完整检查单、反向验收与实测耗时见[新人接入检查单](Newcomer-Onboarding.md)；其可执行版本是 `scripts/experiments/onboarding_drill.py`，由 `tests/experiments/test_onboarding_drill.py` 固定。

配置只支持显式 `${shared_root}`、`${run_root}`、`${config_dir}` 与 `${local.*}`，未知变量或字段立即报错。argv 是参数数组，无 shell 插值；环境变量显式配置，不隐式继承代理、凭据和缓存路径。配置不能内嵌凭据。解释器、源码、业务配置和清单作为 release/task artifacts 固定。小控制文件及数据清单按内容核验；仅大于 1 MiB 且在 artifacts 中显式设置 `immutable: true` 的发布资产复用已验证记录，不能把可变数据伪装成 immutable 资产。

`storage.run_root` 是共享执行命名空间，实验在 `experiments/<id>` 下隔离，输出在其 `outputs` 子目录，公共 lane 在 `lanes` 子目录。所有使用相同模型服务的后继实验必须使用相同 lane 配置；lane 是调度配额，不是物理卡授权。业务执行继续保留原生资源准入。任意 argv 本身不是沙箱：程序及容器仍须遵循声明的读写路径。

## CPU / NPU 协同

CPU 数据准备、分析、评分分别作为任务；NPU 任务只在依赖成功后进入 lane。无依赖 CPU 任务可以与 NPU 推理并行。独立任务不因另一路失败而停止。失败会沿 DAG 阻塞后继；状态不明的请求不会自动重发。

每个 task argv 必须保持前台直到其业务结束。不能把 `docker run -d`、只派发后退出的脚本或 `configured_job_launch.py launch` 当成完整推理节点。容器复用现有 `configured_job_launch.py run --config launch.json`：它沿用原 launch custody，随后等待容器终态，透传退出码；不能观察到终态返回 75。NPU 非零退出仍可能留下服务端请求，因此保留未知状态和 lane，不自动接续。

共享盘状态不使用每秒 fsync 轮询；调度检查和状态发布分开。远程观测按既有 600 秒或终态事件执行，网络不可达不等于业务失败。

## 分片 CPU stage（plan / run / merge / verify）

前处理与审查这类 CPU 工作统一走同一个 stage 协议，实验不再各自写循环。协议在 `tools/experiments/stage.py`，固定入口是 `scripts/experiments/stage.py`：

```bash
python3 scripts/experiments/stage.py plan    --stage hash-audit --run-root R --root TREE --shards 16
python3 scripts/experiments/stage.py run-all --stage hash-audit --run-root R [--jobs N] [--threads M]
python3 scripts/experiments/stage.py merge   --stage hash-audit --run-root R
python3 scripts/experiments/stage.py verify  --stage hash-audit --run-root R
```

一个 stage 只需声明五件事，不持有状态：`params(root, scopes)`（`--root` 如何变成冻结参数）、`keys(params)`（稳定字符串键，顺序无关，由驱动排序）、`record(key, params)`（单键的 JSON 记录，必须含 `key`）、`verify_record(key, record, params)`（回到输入重算，**不接受**记录自称的结果）、`report(records, params)`（整份折叠成答案，或返回 `None` 表示记录流本身就是答案）。

两个声明决定怎么并行：`worker_kind` 为 `"thread"` 或 `"process"`——**按实测声明，不按代码形状猜**。`open`、`stat`、路径切片都持有解释器锁，所以“读很多小文件”的 stage 是 GIL 受限的：`hash-audit` 的 93% 文件小于 2 KiB，24 线程比单线程慢 1.7 倍，24 进程快 10.5 倍，因此它是 `process`。`folds` 为 `True` 时 `report` 需要看全部记录，merge 直接把流过的记录交给它，不再重读合并文件，为 `False` 时合并记录从不在内存里物化（百万级键的审查因此内存有界）。现有实现：`hash-audit`（`process`，不折叠）与 `leak-scan`（`process`，折叠）；回执里的 `workers` 字段记录当时的声明，`test_the_hash_audit_is_process_mapped` 阻止无测量改回 `thread`。

不变量由 `tests/experiments/test_stage.py` 固定，改动 stage 必须保持：

1. `shards=1` 的合并输出与今天逐字节一致；换 `shards` 不改合并结果，只改耗时。
2. `plan()` 确定性：键先排序再按 `index % shards` 分配，不按目录枚举顺序，也不用连续块（否则一个目录的成本全压在一个分片上）。
3. 每个分片独立 `dispatch_id`、`DISPATCH.json`、`RECEIPT.json`、输出目录；已跑过的分片不会静默重跑。
4. 任一分片不是 `SUCCEEDED` 时 merge 拒绝整个 stage，不产出缺一片的文档；失败分片记 `UNKNOWN` 而非 `FAILED`，不自动重发。
5. 所有写入经 `Store` 限制在 `run_root` 内，且 `run_root` 必须是已验证的本地文件系统：`local_run_root` 拒绝共享/网络/只读挂载，`stage.py` 与 `stage_bench.py` 都走它。

`run-all` 每个分片一个进程，`--threads` 均分 `available_cpus()`（亲和掩码 ∩ cgroup 配额，不看 `nproc`），所以 `jobs * threads` 不超配额。`process` 型 stage 的批大小由计划键数推导（`min(256, items // (workers*8))`）：固定批大小会把“少量大文件”的分片压成一个任务而退化成串行，上限则防止大分片缓冲发不出去的记录。merge 只搬运各分片已写好的规范 JSON 行，按稳定键序交错，不重新编码，键以外的字节不解析；因此单分片时 `merged.jsonl` 与分片文件完全相同，摘要也只取决于分片内容、与完成先后无关。`verify` 用同一套 worker 机制重算每条记录（`verify_record` 就是“再算一遍 `record`”），父进程仍按文件序做键序检查、20 条不匹配上限与计数，所以答案与串行逐字节相同；默认宽度取 `min(available_cpus(), keys // 8)`，小计划不值得 fork。实测曲线与“改前/改后同摘要”的证据见[stage 并行曲线](../results/2026-11-19-stage-parallelism-curve.md)。

`prepare` 的 artifact 核验保持串行，这是实测决定：它只 hash 配置显式声明的几十个文件，单文件 sha256 在本机 1.2 GiB/s，且大于 1 MiB 的 `immutable: true` 资产复用 stat 收据、不重算，所以并行省下的时间在噪声以下。这里没有“先并行再说”的余地——真要出现数百个 artifact 的配置，再按同一套 worker 机制映射，并附上改前/改后墙钟。

新增 stage 只在 `STAGES` 注册表登记，不改驱动；需要新并行语义时改协议本身并补测试，不在实验里另起一套。

## 模型适配器（`schema_version: 2`）

配置里唯一还写死模型的地方是训练代码中的字面量：词表大小、LoRA 目标模式、冻结塔、decoder 层类与层数、processor 类、服务身份。这些现在由**每个模型一份 `ModelAdapter` 声明**提供，实验配置只写模型 id。

```bash
python3 scripts/experiments/model_adapter.py list
python3 scripts/experiments/model_adapter.py describe qwen3-omni-30b-a3b-instruct
python3 scripts/experiments/model_adapter.py check qwen3-omni-30b-a3b-instruct --checkpoint <本地权重目录>
```

九项能力各自是闭集字段（`tools/experiments/model_adapters/contract.py`）：`identity`（含 `trainable_prefix`）、`vocab_size`、`processor`、`load_trainable`、`lora_targets`（`include`/`exclude` 正则）、`frozen_modules`、`checkpointable_layers`（`pattern`/`count`）、`forward_contract`（`use_remove_padding`/`ulysses_parallel_size`/`param_dtype`/`reduce_dtype`/`mrope_section`）、`serving`（`engine`/`model`/`thinking`），外加声明的组件参数 `params`。要加新事实就改契约并补测试，不塞进已有字段——一个字段两种含义会让两个实验看起来相同。

- **只声明，不执行**：契约不 import torch/transformers/peft/vllm，CPU-only 主机即可解析和比较，`test_the_adapters_import_without_a_model_runtime` 固定这一点。
- **解析期查表**：`experiment.model` 在 `load_config` 里查显式注册表（`REGISTRY`，不扫目录），未注册 id 在写任何 run 目录前报错并列出已注册 id。`_template.py` 是不注册的复制模板，占位符永远不会被解析成“已批准的模型”。
- **冻结进摘要**：适配器导出（canonical JSON）冻结为 `experiment.model_identity`（`adapter`/`digest`/`declaration`），改动任一声明事实都会改变 `config_sha256`，已准备实验因此拒绝复用——与“配置不能原位漂移”同一条纪律。`model_params` 被解析结果替换，不留在快照里，读 `CONFIG.json` 的人看到的是实际使用的事实。
- **thinking 一致性**：`experiment.thinking` 必须与适配器声明一致，矛盾在解析期报错，不默默切换。
- **v1 逐字节兼容**：`schema_version: 1` 的封存配置仍只要求 `experiment.model` 非空，不走注册表，也不接受 `model_params`；已封存证据不追改。
- **`check` 只声称两个文件能证明的事**：从 `config.json` 与 `model.safetensors.index.json` 重算架构、model_type、thinker 词表、decoder 层数、`mrope_section`、冻结模块前缀和 LoRA 命中/排除；`processor`、`serving`、`load_trainable` 是运行时事实，报 `"ok": null` 并注明“不可从 checkpoint 文件推导”，不用绿勾冒充验证。对 `qwen3-omni-30b-a3b-instruct` 的 30B 权重实测 `mismatches: []`（0.14 s，只读）。

**未实现（明确标记）**：计划里的“分层并行配额”（按组件声明并行度）**没有实现**，因为当前没有任何消费者读取它；交一个没人读的字段比缺字段更糟。计划列的其余字面量清除点（`implementation/worker_dp8.py`、`abi_probe.py`、`diagnostic_index.py` 及 6 处 `152064`）位于 `delivery/system-rl-transition-v1/jev-system-rl/implementation/`，不在本公共仓，迁移是独立后续轮次，本期**未完成**。

## 固定镜像与部署

复用 [release 构建工具](../../docker/saea-base/release/README.md)，不在线升级基础依赖，不复制模型、数据或整棵历史工作目录到新实验。外部源码挂载只读，配置与数据只读，输出/日志/缓存/临时目录显式挂入获准共享根。

容器名称、hostname、CID 分别记录，禁止由 hostname 推导 CID。网络能力按任务配置：访问模型服务需要可达服务的网络，纯离线处理可为 none。控制器类型须与真实 Popen/systemd 一致，不能用一个不存在的 systemd unit 判断 Popen 任务结束。

现有固定 parent 的内容身份为 `sha256:7e60208fb45e8af3f1ab777cf24df7a7a415d8d84e2972ee76def4daf5c0f026`。这是已有本地 image ID，不是新发布镜像或公共下载地址。本次公共代码尚未完成该镜像内的双机部署验收。

## 迁移边界

当前 S2 活动请求和 D 已启动评分保留原配置、journal、guard 和观察者；不能用新 experiment.id 再跑一遍来代替恢复。历史 START 缺 boot/start_ticks 的记录不能补造字段。后继任务在原终态确认后采用公共入口；模板见 [existing-container.template.json](../../configs/experiments/existing-container.template.json)。模板不是已获准的科学实验，不会自动移交旧租约。

公共仓和共享权威源树的 FlightRuntime 版本存在差异，必须选定单一 source release 后再部署，不能把两棵树按文件拼装。现有 recovery adapter 的动态 exec 与历史挂载闭包仍留作旧任务接续，尚未宣称已整体消除。后续将业务适配接入已有工厂和 TaskAdapter，须用真实 source/score 接口验证，不能仅把旧脚本包一层就称完成迁移。

业务基线保持 Instruct、thinking OFF，TRAIN6681 / DEV1850 / TEST13078；科学身份（数据、知识、提示、评分）与执行部署身份（路径、实例、进程、镜像）分别记录，工程修复不构成指标晋级。

## 验收与可复用非功能约束

先验证功能：真实 CLI 准备与启动、依赖执行、CPU/NPU 配额并行、共享 lane 互斥、产物消费、失败传播、状态恢复。然后验非功能：SSH 断链独立、PID 重用识别、未知请求不重发、原子回执、配置不可原位漂移、共享盘无本地降级、低频状态写入。

```bash
python3 -m pytest -q tests/experiments \
  studies/speech-aware-evidence-acquisition/tests/unit/test_configured_job_launch.py
```

本地测试中的 NPU 标记节点运行无模型 CPU fixture，仅验证调度语义，不能证明 NPU 性能、Ceph 跨主机锁行为或模型精度。远端恢复后的最后验收是：固定镜像内实际 import/挂载/权限检查、原任务只读核验，再以既定业务配置做小规模端到端接续。通过后扩大运行，不重复已完成数据准备和全量哈希。

## 多轮对抗审查后的补充契约

同一 experiment 只允许一个 controller。CPU/NPU 持续并行使用 `run --phase all`；`--phase cpu` 与 `--phase npu` 是串行分阶段入口，不能同时各启动一个 controller。控制器换代时，可观测仍存活的旧 worker 继续计入并发配额。

退出回执必须与原 DISPATCH、配置身份一致；不匹配视为 UNKNOWN。status 使用原冻结配置，不能用修改后的模型设置给旧结果换身份。worker 在执行前复核输入 pin；PREPARE 必须与 CONFIG-LOCK 的原始输入摘要一致。产物不得多任务重复声明，验收时重新检查实际路径。此方案不把可写源树变为安全沙箱：部署仍须使用不可变只读 release。

`execution.bindings` 显式绑定下层配置：每项含 `path`、`sha256` 和 `matches`，后者将下层 JSON pointer 映射到当前实验 JSON pointer。例如 `/image` 对 `/release/image_digest`，业务配置中的真实模型/thinking 字段对 `/experiment/model` 和 `/experiment/thinking`。prepare 和 worker 核 pin 与字段相等；未配置 bindings 的通用 argv 只记录元数据，不证明业务身份。模板包含待填写的字段映射，不能假定不同 workload 有统一字段名。

release 的 CPU stage/prepare/register 模板使用 `workspace_role: prepare`，仅允许固定发布目录中的离线 preparation 脚本及有限模式，network 必须 none。它与后续 generation 的 admission 分开；generation 仍要求完整原准入，不得用 preparation 角色运行推理。

新发布模板使用 `runtime_storage`，将 `/run/saea` 和 `/tmp` 映射到获准共享根，设置 HOME/tmp/cache，stdout/stderr 落共享文件，Docker log driver 为 none。旧配置保持兼容，其原 tmpfs 行为不等于符合新存储约束。真实容器的用户写权限、Ascend 导入和挂载仍待远端验收。固定镜像继承的驱动库路径保留，禁止通过任务环境覆盖 LD_LIBRARY_PATH；需要不同依赖应发布单独、可核验的镜像。
