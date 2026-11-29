# S1：同一 HF/FSDP8 actor 完成采样与训练

S1 在一组八卡上常驻同一份模型。每次读取锁定 TRAIN 名单的下一个窗口，按录音及 fold 生成 S1 输入。同一提示只做一次 prefill，然后用独立 seed 采四条轨迹。后续 token 分支成批增量解码；原地保存 token 与行为 logprob，组结束释放 KV。冻结 reference 对新动作评分，原 openJiuwen S1 解析器及训练消费者生成奖励和训练输入。优化器更新 LoRA 后，下一窗直接使用内存中的新权重。

本次名单 3,200 条录音，每窗 32 条，G=4，共 100 窗。训练每卡 microbatch 8、累积 2 次。每次成功更新对应 128 条轨迹。初始策略在 32 条真实录音上的 1,448 个动作 logprob 与训练侧重算最大绝对差为 0。运行结果另见[实验总账](https://github.com/chaosxingxc-orion/omni/wiki/Experiment-Tracking)。

已有作业从其训练单元和本地 `hot/resident` 读取状态。不要再次执行启动命令。读结果时，`GENERATED.json` 表示录音的四条轨迹已生成；八卡 `ACCEPTED-COHORT.json` 表示训练输入被接收；只有窗口 `CLOSED.json` 所引用的结果、非零更新数与对应的 `step-N/COMMITTED.json` 才计作已提交的训练步。

新作业使用[部署模板](../../../tools/system_rl/continuous_training/package/rl-ready-window-configuration/RESIDENT-DATASET-DEPLOY.example.json)和[统一宏解析器](../../../tools/system_rl/continuous_training/package/rl-ready-window-configuration/source/config_profile.py)。本地 profile 指定训练基座、精度验收包、数据包和验收报告文件名。将解析后的 JSON 放入新本地作业目录，和模板所列发布文件及输入模板一起交给[打包器](../../../tools/system_rl/continuous_training/package/rl-ready-window-configuration/stage_resident_dataset_training.py)。打包器核对验收包摘要，按锁定录音数与已验收的单窗大小推导窗口数；若显式配置的窗口数不能完整覆盖名单，启动前即报错。输出为不可变的 `TRAIN.local.json`。正式启动器先用相同配置执行无卡 `--check-capture`，再由原 guard 启动常驻 worker。恢复首窗仅适用于原进程已终止、首窗完整封存、尚未进入消费者、数据和策略完全一致的情况；已成功更新的窗口不能走这个入口。

只读[启动验收](../../../tools/system_rl/continuous_training/package/rl-ready-window-configuration/check_resident_training_start.py)接收作业目录和 `--steps 3`。它检查每步的八卡 loss、有效梯度、可恢复 checkpoint、模型和优化器对象身份，再核对第四窗实际动作的策略及摘要。返回 75 表示等待，0 表示通过，其他非零值需检查终态或错误。可指定 `--wait-seconds 900 --receipt <本地证据路径>` 监听事件。验收进程退出不会终止训练。完整训练另看 `resident/END.json`、容器终态及全名单的消费记录。

[训练耗时与优化方案](s1-resident-performance-plan.md)记录了第 2–4 步实测、录音并发、输入准备、训练计算与按成功步数保存 checkpoint 的条件。
