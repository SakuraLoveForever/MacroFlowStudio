# 任务启动与停止：真实服务调度切片诊断

日期：2026-12-02。状态：**第3轮独立review PASS；前两轮FAIL与返工证据保留。没有修改产品，本阶段仅提交诊断证据。**

独立复验合同11/11通过（含40种缺字段拒错），related75/75、0skip，imports/tests/compile均exit0；派生审计复算完全一致，29文件SHA、45计时样本、9profile记录、事件/输出hash、全部表格及18份profile文本核对通过。日志`.tmp/test-logs/task-latency-review3-*`及`dev-check-related-1796160608589153000.json`。未重采性能、未运行GUI/完整业务；PASS不扩大下述测量边界。

## 结论与边界

本轮补测了真实 `PlaybackService`、`MacroPlayer` 的 `Thread` / `Event` 生命周期，不再把 `WorkflowRunState` 的 1000 次状态迁移当成任务启动延迟。五个 fresh 受限进程各测九个负载，全部完成；服务壳层未出现足以支持产品优化的热点，因此本片段不改产品。

**这些数值仍不是完整 AppContext 启动、业务脚本、工作流或游戏端到端性能。** 真实业务准备、输入、协议、截图和完整 AppContext 初始化均没有运行。`script_adapter_complete` 和 `workflow_adapter_complete` 刻意替换了业务 runner，只测服务适配层；不能将其中约 0.2 ms 称作“脚本/工作流启动只需 0.2 ms”。

`AppContext.stop` 也不是全链异步：虽然 `playback.stop(wait=False)` 只请求取消，之后仍在调用线程同步运行 recovery、定时插件及各可选服务的停止逻辑。真实临时快照取消中位 1.4203 ms；活动 supervisor 的最多 2 秒 join、在途业务锁、协议状态和真实日志接收方仍未计时。可选服务的阻塞锁是当前源码中的静态风险；原锁合同仅覆盖先前interval回调、playback取消及最终stop状态，未证明观测时已经尝试获取可选服务锁，也未实测竞争锁阻塞。

## 版本、输入和复现

- 分支 `private-work`，HEAD `e7569bf33d77e1d2323808725d7f14bd6c50789f`。大量任务前 dirty 文件保持原样；HEAD 不代表完整被测工作树。
- CPython 3.13.2，`C:/Python313/python.exe`，psutil 7.2.2；QtCore 通过既有 PySide6 使用。没有安装依赖。
- 精确入口：[run_benchmark.py](macro-task-latency-20261202/run_benchmark.py)、[测量与生命周期合同](macro-task-latency-20261202/test_task_latency.py)、[driver 合同](macro-task-latency-20261202/test_driver_contract.py)。
- [有效计时原始证据](macro-task-latency-20261202/evidence.json) 保存 5×9 样本、全部纳秒事件序列、sequence/output SHA-256、wall/CPU/RSS、Python 版本及 29 个必要 owner/driver/fixture 文件的逐项 SHA-256。前后及五轮之间一致；聚合 `568c234d54902c2dac369135171c2cfe055500276407a72546b0568e2b0fffec`（`sha256(json.dumps(manifest, sort_keys=True).encode())`）。不是整个源码树指纹，也不声称覆盖未执行的全部导入模块。
- 恢复快照输入只读取 `workflows/20261116_001542.json`（47 步，31,478 bytes），从未执行其中任何步骤。`snapshot=lambda: deepcopy(input)` 是固定 JSON 输入的替身，不是完整业务 session 的快照生成成本。
- 纯计算 job 为 `sum((i*i) % 65521 for i in range(4096))`。相同负载的五个输出 hash 一致。暂停后取消在真实 `wait_while_paused` 中抛出 `PlaybackStopped`，故其结果为空；异常负载结果也为空且核对真实诊断文件中的 `ValueError`。
- 临时输出 `.tmp/macro-task-latency/`；测试日志 `.tmp/test-logs/macro-task-latency-*`。计时前获得协调者独占确认；采样期间没有其它主动测试、渲染或采样。没有启动 `run.bat`、EXE、QApplication、QWidget、Tk、offscreen UI、游戏或协议请求。

