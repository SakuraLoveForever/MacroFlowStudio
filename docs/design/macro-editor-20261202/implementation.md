# Task 8：脚本 / 多任务主页面实施交接

日期：2026-12-02。实施基线：`da5e1321`。用户已明确确认推荐蓝图。**候选2已获第2轮独立审查PASS，限源码及获准后台验收范围。** 首轮两类阻断与返工证据保留。由协调者提交本阶段；未推送、构建或打包。

独立复验：195项189通过/6跳过，imports/tests/compile均exit0，报告`dev-check-related-1796190194242137400.json`；独立探针4/4通过，包括受限viewport重排、真实session脏状态及完整_refresh_model接入QtCore selection后的ID保持。12份冻结hash一致，14项原业务方法AST与基线一致。记录`.tmp/test-logs/editor-impl-review2-independent.log`。未验证真实渲染、DPI、键盘/读屏或游戏执行；扩展与中间全量红项仍保留，不称全仓通过。

## 修改范围

- `src/macroflow/ui/qt/app.py`：脚本文档命令带（文件、保存、刷新/取消），原类型/章节/文件选择器；将原全局检测、录制、单步对象放入执行选项区。整个脚本工作区只包一层正文 `QScrollArea`，执行底栏仍是主壳的同级区域。
- `pages/scripts.py`：文档概览、原生/逻辑/文本源码与保存状态、原独立源码窗/属性入口；大窗分栏、窄窗纵向。执行选项、录制/单步、脚本设置/动作运行和原条件入口保留。动作表继续隐藏，不替代默认文档视图。
- `pages/workflows.py`：embedded 文档名称、直接保存、只读/dirty 状态；移除重复的“启动任务”，运行继续经固定底栏和 `run_current`。全局选项/清空在空间不足时收入原“更多”；编辑选中仍直达。步骤/全局模块表与添加表单仍为原对象、原模型和会话。
- `tests/test_qt_editor_console.py`：24 项后台合同（首轮18项、返工6项），使用真实 session / QtCore model / selection model 和受控 mock 控件边界，无窗口实例。
- 原有 clean fixture 最小迁移：`test_macro_console_shell.py` 增加真实新增按钮；`test_qt_workflow_start.py`、`test_script_editor_window.py`、`test_script_properties_ui.py`、`test_script_source_gutter.py` 增加既有刷新 owner 的真实空闲 `LibraryRefresh` 与必要信号/库字段。没有放宽原断言或换掉实际保存/刷新调用链。
- 全量后追加两个直接受影响的 clean fixture：`test_qt_startup_imports.py` 补真实数字几何/空动作形状，保持全部页面构造运行；`test_qt_mojin_authoring.py` 保留 canonical 路线条件和原编辑回调，将旧标题旁位置合同迁移为批准的概览入口/文档状态。两个现有 GUI 子进程测试仍由守卫跳过，没有绕过守卫运行。

未修改：theme、模块/插件/日志/管理/设置页面、独立源码窗内部、业务对话框内部、执行服务、快捷键实现、旧 PNG/source-map/generator/check 证据，以及工作区其它已有 dirty 文件。

## 实现与保留边界

### 脚本

- 保存按钮只调用 `ScriptsPage.save`。运行、录制、单步继续调用既有业务回调；F8/F9/F10/F12 不重新绑定，不把底栏标为 F9/F10。
- `context.script_editor_window(session, owner)` 继续复用同一 session 的独立窗口。源码文本变化仅更新概览 dirty 状态；每个原窗口只连接一次反馈，不在 resize/reflow 时重建控件、信号或定时器。
- 源码路径可选择复制、换行、显示完整 tooltip。新入口有原生文本和 accessibleName；名称以 PlainText 显示。空文档保留文件入口与说明，并禁用无文档操作。
- 脚本页正文只有外层工作区滚动。原 `action_editor_scroll` 仍存在但隐藏，原设置/动作运行窗口保持独立，不形成第二层可见整页滚动。
- 分栏以实际正文宽为输入，900 逻辑像素为已批准大窗的分栏下限，必要宽度还取现有控件 sizeHint 的更大值；字体增大时可继续纵向。三选择器保留当前对象，grid 根据当前可用宽与最小提示宽换行，不缩字。
- 隐藏动作工作区更新时，相同数据不重置模型；变化时按 `action_id` 保留选择、当前动作与滚动锚点。源码光标驱动动作范围的原语义仍保留。

