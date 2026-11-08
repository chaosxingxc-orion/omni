# Bcap16 真实计时：render 与 HTTP 空窗

1080/1080、单实例 TP4 4 卡；cap8→cap16 的 native_fit capacity wait 累计 531.152→0.010 秒，容器墙钟 847.546→853.491 秒，未见提速。HTTP 活动跨度 535.217 秒，期间零在途 308.309 秒。两次独立运行，不能凭这些值判定 CPU 饱和或因果；累计线程耗时、嵌套 span 及重叠墙钟均不能相加。已有实验价格未知；本分析没有新调用、NPU、编码或新增数据抽样。

cap16 timing 日志 SHA-256 `37b54cd1be2fc492f9b0011e28177b4d64ffdbfee910b0fd507ef134b8784ddc`，normal 模式。实际 release manifest `b354aeb079b424f7e0844b928bd1a83c5e3998044c16ca6a5fc890e40111fa99`，runtime 源 `e41e8615870baade5c2a855e423fc5331129a1dd`。其中 transport.py SHA-256 `b822ad2970c1f2ffddfa5a540be5d71677d08165d33b9a693ad889d90b1bfdbf`，preparation_fit.py `dba54fda1b56b34a2ef2756beb2c13a3dd1a0433d4222bee12230091dad5d945`。配置仅 FIT cap8→16，prepare workers 同为16。

按同线程父子时间区间归属，3240 次 request_render 累计 3935.759 秒：

| 位置 | 次数 | 累计秒 | 源码调用链 |
|---|---:|---:|---|
| FIT 内 | 1080 | 1463.166 | `preparation_fit.execute_contact` → `transport.render_request` → `render_request_with_receipt`；body 传 `fit_requests(rendered_bodies=...)` |
| 发送 transport 内 | 1080 | 1271.600 | `transport.__call__` → `render_request_with_receipt` → HTTP |
| 其他 | 1080 | 1200.993 | 源码对应 `reproduction/ojw/native_request.py` 构造角色接触时 `self._render_request`，用于容量等校验；日志未单独标明调用点 |

由日志的 HTTP 事件合并求活动区间，再与每种 span 的并集求交：308.309 秒零在途期间，至少一个 render 活跃 180.176 秒、native_fit 活跃 196.860 秒、audio_read_encode 活跃 38.451 秒、context_build 活跃 20.209 秒、checkpoint_total 活跃 18.510 秒；这些时间互相重叠。FIT capacity wait 仅重叠约 .005 秒。空窗表示客户端没有 HTTP 在途，不代表设备空闲，也不证明活跃 span 占满 CPU。normal 日志没有 render 内部 session、JSON、base64 解码、散列或调度等待分段，不能从 3935 秒指定哪个函数是主要热点。audio_read_encode 4320 次累计 160.465 秒，包含缓存命中检查和预加载，不能视作 4320 次实际读盘/编码。

可复用的最小候选：`transport._load_audio_part` 缓存已保存原始音频 SHA-256 与 base64；`render_request_with_receipt` 的 raw-speech 分支目前又对返回的 base64 做 `b64decode` + SHA-256，与 payload 的 raw identity 比较。为内部调用提供同时返回已核实 digest 的私有 helper，让该比较复用同一次读取所得、或同一缓存项的 digest，保留路径限制、文件 stat/缓存失效、输入身份校验和现有公开返回值、session/租约检查与所有 receipt；wire body 必须逐字节一致。缓存未命中仍从实际读取字节计算并校验变更；不得仅信任 payload 声称的 digest。已有源码明确存在重复计算，但现有计时无法衡量该候选的实际占比或墙钟收益，尚未实现或声称加速。

下一步只在独立后继树对已封存真实输入做 CPU-only 微基准：分别计量此段的累计/墙钟与命中率，比较优化前后 body 字节、FIT/发送 receipt、拒绝行为；覆盖文件替换、缓存淘汰、并发、身份不匹配和异常。若热度不足或等价性不成立则不改运行路径。不能直接复用三次完整 render：调用目的、session 新鲜度及 receipt 不同；不删除 fsync、guard 或核验，不以扩大 worker/cap 替代测量。
