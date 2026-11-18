# Stage 分片并行曲线（2026-11-19）

协议说明见[实验基座 · 分片 CPU stage](../engineering/Experiment-Base.md)。本文件只记录实测数字与“改前/改后同摘要”的证据。

## 口径

- 输入树：`delivery/s1-round02-knowledge-v1`（3.3 GiB，215,022 个键）。这是真实归档树，不是合成目录。
- 阶段：`hash-audit`（每键一次 stat + sha256）。
- 机器：24 个可用 CPU（亲和掩码 ∩ cgroup 配额），数据在本地 ext4，文件全在页缓存中（“warm”）。
- 每条曲线由 `scripts/experiments/stage_bench.py` 一次跑完四个分片数；`identical_output: true` 表示四个分片数产出的 `merged_sha256` 相同。
- 耗时只算墙钟：`plan`、`run`、`merge` 分别计时，`wall` 是三者之和加固定开销。不把缓存命中或调用次数当吞吐。

## 改前 / 改后对照

四个分片数上 `merged_sha256` 都是 `2ca5e9868d24…`（与改前相同），所以下表是同一答案的耗时变化，不是答案变化。

| shards | plan 前→后 | run 前→后 | merge 前→后 | wall 前→后 | 加速比 |
|---|---|---|---|---|---|
| 1 | 4.39 → 0.92 | 34.29 → 34.74 | 5.38 → 1.90 | 44.07 → 37.56 | 1.00 |
| 4 | 4.46 → 0.93 | 10.03 → 10.14 | 5.54 → 1.97 | 20.03 → 13.05 | 2.88 |
| 16 | 4.58 → 1.00 | 1.82 → 1.85 | 5.58 → 2.03 | 11.98 → 4.88 | 7.70 |
| 32 | 4.64 → 1.08 | 1.61 → 1.59 | 5.62 → 2.07 | 11.87 → 4.73 | 7.94 |

“前”取自 pass 2（同一棵树、同一组分片数，全部 warm），“后”取自 pass 4（plan 与 merge 改写之后）。两遍的 `run` 基本不变，说明改的确实只有两个固定成本。

改前的结构问题：`plan` 与 `merge` 在四个分片数上几乎不动（4.4s / 5.5s），而 `run` 从 34s 掉到 1.6s。分片越多，固定成本占比越高——32 分片时 merge 是 run 的 3.5 倍，继续加核不会更快。

改后残余：32 分片 `merge` 2.07s，其中 `json.loads` 约 1.23s，是键序检查本身需要的解析，不是浪费；`plan` 1.08s 是一次不可省的全树遍历（排序只占 0.15s）。

### 改了什么

1. **merge 搬运字节而不是重建。** 分片文件已经是 `canonical(record)+"\n"`，且摘要已对回执核验过，所以 k 路归并直接按稳定键序写出分片自己的行；解析只保留给键序检查。原先对每条记录再跑一次 `canonical()`（1.86s / 32 分片，等价于把已规范的字节重新编码）被删掉。
2. **`folds` 契约去掉第三遍读。** 需要整份折叠的 stage 声明 `folds = True`，merge 把流过的记录直接交给 `report()`；不折叠的 stage（如 `hash-audit`）从不物化合并记录——这也是百万级键审查内存有界的原因。改前 `hash-audit` 的 `report()` 返回 `None`，却仍然把 215k 条记录全部读进内存只为丢弃（1.34s）。
3. **`plan` 的键遍历不再构造 `Path`。** `os.walk` 已经返回由 root 拼出的路径，`Path(directory, name).relative_to(root)` 每个文件分配一对 Path 对象；215k 文件上它占 3.9s 遍历中的 3.5s。改成字符串切片后遍历 0.30s，键逐字节相同。
4. **`verify` 从自己那一遍折叠。** 只有超过 20 条不匹配而被截断的那一遍才会重读，因为部分折叠不是答案。

## `worker_kind` 的效果（leak-scan）

`leak-scan` 每键一次纯 Python 正则扫描，持有 GIL，线程帮不上忙，所以声明 `worker_kind = "process"`。分片曲线会低估它——`run_stage` 把 CPU 均分给各分片，`shards=1` 也已经拿到全部 24 个 worker。直接扫线程数才说明问题（6811 个文件的仓库，`merged_sha256` 三点相同 `347e580e0431…`）：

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

输出含每个点的 `plan/run/merge/wall` 秒数、`cpu_parallelism`（各分片服务时间之和 / 墙钟）、`peak_rss_bytes`、`workers`、`merged_sha256`、`keys_sha256`，以及相对 `shards=1` 的 `speedup_vs_single`。任一 `merged_sha256` 不一致时脚本以非零退出，曲线不作数。

`run_root` 必须是本地文件系统：`stage_bench.py` 与 `stage.py` 都在写第一字节前拒绝共享/网络/只读挂载。

## 未完成范围

`delivery/` 全域（14M 文件 / 616 GiB）的曲线不在本文件：那棵树在共享盘上，按存储规约受影响主机不写共享运行态，扫描需要独立客户端，属设备受限项。本文件所有数字来自本地 ext4 上的真实子树，不代表共享盘上的吞吐。