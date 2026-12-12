# Macro 资料库与路线目录配对刷新

日期：2026-12-02。阶段：**Task 3c 第3轮独立审查 PASS**。第1轮fixture遗漏、第2轮新增测试遗留QCoreApplication均已返工，原失败证据保留。基点 `68f150586435456033c8ea0f4fb4b559d988e502`；无关dirty内容保持原样。协调者提交本阶段；未推送、构建或启动界面。

独立复验主范围188项（187通过、1 skip），imports/compile exit0；生命周期1项、原污染序列11项（10skip）、新旧前缀30项（10skip）、旧对照17项（10skip）均OK。完整扩展混合238项仍1FAIL/2ERROR/39skip，新增10项污染错误已消失，剩余旧问题如下文保留。完整性/provenance两项通过；room_password旧失败再次复现。候选30文件hash前后吻合。记录：`.tmp/macro-catalog-refresh/review3-independent-review.md`；主日志批次`1796156534304708300`、混合批次`1796156560978078600`。此PASS不代表全量或实际GUI验收通过。

## 1. 结论及边界

既有单个 `LibraryRefresh` worker 现在依次完成 discovery 和完整 autoroute catalog，然后通过一次既有 queued signal 将配对快照交给 owner。owner 赋值两份数据后才发 `libraryChanged`。工作流页仅消费 `context.autoroute_catalog`，不再自行遍历目录或解析候选脚本；多个页也不重复解析。

五对同负载旧/新交替测量：受控 QtCore owner 发布切片中位 **772.6281 ms → 0.1113 ms**。总完成 wall 中位 **1791.7077 ms → 1809.4097 ms**，没有证明总工作量加速。收益是将必要的 catalog 工作移出 owner，而非删掉解析或放宽验证。

本报告**不是实际 QWidget 刷新、窗口切页、布局、帧率或首个可交互时间的验收**。测量运行真实 discovery、catalog、queued QtCore signal、产品 context 发布方法以及产品页的 catalog 索引方法；仅 category 控件边界和后续 filters 使用等价轻量替身。旧/新都排除其它实际页面信号槽、控件填充、布局和重绘，因此没有把它们省略的成本算成收益。首次启动和同步保存仍会同步计算 catalog。

## 2. 实现与复用

产品变更仅四个原 clean 文件：

- `services/library_refresh.py`：新增 `LibrarySnapshot(items, catalog)`；保留同一个标准库 `Thread` / `Event` 和三参数回调，payload 改为完整 snapshot。没有旧 payload 兼容分支、新 worker、pool、通用任务框架或跨次 AST 缓存。
- `services/autoroute_catalog.py`：复用已有 discovery 的 `_check_cancelled`。在归档遍历、候选、阶段、解析前后及返回前检查取消；显式让 `InterruptedError` 穿过原先捕获 `OSError` 的解析分支。其它原解析异常仍排除该候选；原 `glob('*/*/*.lua')`、`is_file`、分类、resolved-path 去重、自然排序及 Windows path 比较语义保留。
- `ui/qt/context.py`：初始化同步构建；显式后台刷新在 owner 一次发布配对结果；完整同步刷新和单 workflow path 更新先构建局部变量，两份成功后再赋值。catalog 失败保持旧配对数据。
- `ui/qt/pages/workflows.py`：`_refresh_queue_catalog` 从已发布 catalog 建索引，不再调用 service。

首次构造仍是同步 `discover_library` 后 `autoroute_catalog`，没有为了后台优化改初始化契约。开放 owner 的 cancel / invalidate 保留 active token，直到 queued 收取；不接受第二个 worker。设置变化、同步刷新、脚本保存、错误和旧 token 不发布迟到或半份快照。关闭和 QObject 销毁沿用终止 owner 的既有语义：立即关闭 service、停止接受请求、忽略迟到回调，不增加销毁后清理框架。

