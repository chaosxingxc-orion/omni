# Omni System RL：由 harness 验证的离线策略改进

**本轮目标是 Omni System RL。** 环境是冻结版本的 openJiuwen Omni System，依赖为 `(P, S1→S2)→D`。Jev 提供已有的训练与配置组件，历史 `jev-system-rl` 路径保留作代码复用和实验追溯。正式学习不要求策略通过随机解码采出答案，也不要求每条录音、每个 step 或每代先做 G4。

[二十八轮对抗审查](rollout-adversarial-review.md)覆盖零随机 rollout 的适用范围、跨分支交互和最小补证规则。联合优化要知道同一录音走不同可达路径时的终局得失；在固定上游下比较 D 的多个答案，只能给 D 直接的奖励信号。候选与后继可验证时直接算梯度；遇到关键缺口，优先定位仍有机会修复的父状态，再补一次实际后继。未知概率总量不变不能证明风险不变。训练难例配比与部署净收益分别统计，后者用锁定人口上的实际判决验收。

## 已跑通的路径与本轮目标

| 环节 | 已完成的 P/S1 混编 | 正式 Omni System RL 设计 |
| --- | --- | --- |
| 录音来源 | 从历史 P/S1 难例窗中取样 | 各生产者沿版本化的官方 TRAIN 分片迭代 |
| 动作来源 | 每个状态等齐 G4，使用实际回包和采样 logprob | 首选真实状态下可构造、可用原生协议验证的候选。已有回包可引用，动作是否曾被模型采到不影响准入 |
| 概率来源 | 封包时从 `behavior_logprobs` 取得锚概率 | 冻结锚模型对已知完整 token 序列批量 teacher forcing。评估候选的概率，不启动随机解码 |
| 策略更新 | 对已知候选做带残余桶的 KL 拟合 | P、S1、S2、D 和系统联合共用离线策略改进；本轮建议以直接 policy gradient 为主，复用原评分、概率及训练消费者 |

