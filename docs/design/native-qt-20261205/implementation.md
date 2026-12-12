# 原生 Qt 替换执行记录

日期：2026-12-05。下文按阶段追加记录。Task 1 基线已冻结，Task 2 已独立复验并提交；Task 3 已经用户授权追加复验后通过，Task 4–5 已完成独立源码验收；全量测试及真实 GUI 验证仍有下述限制。当前迁移尚未完成。

## 审批及边界

- 本轮用户回复“可以”，协调者据此确认批准 `docs/superpowers/plans/2026-12-05-native-qt-widgets.md`、对应设计规格与所展示蓝图。原计划/规格中“待确认”的历史文字不替代本次对话审批记录。
- 初次“可以”不等于图标轮廓变化获准，也不等于真实运行视觉已验收。随后协调者展示逐项对照图，用户明确接受右侧 **17 种 MIT Tabler 候选图标**并授权继续替换：仅图标轮廓属于获批例外，其余布局、配色、尺寸及功能保持原约束。
- 图标映射、来源与逐文件 SHA-256 见 `.tmp/native-qt-replacement/icons/candidate-manifest.json`；对照图为 `.tmp/native-qt-replacement/icon-comparison.png`。上游固定为 `tabler/tabler-icons` commit `61253b1946364dd4bb187b423eb43ff5b52ed8fd`。候选清单生成时的 `preview-only; not approved for product integration` 是审批前快照，本记录记载后续用户批准，不改写该历史材料。原 Fluent 轮廓尚无可核实的独立许可，仅在 `.tmp` 审阅，不复制进产品；采用已批准 MIT 候选。
- Task 1 阶段仅新增本记录及 `.tmp/native-qt-replacement/baseline*` 诊断材料、`.tmp/test-logs/` 后台日志。不修改产品源码、测试、依赖、构建或已有设计文件，不提交或推送。
- 沿用 `design-system/macro/MASTER.md`。禁止可见 GUI、离屏 QWidget、游戏、真实键鼠、抓屏及网络操作测试；没有安装依赖或构建 EXE/ZIP。

## 工作现场与保护

本次实际基线不是设计阶段历史 HEAD `30d5e048`，而是当前 `private-work` 的 `765709acb20d0e02b2345ed2745e6c12d04792b4`。

冻结时间：2026-12-05 07:51:25 UTC。已有 **49 个 tracked dirty 文件**，另有大量未跟踪文件；不重置、不迁走、不混入任务改动。

本地证据目录：`.tmp/native-qt-replacement/`。

| 文件 | 内容 |
| --- | --- |
| `baseline-metadata.json` | HEAD、分支、计数、审批来源与执行边界 |
| `baseline-status.txt` / `baseline-status-porcelain-v1-z.bin` | 完整工作区状态，保留 Git 原始 NUL 分隔状态 |
| `baseline-tracked-sha256.json` | 全部 2,141 个 tracked 文件的工作区 SHA-256（含 dirty 内容） |
| `baseline-untracked-sha256.json` | 606 个既有 nonignored untracked 文件的 SHA-256；不含忽略目录 |
| `baseline-dirty.patch` / `baseline-index.patch` | `git diff --binary HEAD --` 与暂存区差异的原始字节安全副本 |
| `baseline-protection-check.json` | 收尾时逐项重新读取并比较保护文件哈希；详见下方最终状态 |

捕获命令：

```powershell
& C:/Python313/python.exe .tmp/native-qt-replacement/baseline_capture.py
```

Git 提示仓库既有 `nul/` 目录读取警告和 LF/CRLF 警告；捕获退出 0。没有为消除这些提示改动文件或 Git 配置。

## 旧库影响面复核

当前源码 AST 复核仍为 **13 个直接导入文件、21 个不同导入符号**，均在 `src/macroflow/ui/qt/`。逐行位置和符号见 `baseline-direct-imports.json`。

文件：`app.py`、`controls.py`、`log_highlighter.py`、`module_editor.py`、`python_source_editor.py`、`task_workbench.py`、`pages/logs.py`、`pages/plugins.py`、`pages/settings.py`、`pages/workflows.py`、`widgets/dialog.py`、`widgets/fluent_table.py`、`widgets/studio_panels.py`。

