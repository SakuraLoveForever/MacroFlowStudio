# 原生 PySide6 控件替换 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 移除 QFluentWidgets 运行依赖，保留当前界面、功能、数据和输入/执行生命周期。

**Architecture:** 保留现有 PySide6 页面、QMainWindow、session、服务与主题。优先使用项目已有原生按钮、表格重排、对话框及滚动代码；只补实际缺失的搜索装饰、开关绘制和表格绘制，不模拟旧库 API。

**Tech Stack:** Windows x64 / Python 3.13 / PySide6 Essentials与Shiboken6 6.12.0 / 现有QSS与MIT图标资源；无新增主题框架。

**Spec:** [原生控件替换设计](../specs/2026-12-05-native-qt-widgets-design.md)

**Blueprint:** [新绘蓝图与历史结构图浏览页](../../design/native-qt-20261205/index.html)；[图源/范围说明](../../design/native-qt-20261205/README.md)。新绘仅工作台820×480、控件状态1280×900、确认框820×480；其他尺寸和页面引用历史图，当前源码优先。

**Status:** **用户于2026-12-05批准实施，随后明确接受17种Tabler图标及追加4种菜单图标轮廓例外；其余界面与功能约束不变。** Task1–4已独立PASS；Task5正在清理依赖并完成后台回归，尚待最终独立验收。实际证据与未验证项见[执行记录](../../design/native-qt-20261205/implementation.md)，设计检查不等于真实运行验收。

## Global Constraints

- Windows 桌面，Python 3.13，沿用项目 PySide6 Essentials / Shiboken6 6.12.0；不顺带升级版本。
- 主窗口默认客户区820×480、最小600×312、大窗1280×800；独立源码窗最小720×480、初始1100×740。
- 字体Microsoft YaHei UI；`ui_font_scale` 仅90、95、100、105、110；现有颜色token、布局与所有文案保持。
- 不改业务服务、持久格式、快捷键语义、运行前保存、停止清理、私有桌面策略；不新增兼容包、fallback或完整第三方主题。
- 基线HEAD为`30d5e048ae0e6a12338e98d883b9fe61d3077b55`；其他任务dirty逐项保留，只提交本任务验收过的差异。
- 自动测试只经项目受约束后台运行器。禁止可见GUI、离屏Widget绕行、真实键鼠/截图/游戏；跳过与历史失败照实保留。
- 禁止在本轮构建EXE/ZIP、安装依赖或发布。未来移除包依赖与最终产物许可审查分别验收。
- 每阶段由implementer修改、fresh reviewer独立验收；用户可见形状/布局超出蓝图即先补图确认。

## Review Focus

1. 多选含勾选状态的表格：点击复选框只切该模型值，右键保留原多选；拖拽只作用当前steps/globals区。Task 3钉住。
2. 用户停读历史日志时新日志到达：保留锚点和横向位置，导出不漏搜索隐藏行，清空不删磁盘。Task 3钉住。
3. 按Enter/Esc或关闭确认框：取消默认，停止/清空业务调用只在确认时恰好一次；焦点回原触发入口。Task 4钉住。
4. 截图试测取消/关闭后回调到达：不重显busy条、不恢复已结束owner、不触发动作；F12仍取消现owner。Task 4钉住。
5. 600×312、110%字体及长文本：全部原入口仍可达，不靠缩字/删字段；旧GUI用例被后台跳过时不冒称通过。Task 5钉住静态/状态边界，真实视觉另记待确认。

## 文件与职责边界

| 范围 | 允许修改（批准后） | 不涉及 |
| --- | --- | --- |
| 基础控件/外观 | `ui/qt/widgets/common.py`、新增`widgets/search.py`；`theme.py`；13个直接import文件中对应调用；`ui/assets/`明确许可图标 | 主题框架迁移、视觉改版 |
| 表格/滚动 | `widgets/reorder_table.py`、移除`widgets/fluent_table.py`；必要新增`widgets/table.py`；`controls.py`、`log_highlighter.py`、`pages/logs.py`、`pages/workflows.py` | 日志store/工作流执行模型重写 |
| 对话框/开关/busy | `widgets/dialog.py`、新增`widgets/toggle.py`；`app.py`、`pages/settings.py`、`module_editor.py` | 设置格式、业务取消机制变化 |
| 依赖/收集 | `requirements-qt.txt`；经实际引用证据确认必需的`MacroFlowStudio.spec`等收集入口；许可与开发文档 | 发行安装包、自动升级、远程发布 |
| 测试 | 下列真实已有模块＋明确命名的新行为测试文件 | 简单删除失败测试/仅换isinstance类型/绕过后台guard |

