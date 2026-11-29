S2 筛样容器只读挂载一次组装好的 input 目录。将 screen_slot_outputs.py、materialize_slot_sample.py、S2-OUTPUT-SAMPLING.json、source/s1_reply_parser.py 及原版 recording_workflow.py、s2_block_eval.py 平铺到目录中。两个业务 parser 模块 slot_stages.py、slot_stage_knowledge.py 使用冻结 S1/S2 发布版本；以 CONFIG.json.parser 绑定的摘要为准，不从开发分支自动取最新版。CONFIG.json 由现场配置提供，另绑定 SDK 版本、工作流摘要、候选数据集、采样策略与服务布局。运行环境使用已经验收的 openJiuwen 固定镜像。

正式名单取冻结 S2 的真实输出分组，按配置无放回抽样。训练读取生成的 DATASET.json；调整筛样策略须生成新名单，不能改写在用名单。服务站点、原始录音、请求和逐条回包留在现场。