这解释了偏差所在：`NativeProducer.seal_if_ready` 目前等待 `GENERATED.json`，`compile_state` 要求实采的 `behavior_logprobs`。因此已跑作业的 **loss 不是 GRPO，数据入口仍依赖 rollout**。已跑通的混编与热加载继续作为工程证据，不能算作无 rollout 学习路径的验收。[封包入口](../jev-system-rl/offline-policy-design/native_package_stream.py#L62) · [行为概率校验](../jev-system-rl/offline-policy-design/finite_groups.py#L31) · [KL loss](../jev-system-rl/offline-policy-design/finite_actor.py#L98) · [实测记录](../jev-system-rl/offline-policy-design/engineering-acceptance.md)

## 一条录音如何形成学习信号

1. **取状态。** 生产者按稳定游标读 TRAIN，复用音频特征、静态处理和仍适用的逐样本召回。固定真实模型可见输入及版本。P/S1 可并行，S2 接受明确版本及真实分支的 S1 供给，D 依赖对应路径的 P/S1/S2 证据。金标只留在离线构造和计分层。
2. **构造并验证动作。** P 在实际候选表中枚举合法排序，不能补入未供给的意图。S1 在实际 fold 内构造类型集合的合法增删，重复同一类型不计数。S2 可构造有标注且协议可表达的值、合法空和遗漏值等动作，仅对已供给类型训练。D 对已有意图和实体证据作合法取舍，按原生导出算终局。候选带完整原生 token、终止规则、解析结果、奖励和来源。既有回复与离线候选分开标记；同一完整 token 事件只计一次质量。
3. **批量求概率。** 冻结锚模型逐候选按正确前缀打 token 概率，求和得到整串 logprob，锚评分保存为 `teacher_forced` 来源。当前模型对同一批已知候选算可微概率。未枚举的输出保留真实剩余质量，不在候选列表内做模型概率的 softmax。先固定一个归一化的条件 token 分布和终止规则作训练锚；若业务线上用 greedy，保留独立的实际业务评估。
4. **分别算节点和系统收益。** 节点按本地奖励拟合，P 和 S1 可以混编，按不同录音及配置权重归约 loss。D 单训时在固定真实上游下用终局奖励。系统联合学习的事件是互斥完整路径或有可验证终局的互斥失败前缀，路径 logprob 是真实条件分支之和。改变上游后重建下游输入，缺证据的分支留在未知质量内；不沿用别的路径的终局。候选同分或只有一个可计事件时，没有候选间改进信号，须保留覆盖缺口，不能靠虚构轨迹填补。

例如某条 S1 录音的 fold 是「地点、时间」，已标注只含地点。可以直接提交「只选地点」「两个都选」「都不选」三个合法回复，分别算 1、约 0.208、0 分。锚模型和训练模型在同一音频、同一 fold 上并行读取三条已知 token 序列。模型即使从未随机采到「只选地点」，也能对其打分并获得偏好信号；若锚对它是零概率，本更新不能凭空给它分配概率。

## 建议的主目标：直接算 policy gradient

策略梯度是对期望回报求导。Rollout 是在无法直接验证或枚举结果时估计期望的一种方式。Omni 的 SLU 大多是有明确约束和金标的决策，优先用可验证候选直接求和。这里的直接 PG 是在已知支撑上的确定性计算，**不是完整动作空间无偏期望的声明**。

对每个固定状态 \(x\)，令 \(C_x\) 为一组互斥的可验证动作，\(p_0\) 为冻结锚，\(p_\theta\) 为正在训练的策略。设 \(b_x=\sum_{a\in C_x}p_0(a\mid x)r_x(a)/\sum_{a\in C_x}p_0(a\mid x)\) 为冻结的候选平均奖励，\(\tilde p\) 为候选绝对概率与剩余质量组成的分布。锚的已知质量为零时没有可用的这个基准，应记为覆盖缺口。其余状态的建议 loss 为：

\[
L_x=-\sum_{a\in C_x}p_\theta(a\mid x)[r_x(a)-b_x]
    +\beta D_{\mathrm{KL}}(\tilde p_\theta\|\tilde p_0).
\]

梯度的回报项是 \(-\sum_{a\in C_x}p_\theta(a\mid x)[r_x(a)-b_x]\nabla_\theta\log p_\theta(a\mid x)\)，不需要行为回包、重要性比率或组内优势标准化。\(b_x\) 在这个有限代理中等价于把未知部分当中性基准；它不是给未知回复赋真实 reward。跟踪已知候选的绝对概率、未知质量与候选覆盖，限制策略漂移；覆盖过小、分差为零或合法高分动作不可赋概率时保留缺口。不得通过候选内 softmax 隐去已知质量很小或下降的问题。整空间奖励不可证时，用锁定 DEV 对实际策略验收，不能只看这个代理 loss。

已实现的 KL 拟合在 KL 预算内取 \(q_i=M p_{0,i} e^{r_i/\tau}/\sum_j p_{0,j}e^{r_j/\tau}\)，其中 \(M=\sum_i p_{0,i}\)，再优化 \(D_{\mathrm{KL}}([q,1-M]\|\tilde p_\theta)\)。它与直接 PG 一阶相关：在锚处、奖励倾斜较小时，\(q_i-p_{0,i}\approx p_{0,i}(r_i-b_x)/\tau\)。这解释两者初始增大高分动作概率的方向为何接近，不表示两个 loss 相同。直接 PG 已有 CPU 梯度对照；真实候选的封包和有界实卡更新已经通过，正式系统收益仍待验收，既有 G4/KL 更新不计入该验收。

| 任务 | Reward | 同一 PG 公式的 loss 计算范围 |
| --- | --- | --- |
| P | 正确意图在实际候选中排第 1/2/3 位得 1/0.75/0.5，未命中得 0 | 同一候选表下的完整合法排序，按录音归约，Top3 覆盖单列保护 |
| S1 | 类型集合 exact 与 F₂，去重，只判类型，合法双空按规则得满分 | 同一 fold 的合法类型集合做动作，先按配置合并同录音 folds，再按录音归约 |
| S2 | 实际父分支所给类型的值和次数，用严格多重集合 F₁；合法空与缺标分开 | 在实际供给的分支计算，只让有监督的分支进入分母；缺类型或 S1 错不分摊到 S2 |
| D 单训 | 固定 P、S1、S2 后，对合法 D 决定按原生导出的系统终局计分 | 在同一个父证据包上比较 D 回复，梯度只来自 D 的动作概率 |
| 系统联合 | 按原生导出的完整 SLU 结果算终局效用，官方指标独立验收 | 用互斥路径的联合概率与到达权重；每条路径只计一次终局分，按配置训练掩码将梯度传给该路径上的节点 |

P、S1、S2、D 混编时，在各自真实状态里算奖励及梯度，再按配置的节点权重、分支掩码和录音分母合并。课程配额可变，算法不变。不要求节点之间的原始奖励相互可比。

## 与 TRAIN 迭代、换代和评估的关系

- TRAIN 迭代解决**录音从哪来**。离线候选解决**用哪些动作更新**。按当前锚对候选重算概率及已知奖励覆盖，可用来做难度优先级；这只说明已知候选上的难度，不能当作当前线上是否判错。只有有同输入、同策略、同解码契约的业务判决，才能计入已观测的错对比例。若专门要求该比例，用独立的实际评估或已有等价实测补证，训练默认不等 G4，也不把较早策略的判决改成当前判决。
- LoRA 换代继续原始 TRAIN 游标。状态、候选 token 和离线 reward 的依赖未变时可以复用；锚概率和基于它的目标分布必须按新锚重算。上游判决改变导致 S2 或 D 入参变化时，受影响的候选及奖励也要重建。封存的包逐个发布，消费者凑齐本步所需的相邻包后更新；按配置的整步边界采用和同步策略。定向探测、固定 DEV 和最终 TEST 属于覆盖或评估，不能成为每轮训练强制生成新轨迹的前置。
- 原常驻消费者已完成真实 P/S1/S2 混编连续三步。D 与系统联合各从八条真实 TRAIN 录音中封存一条可学习记录，分别经原入口完成实卡锚评分、封包、八卡更新和独立恢复归档。跨代正式 LoRA 加载仍待实测，见[工程验收](../jev-system-rl/offline-policy-design/engineering-acceptance.md)。

首代直接 PG 实验为 P、S1、S2、D、system 分别登记 TRAIN 来源。`anchor_scorer` 和 `consumer` 由原 `prepare_finite_kit.py` 读同一份实验配置和站点宏。锚评分使用只读 LoRA 和既有 HF 算术。独立归档客户端发布 READY 并拉取完整 checkpoint，队列回收只在配置启用时执行。[实验配置模板](finite-pg-experiment.template.json) · [评分角色与验收范围](../jev-system-rl/offline-policy-design/engineering-acceptance.md#2026-11-30直接-pg-的锚评分接入)

固定录音包支持按宏批次更新。示例以八卡、每卡逻辑录音微批 2 配置每包 16 条、每步两包，共 32 条不同录音。P、S1 暂各占一半。候选动作行和实际前向的 token 预算另由 `ACTOR_GEOMETRY` 配置。八卡实测两条录音分属两个包，共 88 行候选动作，提交一次更新并归档恢复点。每包 16 条的容量已做 CPU 检查，完整设备吞吐和连续策略热加载待验证。[固定录音包配置](fixed-recording-batch.settings.json) · [运行说明](../jev-system-rl/offline-policy-design/finite-run.md)

站点可将 `ANCHOR_HANDOFF` 设为 `null`，沿用评分和封包同机布局；两机布局则配置评分主机的 `registration_mirror`、生产者的 `material_source_root`、传输上限 `max_transfer_bytes`，以及评分角色自己的本地材料目录。生产者与评分者使用不同 boot，评分者使用训练主机上原有的 guard。通过原入口跑冻结锚评分，完成评分后交接 guard 给训练；禁止用已经更新的模型重算旧锚。

异机交接由 `pg_anchor_handoff.py --experiment EXPERIMENT.json --site SITE.json` 执行。独立客户端可配置 `anchor_handoff.relay` 的 `local_spool`、`timeout_seconds` 和两个端点 `producer` / `scorer`（各提供 `host`、`python`、`entrypoint`、`experiment`、`site`），先执行 `relay material`，评分槽封闭后执行 `relay scores --ordinal N`。原登记与候选摘要保持不变。中断保留不可变成员，未写入完成回执的评分槽不能封包。该入口只搬本地不可变材料；共享 READY 仍只能由独立归档角色发布。

长序列微批的 token 预算、固定镜像交接端点和零步接续配置见[运行说明](../jev-system-rl/offline-policy-design/finite-run.md)。

S2、D 和 system 的 `native_materializer_ref` 配置可在相应 `scopes` 项中指定 `route_capture_windows`。每项引用原采集控制器的 `PREPARED.json`，并配置可读的 `journal_read_roots`。采集窗口须设置 `native_route_evidence: true` 且按 system 工作流运行。若窗口自己的派发依赖目标 TRAIN 的登记，启动检查会直接报错。S2 读取已封闭的 S1 判决，D 和 system 读取同录音的 P/S1/S2 判决。system 需要至少两条不同的合法上游路径。环境、实际服务策略和适配器身份仍由原回放验证。静态 `route_catalog_ref` 仍适用，每个任务配置一种证据来源。

原控制器的站点部署配置用 `native_d_business_ref` 引用锁定的业务源，再用 `native_route_roster_refs` 列出本次 TRAIN 窗口的摘要引用。启动器只读取这些窗口按实际依赖解析出来的对象，验证原始内容后只读挂载到固定镜像。缺少资产、身份冲突或摘要改变时停止在容器创建前。 文件在站点迁移时，通过 `native_route_asset_locations` 声明逻辑根到本地只读来源的映射，启动器只投影清单所需成员。首次校验以启动器版本、业务配置、名单和当前 boot 为凭据。接续时核对挂载来源与文件身份；路径、inode、大小、mtime 或 ctime 变化就重验原摘要。

扩充父证据采集时，使用 [TRAIN 路由窗口配置](native-train-route-window.template.json) 和 `pg_route_window.py --config CONFIG.json --site SITE.json`。每个任务传入自己的有序官方录音 ID、原 TRAIN 选择与音频映射的文件引用，以及必须排除的验收录音。输出的 `ROUTE-ROSTER.json` 由原控制器消费；同一录音的音频和特征可以共享，历史判决不作为新路径动作。运行侧优先使用本窗口携带的音频映射；原有不带映射的窗口继续使用原消费者配置。

[统一镜像构建](unified-runtime.Dockerfile)从训练镜像继承运行环境，并从锁定的推理镜像复制线上自然结束标记的处理补丁。构建参数 `TRAINING_IMAGE`、`SERVING_IMAGE` 和 `SERVING_SAMPLER_SHA256` 由部署配置提供。镜像构建不安装依赖。正式模板只读取 `OMNI_RUNTIME_IMAGE_ID`；派发前核对采样端激活回执和训练配置的镜像身份。隔离实例的音频和设备回读通过后，还应测量生产计算图和完整训练，才可替换原线上部署。

[统一实验配置](finite-pg-experiment.template.json)同时声明 openJiuwen 工作流、各节点输出预算和 D 的 JSON 契约。[材料配置](native-train-materializer.template.json)的候选 profile 通过 `d_prompt_profile_ref` 锁定同一 D 渲染规则，D/system 的采集窗还要匹配上下文及各节点输出预算。配置 `official_scorer_assets_ref` 指向[官方评分源码清单](official-scorer-assets-v1.json)，并在固定控制器配置中以 `native_pg_scorer_ref` 引用同一清单，在 `official_scorer_read_roots` 授权只读源码。运行镜像使用站点已验的 openJiuwen 依赖包中的 `jiwer` / `rapidfuzz`；材料入口会实际运行一次官方词距离评分。历史封包和已提交采集窗仍使用其原始身份。

实际运行需要站点封版运行树，以及固定镜像、官方评分源码、模型和数据的只读挂载。公开模板保留依赖清单与摘要；密封运行树中的支持模块、站点绑定和数据由各自的发布入口提供。

D 仅在实际供给的意图和槽值内构造候选。材料索引分别记录父路径、正确意图和槽值是否可达、候选分差及长度裁除。系统联合需同时满足不同上游路径和可区分的终局奖励。只有多个合法终局候选但没有分差时，生产者继续找有信号的 TRAIN 录音。候选评分不进入实际业务配对采用门。

生产者在配置的时限内等待未决证据，沿原 TRAIN 游标重试。已就绪的候选材料可复用。登记生成后先固定本次选择，再发布原有清单和登记回执。发布中断时恢复已固定的选择，后续到达的回执不会改变此次登记。

启用 [TRAIN 首错采样配置](first-error.settings.json) 后，每条录音用当前策略运行一次 openJiuwen DAG。P 与 S1 并行。两者均通过才允许 S2 发请求，S2 通过才允许 D 发请求。S1 比较各 fold 的类型集合，S2 比较类型和值的多重集，D 比较证据可达的意图和完整槽值。P 的正确意图目标名次由 `first_error.p_max_rank` 指定，示例为第 1 名。首个出错层的各个错误分支保留原请求、响应、官方标注与策略引用。同层在途请求正常结算。全对、缺标、不可达和未决分别记录，只有带可验证学习信号的错误进入训练包。

封包按官方录音计数，节点占比由已观察到的错例决定。示例每包 16 条，两包一次更新。设置四个活动节点，并在各 capture session 中绑定实际 `capture_root`、`run_id` 与同策略 endpoint。S2 和 D 从该录音本次实际执行留下的上游凭据构造训练输入。验证及最终评测仍使用完整 DAG。
