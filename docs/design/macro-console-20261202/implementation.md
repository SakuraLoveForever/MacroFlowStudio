# Task 2：已批准壳层与任务工作台实施候选

日期：2026-12-02。状态：**第3轮独立审查 PASS，仅限壳层/工作台后台验收；不是整个升级完成，也不是所有检查通过。**

## 批准与边界

用户查看三档工作台、多任务、状态蓝图后授权“你需要独立判断，使用你推荐的方式进行下去即可”。协调者据此批准本轮原生 Qt 渐进方案。管理入口展开前，协调者另生成、打开检查并在聊天展示 [管理菜单蓝图](management-menu-820x480.png)；本候选沿用该结构。

不新增依赖，不迁移技术栈，不改业务服务、执行线程、私有桌面、托盘、焦点策略或热键监听。未展示页面和弹窗不重排；所有页面继续使用 `_build_pages` 创建的原实例。共享颜色 token 随已批准 MASTER 更新；全局 `CONTROL_HEIGHT=24`、字体 point size 与原有缩放逻辑保留，只对 TaskWorkbench 的控件给局部高度样式。

## 实际函数与测试映射

| 实现 | 结果 | 后台验证 |
|---|---|---|
| `MainWindow._build_navigation`、`select_page`、`_update_navigation_density` | 工作台/多任务/脚本/动作模块/插件/管理/日志常驻；176/64/48 宽；设置和 Ctrl+K 在顶栏；导航自身可滚动 | 新 `ConsoleShellTests`、`ShellIntegrationTests`、`SharedDocumentContracts` 直接调用真实路由和布局更新方法，用 mock 代替 Qt 控件边界 |
| `_open_management_menu`、`_management_selected`、`open_management_tool` | 原搜索框和13项列表放进原生 `QMenu`/`QWidgetAction`；240 最小宽，最大400高且让出顶栏/底栏；点击或键盘激活才选择，重选同项仍可打开，选择后关闭；取消菜单不误选第二个导航项 | 新测试覆盖菜单高度/焦点调用、重选关闭、13项路由且不执行任务；实际 popup 渲染和 Esc 仍未验证 |
| `_build_dock`、`_update_controls` | 底部执行入口固定，沿用 `run_current` / `toggle_pause` / `_confirm_stop`；真实阶段、位置和错误；未知 total 隐藏进度条；脚本不继承工作流旧百分比；相同 dock 状态只写一次 | 新状态集成测试使用真实 `WorkflowRunState` 和 `ScriptExecution`；`tests.test_workflow_run_state` |
| `TaskWorkbench.__init__`、`_reflow` | 原两卡合为任务配置卡；预设、模式、首次、循环、次数、超时和查看/保存保留；右栏执行状态与事件日志摘要；宽度小于720时同一组控件纵向滚动，不重建会话 | 新 reflow 边界测试；既有真实窗口测试被后台 runner 跳过，不称几何验收 |
| `can_run`、`prepare_workflow`、`save_preset`、`update_availability` | 首次/循环组合、次数/超时不变；复杂原生预设仍只读并指向多任务；空配置保存禁用且不弹名称框；忙碌/清理时禁止改配置 | 新测试实际创建 `WorkflowSession` 检查保存步骤字段，并覆盖取消与只读/禁用分支 |
| `set_execution_state` | 来自 shell 原业务状态；仅签名变化才更新状态控件，保留位置和完整错误；等待启动明确呈现 | 新测试去重、错误、停止中、延迟启动 |
| `_queue_recent_logs`、`_flush_recent_logs` | 只从 `context.log_lines` 读取最近4条事件，不复制无限日志模型；单条摘要最多240字符加省略号，完整事件留原日志页；80ms单次合并，不常驻轮询，隐藏时只置dirty | 新测试事件顺序、上限、原store不变、隐藏不刷新/可见后合批；完整日志页来源/过滤/导出不改 |

即时原生 hover/focus/pressed/checked 样式，无页面动画或新增动画定时器。未新增“减少动态效果”设置；现有 `ui_reduce_motion` 逻辑继续保留，新壳层即时更新无需等待动画。

复用研究见 [reuse-research.md](reuse-research.md)；本轮另核对 [Qt QWidgetAction 官方文档](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QWidgetAction.html)，直接嵌入原搜索/列表，未增加自定义弹出框架。

