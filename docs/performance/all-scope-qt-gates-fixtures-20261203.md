# 全范围 L1：Qt 编辑门控与执行状态 fixture（2026-12-03）

## 范围与复用

只修改 `tests/test_qt_background_services.py`、`tests/test_qt_page_interactions.py`、`tests/test_workflow_run_state.py`、`tests/test_qt_scripts_page_build.py` 及本文；不改产品、UI 布局、测试运行器或已有 dirty 文件。未新增依赖、兼容层、skip 或通用框架。

先核对官方 [unittest.mock](https://docs.python.org/3.13/library/unittest.mock.html#where-to-patch) 的 lookup-owner patch、spec_set 和边界调用断言，以及 [Qt QAbstractItemView](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QAbstractItemView.html#PySide6.QtWidgets.QAbstractItemView.setDragEnabled) 的禁拖接口；实际复用现有标准库 Mock、WorkflowSession / ScriptSession、WorkflowRunState、ScriptExecution 和 Hypothesis。没有安装软件，也没有为测试另造业务策略。

## review 1：FAIL 与限定返工

独立 review 1 **FAIL**：初版给顶层添加 Hypothesis / call import 的全文件字符串替换，意外也匹配了三段嵌入子进程脚本，在原 265/466/575 附近插入列 0 的 Hypothesis import，破坏 textwrap.dedent。原五段 baseline 均可编译，候选三段 IndentationError。顶层 py_compile 不解析字符串里的 Python；原 guarded runner 的 Qt skip 又遮住执行。因此初版 38/147 的 GREEN 不足以证明未破坏跳过的脚本，责任是本批修改遗漏，不是既有产品故障。

先新增 `test_all_embedded_qt_scripts_compile_without_running_widgets`，离线 AST 提取 ScriptsPageBuildTests 的全部五个 dedent 调用，检查固定五段并逐段 compile、从不执行 GUI。对当时错误候选先得到 **1 test / 3 ERROR**，真实 IndentationError；日志 `all-scope-group-l1-review2-embedded-red.log`。随后五段脚本文字全部恢复为修改前快照（实际漂移三段），保留外部业务修正、13 子例、两项生成性质与原 skip。

新检查 GREEN **1 test OK**；独立 scratch AST 校验确认 baseline / 返工后 **5/5 dedent 文本 SHA 相同、compile OK**，保留错误候选三段失败记录。日志 `all-scope-group-l1-review2-embedded-green.log` / `all-scope-group-l1-review2-embedded-static.log`；数据 `.tmp/all-scope/group-l1/embedded-review2.json`。没有删用例、改 guard 或执行嵌入脚本。

## RED 与真实契约

先在未改的四个完整模块运行原 guarded runner：**36 tests，11 FAIL / 6 ERROR，原 5 skip**。日志 `.tmp/test-logs/all-scope-group-l1-red.log`；17 个完整标题与阶段四仍存标题逐项一致，不把父方法下 13 个状态子例解释成 13 个独立产品 bug。

| 文件 / 旧标题数 | 实际 owner 与历史 | 最小调整及保留的业务断言 |
|---|---|---|
| background_services / 1 ERROR | `app.py::MainWindow._on_playback_event`；`170818a6` 引入预约 session，实际构造初值 None | 明确 `_scheduled_session=None`；playback 是 running=True、stop spy 的严格状态对象。保留真实 AppContext.stop→真实事件处理、停止请求、旧 worker 尚未结束时立即 mini.hide / execution_window.handle 的断言。 |
| page_interactions / 1 ERROR | `workflows.py::_can_edit`；`5e1c6b56` 保存准备/提交期间禁止编辑 | 明确 script_save_running=False，真实 WorkflowSession 的 path 决定 Python 来源；增加保存 True 时双击也不编辑。原 checkbox、名称、Python 来源、录制和运行分支断言均保留。 |
| workflow_run_state / 1 ERROR | 同一 `_can_edit` + `_sync_run_controls` | 只补明确保存初态 False；仍调用真实清理门控和 standalone 按钮同步，保留 stopping→清理结束→stopped→允许重启/从选中行运行的原断言。 |
| page_interactions / 1 FAIL | `workflows.py::_build_globals`；`35739e9a` 修复表格悬停崩溃后使用 FluentTableView | 不恢复过时 QTableView 字面量。核对 owner 引用的确为当前 FluentTableView；真实构造 wiring 只替换 widget 构造边界，table 使用实际类 spec_set，严格断言单次构造、setDragEnabled(False)、setAcceptDrops(False) 和信号连接。原 path_label / Reorder 禁用意图保留。 |
| scripts_page_build / 3 ERROR + 10 FAIL | `app.py::_build_dock` 的 run_detail IS dock_status；`1be33975` 的新进度规则与状态去重 | 用真实会话/状态和明确 shell 字段，两个标签为同一对象；只给 widget 边界 spy 提供真实 text/property 状态。调用真实 _update_controls、_can_change_task、_can_edit、_source_document 及 library-refresh 同步。 |

最后一行不是“只补 total”：`1be33975` 明确把 run_strip 改为 **执行 kind 为 workflow 且 total>0**，而非脚本 active/failed 就显示进度。保留原 **13 个 kind/task_kind/phase 子例**及严格状态/detail/text/tooltip 断言；按已确认 owner 合同更新旧 visible 期望。task_kind 只是当前所选类别，不覆盖正在执行的 kind。

没有真实 Qt 控件被创建：FluentTableView 类身份、接口与真实构造方法 wiring 被验证，但原生渲染、样式悬停崩溃本身未重验。原 5 个 Qt 子进程测试由原 runner 继续跳过，未绕开保护。

## 两项生成性质与敏感性

使用已有 Hypothesis，每项 `max_examples=100, derandomize=True, deadline=None`；这是有界生成检查，不称穷举或形式证明。

1. `WorkflowRunPageWiringTests.test_edit_gate_blocks_each_busy_state_and_an_active_save`：生成 8 个 phase 与 cleanup/playback/recording/building 标志；无保存时精确核对真实门控，随后在同状态切换保存 True 必须禁编辑，phase/state 不被查询修改。
2. `ScriptOptionsDialogTests.test_progress_is_workflow_scoped_and_unchanged_status_is_not_republished`：生成执行类别、所选类别、8 个 phase、0–100 total/row 与 position；核对真实进度值/可见性，两次相同更新只发布一次 status、tooltip 与 phase 文本，状态原数据不变。

纯内存 probe `.tmp/all-scope/group-l1/sensitivity.py` 始终经原 `tests/run_headless.py` 执行，不写产品源码；最终四次均 **1 test / 1 FAIL / 0 ERROR / 0 skip，退出 1**：

| 敏感性探针 | 实际捕获结果 |
|---|---|
| `HistoricalSaveGate`：Git `5e1c6b56^` 的真实 `_can_edit` | 最小 idle、其他 busy=False、save=True 错误放行。是真实旧函数回放，不是整版本还原。 |
| `HistoricalProgressRule`：只恢复 `1be33975^` 的 setVisible(True) 旧规则 | script / idle / total=0 错显进度。只回放该规则，不声称运行旧整函数。 |
| `RepeatedStatusWrites`：去掉现有 dock_status 文本去重条件 | 相同状态 setText 被调用 2 次而非 1 次。 |
| `EnabledGlobalDragging`：把真实 _build_globals 的禁拖 False 改 True | 真实 wiring 调用 setDragEnabled(True)，被精确 False 断言捕获。 |

日志分别为 `.tmp/test-logs/all-scope-group-l1-sensitivity-<探针名>-final.log`。早期拖动探针先因合成 filename 引起 inspect OSError，又因复制 globals 逃离 owner constructor patch 而触发原 runner skip；两者均**不算命中**。原日志 `all-scope-group-l1-mutant-drag-source-diagnostic.log` 与 `all-scope-group-l1-mutant-EnabledGlobalDragging-final.log` 保留。修正仅是 scratch probe 的可查源码位置/真实 owner globals，未改生产测试为其让路。

## GREEN、命令与剩余

初版四模块 GREEN 38 tests 的原日志仍保留为 `all-scope-group-l1-progress1.log`，但不能覆盖上述 review 1 阻断。返工后四个完整模块 **39 tests，OK，同 5 skip**（`all-scope-group-l1-review2-green.log`）：全部旧 36 方法保留，新增为两项生成性质及一个嵌入语法检查；5 个 skip selector 完全相同。新证据 `.tmp/all-scope/group-l1/evidence-review2.json`，SHA-256 `bf5f02cd0ff93771bb6a36694d51d889e1ea30f6190eceef70adc027e90a6c6a`；原 evidence.json 不覆盖。

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_qt_background_services tests.test_qt_page_interactions tests.test_workflow_run_state tests.test_qt_scripts_page_build
C:/Python313/python.exe tools/dev_check.py related tests.test_qt_background_services tests.test_qt_page_interactions tests.test_workflow_run_state tests.test_qt_scripts_page_build tests.test_macro_console_shell tests.test_qt_reference_prepare tests.test_qt_workflow_sections tests.test_qt_compact_panels --timeout 180
C:/Python313/python.exe -m py_compile tests/test_qt_background_services.py tests/test_qt_page_interactions.py tests/test_workflow_run_state.py tests/test_qt_scripts_page_build.py
```

返工后按上面同一 related 命令重验：**148 tests，OK，17 skip**；imports/tests/compile 全部退出 0，阶段耗时 **0.321 / 7.126 / 0.113 秒**，报告 `.tmp/test-logs/dev-check-related-1796295757251432700.json`，入口 `all-scope-group-l1-review2-related.log`。原 `1796295283151528900` / `1796295326417642500` 的通过记录保留，但不再作为最终候选凭证。

返工后四个历史/突变探针全部重跑，各 **1 test / 1 FAIL / 0 ERROR / 0 skip，退出 1**；日志 `all-scope-group-l1-review2-sensitivity-<探针名>.log`。这些是确认新测试敏感性的预期失败，不与 normal GREEN 混计。

返工后的四文件 py_compile、限定 diff-check 均退出 0，日志 `all-scope-group-l1-review2-pycompile.log` / `all-scope-group-l1-review2-diffcheck.log`；嵌入五段 compile 是另行检查，不能由顶层编译代替。最初 EOF 空行退出 2、review 1 的语法遗漏以及 probe 的错误/skip 日志均保留。38 个初始 dirty Python 哈希均未变。

没有重跑全套、性能计时、GUI、输入、游戏、协议、DPI、构建、打包或推送；没有发现需修改产品的已复现缺陷。本批 17 个标题在相关测试中通过，不预先从全量账本扣减；L2 工业导航/加成与其他剩余标题仍未处理。候选交独立复查，未提交，全局四项目标仍开放。