符号：`CaptionLabel`、`CheckBox`、`FluentIcon`、`IndeterminateProgressBar`、`LineEdit`、`ListWidget`、`MessageBox`、`Pivot`、`PrimaryPushButton`、`PushButton`、`SearchLineEdit`、`SmoothMode`、`StrongBodyLabel`、`SwitchButton`、`TableItemDelegate`、`TableView`、`Theme`、`ToolButton`、`setCustomStyleSheet`、`setTheme`、`setThemeColor`。

全体 tracked 和 nonignored untracked 文本（包括嵌入字符串、测试、文档、图谱及设计资源）按 `qfluentwidgets|qframelesswindow|FluentIcon|scrollDelagate|scrollDelegate|setCustomStyleSheet` 大小写不敏感扫描，保存 1,963 行命中于 `baseline-legacy-reference-scan.{json,txt}`。该数包含历史文档/生成图谱，不等于运行调用数。二进制文件和被 Git 忽略的安装/构建目录不在此文本扫描内。

补充扫描覆盖发行名称 `Fluent-Widgets` / `Frameless-Window`、源码、构建/依赖与文本资源，见 `baseline-dependency-build-resource-scan.txt`。当前 `requirements-qt.txt:5-6` 明确保留 `PySide6-Fluent-Widgets==1.11.3`、`PySideSix-Frameless-Window==0.8.2`；`theme.py` 的旧滚动代理探测也仍存在。`MacroFlowStudio.spec` 未发现显式旧库名称，不据此宣称 PyInstaller 隐式收集或包资源已经清理。尚未检查新发行产物，本轮也没有构建产物。

## 同场关联基线

只运行计划 Tasks 2–5 中实际存在的 20 个测试模块，另由 `related` 自动追加原有基础模块。四个计划新增模块 `test_qt_native_controls`、`test_qt_native_tables`、`test_qt_native_dialogs`、`test_qt_native_dependency_boundary` 尚不存在，明确排除，未创建空测试或把缺失算通过。清单见 `baseline-test-modules.json`。