## 红绿过程与命令

所有命令在项目根目录、Windows PowerShell 执行，测试前设置：

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
```

- `C:/Python313/python.exe tests/run_headless.py tests.test_macro_console_shell`：初次7项，1 failure/6 error，确认导航密度和缺少状态/可用性/日志方法；第一次实现后4通过、3 fixture error（新测试漏 `preset_combo`），补完整fixture后7通过。日志：`console-shell-red.log`、`console-shell-green-1.log`、`console-shell-green-2.log`。
- 扩展真实状态/业务测试后19项，最初3 failure：等待启动未进入首页、日志长文本未收束，以及新fixture漏management页面；补fixture与实现后19通过。日志：`console-shell-red-2.log`、`console-shell-green-3.log`。
- 共享文档补充测试首轮因误继承导致重复旧测试和 Windows 路径期望写成斜杠而6 failure；修正新测试结构为独立 TestCase 和 Windows 字面路径，未改产品迎合错误fixture。日志：`console-shell-integration.log`。
- 菜单取消状态红测试23项中1 failure（管理按钮会保留第二个checked）；实现恢复当前管理状态后新23项通过。日志：`console-shell-red-menu.log`、`console-shell-focused.log`。
- `C:/Python313/python.exe tests/run_headless.py tests.test_macro_console_shell tests.test_qt_task_workbench tests.test_qt_fluent_workbench tests.test_workflow_run_state`：38项，**OK (skipped=4)**。4项均为原Qt控件/应用启动子进程检查，由原runner拦截；未绕过运行器。日志：`.tmp/test-logs/console-shell-focused.log`。
- `C:/Python313/python.exe tools/dev_check.py related tests.test_macro_console_shell tests.test_qt_task_workbench tests.test_qt_unified_surface tests.test_qt_fluent_workbench tests.test_workflow_run_state`：imports exit0，tests exit1；77项，**1 failure /14 error /4 skipped**；compile阶段因前阶段失败未运行。原始报告 `.tmp/test-logs/dev-check-related-1796149372092979300.json`。
- 加入 `tests.test_qt_theme` 的首次 focused related：74项，1 failure/5 skipped；`test_dark_palette_matches_workbench_blueprint` 写死旧底色/金色，与获批新MASTER冲突。协调者批准仅更新该用例5个颜色期待值，亮度/对比度及其他断言不变。原始报告 `.tmp/test-logs/dev-check-related-1796149503332891300.json`。
- 最终 `C:/Python313/python.exe tools/dev_check.py related tests.test_macro_console_shell tests.test_qt_task_workbench tests.test_qt_fluent_workbench tests.test_workflow_run_state tests.test_qt_theme`：**imports exit0 / tests exit0 / compile exit0**；74项，**OK (skipped=5)**，unittest 4.199秒。额外第5项跳过为主题应用真实Qt构造器子进程测试。报告 `.tmp/test-logs/dev-check-related-1796149534957770300.json`；控制台日志 `.tmp/test-logs/console-shell-related-final.log`。
- `C:/Python313/python.exe tests/run_headless.py tests.test_qt_unified_surface`：候选再次18项，**1 failure /14 error**；日志 `.tmp/test-logs/console-shell-candidate-legacy.log`。这些失败未从验收记录隐藏。
- `C:/Python313/python.exe -m compileall -q src/macroflow/ui/qt/app.py src/macroflow/ui/qt/task_workbench.py src/macroflow/ui/qt/theme.py tests/test_macro_console_shell.py`：exit0。
- `git diff --check -- src/macroflow/ui/qt/app.py src/macroflow/ui/qt/task_workbench.py src/macroflow/ui/qt/theme.py tests/test_macro_console_shell.py`：exit0。

以上短日志名均在 `.tmp/test-logs/`。诊断脚本在 `.tmp/macro-console-20261202/`。未运行全量：遵循协调者本轮性能采样/分阶段冻结安排，不把相关74项等同全量。

## 旧 dirty 测试：修改前和候选逐项差异

修改前日志 `.tmp/test-logs/console-shell-baseline.log`，当时命令还误带不存在的 `tests.test_qt_studio_shell`：总22项，1 failure/15 error/3 skip。其中loader额外1 error是 `ModuleNotFoundError: No module named 'tests.test_qt_studio_shell'`；排除此误带模块后，unified自身18项为1 failure/14 error，workbench3项跳过。不存在的模块没有在后续命令继续加入。

候选unified的失败**测试名数量相同，不代表异常路径完全相同**。该用户dirty文件本候选没有修改。下表“缺失”指最先触发异常的fixture字段，不代表补上该字段就一定通过。
| 测试 | 修改前 | 候选 |
|---|---|---|
| `test_cancelled_switch_keeps_filtered_placeholder_and_open_document` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_category_filter_tracks_a_saved_move_but_respects_an_explicit_filter` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_external_open_script_survives_library_refresh` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_failed_reference_does_not_select_action_from_another_document` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_filter_only_repopulates_and_open_follows_document_type` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_hidden_script_open_error_is_visible_in_shared_banner` | navigation 缺失 | script_chapter_combo 缺失 |
| `test_opening_script_reference_from_workflow_selects_script_tab_and_action` | navigation 缺失 | script_chapter_combo 缺失 |
| `test_picker_lists_same_named_files_as_distinct_choices_and_keeps_open_draft` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_recovery_blocks_file_selection_even_without_a_running_worker` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_renamed_document_can_match_another_file_in_the_same_folder` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_reselecting_open_draft_does_not_replace_either_document` | navigation 缺失 | script_chapter_combo 缺失 |
| `test_shared_run_uses_current_editor_callbacks_even_on_another_navigation_page` | navigation 缺失 | management_button 缺失 |
| `test_unrelated_session_refresh_does_not_switch_active_pane` | script_chapter_combo 缺失 | script_chapter_combo 缺失 |
| `test_workflow_tab_shows_its_own_picker_and_file_menu_without_replacing_sessions` | navigation 缺失 | script_chapter_combo 缺失 |
| `test_python_workflow_picker_labels_source_without_opening_it` | 'daily · Python 工作流' not found in ['daily · 工作流 · workflows', 'daily · 工作流 · workflows', '未命名 · 工作流 · 草稿'] | 'daily · Python 工作流' not found in ['daily · 工作流 · workflows', 'daily · 工作流 · workflows', '未命名 · 工作流 · 草稿'] |

- 同原因：9项最先仍缺 `script_chapter_combo`；1项Python工作流标签断言仍期望 `Python 工作流`，原产品路径在本轮前已输出 `工作流`。
- 路径前移：4项原最先缺 `navigation`，候选已移除“管理侧栏开关”调用，推进到真实 `_show_task` 后暴露同fixture缺 `script_chapter_combo`。
- 新字段影响：`test_shared_run_uses_current_editor_callbacks_even_on_another_navigation_page` 原缺 `navigation`，候选最先缺新增 `management_button`。这是本轮测试适配工作，不掩称与baseline同因。
- 后续尚未执行的旧断言：原fixture把scripts/workflows映射同一workspace、导航使用 `setSelected`，而当前真实app多任务为独立stack页面、原生导航为 `setChecked`。旧测试应先完整反映实际构造对象，再让行为断言运行；本候选没有在产品里加入 `hasattr` 兜底让破碎fixture通过。

建议协调者/reviewer审核后，以最小任务hunk补旧fixture（不要覆盖原dirty改动）：

1. 加入 `script_chapter_combo`、`_sync_script_chapter`、`_schedule_task_toolbar_reflow`、`_scheduled_session`、`management_button`、`back_button`、`page_breadcrumb`、`_current_route` 等真实对象/状态；chapter currentData设空字符串，count等使用确定返回值。
2. scripts/workflows映射分别使用真实页面角色，断言stack选中了原页面实例；导航断言检查 `setChecked(True)`，不是旧控件的 `setSelected`。
3. `_show_task` 保持按kind控制scripts、筛选器、文件菜单；workflows既然由stack管理，不再断言不存在的共享pane显隐。保留选择、取消、错误、会话不替换的原业务断言。
4. 原 `Python 工作流` 标签差异是另一个先前就存在的产品/测试约定分歧，需协调者确定实际需求；本轮没有悄悄删该断言，也没有改未分配业务。

新 `SharedDocumentContracts` 已用完整fixture、真实 `ScriptSession`/`WorkflowSession` 和真实 `_show_task`、`_refresh_task_picker`、`_change_task` 覆盖同名文件区分、页面/文件菜单切换、取消保留会话、打开失败不选择动作以及13项管理路由。它是补充证据，不宣称取代全部旧测试。

## 未验证与交接

未创建 QApplication、QWidget、Tk，也未运行离屏绕过后台保护。未启动run.bat或可见界面；未验证实际布局、高DPI/显示器切换、字体缩放后的几何边界、popup键盘焦点/Esc、读屏及真实运行任务交互。蓝图不是应用截图。

未构建EXE/ZIP，未push，implementer未commit、未批准自己实现、未创建验收reviewer。候选交给协调者安排fresh reviewer；旧dirty测试的精确未通过项见上，阶段状态保持“待独立验收”。

## 独立审查第1轮：FAIL 与修复候选

协调者转交两项阻断，本轮先加载 receiving-code-review 并核对实际调用，再补红测试：

1. 旧候选底栏写“运行 F10”是错误提示。`MainWindow.run_current` 在脚本页调用当前脚本执行、首页调用组合任务；`AppContext._hotkey_run_workflow` 则保存并运行已有工作流，语义不同。恢复底栏“运行”，不改 F9/F10 或任何原热键回调。生成器所有底栏同样去掉 F10，已重生成三档工作台、多任务与管理菜单图；五张均经 `view_image` 打开检查，管理图搜索/13项滚动结构保留。这些仍只是蓝图资产检查。
2. 旧候选把“选中了任意原生preset”当成可执行，真实空 `WorkflowSession` 会错误启用运行/保存。现在 `TaskWorkbench.can_run` 和 `update_availability` 对已选preset直接复用原 `WorkflowsPage.can_run`；它通过真实会话、Python source 状态及步骤区模型计算，未另造 `bool(steps)` 近似规则。空原生与仅全局模块预设禁用并提示“没有可执行步骤”；有效原生与无steps的Python源码预设保留可执行性。直接 `run_task` 回调也遵守同一禁用契约。

新增 `ReviewRegressionTests` 两项（多个subtest）：

- mock原生控件边界调用真实 `_build_dock`，验证首页和脚本页的按钮文字、连接的 `run_current`，并分别执行原 `run_current` / `_hotkey_run_workflow` 检查不同业务回调。
- 使用真实 `WorkflowSession`、`WorkflowTableModel`、`WorkflowSectionProxy` 和真实 `WorkflowsPage._sync_run_controls`，覆盖空原生、有效原生、Python源码和仅全局模块；再验证工作台run/save可用性和禁用时不调用执行/保存。Qt部分仅QObject模型，不创建窗口。

实跑命令与结果：

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_macro_console_shell.ReviewRegressionTests
```

