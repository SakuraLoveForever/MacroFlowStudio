# Macro 整体升级：阶段 0 现状诊断与性能基线

日期：2026-12-02。状态：**只完成后台局部基线与方案输入，尚未优化；不代表整体升级完成。**

本阶段不修改产品源码、测试、UI、运行数据或依赖，不启动任何可见界面。UI 首帧、切页绘制、真实游戏执行和人工视觉验收均不在本阶段证据内。

## 1. 当前版本与可复现材料

- 工作目录：`E:\dev\my_projects\Vibe Coding\Macro`；分支 `private-work`；HEAD `a85d48b9176203a1e20ed69b8203185aa07900c9`。
- 工作树有大量任务前已有修改，因此 **HEAD 不是被测源码的完整版本**。对 `src/`、`scripts/`、`workflows/` 中 `.py/.json/.txt` 以及设置、模块仓库、Qt 依赖清单共 701 个文件记录 SHA-256，测量前后无变化。聚合指纹 `b34abaabb82f70a0bbf7a88a509e9fe828f0b8c641945d3ce91e47ad127796bd`。
- Windows 11 build 26300，64-bit CPython 3.13.2，`C:\Python313\python.exe`；已安装 PySide6-Essentials 6.12.0、PySide6-Fluent-Widgets 1.11.3、psutil 7.2.2。本阶段没有安装依赖。
- 可复现入口：[run_baseline.py](macro-upgrade-20261202/run_baseline.py)、[test_macro_baseline.py](macro-upgrade-20261202/test_macro_baseline.py)。固定快照与全部逐样本数值、首轮不适用计时、源码清单、profile 文字和验证报告见 [baseline-evidence.json](macro-upgrade-20261202/baseline-evidence.json)。
- 本地原始工件：`.tmp/macro-upgrade-20261202/`；有效计时位于 `pure-timing/`；后台日志 `.tmp/test-logs/macro-upgrade-*`。
- 先查询了现有 graphify 图，再阅读当前实际源码。图只用于定位，未当作当前行为证明。现有 `docs/performance-coverage.md` 的历史阶段数据和未全绿记录不被冒称为当前通过。

复现有效计时（从项目根目录执行）：

```powershell
& C:/Python313/python.exe docs/performance/macro-upgrade-20261202/run_baseline.py
```

该入口启动五个新的受限测试进程，使用现有 `tests/run_headless.py` 的构造窗口、截图、输入和游戏进程控制守卫。每个进程执行五次各工作负载；shell 剩余导入每进程一次。不会调用 `run.bat`、`build.ps1`、`pack.ps1` 或业务任务执行入口。重跑会更新本地 `.tmp`，不会更新已保存的文档证据快照。

单独复现 profile（不要与未插桩计时并发运行，也不把插桩总时长当基准）：

```powershell
$env:PYTHONPATH = "$PWD/docs/performance/macro-upgrade-20261202;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
& C:/Python313/python.exe tests/run_headless.py test_macro_baseline.ProfileBaseline
```

## 2. 主要路径现状及覆盖边界