复现（根目录，先确保独占，二者依次执行）：

```powershell
& C:/Python313/python.exe docs/performance/macro-task-latency-20261202/run_benchmark.py
& C:/Python313/python.exe docs/performance/macro-task-latency-20261202/run_benchmark.py --profile
```

driver 只经 `tests/run_headless.py` 启动 fresh 测试进程。重新运行会更新本地 `.tmp`，不会更新本文的证据快照。它先清除本轮明确命名的 raw 和旧 summary，子进程非零立即失败；缺 raw、nonce/index 不符、源/输入漂移或缺负载均拒绝汇总，不会读取旧 raw 充数。

## 当前真实调用顺序

### 启动

1. `ui/qt/context.py:1987 start_script`：脏源同步/按需保存、引用脚本分支、Python 源刷新、动作定位及 validation，再进入 `_play_script`。这些实际业务准备未测。
2. `context.py:2155 _play_script`：busy/录制/裂隙/恢复检查，后台策略、窗口激活、全局守卫挂接和执行分辨率处理，再调用服务 `start_script`；成功后还会同步 sound/interval arm。窗口、守卫识别、声音及 resolution 相关路径未测。
3. `context.py:2277 start_workflow`：非阻塞启动锁、Python build/running/owner 检查，`adventure_cleanup_blocker(..., retry_cleanup=True)`，Python workflow 生成/预览、单步选择及冒险 owner 交接，再进入 `_launch_workflow`。Python 生成服务、恢复准备和业务 owner 清理未测。
4. 服务 `playback.py:585 _start`：RLock 内核对 restart generation/running；真实 `player.reset`；写 label/token/diagnostics；清 `_finished`；**同步调用 started 事件接收方，然后才创建并启动 Thread**。因此实际 AppContext started 回调的写日志与 status signal 接收方也可能增加调用线程成本。本测量用轻量 trace callback，不包含完整 `AppContext._on_playback_event`。
5. 真实 worker `_run_job`：`private_execution_scope`、`_enter_focus`，随后进入 job。job gate 只用于保证可重复握手，不使用 sleep，也不以缩短等待制造收益。

### 请求停止、完成与清理

1. `context.py:2640 stop`：取消 Python build/丢弃待重启请求；先同步发 workflow_stopping/stopped（业务信号接收方成本未测）；随后 `playback.stop()`、`recovery.cancel()`、逐个插件 stop。
2. `playback.py:524 stop`：RLock 内递增 generation、恢复 guard paused 状态、真实 `MacroPlayer.stop()` 设置 stop/resume Event；默认不 join。`wait=True` 分支会 join 最多 10 秒，未用来代表 UI stop 返回成本。
3. worker 自然观测 stop，或真实暂停等待被 stop/resume Event 唤醒；`_run_job` 将其归为取消。
4. `_run_job` finally：先 `_leave_focus`，再关闭 private scope；必要时同步保存失败诊断；**在 worker 内同步发 finished**；清 workflow id、恢复插件轮次；最后 `_finished.set()`。finished callback 内 `running` 仍可能为真，不能当作线程已退出。
5. 外部 `wait(timeout)` 先等 `_finished`，再按同一 timeout 预算 join 入口 worker；本轮以 wait 返回且 `running=False` 作为服务 settle 点。
6. 真实 AppContext finished 回调还会 disarm、恢复 resolution、写日志/通知、清 script scopes/guard/restart handler、调用 `recovery.finish`，并可能安排 150 ms 的状态补偿 timer。本轮没有运行完整回调或 timer；只执行真实 `GuardService.clear()`（两个惰性条目）和 paused 清理。因此表中的 settle 不是所有业务资源已释放。