初次2项、4个subtest failure：空原生/仅全局被错误允许，以及首页/脚本页按钮写F10。日志 `.tmp/test-logs/console-shell-review-red.log`。修复后新模块25项全部通过，日志 `.tmp/test-logs/console-shell-review-green.log`。随后补充空preset禁用原因文字的红断言，2个subtest failure；补明确提示后通过，红记录 `.tmp/test-logs/console-shell-review-hint-red.log`。

```powershell
C:/Python313/python.exe tools/render_macro_console_blueprints.py
C:/Python313/python.exe tools/dev_check.py related tests.test_macro_console_shell tests.test_qt_task_workbench tests.test_qt_fluent_workbench tests.test_workflow_run_state tests.test_qt_theme
C:/Python313/python.exe tests/run_headless.py tests.test_qt_unified_surface
```

生成器 exit0，日志 `.tmp/test-logs/console-shell-blueprints-review-fix.log`。最终related：**76项，OK (skipped=5)**，unittest 6.393秒；imports exit0 / tests exit0 / compile exit0。报告 `.tmp/test-logs/dev-check-related-1796150080607975200.json`，控制台日志 `.tmp/test-logs/console-shell-review-related-final.log`。较早一次同命令亦76项通过，报告 `dev-check-related-1796150044934832900.json`；不以较早报告代替最终候选。

