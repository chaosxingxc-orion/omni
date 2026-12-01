# Stage 并行曲线（2026-11-19）

协议说明见[实验基座 · 分片 CPU stage](../engineering/Experiment-Base.md)。本文件只记录实测数字与“改前/改后同摘要”的证据。

## 口径

- 输入树：`delivery/s1-round02-knowledge-v1`（3.3 GiB，215,022 个键）。这是真实归档树，不是合成目录。
- 阶段：`hash-audit`（每键一次 stat + sha256）。
- 机器：24 个可用 CPU（亲和掩码 ∩ cgroup 配额），数据在本地 ext4，文件全在页缓存中（“warm”）。
- 每条曲线由 `scripts/experiments/stage_bench.py` 一次跑完四个分片数（plan → run → merge → verify）；`identical_output: true` 表示四个分片数产出的 `merged_sha256` 相同且每次 `verify` 都 `ok`。
- 耗时只算墙钟：`plan`、`run`、`merge`、`verify` 分别计时。不把缓存命中或调用次数当吞吐。

## 最终曲线（全部四项）

四个分片数上 `merged_sha256` 都是 `2ca5e9868d24…`，`verify` 都是 `ok: true, checked: 215022`：这是同一答案的耗时变化，不是答案变化。由 `stage_bench.py` 一次跑完（`identical_output: true`）。

| shards | plan | run | merge | verify | wall | run 并行度 |
|---|---|---|---|---|---|---|
| 1 | 0.94 | 1.72 | 0.82 | 2.55 | 6.03 | 1.0 |
| 4 | 0.95 | 1.31 | 0.90 | 2.53 | 5.68 | 2.44 |
| 16 | 0.94 | 1.25 | 0.97 | 2.52 | 5.69 | 10.89 |
| 32 | 1.06 | 1.17 | 0.98 | 2.53 | 5.75 | 16.35 |

改动前同一棵树、同一分片数：`wall` 44.07 / 20.03 / 11.98 / 11.87s。现在整条流水线（含 verify）在任何分片数下都是 ~5.7s：`shards=1` 从 44.07 到 6.03（7.3 倍），`shards=32` 从 11.87 到 5.75（2.1 倍），曲线已经基本拉平——继续加核不再缩短墙钟，剩下的是三遍全树遍历（plan 列键、run 记录、verify 重算），每遍都要读同一批 inode。

`run` 只从 1.72s 走到 1.17s，因为 `shards=1` 已经拿到全部 24 个进程 worker——分片与线程是两个正交旋钮，`shards` 加的是“分片之间”的并行，分片内部由 `--threads` 决定。`verify` 同理，几乎不随 `shards` 变化，因为它只读合并文件、自己按 `--threads` 映射。

## `worker_kind` 是实测声明，不是风格选择

`hash-audit` 的每键工作看起来像 I/O（读文件），最初声明为 `"thread"`。实测否定：

| workers | threads（`shards=1`） | processes（`shards=1`） |
|---|---|---|
| 1 | 20.72 | 20.23 |
| 2 | 34.14 | — |
| 4 | 33.96 | 5.53 |
| 8 | 34.02 | 3.23 |
| 24 | 34.82 | 1.93 |

线程比单线程**慢 1.7 倍**，进程 10.5 倍加速。原因在树的形状：93.34% 的文件小于 2 KiB，记录成本主要是 `open`/`lstat`/路径切片这些持有解释器锁的调用，不是读字节。结论写进代码注释与 `worker_kind = "process"`，并由 `test_the_hash_audit_is_process_mapped` 钉住——回执里出现 `"thread"` 就说明有人没重新测量就改了声明。

## 逐项改了什么（每项都单独测过）

1. **`record()` 一次 `lstat` 判类型。** 原来写成 `is_symlink` / `isdir` / `isfile`，同一 inode 被 stat 最多四次；215k 文件下单线程 `record` 15.05s → 7.71s，输出逐字节不变（4000 键与全部 215,022 条合并行零 mismatch）。`mode` 本来就在手上，分支直接读它。
2. **批大小由计划键数推导。** 固定 `batch=256` 让 240 键的分片变成一个任务，8 个 worker 退化成串行：0.875s（batch 256）对 0.138s（batch 3）。`_batch_size(items, workers)` = `min(256, items // (workers*8))`，同时给大分片设上限，避免缓冲发不出去的记录。
3. **merge 只解析键。** 合并是按稳定键序搬运分片自己的行，键以外的字节没人读；`json.loads` 215k 行 1.14s 对 `scanstring` 只取键 0.22s，merge 1.87s → 0.81s。规范 JSON 键有序，所以只有行首真的是 `{"key":"` 时走快路径，`folds` 的 stage 仍强制整条解析。
4. **verify 用同一套 worker 机制重算。** `verify_record` 就是“再算一遍 record”，所以和 run 一样映射到进程池；父进程仍按文件序走键，负责键序检查、20 条上限与 `checked` 计数，因此答案与串行完全一致（`test_verify_over_workers_gives_the_serial_answer`）。父进程只解析键，把行字节交给 worker 解码（省 1.25s）。
5. **原 `plan` / `merge` / `folds` 三项（上一轮）：** merge 搬运字节而不是重建（1.86s 的重复 `canonical()` 删除）；`folds` 契约去掉第三遍读（1.34s 的无用物化删除）；`plan` 的键遍历不再构造 `Path`（3.9s → 0.30s，键逐字节相同）。

