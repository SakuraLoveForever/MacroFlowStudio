# 开发指南 / Development guide

[项目首页](../README.md) · [English overview](../README_EN.md)

## 源码运行 / Run from source

Windows，Python 3.13。在项目根目录执行 / Run in the project root:

```powershell
& C:/Python313/python.exe -m pip install -r requirements.txt
& C:/Python313/python.exe -m pip install --target .deps --no-deps -r requirements-qt.txt
& C:/Python313/python.exe -m pip install --target .deps --no-deps -r requirements-ocr.txt
.\run.bat
```

日常使用 `run.bat`，重启即可加载最新源码。它设置 `.deps` 与 `src` 的模块搜索路径；离线 OCR 使用本地模型，首次识别时按需加载。

当前源码界面使用 PySide6 Essentials / Shiboken6 6.12.0 与项目原生控件；Qt 清单不再安装旧第三方控件库。本次没有卸载现有 `.deps`，也没有构建、检查或替换任何既有发行文件。

Use `run.bat` for daily use; restarting loads the current source. The launcher adds `.deps` and `src` to the module search path. Offline OCR loads local models on demand.

## 后台验证 / Background verification

按功能运行相关测试，必要时运行全量测试。所有验证通过后台命令完成，不启动或操作软件界面。

Run tests for the affected area, or the full suite when needed. Verify through background commands without launching or operating the application UI.

在 Pi 中不要使用裸 `python`：它可能命中 Pi Lens 的工具环境，缺少项目的 Pillow、NumPy 等依赖。请显式指定 Windows Python 3.13，并沿用 `run.bat` 的 `.deps` 和 `src` 路径。

In Pi, use Windows Python 3.13 explicitly instead of bare `python`, which may resolve to Pi Lens's tool environment. Use the `.deps` and `src` paths from `run.bat`.

首次运行测试前，先执行下文的开发依赖安装命令；全量发现包含 Hypothesis 测试。

**PowerShell**

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY = "$PWD/.tmp/hypothesis"
New-Item -ItemType Directory -Force .tmp/test-logs | Out-Null
# 全量测试；限定范围时，在运行器后追加 tests.test_workflow 等模块名。
& C:/Python313/python.exe tests/run_headless.py *> .tmp/test-logs/full-suite.log
$testExit = $LASTEXITCODE
Get-Content .tmp/test-logs/full-suite.log -Tail 10
if ($testExit -ne 0) { throw "Tests failed (exit $testExit); see .tmp/test-logs/full-suite.log" }
```

**Git Bash**

```bash
mkdir -p .tmp/test-logs
# 全量测试移除模块名 / Omit module names for the full suite.
PYTHONPATH="$(cygpath -aw .tmp/dev-deps);$(cygpath -aw .deps);$(cygpath -aw src)" \
  HYPOTHESIS_STORAGE_DIRECTORY="$(cygpath -aw .tmp/hypothesis)" \
  /c/Python313/python.exe tests/run_headless.py tests.test_ssjj_pve_occlusion \
  > .tmp/test-logs/occlusion.log 2>&1