旧unified重跑仍18项，1 failure/14 error，日志 `.tmp/test-logs/console-shell-review-legacy.log`；上文逐项差异继续有效。本轮没有改dirty旧测试或相邻游戏业务源码。`git diff --check` 通过。

本轮修改在原候选范围外额外包含已获授权的 `tools/render_macro_console_blueprints.py` 及其三档workbench、workflow PNG；管理菜单新PNG继续随本任务交接。第1轮FAIL保留记录，当前仅为修复候选，等待fresh reviewer第2轮，不由implementer给PASS。

## 协调者全量检查（记录，不重跑）

主协调者执行 `C:/Python313/python.exe tools/dev_check.py full --timeout 180`。imports exit0，0.324秒；tests **exit124，180.062秒超时**，最后运行 `tests.test_native_planar_arrival.NativePlanarArrivalTests.test_existing_astar_and_dijkstra_radii_remain_strict`。compile阶段未执行。报告 `.tmp/test-logs/dev-check-full-1796149702936003500.json`，测试日志 `.tmp/test-logs/dev-check-full-1796149702936003500-tests.log`。

全量未完成；中途已有业务/fixture红项，未把超时终止算成功，也未用related通过替代全量。遵循协调者范围，本轮仅记录，不修无关游戏代码。

## 独立审查第2轮：FAIL 与最小修复候选