实际命令：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_macro_console_shell tests.test_qt_core_lifecycle tests.test_qt_fluent_workbench tests.test_qt_logs_clear tests.test_qt_module_log_console tests.test_qt_module_recognition_test tests.test_qt_page_interactions tests.test_qt_settings_disclosure tests.test_qt_settings_layout tests.test_qt_settings_management_console tests.test_qt_smooth_scroll tests.test_qt_startup_imports tests.test_qt_task_workbench tests.test_qt_theme tests.test_qt_ui_font_scale tests.test_qt_workflow_checkboxes tests.test_qt_workflow_sections tests.test_script_editor_window tests.test_window_display_barrier tests.test_workflow_display_barrier --timeout 180
```

- 导入契约：exit 0，0.480 秒。
- 测试阶段：exit 1，进程耗时 13.635 秒；unittest 原文为 `Ran 218 tests in 9.622s`、`FAILED (failures=13, skipped=23)`，0 errors，无整阶段超时。
- 逐条输出实际为 **184 个 ok、13 个 FAIL、23 个 skip**。其中 **2 个 skip 是 setUpClass**，不计入 `testsRun`；因此不使用 `218-13-23` 推算通过数。
- `dev_check.py` 按原规则在测试失败后停止，**编译阶段未执行**；未绕过失败补一个看似全绿的流水线。
- 全部失败均属于基线已有 dirty 测试：`test_window_display_barrier` 3 项、`test_workflow_display_barrier` 10 项。本任务只记录，不诊断为已解决，也不改测试或断言。
- 跳过原因为受约束运行器禁止 GUI/Qt 平台/真实窗口、截图或输入；逐个案例与原因保存在 `baseline-related-summary.json`。日志中没有报告进程边界违规。

原始证据：

- `.tmp/test-logs/native-qt-baseline-related-console.log`
- `.tmp/test-logs/dev-check-related-1796457092885784600-imports.log`
- `.tmp/test-logs/dev-check-related-1796457092885784600-tests.log`
- `.tmp/test-logs/dev-check-related-1796457092885784600.json`
- `.tmp/native-qt-replacement/baseline-related-summary.json`（逐项失败、skip 与成功记录）

13 个失败案例：

1. `WindowDisplayBarrierTests.test_display_is_read_back_after_settling_before_first_row`
2. `WindowDisplayBarrierTests.test_driver_success_without_readback_blocks_first_workflow_row`
3. `WindowDisplayBarrierTests.test_scale_failure_blocks_first_workflow_row`
4. `WorkflowDisplayBarrierTests.test_failed_scale_change_cannot_execute_first_workflow_row`
5. `WorkflowDisplayBarrierTests.test_start_style_runs_before_first_row_and_again_before_full_recovery`
6. `WorkflowDisplayRestoreTests.test_default_end_restores_the_initial_display_mode_and_scale`
7. `WorkflowDisplayRestoreTests.test_explicit_end_applies_the_selected_style`
8. `WorkflowDisplayRestoreTests.test_f12_still_restores_the_initial_display`
9. `WorkflowDisplayRestoreTests.test_missing_original_scale_prevents_startup_writes`
10. `WorkflowDisplayRestoreTests.test_partial_startup_change_is_rolled_back_when_scaling_fails`
11. `WorkflowDisplayRestoreTests.test_replay_reapplies_start_style_without_resolving_a_new_display`
12. `WorkflowDisplayRestoreTests.test_resolution_change_that_resets_scaling_is_corrected`
13. `WorkflowDisplayRestoreTests.test_restore_uses_the_original_display_when_the_reference_window_closes`

## 全量尝试与收尾

全量命令实际已运行，未完成、未通过：

```powershell
& C:/Python313/python.exe tools/dev_check.py full --timeout 180
```

- 导入契约：exit 0，0.289 秒。
- 测试阶段：180.071 秒后 **exit 124**，日志原文 `TIMEOUT after 180 seconds`。没有最终 unittest footer，不能填写完整测试总数或全量通过率。
- 截至终止的逐条可见结果：**2,707 个 ok、3 个 FAIL、4 个 ERROR、7 个 skip（含 1 个 setUpClass）及 1 个未完成案例**。这些仅是截断日志的观察数，不是全量结果；完整逐项记录见 `baseline-full-180-summary.json`。
- 最后开始案例：`tests.test_incremental_rewards.IncrementalWarehouseTests.test_later_new_pack_does_not_retry_a_previous_uncertain_instance`。90% 预算处的 Python 线程堆栈保留在原日志，不能将输出最后案例自动等同于唯一超时根因。
- 原流水线在测试超时后停止，编译阶段未执行。按协调者要求不重复执行 `--timeout 600`，不绕 guard、不删或跳过慢测试。
- 3 个 FAIL：`tests.test_all_map_navigation.AllMapNavigationTests.test_generic_action_forwards_the_real_map_to_the_shared_battle_scope`、`tests.test_cli_script.ScriptCliTests.test_run_uses_saved_no_focus_policy_before_activation_or_input`、`tests.test_execution_policy.ExecutionPolicyTests.test_workflow_start_applies_resolution_before_the_first_plugin`。
- 4 个 ERROR：`tests.test_all_map_swift.AllMapSwiftAimTests.test_course_ground_combat_resumes_required_points_in_order`、同类 `test_course_interaction_phase_keeps_its_authored_input_before_enemy_probing`、同类 `test_route_adapter_preserves_unfinished_indices_and_borrowed_owner`、`tests.test_dialog_form_alignment.DialogFormAlignmentTests.test_loading_workflow_resolution_resizes_even_with_signals_blocked`。由于超时前 unittest 尚未打印末尾 traceback 汇总，不臆测这些案例的具体异常根因。

原始证据：`.tmp/test-logs/native-qt-baseline-full-180-console.log`、`.tmp/test-logs/dev-check-full-1796457127991789900-{imports,tests}.log`、同批 `.json`；机器可读摘录为 `.tmp/native-qt-replacement/baseline-full-180-summary.json`。

保护校验命令：

```powershell
& C:/Python313/python.exe .tmp/native-qt-replacement/baseline_summarize.py related .tmp/test-logs/dev-check-related-1796457092885784600-tests.log
& C:/Python313/python.exe .tmp/native-qt-replacement/baseline_summarize.py full-180 .tmp/test-logs/dev-check-full-1796457127991789900-tests.log
& C:/Python313/python.exe .tmp/native-qt-replacement/baseline_summarize.py verify
```

全量结束后再次比较：**2,141 个 tracked、606 个既有 untracked 全部哈希未变**，改变清单均为空。原有 49 个 tracked dirty 文件保持原内容。本记录与本次诊断日志为新文件，不属于被保护的既有文件集合。

## 尚未验收

图标候选轮廓已由用户明确批准；Task 1 整体尚待协调者汇总与独立审查，本基线执行者没有自行批准或开始 Task 2。真实 Qt 绘制、600×312 与 110% 字体可达性、长文本、hover/focus、滚动、弹窗、键盘焦点、读屏、高 DPI、动画和游戏行为均未在此阶段验证。已有 GUI skip 仍属未验证，不记作通过。没有启动源码应用或构建包来替代这些证据。

## Task 1 独立审查结论

协调者收到 fresh reviewer 的 **PASS**（仅基线冻结与获批图标门槛）。哈希、原始测试统计、17种候选与官方MIT资产均由审查者独立核对；证据 `.tmp/native-qt-replacement/review-task1-report.md`、`review-task1-independent-check.json` 和 `review-task1-upstream-check.json`。已修正上文对照图目录描述。允许进入 Task 2，不表示旧失败或真实视觉已通过。

## Task 2 候选与首轮审查返工

基础控件迁移已进入代码阶段，表格/开关/确认框等残留按后续任务迁移。现有Fluent全局暗色初始化暂保留，全部消费者迁完后再移除；不是长期双轨。

首轮独立审查FAIL，发现并要求修正：原按钮横向增长策略、搜索右侧图标与焦点显隐、命令列表字体/间距/选中绘制、settings图标上游SHA。实现者补红回归后返工；`standard_button`/`PrimaryButton`仅新增明确的horizontal_policy参数，默认Fixed维持其他现有原生调用，旧Fluent迁移点传Minimum。SearchField采用原生QLineEdit＋两个QToolButton的最小组合保留原几何，不使用Qt默认action子按钮形状或私有子控件探测。命令列表代理独立用Qt实现既有视觉契约，不复制GPL实现。

本阶段范围为`.tmp/native-qt-replacement/task2-candidate.json`所列候选，红绿及中间失败见`task2-report.md`。第二轮独立验收尚待进行；不凭相关测试绿色声称实际UI等价。

审查工具`graphify query`自动更新了既有未跟踪缓存`graphify-out/cache/last_query_stamp`。此工具副作用单列保留、不提交、不猜测还原；原49个tracked dirty仍保持原内容。

### Task 2 第二轮独立 PASS

R1–R4修复后由新reviewer复验通过，26个代码/测试/资源候选及三份协调文档已核。独立命令仍为计划Task2 related集合，批次`1796459528180722300`：imports/tests/compile均exit0，93 tests、4 guard skips；真实GUI与像素等价未验。14个上游SVG及变换结果经独立HTTP/哈希核实。报告`.tmp/review-task2-round2/report.md`，证据`evidence.json`。本阶段允许提交并进入Task3，旧库剩余表格/页签/开关/弹窗等仍未宣称迁完。


## Task 3 两轮审查与补充图标门槛

Task 2 本地提交为 `3bd66fb7`。Task 3 第一轮独立审查发现页签、页面复选框、表格勾选轮廓及表头样式偏差；第二轮又核实页签动效、勾号几何、按钮局部状态、输入框呈现和右键菜单契约差异。两轮均为 FAIL；相关后台测试绿色不能代替外观/交互要求。证据分别为 `.tmp/review-task3-round1/report.md`、`.tmp/review-task3-round2/report.md`。

返工扩大到实际共享原生按钮、输入框、搜索框及命令列表，并覆盖 Task 2 中相同问题的迁移调用方；原本就使用原生控件的调用保持原样。采用 Qt 原生能力独立实现，不复制旧 GPL 控件源码。候选清单、差异及 RED/GREEN 记录保存于 `.tmp/native-qt-replacement/task3-*`。

第二轮发现旧输入菜单隐含使用 CUT、COPY、PASTE、CANCEL（撤销）四种图标，初次 17 种直接引用清单没有覆盖。新增 Tabler 候选 `cut`、`copy`、`clipboard`、`arrow-back-up` 的素材对照和来源哈希保存在 `.tmp/native-qt-replacement/menu-icons/`，沿用相同固定上游 commit。协调者已单独询问用户，当前仍待批准；不擅自把已批准的 17 种扩大为 21 种。四种新素材尚未放入产品，菜单图标部分尚未完成。

截至候选冻结，最近后台联合批次 `1796463913866117600`：200 tests、7 skips，imports/tests/compile 均 exit 0。该结果仅对应当前待补图标的源码候选，尚未取得第三轮独立 PASS，未提交 Task 3。实际 Qt 像素、动画帧、焦点/键鼠、菜单显示、600×312 / 110% 字体与高 DPI 仍未核验。Task 4–5 继续保持只读准备状态，不宣布完整替换完成。


### 补充四图标已获批准

用户随后明确回复：“这4种图标也接受，继续完成替换和验证，其他界面和功能保持不变。”因此 CUT / COPY / PASTE / CANCEL 对应的四种 Tabler 候选已获批准，总计 21 种图标轮廓例外。前文“待批准”保留为当时执行状态，后续以本段审批为准。继续补齐资产、来源与后台专测，再进行第三轮独立复验；不将审批等同于实现或验证通过。


### Task 3 追加第四轮独立 PASS

第三轮仍发现表格普通字色由白色变为蓝白色，结论 FAIL。实现者仅修复 `widgets/table.py` 的默认与模型前景色处理，并补齐真实 QPalette / QStandardItemModel 回归。用户明确允许追加复验；第四轮 fresh reviewer 独立 PASS，保留前三轮失败证据，不重置轮次。

报告 `.tmp/review-task3-round4/report.md`；独立批次 `1796472042933760200`：202 tests、7 skips，imports/tests/compile 均 exit 0。默认/QColor/QBrush × normal/selected 共六组方法对照一致；29 个候选哈希匹配，原 49 个 dirty 文件未变。仅提交本阶段清单及协调文档；不推送。真实绘制、菜单弹出、动画帧和输入仍未验，进入 Task 4 不等于完整迁移已完成。


## Task 4 独立复验 PASS

原生确认遮罩、减少动效开关、识别忙碌条及抽屉关闭图标已替换。首轮 FAIL 发现旧内嵌遮罩被误建为顶层窗口，以及关闭前阴影清理时机不一致；实现者恢复 FramelessWindowHint 的父子层级、父相对坐标，并在淡出前移除面板阴影。已有普通删除确认框源码保持不变。

第二轮 fresh reviewer PASS，报告 `.tmp/review-task4-round2/report.md`。独立批次 `1796474588862718100`：260 tests、13 skips，imports/tests/compile 均 exit 0，17 个新增用例实际执行。13 skips 含 setUpClass，不能简单相减推算通过数。11 个候选哈希一致，49 个原 dirty 未变；无真实 GUI、键鼠、动画帧或销毁集成验证。

期间另一流程提交 README/功能配图为 `0d0e3e19`，本任务保留该提交与后续文档编辑，不归入原生控件候选。9 个本阶段原 tracked 文件的 committed base 在该外部提交前后逐字节一致。


## Task 5 依赖清理与最终后台候选（待独立审查）

已移除 `requirements-qt.txt` 中旧控件库及仅由它消费的两个间接依赖，并删除 `app.py` 的旧主题初始化。未卸载 `.deps`，未改 spec/build/run 收集入口，未构建或替换任何发行文件。当前来源扫描与安装元数据反查见 `.tmp/native-qt-replacement/task5/dependency-audit.json`：源码/测试嵌入代码、71个收集入口及资产均无旧依赖命中；其他已安装包的 Python 消费者为零。该结果不表示现有包的资源或许可已验收。

新增五项纯后台依赖/资源/尺寸/无障碍契约及一项字体五档验证，迁移旧测试的类型、固定路由索引、确认入口和 factory fixture。原有 GUI 用例不绕 guard；600×312、110%字体、长文本、焦点、菜单与像素外观仍未实测。工作台测试原有用户 dirty 全部保留，独立 stage-only patch 与前后原bytes均在 task5 证据目录，不能整文件暂存。

实际批次：

- RED `1796474886026741900`：63 tests，3 FAIL（依赖边界）/3 ERROR（旧 fixture）/3 skips；未执行 compile。中间 `1796474989284003400` 尚剩一条未迁 ProgressRing import，FAIL保留。
- 定向 GREEN `1796475053666665600`：68 tests、4 skips，imports/tests/compile均exit0。
- 最终34模块 `1796475236169803800`：356 tests，13 FAIL、55 skips，0 errors；imports0/tests1，compile因测试失败未执行。13 FAIL均为原基线显示屏障案例，不作修复声明。
- 原20模块同场 `1796475297698176600`：220 tests，13 FAIL、23 skips；215个同名记录状态与Task1完全相同，具名失败集不变。改名和新增案例单列，不用计数差推导修复。
- 补充32模块 `1796475582798130000` 明确排除两个既有失败的屏障模块，仅补充任务关联验证与compile：342 tests、55 skips，imports/tests/compile均exit0；不替代仍红的34/20命令。
- 全量 `1796475320583890600` 仍exit124，180.084s后终止，无最终footer，compile未执行。截断可见1975 ok、2 FAIL、4 ERROR、3 skips（含1个setUpClass）及1个未完成案例；全部6个失败/错误ID曾在基线出现。基线其余737个记录本轮尚未到达，不视为通过；全量未完成、未通过。

本轮全量比基线更早截断。90%线程dump显示主线程仍在 `test_dev_environment_properties.py:23` 的Hypothesis生成，随后该case输出ok；不是末尾案例的阻塞堆栈。基线90%时位于图像匹配，随后也继续。按协调者要求仅做60秒有界定向诊断 `1796475660035067600`：末尾 `test_native_qt_failure_sequence_preserves_empty_values` 明确ok，30 tests，imports/tests/compile均0、无skip；未单独重现阻塞。证据支持累计预算不足，但不足以确定整个套件变慢的原因或排除顺序依赖。没有重跑full或扩大180秒预算。

原49个dirty中仅指定工作台测试增加本任务窄差异；其余保护校验、完整候选hash、实际命令、逐项失败/skip及两版工作台patch见 `.tmp/native-qt-replacement/task5-report.md`、`task5-candidate.json` 与 `task5/comparison.json`。开始后外部流程另提交 `f1b03dde` 的README/Archify文档，本任务保留且不混入候选。当前仅交付源码候选，最终独立review尚未进行。


### Task 5 最终独立源码 PASS

最终 fresh reviewer 在当前冻结候选上给出 PASS，仅覆盖源码替换、依赖清理与允许的后台验收，不代表全部功能或像素已经实测不变。报告 `.tmp/review-task5-round1/report.md`。

- 独立34模块 `1796476102250326000`：356 tests，13个基线已有FAIL、55 skips，0 errors。失败ID与原基线一致；原命令仍为失败，未改写为全绿。
- 独立补充32模块 `1796476123610826200`：342 tests、55 skips，imports/tests/compile均exit0。
- 独立末尾案例定向 `1796476327179506000`：30 tests，无skip，三阶段exit0。全量日志未重新执行，审查者独立复核原始基线/本轮超时记录；更早超时、737个未到达记录及总体耗时差异仍未解决。
- 22个候选actual/stage-only哈希一致；除获授权工作台测试任务差异外，48个原dirty字节不变。工作台通过独立stage-only patch提交，所有原用户差异仍留在工作区。
- 独立扫描1,315个运行/收集文本及反向依赖证据支持清理旧三个包；没有卸载当前环境、改动公共发行仓库或替换旧产物。

### 蓝图与实际验收状态

| 蓝图/范围 | 后台已核 | 用户视觉已核 | 尚未核 |
| --- | --- | --- | --- |
| workbench-820x480：尺寸、导航、顶/底栏与入口 | 源码常量、方法装配、回调及相关测试 | 仅静态设计获批准 | 真实820×480/600×312布局、110%字体、长文本可达性 |
| components-states-1280x900：按钮/输入/页签/表格 | 颜色/几何/状态方法、菜单条件、勾选、多选、拖拽、锚点与滚动边界 | 静态设计及21种图标素材对照获批准 | Qt真实绘制、hover/focus、动画帧、键盘、原生菜单、DPI |
| components-states-1280x900：开关/忙碌条 | 初始化与保存、原几何/状态、owner取消及late回调方法 | 静态设计获批准 | 真实切换动画、进度动画与原生销毁集成 |
| dialogs-820x480：停止/清空 | 原文案、child遮罩、取消默认、接受一次、父相对坐标、阴影清理；旧删除shell未变 | 静态设计获批准 | 实际Enter/Esc/焦点恢复、弹窗显示和关闭动画 |
| 历史八页参考、源码窗、模块编辑器与命令面板 | 对应实际owner及字体/窗口契约；历史图不作为回退依据 | 没有本轮运行界面验收 | 真实页面/独立窗/读屏/游戏与端到端功能验证 |

本轮仅提交经过独立验收的源码状态与上述待验清单。运行入口仍为 `run.bat`；没有自动启动它，没有构建EXE/ZIP，没有push。未来若制作新包，仍需检查实际收集内容与Qt LGPL等发行义务；源代码去掉QFluentWidgets不等于既有发行包已重新验收。
