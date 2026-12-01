# Omni 工程复现与扩展

从仓库根目录使用版本化源码。模型、数据、知识、特征与现场绑定按资产锁获取并独立存放。正式实验将源码提交、镜像摘要、处理器及权重、策略、图、拓扑、缓存、数据划分和评分器共同绑定到运行配置。 [资产锁](../datasets.lock.json) · [镜像与部署](Experiment-Base.md)

## CPU 接入

```bash
python3 scripts/experiments/onboarding_drill.py
```

演练驱动真实统一入口，使用临时本地目录和无模型任务。手工复现可从以下两个示例生成本地文件。CPU 演练中的 `shared_root` 只用于模拟目录结构，请指向已存在的本地测试目录。实际训练使用下面的生产配置。 [本地部署示例](../../configs/local/deployment.example.json) · [CPU 模板](../../configs/experiments/onboarding-drill.template.json)

```bash
cp -n configs/local/deployment.example.json configs/local/deployment.json
cp -n configs/experiments/onboarding-drill.template.json configs/experiments/my-cpu-run.json
# 填写这次演练的本地目录和镜像字段，设置唯一 experiment.id。
# 在 roots.data 下创建 onboarding-drill-manifest.json，内容为 {"samples": []}。
cfg=configs/experiments/my-cpu-run.json
site=configs/local/deployment.json
python3 scripts/experiments/experiment.py validate --config "$cfg" --local-config "$site"
python3 scripts/experiments/experiment.py plan --config "$cfg" --local-config "$site"
python3 scripts/experiments/experiment.py prepare --config "$cfg" --local-config "$site"
python3 scripts/experiments/experiment.py run --config "$cfg" --local-config "$site" --phase cpu
python3 scripts/experiments/experiment.py status --config "$cfg" --local-config "$site"
```

`prepare` 保留配置和解析快照。以原运行目录执行 `status --from-snapshot RUN_DIR` 查看冻结状态。CPU 接入演练的验收限于配置、控制流、互斥及状态读取。 [接入检查单](Newcomer-Onboarding.md)

## 离线复核全量 P 评测

在已有已封存归一化结果及独立例外清单时，调用同一离线评分入口。归一化结果每条包含录音 ID、金标意图、有序候选、输出索引和状态。需要按全量确认评测口径时，每个名单 ID 恰好一行，未决或无效状态占其对应行。例外清单没有确认条目时使用 JSON 空数组。

```bash
study=studies/speech-aware-evidence-acquisition
roster="$study/docs/receipts/rosters/slurp-test-full-13078-v1.json"
python3 "$study/scripts/analysis/p_test_evaluation.py" \
  --official-test --roster "$roster" \
  --roster-sha256 b925e90ab99727e7d0ff9fc4ec6b7c91a0d86bff0a5b0a4746b9cc98237b19c3 \
  --expected-count 13078 --rows "$sealed_p_rows" --exceptions "$confirmed_exceptions" \
  --out "$p_score_report"
```