```

使用禁止创建界面和发送输入的后台测试运行器。测试日志统一存放于
`.tmp/test-logs/`，临时诊断材料放 `.tmp/<任务名>/`，不要在根目录新建日志或 `tmp/`。
如 Python 3.13 安装在其他位置，替换上述解释器路径。

## 轻量开发检查 / Development checks

安装开发依赖到独立的本地目录，不修改应用的 `.deps` 和运行时依赖清单：

```powershell
& C:/Python313/python.exe -m pip install --target .tmp/dev-deps -r requirements-dev.txt
& C:/Python313/python.exe tools/dev_check.py quick
& C:/Python313/python.exe tools/dev_check.py related
& C:/Python313/python.exe tools/dev_check.py related tests.test_player tests.test_module_objects
& C:/Python313/python.exe tools/dev_check.py full --timeout 180
```

`dev_check.py` 自行设置 `.tmp/dev-deps`、`.deps`、`src` 的模块路径。每个模式依次执行
Import Linter、现有后台 unittest 入口、源码编译检查；遇到失败即停止并返回该退出码。
每阶段默认限时 180 秒，超时返回 `124`；健康环境的全量测试如需更多时间，可显式增大
`--timeout`。命令、退出码、实际耗时分别写入 `.tmp/test-logs/dev-check-*.log` 和同批 JSON。
测试子进程保留原后台运行器和退出码，并在阶段限时的 90% 处输出全部 Python 线程堆栈。
若阶段最终超时，日志和命令输出同时标出最后一个已开始的测试名称，方便直接复现卡住的用例。
这只是超时诊断，不会跳过慢测试或把超时当作通过。

| 模式 | 测试范围 |
| --- | --- |
| `quick` | 开发入口自测、Hypothesis 状态序列与固定回归案例 |
| `related` | `quick` 加已有 `WorkflowRunStateTests` 六个纯状态测试；可追加本次功能涉及的 unittest 模块／用例名，去重后一起运行 |
| `full` | 保留 `tests/run_headless.py` 的全量发现与所有后台约束 |

`quick` 和 `related` 仅覆盖本次工具及工作流事件状态，**不代表整个工作流、UI 或游戏功能验证通过**。
其他功能在 `related` 后追加明确相关测试模块；不传模块时仅检查上述固定范围。
`quick` 和 `full` 不接受额外测试名，防止误把过滤后的运行当作全量。窗口、截图和真实输入相关跳过项仍由原后台运行器决定；
本次没有替换 unittest，也没有启动可见界面或执行实际游戏协议验证。

### AppContext 小改动定位与定向验证

先按职责定位实现，不再把业务规则加回 `ui/qt/context.py`。该文件保留 Qt 信号、会话和服务的协调；
修改某个服务时，先运行该服务的无界面测试，再补协调层回归。现有 `related` 接收明确测试名，
**不会按变更文件自动推断测试**，也不会替你保证跨模块变更已覆盖。

| 现象／修改位置 | 负责实现 | 首选回归 |
| --- | --- | --- |
| Python 工作流构建、取消、旧结果回调、线程启动失败 | `core/python_workflow_build.py` | `tests.test_python_workflow_build`；再跑 `tests.test_qt_python_workflow`、`tests.test_qt_core_lifecycle` |
| 脚本保存、另存、改名、分类移动、部分移动后重试 | `services/script_document_save.py` | `tests.test_script_document_save`；再跑 `tests.test_qt_save_targets`、`tests.test_qt_save_guard_identity`、`tests.test_script_editor_window` |
| 移动脚本后，工作流／模块引用未更新 | `services/script_references.py` | `tests.test_named_script_references`、`tests.test_qt_save_targets` |
| 工作流保存、改名、另存、保存后目录刷新 | `services/workflow_document_save.py` | `tests.test_workflow_document_save`；再跑 `tests.test_qt_workflow_start`、`tests.test_qt_save_targets` |
| 草稿恢复、未保存状态 | `services/document_drafts.py` | `tests.test_qt_drafts` |
| 路线插点、删点后连线与顺序错误 | `ui/qt/navigation_route_editing.py` | `tests.test_navigation_route_editing` |
| 工作流运行事件、旧运行事件隔离 | `ui/qt/workflow_run_state.py` | `tests.test_workflow_run_state`、`tests.test_workflow_stateful` |

常用后台命令（每条都带导入契约、原后台运行器和编译检查）：

```powershell
# 只改构建服务：独立逻辑测试
& C:/Python313/python.exe tools/dev_check.py related tests.test_python_workflow_build
# 只改保存服务：独立逻辑测试
& C:/Python313/python.exe tools/dev_check.py related tests.test_script_document_save
# 改 context.py 的构建／保存胶水、共享初始化或两模块交接：两组一起验证
& C:/Python313/python.exe tools/dev_check.py related tests.test_python_workflow_build tests.test_qt_python_workflow tests.test_qt_core_lifecycle tests.test_script_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_script_editor_window
```

测试失败时先打开该次 `.tmp/test-logs/dev-check-related-*-tests.log`，按失败测试名复现；
若超时，先看同一日志的线程堆栈和 `LAST TEST`。先定位“服务规则”还是“Qt 接入／通知”失败，再修改相应文件。
新增功能在所属服务旁补测试；模块间交接变化同时保留两侧集成测试，不用减测试数量制造提速。

重复修同一服务时，可先只跑原后台运行器，缩短“修改—复现”循环；合并或提交前仍执行上面的 `dev_check.py related`：

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
New-Item -ItemType Directory -Force .tmp/test-logs | Out-Null
& C:/Python313/python.exe tests/run_headless.py tests.test_python_workflow_build *> .tmp/test-logs/python-workflow-build.log
$buildExit = $LASTEXITCODE
& C:/Python313/python.exe tests/run_headless.py tests.test_script_document_save *> .tmp/test-logs/script-document-save.log
$saveExit = $LASTEXITCODE
if ($buildExit -ne 0 -or $saveExit -ne 0) { throw "Focused tests failed; see .tmp/test-logs/" }
```