### verify 的宽度曲线（215,022 键，`shards=1` 的运行目录）

| threads | verify |
|---|---|
| 1 | 10.91 |
| 2 | 6.19 |
| 4 | 4.03 |
| 8 | 2.86 |
| 16 | 2.60 |
| 24 | 2.62 |

串行 10.91s → 24 路 2.62s（4.2 倍），并已进入收益平台。默认宽度取 `min(available_cpus(), keys // 8)`：5 条记录不值得 fork 24 个进程，而显式 `--threads` 仍然可以强制并行（`test_verify_over_workers_gives_the_serial_answer` 与 `test_verify_limits_the_parallel_width_to_the_work` 分别钉住这两侧）。

## 第三条热点为什么不是 `prepare` 的 artifact 核验

计划里原写的第三条是 `state.py` 的 `file_hash` / `verified_file`——`runtime.prepare()` 在 `for artifact in requested:` 里串行调用它。实测后不改，理由不是“看起来快”：

- 数量由配置决定，不由目录枚举：公开仓两份实验模板分别声明 1 个和 0 个 release artifact、0 个 task artifact；`delivery/` 下 18 份 2 MiB 以下的 JSON 没有一份带 `experiment` 段（都不是实验配置）。真正跑起来是几十个文件，不是 215k。
- 单文件 sha256 在本机实测 1.2 GiB/s（256 MiB 0.22s），几十个文件合起来在百毫秒量级。
- 大于 1 MiB 且显式 `immutable: true` 的资产本就复用 stat 收据，不重算。

因此第三条热点选的是 `verify`（10.91 → 2.62s），并把 `prepare` 串行这件事写进基座文档：真出现数百个 artifact 的配置，再按同一套 worker 机制映射并附改前/改后墙钟。

## `worker_kind` 的另一端（leak-scan）

`leak-scan` 每键一次纯 Python 正则扫描，同样持有 GIL，声明 `worker_kind = "process"`。分片曲线会低估它——`run_stage` 把 CPU 均分给各分片，`shards=1` 也已经拿到全部 24 个 worker。直接扫线程数才说明问题（6811 个文件的仓库，`merged_sha256` 三点相同 `347e580e0431…`）：

| threads | run | wall |
|---|---|---|
| 1 | 18.37 | 18.78 |
| 4 | 5.10 | 5.49 |
| 24 | 3.12 | 3.55 |

`run` 阶段 5.9 倍。同一份工作的分片曲线（`shards` 1/4/8/16 → run 3.12/2.09/1.54/1.94s）只显示 2 倍，因为它已经从一个并行的起点出发。

## 复现

```bash
python3 scripts/experiments/stage_bench.py --stage hash-audit \
    --root delivery/s1-round02-knowledge-v1 --run-root /var/tmp/stagebench/runs \
    --shards 1,4,16,32 --output /var/tmp/stagebench/curve.json
```

输出含每个点的 `plan/run/merge/verify/wall` 秒数、`cpu_parallelism`（各分片服务时间之和 / 墙钟）、`peak_rss_bytes`、`workers`、`merged_sha256`、`keys_sha256`、`verify_ok`、`verify_checked`，以及相对 `shards=1` 的 `speedup_vs_single`。任一 `merged_sha256` 不一致或任一 `verify_ok` 为假时，`identical_output` 为假、脚本以非零退出，曲线不作数。

`run_root` 必须是本地文件系统：`stage_bench.py` 与 `stage.py` 都在写第一字节前拒绝共享/网络/只读挂载。

## 未完成范围

`delivery/` 全域（14M 文件 / 616 GiB）的曲线不在本文件：那棵树在共享盘上，按存储规约受影响主机不写共享运行态，扫描需要独立客户端，属设备受限项。本文件所有数字来自本地 ext4 上的真实子树，不代表共享盘上的吞吐。