### 多任务

- 所有 `.py`（包括 native helper 格式与大小写后缀）继续为静态只读预览。没有执行 builder 填表；空静态预览仍可走原运行构建路径。原生空 JSON 队列仍禁用运行。
- 原生 dirty 文档的 `_prepare_run` 先保存；失败保留错误原文与草稿，不调用启动。Python source 不经过新建的通用预保存层。停止/构建/收尾期间的新保存、添加、导入和编辑按钮按原 `_can_edit` 禁用。
- 主页面仅 `queue_scroll` 承担整个正文滚动；表格保留自己的行滚动与横向滚动。九个逻辑列全部存在；超出可用宽时把间隔/超时放在右侧，不隐藏它们。实际列宽仍由原字体/Qt header 决定。
- 原添加任务表单保留类型、分类、章节、关卡、次数、执行内容/版本、设置并加入/加入及插件/房间联动。grid 仅移动原 label/control，列数不变时不重复重排。执行内容使用现有 `ResponsiveRow`，不足时按钮换行，不固定配置按钮旧文本宽度。
- 选择、当前步骤与表内滚动位置按 `step_id` 留存；模型重置期间不覆盖快照，删除步骤后不误选另一个同序号步骤。切 tab 不重建 model/proxy。checkbox 仅更新 dirty 状态，不刷新整页/表头。
- standalone 原运行卡、资料库、设置位置与 HBox/resize 路径保留；重排与重复启动合并只针对 embedded 主页面。原上下文菜单及“更多”的低频动作不删除。

所有切换为原生即时布局，无新增动画、忙等待、假百分比或装饰 timer。没有 GUI 响应/帧率/性能提升的实测声明。

## 复用依据