报告含有效回复、上游供给、P@1 和 P@3 各自的计数。全系统结果沿用官方 SLURP 语料评分器，按完整 TEST 报告；节点、召回和系统的分数各绑定其策略与评分入口。 [官方评分口径](../research/Research-Summary.md#正式评测口径)

## 正式有限候选训练

真实直接 PG 使用经核验的 Omni 运行封版及其 `finite-pg-experiment.template.json`。新站点从项目的封版登记取得镜像、模板、入口和封包摘要，再用站点宏配置模型、音频、知识、生产者、评分和训练角色。单独锁定实际推理服务身份与训练适配器，复用同一固定训练和评分镜像。下列入口在同一封版及站点配置上运行。公开仓提供 [CPU 演练](#cpu-接入)、[控制器配置示例](../../delivery/system-rl-transition-v1/jev-system-rl/offline-policy-design/finite-experiment.template.json) 和[角色契约](../../delivery/system-rl-transition-v1/jev-system-rl/offline-policy-design/finite-run.md)；独立部署须先获得对应的直接 PG 封版。示例模板不包含直接 PG 封版或现场权重。

1. **登记生产输入。** 原 `formal_rollout.py --prepare-only` 校验录音窗、运行身份、模型及 adapter、预算和历史请求。原 `compile_fresh_generation.py --experiment EXPERIMENT --site SITE` 从准备回执登记输入及策略。使用真实父节点闭包，标签只在离线候选构造和计奖时使用。
2. **评分并逐包消费。** 复用固定镜像的条件动作批量评分入口。`prepare_finite_kit.py --experiment EXPERIMENT --site SITE` 生成常驻消费者配置。独立归档角色验证已封闭材料后发布 READY。消费者按游标顺序训练，分别约束录音数和设备微批的 padded-token 预算。成功 optimizer step 才计入训练进度。
3. **归档与接续。** 原 `checkpoint_archive.py` 核对恢复点的成员摘要及消费水位，再发布完成凭据。中断后按原 guard 和请求账本对账，从已核验的 checkpoint 和配置快照恢复。未知响应保留在账本中。
4. **验收后采用。** D 的配对固定已封存上游报文；system 配对在同一批独立录音上实际执行 DAG。配对评分、人群隔离、恢复点、权重热切和缓存回执各有验收。通过采用门且所有实例回执齐备后，才能接续新代。 [角色配置及入口参数](../../delivery/system-rl-transition-v1/jev-system-rl/offline-policy-design/finite-run.md)

使用真实本地盘存放热缓存、日志和锁。共享输入只读挂载，已封闭结果由独立客户端归档。检查可用字节、比例、inode 和本次预算。推理基线使用固定版本，性能报告以同负载的有限批次从交付到末回执为单位，注明有效录音吞吐、请求吞吐和覆盖。 [运行存储](Hot-State-Storage-Policy.md) · [当前 TP4 性能基线](../../tools/system_rl/instruct_activation/decode-baselines/CURRENT.json) · [性能回执](../operations/p-rollout-inference-performance.md)

## 采用和接续的交付物

| 阶段 | 复现需要保留 |
| --- | --- |
| 开始 | 原配置、解析快照、源码和镜像摘要、数据名单、模型与 adapter、资源和缓存设置 |
| 生产 | 原生输入、请求账本、真实上游路径、动作终止规则、锚概率和 READY |
| 消费 | 包标识、录音分母、提交步数、checkpoint 和独立归档回执 |
| 采用 | 完整评测分母、实际部署身份、指标与门槛、各实例缓存和 adapter 回执 |

新实验用新的运行身份、优化器和游标。同一实验接续使用已封存配置、原资源锁和已验证的消费水位。正式性能优化继承性能锁，对实际变更重验同动作概率、冷暖缓存、更新态和同负载有效吞吐。

## 扩展与验证

| 变更 | 使用既有接口完成 |
| --- | --- |
| 新站点 | 填站点宏和资源绑定，验证固定镜像、挂载、容量、UID、服务与恢复闭包。 |
| 新节点或奖励 | 在原图定义输入、合法动作、停止条件和效用。用作用域、可训练节点、奖励和课程配置接入同一训练器。 |
| 新数据集 | 注册来源、拆分、身份和评分协议。验证录音与标签映射及实际消费者读回，保持划分隔离。 |
| 新精度或推理版本 | 在现有锁上提交差量，按变化复验同动作概率、缓存、更新态和有限批吞吐。 |

从 CPU 契约检查进入真实设备有界验收，再通过正式生产、恢复及热切回执。科学验收在完整 DEV 选模冻结后使用全量 TEST，节点验收绑定实际训练后权重。 [CPU 契约检查](../../delivery/system-rl-transition-v1/jev-system-rl/offline-policy-design/check_finite_contract.py) · [实卡结果与覆盖](../../delivery/system-rl-transition-v1/jev-system-rl/offline-policy-design/engineering-acceptance.md) · [研究评测口径](../research/Research-Summary.md)
