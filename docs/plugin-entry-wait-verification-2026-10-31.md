# 插件进入等待验证

## 交付行为

四个后台插件新增「进入插件时等待」选项，默认关闭，初始时长 3 秒，范围 1–3600 整数秒。关闭时禁用秒数输入并保留已保存的值。每次进入插件都重新执行启用的等待，然后才发现大厅、绑定窗口和开始检测计时。

进入等待使用已有等待回调，支持暂停、停止和工作流全局重启；暂停不消耗等待时长。它与「阻塞直到执行成功」独立，立即运行与工作流共享各插件的配置。未添加新依赖。

用户已确认 `design/plugin-entry-wait/preview.png`；设计和实现计划分别见 `superpowers/specs/2026-10-31-plugin-entry-wait.md` 与 `superpowers/plans/2026-10-31-plugin-entry-wait.md`。

## 后台验证

- Python 3.13，使用 `.deps` 和 `src`，Qt 对象测试设置 `QT_QPA_PLATFORM=offscreen`，通过 `tools/run_headless_tests.py` 屏蔽真实窗口、截图和输入。
- 新增 11 项测试：旧实现产生 12 个失败、2 个错误（含子测试），实现后 11 项全部通过。覆盖四插件、默认值、配置校验与保存、重复进入、检测预算独立、阻塞、停止、暂停、守卫重启、立即运行、工作流摘要、控件状态与数值保存。
- 相关回归共 140 项：137 项通过、1 项已知无限循环跳过、2 项既有失败；这两项在本任务前 `bf58d62` 源码及测试上重新复现：
  - `tests.test_plugin_settings_controls.PluginStepperTests.test_global_polish_preserves_plugin_stepper_geometry_and_buttons`：既有全局主题仍设置步进按钮样式。
  - `tests.test_qt_secondary_dialogs.SecondaryDialogTests.test_workflow_pages_preserve_dynamic_fields_and_plugin_save_parameters`：空模块配置触发「模块类型无效」。
- 修改的 Python 文件通过 `compileall`；`git diff --check` 通过。独立只读复查未发现新增问题。
- 全量安全测试预先排除 4 个已知卡死用例，共开始 3491 项；在 `tests.test_workflow_runtime_regressions.WorkflowRuntimeRegressions.test_global_restart_during_before_wait_runs_the_target_row` 达到整体 240 秒诊断时限，进程退出码 `-1073741819`。栈位于守卫处理后的等待；该用例使用修改前 `bf58d62` 源码单独运行也在 10 秒诊断时限中止于相同位置，退出码 1。全量未完成，不宣称通过。
- 全量中止前共有 118 个失败/错误方法（含子测试）。其中 110 个已在前次基线复现，本次另外 8 个均在 `bf58d62` 源码上复现（8 项，5 个失败、9 个错误，含子测试）；完整名称和基线输出分别位于 `.tmp/plugin-entry-delay/full-failing-names.json`、`additional-baseline-report.json`。额外 8 项为：
  - `tests.test_module_match_diagnostics.ModuleMatchDiagnosticsTests.test_recognition_missing_or_corrupt_template_is_not_a_capture_failure`
  - `tests.test_module_recheck.ModuleRecheckTests.test_image_click_uses_second_observation_even_if_first_misses`
  - `tests.test_qt_settings_layout.WorkflowSettingsLayoutTests.test_controls_never_overlap_at_either_width`
  - `tests.test_qt_settings_layout.WorkflowSettingsLayoutTests.test_every_caption_stays_above_its_own_field`
  - `tests.test_qt_settings_layout.WorkflowSettingsLayoutTests.test_parent_reserves_height_for_wrapped_fields_before_path_and_options`
  - `tests.test_script_editing.ModuleObjectRunTests.test_module_test_builds_live_reference_and_runs_requested_count`
  - `tests.test_script_editing.ModuleObjectRunTests.test_module_test_supports_special_modules`
  - `tests.test_storage_and_bindings.StorageTests.test_module_image_directory_round_trip_and_inventory_status`

日志位于 `.tmp/test-logs/plugin-entry-wait-{red,focused,related,related-baseline,full,hang-baseline,additional-baseline}.log`；结构化报告位于 `.tmp/plugin-entry-delay/`。

本次不启动或操作可见应用界面，不构建、打包或推送；使用根目录 `run.bat` 启动最新源码。