本轮联网核对 [Qt QScrollArea](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QScrollArea.html)、[QHeaderView](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QHeaderView.html) 与 [Qt 官方 FlowLayout 示例](https://github.com/pyside/pyside-setup/blob/dev/examples/widgets/layouts/flowlayout/flowlayout.py)。直接复用已装 PySide6/Fluent，以及项目现有 `PageHeader`、`ResponsiveRow`、`Card`、`FlowLayout`、模型和 delegate。不新增依赖、不迁移技术栈。现有 FlowLayout 已有 BSD-3-Clause 来源与许可证文件，本轮没有再拷贝上游实现。按官方要求修正工作流 scroll body 的 layout 在 `setWidget` 之前建立。

## 验证环境与命令

PowerShell，工作目录为项目根。所有测试均通过项目 guarded runner；没有 QApplication/QGuiApplication/QWidget/Tk、offscreen 或完整 AppContext 构造。新增测试也不创建 QCoreApplication。

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
New-Item -ItemType Directory -Force .tmp/test-logs,.tmp/macro-editor-implementation | Out-Null
```

### 红绿和失败记录

| 命令 / 日志（均在 `.tmp/test-logs/`） | 观察结果 |
| --- | --- |
| `tests/run_headless.py tests.test_qt_workflow_fixed_layout tests.test_qt_workflow_sections tests.test_qt_workflow_start tests.test_script_editor_window tests.test_script_document_save tests.test_qt_save_guard_identity tests.test_macro_console_shell` → `macro-editor-baseline.log` | 基线 75 项，1 fail / 6 errors。workflow start / detached source save 的旧 fixture 缺刷新 owner；本轮随后补齐真实 owner，不能标为无关旧业务失败 |
| `tests/run_headless.py tests.test_qt_editor_console` → `macro-editor-red.log` | 实现前 7 项红：2 failures / 5 missing-method errors；命令带保存/状态与 reflow/稳定身份能力尚不存在 |
| `tests/run_headless.py tests.test_qt_editor_console.ScriptIdentityTests` → `macro-editor-action-red.log` | 1 error：动作身份刷新方法尚不存在 |
| `tests/run_headless.py tests.test_qt_editor_console.EditorConsoleTests.test_picker_reflows_the_same_three_widgets_using_available_width` → `macro-editor-picker-red.log` | 1 failure：旧空 reflow 没有移动选择器 |
| `tests/run_headless.py tests.test_qt_editor_console.EditorExecutionTests.test_checkbox_only_updates_dirty_status_without_header_or_table_reset tests.test_workflow_editor_responsiveness.WorkflowEditorResponsivenessTests.test_repeated_checkbox_edits_only_refresh_dirty_indicator` → `macro-editor-checkbox-red.log` | 2 failures，确认本轮一度把 checkbox 变成全页 header 更新；已恢复轻量 dirty 更新，不修改原响应性断言 |
| `tests/run_headless.py tests.test_qt_editor_console.EditorConsoleTests.test_text_source_summary_does_not_claim_native_action_document` → `macro-editor-text-red.log` | 1 failure，文本来源曾误标原生；已单独显示“文本源码” |

中间实现的缩进错误、测试替身数字缺失、脚本分栏阈值、原生测试未发模型通知/未制造 dirty 等失败，原日志 `macro-editor-green1/2/3.log`、`macro-editor-related1.log`、`macro-editor-acceptance1.log` 保留。没有用这些失败日志宣称通过。

### 首轮候选相关检查（历史）

```powershell
& C:/Python313/python.exe tools/dev_check.py related `
 tests.test_qt_editor_console tests.test_macro_console_shell `
 tests.test_qt_workflow_fixed_layout tests.test_qt_workflow_sections tests.test_qt_workflow_start `
 tests.test_script_editor_window tests.test_script_properties_ui tests.test_script_document_save `
 tests.test_qt_save_guard_identity tests.test_qt_script_import tests.test_qt_studio_script_picker `
 tests.test_script_toolbar_chapter tests.test_qt_workflow_steps tests.test_qt_workflow_toggle `
 tests.test_workflow_editor_responsiveness `
 tests.test_qt_scripts_page_build.ScriptOptionsDialogTests.test_options_are_owned_by_separate_dialogs_and_footer_buttons_keep_plain_captions `
 tests.test_qt_scripts_page_build.ScriptOptionsDialogTests.test_options_open_as_modeless_windows_without_executing_a_modal_loop `
 tests.test_qt_startup_imports.QtStartupImportTests.test_all_internal_imports_including_function_bodies_resolve `
 tests.test_qt_startup_imports.QtStartupImportTests.test_main_window_assembles_all_pages_and_hooks_with_mock_controls `
 tests.test_qt_startup_imports.QtStartupImportTests.test_startup_constructors_with_mock_controls_and_services `
 tests.test_qt_startup_imports.QtStartupImportTests.test_workflows_page_section_builders_run_after_assembly `
 tests.test_qt_mojin_authoring
```

结果：**188 项，OK（6 skipped）**；imports / tests / compile 三阶段 exit 0。报告 `dev-check-related-1796189073319833800.json`，三个原始日志同前缀；顶层命令输出 `macro-editor-dev-related-freeze.log`。前一次 181 项/4 skipped 的通过记录 `dev-check-related-1796188684667424800.*` 仍保留。这是后台合同/业务验证，不是 188 项 GUI 视觉验证。

### 扩展检查和剩余问题

`macro-editor-expanded1.log` 记录扩展 193 项的中间运行：6 failures / 14 errors / 4 skips。原始模块列表完整保留在日志测试名中。本轮直接新增的 shell 字段与两个基础保存 fixture 漏项已修；扩展发现的另外两个保存 fixture（properties/source gutter）也已补真实 LibraryRefresh，保存原断言现通过。

最终候选按下列完整命令重跑，`macro-editor-expanded-final.log` 为 **202 项，6 failures / 12 errors / 4 skips，exit 1**，没有把下列剩余问题省略为全绿：

```powershell
& C:/Python313/python.exe tests/run_headless.py `
 tests.test_qt_editor_console tests.test_qt_script_close tests.test_qt_script_import `
 tests.test_qt_script_globals tests.test_qt_studio_script_picker tests.test_script_toolbar_chapter `
 tests.test_qt_workflow_steps tests.test_qt_workflow_toggle tests.test_qt_workflow_sections `
 tests.test_qt_hotkey_script tests.test_qt_referenced_script tests.test_script_run_count `
 tests.test_script_source_gutter tests.test_script_properties_ui tests.test_qt_workflow_start `
 tests.test_script_editor_window tests.test_macro_console_shell
```

扩展仍存在、且对应产品方法与 Task 8 基线相同的问题包括：

- `test_qt_script_globals.StandaloneMonitorTests` 的 `_start` 替身不接受 `execution_kind`（3 subcases）。
- `test_qt_hotkey_script.HotkeyScriptResultTests` 与 `test_qt_referenced_script.PlayScriptTests` 缺 `_apply_background_policy` 的旧 context 替身。
- `test_script_run_count.ScriptRunCountTests` 缺 `is_text_source` 的旧 session 替身（4 subcases）。
- `test_script_source_gutter` 两个参数弹窗测试缺 `_source_window`；`macro-editor-acceptance4.log` 单独运行 48 项确认仅剩这 2 errors，其保存测试已经通过。
- `test_qt_script_close.test_close_keeps_copy_and_clears_draft` 仍期待深拷贝 session，而当前既有关闭路径保留原 session。
- `test_qt_scripts_page_build...test_script_terminal_status_releases_the_run_strip_and_preserves_status` 的旧 run strip/tooltip 合同与 Task 2 当前实现不同，含缺真实 `run_state.total` 的 Mock；`macro-editor-checkbox-green.log` 保留该命令 23 项、10 failures / 3 errors。该命令中的新 checkbox 与原响应性测试、两个原设置窗口装配测试均通过。没有改旧断言使其变绿。

“与 Task 8 基线相同”仅表示未由本轮新增，不代表整个升级目标开始前就存在、也不代表正确；`4f509aad` 的刷新 owner fixture 漏项明确来自前阶段。静态 AST 对比证据为 `.tmp/macro-editor-implementation/unchanged-business.json`；不把它说成完整旧版本运行。

全量检查命令为 `& C:/Python313/python.exe tools/dev_check.py full --timeout 600`，输出 `macro-editor-dev-full.log`；该次全量装载发生在最后的分栏/standalone/checkbox/文本类型自查修改之前，因此只是中间候选证据。

实际完整运行 **8,976 项，417.053 秒，71 failures / 161 errors / 278 skipped，exit 1**；测试阶段进程耗时 421.271 秒，未超时。报告 `dev-check-full-1796188482422704800.json`，原始测试日志同前缀 `-tests.log`。imports exit 0；由于 tests 失败，dev_check 没有执行该次 compile 阶段，最终相关检查的 compile 另有 exit 0 证据。全量失败名称索引另存 `.tmp/macro-editor-implementation/full-failure-index.json`。

其中本轮直接相关的 checkbox 轻量更新、startup 两个构造替身、摸金概览字段/旧布局断言均已定位并修正，最终上述 188 项 fresh 验证包含这些路径。`macro-editor-fixture-final1/2.log` 保留 fixture 迁移中的运行：最终整个 startup+mojin 两模块 8 项只剩 1 个与本轮未改模块页面相关的 `_sync_bulk_controls` 旧替身缺项，2 个 GUI 子进程跳过；没有把整个模块称作全过。最终相关命令列明了实际运行的四个 startup 检查，不含该失败项。其它全量业务失败不在本次批准 owner 内，完整原文和索引交协调者处理；本轮不宣称全量通过，也没有再次用过滤命令冒充全量。

## 首轮审查返工与候选2

首轮 reviewer 的原始证据 `.tmp/macro-editor-review/review_contracts.py` 与 `.tmp/test-logs/macro-editor-review-contracts.log` 保持不变，原记录为3个失败。确认两类实际缺陷：设置 handler 改变真实 `ScriptSession.dirty` 后概览仍显示“已保存”；reflow 读取被 layout minimum 撑大的 toolbar/card body 宽度，窄 viewport 下仍保留三列/五列。

本次返工：

- 增加轻量 `_refresh_document_state`，仅更新类型/dirty 文本，不重绑源码、不发整页 signal、不调用标题布局。覆盖复活、前置窗口启停/间隔/选择/清除、分类、触发选择/清除/对话框；动作变更经原 `_refresh_editor` 汇合更新，独立批量延迟路径直接更新。名称/打开/保存/撤销重做继续走已有文档同步。更新安排在实际修改之后、可能失败的后续刷新/设置持久化之前，原异常不吞掉。
- 脚本 picker 读取 `scripts_scroll.viewport` 的可用宽，扣掉真实 content/toolbar/grid margins；显式 minimumWidth 与字体 hint 共同决定换行。文档分栏也通过同一 viewport 可用宽提供者决定，避免内容最小宽再次撑回旧布局。
- 工作流添加表单读取 `queue_scroll.viewport` 的可用宽，扣掉正文、Card、body layout 和 fields margins，按实际水平 spacing、显式 minimumWidth 和字体 hint 选列数。两页监听所属 viewport Resize；布局相同则不重复移动控件，不新增 timer/signal，不更改 standalone 入口。
- 正式回归使用真实 QMargins 与独立 viewport owner 的 mock shape，保留原约束（viewport510/toolbar552、viewport510/body548），并增加窄/宽/窄往返、字体放大、显式最小宽、viewport事件、控件不重建、所有设置/对话框/动作修改和原错误传播检查。原临时探针没有被修改或覆盖；不把其旧 fixture 原封不动说成新版本通过。
- 受影响的两个原 owned fixture 仅补新概览 label、真实 margins 与 viewport 数值；`test_script_source_gutter` 原保存/源码断言不变，并增加 dirty 可见性断言。没有增加真实 QWidget 或离屏测试。

红绿：`macro-editor-rework-red.log` 为正式3项/8 failures（含6个设置 subcases）；`macro-editor-rework-error-red.log` 为保留原刷新错误时 dirty 未及时更新的1 failure。原始错误保留。中间 `macro-editor-rework-expanded1.log` / `green2.log` 的旧 fixture 缺新label/数字形状错误也保留；`green3.log` 的25项、`macro-editor-rework-final-contracts.log` 的24项均 OK。

候选2最终命令：

```powershell
& C:/Python313/python.exe tools/dev_check.py related `
 tests.test_qt_editor_console tests.test_macro_console_shell `
 tests.test_qt_workflow_fixed_layout tests.test_qt_workflow_sections tests.test_qt_workflow_start `
 tests.test_script_editor_window tests.test_script_properties_ui tests.test_script_document_save `
 tests.test_qt_save_guard_identity tests.test_qt_script_import tests.test_qt_studio_script_picker `
 tests.test_script_toolbar_chapter tests.test_qt_workflow_steps tests.test_qt_workflow_toggle `
 tests.test_workflow_editor_responsiveness `
 tests.test_qt_scripts_page_build.ScriptOptionsDialogTests.test_options_are_owned_by_separate_dialogs_and_footer_buttons_keep_plain_captions `
 tests.test_qt_scripts_page_build.ScriptOptionsDialogTests.test_options_open_as_modeless_windows_without_executing_a_modal_loop `
 tests.test_qt_startup_imports.QtStartupImportTests.test_all_internal_imports_including_function_bodies_resolve `
 tests.test_qt_startup_imports.QtStartupImportTests.test_main_window_assembles_all_pages_and_hooks_with_mock_controls `
 tests.test_qt_startup_imports.QtStartupImportTests.test_startup_constructors_with_mock_controls_and_services `
 tests.test_qt_startup_imports.QtStartupImportTests.test_workflows_page_section_builders_run_after_assembly `
 tests.test_qt_mojin_authoring `
 tests.test_script_source_gutter.ScriptSourceGutterTests.test_real_settings_handlers_retain_dirty_source_and_write_live_settings
```

结果：**195 项 OK（6 skipped）**，imports/tests/compile 均 exit0；报告 `dev-check-related-1796190026556911500.json` 与同前缀日志，顶层输出 `macro-editor-rework-related-final.log`。上一次194项通过记录仍保留。按协调者要求不重复全量；前述8,976项是中间候选失败，不属于候选2全量通过证据。纯后台 constraint probe 仍不是实际 GUI 几何验收。

## 未运行 / 未证明

- 禁止启动实际 GUI、离屏 Qt、浏览器或游戏，故未验证真实 1280/820/600 渲染、DPI/放大字体、Tab 顺序与读屏、滚动焦点、鼠标悬停/按下外观、真实运行/停止/录制。
- 纯 mock / QtCore 证据不能证明滚动视口的实际几何或帧时间；本轮不声称这些已经通过。原字体、token、原生 focus/Tab 语义沿用，但仍须允许的人工运行检查。
- 未重新生成设计图与旧源码 hash，避免把设计时身份改成实现时身份。未构建 EXE/ZIP，默认仍用 `run.bat`。

待协调者将冻结候选交 fresh reviewer，按同一验收标准检查实际 diff 与新增文件。

冻结文件清单及 SHA-256：首轮 `.tmp/macro-editor-implementation/freeze.json` 原样保留，候选2使用 `.tmp/macro-editor-implementation/freeze-review2.json`。均仅包含本轮 3 个产品 owner、8 个测试文件和本说明；不包含其它已有 dirty 文件。限定路径 `git diff --check` exit 0（仅 Git 的现有 LF→CRLF 提示）。