所有`ui/qt/`前缀为`src/macroflow/ui/qt/`。实施前若实际差异需要增加所有者文件，先更新范围并复核；不为预计的未来控件扩大新模块。

## Task 1：冻结行为基线与图标决策

**Files:** 只在`.tmp/native-qt-replacement/`保存诊断；本设计、计划及蓝图按实际确认记录更新。此任务不改产品。

**Interfaces:** 消费当前工作区、`design-system/macro/MASTER.md`和获批准蓝图；产出文件哈希、13文件/21符号复核清单、所有旧库引用（包含字符串/资源/构建）及图标去向清单。

- [x] 确认用户明确批准的版本/蓝图，记录未批准图标与未覆盖视觉检查，不扩大为默认迁移许可。
- [x] 记录`git status --short`、相关文件SHA256、既有dirty差异；只读扫描`qfluentwidgets|qframelesswindow|FluentIcon|scrollDelagate|scrollDelegate|setCustomStyleSheet`。
- [x] 逐个Fluent图标确认独立许可或候选形状对照。无可核实许可且要求轮廓不变的项暂停，不复制旧资源。
- [x] 先跑既有相关后台测试取得同场基线；失败/跳过/超时逐条保存，不改成通过。测试命令按下文公共入口，模块组见Task 2–5。
- [x] 把测试基线、真实图标方案及用户视觉核对方式交独立审查；满足后才进入Task 2。

## 公共验证入口

下列是**批准后执行的命令模板**，不是本轮执行记录。使用已有环境；若缺依赖先报告，不自动安装。

```powershell
$Python = 'C:\Python313\python.exe'
& $Python tools/dev_check.py related <本任务列出的测试模块> --timeout 180
```

该工具设置`.tmp/dev-deps`、`.deps`、`src`，依次做导入契约、后台unittest和编译，日志进`.tmp/test-logs/`。延长预算显式改`--timeout`；针对新测试的红绿阶段也经相同入口。成功标准是相关新行为断言通过、相关旧边界不回归，且独立列出实际skip/失败；不是仅命令返回0。

## Task 2：原生基础控件与主题调用连通

**Files:** `widgets/common.py`、新增`widgets/search.py`；`theme.py`；`app.py`、`task_workbench.py`、`widgets/studio_panels.py`、`python_source_editor.py`、`pages/plugins.py`、`module_editor.py`中的按钮/输入/标签/图标调用；`widgets/studio_panels.py`中的命令结果`ListWidget`迁为`QListWidget`；`tests/test_qt_native_controls.py`（新）、`tests/test_macro_console_shell.py`、`tests/test_qt_theme.py`、`tests/test_qt_task_workbench.py`。

**Interfaces:**
- 消费已有`standard_button(text,on_click=None,parent=None)`、`PrimaryButton(text,parent=None)`、`tabler_icon(name)->QIcon`、`app_font`和`apply_theme`。
- 产出`SearchField(parent=None)`（原生`QLineEdit`＋两枚`QToolButton`/局部布局，保留右侧图标/原尺寸与焦点清空显隐，使用原生`textChanged`及`clear`）；`StudioCommand.icon: QIcon`，调用方直接传QIcon、不再调用`.icon()`。
- 命令结果使用原生`QListWidget`，保留`itemClicked` / `itemActivated`和`Qt.UserRole`命令键；过滤后选首项、上下键环绕、空结果不执行以及选中/悬停主题保持。管理列表已经原生，不额外替换。
- 不增加旧构造签名兼容；使用原生`setIcon`、`QLabel`、`QLineEdit`和现有objectName/字体角色。

- [x] **红：** 新增`test_qt_native_controls`的`test_search_clear_preserves_filter_and_command_keyboard_contract`、`test_buttons_keep_callback_menu_and_accessible_name`、`test_command_icon_is_qicon_without_fluent_protocol`、`test_command_list_preserves_native_activation_roles_and_selection`。以可调用方法mock/静态构造契约断言：清空发空查询、Enter恰好一次选择、上下键环绕、空结果不执行；原生列表点击/激活均按`Qt.UserRole`命令键执行且不重复，过滤后首项选中，选中/悬停绘制保留既有主题规则；按钮原callback/menu不变。经后台入口确认新接口未实现导致预期失败。
- [x] **实现：** 用原生按钮/标签/输入替换当前阶段调用，保留控件引用名/布局/信号/权限态。同步`PushButton`选择器到实际原生class或objectName；删除该阶段无用setTheme调用，不建立新主题开关。
- [x] **绿：** 运行`tests.test_qt_native_controls tests.test_macro_console_shell tests.test_qt_theme tests.test_qt_task_workbench tests.test_script_editor_window`；原有原生/只读预设、当前任务运行语义、默认尺寸与字号token断言保留。
- [x] **复核/提交：** fresh reviewer核调用与行为，不把更新isinstance当功能证明；只提交本阶段差异及summary，不push。