协调阶段查阅的官方能力：Qt [线程与 QObject](https://doc.qt.io/qt-6/threads-qobject.html)、[PySide 信号与槽](https://doc.qt.io/qtforpython-6/tutorials/basictutorial/signals_and_slots.html)、Python 3.13 [threading](https://docs.python.org/3.13/library/threading.html)。沿用现有 PySide6 与标准库 queued Slot / Thread / Event；没有安装项目、引入依赖或迁移技术栈。这里缺失的是现有 worker 的第二阶段计算，不需要另接任务库。

### 2.1 保存依赖核查

原保存 service 在同路径、已存在 library 条目时可跳过刷新。catalog 会读取 native script 的动作存在性，所以成功保存 native JSON 或 Python action plan 可能改变可选版本。context 现在只在 **原生根内 resolved 路径**成功保存、且 service 未调用刷新 callback 时，同步重建 catalog 并发一次 `libraryChanged`。路径判定与 catalog 使用相同的 resolved native root / `is_relative_to` 边界；普通 script 保存不额外重建。save-as callback 已完成配对刷新时不再重复构建/通知。保存失败不执行此成功发布路径。

真实临时文件回归（不是只 mock 保存结果）：

- native `.py` action plan 和 `.json` 从空动作保存成一个 delay 动作，catalog 从无可选项变成可选；重新从磁盘 load 后确有一个动作。
- 同路径 Python logic source 修改并保存，重新解析一次，源代码不执行，磁盘内容更新且仍为可选项。
- native save-as 只调用一次原同步 discovery callback、一次 catalog builder、一次通知。
- 同 metadata JSON **workflow** 修改 steps，文件确有一个 step；包含真实 native stage 的 catalog 前后相同，不新增扫描/失效，也保留 workflow session。catalog 只解析 script 条目，workflow steps 不构成其输入。

没有修改 `script_document_save.py`、`workflow_document_save.py` 的契约或任务业务。

## 3. 测量证据

附件目录：[`macro-catalog-refresh-20261202/`](macro-catalog-refresh-20261202/)。包含冻结的四个旧源文件、测量 harness、独立 profile、全部十个原始样本、完整字段输出和输入 hash。工作副本保存在 `.tmp/macro-catalog-refresh/`，日志在 `.tmp/test-logs/`。

协调者确认独占后进行一次正式测量，随后另起 guarded 进程 profile；没有并行跑其它测试。**所有十个样本保留，没有删慢样本、挑最好轮或把 profile 时间混入测量。**

### 3.1 输入及语义一致性

每轮前后重算完整 fixture manifest；共 **1046 文件**。包括 `src`、scripts、workflows、imports、plugins、配置的额外脚本目录，以及 app/module settings、真实 `template_regions.json`、headless runner、冻结旧源和 harness。数据目录收录所有文件，不只被 library 接受的条目：包含 Lua 原件、无效候选、native 源、sidecar 等。已逐项验证所有 accepted library 路径及全部归档原件都在 manifest 内。该 manifest 不是整个 Windows 或已安装依赖环境的可重建镜像；Python、平台信息同时记录在结果里。

- 真实 library：**258**。完整字段为 `kind/path/name/category/detail`。
- catalog：**147 stages**，**184 Lua originals**。完整字段为 `chapter/name/originals/native_choices`，native choices 也含全部 LibraryItem 字段。
- library SHA-256：`59bfb6bd44e48adc5e0403e7a42e770f154d71ba5ce7eeac0e796ef75a15a72c`。
- catalog SHA-256：`8dfa5ffc327cec0af72f9910bf95e091902a1b51439db63ecb2e3787041b5697`。
- manifest SHA-256：`bdc620a10a1a25ad275af198b1d2a2f26a72a4cd1d10ce47feb60008cb0efa1c`。

每个旧/新结果均先逐字段等于冻结旧实现生成的 reference，再记 hash，不是只比数量。独立完整性检查重新读取1046文件、两类完整输出和十轮 hash，重算全部汇总，并逐字节比较文档附件与采样原件：通过。profile 与性能采样输入 hash 相同。四个当前产品源的内容 hash 也与采样时相同；采样后仅补测试及文档。

一次手工 PowerShell 查 manifest 时误用正斜杠键，四源比较打印 False（键不存在）；改用 JSON 实际的 Windows 反斜杠键后四源全部相同。后续 guarded integrity 独立逐文件验证通过，并未发生采样输入漂移。

### 3.2 五对原始样本

单位 ms；RSS delta 为 bytes。pair 1、3 先新后旧，其余先旧后新。owner CPU、RSS 前后值和进程累计 peak working set 见 JSON。

| pair | 版本 | 请求返回 | 总 wall | 总 CPU | owner wall | RSS delta |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 0 | old | 2.3714 | 1206.1378 | 1203.125 | 589.0201 | 2625536 |
| 0 | new | 0.6035 | 1882.8411 | 1609.375 | 0.0924 | 860160 |
| 1 | new | 0.8351 | 1751.6108 | 1703.125 | 0.1113 | -167936 |
| 1 | old | 1.0638 | 1814.4973 | 1687.500 | 777.2281 | 454656 |
| 2 | old | 2.5756 | 1761.2922 | 1671.875 | 757.1250 | 331776 |
| 2 | new | 0.9317 | 1809.4097 | 1765.625 | 0.1139 | -135168 |
| 3 | new | 0.8571 | 1823.6799 | 1640.625 | 0.1118 | 618496 |
| 3 | old | 1.8721 | 1791.7077 | 1625.000 | 772.6281 | 212992 |
| 4 | old | 0.8884 | 1815.0684 | 1703.125 | 792.8461 | -225280 |
| 4 | new | 0.8453 | 1765.4607 | 1546.875 | 0.1105 | 1937408 |

以附件 JSON 为精确值依据，表格不替代原始记录。

| 切片 | old 中位 [min, max] | new 中位 [min, max] |
| --- | --- | --- |
| 请求返回 ms | 1.8721 [0.8884, 2.5756] | 0.8453 [0.6035, 0.9317] |
| 总完成 wall ms | 1791.7077 [1206.1378, 1815.0684] | 1809.4097 [1751.6108, 1882.8411] |
| 总完成 CPU ms | 1671.875 [1203.125, 1703.125] | 1640.625 [1546.875, 1765.625] |
| owner wall ms | 772.6281 [589.0201, 792.8461] | 0.1113 [0.0924, 0.1139] |
| RSS delta bytes | 331776 [-225280, 2625536] | 618496 [-167936, 1937408] |

owner 计时覆盖产品 `_finish_library_refresh`，包括同线程 `libraryChanged` 的受控接收者；总完成覆盖从请求到 queued owner 收取完成。worker 完成前通过 Event 等待，不用 owner 忙轮询制造 CPU；请求返回先独立记时。新 worker_to_queued 成本上升正是 catalog 被移入 worker 的结果。

首个 old 样本明显更快，保留为环境/热身噪声，不能确定其具体成因。当前 owner old 值也高于 Task3b 的 432.6366 ms；这里不跨时段相减或混算。RSS 是单进程前后差，包含分配器保留和 GC 波动；累计 peak_wset 不是每个请求的独立峰值。不声明内存下降。Windows process CPU 的计时粒度较粗，新 owner CPU 记录为0不代表没有工作。

### 3.3 独立 profile

另一个 guarded 进程分别 profile 旧、新完整 catalog；不计入十轮性能样本。两边 `ast.parse` / `read_python_entry` 都是 **184 次**，`_has_actions` 均185次。保留必要解析，没有 AST cache 或省略验证。profile 用于解释工作转移，不把 profiler 开销下的秒数当成产品速度比较。

## 4. 测试与全部失败记录

统一环境：

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
```

### 4.1 基线、红绿、回归

均通过 `C:/Python313/python.exe tests/run_headless.py`，无 QApplication / QWidget / QGuiApplication / Tk / offscreen 构造、完整 AppContext 初始化、真实游戏、输入或协议。

| 日志（`.tmp/test-logs/`） | 运行器后追加的测试名 | 实际结果 |
| --- | --- | --- |
| `macro-catalog-baseline.log` | `tests.test_library_refresh tests.test_qt_library_refresh tests.test_autoroute_catalog` | 30通过，exit0 |
| `macro-catalog-red.log` | `tests.test_qt_catalog_refresh tests.test_autoroute_catalog` | 20项，1 failure、16 errors，exit1；新 snapshot/catalog/cancel 接口尚不存在，且 parser InterruptedError 被吞 |
| `macro-catalog-green1.log` | `tests.test_library_refresh tests.test_qt_library_refresh tests.test_autoroute_catalog tests.test_qt_catalog_refresh` | 38通过，exit0 |
| `macro-catalog-save-red.log` | `tests.test_qt_catalog_refresh` | 8项、2 failures，exit1；一项暴露 ordinary 保存额外重建，已收紧为 native；另一项是 JSON workflow fixture 的 detail 与实际相对路径不符，修正 fixture 后检验真实同 metadata 分支 |
| `macro-catalog-green2.log` | `tests.test_qt_catalog_refresh tests.test_library_refresh tests.test_qt_library_refresh tests.test_autoroute_catalog tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_script_document_save tests.test_workflow_document_save tests.test_workflow_editor_responsiveness` | 75通过，exit0 |
| `macro-catalog-final-regression.log` | `tests.test_qt_catalog_refresh` | 最新新增10项通过，exit0 |

新回归使用真实 Thread/Event 和 QObject/QCoreApplication，覆盖 catalog 阶段取消、错误、设置变化、同步刷新/保存失效、close、QObject销毁、旧token、单worker、owner一次完整发布、同步失败保持旧配对数据、单workflow更新、双页面仅消费已发布catalog及上述真实保存。首轮仅适应了配对payload fixture，遗漏了其它页面fixture；独立验收及完整返工记录见第5节。

### 4.2 正式相关检查与保留的既有失败

第一次正式命令如下，**没有通过**：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_refresh tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_autoroute_catalog tests.test_library_discovery_performance tests.test_library_category_index tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_workflow_editor_responsiveness tests.test_macro_console_shell tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_qt_python_workflow_page tests.test_python_source_editor tests.test_python_scripts *> .tmp/test-logs/macro-catalog-dev-check.log
```

imports exit0；测试205项：203通过、1 GUI skip、1 failure；总exit1，compile因fail-fast未执行。原始阶段日志：`dev-check-related-1796155055497241200-{imports,tests}.log`、同批JSON。

失败为 `tests.test_python_scripts.PythonScriptTests.test_create_room_passes_room_selection_and_password_to_the_player`：测试期待空 room_password，实际为 `132`。`src/macroflow/script_code.py:201–204` 在 HEAD 和当前候选都明确默认 `132`；该文件和测试均原 clean、没有本次差异，不属于目录刷新路径。保留原样，没有改代码或弱化断言。单独复现：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_python_scripts.PythonScriptTests.test_create_room_passes_room_selection_and_password_to_the_player *> .tmp/test-logs/macro-catalog-unrelated-repro.log
git show HEAD:src/macroflow/script_code.py | Select-String -Pattern 'def create_room' -Context 0,4
```

仍1项失败、exit1；HEAD源码同样默认132。此证据不等于全库无其它失败。

经协调者确认，不扩修无关模块；另外执行以下明确目录/保存/Qt协调范围检查（不是把第一次失败覆盖为成功）：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_refresh tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_autoroute_catalog tests.test_library_discovery_performance tests.test_library_category_index tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_workflow_editor_responsiveness tests.test_macro_console_shell tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_qt_python_workflow_page tests.test_python_source_editor *> .tmp/test-logs/macro-catalog-dev-check-final.log
```

首轮冻结时 imports exit0（0.275s）；测试185项：184通过、1 GUI skip，exit0（runner 9.177s，stage 10.834s）；compile exit0（0.217s）。日志 `dev-check-related-1796155204729327200-{imports,tests,compile}.log` 与同批JSON。之前同一缩小范围184项的通过记录也保留为 `macro-catalog-dev-check-scoped.log` / `dev-check-related-1796155116262301800*`，当时还没有最后一项真实 logic-source 回归。这不替代后续独立验收发现的fixture问题。

`git diff --check --` 本次七个已跟踪代码/测试文件通过（exit0，仅既有换行转换提示）。新增测试通过 runner 实际加载执行。

### 4.3 性能及证据检查命令

正式性能采样与 profile 已各实际执行一次：

```powershell
$env:PYTHONPATH="$PWD/.tmp/macro-catalog-refresh;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:PYTHONDONTWRITEBYTECODE='1'
& C:/Python313/python.exe tests/run_headless.py test_catalog_benchmark *> .tmp/test-logs/macro-catalog-benchmark.log
$env:CATALOG_PROFILE='1'
& C:/Python313/python.exe tests/run_headless.py test_catalog_benchmark *> .tmp/test-logs/macro-catalog-profile.log
& C:/Python313/python.exe tests/run_headless.py test_evidence_integrity *> .tmp/test-logs/macro-catalog-evidence-integrity.log
```

分别1项通过、exit0；runner 24.065s / 2.703s / 0.287s。没有采样失败或被丢弃的样本；表内所有噪声保留。

复现时先把附件 `test_catalog_benchmark.py`、`test_evidence_integrity.py` 与整个 `baseline/` 复制到 `.tmp/macro-catalog-refresh/`，不要直接在文档目录运行并覆盖附件。再次正式采样前重新取得独占窗口；性能运行前清除 `CATALOG_PROFILE`，否则只会生成 profile。integrity 是重算现有证据，不重新计时。输入/源码有变时必须报告新 fixture，不得继续使用本报告的旧 hash 声称同候选。

## 5. 第1轮独立验收及 fixture 返工

### 5.1 证据与改动范围

协调者转交第1轮结论：**FAIL，唯一确认阻断为既有 GUI fixture 未迁移到已发布 catalog**。reviewer 在 guarded、无 widget 的实际 setup 复现中发现两个 Mock context 缺字段，以及七处仍 patch 已删除的页面 `autoroute_catalog` 符号。原始证据保留于 `.tmp/catalog-review/test_review_reproduction.py`、`.tmp/test-logs/catalog-review-reproduction.log`（3 errors、2 GUI skip）；没有通过添加产品 fallback 或恢复旧 API 回避问题。

变更前确认以下12文件均 clean，经协调者扩展授权，仅适配真实供 `WorkflowsPage` 使用的 fixture：

1. `tests/test_qt_task_queue.py`：setup 供 `autoroute_catalog=()`；七处旧 service patch 改为 `context.autoroute_catalog = stages`。选择保留、章节/版本顺序、只读原件、运行队列与布局断言均保留；唯一过时的“parser 调用两次”断言改为重用同一个已发布 tuple 的身份断言。
2. `tests/test_qt_python_workflow_page.py`。
3. `tests/test_qt_champagne_workflow.py`。
4. `tests/test_qt_compact_layout.py`。
5. `tests/test_qt_compact_panels.py`。
6. `tests/test_qt_document_file_actions.py`。
7. `tests/test_qt_mojin_authoring.py`。
8. `tests/test_qt_settings_layout.py`。
9. `tests/test_qt_studio_dialog_feedback.py`。
10. `tests/test_qt_startup_imports.py`。
11. `tests/test_qt_technology_editor.py`。
12. `tests/test_qt_workflow_page_build.py`。

后11文件仅在受影响 Mock/MagicMock 构造中补 `autoroute_catalog=()`，包括原本就在子进程字符串内的 fixture；不改其它 mock、业务断言、GUI执行方式或skip限制。产品四源没有变化，逐字节仍对应第3节采样输入；未重采性能。

### 5.2 正式红绿与无 widget 合同

新增 `tests.test_qt_catalog_refresh.CatalogFixtureContracts` 两项：一项执行两个真实 `setUp`，仅把 page 构造边界换成 Mock，再调用真实 `_refresh_queue_catalog`；另一项 AST 提取12文件中16个真实 `WorkflowsPage(...)` context 构造表达式（含字符串内源码）及 startup 动态构造 context，验证实际已发布空 tuple、无旧 parser patch。只求值 catalog 字面量，不执行 GUI源码。这是 fixture/owner 数据合同证据，**不是 GUI断言通过证据**。

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.CatalogFixtureContracts *> .tmp/test-logs/macro-catalog-fixture-red.log
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.CatalogFixtureContracts *> .tmp/test-logs/macro-catalog-fixture-red2.log
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.CatalogFixtureContracts *> .tmp/test-logs/macro-catalog-fixture-green1.log
```

首次红测2项、3 failures，包含测试自身错误地比较 AST Load/Store context 的定位错误；修正提取逻辑后第二次红测2项、17个 subtest failures，实际暴露缺 catalog。fixture 最小修复后2项通过、exit0。三份日志都保留，没有隐藏测试自身错误。

另执行真实但使用 mock 控件的 startup 装配和 QueueModel 合同：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.CatalogFixtureContracts tests.test_qt_task_queue.QueueModelTests tests.test_qt_startup_imports.QtStartupImportTests.test_all_internal_imports_including_function_bodies_resolve tests.test_qt_startup_imports.QtStartupImportTests.test_main_window_assembles_all_pages_and_hooks_with_mock_controls tests.test_qt_startup_imports.QtStartupImportTests.test_startup_constructors_with_mock_controls_and_services tests.test_qt_startup_imports.QtStartupImportTests.test_workflows_page_section_builders_run_after_assembly *> .tmp/test-logs/macro-catalog-rework-contract-green.log
```

7项通过，exit0，1.417s。没有真实控件构造。

### 5.3 扩展检查的全部失败及隔离结果

将原相关范围与上述12个 fixture 模块放在同一进程，实际命令：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_refresh tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_autoroute_catalog tests.test_library_discovery_performance tests.test_library_category_index tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_workflow_editor_responsiveness tests.test_macro_console_shell tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_python_source_editor tests.test_qt_task_queue tests.test_qt_python_workflow_page tests.test_qt_champagne_workflow tests.test_qt_compact_layout tests.test_qt_compact_panels tests.test_qt_document_file_actions tests.test_qt_mojin_authoring tests.test_qt_settings_layout tests.test_qt_studio_dialog_feedback tests.test_qt_startup_imports tests.test_qt_technology_editor tests.test_qt_workflow_page_build *> .tmp/test-logs/macro-catalog-rework-dev-check.log
```

**未通过**：imports exit0；runner记录237项、1 failure、12 errors、29 skip，stage exit1，compile因fail-fast未执行。日志 `dev-check-related-1796155778199711400-{imports,tests}.log` 及同批JSON。

其中 QueueWidgetTests 的 setUpClass 及9个 settings 用例，在已有 QCoreApplication 上调用 `styleHints` / `styleSheet` 报错。**这10个错误由本次新增 `QtCatalogRefreshTests` 未清理自建 QCoreApplication 引入，不是既有错误。** 此前返工报告把它们归为旧 GUI 限制，归因错误；第2轮 reviewer 通过旧/新前缀对照确认了污染源，修复及原混合命令复跑见第6节。隔离GUI进程的skip不构成该污染已修的证据。其余三项为逐方法核对HEAD后确认的既有失败，下一段列出。**混合命令仍是失败，不因隔离运行而改写。**

单独新的 guarded 进程运行12个 GUI fixture 模块，没有此前 QtCore app：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_task_queue tests.test_qt_python_workflow_page tests.test_qt_champagne_workflow tests.test_qt_compact_layout tests.test_qt_compact_panels tests.test_qt_document_file_actions tests.test_qt_mojin_authoring tests.test_qt_settings_layout tests.test_qt_studio_dialog_feedback tests.test_qt_startup_imports tests.test_qt_technology_editor tests.test_qt_workflow_page_build *> .tmp/test-logs/macro-catalog-rework-gui-fixtures.log
```

runner记录50项、39 GUI skip、1 failure、2 errors，exit1（1.452s）。39 skip包含类级跳过，不能直接与 `Ran` 数字相减推导通过数。没有GUI构造。确认以下三项既有问题仍然失败，原样保留且不扩修：

- `DocumentFileActionTests.test_notepad_opens_the_original_saved_script_as_text`：`.py` 提示测试期待“重新打开”，实际“下次运行会读取最新内容”。
- `DocumentFileActionTests.test_notepad_requires_an_open_saved_document`：ScriptsPage 旧 SimpleNamespace fixture 缺 `save`。
- `QtStartupImportTests.test_hidden_module_tables_wait_to_measure_columns_and_measure_once_when_visible`：ModulesPage 旧 SimpleNamespace fixture 缺 `_sync_bulk_controls`。

这三个 owning 方法和失败断言均通过 AST 与 HEAD 逐方法比较一致；不是仅凭“文件不在改动清单”推断。附件 `test_rework_provenance.py` 为检查源码。实际检查和重现命令：

```powershell
$env:PYTHONPATH="$PWD/.tmp/macro-catalog-refresh;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
& C:/Python313/python.exe tests/run_headless.py test_rework_provenance *> .tmp/test-logs/macro-catalog-rework-unrelated-provenance.log
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_document_file_actions.DocumentFileActionTests.test_notepad_opens_the_original_saved_script_as_text tests.test_qt_document_file_actions.DocumentFileActionTests.test_notepad_requires_an_open_saved_document tests.test_qt_startup_imports.QtStartupImportTests.test_hidden_module_tables_wait_to_measure_columns_and_measure_once_when_visible *> .tmp/test-logs/macro-catalog-rework-unrelated-repro.log
```

provenance 1项通过、exit0；三项单独重现仍1 failure+2 errors、exit1。没有改弱任何一项失败断言。

### 5.4 返工后的相关主范围

另跑第4.2节完整相关主范围（未包含已发现无关失败的额外GUI模块，不覆盖它们的失败记录），精确命令：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_refresh tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_autoroute_catalog tests.test_library_discovery_performance tests.test_library_category_index tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_workflow_editor_responsiveness tests.test_macro_console_shell tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_qt_python_workflow_page tests.test_python_source_editor *> .tmp/test-logs/macro-catalog-rework-scoped.log
```

imports exit0（0.245s）；187项中186通过、1 GUI skip，exit0（runner9.055s，stage10.519s）；compile exit0（0.104s）。日志 `dev-check-related-1796155893791625900-{imports,tests,compile}.log` 及同批JSON。

第一轮候选身份与报告保留于 `.tmp/macro-catalog-refresh/review1-candidate-files.{json,txt}`、`review1-candidate.patch`、`review1-report.md`；新候选增加12个已授权clean fixture文件。所有未通过命令继续保留，等待 fresh reviewer 独立判断返工范围。

## 6. 第2轮独立验收及新增测试生命周期返工

第2轮唯一确认阻断为 `tests/test_qt_catalog_refresh.py` 的 `QtCatalogRefreshTests.setUp` 创建 QCoreApplication 却没有 shutdown cleanup。reviewer 对照：原 `QtLibraryRefreshTests` 前缀后接 task_queue / settings_layout，17项 OK、10 skip；新增 worker test 前缀则11项、10 errors。日志 `.tmp/test-logs/catalog-review2-qtcore-{control,leak}.log`。这是真实新增缺陷，不能归为原GUI fixture或环境错误。

最小修复只沿用现有 `QtLibraryRefreshTests` 模式：先取 `QCoreApplication.instance()`；仅自己创建时注册 `self.addCleanup(self.app.shutdown)`，已有 application 保持原 owner。没有修改产品、GUI fixture 的skip限制或其它业务。新增一个真实QtCore生命周期回归，调用实际setUp/doCleanups，断言自建app释放、外部已有app被保留。

红绿命令（统一第4节 PYTHONPATH）：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.CatalogFixtureContracts.test_qtcore_fixture_releases_owned_application_and_preserves_existing_owner *> .tmp/test-logs/macro-catalog-lifecycle-red.log
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.QtCatalogRefreshTests.test_worker_builds_catalog_before_single_owner_publication tests.test_qt_task_queue tests.test_qt_settings_layout *> .tmp/test-logs/macro-catalog-lifecycle-sequence-red.log
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.CatalogFixtureContracts.test_qtcore_fixture_releases_owned_application_and_preserves_existing_owner *> .tmp/test-logs/macro-catalog-lifecycle-green.log
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh.QtCatalogRefreshTests.test_worker_builds_catalog_before_single_owner_publication tests.test_qt_task_queue tests.test_qt_settings_layout *> .tmp/test-logs/macro-catalog-lifecycle-sequence-green.log
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_catalog_refresh tests.test_qt_library_refresh tests.test_qt_task_queue tests.test_qt_settings_layout *> .tmp/test-logs/macro-catalog-lifecycle-all-new-prefix.log
```

生命周期红测1 failure、exit1；精确污染序列红测11项、10 errors、exit1。修复后生命周期1项通过、exit0；同一序列11项 OK、10 skip、exit0；整个新测试模块加原刷新模块作为前缀后30项 OK、10 skip、exit0。所有红记录保留。两个既有fixture合同不创建application，新增生命周期回归也清理它自己创建的外部owner样例；常规新测试没有其它application构造入口。

修复后原混合命令完整重跑（测试名和第5.3节完全相同，不删用例）：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_refresh tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_autoroute_catalog tests.test_library_discovery_performance tests.test_library_category_index tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_workflow_editor_responsiveness tests.test_macro_console_shell tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_python_source_editor tests.test_qt_task_queue tests.test_qt_python_workflow_page tests.test_qt_champagne_workflow tests.test_qt_compact_layout tests.test_qt_compact_panels tests.test_qt_document_file_actions tests.test_qt_mojin_authoring tests.test_qt_settings_layout tests.test_qt_studio_dialog_feedback tests.test_qt_startup_imports tests.test_qt_technology_editor tests.test_qt_workflow_page_build *> .tmp/test-logs/macro-catalog-lifecycle-mixed.log
```

imports exit0；runner记录238项、1 failure、2 errors、39 skip，stage exit1，compile仍因fail-fast未执行。日志 `dev-check-related-1796156343003775800-{imports,tests}.log` 及同批JSON。10个新增QCore污染错误已消失并恢复正确GUI skip；剩余三项准确对应第5.3节逐方法核对HEAD的notepad/ModulesPage问题。**此混合检查仍未通过**，不把既有失败从账中抹掉。

相关主范围也重跑：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_refresh tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_autoroute_catalog tests.test_library_discovery_performance tests.test_library_category_index tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_workflow_editor_responsiveness tests.test_macro_console_shell tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_qt_python_workflow_page tests.test_python_source_editor *> .tmp/test-logs/macro-catalog-lifecycle-scoped.log
```

imports exit0（0.259s）；188项中187通过、1 GUI skip，exit0（runner9.379s，stage10.826s）；compile exit0（0.114s）。日志 `dev-check-related-1796156356509067300-{imports,tests,compile}.log` 及同批JSON。

另说明：性能harness保持原测量版本，只准在第4.3节的**专用独立进程**运行，进程退出释放其QCore资源；没有伪称本轮修了该历史harness，也不把它混入普通测试suite。产品四源及原采样harness未变，不重采性能。

第2轮候选清单、patch和报告另存为 `.tmp/macro-catalog-refresh/review2-candidate-files.{json,txt}`、`review2-candidate.patch`、`review2-report.md`，保留原错误归因的历史，不覆盖为“原本通过”。

## 7. 未运行及交接

- 未跑全量：遵循协调范围，既有180秒超时问题不在本次扩修；相关205项检查的真实失败仍保留。
- GUI专属 `PythonWorkflowPageTests` 由 headless 构造限制 skip；没有把skip记为通过。此前新增测试的 QCore 污染与修复记录见第6节。
- 未运行任何实际页面视觉、布局/焦点/滚动、真实帧率、全 `libraryChanged` 扇出或游戏协议验收。
- 未构建EXE/ZIP，未启动 `run.bat` 界面，未commit或push。
- 本文只交付实现与验证证据；独立review由协调者启动，本实现者不发布独立验收结论。