| 用户路径 | 当前 owning source 与事实 | 此次覆盖 | 仍待验证 |
|---|---|---|---|
| 启动 | `ui/app/__main__.py:main` 先启动进度，随后导入 Qt app；`AppContext.__init__` 同步读设置、模块和资料库；`MainWindow._build_pages` 一次构造脚本、工作流、模块、插件、日志、设置等页 | 守卫已预热 Qt/部分依赖后的 shell 剩余导入；当前真实设置/模块/资料库加载 | 进程冷启动到可交互首帧、页面构造、草稿恢复、通知/音效/常驻服务全部成本 |
| 页面切换 | `app.py:select_page` 复用已构造页面，`stack.setCurrentWidget` 并更新导航/控件；不是每次重新造页 | 静态调用路径盘点 | 点击到状态反馈、事件循环阻塞、绘制、焦点/滚动保持；纯导入不是切页测量 |
| 任务启动 | `context.py:start_script` 包含源同步、验证、按需保存/加载再进入 PlaybackService；Python 工作流已有独立构建服务 | `WorkflowRunState` 的真实状态逻辑，1000 轮 started/stopping/settle | 真实业务准备、worker 创建、输入/协议、首次结果；状态迁移不是实际任务启动延迟 |
| 任务停止 | `context.py:stop` 先发停止状态，再停止 playback、取消 recovery、逐个停止相关服务；状态层 `settle` 等待 worker 退出 | 状态层 1000 轮验证停止中不提前 settle；已有纯状态回归 | 各插件/协议的取消耗时、资源释放、等待链及真实主线程是否阻塞 |
| 数据加载 | `storage.load_app_settings/load_module_objects/load_workflow`；没有执行被发现的 Python 源码 | 真实设置、242 模块、3 个 JSON 工作流（47/47/1 步），重复输出指纹一致 | 业务网络载荷、图片/OCR、所有脚本打开和草稿恢复 |
| 列表刷新 | `context.py:refresh_library()` 全量调用 `discover_library`；给定 workflow_path 的保存路径已有局部替换，不能概括成每次全量扫描 | 当前配置下完整发现 258 项（254 脚本、4 工作流）；单独 profile | 视图布局/排序/筛选、刷新信号接收方总成本及高频刷新次数 |
| 日志更新 | `_append_log` 调用 SessionLogStore，日志页已有 60 ms 合并 timer、批量 extend、读取位置保持；SessionLogStore 单条落盘且已有重复合并 | 1000 条独特/重复事件真实临时磁盘写入；1000 条解析、QtCore model 批量追加/裁剪 | 实际日志速率、Qt 信号传输和视图绘制、自动跟随/焦点/滚动体验 |

### 已有能力，避免重复实现

- 不重新造日志合批、旧 run 隔离或取消状态机制；先验证它们的真实瓶颈与契约。
- `WorkflowRunState` 已拒绝其它 workflow、过期 run 和重复 started，并区分 stopping 与 worker 已退出；已有 Hypothesis 状态序列覆盖暂停/恢复、失败、停止及重启。
- `PlaybackService` 已有单 worker 所有权、事件桥接和锁。分离耗时工作应沿用现有服务/Qt 信号边界；线程只改变位置，不会自动消除 Python CPU 工作或保证响应。

## 3. 工作负载与实测

有效组：5 个 fresh 测试进程，每个内部重复 5 次，共 25 样本。OS 文件缓存不清空，不称“冷磁盘”；首次进程也不是整个应用冷启动。完整测试进程包含守卫初始化、全部多轮工作和测试框架，耗时 9.110–10.634 秒，不能当应用启动时间。

| 工作负载 | 样本 | wall 中位 ms | wall 最小–最大 ms | CPU 中位 ms |
|---|---:|---:|---:|---:|
| 守卫预热后剩余 shell import | 5 | 554.510 | 479.338–598.913 | 500.000 |
| 设置文件读取 | 25 | 0.648 | 0.360–0.906 | < 计时分辨率 |
| 242 个模块读取/正规化 | 25 | 3.935 | 2.503–5.021 | < 计时分辨率 |
| 258 项完整资料库发现 | 25 | 1371.476 | 797.151–1529.287 | 1265.625 |
| 3 个 JSON 工作流读取 | 25 | 2.356 | 1.887–4.770 | < 计时分辨率 |
| 1000 轮状态 start/stop/settle | 25 | 1.671 | 0.890–2.766 | < 计时分辨率 |
| 1000 条独特事件写盘 | 25 | 420.555 | 385.251–490.683 | 406.250 |
| 1000 条重复事件去重并 flush | 25 | 14.133 | 12.365–16.336 | 15.625 |
| 1000 条日志解析、model extend、裁剪 200 条 | 25 | 4.889 | 4.336–10.457 | < 计时分辨率 |

计时细节和限制：