## Task 3：表格、页签与原生滚动

**Files:** `widgets/reorder_table.py`、`widgets/fluent_table.py`（迁完删除）、必要`widgets/table.py`；`controls.py`、`theme.py`、`log_highlighter.py`、`pages/workflows.py`、`pages/logs.py`；`tests/test_qt_native_tables.py`（新）及已有`test_qt_workflow_sections.py`、`test_qt_workflow_checkboxes.py`、`test_qt_smooth_scroll.py`、`test_qt_logs_clear.py`、`test_qt_module_log_console.py`。

**Interfaces:**
- 沿用`ReorderTableView.rowsDropped(list,int)`和`reorder_rows(items,rows,boundary)`；新增绘制代理只保留Qt原生`paint/initStyleOption/editorEvent`签名。
- `WorkflowItemDelegate`不再与旧TableItemDelegate多继承；保留已有`ElidedTextDelegate`完整提示与“按下不切勾选、release切一次”边界。
- `QTabBar`的`currentChanged(int)`由页面固定tuple `('steps','globals')`映射；计数用`setTabText`，相同路由不重复更新session。
- `smooth_wheel(area,event)->bool`、`isolate_nested_wheel(widget,event)->bool`签名保持；平滑禁用采用明确Qt动态属性`studio_smooth_scroll=False`，日志表设置此属性；删除SmoothMode与旧delegate探测。

- [x] **红：** 新增`test_qt_native_tables`：`test_checkbox_release_changes_once_without_losing_multiselection`、`test_right_click_preserves_selected_range`、`test_tab_index_maps_routes_and_count_titles_without_rebinding`、`test_log_table_explicit_no_smooth_mode_is_native`。mock真实模型/selection与事件协议，不构造Widget。验证失败来源为缺少目标原生行为而不是环境错误。
- [x] **实现：** 复用原生重排表；清除旧setBorderVisible/setSelectRightClickedRow，原右键多选行为在项目事件逻辑中保留。日志severity chip、行字体和selection绘制迁到Qt代理。QSS重写选择器但保留几何token。滚动只沿现有native bar动画，不再有overlay delegate。
- [x] **绿：** 运行`tests.test_qt_native_tables tests.test_qt_workflow_sections tests.test_qt_workflow_checkboxes tests.test_qt_smooth_scroll tests.test_qt_logs_clear tests.test_qt_module_log_console tests.test_qt_page_interactions`。保留既有具名案例：`test_global_drag_does_not_reorder_execution_steps`、`test_step_context_menu_keeps_the_selected_range_and_targets_the_clicked_row`、`test_nested_edge_hands_smooth_motion_to_the_outer_page`、`test_touchpad_modifiers_and_reduced_motion_use_native_scrolling`、`test_confirmed_clear_preserves_disk_and_shared_history`、`test_export_includes_all_display_history_and_original_multiline_text`。
- [x] **复核/提交：** 旧Fluent专属测试迁为等价native断言；只删除已消失的内部实现断言，不删除选择/勾选/锚点/停止约束。fresh reviewer检查后提交本阶段。

## Task 4：确认框、减少动效开关与识别busy生命周期

**Files:** `widgets/dialog.py`、新增`widgets/toggle.py`、`app.py`、`pages/logs.py`、`pages/settings.py`、`module_editor.py`；`tests/test_qt_native_dialogs.py`（新）、`tests/test_qt_native_controls.py`；已有`test_qt_module_recognition_test.py`、`test_qt_settings_management_console.py`、`test_qt_logs_clear.py`。

**Interfaces:**
- `confirmation_dialog(parent,title,text,*,confirm_text)->QDialog`；现有删除包装保留，停止/清空用`exec()==QDialog.Accepted`，取消是default/focus/Esc，接受按钮autoDefault关闭。
- `ToggleSwitch(text,parent=None)`继承QCheckBox，使用`toggled(bool)`，保留`setChecked/isChecked`。设置初始化先setChecked再connect；点击仍调用同一个`_set_reduce_motion(bool)`，保存同一key。
- busy条直接QProgressBar range(0,0)，显示与隐藏由当前owner生命周期控制；无新worker/timer/取消协议。