本轮 QtCore 合同用显式 queued signal 将真实 service workflow token/event 交给 owner 线程和真实 `WorkflowRunState`。这是接收边界合同，不是完整 AppContext 信号 wiring 或窗口响应实测。合同的 finished callback 用 Event 暂留清理，确认 worker 仍活着、wait(0) 为假、stopping 不提前 settle、重启被拒绝；释放后再启动新 run，旧 finished 不覆盖 completed。

### context 同步停止链的具体风险

| Owner | 当前行为依据 | 本轮证据与未覆盖 |
|---|---|---|
| `services/recovery.py:163 cancel` | RLock 分离 supervisor；随后同步 `supervisor.cancel()` 与 `stop_thread()` | 空 supervisor 分支真实执行；另外测真实临时快照取消 |
| `execution/recovery.py:203 cancel`, `:238 stop_thread` | cancel marker touch、强制 snapshot/deepcopy/JSON write/replace；监视线程已有 ident 时 `join(2)` | temp 文件确实写盘且取消快照/marker核对；不启动 health/watchdog，活动 join未计时 |
| `services/interval_plugins.py:313 disarm_all` | 顺序调用各 plugin.disable（每个真实锁），最后同步 on_state | 八个 armed plugin真实解除；当前无 competing worker，UI on_state由trace替代 |
| `services/warehouse.py:259 stop` | `_claim_lock` 内设置 revision/Event，outfit.stop 还取 condition | 未构造服务或操作仓库，竞争锁与实际inventory未测 |
| `services/rewards.py:512 stop_loop` | 停 generation/Event；enabled 时调用 `_persist_loop(False)`，再 `_emit` | 本轮不运行真实设置持久化/通知；在途请求按代码保留等待，不等于已释放 |
| `execution/adventure_plugin.py:461 stop` | lifecycle/session锁均非阻塞；成功时同步 `_finish_stop`，后者调用 session.stop/battle_exit.cancel；恢复可能继续pending | 未运行房间/进程/协议；非阻塞取锁不代表清理分支零成本 |
| `services/forever_land.py:125 stop` | `with self.lock` 后更新状态并 client.stop | 合同真实调用owner stop方法，使用真实RLock和仅Event的client边界，覆盖先前interval回调及最终停止；没有acquire尝试边界，未实证等待锁。阻塞风险只依据源码，真实客户端/竞争时长未测 |
| `services/adventure_sweep.py:122 stop` | `with self.lock`，client.stop 后同步 `_set_status`/日志 | 当前活动client、回调和锁等待未测 |
| `services/collection_vouchers.py:208 stop` | client.stop、状态更新、同步 `_log_result` | 本轮未测日志/持久化接收方 |
| `services/workshop.py:133 stop_core`, `:291 stop_power` | `_lock` 内取消client；power另有同步日志 | core在默认stop链；power只在stop_rift_dispatch=True；两者未测 |
| `services/rift_dispatch.py:63 stop` | `with self.lock` 内client.stop/状态修改 | 仅stop_rift_dispatch=True分支；未测 |

以上是当前 owning source 的静态依据，不将未执行方法填成“0 ms”。没有因为发现阻塞锁就盲目把整条 stop 链搬到后台；那会改变重启、owner交接和错误处理契约，需要真实业务证据与独立方案。

## 五轮有效计时

单位 ms，均为五轮中位数。每轮在同一固定负载顺序运行九项，不清 OS 缓存。首项新进程的第一个 playback worker 创建与后续热路径不同，**禁止跨行当优化前后比较**。

