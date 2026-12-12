# Task 3a：可取消后台手动资料库刷新

日期：2026-12-02。状态：**第2轮独立审查 PASS，后台验收完成。** 基于 Task 2 提交 `1be33975`。由协调者提交本阶段，不构建 EXE/ZIP、不推送。

## 独立验收结论

首轮 FAIL 的单包读取错误遗漏后续健康包问题已返工，失败及红绿证据保留在下文。第2轮 reviewer 独立执行 related **193/193 OK，无跳过**，imports/tests/compile 均 exit 0，记录 `.tmp/test-logs/dev-check-related-1796152472831071100.json`。首轮原始复现原样重跑 **1/1 OK**；额外证据与生命周期探针 **2/2 OK**，核对两份性能附件摘要、全部样本、中位数及最终五个实现源码 hash，并验证线程构造失败可重试、旧 token 不影响新任务。候选范围 diff check 通过。审查只覆盖本阶段后台行为，不代表全量或运行时视觉验收完成。

## 范围与复用

仅脚本工具栏手动刷新和工作台「初始化」扫描切到后台。复用现有按钮，不新增布局、对话框、轮询定时器或依赖；按钮状态依据协调者已展示的 [刷新状态蓝图](../design/macro-console-20261202/library-refresh-states-820x480.png)。`AppContext.__init__` 的首次扫描仍同步，本文不声称启动已异步。