2026-11-28 本机实测（均通过，无可见界面）：

| 入口／范围 | 测试数 | 进程墙钟耗时 |
| --- | --- | --- |
| 原后台运行器，仅构建服务 | 12 | 三次中位数 0.716 秒 |
| 原后台运行器，仅保存服务 | 6 | 三次中位数 1.252 秒 |
| 原后台运行器，两服务加上表中的构建／保存 Qt 接入测试 | 59 | 三次中位数 5.832 秒 |

这些范围不同：服务级循环只证明该服务，不能代替 59 项交接检查，也不能据此宣称应用运行更快。
保留原集成入口作拆分前后核对（下表为每次 `dev_check.py related` 的 imports／tests／compile 三阶段秒数，单次观察；构建组另加两项回归，范围已注明）：

| `related` 后追加的相同测试模块 | 测试数（前 → 后） | 拆分前 | 拆分后 |
| --- | --- | --- | --- |
| `tests.test_qt_python_workflow tests.test_qt_core_lifecycle` | 35 → 37（含固定基础检查） | 0.434／11.628／0.342 | 0.327／10.383／0.236 |
| `tests.test_qt_save_targets tests.test_qt_save_guard_identity` | 43 → 43（含固定基础检查） | 0.330／7.488／0.224 | 0.349／7.210／0.136 |

这些单次观察没有证实显著提速；此次收益是能把规则放在明确的负责模块，并以更小、无 Qt 的测试定位服务内问题。
测量明细保存在本机 `.tmp/appcontext-fast-checks/`，逐次原日志为 `.tmp/test-logs/appcontext-fast-*.log` 和同批 `dev-check-related-*.log`。

### 已正式采用