第1轮两项修复保留。fresh reviewer第2轮指出两处新证实的展示错误；本轮未改业务保存/执行流程：

1. “运行不会自动保存预设”与原调用链相悖。核对真实 `run_task → prepare_workflow → WorkflowsPage._run_all → _prepare_run → _save → context.save_workflow`：原生dirty会话运行前会保存。删除这项错误承诺，配置提示改为“配置已就绪。”。MASTER改成“编辑器保留独立保存入口；运行按钮执行当前任务，沿用原业务的运行前保存流程”。没有为迎合文案修改保存行为。
2. `set_execution_state` 先前给所有空detail统一显示“尚未启动任务”，会与“录制中”“已完成”冲突。现在仅idle且空detail使用该初始提示；非idle空detail保持空，不编造任务信息，错误原文继续原样呈现。

新增 `SecondReviewRegressionTests`：

- 通过真实 `TaskWorkbench.run_task/prepare_workflow`、真实 `WorkflowSession`、真实 `WorkflowsPage._run_all/_prepare_run/_save` 运行完整组合任务准备链；仅存储/启动边界用mock，临时脚本真实存在，验证严格 `save → start` 顺序及原参数，提示文字不再承诺不保存。
- 由真实 `MainWindow._update_controls` 驱动工作台真实 `set_execution_state`，使用真实 `ScriptExecution` 的started/finished，覆盖录制中、成功结束空detail、idle初始提示、失败原文。不是只断言mock状态setter参数。

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_macro_console_shell.SecondReviewRegressionTests
C:/Python313/python.exe tools/dev_check.py related tests.test_macro_console_shell tests.test_qt_task_workbench tests.test_qt_fluent_workbench tests.test_workflow_run_state tests.test_qt_theme
```

红阶段2项、3 failure（错误保存承诺、recording/completed初始文案），日志 `.tmp/test-logs/console-shell-review2-red.log`；最小实现后2项通过，日志 `.tmp/test-logs/console-shell-review2-green.log`。保存链没有卡住，也没有绕过后台guard。

最终related在上一轮76项范围追加2项：**78项，OK (skipped=5)**，imports/tests/compile均exit0。报告 `.tmp/test-logs/dev-check-related-1796150918954568300.json`，控制台日志 `.tmp/test-logs/console-shell-review2-related.log`。跳过原因与前轮相同；先前旧dirty测试失败、全量timeout记录仍保留，未宣称全量通过。

本轮产品差异仅 `task_workbench.py` 两处文案/状态分支，另补新测试及MASTER/本记录。未修改未分配文件、未运行真实UI、未commit；冻结交回协调者，等待第3轮fresh reviewer。两轮FAIL保留为历史事实，不由implementer发验收结论。

## 第3轮独立验收结论

fresh reviewer 最终 PASS，仅限本阶段后台验收。四项历史阻断均按真实调用链复核：F10误导、空预设、保存承诺和非idle空详情已修复。独立同范围 related 78项OK（73通过、5项真实Qt检查跳过），imports/tests/compile全0；报告 `.tmp/test-logs/dev-check-related-1796151017306904000.json`。独立旧unified仍18项1failure/14error，未冒称绿色；日志 `.tmp/test-logs/console-review3-unified.log`。新测试和生成器编译、候选diff检查通过。产品/测试自此冻结，提交只含本任务文件；真实布局、DPI、焦点、菜单交互和游戏执行仍未验收。