核对 [Qt 跨线程信号官方文档](https://doc.qt.io/qt-6/threads-qobject.html)、[PySide Signal/Slot 官方说明](https://doc.qt.io/qtforpython-6/tutorials/basictutorial/signals_and_slots.html) 与 [Python 3.13 pathlib](https://docs.python.org/3.13/library/pathlib.html)。直接复用项目已有 `PythonWorkflowBuild` 的 `Thread`/`Event` 模式，以及 Qt queued signal；两个不同任务分别保有生命周期，不增加通用任务框架、线程池或第三方取消库。默认同步路径继续使用原 pathlib 枚举；有取消谓词的扫描才替换缺少目录中间边界的 `rglob`。没有引入新包，因此无额外许可证与部署成本。

## 所有权与行为

- `services/library_refresh.py`：`start(settings) -> bool` 深拷贝配置，仅空闲且未关闭时启动一个 daemon worker；`cancel() -> bool` 设置 Event，不提前清空 active。取消中重复请求不启动第二个 worker。`finish(token, items, error)` 由 owner 调用，返回完整成功、原始错误或取消/失效决定。线程构造/启动异常释放 busy 状态。
- `services/library.py`：`discover_library(..., cancelled=None)` 保留同步契约；取消时抛 `InterruptedError`。检查位于扫描开始、目录/候选收集、每个完整候选处理和返回边界；在 `sorted` 消费候选时也检查，不只在最终处理循环中检查。取消检查不放进会吞 `OSError` 的候选校验块。
- `ui/qt/context.py`：worker 只读配置快照与磁盘并发结果信号；`@Slot` 配合显式 `Qt.QueuedConnection` 在 owner 线程处理完整结果。成功一次发布 `library`/`libraryChanged`；取消、失败和失效不替换旧库。所有结果通过资料库 notice 区域提示，不发任务 `statusChanged`，不清除真实任务失败详情。
- 原同步 `refresh_library` 保留返回前可读取最新库的语义，同时使在途扫描失效；即便旧扫描尚未响应取消，也保有单 worker 所有权直到完成收取。配置快照与当前配置不一致的结果同样丢弃。关闭与 QObject 销毁只设置 Event/关闭 owner，不在 UI 线程 join；迟到结果不发布。
- `save_script` 在写盘前撤销在途扫描，覆盖同路径保存跳过刷新但 Python 有效性/分类已变的情形。失败保存同样只撤销旧扫描，不发布成功或修改旧列表；原保存服务和 callback 顺序不变。
- `save_workflow_document` 同 metadata JSON 保存只变文档内容；发现索引不读 JSON workflow 的 steps，`LibraryItem` 的 path/stem/category/detail 不变，因此无需额外失效。路径/metadata 变化仍走现有同步刷新。Python workflow 不经该 JSON 保存入口；`WorkflowsPage._save_python_source` 成功后原本就调用同步 `context.refresh_library()`，由此失效旧扫描。脚本源文件保存走上述脚本失效路径，外部源文件的有效性变化在下一扫描重新读取，不做跨扫描缓存。
- 脚本刷新按钮运行中可取消，即使业务任务同时变忙也不禁用取消；取消中禁重复点。工作台运行中显示「取消刷新」，取消中显示「取消中…」，空闲初始化仍要求已绑定窗口。初始化不再提前弹出成功；完成后由 context 统一提示。目标窗口绑定刷新职责不变。

**取消的真实边界：**不强杀 Python 线程。单次阻塞 OS 读取、`Path.walk` 生成一个目录的文件列表、一次源文件读取/AST 校验和排序内部不抢占；到下一个自然边界才处理取消。关闭立即返回不代表后台 OS 调用已经结束。此限制没有用假进度、固定等待或动画掩盖。

## 后台红绿与相关验证

全部 Python 测试经 `tests/run_headless.py` 或调用该 guarded runner 的 `tools/dev_check.py`。没有创建 QApplication/QWidget/Tk，未启动完整 AppContext 业务初始化；Qt 测试只创建受控 QObject 子类与 QCoreApplication，结束时保留/释放共享 core 的原有规则。

环境前缀：

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
```

| 命令（均使用 `C:/Python313/python.exe`） | 实际结果与日志（`.tmp/test-logs/`） |
|---|---|
| `tests/run_headless.py tests.test_library_discovery_performance tests.test_library_category_index tests.test_workflow_document_save tests.test_python_workflow_build tests.test_macro_console_shell` | 实现前基线 64/64 OK；`library-refresh-baseline.log` |
| `tests/run_headless.py tests.test_library_refresh` | 红：新服务模块尚不存在，1 import ERROR；`library-refresh-red.log` |
| `tests/run_headless.py tests.test_library_refresh tests.test_library_discovery_performance tests.test_library_category_index` | 首轮服务/发现 25/25 OK；`library-refresh-green-service.log` |
| `tests/run_headless.py tests.test_qt_library_refresh tests.test_macro_console_shell` | 红：33 项，1 failure/9 error，缺 context 方法/刷新入口且运行中取消被禁用；`library-refresh-red-qt.log` |
| `tests/run_headless.py tests.test_macro_console_shell.ConsoleShellTests.test_initialize_uses_background_refresh_and_never_announces_early_success` | 红：1 error，原初始化仍调用同步入口；`library-refresh-red-workbench.log` |
| `tests/run_headless.py tests.test_library_refresh tests.test_qt_library_refresh tests.test_macro_console_shell` | 第一轮 Qt/壳层 41/41 OK；`library-refresh-green-qt-1.log` |
| `tests/run_headless.py tests.test_qt_library_refresh.QtLibraryRefreshTests.test_empty_exception_is_still_failure_not_a_none_library tests.test_qt_library_refresh.QtLibraryRefreshTests.test_same_path_python_save_invalidates_scan_even_when_save_skips_library_refresh` | 红：2 项/3 failure（含子测试），空异常误当成功、同路径成功/失败保存的旧扫描未失效；`library-refresh-red-save.log`；实现修正后纳入下面全套相关验证 |
| `tests/run_headless.py tests.test_library_refresh tests.test_qt_library_refresh tests.test_macro_console_shell tests.test_qt_python_workflow tests.test_qt_core_lifecycle tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_workflow_editor_responsiveness` | 76/76 OK；`library-refresh-green-related-1.log` |
| `tests/run_headless.py tests.test_qt_library_refresh.QtLibraryRefreshTests.test_destroying_qobject_closes_service_without_waiting_for_blocked_worker` | 补充真实 QObject 销毁生命周期检查 1/1 OK；`library-refresh-qobject-destroyed.log` |

最终 related 命令：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_refresh tests.test_qt_library_refresh tests.test_library_discovery_performance tests.test_library_category_index tests.test_process_library tests.test_module_library_performance tests.test_studio_script_categories tests.test_named_script_references tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_qt_core_lifecycle tests.test_workflow_editor_responsiveness tests.test_macro_console_shell tests.test_workflow_run_state
```

首轮 190/190 OK（`dev-check-related-1796151726120718300.json`）。补 QObject 销毁检查后最终 **191/191 OK；imports exit 0；compile exit 0**，报告 `dev-check-related-1796151879371087200.json`，三个 stage 同前缀日志；汇总 `library-refresh-related-final.log`。无跳过项。

新增覆盖：真实 Thread/Event 下请求即时返回、配置深拷贝、busy/取消中单 worker、进入 loader 前/扫描中/结果入队后取消、原异常及空异常、Thread.start 失败、关闭/销毁迟到回调、同步刷新与同路径保存（包括失败保存）失效、配置变化、owner queued 提交、旧列表与编辑会话不动、初始/取消按钮状态、取消不受任务运行变化影响。发现等价覆盖本地 Python、导入 workflow、大小写扩展名、配置目录切换、无效源文件、改名和删除；既有发现边界/分类/保留目录回归继续运行。

四处 clean fixture 仅补真实空闲刷新 owner，不启动 worker：`test_qt_python_workflow.py`、`test_workflow_editor_responsiveness.py`、`test_qt_save_targets.py`、`test_qt_save_guard_identity.py`。原断言保留，未触碰既有脏的 `test_qt_unified_surface.py`、`test_qt_fluent_workbench.py` 或业务文件。

## 第1轮失败候选：五对真实资料库测量（历史数据，不代表返工源码）

附件：[原始数据和完整输入/输出](macro-library-refresh-20261202/results.json)、[复现测试工具](macro-library-refresh-20261202/test_library_refresh_benchmark.py)。本节数据对应第1轮审查 FAIL 前的源码 hash，保留原样而不覆盖；返工结果见下节，二者不混算。采样前协调者确认暂停其它主动测试、渲染及文件修改；同一进程、同一解释器、同一当前资料库，五对交错 `sync/async` 与 `async/sync`。没有挑最快样本、没有用 sleep-loader 或忙轮询证明收益。异步完成等待使用 Queue，释放等待线程；owner 再调用真实 `finish`，不是计到发起请求就结束。

所有 10 次均 **258 项**，完整字段与顺序相同。计时外核对输入 manifest 前后相同。输入摘要 `51716ae60fe54933647a8bfefe2fe2975870d376a89e30aea5b75070e2bac7a7`；完整输出摘要 `0131ef35c88bdb8ce1108f09a0a5a572af6fd499100a8df8b6af09f75ad10d35`。数据含 Python/平台、五个实现文件源码 SHA-256、所有输入文件 SHA-256、每次 wall/CPU/RSS 与完整输出。

| 同轮指标（5次中位） | 同步扫描 | 后台手动请求 |
|---|---:|---:|
| 调用返回 wall ms | 985.7878 | 0.9227 |
| 完整完成 wall ms | 985.7881 | 950.6004 |
| 完整完成进程 CPU ms | 906.25 | 890.625 |
| RSS 增量 bytes | 77,824 | 393,216 |

异步请求返回范围 **0.7817–1.1173 ms**；同步完整 wall **627.4022–1008.7041 ms**，异步完整 wall **535.9520–1017.0126 ms**。前两对与后三对绝对耗时明显不同，存在外部调度/文件系统/CPU 等未隔离噪声；本文不据此断言吞吐提升，也不与旧报告约0.54秒的其它轮次混算。RSS 是同进程前后差值，不是精确归因的分配量；累计 peak working set 也不是单次峰值。数据支持的是**手动请求不再承担整段扫描的同步等待**，不是扫描业务加速了约千倍。线程仍受 GIL 影响。

测量本身 1/1 OK，日志 `.tmp/test-logs/library-refresh-benchmark.log`。Qt queued owner 的正确性由独立 QtCore 单元测试覆盖；此测量不是实际窗口响应/帧率测量，未运行 heartbeat 实验。

### 复现

在候选 checkout 根目录执行，先暂停其它主动测试/渲染。工具总是在其自身目录写 `results.json`，故复制到 `.tmp`，不覆盖已提交样本：

```powershell
$out = '.tmp/macro-library-refresh/reproduce'
New-Item -ItemType Directory -Force $out, '.tmp/test-logs' | Out-Null
Copy-Item docs/performance/macro-library-refresh-20261202/test_library_refresh_benchmark.py $out
$env:PYTHONPATH = "$PWD/$out;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
& C:/Python313/python.exe tests/run_headless.py test_library_refresh_benchmark.LibraryRefreshBenchmark.test_five_interleaved_pairs *> .tmp/test-logs/library-refresh-reproduce.log
```

原实施命令同上，`$out` 为 `.tmp/macro-library-refresh/benchmark`，输出日志为 `library-refresh-benchmark.log`。输入/源码变化后绝对性能与摘要允许变化；工具仍断言同轮全部输出相等及前后输入不变，不把新数据冒充原轮结果。

## 第1轮审查 FAIL 与返工

审查者在 `.tmp/library-refresh-review/test_review_boundary.py:62–88` 复现：首个导入包 `a_bad/scripts` 的权限异常使 `_import_roots` 外层 `except OSError` 直接退出整个 `for`，漏掉后续正常 `b_good`。默认同步发现仍返回该正常包的1项，异步返回空列表，进而可能被当完整成功发布。根因是异常捕获范围错误，不是线程或 Qt 问题。原失败脚本与日志未删除。

正式返工只在单个 folder 的 `is_dir`/child `exists` 周围增加异常边界：`OSError` 跳过该包继续后续包；`InterruptedError` 继续传播；保留 imports 自身枚举异常的原处理。重新核对 [Python 3.13 pathlib 官方语义](https://docs.python.org/3.13/library/pathlib.html) 后按原 glob 的局部错误隔离方式修复，无新依赖。

所有命令继续经 guarded runner，实际执行与观察：

```powershell
$env:PYTHONPATH = "$PWD/.tmp/library-refresh-review;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
& C:/Python313/python.exe tests/run_headless.py test_review_boundary.ReviewFullDiscoveryTests
```

原样复现 **1 FAIL，exit 1**，日志 `.tmp/test-logs/library-refresh-review-fail-reproduced.log`。随后新增正式回归，先红再修复：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_library_refresh.CancellableDiscoveryTests.test_import_permission_failure_skips_only_bad_bundle_like_synchronous_discovery tests.test_library_refresh.CancellableDiscoveryTests.test_import_enumeration_failure_retains_collected_roots_and_interruption_propagates
```

红测 **2项/4 failure（scripts/workflows × is_dir/exists）**，exit 1，`library-refresh-rework-red.log`。修复后运行同两个正式测试并加 `test_review_boundary.ReviewFullDiscoveryTests`：**3/3 OK，exit 0**，`library-refresh-rework-green.log`。测试同时保留 imports 入口完全不可读、枚举到中途失败仍保留已收集项、`InterruptedError` 不被吞掉的断言。

然后使用上文相同完整 related 命令复跑原191项和新增2项，结果 **193/193 OK；imports exit 0；compile exit 0**，报告 `.tmp/test-logs/dev-check-related-1796152298546941000.json`，汇总 `library-refresh-rework-related.log`。`git diff --check -- src/macroflow/services/library.py tests/test_library_refresh.py` exit 0，仅本机CRLF提示。没有用相关测试成功抹掉第1轮独立审查 FAIL。

### 返工候选独占重测（独立一轮，不与历史混算）

附件：[返工候选原始数据](macro-library-refresh-20261202/results-rework.json)。协调者再次确认独占窗口；related 完成后才开始采样。相同工具和五对交错顺序，复制目的目录为 `.tmp/macro-library-refresh/benchmark-rework`；日志 `.tmp/test-logs/library-refresh-rework-benchmark.log`，**1/1 OK，exit 0**。原 `results.json` 未覆盖。

本轮10次均258项，输入 manifest 前后相同，输入 hash `47e80ec3f51f156a2808a01d89dd6afc366b6a6f86a7ab7c0fa31668f5b5612e`。源码改变导致输入hash与第1轮不同。完整输出hash仍为 `0131ef35c88bdb8ce1108f09a0a5a572af6fd499100a8df8b6af09f75ad10d35`，全部字段和顺序一致。附件记录返工源码hash。

| 返工同轮指标（5次中位） | 同步扫描 | 后台手动请求 |
|---|---:|---:|
| 调用返回 wall ms | 816.4534 | 0.8541 |
| 完整完成 wall ms | 816.4542 | 1015.3496 |
| 完整完成进程 CPU ms | 765.625 | 796.875 |
| RSS 增量 bytes | 479,232 | 53,248 |

本轮异步总完成中位更慢，未以请求返回值掩盖该事实。异步请求范围0.7327–0.9544ms；同步完整wall 560.1144–998.9165ms，异步完整wall 521.9338–1058.1771ms。前后样本仍有明显噪声；不声称扫描吞吐提高。支持的结论仍仅为：手动调用立即返回，完整扫描在后台继续，结果一致且可协作取消。第2轮独立审查由协调者另行安排。

## 未验与交接

- 不运行可见或离屏 QWidget、截图、键鼠输入、游戏协议；真实按钮视觉、hover/focus、实际窗口帧率和整机业务联调未验证。
- 不再次运行协调者已记录超时且含既有红项的全量 suite；返工相关193项成功不等于全量成功。不越界修游戏业务。
- 真实 Windows junction/symlink 创建未验证；现有路径语义测试与发现回归不等于 OS 原生链接验收。
- 本候选不改变启动同步扫描、其他同步 I/O、文档保存完成时机或游戏运行策略。独立审查与 Git 提交由协调者执行。