| 负载（壳层切片） | 启动调用返回 | 真实worker进入 | stop请求至返回 | stop请求至外部确认settle | stop返回至外部确认settle | 计时块wall中位（min–max） |
|---|---:|---:|---:|---:|---:|---:|
| background正常完成 | 0.6503 | 0.6314 | — | — | — | 1.0755（1.0523–1.3805） |
| script适配层，业务runner隔离 | 0.2487 | 0.2318 | — | — | — | 0.6008（0.5395–0.6769） |
| workflow适配层，业务runner隔离 | 0.1988 | 0.1811 | — | — | — | 0.7397（0.6603–0.8322） |
| background取消 | 0.1630 | 0.1466 | 0.0040 | 0.3041 | 0.3001 | 0.5133（0.4300–4.0707） |
| 真实暂停/恢复 | 0.1630 | 0.1458 | — | — | — | 0.5683（0.5233–3.0965） |
| 真实暂停后取消 | 0.1642 | 0.1436 | 0.0071 | 0.1095 | 0.1024 | 0.3734（0.3144–0.4389） |
| 异常及真实临时诊断文件 | 0.1648 | 0.1502 | — | — | — | 1.7444（1.5505–1.8756） |
| context.stop：无supervisor、8个interval | 0.4409 | 0.4245 | 0.0276 | 0.3412 | 0.3068 | 0.8062（0.5618–1.0041） |
| context.stop：真实47步temp恢复快照、8个interval | 0.1978 | 0.1816 | 1.4203 | 1.4306 | 0.0103 | 1.6756（1.4223–2.3183） |

命名 `context_stop_idle` 指 recovery 无supervisor、无可选业务服务，并非 playback 空闲；这两行都取消一个真实正在等stop Event的worker。context原方法以既有测试的 unbound SimpleNamespace 夹具方式调用，没有初始化真实AppContext。

计时定义与限制：

- `start_request` 紧邻真实 service start 调用；`worker_enter` 在真实 worker 的纯计算 job 第一条语句记录。worker可以在start返回前进入，表中次序不是错误。
- 每轮都在worker有界gate处验证一次busy拒绝，返回中位约0.008–0.017 ms。trace保存请求/返回、callback线程角色、finished时running和最终settle。序列本身逐样本hash，线程调度允许时序不同；不要求所有sequence hash相同。
- 普通取消的stop→settle包含worker被唤醒后固定4096项纯计算、真实finally/回调、外部wait/join、trace/调度成本。暂停后取消在wait_while_paused直接抛停止异常，所以不运行该计算。两者不是等负载性能对比。
- 三个stop阶段分别为`stop_return-stop_request`、`worker_settled-stop_request`、`worker_settled-stop_return`；**每个样本先相减，再对五个差值取中位数**，不是两个已汇总中位数相减。`worker_settled`记录于调用方真实wait/join成功并核对running之后，是外部确认时刻，不是精确的线程退出时刻。
- “stop返回至外部确认settle”只表示调用方余下的观察/同步区间，**不是实际剩余cleanup执行时长**。快照负载的五个`guard_cleared`全部早于`stop_return`，所以其0.0103 ms尤其不能解释成清理用了0.0103 ms；另三种stop负载该guard记录均晚于返回。这不覆盖未执行的业务资源清理。
- 计时块wall/CPU从patch上下文前至finally `service.stop(wait=True)` 后，包含busy/暂停握手、trace及等待；构造service/guard、读取输入、首次temp snapshot写入、最终结果读取/hash/assert在该块之外。各专用request切片仅取两个trace点差。没有用sleep模拟性能收益。
- 五轮没有排除不利样本。普通取消的启动最慢3.6996 ms、worker进入3.6810 ms；暂停/恢复启动最慢2.6090 ms；context快照stop返回范围1.2218–1.9519 ms。绝对值受调度和文件缓存影响，不外推硬件或真实业务。
- 九项单个块的 `process_time_ns` 中位数均为0；Windows该时钟约15.625 ms量化，表示低于采样分辨率，不表示零CPU。原始CPU数值完整保存。
- 进程测前RSS约97.55–98.48 MiB；累计peak_wset最大98.51 MiB。首项RSS增量约100–104 KiB，后续单块约0–48 KiB。这是受限测试进程的前后RSS和累计峰值，不是每条路径独立峰值，更不是完整应用/游戏占用。
- MacroPlayer构造、stop、pause/resume、Event等待和所有Thread/锁均真实运行。唯一通用OS隔离点为`player.core.input_dispatcher = lambda: None`，防止reset触达全局输入dispatcher；沿用既有测试隔离该边界的模式。没有替换sleep、Thread.start/join、服务stop、完成事件或计时器。
- 失败诊断真实走 `PlaybackDiagnostics.save`/`storage._write_json`，仅将`storage.BASE_DIR`定向到该轮临时目录；没有写用户日志。业务active guard识别、输入锁guard、协议或游戏cleanup均未执行。

