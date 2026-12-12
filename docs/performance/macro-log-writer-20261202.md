# SessionLogStore 同步日志写盘：诊断与最小优化

日期：2026-12-02。范围：仅 `src/macroflow/services/log_store.py` 的目录创建调用；没有 UI、CLI 生命周期、依赖、异步线程或文件持有策略改动。本记录是局部性能证据，不是整体性能、真实 UI 或游戏验收。

## 版本与可复现材料

**独立审查PASS。** 新回归11/11通过；related77项中75通过、2 GUI skip，imports/compile exit0（批次`1796158950483971000`）。独立driver故障/旧实现回放探针2/2通过；审查者逐字节核对主测10070日志+70返回文件、补测10日志+10返回文件，重算全部中位与配对收益，459个已加载文件hash无漂移。日志`.tmp/test-logs/macro-log-writer-review-*`。未重采性能、未运行GUI或全量，不扩大本阶段结论。

- 分支 `private-work`，开始时 HEAD `5cea72e7606f0487e4384f91f387c17bc9b5e943`。已有大量无关 dirty 文件，均保留；HEAD 不代表完整被测树。
- 旧 writer 原始字节 SHA-256：`5171e5bbe9ac4195b0a62af35acc3e47010757b319aab1d5b7a20f23c62e0cfb`。完整快照：[before_log_store.py](macro-log-writer-20261202/before_log_store.py)。
- 新 writer SHA-256：`b7f0bed38ff592547cd7967025d6b1aefb9fa6a2697ec223cec8d33db1946d8b`。性能测量后产品源码没有再次修改。
- Windows 11、CPython 3.13.2，解释器 `C:/Python313/python.exe`。没有安装依赖。
- 主配对入口：[run_benchmark.py](macro-log-writer-20261202/run_benchmark.py)、[test_writer_benchmark.py](macro-log-writer-20261202/test_writer_benchmark.py)。完整输入：[inputs.json](macro-log-writer-20261202/inputs.json)。主测量：[evidence.json](macro-log-writer-20261202/evidence.json)。
- 补充周期入口：[run_flush_cycles.py](macro-log-writer-20261202/run_flush_cycles.py)、[test_flush_cycles.py](macro-log-writer-20261202/test_flush_cycles.py)。补测完整数值：[evidence-flush-cycles.json](macro-log-writer-20261202/evidence-flush-cycles.json)。补测不覆盖主测量的不利样本。
- 原始文件、完整返回数组留在 `.tmp/macro-log-writer/paired/` 和 `flush-cycles/`。文档证据逐文件记录完整字节长度与 SHA-256，包含每对 1000 个独立 pending-flush 文件。比较使用完整 `bytes` 与完整返回 JSON 字节，不只比较行数、摘要或抽样内容。
- 每对记录 `src/**/*.py`、`tests/**/*.py`、当时附件脚本/输入清单的哈希；主测量另记录实际已加载模块文件哈希。每对测前/后与五对之间清单相同。输入显式给定临时根目录、1000 条文字、日期、固定时钟/坐标，writer 没有读取生产日志、真实光标或真实业务文件。不是遗漏生产文件后声称全量业务输入等价。
- 测量后只增加并发返回值断言与并发重复计数回归，未改产品、夹具或测量入口。故最终测试文件哈希与性能证据中的该测试哈希不同；它没有被性能子进程导入。补测增加的脚本/证据也晚于主测量，不冒称一次完全相同的全树快照。

复现（需先获得独占性能窗口，不与其它量测/重负载并发）：

```powershell
& C:/Python313/python.exe docs/performance/macro-log-writer-20261202/run_benchmark.py
& C:/Python313/python.exe docs/performance/macro-log-writer-20261202/run_flush_cycles.py
```

两个 driver 都使用当前解释器启动五个新的 `tests/run_headless.py` 受限子进程；先建日志目录、失效旧 summary/raw，失败传播原退出码，缺失新 raw 会报错，不聚合陈旧结果。每个子进程交错测一对 old/new；第 0/2/4 对 old 在前，第 1/3 对 new 在前。重跑写 `.tmp`，不更新已保存文档快照。

## 诊断先于改动

[旧基线](macro-upgrade-20261202-baseline.md) 的 1000 条约 420 ms 包含构造、夹具、读盘和断言，不能当纯 writer，也不直接与本次结果计算收益。

本次先独立做 cProfile，再做不带 profiler 的五轮拆段诊断。固定时间/坐标使用普通函数，不使用 Mock；真实写入 `.tmp`。事件生成、文件读取、hash 不在拆段计时内；返回数组追加在计时内。构造 1000 store 中位 12.607 ms；1000 event 148.749 ms、trace 151.045 ms、global 166.414 ms；1000 重复事件 0.889 ms（flush 在该诊断块计时外）；单个 pending flush 0.202 ms。诊断与后续主测量的固定时间函数/文本不同，绝对值不横向比较。