1. 设置、模块、资料库和工作流的结果摘要/hash在有效组计时外计算；原始结果保持次序、名称、分类、详情和步骤。25 次各自摘要一致。
2. 日志的 `_cursor_text` 替换为普通 lambda，返回固定坐标，不读真实光标。锁、时间戳和文件 append 保留；日志块计时包含构造 store、临时输出目录、patch 管理、事件生成、flush、结果文件读取及断言，因此是完整诊断工作负载，不是纯 writer 或真实生产端到端时间。
3. 独特事件每轮返回 1000 条，文件 42110 bytes / 1002 行（含头）；重复事件返回 1 条，文件 349 bytes / 4 行，含“重复 999 次”。没有删除必要业务日志制造提速。
4. model 只构造 QtCore `QAbstractTableModel`，不创建 QApplication、QGuiApplication、QWidget、Tk 或任何可见窗口。断言包含于日志/model和状态工作负载内。这不是实际表格帧率。
5. `time.process_time_ns` 在此 Windows 环境存在约 15.625 ms 量化；小工作负载报告为 0 不等于不消耗 CPU，不能据此推断 CPU 使用率。
6. 使用 psutil 记录测前/后 RSS 和进程累计 peak_wset。shell 剩余导入 RSS 增量中位约 82.06 MiB；全组最大累计峰值约 195.08 MiB。不是每条路径独立峰值、不是实际窗口常驻占用，也未测 GPU。
7. 两批数据存在明显环境/运行波动。本机没有控制 CPU 频率、系统背景任务或清空文件缓存，不能将本轮绝对数值外推到其它机器。首轮把结果 hash 放入计时、用 Mock 固定光标，资料库中位 814.690 ms、独特日志 205.718 ms；这些首轮样本全部保留但不与有效组做“优化前后”比较，也不择快报告。后续应同一脚本、同一冻结负载、交错 before/after，至少 5 配对并保留不利样本。

## 4. 热点证据与待验证假设

### 4.1 确认的局部热点：同步资料库发现

真实 `discover_library(settings, studio_scripts=True)` 的局部完整成本为约 0.8–1.5 秒，远高于当前设置、模块及工作流加载。`AppContext.__init__` 和无参数 `refresh_library` 同步调用它，因此它是下一阶段首选优化对象；**尚未直接测到一次真实窗口阻塞时长**。

单独一轮 cProfile（插桩后总 1.427 秒、258 项）显示：

- `Path.is_relative_to` 7129 调用，累计 0.673 秒；`_is_reserved` 1501 调用，累计 0.480 秒。
- `storage.read_python_entry` 257 调用，累计 0.448 秒；AST parse 259 调用，累计 0.412 秒。
- Path.resolve 638 调用，累计 0.119 秒；read_bytes 259 调用，累计 0.033 秒。

这些累计时间有嵌套，**不能相加或当未插桩占比**。证据指向 Python 路径包含关系与 AST 解析，而非“所有慢都来自磁盘”。优先试验等价且保留大小写/路径层级/保留目录规则的关系判定；只有明确缓存失效、源码变化、分类变化和取消契约后，再考虑复用解析结果或异步扫描。不要跳过验证、执行 Python 文档、跨调用缓存整个发现列表或盲目减刷新频率。

### 4.2 日志：构造突发成本成立，真实 UI 热点尚未成立

1000 条独特事件块显著慢于重复去重块，说明高密度真实磁盘 append 值得后续测量。实际事件分布、每秒数量、线程调用位置和写盘尾延迟尚未捕获；不能据此直接换异步 writer。若后续证明必要，必须保留顺序、错误可见性、flush/关闭/异常退出契约，不以丢日志为优化。

### 4.3 启动/页面构造/取消

全部页面启动时构造是源码事实，但没有布局/构造耗时数据；按需页面创建目前只是候选，不立即改。任务真实停止链中每个 stop 是否等待 OS 或协议，尚需只读、受控边界诊断；状态逻辑很快不证明真实取消快。动画、阴影、平滑滚动的运行成本均未测，不增加持续动画。

## 5. 本轮验证与现有问题

