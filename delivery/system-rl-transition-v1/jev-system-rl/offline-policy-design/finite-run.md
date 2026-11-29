# 有限候选训练的配置入口

在固定镜像或相应主机的部署 Python 中使用，加载工程原有的 `multimodal_jev.local_config`。站点文件为私有 `jev-local-macros-v1` 配置。正式实验优先使用同一份 `finite-experiment.template.json` 依次运行 `compile_fresh_generation.py` 和 `prepare_finite_kit.py`。两者共用登记快照；分阶段模板也可单独使用。实验和站点配置由原有宏解析器读取；解析快照随 kit 保存。包、LoRA、服务凭据和物理路径不发布。

| 入口 | 输入 | 产出及作用 |
| --- | --- | --- |
| `compile_fresh_generation.py --experiment finite-capture-plan.template.json --site SITE.json` | 原采样控制器已登记的 TRAIN roster、分组地址、真实 endpoint 回执、策略及父节点版本 | 在生产者本地登记 `GENERATION.json`。不启动服务，不从事后回包推测本次 run。|
| `prepare_finite_kit.py --experiment finite-fresh.experiment.json --site SITE.json` | 计划摘要、训练部署绑定、候选目标、包间隔、课程阶段 | 打包首代常驻消费者，无需 READY 或 payload。历史单包诊断使用 `finite-diagnostic.experiment.json`，不能发布成正式包。|
| `stage_finite_actor.py /absolute/kit/STAGE.json` | 计算主机真实本地盘、原 trainer/初始权重、已转入的 kit | 在同一文件系统验证依赖和挂载布局后原子发布 TRAIN 配置。之后沿原 guard 调用 `launch_retained_hf_fsdp.py --config <TRAIN.local.json>`。|
| `package_roles.py --config ROLES.json producer` / `archive` | 原控制器登记的 capture roots；独立归档客户端及只读来源 | 原生调用完整后单包封存；独立端完成内容和存储验证后逐包发布 READY。消费使用持久化索引去重和顺序接续；下一包未完成不阻塞已就绪前缀。|
| 原 actor 的 `finite_resident.serve` | READY 和恢复游标 | 同一 worker 消费；每 K 包或尾包保存，终包输出候选通知。没有分差或梯度时不伪造成功 step。|
| 原热切入口 `continuous_policy.activate` | 已提交的候选、实际拟合评分、独立归档凭证及固定的验收人口 | 在触碰服务前核对证据；未过保护项、旧策略不相符、缺少实例或缓存回执，均不能成为新代的生效策略。|

站点宏中的 `TRAINER_BINDINGS` 提供原 trainer 配置及摘要、目标本地目录、当前 boot/guard、逻辑资源到物理路径映射和行为策略引用。实际作业使用同一份具名运行配置生成生产者、消费者及归档角色绑定；不要把示例中的预算或 scope 当作实际测量。真实 `GENERATED.json` 必须匹配预先登记的 run、boot、父请求和 serving 证据，原始标记仅用于离线奖励。

正式输入计划、节点目标及收据是不同事实。在 flow settings 中配置 `packaging.generations_in_run`（缺省 1）；同一课程阶段可连续多代。下一代编译时绑定 `previous_generation_ref` 和 `boundary_checkpoint_ref`，所有实际服务须返回新策略。独立归档端执行 `package_roles.py --config ROLES.json transition`，复用 archive 角色，对决策、父 checkpoint、endpoint、各实例的排空热切与缓存回执对账，发布前代唯一的 `NEXT.json`。消费者保留 worker 和 Adam，局部包序号从零开始、全局 optimizer step 和包链连续。迟到的旧包只存在于旧代命名空间；没有有效接续回执时不切换。中断后取已封闭恢复点，通过原 guard 重建已归档包前缀。CPU 两代协议与固定镜像小模型恢复分别验证；实际两代联调和部署限制见[验收记录](engineering-acceptance.md)。