- [Import Linter](https://github.com/import-linter/import-linter) 2.17，BSD-2-Clause：
  `.importlinter` 的九条契约区分直接依赖、传递依赖和领域职责，沿用现有检查器，不引入第二套架构工具。
  核心模型、动作目录/共享参数、模块规则、库模型及文本语法不能传递依赖服务、执行、输入、界面或存储。
  `module_schema.validate_module` 和严格模块写入由调用方显式提供实际动作校验器，核心规则不再反向导入动作服务。
  整个 `core` 禁止直接导入服务；`core` 和服务禁止直接导入界面，输入适配器不得传递依赖存储、服务、执行或界面。
  核心与文档编解码也禁止传递依赖界面或工作流编排；库发现禁止直接依赖执行预览、动作摘要和工作流编排。
  这不是“整个 core 完全纯净”或“全项目无环”的承诺：存储仍组合脚本编解码，图像捕获仍使用执行适配器，
  具体动作的业务校验和预览仍会在实际使用时加载运行依赖。禁止依赖中标有 `allow_indirect_imports` 的契约只约束直接边。

- [Hypothesis](https://github.com/HypothesisWorks/hypothesis) 6.170.17，MPL-2.0：
  `tests/test_workflow_stateful.py` 直接驱动现有 `WorkflowRunState`，每轮最多 40 个确定性状态序列，
  每序列最多 40 步。覆盖暂停/恢复、恢复交接、停止清理、超时失败、重新启动、旧运行事件及其他工作流事件隔离。
  固定回归案例随测试文件维护；缓存由开发入口放到 `.tmp/hypothesis/`。

在源码副本中已验证：添加 `core.models` 对服务层的依赖会使 Import Linter 失败；
将重复启动检查 `run <= self.run` 变为 `run < self.run` 会使状态性质测试与固定回归同时失败。
恢复副本后，两类检查都恢复通过。应用源码没有为这些试验修改。

### 当前架构边界 / Architecture boundaries

- **领域定义**：`core/action_catalog.py` 唯一持有动作类型、分组、工厂和默认值；
  `action_parameters.py` 为编辑与执行共享参数的唯一来源。执行器导入同值配置，不复制默认值。
  `module_schema.py` 只负责模块规则；动作验证通过必填回调注入，递归和两分支共用同一校验器。
  `library_model.py` 提供文档库值与名称分类，`text_script.py` 只处理单行语法转换。
- **文件适配与编解码**：`script_files.py` 负责脚本文件读写；文本读取保留 BOM、UTF-8、行号报错和真实动作校验。
  Python 动作源码、伴随元数据和工作流编解码仍用原格式，不执行用户源码来发现脚本。
  `script_metadata.py` 单独读取 AST、sequence 参数和伴随元数据；库扫描不导入完整脚本构建器或侧车编辑实现。
- **应用服务**：`services/library.py` 负责发现和引用索引；`services/execution_preview.py` 负责只读执行预览，
  不保留旧库模块的预览别名。`services/actions.py` 组合纯目录、摘要和实际业务校验。
  包根公共入口按需加载；冷导入包或文档服务不会初始化游戏执行、输入或界面模块。
- **本次 UI 与 CLI 接入**：沿用现有用例和界面。CLI 注册保留所有现役命令、参数 choices 与真实输出，
  可以读取轻量配置服务；游戏执行、输入、界面及动作/会话/工作流服务须等具体命令使用时再加载。
  界面布局与交互不属于此次分层调整。
  这不约束所有既有 UI/CLI 的实际执行分支；它们仍可直接调用执行层，源码/侧车保存与模块绑定也保留现有间接依赖。

定向检查（仍使用禁止窗口、截图和真实输入的运行器）：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_action_catalog tests.test_module_validation_boundary tests.test_service_imports tests.test_import_boundaries tests.test_cli_local_imports tests.test_library_preview_snapshot --timeout 600
```

静态契约检查包含函数内 import；`tests.test_import_boundaries` 和 `tests.test_service_imports`
另以新进程核对真实冷导入闭包，不把静态“存在依赖”与实际“导入即加载”混为一谈。

### pytest-testmon 试验

2026-11-27 在独立源码副本中测量 [pytest-testmon](https://github.com/tarpas/pytest-testmon) 2.4.1
和 pytest 9.0.3；依赖仅安装在 `.tmp/dev-validation-20261127/testmon-deps/`。
试验适配器在原 `tests/run_headless.py` 的约束上下文中执行 pytest，没有另开不受约束的测试入口。

工作负载为新状态序列的 4 项测试和已有模块绑定 schema 的 7 项测试。真实局部改动将副本中的
`run <= self.run` 改写为等价的 `not (run > self.run)`，每个实测组重复三次。
每次增量实测前恢复同一份原始依赖数据库，避免把后两轮无改动的零测试结果误算为改动提速。

| 命令类型 | 实际运行／取消选择 | 进程墙钟耗时中位数 |
| --- | --- | --- |
| 原后台 unittest，同一完整工作负载 | 11／0 | 1.561 秒 |
| 原后台 unittest，仅受影响的状态测试 | 4／0 | 1.594 秒 |
| 后台约束内的普通 pytest | 11／0 | 2.374 秒 |
| 后台约束内的 testmon，真实局部改动 | 4／7 | 3.788 秒 |
| testmon，无任何改动 | 0／11 | 1.439 秒 |

所有正常实测均退出 `0`、跳过数为 `0`。首次 testmon 建库运行 11 项，耗时 3.920 秒。
另外将副本条件改为错误的 `run < self.run`：testmon 仍选中 4 项，其中 2 项失败，退出 `1`；
原定向 unittest 同样检测到 2 项失败。恢复源码后，unittest、普通 pytest 和强制全选 testmon
均重新运行 11 项并通过。测试选择正确，但此次真实改动比原定向入口更慢，没有正向收益可摊销建库成本。
**因此 testmon 保持试验状态，不加入 `requirements-dev.txt` 或正式开发入口。**
结论仅针对这个工作负载，不以零改动的零测试结果推断日常修改收益。

本机复现试验命令与明细：

```powershell
& C:/Python313/python.exe .tmp/dev-validation-20261127/prove_mutations.py
& C:/Python313/python.exe .tmp/dev-validation-20261127/benchmark_testmon.py
```

副本、试验脚本和 JSON 明细保存在 `.tmp/dev-validation-20261127/`，逐次日志保存在
`.tmp/test-logs/dev-validation-bench-*.log`。这些是本地诊断材料，不随项目提交。

### 接入阶段基线与后续修复

开发工具接入时，`quick` 的 11 项、`related` 的 17 项、两个依赖契约及源码编译检查均通过。
当时的首次全量运行在 180 秒处退出 `124`，发现两个失败及恢复测试挂起。后续排查确认为测试隔离和生命周期夹具过时：

- 选服桌面复用测试缺少账号登录确认，已显式覆盖确认待定／已确认及正确／错误区服，只有正确区服且确认完成才继续。
- 工业试点脚本可由属性编辑器保存用户难度，测试改为验证合法已存值及普通／专家难度往返，保留实际用户配置。
- 私有启动夹具缺少原生启动状态、模拟 `close()` 没有更新关闭事件，或在恢复准备中调用了真实进程收尾。
  已补真实结构的状态和关闭副作用，模拟外部进程操作；测试回调断言直接失败，不再被当成游戏故障反复重试。
- 旧断言仍假设执行引擎设置启动分辨率、旧线程退出前禁止重跑准备步骤。
  已按当前客户端负责分辨率、工作流先重跑准备再隔离下一次挂接的行为验证，保留暂停、清理所有权及重入边界断言。
- 工作流挂接重试测试显式把桥接层单次挂接设为一次内部尝试，单独检查工作流恢复次数；桥接层自身重试测试保持原样。

相关六个模块为 `test_adventure_desktop_reuse`、`test_adventure_difficulty_selection`、
`test_adventure_global_restart_cleanup`、`test_adventure_workflow_timeout`、
`test_background_connection_recovery` 和 `test_workflow_failure_recovery`。
本次修复限于测试夹具、断言和后台测试入口，不修改应用恢复策略，也不重设用户脚本配置。
后台入口在 `ExitStack` 内为中心故障记录边界增加断言快速失败策略，覆盖真实服务及 namespace 宿主：
`AssertionError` 原样抛出；普通运行异常仍交给原记录器，保留业务重试。
正常退出或测试加载异常时，原函数都会恢复。纯规划测试仅模拟重放准备的生命周期边界，
保留全部行序和剩余轮次断言；网络检查点测试显式隔离外部进程清理。

修复后的未过滤全量命令为：

```powershell
& C:/Python313/python.exe tools/dev_check.py full --timeout 600
```

实际完整运行 **8,363 项**，unittest 耗时 **337.019 秒**，测试进程耗时 **339.600 秒**；
正常完成、未超时，退出码 **1**。原始结果为 `FAILED (failures=94, errors=203, skipped=267)`，
另记录 22 次进程边界违规。上述失败／错误不在本次修复的测试模块内；它们仍是待处理问题，
本轮不宣称全量通过，也不把结束运行等同于通过。主要分布在 Player、原生路线编译、模块对象、
全局识别和 Qt 界面等其他测试。完整列表保存在本机 `.tmp/test-suite-repair-20261127/full-suite-summary.json`。

本次范围的独立关联检查 **150 项通过**；新开发流程的 17 项、两条依赖契约及编译检查通过。
完整全量日志为 `.tmp/test-logs/dev-check-full-1795716450525888100-tests.log`，阶段报告为同批 JSON。
接入阶段的 180 秒超时及返工中的失败检查保留为历史证据，不作为修复后的通过结论。

## 构建与打包 / Build and package

日常开发使用 `run.bat` 启动源码；源码修改仍须按上文进行后台验证，不触发构建或打包。仅在明确要求新建或更新 EXE 时运行 `build.ps1`，并对本次新构建的 EXE 运行全量测试及 `verify_build.py` 静态校验。仅在明确要求 ZIP 时运行 `pack.ps1`，可使用现有 `dist` 输入，无需先重新构建。不得将已有 EXE 或 ZIP 当作最新源码产物交付。

Use `run.bat` for day-to-day development. Source changes still require the background verification above, but do not trigger a build or packaging. Run `build.ps1` only when a new or updated EXE is explicitly requested, and run the full test suite and `verify_build.py` static checks for that new build. Run `pack.ps1` only when a ZIP is explicitly requested; it can use existing `dist` inputs without rebuilding first. Do not present existing EXE or ZIP artifacts as built from the current source.

### 公开 Windows 发布包

在私有源码仓库的 Windows x64 构建环境中安装 MSVC C++ Build Tools 和 Inno Setup 6.7.3。将构建依赖和已有运行依赖安装在同一个 `.deps` 环境中，再执行以下命令。检查受保护 ZIP 的文件清单后，将审核通过的 SHA-256 传给安装包构建脚本。

```powershell
& C:/Python313/python.exe -m pip install --target .deps -r requirements-release.txt
.\build.ps1 -Protected -Clean
& C:/Python313/python.exe verify_build.py --protected
& C:/Python313/python.exe verify_build.py dist/MacroFlowRunner/MacroFlowRunner.exe --protected
.\pack.ps1 -Protected
.\build-installer.ps1 -Compiler 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe' -PayloadSha256 '<审核通过的 SHA-256>'
```

`-Protected` 将执行时间线、回放服务和工作流服务编译为 Windows 原生扩展。公开仓库的 Release 只上传 `dist/MacroFlowStudio_Setup_<版本>_win64.exe`，版本标签指向公开仓库自己的说明提交。安装向导下载官方 Qt for Python、Shiboken6 和 pynput wheel，核对预设的 SHA-256 后安装至 `_internal`。

## 目录与协作 / Layout and collaboration

| 位置 / Path | 用途 / Purpose |
| --- | --- |
| `src/macroflow/core/` | 数据模型与存储 / Models and storage |
| `src/macroflow/input/` | 键鼠输入 / Keyboard and mouse input |
| `src/macroflow/execution/` | 回放与识别执行 / Playback and recognition |
| `src/macroflow/ui/` | 界面与执行控制 / UI and execution control |
| [`ui/qt/context.py`](../src/macroflow/ui/qt/context.py) | Qt 会话、定时器与信号协调 / Qt session, timer and signal coordination |
| [`core/python_workflow_build.py`](../src/macroflow/core/python_workflow_build.py) | Python 工作流异步构建、取消与旧结果隔离 / Async workflow build lifecycle |
| [`services/script_document_save.py`](../src/macroflow/services/script_document_save.py) | 脚本保存、移动收尾与开放文档引用更新 / Script save and move lifecycle |
| [`services/document_drafts.py`](../src/macroflow/services/document_drafts.py) | 文档和草稿的恢复与草稿更新规则 / Document restoration and draft update rules |
| [`services/script_references.py`](../src/macroflow/services/script_references.py) | 脚本移动后更新磁盘上的文档和模块引用 / On-disk document and module references after a script move |
| `tests/` | 后台测试 / Background tests |
| `docs/` | 使用与开发文档 / User and developer documentation |

运行数据与构建目录见 [项目目录](project-layout.md)，完整协作要求以 [AGENTS.md](../AGENTS.md) 为准。

See [Project layout (中文)](project-layout.md) for runtime data and build directories. [AGENTS.md](../AGENTS.md) defines the contributor rules.