实际运行：

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY = "$PWD/.tmp/hypothesis"
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_category_index tests.test_process_library tests.test_module_library_performance tests.test_qt_log_store tests.test_qt_logs_clear tests.test_qt_log_scroll_response tests.test_workflow_run_state
& C:/Python313/python.exe tests/run_headless.py tests.test_workflow_run_state.WorkflowRunPageWiringTests.test_finished_worker_does_not_allow_restart_while_adventure_cleanup_is_pending
& C:/Python313/python.exe -m compileall -q src tests
```

- 五个基线受限子进程各 1 项诊断用例全部通过；25 次各负载断言通过，未产生窗口/输入/游戏进程违规。
- 独立 profile 用例 1 项通过。
- related：Import Linter exit 0，0.359 秒；测试 exit 1，85 项，77 通过、1 error、7 skipped，测试内部 5.500 秒。包含入口固定 quick/状态序列检查；不代表全套。
- error 已单例重现：`tests/test_workflow_run_state.py:120` 使用 SimpleNamespace 调用 `WorkflowsPage._sync_run_controls`，`src/macroflow/ui/qt/pages/workflows.py:1802` 访问缺失 `_sync_global_selection`。本阶段未改产品或原测试，因此这是当前基线已有错误；尚未修复，不称 green。
- 7 项日志/滚动/导出 GUI 测试由既有守卫跳过，原因是需要 Qt/Tk widget 或应用启动；跳过不等于通过。
- driver 遇测试错误后没有运行其 compile 阶段；另行 `compileall -q src tests` exit 0。
- 全套、真实 GUI、真实游戏/协议、DPI/缩放、多窗口焦点和视觉体验均未运行。

日志入口：`.tmp/test-logs/macro-upgrade-related.log`；原测试详情 `dev-check-related-1796148013891772200-tests.log`；单例复现 `macro-upgrade-existing-error-repro.log`；编译 `macro-upgrade-compile.log`。

### 诊断 runner 失败语义修复（未重算基线）

主审发现附件 runner 在 fresh checkout 没有预先建立日志目录、子进程失败后仍以成功退出、固定输出目录可能读到前次 raw。此次最小修复只影响诊断脚本：先建立日志目录并失效旧 summary；每轮启动前删除明确命名的本轮 raw；子进程失败立即按原退出码结束，不聚合失败轮；成功却未产生本轮 raw 会报错而不是读取旧结果；测量期间源文件内容变化时列出文件并 exit 1。采用 Python 标准库的退出码与明确文件删除能力，不加依赖。

没有重跑计时，没有修改 `baseline-evidence.json`、已有 raw 或报告数值。使用 `.tmp/macro-upgrade-20261202/test_driver_contract.py` 在项目 `.tmp` 内的隔离夹具执行附件完整代码，所有 subprocess 都被 mock，不启动真实子进程或界面。五个定向用例覆盖：fresh 日志目录、子进程 exit 23 原码传播且没有 summary、缺失新 raw 拒绝陈旧结果、新结果覆盖旧样本、源变化明确 exit 1。修复前 5 项失败（exit 1），修复后 5 项通过（exit 0）；日志分别为 `.tmp/test-logs/macro-upgrade-driver-contract-before.log` 与 `macro-upgrade-driver-contract-after.log`。

```powershell
# 修复后定向契约检查；不执行性能量测。
& C:/Python313/python.exe .tmp/macro-upgrade-20261202/test_driver_contract.py
```

## 6. 分阶段落地与验收输入

1. **阶段 0（本次）**：交付当前局部基线、缺口、设计系统和可审核蓝图。UI 代码保持原状，等待用户确认。蓝图确认不是运行时视觉验收。
2. **阶段 1（正确性与性能）**：先界定并修正上述测试接入错误的真实原因；冻结基线源码和负载。仅优化已证实资料库热点，以相同输出 fingerprint/顺序/分类、文件新增删除改名、失效/保留目录、异常和取消为验收；交错配对 wall/CPU/RSS，完整调用收益大于测量波动才保留。不默认 Rust、不全局重写。
3. **阶段 2（信息架构与组件）**：蓝图获批后，沿用 PySide6/Fluent，先壳层导航/状态/日志，再按页迁移。每步可用；现有业务、快捷键与任务入口不丢失。Qt 原生信号/worker、model 增量更新优先；先检索官方能力和上游实现。
4. **阶段 3（交互细节）**：真实任务状态、阻止重复提交、取消、焦点/选中/滚动稳定性、减少动态效果。120–220 ms 只作为可打断装饰动画起点，不延迟真实操作，不假进度。
5. **阶段 4（独立验收与提交）**：每个非简单候选走 implementer + fresh reviewer，相关后台回归/导入/编译、必要全套与 before/after 归因。修订后重新验收；保留既有失败。仅提交本任务改动，不 push；源码经 `run.bat` 使用，不打 EXE/ZIP。

### 验收缺口必须继续保留

当前禁止创建界面，故“窗口仍响应、过渡丝滑、键盘可达、焦点/滚动稳定、高 DPI 与缩放、控件状态实际显示”只能给代码/纯逻辑证据，不能宣称运行时验收。需要后续人工按真实环境确认。最终交付必须分别列出：实测性能、后台正确性、静态 UI 约束、未运行的视觉/交互检查。