- [x] **红：** 新增`test_confirmation_cancel_enter_escape_never_stops_or_clears`、`test_confirmation_accept_calls_original_action_once`、`test_reduce_motion_initialization_does_not_save_and_toggle_saves_once`、`test_late_sample_result_does_not_restart_hidden_progress`。方法级mock验证调用次数/参数、状态与默认button配置；新接口缺失时红。
- [x] **实现：** 把两个Fluent确认框、开关和进度条替换为项目原生组件。保持既有对话框布局/尺寸规则、原文案/按钮顺序及取消默认，取消后保留输入，关闭恢复原焦点。蓝图审阅板的660×144框只表达文案/焦点契约，不是应用实现尺寸或改版授权。切换“减少动效”即时影响现有动画检查，不新增闲置动画。
- [x] **绿：** 运行`tests.test_qt_native_dialogs tests.test_qt_native_controls tests.test_qt_module_recognition_test tests.test_qt_settings_management_console tests.test_qt_logs_clear tests.test_qt_settings_disclosure`。保留现有`test_global_f12_cancels_desktop_recognition_and_drops_a_late_result`、`test_local_f12_and_editor_close_cancel_only_the_active_owner_then_allow_restart`与截图遮罩恢复案例。
- [x] **复核/提交：** fresh reviewer核确认/取消返回值、owner取消、QObject销毁与signal是否重复；通过后只提交该阶段。

## Task 5：依赖清理、全路径回归与交付边界

**Files:** `requirements-qt.txt`，实际包含旧库资源的收集入口，必要许可/开发文档；相关旧库测试引用；新增`tests/test_qt_native_dependency_boundary.py`；`tests/test_qt_ui_font_scale.py`、`tests/test_qt_fluent_workbench.py`（保留行为目的，名称是否改名不影响覆盖）。

**Interfaces:** 运行入口仍`run.bat`；最终应用无qfluentwidgets导入/运行时资源。`qframelesswindow`若移除后仍被其他真实路径使用则保留并单独列许可，不能根据本次无直接import就盲删。

- [x] **红：** 新增`test_application_has_no_fluent_import_or_embedded_source_dependency`、`test_qt_requirements_do_not_install_fluent_widgets`。检查实际import、字符串子进程片段、spec/资源名单而非只看包名。因当前尚有依赖而失败。
- [x] **实现：** 仅在全部运行调用迁完后删除requirements旧库项、旧表格模块和死CSS/资源入口；核对PyInstaller实际收集配置。不删除依赖目录来伪装源码清洁，不在用户当前环境卸包。更新现有许可说明仅记实际依赖事实，不宣称包已合规。
- [x] **关联回归已执行（原13个失败保留）：** 运行所有Task 2–4模块，再追加`tests.test_qt_ui_font_scale tests.test_qt_settings_layout tests.test_qt_core_lifecycle tests.test_qt_startup_imports tests.test_window_display_barrier tests.test_workflow_display_barrier`。静态验证默认/最小/独立窗尺寸不变、90–110字体范围不变、关键入口/accessibleName保留。
- [x] 经`tools/dev_check.py full --timeout 180`跑允许的全量；必要时显式延长，不以旧失败掩盖新回归。与Task 1同场基线比较失败/skip，保留日志与命令。
- [x] 将获批准蓝图逐项列为“后台已核/用户视觉已核/尚未核”。600×312与110%字体、长文本、hover/focus、表格滚动、弹窗/图标的真实显示必须由获允许的方式核对；当前禁止自动GUI，故不得擅自跑既有offscreen子进程。被guard跳过的用例列未验证，不计通过。
- [x] 启动fresh reviewer检查完整候选和依赖边界。没有独立PASS不宣布迁移完成；缺少必要视觉证据时只交付已验证源码状态与待验清单。
- [x] 只提交本任务改动及summary；不push、不构建。未来用户单独要求构建时，再对**新产物**做全量测试、`verify_build.py`、包内旧库/QRC/字节码/模型清单与LGPL义务检查，旧包不冒充新版本。

执行结果：Task5独立源码PASS。全量180秒超时未通过；34模块保留原13个失败，补充32模块及compile通过。打勾表示对应执行/记录/交付步骤完成，不代表未运行GUI或全量测试通过。

## 设计阶段实际检查与未验证

本计划引用的现有测试模块/具名方法、组件入口及窗口/字体值由只读源码核对；新测试名称是后续计划，不是已存在或已执行成果。本轮只检查文档路径、结构和本设计内部一致性；没有修改或运行应用测试。

设计阶段未验证真实Qt绘制、键盘焦点、读屏、高DPI、动画帧、游戏功能或发布包合规。用户已确认并进入实施；当前进展以[执行记录](../../design/native-qt-20261205/implementation.md)为准，不把设计阶段检查追记成运行通过。


执行补充：Task 3 包含独立审查证实的 Task 2 共享按钮、输入、搜索及命令列表状态修复，实际范围以执行记录和候选清单为准。用户额外批准四种输入菜单 Tabler 图标，合计 21 种；其他 UI 与功能约束不变。Task 3 经用户授权追加第四轮独立复验 PASS。