## 独立profile与失败记录

[profile原始摘要](macro-task-latency-20261202/profile-evidence.json) 和九组 `*-owner.txt` / `*-worker.txt` 保存于附件。profile不与有效计时混合，插桩总时长不当性能数值；`owner`/`worker`是**启用profiler的会话入口**，不是可靠的每线程独占归因。当前CPython的记录中，owner会话也出现worker函数，因此只作调用关系与相对热点定位。

- 首次并发启用owner/worker两个cProfile实例失败，`ValueError: Another profiling tool is already active` 导致握手超时；driver exit 1，没有生成成功summary。失败日志 [first-profile-failure.txt](macro-task-latency-20261202/first-profile-failure.txt) 保留。这与 [CPython上游嵌套profiler issue](https://github.com/python/cpython/issues/110770) 描述的冲突一致。
- 诊断脚本改为两次独立probe：先owner会话，再worker入口会话，不并发启用profiler。随后profile exit 0。首次计时与旧driver源码完整保留于 `.tmp/macro-task-latency/archive/timing-v1/` 和 `archive/test_task_latency-v1.py.txt`；因附件源码改变，重新跑全部五轮，本文只引用重跑后的同源有效组，没有择快混算。
- temp恢复快照profile显示真实`context.stop → recovery.cancel → supervisor.cancel → _save`，包含deepcopy/JSON write/replace/touch。这说明该同步成本确实存在，不是把no-op callback记成完整stop；但约1.4 ms的当前局部绝对成本不足以支持修改产品。
- 异常worker会话显示`_save_diagnostic → PlaybackDiagnostics.save → save_execution_failure → storage._write_json`，确实落到临时文件；正常worker大头为本probe固定计算/握手，未发现应改造的服务壳层CPU热点。

## 复用依据

实现诊断前核查官方现有能力：[Python 3.13 threading](https://docs.python.org/3.13/library/threading.html) 已提供Thread、Event与有界join；Event是协作取消通知，线程不会被强制中断。沿用产品现有机制，没有另装执行器/取消框架。

[Qt线程同步文档](https://doc.qt.io/qt-6/threads-synchronizing.html) 与 [Qt ConnectionType](https://doc.qt.io/qt-6/qt.html#ConnectionType-enum) 说明queued连接在接收线程事件循环处理。QtCore合同明确使用queued连接并核对owner线程；仅为合同按需创建QCoreApplication，退出时只删除本测试自己拥有的app，不销毁调用方已有实例。不据此宣称窗口绘制/帧率已验收。

先查询现有graphify图的PlaybackService调用关系，再核对上述当前源码；图仅作定位，不作为当前源码行为证明。既有夹具优先复用`test_plugin_stop_isolation`的unbound-context方式、`test_playback_wait_lifecycle`的入口worker等待契约和现有input_dispatcher隔离方式。无新第三方依赖、无新通用框架。

## 验证与交接

实际执行命令（根目录）：

```powershell
$env:PYTHONPATH = "$PWD/docs/performance/macro-task-latency-20261202;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY = "$PWD/.tmp/hypothesis"
& C:/Python313/python.exe tests/run_headless.py test_driver_contract
& C:/Python313/python.exe tests/run_headless.py test_task_latency.LifecycleContracts
& C:/Python313/python.exe tools/dev_check.py related test_driver_contract test_task_latency.LifecycleContracts tests.test_playback_wait_lifecycle tests.test_playback_emit_errors tests.test_playback_shutdown_nonblocking tests.test_playback_resume_guard tests.test_plugin_stop_isolation tests.test_workflow_run_state
```

- driver最初红测因未创建`run_benchmark`模块报ImportError，日志`macro-task-latency-driver-red.log`；实现后4/4通过。
- 真实生命周期合同2/2通过：QtCore queued/state/cleanup/restart与context取消顺序及最终可选服务停止。旧测试名`test_context_stop_can_wait_on_real_optional_service_lock`仍保存在冻结测量源中以保持原始证据身份，但该名字不是锁阻塞证据；其`before_optional`只由更早的interval回调触发。
- 有效计时5个fresh进程各1项Measurement通过（每项9负载），单独profile进程1项通过（每负载两次会话）。五轮源/输入无变化，输出断言通过。
- related：**70/70通过，0 skipped**；Import Linter exit 0（0.247 s）、测试exit 0（5.850 s，unittest内部4.764 s）、compile exit 0（0.112 s）。记录`.tmp/test-logs/dev-check-related-1796159640926455000.json`及同名前缀imports/tests/compile日志；总入口`macro-task-latency-related.log`。
- 没有运行全量已知超时集合、完整AppContext初始化、真实业务启动/停止、GUI、游戏/协议、native输入锁、活动recovery线程join、真实插件I/O或人工视觉验收。没有构建、提交或push。

改动仅新增本文及同名附件。产品与现有测试未改。候选交协调者；独立review verdict由fresh reviewer给出，本文不自我批准。本阶段局部诊断完成不代表整体性能目标完成。

## 首轮独立review FAIL与第2轮证据修订

首轮review结论为**FAIL**，有两个证据缺口，保留该结论，不将它改写成通过：

1. 报告缺少stop返回后至外部wait/join确认settle的独立阶段。现从原45样本逐条推导并加入上表；未重采、未更改任何原始raw或测量源码。
2. 原锁合同没有在`ForeverLandService.stop`的acquire尝试处同步。观察到interval回调后，另线程也可能尚未进入可选stop便被调度挂起，因此“实证context等待锁”的原表述过强。现全部收窄为源码静态锁风险；原合同仅说明前序取消与最终stop，不声称阻塞已观测。

新增独立只读派生工具[audit_evidence.py](macro-task-latency-20261202/audit_evidence.py)及[四项合同](macro-task-latency-20261202/test_evidence_audit.py)，不修改原29文件测量身份。工具核对五轮身份、29项当前源/输入、45项sequence hash，以及原request→return/request→settle数值与raw边界一致；再逐样本生成三阶段差值、median/min/max及guard相对stop返回顺序。[derived-audit.json](macro-task-latency-20261202/derived-audit.json)记录输入文件SHA-256、独立审计脚本SHA-256及完整差值，避免只在文字中人工填数。使用标准库[statistics.median](https://docs.python.org/3.13/library/statistics.html#statistics.median)与[hashlib](https://docs.python.org/3.13/library/hashlib.html)，无新依赖。

四种stop返回后区间的五样本min–max依次为：普通取消0.2593–0.3232 ms、暂停取消0.0943–0.1176 ms、context无supervisor 0.2709–0.3280 ms、context快照0.0093–0.0137 ms。派生工具不启动worker、Qt、AppContext或业务，也不把当前审计源码冒充原测量源码。

复现派生审计与合同：

```powershell
& C:/Python313/python.exe docs/performance/macro-task-latency-20261202/audit_evidence.py --output .tmp/macro-task-latency/derived-audit.json
& C:/Python313/python.exe tests/run_headless.py test_evidence_audit
```

新增合同先红测（`audit_evidence`尚未存在，ImportError，`macro-task-latency-audit-red.log`），实现后4/4通过（`macro-task-latency-audit.log`）。覆盖逐样本相减与“中位数之差”不同的反例、缺失/重复边界、错误原指标、真实raw四个阶段中位数与guard顺序、篡改序列或测量身份。派生CLI exit 0，原29文件身份及45项序列hash一致；日志`macro-task-latency-derived-audit.log`。

第2轮实际相关验证：

```powershell
& C:/Python313/python.exe tools/dev_check.py related test_evidence_audit test_driver_contract test_task_latency.LifecycleContracts tests.test_playback_wait_lifecycle tests.test_playback_emit_errors tests.test_playback_shutdown_nonblocking tests.test_playback_resume_guard tests.test_plugin_stop_isolation tests.test_workflow_run_state
```

结果**74/74通过、0 skipped**；imports exit 0（0.293 s）、tests exit 0（6.123 s）、compile exit 0（0.170 s）。记录`.tmp/test-logs/dev-check-related-1796160237367656300.json`及同名前缀日志；总入口`macro-task-latency-related-round2.log`。原测量源、evidence/profile与首轮失败记录未改，无重采、产品修改、构建、提交或push；第2轮候选freeze，独立复审结论待协调者安排。

## 第2轮独立review FAIL与第3轮最小修订

第2轮review为**FAIL**：派生工具根据首样本是否存在`stop_return_ns`决定整组是否做stop审计。审查者删除普通取消第0轮该字段，工具仍返回45样本但仅保留wall/CPU，静默遗漏整组三个stop阶段及guard顺序；重现记录`.tmp/test-logs/task-latency-review2-corrupt-input.log`保留。这是派生审计缺陷，不是产品或原测量缺陷。

最小修复只修改独立`audit_evidence.py`：固定四个已知取消负载必须进入stop审计，逐样本要求`stop_return_ns`及`stop_settled_ns`，缺少任一字段立即`ValueError`；不再以首样本可选字段推断是否审计。未修改原测量脚本、driver、raw或profile，未重采，没有新增通用schema框架。

正式负测遍历四负载×五轮×两个必需字段，共40种缺字段情况，包含首样本及其它样本。修前红测exit 1（4个静默遗漏fail、36个KeyError error），日志`macro-task-latency-audit-round3-red.log`；修后派生合同5/5通过，全部诊断合同11/11通过，日志`macro-task-latency-all-contracts-round3.log`。原审查者重现用例另经受限runner原样运行，exit 1、1项error：它未捕获新抛出的`ValueError('missing required stop metric')`，所以这次运行证明损坏输入已被拒绝，但不算测试通过。该结果完整保留在`macro-task-latency-review2-repro-round3.log`，没有覆盖原失败日志；正式回归由上述明确断言ValueError的40种负测承担。

实际执行：

```powershell
& C:/Python313/python.exe tests/run_headless.py test_evidence_audit test_driver_contract test_task_latency.LifecycleContracts
& C:/Python313/python.exe docs/performance/macro-task-latency-20261202/audit_evidence.py --output .tmp/macro-task-latency/derived-audit.json
& C:/Python313/python.exe tools/dev_check.py related test_evidence_audit test_driver_contract test_task_latency.LifecycleContracts tests.test_playback_wait_lifecycle tests.test_playback_emit_errors tests.test_playback_shutdown_nonblocking tests.test_playback_resume_guard tests.test_plugin_stop_isolation tests.test_workflow_run_state
```

原45样本只读重算exit 0，原29文件身份及45项sequence hash一致，四个stop返回后中位数保持0.3001/0.1024/0.3068/0.0103 ms；`derived-audit.json`仅更新审计脚本自身身份，没有更改任何测量值。前版派生输出另存`.tmp/macro-task-latency/derived-audit-round2.json`，重算日志`macro-task-latency-derived-audit-round3.log`。

第3轮related结果**75/75通过、0 skipped**；imports exit 0（0.256 s）、tests exit 0（6.063 s）、compile exit 0（0.115 s）。记录`.tmp/test-logs/dev-check-related-1796160504033856600.json`及同名前缀日志；总入口`macro-task-latency-related-round3.log`。第3轮候选已freeze，独立验收结论由协调者安排；先前两轮FAIL均保留，无产品修改、构建、提交或push。