独立 event profile：总 168 ms，`_append` 161 ms；1000 次 `mkdir` 累计 47 ms（内部有 999 次 `is_dir`），`open` 50 ms、关闭 43 ms。累计时间互相嵌套，不能相加。证据指向每条都尝试创建已存在目录，而不是格式化或锁。原始 profile 和输入保留：

- [diagnosis-profile.json](macro-log-writer-20261202/diagnosis-profile.json)、[diagnosis-timing.json](macro-log-writer-20261202/diagnosis-timing.json)。
- [profile-event.txt](macro-log-writer-20261202/profile-event.txt)、[profile-trace.txt](macro-log-writer-20261202/profile-trace.txt)、[profile-global.txt](macro-log-writer-20261202/profile-global.txt)。
- [diagnosis.py.txt](macro-log-writer-20261202/diagnosis.py.txt) 是实际运行脚本原字节。复现诊断时将其还原到 `.tmp/macro-log-writer/test_diagnosis.py`，将旧 writer 快照放到同目录 `before_log_store.py`；设置该目录与项目依赖的 PYTHONPATH，通过 headless runner 执行 `test_diagnosis.Diagnosis`。`LOG_DIAG_MODE=profile` 与 `timing` 分开执行。

上游复用核查：[CPython pathlib 源码](https://github.com/python/cpython/blob/3.13/Lib/pathlib/_local.py)、[Path.mkdir 官方说明](https://docs.python.org/3.13/library/pathlib.html#pathlib.Path.mkdir)、[标准库 IO](https://docs.python.org/3.13/library/io.html)。采用现有标准库 `Path.exists/mkdir/open`，只取消已存在文件的冗余 mkdir；不引入库。没有采用持久 FileHandler、队列或异步 writer，因为它们扩大生命周期、错误、Windows 删除/改名和关闭契约，不是解决已证实热点的最小改动。

## 产品改动与边界

旧流程：每次 `mkdir(parents=True, exist_ok=True)` → `exists` → `open/write/close`。

新流程：`exists` → 仅文件不存在时 `mkdir` → `open/write/close`。

- 没有缓存目录、文件存在性或句柄。外部删除文件/目录，下次调用仍检查当前路径并重建；外部截断或改写保留当前内容，不强行重新写 header；已有空文件继续不补 header。改名后的下一条写回原路径，不跟随旧文件句柄。
- 事件、trace、global 文件内容/换行/时间/坐标/返回字符串、30 秒去重窗口、pending summary、锁和顺序不变。CLI `_CliLogStore` 的逐次链接检查完全未动。
- 每次仍完成 `with path.open(...)` 的关闭后返回，保留正常情况下立即读取语义。没有延迟必须的 flush，也没有新增 `fsync`：旧实现本来也没有承诺断电后物理介质持久化。
- `flush()` 仍只写 pending 重复计数，不是新引入的缓冲区 flush/close。CLI `__exit__` 与 AppContext shutdown 原调用不变，无需新 close API。
- 清理仍保护三个当前 session 路径；每条返回后没有持有句柄，原有清理、改名和删除能力保留。
- `OSError` 仍按原实现吞掉，返回 UI 文本但不保证失败的落盘；不扩大到其它异常，也没有重试/兜底。已坏目录和临时写入错误在后续修复后可继续写。
- **TOCTOU 顺序确实变化**：存在性检查从 mkdir 后移到 mkdir 前。缺失文件时，检查与真正 open 之间多了 mkdir；多个独立 store/进程或外部修改仍可能竞争 header/删除路径。本改动没有赋予跨 store/跨进程锁，也没有新增竞态修复。单 store 仍受原锁保护；外部删改与某次写入真正同时发生时，不承诺原实现也未提供的无损/原子性。

## 五对未插桩主测量

计时只覆盖构造/真实公共 API 调用与返回数组收集；输出目录、flush 预置、读盘、完整比较、hash 在计时外。固定当前时间/坐标只用于 old/new 可比；真实锁、格式化、文件 open/write/close 均保留。OS 缓存不清空，不称冷盘。独占窗口已由协调者确认，但 CPU 频率、杀毒扫描、后台 OS 工作没有控制。

| 工作负载 | old wall 中位 ms | new wall 中位 ms | old/new CPU 中位 ms | 五对 wall 改善范围 |
|---|---:|---:|---:|---:|
| 1000 store 构造 | 11.979 | 12.234 | 15.625 / 15.625 | -7.83%–3.23% |
| 1000 独特 event | 166.489 | 119.380 | 171.875 / 109.375 | 18.25%–31.33% |
| 1000 trace，交替 module_detail | 165.668 | 116.602 | 171.875 / 125.000 | 26.46%–33.24% |
| 1000 global，交替 scope | 180.563 | 126.538 | 171.875 / 125.000 | 22.00%–35.91% |
| 1000 重复 event + 最后 flush | 5.335 | 5.394 | 0 / 0 | -10.28%–9.76% |
| 1000 独立 session pending flush | 184.976 | 242.904 | 187.500 / 234.375 | -52.76%–70.43% |
| 同会话 mixed，event/trace/global 各1000 | 1176.346 | 817.798 | 1109.375 / 812.500 | 25.86%–33.72% |

三单流和 mixed 的五对均改善，可确认局部同步 writer 有收益；构造/重复无明确收益。mixed 位于高文件数 flush 工作负载之后，绝对值受上下文影响，不把它与三单流相加推导理论速度。

**不利 flush 样本保留**：old wall 为 `[173.613, 393.865, 178.986, 390.211, 184.976]` ms；new 为 `[265.213, 119.886, 242.904, 115.378, 271.627]` ms。三对退化、两对改善，存在明显次序相关差异。这个负载访问 1000 个预置独立 session 文件，不是一个运行中的 store；目前没有证明噪声具体来自杀毒、缓存或其它 OS 路径，不猜测定论，也不声称纯 flush 提速。

主测量每对完整字节相同：event 88220 bytes/1文件；trace 75107/1；global 87081/1；重复 361/1；独立 flush 合计359000/1000；mixed250408/3。构造不产生日志。每个 workload 返回完整 JSON 字节也相同。

RSS 记录测前/后与进程累计 `peak_wset`，主测量所有块 RSS 增量 0–0.664 MiB；不是独立瞬时峰值。没有测出有意义的内存改善。Windows `process_time_ns` 约15.625ms量化，CPU=0不等于没有CPU成本。全部逐对 wall/CPU/RSS 均见附件，不删不利数据。

### 补测：同一会话重复 → flush 周期

同一暖文件，每轮真实 `event(same)` → `event(same)` → `flush()`，重复1000轮；每对3000次公共API、2000次append，不把事件准备隐藏到计时外。只在计时外创建初始暖文件、读取文件与比较返回；与主样本分开保存。

- 五个 fresh guarded 子进程交错顺序，五对完整文件与返回字节全等，输入/源码测前后及跨对无漂移。
- wall 中位348.186 → 256.246ms；五对改善 `[26.47%, 26.41%, 23.23%, 38.60%, 35.38%]`。
- CPU 中位328.125 → 250.000ms。
- 这是**完整同会话周期**的改善，不是单独 flush 函数的独立耗时；没有用它替换上面的1000独立文件不利样本。

## 正确性与实际检查

TDD：增加现有文件不重复 mkdir 的真实文件回归，再修改产品。修改前10项，9通过、1预期失败；失败记录 `.tmp/test-logs/macro-log-writer-tdd-before.log`。产品改动后10项通过，`.tmp/test-logs/macro-log-writer-tdd-after.log`。之后增加并发返回值与并发相同消息计数断言，最终新回归共11项。

回归覆盖：三流立即读取、缺失目录、删除文件/目录、空文件、外部改写/改名、目录损坏/PermissionError与恢复、非OSError透传、精确30秒去重边界、flush只写一次、清理保护当前三流；真实 `threading.Event/Thread/Barrier` 验证同一锁、顺序/完整文本、返回内容与200次并发重复合并199次。不靠sleep制造性能；并发只承诺单store。

实际命令（根目录）：

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
& C:/Python313/python.exe tests/run_headless.py tests.test_log_store_performance
& C:/Python313/python.exe tools/dev_check.py related tests.test_log_store_performance tests.test_qt_log_store tests.test_cli_logs tests.test_log_preferences tests.test_log_cleanup
```

- 初次 related：Import Linter exit0；76项、74通过、2 skipped，exit0；compile exit0。
- 最终 related：Import Linter exit0（0.265s）；77项、75通过、2 skipped，测试内部5.047s、driver测试阶段6.188s；compile exit0（0.109s）。最终日志 `.tmp/test-logs/macro-log-writer-related-final.log`，详细日志前缀 `dev-check-related-1796158751737921600`。
- 两项 skipped 是既有日志页/模型界面子进程测试，headless 守卫阻止 Qt/Tk widget/app startup；跳过不算通过。
- 主测量5个受限测试各1项通过；补测5个受限测试各1项通过。诊断profile/timing各1项通过，未创建窗口/输入/游戏进程控制。
- 补测driver第一次在启动子进程前因顶层导入benchmark模块而报 `ModuleNotFoundError: No module named 'psutil'`；改为driver只用标准库计算路径，psutil仍只在配置依赖路径的受限子进程加载。原失败日志 `macro-log-writer-flush-cycles-driver-first-error.log` 保留，修复后五对全部通过。

没有运行全量旧超时套件、GUI/离屏QWidget、完整AppContext、真实游戏输入/协议、构建/打包、push或commit。CLI返回码与链接行为由未改的现有CLI测试覆盖。真实生产日志速率、UI信号/绘制延迟、真实任务停止和用户体感未测；本轮不据此宣称整应用提速。产品修改已交回协调者，独立验收结论由新 reviewer 给出。

## 后续热点建议

剩余主要 writer 成本是每条open/close，属于当前立即可读、外部删改和无新增关闭生命周期的契约；本轮保留它。先采集真实日志速率与调用线程，再判断是否值得改变资源生命周期。1000独立session flush的次序差异可单独研究，但不因该人造高文件数负载引入持久句柄、队列或Rust重写。
